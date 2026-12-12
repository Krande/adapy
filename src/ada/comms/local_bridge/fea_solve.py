"""Built-in ``ada.fea.solve`` local-bridge action: run Abaqus and/or Code_Aster locally for a
partition run + FEA Setup document fetched from the connected ADA Studio instance.
"""

from __future__ import annotations

import json
import pathlib
import tempfile
from urllib.parse import quote

from .actions import ActionContext, ActionError, LocalAction

ACTION_NAME = "ada.fea.solve"

PARAMS_SCHEMA: dict = {
    "type": "object",
    "required": ["run_id"],
    "properties": {
        "studio_url": {"type": "string"},
        "run_id": {"type": "string", "minLength": 1},
        "scope": {"type": "string", "default": "shared"},
        "upload_results": {"type": "boolean", "default": True},
        "solver": {"type": "string", "enum": ["abaqus", "code_aster", "both"], "default": "both"},
        "cpus": {"type": "integer", "minimum": 1, "maximum": 64, "default": 8},
        "memory_gb": {"type": "integer", "minimum": 2, "maximum": 256, "default": 32},
        "hex_type": {"type": "string", "enum": ["C3D20R", "C3D20"], "default": "C3D20R"},
        "ca_solver": {"type": "string", "enum": ["MUMPS", "GCPC", "MULT_FRONT"], "default": "MUMPS"},
        "output_dir": {"type": "string", "default": ""},
    },
    "additionalProperties": False,
}


def _run_fea_solve(params: dict, ctx: ActionContext) -> dict:
    from ada.fem.hexpipe.solve import (
        compare_solver_summaries,
        load_volume_mesh,
        resolve_setup,
        run_abaqus_setup,
        run_code_aster_setup,
    )

    run_id = str(params["run_id"]).strip()
    scope = str(params.get("scope") or "shared").strip() or "shared"
    upload_results = bool(params.get("upload_results", True))
    solver = str(params.get("solver", "both"))
    cpus = int(params.get("cpus", 8))
    memory_gb = int(params.get("memory_gb", 32))
    hex_type = str(params.get("hex_type", "C3D20R"))
    ca_solver = str(params.get("ca_solver", "MUMPS"))
    out_raw = str(params.get("output_dir") or "").strip()

    if out_raw:
        work_root = pathlib.Path(out_raw).expanduser().resolve()
    else:
        work_root = pathlib.Path(tempfile.gettempdir()) / "ada_fea_solve" / run_id
    work_root.mkdir(parents=True, exist_ok=True)

    ctx.check_cancelled()
    ctx.progress(f"Fetching fea_setup.json and volume mesh for {run_id}...", fraction=0.05)

    enc_id = quote(run_id, safe="")
    try:
        setup_bytes = ctx.studio_get(f"/api/dev/partition-feed/runs/{enc_id}/fea-setup")
    except Exception as exc:
        raise ActionError(f"Could not fetch fea_setup.json for {run_id} (save your FEA setup first): {exc}") from None
    setup_doc = json.loads(setup_bytes.decode("utf-8"))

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
        "run_id": run_id,
        "scope": scope,
        "work_dir": str(work_root),
        "nodes": mesh.n_nodes,
        "elements": mesh.n_elements,
        "warnings": resolved.warnings,
    }

    if solver in ("abaqus", "both"):
        ctx.check_cancelled()
        abq = run_abaqus_setup(
            mesh,
            resolved,
            work_root / "abaqus",
            job_name="node_abq",
            cpus=cpus,
            memory_gb=memory_gb,
            hex_type=hex_type,
            progress=lambda msg, frac: ctx.progress(msg, fraction=0.15 + 0.30 * frac),
        )
        odb_path = pathlib.Path(abq["odb"])
        if upload_results and odb_path.is_file():
            odb_key = f"fea-results/{run_id}/{odb_path.name}"
            ctx.progress(f"Uploading {odb_path.name} ({odb_path.stat().st_size / 1e6:.1f} MB) to Studio storage...", fraction=0.48)
            up = ctx.studio_upload_file(scope, odb_key, odb_path)
            abq["storage_key"] = up["key"]
            abq["scope"] = up["scope"]
            abq["size_bytes"] = up["size_bytes"]
        results["abaqus"] = abq

    if solver in ("code_aster", "both"):
        ctx.check_cancelled()
        ca = run_code_aster_setup(
            mesh,
            resolved,
            work_root / "code_aster",
            job_name="node_ca",
            cpus=cpus,
            memory_mb=memory_gb * 1024,
            solver=ca_solver,
            progress=lambda msg, frac: ctx.progress(msg, fraction=0.52 + 0.35 * frac),
        )
        rmed_path = pathlib.Path(ca["rmed"])
        if upload_results and rmed_path.is_file():
            rmed_key = f"fea-results/{run_id}/{rmed_path.name}"
            ctx.progress(f"Uploading {rmed_path.name} ({rmed_path.stat().st_size / 1e6:.1f} MB) to Studio storage...", fraction=0.92)
            up = ctx.studio_upload_file(scope, rmed_key, rmed_path)
            ca["storage_key"] = up["key"]
            ca["scope"] = up["scope"]
            ca["size_bytes"] = up["size_bytes"]
        results["code_aster"] = ca

    if "abaqus" in results and "code_aster" in results:
        results["comparison"] = compare_solver_summaries(results["abaqus"], results["code_aster"])

    summary_file = work_root / "solve_summary.json"
    summary_file.write_text(json.dumps(results, indent=2), encoding="utf-8")
    results["summary_file"] = str(summary_file)
    try:
        ctx.studio_request_json("PUT", f"/api/dev/partition-feed/runs/{enc_id}/fea-solve-summary", results)
    except Exception:
        pass
    ctx.progress("FEA solve & result upload completed.", fraction=1.0)
    return results


FEA_SOLVE_ACTION = LocalAction(
    name=ACTION_NAME,
    title="Run FEA Solve (Abaqus / Code_Aster)",
    description="Run a linear-static FEA validation solve on the current partition run using local Abaqus and/or Code_Aster.",
    params_schema=PARAMS_SCHEMA,
    run=_run_fea_solve,
)
