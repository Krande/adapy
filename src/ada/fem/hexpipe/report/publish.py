"""Publish a hexpipe run to a :class:`~ada.fem.hexpipe.store.FeedStore`.

Produces the contract files read by :mod:`ada.comms.rest.partition_feed` and ADA Studio's
partition view: ``partition.json``, ``topo.glb``, ``input.glb``, ``input.step``,
``input_regularised.step`` / ``.json``, ``input_all.step`` / ``.json``, ``mesh.npz``, ``mesh.glb``,
``mesh.vol.bin``, ``report.json`` (annotated via :mod:`ada.comms.rest.partition_trace`), and
``DONE`` written last.
"""

from __future__ import annotations

import datetime as _dt
import json
import tempfile
import time
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any, Mapping

from ada.cadit.topo_glb import PARTITION_SCHEMA, assign_input_ids, write_topo_glb
from ada.config import logger

from ..classify.cell_classify import classify_cell, topology_cell
from ..config import HexPipeConfig
from ..geom.facade import Kernel
from ..input.condition import condition_solid
from ..input.snaps import short_name
from ..models import SolidSpec
from ..pipeline import PipelineOutput
from ..store import FeedStore
from .glb import (
    cells_topology_from_kernel,
    input_glb_bytes,
    mesh_glb_bytes,
    mesh_npz_bytes,
    mesh_vol_bytes,
)
from .step import bodies_step_bytes, export_nonmanifold_partition, product_bases
from .validity import validate_run_steps

TOPOLOGY_DOC_SCHEMA = "ada.hexpipe/topology@1"
REPORT_SCHEMA = "ada.hexpipe/run-report@1"


def make_run_id(tag: str) -> str:
    """UTC timestamped run identifier ``YYYYMMDD-HHMMSS_<tag>``."""
    stamp = _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%d-%H%M%S")
    clean = "".join(ch if (ch.isalnum() or ch in "._-") else "_" for ch in (tag or "run")).strip("._-") or "run"
    return f"{stamp}_{clean}"


def _input_topo_glb_bytes(kernel: Kernel, body_breps: Mapping[str, str | None]) -> bytes | None:
    """Build an ``ada.topo@1`` GLB for a set of unfused bodies (one cell per body with stable ids)."""
    bk = kernel.backend
    shapes: list = []
    names: list[str] = []
    for name in sorted(body_breps):
        brep = body_breps[name]
        if not brep:
            continue
        try:
            sh = bk.deserialize_brep(brep)
            sols = bk.solids(sh)
            if not sols:
                continue
            shapes.append(sols[0] if len(sols) == 1 else sh)
            names.append(name)
        except Exception:  # noqa: BLE001
            continue
    if not shapes:
        return None
    topo = cells_topology_from_kernel(kernel, shapes)
    ordered_names = [names[int(c["partition_id"])] for c in topo["cells"]]
    assign_input_ids(topo, ordered_names)
    with tempfile.TemporaryDirectory(prefix="hexpipe_input_topo_") as tmpdir:
        glb_path = Path(tmpdir) / "input_topo.glb"
        write_topo_glb(topo, glb_path)
        return glb_path.read_bytes()


def _cell_shapes_and_meta(kernel: Kernel, output: PipelineOutput) -> tuple[list, list[dict[str, Any]]]:
    shapes: list = []
    meta: list[dict[str, Any]] = []
    cid = 0
    for body in sorted(output.partition.cells):
        brep = output.partition.cells[body]
        c_shapes = kernel.cells_from_brep(brep)
        b_obj = output.bodies.get(body)
        sdir = list(b_obj.sweep_dir) if (b_obj and b_obj.sweep_dir is not None) else None
        thick = float(b_obj.thickness) if (b_obj and b_obj.thickness is not None) else None
        for sh in c_shapes:
            shapes.append(sh)
            meta.append(
                {
                    "id": cid,
                    "body": body,
                    "sweep_dir": sdir,
                    "thickness": thick,
                }
            )
            cid += 1
    return shapes, meta


