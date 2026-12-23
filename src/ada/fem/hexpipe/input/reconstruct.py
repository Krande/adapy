"""Input reconstruction orchestrator: spec-level snaps & projections -> solid build ->
faceted arc refit -> solid conditioning -> body-level journal geometry ops -> one-part fuse ->
contact preservation check.

All geometry operations run through :class:`~ada.fem.hexpipe.geom.facade.Kernel`. No files are
read or written here; callers (pipeline, CLI, tests) own persistence.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Sequence

import numpy as np

from ..adjust.coplanar import snap_coplanar
from ..adjust.journal import GEOM_OP_KINDS, PROJECTION_KINDS, JournalPlan
from ..adjust.vcrevice import fill_vcrevices
from ..config import HexPipeConfig
from ..geom.facade import Kernel
from ..models import Body, BodyKind, PlateSpec, SolidSpec, WeldSpec
from .assemble import single_part
from .build import build_bodies
from .condition import condition_inputs, join_split
from .contacts import contact_check
from .overlaps import kink_trim
from .projections import (
    angled_projections,
    edge_align,
    journal_body_ops,
    journal_spec_ops,
)
from .refit import faceted, fit_exact
from .snaps import (
    PlateFrame,
    ReconstructState,
    WorkPlate,
    cleanup_outlines,
    default_defeature_options,
    footprint,
    orientation_snaps,
    plane_snaps,
    short_name,
    tee_projections,
    vertex_snaps,
)
from .solid_align import (
    align_end_faces_to_neighbors,
    flush_boundary_plane_trim,
    project_plates_to_solids,
    snap_plate_arcs_to_solids,
    snap_plate_edges_to_solids,
    snap_plate_vertices_to_solids,
    trim_plates_against_solids,
    trim_tangent_micro_facets,
)
from .welds import build_welds


@dataclass
class ReconstructResult:
    """In-memory output of :func:`reconstruct_input`."""

    plates: list[PlateSpec]
    bodies: list[Body]
    body_breps: dict[str, str]
    cell_breps: dict[str, str]
    resolved_body_breps: dict[str, str] = field(default_factory=dict)
    adjustments: list[dict] = field(default_factory=list)
    checks: dict = field(default_factory=dict)
    geom_ops_records: list[dict] = field(default_factory=list)
    extend_planes: list[dict] = field(default_factory=list)
    report: dict = field(default_factory=dict)


def _as_op_dicts(ops, allowed_kinds: tuple[str, ...]) -> list[dict]:
    out = []
    for o in ops or ():
        d = o.to_dict() if hasattr(o, "to_dict") else dict(o)
        if d.get("op") in allowed_kinds and d.get("enabled", True):
            out.append(d)
    return out


def reconstruct_specs(
    plates: Sequence[PlateSpec],
    cfg: HexPipeConfig | None = None,
    *,
    kernel: Kernel | None = None,
    projections: Sequence = (),
    geom_ops: Sequence = (),
    vetoes: Sequence[tuple[str, ...]] = (),
    snap_vetoed: Sequence = (),
    solids: Sequence[SolidSpec] = (),
) -> tuple[list[PlateSpec], list[dict], ReconstructState]:
    """Run all spec-level adjustments on deep working copies of ``plates``."""
    cfg = cfg or HexPipeConfig()
    P = {p.name: WorkPlate.from_spec(p) for p in plates}
    P0 = {p.name: WorkPlate.from_spec(p) for p in plates}
    names = list(P)
    F = {n: PlateFrame(P[n]) for n in names}
    vol0 = {n: float(footprint(P[n]).area) * P[n].thickness for n in names}
    state = ReconstructState(
        P=P,
        P0=P0,
        F=F,
        names=names,
        vol0=vol0,
        vetoes=[tuple(v) for v in vetoes],
        snap_vetoed=[np.asarray(v, float) for v in snap_vetoed],
        journal_ops=_as_op_dicts(geom_ops, GEOM_OP_KINDS),
    )
    proj_ops = _as_op_dicts(projections, PROJECTION_KINDS)

    orientation_snaps(state, kernel, cfg, solids)
    moved: set[str] = set()
    journal_spec_ops(state, cfg, final=False, moved=moved)
    plane_snaps(state, cfg, moved=moved)
    tee_projections(state, cfg)
    edge_align(state, cfg, proj_ops)
    n_adj = len(state.adj)
    angled_projections(state, kernel, cfg, proj_ops)
    if state.zshift or any(
        x_["kind"] in ("angled_projection", "kink_extension") and not x_.get("status") for x_ in state.adj[n_adj:]
    ):
        moved_ = {
            n_
            for x_ in state.adj[n_adj:]
            if x_["kind"] in ("angled_projection", "kink_extension") and not x_.get("status")
            for n_ in names
            if short_name(n_) in x_["bodies"]
        } | set(state.zshift)
        tee_projections(state, cfg, only=moved_)
    vertex_snaps(state, cfg)
    cleanup_outlines(state, cfg)
    journal_spec_ops(state, cfg, final=True)
    return [P[n].to_spec() for n in names], list(state.adj), state


def _cutter_fix_records(recs: list[dict]) -> list[dict]:
    out = []
    for r in recs:
        a = {
            "kind": r["kind"],
            "bodies": [short_name(r["body"])],
            "max_move": r.get("max_move", 0.0),
            "locator": r.get("locator"),
            "why": r.get("why", ""),
        }
        for k in ("status", "volume_delta", "translation", "cutter", "faces"):
            if k in r:
                a[k] = r[k]
        out.append(a)
    return out


def reconstruct_input(
    plates: Sequence[PlateSpec],
    solids: Sequence[SolidSpec],
    kernel: Kernel,
    cfg: HexPipeConfig | None = None,
    *,
    plan: JournalPlan | None = None,
    projections: Sequence = (),
    geom_ops: Sequence = (),
    vetoes: Sequence[tuple[str, ...]] = (),
    snap_vetoed: Sequence = (),
    welds: Sequence[WeldSpec] = (),
) -> ReconstructResult:
    """Full input reconstruction: specs -> built bodies -> refit/condition/journal -> one-part fuse -> contact check."""
    cfg = cfg or HexPipeConfig()
    rc = cfg.reconstruct
    bk = kernel.backend

    if plan is not None:
        projections = list(projections) + list(plan.projections)
        geom_ops = list(geom_ops) + list(plan.geom_ops)
        snap_vetoed = list(snap_vetoed) + [v.locator for v in plan.vetoes]

    t0 = time.perf_counter()
    new_plates, _spec_adj, state = reconstruct_specs(
        plates,
        cfg,
        kernel=kernel,
        projections=projections,
        geom_ops=geom_ops,
        vetoes=vetoes,
        snap_vetoed=snap_vetoed,
        solids=solids,
    )
    t1 = time.perf_counter()

    opts = default_defeature_options(rc)
    b0 = build_bodies(kernel, list(plates), list(solids), opts)
    v0 = {b.name: float(bk.volume(bk.deserialize_brep(b.shape_brep))) for b in b0.bodies if b.shape_brep}

    # Build and condition solids FIRST so plate outline arcs and angled plate ends can align
    # directly to the exact conditioned solid geometry before plate B-reps are built.
    b1_s = build_bodies(kernel, [], list(solids), opts, vetoed=state.is_vetoed)
    solid_breps = dict(b1_s.breps)
    cond: list[dict] = []
    if rc.fit_solids:
        for sp in solids:
            if sp.name not in solid_breps or not faceted(kernel, solid_breps[sp.name])["faceted"]:
                continue
            if state.is_vetoed("arc_reconstructed", sp.name):
                cond.append(
                    {
                        "kind": "arc_reconstructed",
                        "status": "vetoed",
                        "bodies": [short_name(sp.name)],
                        "max_move": 0.0,
                        "volume_delta": 0.0,
                        "locator": None,
                        "why": "vetoed by the user (not applied): facet chains rebuilt as circular arcs",
                    }
                )
                continue
            nb_, rec_ = fit_exact(kernel, solid_breps[sp.name], sp.name)
            cond.append(rec_)
            if nb_ is not None:
                solid_breps[sp.name] = nb_

    if rc.condition_solids:
        for sp in solids:
            if sp.name not in solid_breps:
                continue
            h0 = bk.deserialize_brep(solid_breps[sp.name])
            if float(bk.max_tolerance(h0)) <= rc.condition_tol_max:
                continue
            if state.is_vetoed("solid_conditioned", sp.name):
                cond.append(
                    {
                        "kind": "solid_conditioned",
                        "status": "vetoed",
                        "bodies": [short_name(sp.name)],
                        "max_move": 0.0,
                        "volume_delta": 0.0,
                        "locator": None,
                        "why": "vetoed by the user (not applied): conditioning of the solid",
                    }
                )
                continue
            try:
                nb_map, recs_ = condition_inputs(kernel, {sp.name: solid_breps[sp.name]}, cfg, vetoed=state.snap_vetoed)
                h1 = bk.deserialize_brep(nb_map[sp.name])
                dv_ = float(bk.volume(h1)) - float(bk.volume(h0))
                ok_ = (
                    bk.is_valid(h1)
                    and abs(dv_) <= 5e-3 * float(bk.volume(h0))
                    and float(bk.max_tolerance(h1)) < float(bk.max_tolerance(h0))
                )
            except Exception as exc:  # noqa: BLE001
                ok_, dv_, recs_, h1 = False, 0.0, [{"kind": "error", "why": f"{type(exc).__name__}: {exc}"[:120]}], h0
                nb_map = {sp.name: solid_breps[sp.name]}
            steps_s = ", ".join(
                sorted({str(r_.get("kind")) + ("/" + str(r_["status"]) if r_.get("status") else "") for r_ in recs_})
            )
            cond.append(
                {
                    "kind": "solid_conditioned",
                    **({} if ok_ else {"status": "failed"}),
                    "bodies": [short_name(sp.name)],
                    "max_move": 0.0,
                    "volume_delta": dv_ if ok_ else 0.0,
                    "locator": list(map(float, bk.center_of_mass(h0))),
                    "why": (
                        f"tolerance {bk.max_tolerance(h0):.2e} -> {bk.max_tolerance(h1):.2e}, "
                        f"faces {len(bk.faces(h0))} -> {len(bk.faces(h1))}, dV {dv_ * 1e6:+.3f} cm3; steps: {steps_s}"
                    ),
                }
            )
            if ok_:
                solid_breps[sp.name] = nb_map[sp.name]

    solid_trim_pairs: list[tuple[str, str]] = []
    if solid_breps:
        trim_tangent_micro_facets(kernel, solid_breps, cond)
    if solid_breps and new_plates:
        new_plates = snap_plate_edges_to_solids(kernel, new_plates, solid_breps, cfg, cond)
        new_plates = snap_plate_arcs_to_solids(kernel, new_plates, solid_breps, cond)
        new_plates = snap_plate_vertices_to_solids(kernel, new_plates, solid_breps, cfg, cond)
        new_plates, solid_trim_pairs = project_plates_to_solids(kernel, new_plates, solid_breps, cfg, state, cond)

    b1_p = build_bodies(
        kernel,
        new_plates,
        [],
        opts,
        vetoed=state.is_vetoed,
        keep_points=state.keep_pts or None,
    )
    state.adj += _cutter_fix_records(b1_p.adjustments + b1_s.adjustments)
    b1_bodies = list(b1_p.bodies) + list(b1_s.bodies)
    bodies_map = {**b1_p.breps, **solid_breps}

    if solid_trim_pairs:
        trim_plates_against_solids(kernel, bodies_map, solid_trim_pairs, cond)

    if state.kink_trims:
        kt_names = sorted(bodies_map)
        kt_shapes = [bk.deserialize_brep(bodies_map[nm]) for nm in kt_names]
        kt_recs: list[dict] = []
        kink_trim(kernel, kt_shapes, kt_names, state, kt_recs)
        for nm, sh in zip(kt_names, kt_shapes):
            bodies_map[nm] = bk.serialize(sh)
        cond.extend(kt_recs)
        state.kink_trims.clear()

    if state.journal_ops:
        journal_body_ops(state, kernel, bodies_map)

    for nm in list(bodies_map):
        sh_, joined_ = join_split(kernel, bk.deserialize_brep(bodies_map[nm]))
        if joined_:
            bodies_map[nm] = bk.serialize(sh_)

    if len(bodies_map) >= 2:
        flush_boundary_plane_trim(kernel, bodies_map, cond)

    if cfg.adjust.coplanar_snap and len(bodies_map) >= 2:
        cop = snap_coplanar(bodies_map, kernel=kernel, cfg=cfg)
        for nm in cop.changed:
            bodies_map[nm] = bk.serialize(cop.shapes[nm])
        for adj in cop.adjustments:
            cond.append(adj.to_dict())

    if len(bodies_map) >= 2:
        align_end_faces_to_neighbors(kernel, bodies_map, cond)

    if cfg.conform.vcrevice_fill and len(bodies_map) >= 2:
        fills = [tuple(float(x) for x in f) for f in plan.fills] if plan is not None else ()
        vetoes_vc = [tuple(float(x) for x in v.locator) for v in plan.vetoes] if plan is not None else ()
        bodies_map, vc_recs = fill_vcrevices(kernel, bodies_map, forced=fills, vetoed=vetoes_vc)
        cond.extend(vc_recs)

    v1 = {n: float(bk.volume(bk.deserialize_brep(br))) for n, br in bodies_map.items()}
    per: dict[str, dict] = {}
    for a in state.adj:
        d = per.setdefault(a["bodies"][0], {"n": 0, "max_move": 0.0})
        d["n"] += 1
        d["max_move"] = max(d["max_move"], a.get("max_move") or 0.0)
    for n in v1:
        d = per.setdefault(short_name(n), {"n": 0, "max_move": 0.0})
        d["volume_in"], d["volume_rc"] = v0.get(n), v1[n]
        d["volume_delta"] = v1[n] - (v0.get(n) or 0.0)
        d["volume_rel"] = d["volume_delta"] / v0[n] if v0.get(n) else None
    for a in state.adj:
        a.setdefault("volume_delta", per[a["bodies"][0]].get("volume_delta"))

    dropped = [short_name(p.name) for p in new_plates if p.name not in bodies_map]
    meta = {
        p.name: (
            PlateFrame(p).n,
            p.thickness,
            float(PlateFrame(p).n @ PlateFrame(p).o) + p.z_offset + p.thickness / 2.0,
        )
        for p in new_plates
    }

    try:
        _, _, _, chk0_full, _ = single_part(kernel, b0.breps, cfg, meta=meta, state=None, resolve=False)
        chk0 = {
            k: (len(v) if isinstance(v, list) and k != "overlap_pieces" else v)
            for k, v in chk0_full.items()
            if k != "by_plate"
        }
    except Exception as exc:  # noqa: BLE001
        chk0 = {"failed": f"{type(exc).__name__}: {exc}"[:200]}

    resolved_breps: dict[str, str] = {}
    _cells, _by, cellbreps, chk, ovcut = single_part(
        kernel, bodies_map, cfg, meta=meta, state=state, resolve=rc.resolve_overlaps, resolved_out=resolved_breps
    )
    if welds:
        # Welds go on the finished model: every snap, trim and overlap cut above has been made, so a weld
        # face is the plate's own face, and nothing moves the plate away from it afterwards.
        done = {n: resolved_breps.get(n, br) for n, br in bodies_map.items()}
        built, welded = build_welds(kernel, welds, new_plates, done)
        for bw in built:
            b1_bodies += [
                Body(name=nm, kind=BodyKind.SOLID, sweep_dir=bw.direction, shape_brep=br) for nm, br in bw.parts.items()
            ]
            cond.extend(bw.records)
        cuts = chk["overlap_cuts"]
        _cells, _by, cellbreps, chk, _ = single_part(kernel, welded, cfg, meta=meta, state=state, resolve=False)
        chk["overlap_cuts"] = cuts
        bodies_map.update({n: br for n, br in welded.items() if br != done.get(n)})
        resolved_breps = welded
    chk["input_single_part"] = chk0

    for a_ in state.adj:
        if a_["kind"] == "kink_extension" and not a_.get("status"):
            a_["volume_deltas"] = {
                b_: chk["by_plate"][b_][1] - v0[next(n_ for n_ in v0 if short_name(n_) == b_)]
                for b_ in a_["bodies"]
                if b_ in chk["by_plate"]
            }
            a_["volume_delta"] = sum(a_["volume_deltas"].values())
        if a_["kind"] == "angled_projection" and not a_.get("status"):
            bp_ = chk["by_plate"].get(a_["bodies"][0])
            full_ = next((n_ for n_ in v0 if short_name(n_) == a_["bodies"][0]), None)
            if bp_ and full_:
                a_["volume_delta"] = bp_[1] - v0[full_]
            a_["trimmed"] = any(
                o_["kind"] == "overlap_cut" and not o_.get("status") and o_["bodies"] == a_["bodies"] for o_ in ovcut
            )

    all_adj = list(state.adj) + cond + [dict(o_) for o_ in ovcut]
    t2 = time.perf_counter()

    if rc.contact_check:
        tc_ = time.perf_counter()
        try:
            chk["contacts_lost"], chk["contacts_open"] = contact_check(
                kernel,
                b0.breps,
                cellbreps,
                all_adj,
                cfg,
                shared_in=chk0.get("body_contacts"),
                shared_out=chk["body_contacts"],
            )
        except Exception as exc:  # noqa: BLE001
            chk["contacts_lost"], chk["contacts_open"], chk["contact_check_failed"] = (
                [],
                [],
                f"{type(exc).__name__}: {exc}"[:200],
            )
        chk["contact_check_seconds"] = round(time.perf_counter() - tc_, 2)

    out_bodies = [b.replace(shape_brep=bodies_map.get(b.name, b.shape_brep)) for b in b1_bodies]
    rep = {
        "tolerances": {
            "gap": rc.tol,
            "overlap": rc.overlap,
            "perp": rc.perp,
            "par": rc.par,
            "collinear": rc.collinear,
            "angled": rc.angled_tol,
        },
        "seconds": {"reconstruct": round(t1 - t0, 2), "part": round(t2 - t1, 2)},
        "adjustments": all_adj,
        "per_plate": per,
        "dropped_at_build": dropped,
        "build_items": [i for i in (b1_p.items + b1_s.items) if "fail" in i["what"] or "drop" in i["what"]],
        "checks": chk,
    }
    if state.journal_ops:
        rep["geom_ops"] = {
            "records": state.journal_recs,
            "extend_planes": state.journal_planes,
            "seconds": state.journal_seconds,
            "applied_by": "reconstruction",
        }
    return ReconstructResult(
        plates=new_plates,
        bodies=out_bodies,
        body_breps=bodies_map,
        cell_breps=cellbreps,
        resolved_body_breps=resolved_breps,
        adjustments=all_adj,
        checks=chk,
        geom_ops_records=list(state.journal_recs),
        extend_planes=list(state.journal_planes),
        report=rep,
    )
