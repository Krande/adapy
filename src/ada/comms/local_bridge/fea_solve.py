"""Built-in ``ada.fea.solve`` local-bridge action: run Abaqus, Code_Aster, and/or Sestra locally
for a partition feed run or an ADA FEA object (``.adafea``) fetched from ADA Studio.
"""

from __future__ import annotations

import datetime
import json
import pathlib
import tempfile
import uuid
from urllib.error import HTTPError
from urllib.parse import quote

from .actions import ActionContext, ActionError, LocalAction

ACTION_NAME = "ada.fea.solve"

PARAMS_SCHEMA: dict = {
    "type": "object",
    "properties": {
        "studio_url": {"type": "string"},
        "run_id": {"type": "string", "default": ""},
        "fea_object_key": {"type": "string", "default": ""},
        "scope": {"type": "string", "default": "shared"},
        "upload_results": {"type": "boolean", "default": True},
        "solver": {"type": "string", "enum": ["abaqus", "code_aster", "sestra", "both", "all"], "default": "both"},
        "cpus": {"type": "integer", "minimum": 1, "maximum": 64, "default": 8},
        "memory_gb": {"type": "integer", "minimum": 2, "maximum": 256, "default": 32},
        "hex_type": {"type": "string", "enum": ["C3D20R", "C3D20"], "default": "C3D20R"},
        "ca_solver": {"type": "string", "enum": ["MUMPS", "GCPC", "MULT_FRONT"], "default": "MUMPS"},
        # A folder on this computer: confined to the bridge's work root (actions.prepare_params).
        "output_dir": {"type": "string", "default": "", "format": "local-dir"},
    },
    "additionalProperties": False,
}


def _folder_name(raw: str | None) -> str:
    """``raw`` as one safe folder name: anything but letters, digits, ``-``, ``_`` and ``.`` becomes
    ``_``, and no name of dots only. ``fea_run`` when nothing is left."""
    name = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(raw or "")).strip(".")[:120]
    return name or "fea_run"


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _run_record(solver_name: str, summary: dict, revision: int, result_fmt: str) -> dict:
    rec: dict = {
        "id": f"{solver_name}-{uuid.uuid4().hex[:8]}",
        "solver": solver_name,
        "status": "done",
        "revision": revision,
        "created_at": _now_iso(),
        "result_format": result_fmt,
        "solve_s": summary.get("solve_s"),
        "summary": {
            "nodes": summary.get("nodes"),
            "elements": summary.get("elements"),
            "write_s": summary.get("write_s"),
            "solve_s": summary.get("solve_s"),
            "total_s": summary.get("total_s"),
            "steps": summary.get("steps") or [],
        },
    }
    if summary.get("storage_key"):
        rec["result_key"] = summary["storage_key"]
    if summary.get("scope"):
        rec["scope"] = summary["scope"]
    if summary.get("size_bytes") is not None:
        rec["size_bytes"] = summary["size_bytes"]
    return rec