def _cell_statuses(
    cell_meta: list[dict[str, Any]],
    output: PipelineOutput,
) -> dict[int, tuple[str, str]]:
    out: dict[int, tuple[str, str]] = {}
    if output.mesh is None:
        for m in cell_meta:
            out[m["id"]] = ("sweep" if m["sweep_dir"] is not None else "not sweepable", "")
        return out
    mrep = output.mesh.report()
    by_id = {int(c.cell): c for c in mrep.cells}
    meshed_ids = set(output.mesh.stats.get("meshed_cell_ids") or ())
    topo_ids = set(output.mesh.stats.get("topo_sweep_cell_ids") or ())
    for m in cell_meta:
        cid = m["id"]
        oc = by_id.get(cid)
        why = oc.reason if oc is not None else ""
        if cid in meshed_ids or (oc is not None and oc.outcome == "meshed"):
            out[cid] = ("sweep", "")
        elif cid in topo_ids:
            out[cid] = ("free", f"sweepable, mesh rejected: {why}" if why else "sweepable, mesh rejected")
        else:
            out[cid] = ("not sweepable", why)
    return out


def _mesh_interfaces_list(
    topo_table: Mapping[str, Any],
    statuses: Mapping[int, tuple[str, str]],
    output: PipelineOutput,
    id_map: Mapping[int, int],
) -> list[dict[str, Any]]:
    if output.mesh is None:
        return []
    mstats = output.mesh.stats or {}
    imc = mstats.get("interface_mesh_check")
    if not isinstance(imc, Mapping):
        return []
    bad: dict[tuple[int, int], tuple[int, str]] = {}
    for pair_key, count in (imc.get("bad_pairs") or {}).items():
        if isinstance(pair_key, (list, tuple)) and len(pair_key) == 2:
            a, b = id_map.get(int(pair_key[0]), int(pair_key[0])), id_map.get(int(pair_key[1]), int(pair_key[1]))
            bad[(min(a, b), max(a, b))] = (int(count), "")
    meshed = {cid for cid, (st, _) in statuses.items() if st == "sweep"}
    pairs: dict[tuple[int, int], list[int]] = {}
    for f in topo_table.get("faces", ()):
        fcells = f.get("cells") or []
        if len(fcells) != 2:
            continue
        a, b = int(fcells[0]), int(fcells[1])
        if a in meshed and b in meshed:
            pairs.setdefault((min(a, b), max(a, b)), []).append(int(f["id"]))
    out: list[dict[str, Any]] = []
    for pair, faces in sorted(pairs.items()):
        n_free, why = bad.get(pair, (0, ""))
        out.append(
            {
                "cells": list(pair),
                "face": faces[0] if len(faces) == 1 else faces,
                "status": "mismatch" if n_free else "ok",
                "free_faces": n_free,
                "reason": why,
            }
        )
    return out


