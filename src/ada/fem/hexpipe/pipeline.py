"""End-to-end hexpipe pipeline: input reconstruction, partitioning, meshing, and refine loop.

All CAD geometry flows through :class:`~ada.fem.hexpipe.geom.facade.Kernel`; gmsh is used only
inside :func:`~ada.fem.hexpipe.mesh.mesher.mesh_cells`. This module performs no direct environment
reads and no unsolicited disk I/O (feed/STEP/GLB publishing lives in :mod:`.report`).
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Sequence

import numpy as np

from .adjust.coplanar import snap_coplanar
from .adjust.geomops import apply_geom_ops
from .adjust.journal import JournalDocument, JournalPlan, apply_journal, latest_feedback
from .adjust.vcrevice import fill_vcrevices
from .config import HexPipeConfig
from .conform.interfaces import check_interfaces, interface_summary
from .geom.facade import Kernel
from .input.build import DefeatureOptions, OutlineOptions, build_bodies
from .input.reconstruct import ReconstructResult, reconstruct_input
from .input.snaps import default_defeature_options, short_name
from .input.welds import build_welds
from .mesh.mesher import HexMesh, mesh_cells
from .models import (
    Adjustment,
    AdjustmentStatus,
    Body,
    BodyKind,
    Cell,
    Interface,
    PlateCells,
    PlateSpec,
    RefineRound,
    RunResult,
    SolidSpec,
    WeldSpec,
)
from .partition.rules.mirror import find_mirror_pairs
from .partition.scheduler import PartitionRun, _Pool, default_procs, partition
from .store import FeedStore


@dataclass
class PipelineOutput:
    """Full in-memory output of :func:`run`, bundling the typed :class:`RunResult` with the
    CAD-level artifacts consumed by :mod:`ada.fem.hexpipe.report`."""

    result: RunResult
    bodies: dict[str, Body]
    raw_bodies: dict[str, str | None]
    body_records: list[dict[str, Any]]
    partition: PartitionRun
    mesh: HexMesh | None = None
    reconstruct: ReconstructResult | None = None
    interface_map: dict[tuple[str, str], dict[str, Any]] = field(default_factory=dict)
    journal_plan: JournalPlan | None = None
    journal_run_id: str | None = None
    excludes_echo: list[dict[str, Any]] = field(default_factory=list)
    raw_adjustments: list[dict[str, Any]] = field(default_factory=list)
    timings: dict[str, float] = field(default_factory=dict)
    refine_history: list[dict[str, Any]] = field(default_factory=list)
    vcrevices: dict[str, Any] | None = None
    geom_ops_done: dict[str, Any] | None = None
    specs: dict[str, PlateSpec | SolidSpec] = field(default_factory=dict)


def _base_name(name: str) -> str:
    return re.sub(r"_s\d+$", "", name)


def filter_excludes(
    plates: Sequence[PlateSpec],
    solids: Sequence[SolidSpec],
    excludes: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None,
) -> tuple[dict[str, str], list[dict[str, Any]]]:
    """Resolve an ``ada.hexpipe/excludes@1`` document (or entry list) against ``plates`` and
    ``solids``. Returns ``({body_name: reason}, echo_entries)``."""
    if not excludes:
        return {}, []
    entries = list(excludes.get("entries", ())) if isinstance(excludes, Mapping) else list(excludes)
    all_names = [p.name for p in plates] + [s.name for s in solids]
    base = {n: _base_name(n) for n in all_names}
    excluded: dict[str, str] = {}
    echo: list[dict[str, Any]] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        match = str(entry.get("match") or "name")
        val = entry.get("value")
        reason = str(entry.get("reason") or "")
        hits: list[str] = []
        note = ""
        if match == "prefix":
            pref = str(val or "").strip("/")
            hits = [n for n in all_names if pref and base[n].strip("/").startswith(pref)]
        elif match == "name":
            target = str(val or "").strip("/")
            hits = [n for n in all_names if target and (base[n].strip("/") == target or short_name(base[n]) == target)]
        elif match == "cell_locator":
            note = "cell_locator exclude requires resolving against the referenced run"
        for h in hits:
            excluded[h] = reason
        row = {
            **dict(entry),
            "resolved": sorted({short_name(base[n]) for n in hits}),
            "matched": bool(hits),
        }
        if note:
            row["note"] = note
        echo.append(row)
    return excluded, echo


def _resolve_journal(
    journal: JournalPlan | FeedStore | Sequence | None,
) -> tuple[JournalPlan | None, str | None]:
    if journal is None:
        return None, None
    if isinstance(journal, JournalPlan):
        return journal, None
    if isinstance(journal, FeedStore):
        rid, docs = latest_feedback(journal)
        gops = journal.read_geom_ops()
        all_docs: list[tuple[str, Any]] = list(docs)
        if gops:
            all_docs.append(("geom_ops.json", gops))
        return (apply_journal(all_docs) if all_docs else None), rid
    if isinstance(journal, Sequence) and not isinstance(journal, (str, bytes)):
        if not journal:
            return None, None
        first = journal[0]
        if isinstance(first, JournalDocument):
            return apply_journal(journal), None
        if isinstance(first, tuple) and len(first) == 2:
            return apply_journal(journal), None
        # bare list of op dicts
        return apply_journal([("journal", list(journal))]), None
    raise TypeError(f"unsupported journal input: {type(journal).__name__}")


def _plane_cuts_from_plan(plan: JournalPlan | None) -> list[dict[str, Any]]:
    if plan is None:
        return []
    out: list[dict[str, Any]] = []
    for pc in plan.plane_cuts:
        locs: list[list[float]] = []
        unresolved = 0
        for ref in pc.cells:
            if ref.locator is not None:
                locs.append([float(x) for x in ref.locator])
            else:
                unresolved += 1
        out.append(
            {
                "feature": pc.id,
                "method": pc.method or "point_normal",
                "point": None if pc.point is None else [float(x) for x in pc.point],
                "normal": None if pc.normal is None else [float(x) for x in pc.normal],
                "points": None if not pc.points else [[float(x) for x in p] for p in pc.points],
                "edge": pc.params.get("edge"),
                "cells": locs,
                "unresolved": unresolved,
            }
        )
    return out


def _removed_from_plan(plan: JournalPlan | None) -> list[dict[str, Any]]:
    if plan is None:
        return []
    return [
        {
            "feature": fr.feature,
            "locator": [float(x) for x in fr.locator],
            "normal": None if fr.normal is None else [float(x) for x in fr.normal],
            "cells": list(fr.cells),
        }
        for fr in plan.face_removals
    ]


def _dict_to_adjustment(d: Mapping[str, Any], default_stage: str = "reconstruct") -> Adjustment:
    loc = d.get("locator")
    loc_t = tuple(float(x) for x in loc) if isinstance(loc, (list, tuple)) and len(loc) == 3 else None
    bodies_raw = d.get("bodies") or (() if d.get("body") is None else (d.get("body"),))
    bodies = tuple(str(b) for b in bodies_raw) if isinstance(bodies_raw, (list, tuple)) else (str(bodies_raw),)
    raw_status = str(d.get("status") or "applied").lower()
    status_map = {
        "applied": AdjustmentStatus.APPLIED,
        "skipped": AdjustmentStatus.SKIPPED,
        "vetoed": AdjustmentStatus.VETOED,
        "failed": AdjustmentStatus.FAILED,
        "refused": AdjustmentStatus.SKIPPED,
    }
    status = status_map.get(raw_status, AdjustmentStatus.APPLIED)
    max_move = d.get("max_move") if d.get("max_move") is not None else d.get("max_dev")
    vol_delta = d.get("volume_delta") if d.get("volume_delta") is not None else d.get("dvol")
    return Adjustment(
        kind=str(d.get("kind") or d.get("op") or "adjustment"),
        stage=str(d.get("stage") or d.get("source") or default_stage),
        bodies=bodies,
        locator=loc_t,
        max_move=None if max_move is None else float(max_move),
        volume_delta=None if vol_delta is None else float(vol_delta),
        status=status,
        reason=str(d.get("reason") or d.get("why") or ""),
        feature=None if d.get("feature") is None else str(d.get("feature")),
        algorithm=None if d.get("algorithm") is None else str(d.get("algorithm")),
    )


def _mirror_pairs(kernel: Kernel, cell_breps: Mapping[str, str], cfg: HexPipeConfig) -> list[dict[str, Any]]:
    if not cfg.partition.mirror or len(cell_breps) < 2:
        return []
    bk = kernel.backend
    verts: dict[str, np.ndarray] = {}
    vols: dict[str, float] = {}
    for name in sorted(cell_breps):
        shapes = kernel.cells_from_brep(cell_breps[name])
        if not shapes:
            continue
        mp = kernel.mass_props(shapes)
        vols[name] = float(np.sum(mp.volumes))
        pts = [p for s in shapes for p in bk.vertex_points(s)]
        if pts:
            verts[name] = np.asarray(pts, float).reshape(-1, 3)
    return find_mirror_pairs(
        verts,
        vols,
        tol=cfg.partition.mirror_tol,
        near=cfg.partition.mirror_near,
        feature=cfg.partition.mirror_feature,
    )


def _group_refine_cuts(cuts: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for c in cuts:
        plate = c.get("plate")
        if plate:
            grouped.setdefault(str(plate), []).append(dict(c))
    return grouped


def _plate_cells(
    kernel: Kernel,
    part: PartitionRun,
    mesh: HexMesh | None,
) -> tuple[PlateCells, ...]:
    outcomes = {}
    if mesh is not None:
        mrep = mesh.report()
        outcomes = {int(c.cell): c for c in mrep.cells}
    out: list[PlateCells] = []
    cid = 0
    for body in sorted(part.cells):
        brep = part.cells[body]
        shapes = kernel.cells_from_brep(brep)
        if not shapes:
            out.append(PlateCells(body=body, cells=(), state_ref=brep))
            continue
        mp = kernel.mass_props(shapes)
        pts = kernel.cell_samples(shapes)
        cells: list[Cell] = []
        for i in range(len(shapes)):
            oc = outcomes.get(cid)
            cells.append(
                Cell(
                    id=str(cid),
                    body=body,
                    locator=tuple(float(x) for x in pts[i]),
                    volume=float(mp.volumes[i]),
                    centroid=tuple(float(x) for x in mp.centroids[i]),
                    technique=oc.technique if oc is not None else None,
                    reason=oc.reason if (oc is not None and oc.reason) else None,
                )
            )
            cid += 1
        out.append(PlateCells(body=body, cells=tuple(cells), state_ref=brep))
    return tuple(out)


def _volume_of_brep(kernel: Kernel, brep: str | None) -> float:
    if not brep:
        return 0.0
    try:
        shapes = kernel.cells_from_brep(brep)
        if not shapes:
            return 0.0
        return float(np.sum(kernel.mass_props(shapes).volumes))
    except Exception:
        try:
            sh = kernel.from_brep([brep])[0]
            return float(np.sum(kernel.mass_props([sh]).volumes))
        except Exception:
            return 0.0


def _body_accounting(
    kernel: Kernel,
    all_plates: Sequence[PlateSpec],
    all_solids: Sequence[SolidSpec],
    raw_breps: Mapping[str, str | None],
    built_breps: Mapping[str, str],
    fused_breps: Mapping[str, str],
    part: PartitionRun,
    mesh: HexMesh | None,
    excluded: Mapping[str, str],
    build_reasons: Mapping[str, str],
) -> list[dict[str, Any]]:
    spec_info = {p.name: ("plate", float(p.thickness)) for p in all_plates}
    spec_info.update({s.name: (str((s.metadata or {}).get("type", "solid")), None) for s in all_solids})
    all_names = [p.name for p in all_plates] + [s.name for s in all_solids]
    weld_names = [n for n in built_breps if n not in spec_info]  # built in the run: no input volume
    spec_info.update({n: ("weld", None) for n in weld_names})
    all_names += weld_names

    vp: dict[str, float] = {}
    vm: dict[str, float] = {}
    nc: dict[str, int] = {}
    meshed_ids = set(mesh.stats.get("meshed_cell_ids") or ()) if mesh is not None else set()
    if mesh is not None:
        for mc in mesh.cells:
            root = mc.body.split(":kink")[0].split("+")[0]
            vp[root] = vp.get(root, 0.0) + float(mc.volume)
            nc[root] = nc.get(root, 0) + 1
            if mc.id in meshed_ids:
                vm[root] = vm.get(root, 0.0) + float(mc.volume)
    else:
        for bname, vol in part.volume.items():
            root = bname.split(":kink")[0].split("+")[0]
            vp[root] = vp.get(root, 0.0) + float(vol)
            nc[root] = nc.get(root, 0) + int(part.count.get(bname, 0))

    rows: list[dict[str, Any]] = []
    for name in all_names:
        v0 = _volume_of_brep(kernel, (built_breps if name in weld_names else raw_breps).get(name)) or None
        stages = {
            "built": _volume_of_brep(kernel, built_breps.get(name)),
            "fused": _volume_of_brep(kernel, fused_breps.get(name)),
            "partition": vp.get(name, 0.0),
            "meshed": vm.get(name, 0.0),
        }
        rel = {k: (v / v0 if v0 else None) for k, v in stages.items()}
        if name in excluded:
            status = "excluded"
            why = excluded[name]
        elif not built_breps.get(name):
            status = "dropped"
            why = build_reasons.get(name, "dropped at build")
        else:
            status = "ok"
            why = ""
        flags: list[str] = []
        if status == "ok":
            for k in ("built", "fused", "partition"):
                if not rel[k]:
                    flags.append(f"lost at {k}")
                    break
                if abs(rel[k] - 1.0) > 1e-3:
                    flags.append(f"{k} {100.0 * (rel[k] - 1.0):+.2f}%")
        kind, thickness = spec_info.get(name, ("solid", None))
        rows.append(
            {
                "name": name,
                "short": short_name(name),
                "status": status,
                "why": why,
                "kind": kind,
                "thickness": thickness,
                "source_volume": v0,
                "rel": rel,
                "cells": nc.get(name, 0),
                "flags": flags,
            }
        )
    return rows


def run(
    plates: Sequence[PlateSpec],
    solids: Sequence[SolidSpec] = (),
    cfg: HexPipeConfig | None = None,
    *,
    kernel: Kernel | str | None = None,
    journal: JournalPlan | FeedStore | Sequence | None = None,
    excludes: Mapping[str, Any] | Sequence[Mapping[str, Any]] | None = None,
    subset: Sequence[str] | None = None,
    mesh: bool = True,
    inp_path: str | Path | None = None,
    procs: int | None = None,
    welds: Sequence[WeldSpec] = (),
) -> PipelineOutput:
    """Run the full hexpipe pipeline on ``plates`` and ``solids``:

    1. Filter ``excludes`` and optional ``subset``; build raw input bodies for volume accounting.
    2. Reconstruct (``cfg.reconstruct.input == "reconstructed"``) or build as-given bodies (with
       optional geometry ops, V-crevice fill, and coplanar face snap); ``welds`` are built on the
       adjusted bodies. One whose two bodies are not both in the run is left out and recorded.
    3. Partition every body into sweepable conformal cells (:func:`.partition.scheduler.partition`).
    4. Mesh the cells (:func:`.mesh.mesher.mesh_cells`), then iterate up to ``cfg.refine.rounds``
       refinement passes using the mesher's refusal cut proposals, keeping the best meshed volume
       fraction (continuing up to ``cfg.refine.patience`` non-improving rounds within
       ``cfg.refine.seconds``).
    5. Run the strict interface check and per-body volume accounting.
    """
    cfg = cfg or HexPipeConfig()
    k = kernel if isinstance(kernel, Kernel) else Kernel(kernel if kernel is not None else cfg.kernel.backend)
    timings: dict[str, float] = {}
    t_all = time.perf_counter()

    # Excludes + subset filtering
    if excludes is None and isinstance(journal, FeedStore):
        excludes = journal.read_excludes()
    excluded, excludes_echo = filter_excludes(plates, solids, excludes)

    all_plates = list(plates)
    all_solids = list(solids)
    if subset is not None:
        sub_set = {str(s) for s in subset}
        all_plates = [p for p in all_plates if p.name in sub_set or short_name(p.name) in sub_set]
        all_solids = [s for s in all_solids if s.name in sub_set or short_name(s.name) in sub_set]

    active_plates = [p for p in all_plates if p.name not in excluded]
    active_solids = [s for s in all_solids if s.name not in excluded]

    in_run = {b.name for b in (*active_plates, *active_solids)}
    active_welds = [w for w in welds if w.plate in in_run and w.onto in in_run]

    plan, journal_run_id = _resolve_journal(journal)

    # Raw (un-defeatured) input build for accounting and input_all exports
    t0 = time.perf_counter()
    raw_build = build_bodies(
        k,
        all_plates,
        all_solids,
        DefeatureOptions(outline=OutlineOptions(negative_radius="center")),
    )
    raw_breps: dict[str, str | None] = {b.name: b.shape_brep for b in raw_build.bodies}
    timings["raw_build"] = round(time.perf_counter() - t0, 3)

    # Input stage: reconstructed vs as-given
    t0 = time.perf_counter()
    rc_res: ReconstructResult | None = None
    raw_adjustments: list[dict[str, Any]] = []
    typed_adjustments: list[Adjustment] = []
    extend_planes: list[dict[str, Any]] = []
    geom_ops_done: dict[str, Any] | None = None
    vcrevice_stats: dict[str, Any] | None = None
    build_reasons: dict[str, str] = {}
    for w in welds:
        if w not in active_welds:
            skipped = {
                "kind": "weld_built",
                "status": "skipped",
                "bodies": [w.name, short_name(w.plate), short_name(w.onto)],
                "why": "not both of its bodies are in this run",
            }
            raw_adjustments.append(skipped)
            typed_adjustments.append(_dict_to_adjustment(skipped, default_stage="reconstruct"))

    if cfg.reconstruct.input == "reconstructed":
        rc_res = reconstruct_input(active_plates, active_solids, k, cfg, plan=plan, welds=active_welds)
        bodies_map = {b.name: b for b in rc_res.bodies}
        built_breps = dict(rc_res.body_breps)
        start_cells = dict(rc_res.cell_breps)
        extend_planes = list(rc_res.extend_planes)
        geom_ops_done = {"records": list(rc_res.geom_ops_records), "extend_planes": list(rc_res.extend_planes)}
        for a in rc_res.adjustments:
            d = dict(a)
            d.setdefault("source", "reconstruction")
            raw_adjustments.append(d)
            typed_adjustments.append(_dict_to_adjustment(d, default_stage="reconstruct"))
        timings["reconstruct"] = round(time.perf_counter() - t0, 3)
    else:
        dfo = default_defeature_options(cfg.reconstruct)
        built = build_bodies(k, active_plates, active_solids, dfo)
        bodies_map = {b.name: b for b in built.bodies}
        built_breps = {b.name: b.shape_brep for b in built.bodies if b.shape_brep}
        for it in built.items:
            if "fail" in str(it.get("what", "")).lower() or "drop" in str(it.get("what", "")).lower():
                build_reasons[str(it.get("body", ""))] = f"{it.get('what')}: {str(it.get('why', ''))[:120]}"
        if plan and plan.geom_ops:
            gops_dicts = [o.to_dict() for o in plan.geom_ops]
            built_breps, g_recs, extend_planes = apply_geom_ops(k, built_breps, gops_dicts)
            geom_ops_done = {"records": list(g_recs), "extend_planes": list(extend_planes)}
            for gr in g_recs:
                raw_adjustments.append(dict(gr, source="journal"))
                typed_adjustments.append(_dict_to_adjustment(gr, default_stage="journal"))
        if cfg.conform.vcrevice_fill and len(built_breps) >= 2:
            fills = [tuple(float(x) for x in f) for f in plan.fills] if plan else ()
            vetoes = [tuple(float(x) for x in v.locator) for v in plan.vetoes] if plan else ()
            built_breps, v_recs = fill_vcrevices(k, built_breps, forced=fills, vetoed=vetoes)
            vcrevice_stats = {"records": list(v_recs)}
        if cfg.adjust.coplanar_snap and len(built_breps) >= 2:
            cop = snap_coplanar(built_breps, kernel=k, cfg=cfg)
            if cop.changed:
                built_breps = {n: k.backend.serialize(s) for n, s in cop.shapes.items()}
            for adj in cop.adjustments:
                typed_adjustments.append(adj)
                raw_adjustments.append(adj.to_dict())
        if active_welds:
            built_welds, built_breps = build_welds(k, active_welds, active_plates, built_breps)
            for bw in built_welds:
                for nm in bw.parts:
                    bodies_map[nm] = Body(name=nm, kind=BodyKind.SOLID, sweep_dir=bw.direction)
                for rec in bw.records:
                    raw_adjustments.append(rec)
                    typed_adjustments.append(_dict_to_adjustment(rec, default_stage="reconstruct"))
        bodies_map = {n: bodies_map[n].replace(shape_brep=built_breps[n]) for n in built_breps if n in bodies_map}
        start_cells = {
            n: k.cells_to_brep(k.backend.solids(k.from_brep([brep])[0]) or k.from_brep([brep]))
            for n, brep in built_breps.items()
        }
        timings["build"] = round(time.perf_counter() - t0, 3)

    dirs = {n: bodies_map[n].sweep_dir for n in start_cells if n in bodies_map}
    # Auto-detect natural extrusion/prism sweep directions for SolidSpec bodies without an explicit
    # sweep_dir so sweep_loop / mesher_loop can partition them cleanly along their prism axis.
    # Prefer the un-imprinted reconstructed solid (before neighbour imprints differentiate the caps).
    missing_dirs = [n for n, d in dirs.items() if d is None and n in start_cells]
    if missing_dirs:
        from .classify.prism import best_prism
        from .classify.topology import CellTopology

        for n in missing_dirs:
            brep_src = built_breps.get(n) or start_cells[n]
            shs = k.cells_from_brep(brep_src)
            if not shs:
                continue
            main_s = max(shs, key=lambda x: float(k.backend.volume(x)))
            try:
                tp_s = CellTopology.from_dict(k.cell_topology([main_s], [0]))
                pr = best_prism(tp_s, 0, face_dirs=max(int(cfg.classify.dirs), 12), topo_fallback=True)
                if pr.caps_match and float(np.linalg.norm(pr.d)) > 0.5:
                    u = np.asarray(pr.d, float)
                    u /= np.linalg.norm(u)
                    dirs[n] = (float(u[0]), float(u[1]), float(u[2]))
            except Exception:  # noqa: BLE001 - leave None on non-prismatic solids
                pass
    thickness = {
        n: bodies_map[n].thickness for n in start_cells if n in bodies_map and bodies_map[n].thickness is not None
    }
    vetoed_locs = [list(v.locator) for v in plan.vetoes] if plan else []
    plane_cuts = _plane_cuts_from_plan(plan)
    removed_faces = _removed_from_plan(plan)

    # Mirror pairs
    mirror_pairs = _mirror_pairs(k, start_cells, cfg)

    # Reuse one worker pool across round 0 and all refine rounds so Windows workers spawn once.
    n_procs = default_procs(cfg) if procs is None else int(procs)
    part_pool = _Pool(k, cfg, n_procs) if (mesh and int(cfg.refine.rounds) > 0 and n_procs > 1) else None
    try:
        # Round 0: partition (+ optional mesh)
        t0 = time.perf_counter()
        best_part = partition(
            start_cells,
            kernel=k,
            cfg=cfg,
            dirs=dirs,
            planes=extend_planes,
            plane_cuts=plane_cuts,
            removed=removed_faces,
            mirror_pairs=mirror_pairs,
            start=(cfg.reconstruct.input == "reconstructed"),
            fresh=True,
            vetoed=vetoed_locs,
            procs=procs,
            pool=part_pool,
        )
        t_part0 = time.perf_counter() - t0
        timings["partition"] = round(t_part0, 3)

        best_mesh: HexMesh | None = None
        rounds: list[RefineRound] = []
        refine_history: list[dict[str, Any]] = []
        kept_round = 0

        if mesh and best_part.cells:
            # Run intermediate refine rounds at linear order (order=1) with pure-hex fallback
            # (sharp-corner SJ acceptance + bevel fallback directions, never tet_fallback) so
            # refine only proposes cuts for cells that genuinely cannot be hex/wedge meshed, and
            # defer second-order elevation + .inp export to the kept final mesh.
            defer_order2 = cfg.mesh.order == 2 and int(cfg.refine.rounds) > 0
            iter_mesh_ov: dict[str, Any] = {}
            if defer_order2:
                iter_mesh_ov["order"] = 1
            if cfg.mesh.tet_fallback and int(cfg.refine.rounds) > 0:
                iter_mesh_ov["tet_fallback"] = False
            mesh_cfg_iter = cfg.replace(mesh=iter_mesh_ov) if iter_mesh_ov else cfg
            iter_hex_fb = int(cfg.refine.rounds) > 0 and (
                0.0 < cfg.mesh.sharp_corner_min_sj < cfg.mesh.min_scaled_jacobian
            )
            t0 = time.perf_counter()
            mesh_dirs = {n: d for n, d in dirs.items() if d is not None}
            best_mesh = mesh_cells(
                best_part.cells,
                kernel=k,
                cfg=mesh_cfg_iter,
                dirs=mesh_dirs,
                thickness=thickness,
                vetoed=vetoed_locs,
                inp_path=None if defer_order2 else inp_path,
                final_fallback=iter_hex_fb,
            )
            t_mesh0 = time.perf_counter() - t0
            timings["mesh"] = round(t_mesh0, 3)

            f0 = best_mesh.meshed_fraction
            n_cells0 = sum(best_part.count.values())
            rounds.append(
                RefineRound(
                    round=0,
                    meshed_fraction=f0,
                    cells=n_cells0,
                    adopted=True,
                    partition_seconds=round(t_part0, 2),
                    mesh_seconds=round(t_mesh0, 2),
                )
            )
            refine_history.append(
                {
                    "round": 0,
                    "meshed": f0,
                    "cells": n_cells0,
                    "adopted": True,
                    "partition_seconds": round(t_part0, 2),
                    "mesh_seconds": round(t_mesh0, 2),
                }
            )

            # Refine loop: best-of adoption with patience and time budget
            t_ref = time.perf_counter()
            cur_part, cur_mesh = best_part, best_mesh
            non_improving = 0
            for rd in range(1, int(cfg.refine.rounds) + 1):
                proposals = list(cur_mesh.stats.get("refine_cuts") or ())
                if not proposals or (cfg.refine.seconds > 0 and time.perf_counter() - t_ref > cfg.refine.seconds):
                    break
                by_body = _group_refine_cuts(proposals)
                if not by_body:
                    break
                tp_start = time.perf_counter()
                try:
                    part2 = partition(
                        cur_part.cells,
                        kernel=k,
                        cfg=cfg,
                        dirs=dirs,
                        rank=best_part.rank,
                        removed=removed_faces,
                        mirror_pairs=mirror_pairs,
                        refine=by_body,
                        start=True,
                        fresh=False,
                        vetoed=vetoed_locs,
                        procs=procs,
                        pool=part_pool,
                    )
                    tp = time.perf_counter() - tp_start
                    tm_start = time.perf_counter()
                    mesh2 = mesh_cells(
                        part2.cells,
                        kernel=k,
                        cfg=mesh_cfg_iter,
                        dirs=mesh_dirs,
                        thickness=thickness,
                        vetoed=vetoed_locs,
                        final_fallback=iter_hex_fb,
                    )
                    tm = time.perf_counter() - tm_start
                except Exception as exc:  # noqa: BLE001 - refine failure keeps the best round
                    refine_history.append({"round": rd, "failed": f"{type(exc).__name__}: {str(exc)[:200]}"})
                    break

                f1 = mesh2.meshed_fraction
                adopted = f1 > best_mesh.meshed_fraction
                n_cells2 = sum(part2.count.values())
                rounds.append(
                    RefineRound(
                        round=rd,
                        meshed_fraction=f1,
                        cells=n_cells2,
                        adopted=adopted,
                        partition_seconds=round(tp, 2),
                        mesh_seconds=round(tm, 2),
                    )
                )
                refine_history.append(
                    {
                        "round": rd,
                        "asked": len(proposals),
                        "meshed": f1,
                        "cells": n_cells2,
                        "adopted": adopted,
                        "partition_seconds": round(tp, 2),
                        "mesh_seconds": round(tm, 2),
                    }
                )
                cur_part, cur_mesh = part2, mesh2
                if adopted:
                    best_part, best_mesh = part2, mesh2
                    kept_round = rd
                    non_improving = 0
                    timings["partition"] = round(timings["partition"] + tp, 3)
                    timings["mesh"] = round(timings["mesh"] + tm, 3)
                    if inp_path is not None and not defer_order2:
                        from .mesh.export import write_inp

                        write_inp(best_mesh, inp_path)
                else:
                    non_improving += 1
                    if non_improving > int(cfg.refine.patience):
                        break
            has_unmeshed = best_mesh is not None and len(best_mesh.stats.get("meshed_cell_ids", ())) < len(
                best_mesh.cells
            )
            use_final_fallback = has_unmeshed and (
                cfg.mesh.tet_fallback or 0.0 < cfg.mesh.sharp_corner_min_sj < cfg.mesh.min_scaled_jacobian
            )
            if use_final_fallback:
                t_fb = time.perf_counter()
                fb_cfg = cfg.replace(mesh={"refine_cuts": False})
                fb_mesh = mesh_cells(
                    best_part.cells,
                    kernel=k,
                    cfg=fb_cfg,
                    dirs=mesh_dirs,
                    thickness=thickness,
                    vetoed=vetoed_locs,
                    inp_path=inp_path,
                    final_fallback=True,
                )
                if fb_mesh.meshed_fraction >= best_mesh.meshed_fraction:
                    best_mesh = fb_mesh
                elif defer_order2 and best_mesh.blocks:
                    from .mesh.export import SECOND, raise_order, write_inp

                    best_mesh.node_ids, best_mesh.nodes, best_mesh.blocks = raise_order(
                        best_mesh.node_ids, best_mesh.nodes, best_mesh.blocks, None
                    )
                    best_mesh.stats["elements"] = {kk: int(len(vv[0])) for kk, vv in best_mesh.blocks.items()}
                    if isinstance(best_mesh.stats.get("by_type"), dict):
                        best_mesh.stats["by_type"] = {
                            SECOND.get(kk, kk): vv for kk, vv in best_mesh.stats["by_type"].items()
                        }
                    if inp_path is not None:
                        write_inp(best_mesh, inp_path)
                timings["final_fallback"] = round(time.perf_counter() - t_fb, 3)
            elif defer_order2 and best_mesh is not None and best_mesh.blocks:
                from .mesh.export import SECOND, raise_order, write_inp

                t_o2 = time.perf_counter()
                best_mesh.node_ids, best_mesh.nodes, best_mesh.blocks = raise_order(
                    best_mesh.node_ids, best_mesh.nodes, best_mesh.blocks, None
                )
                best_mesh.stats["elements"] = {kk: int(len(vv[0])) for kk, vv in best_mesh.blocks.items()}
                if isinstance(best_mesh.stats.get("by_type"), dict):
                    best_mesh.stats["by_type"] = {
                        SECOND.get(kk, kk): vv for kk, vv in best_mesh.stats["by_type"].items()
                    }
                if inp_path is not None:
                    write_inp(best_mesh, inp_path)
                timings["raise_order"] = round(time.perf_counter() - t_o2, 3)
            elif defer_order2 and inp_path is not None and best_mesh is not None:
                from .mesh.export import write_inp

                write_inp(best_mesh, inp_path)
            timings["refine"] = round(time.perf_counter() - t_ref, 3)
            best_mesh.stats["refine_rounds"] = refine_history
            best_mesh.stats["seconds"] = round(timings["mesh"], 2)
    finally:
        if part_pool is not None:
            part_pool.close()

    # Strict interface check on kept partition
    t0 = time.perf_counter()
    iface_map = check_interfaces(k, best_part.cells, cfg.conform.fuzzy) if best_part.cells else {}
    iface_sum = interface_summary(iface_map)
    best_part.stats["interfaces"] = iface_sum["interfaces"]
    best_part.stats["interfaces_mismatched"] = iface_sum["mismatched"]
    best_part.stats["interfaces_matched"] = iface_sum["interfaces"] - iface_sum["mismatched"]
    interfaces = tuple(
        Interface(
            a=a,
            b=b,
            matched=(info["mismatched"] == 0),
            detail=f"matched={info['matched']}, mismatched={info['mismatched']}",
        )
        for (a, b), info in sorted(iface_map.items())
    )
    timings["interfaces"] = round(time.perf_counter() - t0, 3)

    # Typed RunResult + per-body accounting
    plate_cells = _plate_cells(k, best_part, best_mesh)
    body_records = _body_accounting(
        k,
        all_plates,
        all_solids,
        raw_breps,
        built_breps,
        start_cells,
        best_part,
        best_mesh,
        excluded,
        build_reasons,
    )
    timings["total"] = round(time.perf_counter() - t_all, 3)

    result = RunResult(
        cells=plate_cells,
        interfaces=interfaces,
        adjustments=tuple(typed_adjustments),
        mesh=best_mesh.report() if best_mesh is not None else None,
        rounds=tuple(rounds),
        kept_round=kept_round,
        config=cfg.to_dict(),
    )
    return PipelineOutput(
        result=result,
        bodies=bodies_map,
        raw_bodies=raw_breps,
        specs={s.name: s for s in (*plates, *solids)},
        body_records=body_records,
        partition=best_part,
        mesh=best_mesh,
        reconstruct=rc_res,
        interface_map=iface_map,
        journal_plan=plan,
        journal_run_id=journal_run_id,
        excludes_echo=excludes_echo,
        raw_adjustments=raw_adjustments,
        timings=timings,
        refine_history=refine_history,
        vcrevices=vcrevice_stats,
        geom_ops_done=geom_ops_done,
    )


__all__ = ["PipelineOutput", "filter_excludes", "run"]