def _run_fea_solve(params: dict, ctx: ActionContext) -> dict:
    from ada.fem.hexpipe.solve import (
        compare_all_solvers,
        compare_solver_summaries,
        load_volume_mesh,
        resolve_setup,
        run_abaqus_setup,
        run_code_aster_setup,
        run_sestra_setup,
    )

    run_id = str(params.get("run_id") or "").strip()
    fea_object_key = str(params.get("fea_object_key") or "").strip().lstrip("/")
    if not run_id and not fea_object_key:
        raise ActionError("Either 'run_id' or 'fea_object_key' is required.")

    scope = str(params.get("scope") or "shared").strip() or "shared"
    upload_results = bool(params.get("upload_results", True))
    solver = str(params.get("solver", "both"))
    cpus = int(params.get("cpus", 8))
    memory_gb = int(params.get("memory_gb", 32))
    hex_type = str(params.get("hex_type", "C3D20R"))
    ca_solver = str(params.get("ca_solver", "MUMPS"))
    out_raw = str(params.get("output_dir") or "").strip()

    enc_scope = quote(scope, safe="")
    fea_obj_meta: dict | None = None
    fea_obj_revision = 1
    result_folder = run_id
    result_prefix = f"fea-results/{run_id}" if run_id else "fea-results/run"

    if fea_object_key:
        try:
            obj_bytes = ctx.studio_get(f"/api/scopes/{enc_scope}/fea/objects/{quote(fea_object_key, safe='/')}")
            fea_obj_meta = json.loads(obj_bytes.decode("utf-8")).get("object")
            if fea_obj_meta:
                fea_obj_revision = int(fea_obj_meta.get("revision") or 1)
                obj_folder = str(fea_obj_meta.get("id") or pathlib.PurePosixPath(fea_object_key).stem)
                result_prefix = f"_fea_objects/{obj_folder}/results"
                if not result_folder:
                    result_folder = obj_folder
        except Exception as exc:
            if not run_id:
                raise ActionError(f"Could not fetch FEA object {fea_object_key!r}: {exc}") from None

    if out_raw:
        # Already confined to the bridge's work root by prepare_params.
        work_root = pathlib.Path(out_raw).expanduser().resolve()
    else:
        # run_id comes from the page and the object's id from the studio: a folder name, never a path.
        work_root = pathlib.Path(tempfile.gettempdir()) / "ada_fea_solve" / _folder_name(result_folder)
    work_root.mkdir(parents=True, exist_ok=True)

    ctx.check_cancelled()
    ctx.progress(f"Fetching FEA setup and volume mesh for {fea_object_key or run_id}...", fraction=0.05)

    setup_doc: dict | None = None
    mesh_path: pathlib.Path | None = None

    if fea_obj_meta and not run_id:
        setup_doc = fea_obj_meta.get("fea_setup") or fea_obj_meta.get("setup")
        if not setup_doc:
            raise ActionError(f"FEA object {fea_object_key!r} has no saved FEA setup.")
        mesh_key = str((fea_obj_meta.get("mesh") or {}).get("key") or "").lstrip("/")
        if not mesh_key:
            raise ActionError(f"FEA object {fea_object_key!r} has no mesh.key.")
        mesh_path = work_root / pathlib.PurePosixPath(mesh_key).name
        try:
            mesh_bytes = ctx.studio_get(f"/api/scopes/{enc_scope}/blobs/{quote(mesh_key, safe='/')}", timeout=180)
            mesh_path.write_bytes(mesh_bytes)
        except Exception as exc:
            raise ActionError(f"Could not fetch mesh {mesh_key!r} from Studio storage: {exc}") from None
    else:
        enc_id = quote(run_id, safe="")
        try:
            setup_bytes = ctx.studio_get(f"/api/dev/partition-feed/runs/{enc_id}/fea-setup")
            setup_doc = json.loads(setup_bytes.decode("utf-8"))
        except Exception as exc:
            if fea_obj_meta and fea_obj_meta.get("fea_setup"):
                setup_doc = fea_obj_meta["fea_setup"]
            else:
                raise ActionError(
                    f"Could not fetch fea_setup.json for {run_id} (save your FEA setup first): {exc}"
                ) from None

        mesh_path = work_root / "mesh.vol.bin"
        try:
            mesh_bytes = ctx.studio_get(f"/api/dev/partition-feed/runs/{enc_id}/mesh.vol.bin", timeout=180)
            mesh_path.write_bytes(mesh_bytes)
        except Exception:
            mesh_path = work_root / "mesh.npz"
            try:
                mesh_bytes = ctx.studio_get(f"/api/dev/partition-feed/runs/{enc_id}/mesh.npz", timeout=180)
                mesh_path.write_bytes(mesh_bytes)
            except Exception as exc:
                raise ActionError(f"Could not fetch mesh.vol.bin or mesh.npz for {run_id}: {exc}") from None

    ctx.check_cancelled()
    ctx.progress("Loading mesh and resolving FEA targets...", fraction=0.12)
    mesh = load_volume_mesh(mesh_path)
    resolved = resolve_setup(mesh, setup_doc)
    if not resolved.bcs:
        raise ActionError("No enabled boundary conditions resolved to mesh nodes.")
    if not resolved.loads:
        raise ActionError("No enabled loads resolved to mesh entities.")

    results: dict = {
        "run_id": run_id or None,
        "fea_object_key": fea_object_key or None,
        "scope": scope,
        "work_dir": str(work_root),
        "nodes": mesh.n_nodes,
        "elements": mesh.n_elements,
        "warnings": resolved.warnings,
    }

    want_abq = solver in ("abaqus", "both", "all")
    want_ca = solver in ("code_aster", "both", "all")
    want_ses = solver in ("sestra", "all")
    n_solvers = int(want_abq) + int(want_ca) + int(want_ses)
    slot = 0.80 / max(n_solvers, 1)
    cursor = 0.14
    new_run_records: list[dict] = []

    if want_abq:
        ctx.check_cancelled()
        base = cursor
        abq = run_abaqus_setup(
            mesh,
            resolved,
            work_root / "abaqus",
            job_name="node_abq",
            cpus=cpus,
            memory_gb=memory_gb,
            hex_type=hex_type,
            progress=lambda msg, frac, b=base: ctx.progress(msg, fraction=b + slot * 0.85 * frac),
        )
        odb_path = pathlib.Path(abq["odb"])
        if upload_results and odb_path.is_file():
            odb_key = f"{result_prefix}/{odb_path.name}"
            ctx.progress(
                f"Uploading {odb_path.name} ({odb_path.stat().st_size / 1e6:.1f} MB) to Studio storage...",
                fraction=base + slot * 0.92,
            )
            up = ctx.studio_upload_file(scope, odb_key, odb_path)
            abq["storage_key"] = up["key"]
            abq["scope"] = up["scope"]
            abq["size_bytes"] = up["size_bytes"]
        results["abaqus"] = abq
        new_run_records.append(_run_record("abaqus", abq, fea_obj_revision, "odb"))
        cursor += slot

    if want_ca:
        ctx.check_cancelled()
        base = cursor
        ca = run_code_aster_setup(
            mesh,
            resolved,
            work_root / "code_aster",
            job_name="node_ca",
            cpus=cpus,
            memory_mb=memory_gb * 1024,
            solver=ca_solver,
            progress=lambda msg, frac, b=base: ctx.progress(msg, fraction=b + slot * 0.85 * frac),
        )
        rmed_path = pathlib.Path(ca["rmed"])
        if upload_results and rmed_path.is_file():
            rmed_key = f"{result_prefix}/{rmed_path.name}"
            ctx.progress(
                f"Uploading {rmed_path.name} ({rmed_path.stat().st_size / 1e6:.1f} MB) to Studio storage...",
                fraction=base + slot * 0.92,
            )
            up = ctx.studio_upload_file(scope, rmed_key, rmed_path)
            ca["storage_key"] = up["key"]
            ca["scope"] = up["scope"]
            ca["size_bytes"] = up["size_bytes"]
        results["code_aster"] = ca
        new_run_records.append(_run_record("code_aster", ca, fea_obj_revision, "rmed"))
        cursor += slot

    if want_ses:
        ctx.check_cancelled()
        base = cursor
        ses = run_sestra_setup(
            mesh,
            resolved,
            work_root / "sestra",
            job_name="node_ses",
            progress=lambda msg, frac, b=base: ctx.progress(msg, fraction=b + slot * 0.85 * frac),
        )
        sin_path = pathlib.Path(ses["sin"])
        if upload_results and sin_path.is_file():
            sin_key = f"{result_prefix}/{sin_path.name}"
            ctx.progress(
                f"Uploading {sin_path.name} ({sin_path.stat().st_size / 1e6:.1f} MB) to Studio storage...",
                fraction=base + slot * 0.92,
            )
            up = ctx.studio_upload_file(scope, sin_key, sin_path)
            ses["storage_key"] = up["key"]
            ses["scope"] = up["scope"]
            ses["size_bytes"] = up["size_bytes"]
        results["sestra"] = ses
        new_run_records.append(_run_record("sestra", ses, fea_obj_revision, "sin"))
        cursor += slot

    # Preserve previously saved solver summaries when adding a single new solver to a run
    if run_id:
        enc_id = quote(run_id, safe="")
        try:
            prev_bytes = ctx.studio_get(f"/api/dev/partition-feed/runs/{enc_id}/fea-solve-summary")
            prev = json.loads(prev_bytes.decode("utf-8"))
            if isinstance(prev, dict):
                for sk in ("abaqus", "code_aster", "sestra"):
                    if sk not in results and isinstance(prev.get(sk), dict):
                        results[sk] = prev[sk]
        except Exception:
            pass

    solved_map = {k: results[k] for k in ("abaqus", "code_aster", "sestra") if k in results}
    if len(solved_map) >= 2:
        results["comparison"] = compare_all_solvers(solved_map)
        if "abaqus" in solved_map and "code_aster" in solved_map and len(solved_map) == 2:
            results["comparison"].update(compare_solver_summaries(solved_map["abaqus"], solved_map["code_aster"]))

    summary_file = work_root / "solve_summary.json"
    summary_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
    results["summary_file"] = str(summary_file)

    if run_id:
        try:
            ctx.studio_request_json(
                "PUT", f"/api/dev/partition-feed/runs/{quote(run_id, safe='')}/fea-solve-summary", results
            )
        except Exception:
            pass

    if fea_object_key and new_run_records:
        try:
            ctx.studio_request_json(
                "POST",
                f"/api/scopes/{enc_scope}/fea/objects",
                {"key": fea_object_key, "append_run": new_run_records},
            )
        except Exception as exc:  # noqa: BLE001 - the results are stored all the same
            from ada_cli._http import error_text

            why = error_text(exc.read().decode("utf-8", "replace")) if isinstance(exc, HTTPError) else str(exc)
            note = f"The solver runs are not listed on {fea_object_key}: {why}"
            results["warnings"] = [*results["warnings"], note]
            ctx.progress(note)

    ctx.progress("FEA solve & result upload completed.", fraction=1.0)
    return results


FEA_SOLVE_ACTION = LocalAction(
    name=ACTION_NAME,
    title="Run FEA Solve (Abaqus / Code_Aster / Sestra)",
    description="Run a linear-static FEA validation solve on a partition run or .adafea object using local Abaqus, Code_Aster, and/or Sestra.",
    params_schema=PARAMS_SCHEMA,
    run=_run_fea_solve,
)