def build_partition_doc(
    output: PipelineOutput,
    topo: Mapping[str, Any],
    cell_meta: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[int, int], dict[int, tuple[str, str]]]:
    """Assemble the ``ada.hexpipe/partition@1`` document with unified topology cell IDs and
    ``classify_cell`` annotations. Returns ``(partition_doc, orig_to_topo_id, status_by_topo_id)``."""
    statuses_orig = _cell_statuses(cell_meta, output)
    meta_by_orig = {m["id"]: m for m in cell_meta}

    # Map original partition ID -> dense 0-based topology ID
    p2t: dict[int, int] = {}
    for tid, tc in enumerate(topo.get("cells", ())):
        pid = tc.get("partition_id")
        if pid is not None:
            p2t[int(pid)] = tid
    if len(p2t) != len(cell_meta):
        p2t = {m["id"]: m["id"] for m in cell_meta}

    status_by_tid = {p2t[orig]: st for orig, st in statuses_orig.items() if orig in p2t}
    orig_of_tid = {tid: orig for orig, tid in p2t.items()}

    topo_doc: dict[str, Any] = {
        "schema": TOPOLOGY_DOC_SCHEMA,
        "ids": "dense, 0-based, sorted by locator (as ada.topo@1)",
        "cells": [
            {
                "id": i,
                "point": c["point"],
                "partition_id": i,
                "partition_id_orig": orig_of_tid.get(i, c.get("partition_id")),
                "faces": sorted(fid for fid, _ in c.get("faces", ())),
            }
            for i, c in enumerate(topo.get("cells", ()))
        ],
        "faces": [
            {
                k: f.get(k)
                for k in (
                    "id",
                    "cells",
                    "point",
                    "normal",
                    "edges",
                    "surface",
                    "plane",
                    "normal_at_point",
                    "point_exact",
                )
            }
            for f in topo.get("faces", ())
        ],
        "edges": [{k: e[k] for k in ("id", "faces", "mid", "verts")} for e in topo.get("edges", ())],
        "vertices": list(topo.get("vertices", ())),
    }

    # Annotate topology cells with classify_cell (spec v3)
    mesh_cfg = output.result.config.get("mesh") or {}
    cmesh = None
    if mesh_cfg.get("element_size"):
        cmesh = {
            "element_size": float(mesh_cfg["element_size"]),
            "layer_size": mesh_cfg.get("layer_size"),
            "min_layers": int(mesh_cfg.get("min_layers") or 2),
            "merge_tol": float(mesh_cfg.get("vt") or 0.001),
        }
    for tc in topo_doc["cells"]:
        orig = orig_of_tid.get(tc["id"])
        hint = meta_by_orig[orig]["sweep_dir"] if orig in meta_by_orig else None
        try:
            tc["class"] = classify_cell(topology_cell(topo_doc, tc["id"], hint, cmesh))
        except Exception as exc:  # noqa: BLE001
            tc["class"] = {"technique": "free_tet", "permitted": ["free_tet"], "reasons": [str(exc)[:80]]}

    # Build cells list in unified topology ID order
    cells_doc: list[dict[str, Any]] = []
    for tid, tc in enumerate(topo.get("cells", ())):
        orig = orig_of_tid.get(tid, tid)
        m = meta_by_orig.get(orig, {"body": "", "sweep_dir": None, "thickness": None})
        st_label, why = status_by_tid.get(tid, ("not sweepable", ""))
        cells_doc.append(
            {
                "id": tid,
                "topo_id": tid,
                "partition_id": orig,
                "sources": [m["body"]] if m["body"] else [],
                "point": tc["point"],
                "centroid": tc["centroid"],
                "volume": float(tc["volume"]),
                "sweep_dir": m["sweep_dir"],
                "thickness": m["thickness"],
                "meshed": st_label == "sweep" and output.mesh is not None,
                "technique": "sweep" if st_label == "sweep" else "not_meshed",
                "reason": "" if st_label == "sweep" else why,
            }
        )

    sources_doc: dict[str, dict[str, Any]] = {}
    for name, b in sorted(output.bodies.items()):
        rec: dict[str, Any] = {
            "kind": b.kind.value,
            "sweep_dir": list(b.sweep_dir) if b.sweep_dir is not None else None,
            "thickness": b.thickness,
            "brep": output.raw_bodies.get(name) or b.shape_brep,
        }
        if output.reconstruct is not None and name in output.reconstruct.body_breps:
            rec["brep_regularised"] = output.reconstruct.body_breps[name]
        sources_doc[name] = rec

    doc = {
        "schema": PARTITION_SCHEMA,
        "cells": cells_doc,
        "sources": sources_doc,
        "topology": topo_doc,
        "cuts": list(output.partition.stats.get("cuts") or ()),
        "technique_source": "mesh" if output.mesh is not None else "partition",
        "options": output.result.config,
    }
    return doc, p2t, status_by_tid


def build_report_doc(
    output: PipelineOutput,
    run_id: str,
    tag: str,
    *,
    partition_doc: Mapping[str, Any],
    statuses: Mapping[int, tuple[str, str]],
    id_map: Mapping[int, int],
    topo_table: Mapping[str, Any] | None = None,
    step_log: Mapping[str, Any] | None = None,
    input_validity: Mapping[str, Any] | None = None,
    scope_kind: str = "full",
) -> dict[str, Any]:
    """Assemble and trace-annotate the ``ada.hexpipe/run-report@1`` document."""
    cells_doc = list(partition_doc.get("cells") or ())
    tot_vol = sum(float(c.get("volume") or 0.0) for c in cells_doc) or 1.0
    by_status: dict[str, list] = defaultdict(lambda: [0, 0.0])
    for c in cells_doc:
        st_label = statuses.get(int(c["id"]), ("not sweepable", ""))[0]
        by_status[st_label][0] += 1
        by_status[st_label][1] += float(c.get("volume") or 0.0) / tot_vol

    mstats = dict(output.mesh.stats) if output.mesh is not None else {}
    pstats = dict(output.partition.stats)
    coverage = mstats.get("meshed_volume_fraction")
    if coverage is None:
        coverage = by_status["sweep"][1] if "sweep" in by_status else 0.0

    # Bodies & scope
    body_names = sorted({r.get("short") or r.get("name") for r in output.body_records}) or sorted(
        {short_name(n) for n in output.bodies}
    )
    elig_names = (
        sorted({r.get("short") or r.get("name") for r in output.body_records if r.get("status") != "excluded"})
        or body_names
    )

    # Algorithm trace records: adjustments + cuts + conform + mesh
    adj_list = [dict(a) for a in output.raw_adjustments]
    cuts_list = [dict(c) for c in (pstats.get("cuts") or ())]
    conform_list: list[dict[str, Any]] = []
    for imp in pstats.get("imprints") or ():
        if isinstance(imp, Mapping):
            conform_list.append(dict(imp))
    mesh_records = [dict(r) for r in (output.mesh.records if output.mesh is not None else ())]

    stages: list[dict[str, Any]] = []
    if output.reconstruct is not None:
        rc_ok = not bool((output.reconstruct.checks or {}).get("lost_contacts"))
        stages.append(
            {
                "stage": "reconstruct",
                "ok": rc_ok,
                "message": f"{len(output.reconstruct.adjustments)} adjustment(s)",
                "stats": output.reconstruct.checks,
            }
        )
    stages.append(
        {
            "stage": "partition",
            "ok": int(pstats.get("interfaces_mismatched") or 0) == 0,
            "message": f"{len(cells_doc)} cell(s), {pstats.get('interfaces_mismatched', 0)} mismatched interface(s)",
            "stats": {
                k: pstats[k]
                for k in ("interfaces", "interfaces_matched", "interfaces_mismatched", "phase_seconds")
                if k in pstats
            },
        }
    )
    if output.mesh is not None:
        stages.append(
            {
                "stage": "mesh",
                "ok": bool(coverage and coverage > 0.0),
                "message": f"{100.0 * float(coverage):.2f}% meshed ({mstats.get('elements', 0)} elements)",
                "stats": {
                    k: mstats[k]
                    for k in ("cells", "meshed_cells", "meshed_volume_fraction", "elements", "hex_fraction")
                    if k in mstats
                },
            }
        )

    report: dict[str, Any] = {
        "schema": REPORT_SCHEMA,
        "run_id": run_id,
        "tag": tag,
        "input": output.result.config.get("reconstruct", {}).get("input", "reconstructed"),
        "coverage": float(coverage),
        "stages": stages,
        "coverage_detail": {
            "by_status": {k: {"cells": v[0], "volume_fraction": v[1]} for k, v in by_status.items()},
            "meshed_volume_fraction": mstats.get("meshed_volume_fraction"),
        },
        "interfaces": {
            "interfaces": pstats.get("interfaces", len(output.interface_map)),
            "interfaces_matched": pstats.get("interfaces_matched", 0),
            "interfaces_mismatched": pstats.get("interfaces_mismatched", 0),
        },
        "mesh_interfaces": (
            _mesh_interfaces_list(topo_table, statuses, output, id_map) if topo_table is not None else []
        ),
        "mesh_interfaces_summary": mstats.get("interface_mesh_check"),
        "quality": {k: mstats.get(k) for k in ("hex20", "elements") if k in mstats},
        "cells": [
            {
                "id": c["id"],
                "sources": c["sources"],
                "status": statuses.get(int(c["id"]), ("not sweepable", ""))[0],
                "reason": statuses.get(int(c["id"]), ("not sweepable", ""))[1],
                "volume": c["volume"],
                "point": c["point"],
            }
            for c in cells_doc
        ],
        "bodies": output.body_records,
        "excludes": output.excludes_echo or None,
        "scope": {
            "kind": scope_kind,
            "bodies": body_names,
            "n_bodies": len(body_names),
            "n_input_bodies": len(body_names),
            "n_eligible_bodies": len(elig_names),
            "eligible_bodies": elig_names,
        },
        "frame": {"units": "m", "origin_world": [0.0, 0.0, 0.0], "axes": "identity"},
        "topo": {
            "build": (topo_table or {}).get("build"),
            "unresolved": len((topo_table or {}).get("unresolved") or ()),
        },
        "technique_source": "mesh" if output.mesh is not None else "partition",
        "adjustments": adj_list,
        "adjustments_summary": {
            "count": len(adj_list),
            "by_kind": dict(Counter(str(a.get("kind")) for a in adj_list)),
            "largest_move": max(
                (float(a.get("max_move") or a.get("max_dev") or 0.0) for a in adj_list),
                default=0.0,
            ),
            "total_volume_delta": float(sum(float(a.get("volume_delta") or a.get("dvol") or 0.0) for a in adj_list)),
        },
        "cuts": cuts_list,
        "conform": conform_list,
        "mesh": mesh_records,
        "refine_rounds": output.refine_history,
        "timings": dict(output.timings),
    }
    if output.reconstruct is not None:
        report["reconstruction"] = {
            k: output.reconstruct.report[k]
            for k in ("tolerances", "per_plate", "checks", "seconds")
            if k in output.reconstruct.report
        }
    if output.geom_ops_done is not None:
        report["geom_ops"] = output.geom_ops_done
    if output.vcrevices is not None:
        report["vcrevices"] = output.vcrevices
    if output.journal_plan is not None:
        report["journal_applied"] = {
            "run": output.journal_run_id,
            "entries": [
                {
                    "file": r.file,
                    "feature": r.feature,
                    "op": r.op,
                    "status": r.status,
                    "stage": r.stage,
                    "why": r.why,
                }
                for r in output.journal_plan.rows
            ],
        }
    if step_log is not None:
        report["step_writer"] = step_log
    if input_validity is not None:
        report["input_validity"] = input_validity
    from ada.comms.rest.partition_trace import annotate_report

    return annotate_report(report)


def _step_not_written(run_id: str, name: str, writer: str, why: object) -> dict[str, Any]:
    """The record of an input STEP file of a run that could not be written, with a warning in the log: the run is
    done without it, and its input cannot be downloaded."""
    logger.warning("partition run %s: %s is not written: %s", run_id, name, why)
    return {"writer": writer, "error": str(why)[:200]}


def _why_no_step(rec: Mapping[str, Any]) -> str:
    """Why the export with the record ``rec`` gave no file, with the first bodies it could not write."""
    bodies = [f"{f['name']}: {f['why']}" for f in rec.get("failed", ())]
    return "; ".join([str(rec.get("why")), *bodies[:5]])


def publish_run(
    output: PipelineOutput,
    store: FeedStore,
    tag: str,
    *,
    kernel: Kernel | str | None = None,
    run_id: str | None = None,
    write_step: bool = True,
    write_glb: bool = True,
    validate_step: bool = False,
    step_unit: str = "m",
    step_names: str = "short",
    scope_kind: str = "full",
) -> dict[str, Any]:
    """Write all contract files of ``output`` to ``store`` and finish the run (``DONE`` last).

    Returns ``{"run_id": str, "files": list[str], "report": dict}``.
    """
    t0 = time.perf_counter()
    cfg_backend = output.result.config.get("kernel", {}).get("backend", "adacpp")
    k = kernel if isinstance(kernel, Kernel) else Kernel(kernel if kernel is not None else cfg_backend)
    rid = run_id or make_run_id(tag)
    written: list[str] = []

    def _put(name: str, data: bytes) -> None:
        store.put_run_file(rid, name, data)
        written.append(name)

    # 1. Cell topology + partition.json + topo.glb
    t_topo = time.perf_counter()
    cell_shapes, cell_meta = _cell_shapes_and_meta(k, output)
    topo = cells_topology_from_kernel(k, cell_shapes, [m["id"] for m in cell_meta])
    output.timings["tessellation_seconds"] = round(time.perf_counter() - t_topo, 2)

    part_doc, id_map, statuses = build_partition_doc(output, topo, cell_meta)
    _put("partition.json", json.dumps(part_doc, default=float).encode("utf-8"))

    topo_table: dict[str, Any] | None = None
    if write_glb and topo["cells"]:
        t_glb = time.perf_counter()
        with tempfile.TemporaryDirectory(prefix="hexpipe_topo_") as tmpdir:
            glb_path = Path(tmpdir) / "topo.glb"
            topo_table = write_topo_glb(topo, glb_path, partition=part_doc)
            _put("topo.glb", glb_path.read_bytes())
        output.timings["topo_glb_seconds"] = round(time.perf_counter() - t_glb, 2)

    # 2. Mesh artifacts: mesh.npz, mesh.glb, mesh.vol.bin
    if output.mesh is not None and len(output.mesh.nodes):
        _put("mesh.npz", mesh_npz_bytes(output.mesh, cell_id_map=id_map))
        if write_glb:
            _put("mesh.glb", mesh_glb_bytes(output.mesh, f"{tag} mesh", cell_id_map=id_map))
        _put(
            "mesh.vol.bin",
            mesh_vol_bytes(output.mesh, build=(topo_table or {}).get("build"), cell_id_map=id_map),
        )

    # 3. input.glb + input_topo.glb (raw input) and input_adjusted.glb + input_adjusted_topo.glb (healed input)
    if write_glb and output.raw_bodies:
        _put("input.glb", input_glb_bytes(k, output.raw_bodies, output.body_records, tag))
        itopo = _input_topo_glb_bytes(k, output.raw_bodies)
        if itopo is not None:
            _put("input_topo.glb", itopo)
    reg_breps = (
        (output.reconstruct.resolved_body_breps or output.reconstruct.body_breps)
        if output.reconstruct is not None
        else {}
    )
    if write_glb and reg_breps:
        _put(
            "input_adjusted.glb",
            input_glb_bytes(k, reg_breps, output.body_records, f"{tag} adjusted"),
        )
        atopo = _input_topo_glb_bytes(k, reg_breps)
        if atopo is not None:
            _put("input_adjusted_topo.glb", atopo)

    # 4. STEP exports via CadBackend
    step_files_log: dict[str, Any] = {}
    step_bytes_map: dict[str, bytes] = {}
    if write_step:
        all_names = list(output.bodies) + list(output.raw_bodies)
        bases = product_bases(all_names, step_names)
        specs = output.specs
        cfg = HexPipeConfig.from_dict(output.result.config)

        def _given(name: str, brep: str) -> str:
            """The body as given; a solid with a bad tolerance as the run conditioned it, because a STEP
            reader rebuilds such a body as another one and the whole file would be refused for it."""
            if not isinstance(specs.get(name), SolidSpec):
                return brep
            try:
                return condition_solid(k, name, brep, cfg)[0]
            except Exception:  # noqa: BLE001 - the writer below says what is wrong with the body
                return brep

        # input.step (active input bodies)
        active_src = {
            n: _given(n, output.raw_bodies.get(n) or b.shape_brep)
            for n, b in sorted(output.bodies.items())
            if (output.raw_bodies.get(n) or b.shape_brep)
        }
        if active_src:
            try:
                data, rec = bodies_step_bytes(
                    k,
                    active_src,
                    unit=step_unit,
                    names_mode=step_names,
                    bases=bases,
                    members=specs,
                    full_members=not reg_breps,
                )
                if data is None:
                    _step_not_written(rid, "input.step", k.name, _why_no_step(rec))
                else:
                    _put("input.step", data)
                    step_bytes_map["input.step"] = data
                step_files_log["input.step"] = {kk: vv for kk, vv in rec.items() if kk not in ("solids", "ok")}
            except Exception as exc:  # noqa: BLE001
                step_files_log["input.step"] = _step_not_written(rid, "input.step", k.name, exc)

        # input_regularised.step + input_regularised.json (overlap-free bodies when resolved)
        if reg_breps:
            try:
                data, rec = bodies_step_bytes(
                    k,
                    reg_breps,
                    unit=step_unit,
                    names_mode=step_names,
                    bases=bases,
                    solids_only=True,
                    members=specs,
                    full_members=False,
                )
                if data is None:
                    _step_not_written(rid, "input_regularised.step", k.name, _why_no_step(rec))
                else:
                    _put("input_regularised.step", data)
                    step_bytes_map["input_regularised.step"] = data
                    idx_doc = {
                        "note": "solids of input_regularised.step in file order; node-local metres",
                        "step_unit": rec.get("unit", step_unit),
                        "bodies": [
                            {
                                "index": s["index"],
                                "name": s["name"],
                                "short": short_name(s["name"]),
                                "product": s["product"],
                                "volume": s["volume"],
                                "centroid": s["centroid"],
                            }
                            for s in rec.get("solids", ())
                        ],
                    }
                    _put("input_regularised.json", json.dumps(idx_doc, indent=1).encode("utf-8"))
                step_files_log["input_regularised.step"] = {
                    kk: vv for kk, vv in rec.items() if kk not in ("solids", "ok")
                }
            except Exception as exc:  # noqa: BLE001
                step_files_log["input_regularised.step"] = _step_not_written(rid, "input_regularised.step", k.name, exc)

        # partition.step + partition.sat (glued non-manifold compound / ACIS cellular topology of all partitioned cells)
        if output.partition.cells:
            try:
                with tempfile.TemporaryDirectory(prefix="hexpipe_part_step_") as tmpdir:
                    p_step = Path(tmpdir) / "partition.step"
                    p_sat = Path(tmpdir) / "partition.sat"
                    rec = export_nonmanifold_partition(
                        k, output.partition.cells, step_path=p_step, sat_path=p_sat, unit=step_unit
                    )
                    if p_step.is_file():
                        _put("partition.step", p_step.read_bytes())
                    if p_sat.is_file():
                        _put("partition.sat", p_sat.read_bytes())
                    step_files_log["partition.step"] = {kk: vv for kk, vv in rec.items() if kk not in ("brep", "ok")}
            except Exception as exc:  # noqa: BLE001
                step_files_log["partition.step"] = {"writer": k.name, "error": str(exc)[:200]}

        # input_all.step + input_all.json
        if output.raw_bodies:
            ex_map = {str(r["name"]): (r.get("status") == "excluded") for r in output.body_records}
            present = {n: _given(n, br) for n, br in output.raw_bodies.items() if br}
            missing = [
                {
                    "name": str(r["name"]),
                    "excluded": bool(r.get("status") == "excluded"),
                    "why": str(r.get("why") or r.get("status") or ""),
                }
                for r in output.body_records
                if not output.raw_bodies.get(str(r["name"]))
            ]
            if present:
                try:
                    data, rec = bodies_step_bytes(
                        k,
                        present,
                        unit=step_unit,
                        names_mode=step_names,
                        bases=bases,
                        solids_only=True,
                        members=specs,
                    )
                    if data is None:
                        _step_not_written(rid, "input_all.step", k.name, _why_no_step(rec))
                    else:
                        _put("input_all.step", data)
                        step_bytes_map["input_all.step"] = data
                        missing.extend(
                            {"name": f["name"], "excluded": ex_map.get(f["name"], False), "why": f["why"]}
                            for f in rec.get("failed", ())
                        )
                        all_doc = {
                            "bodies": [
                                {
                                    "index": i,
                                    "name": s["name"],
                                    "excluded": ex_map.get(s["name"], False),
                                }
                                for i, s in enumerate(rec.get("solids", ()))
                            ],
                            "unit": "m",
                            "step_unit": rec.get("unit", step_unit),
                            "missing": missing,
                        }
                        _put("input_all.json", json.dumps(all_doc, indent=1).encode("utf-8"))
                    step_files_log["input_all.step"] = {kk: vv for kk, vv in rec.items() if kk not in ("solids", "ok")}
                except Exception as exc:  # noqa: BLE001
                    step_files_log["input_all.step"] = _step_not_written(rid, "input_all.step", k.name, exc)

    step_log = {
        "requested": k.name,
        "unit": step_unit,
        "names": step_names,
        "writer": k.name,
        "files": step_files_log,
    }

    # 5. Optional input_validity@2 gate
    validity_doc: dict[str, Any] | None = None
    if validate_step and step_bytes_map:
        with tempfile.TemporaryDirectory(prefix="hexpipe_val_") as tmpdir:
            tdir = Path(tmpdir)
            for fname, fbytes in step_bytes_map.items():
                (tdir / fname).write_bytes(fbytes)
            validity_doc = validate_run_steps(k, tdir, files=tuple(step_bytes_map))

    # 6. report.json + DONE
    output.timings["publish_seconds"] = round(time.perf_counter() - t0, 2)
    report_doc = build_report_doc(
        output,
        rid,
        tag,
        partition_doc=part_doc,
        statuses=statuses,
        id_map=id_map,
        topo_table=topo_table,
        step_log=step_log if write_step else None,
        input_validity=validity_doc,
        scope_kind=scope_kind,
    )
    _put("report.json", json.dumps(report_doc, indent=1, default=float).encode("utf-8"))
    store.finish_run(rid)
    return {"run_id": rid, "files": sorted(written), "report": report_doc}


__all__ = [
    "REPORT_SCHEMA",
    "TOPOLOGY_DOC_SCHEMA",
    "build_partition_doc",
    "build_report_doc",
    "make_run_id",
    "publish_run",
]
