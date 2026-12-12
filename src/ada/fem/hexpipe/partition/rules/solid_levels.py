"""Level cuts of a body without a sweep direction that is a layered prism.

Layered prism along ``n``: every face of the body is either planar and normal to ``n`` (a level
face) or parallel to ``n`` (a side, planar or curved), within ``solid_level_deg``; ``n`` is taken
from the planar faces' normals (largest first). A level is needed where a side face of a cell ends
inside the cell's own height along ``n`` (a pocket floor, a step, a neighbour's imprint): the cell
is cut there by the plane normal to ``n``. With several directions, the one that needs the fewest
levels wins. Guards: no piece thinner than ``solid_level_min``; more than ``solid_level_max``
levels and the body is left alone. Stats: ``st["solid_levels"]``.
"""

from __future__ import annotations

import numpy as np

from ..features import CellGeom
from ..split import (
    ALGORITHMS,
    crossing,
    cut_record,
    plane_section,
    section_points,
    split,
)

EPS = 1e-5


def solid_level_cuts(kernel, state, body: str, st: dict, cfg=None) -> None:
    """See the module docstring. ``cfg``: a :class:`~ada.fem.hexpipe.config.PartitionConfig` or None."""
    from ...classify.topology import from_shapes
    from ...config import PartitionConfig

    pc = cfg or PartitionConfig()
    if not pc.solid_levels or not state.ids():
        return
    sin_tol = float(np.sin(np.radians(float(pc.solid_level_deg))))
    min_t, cap = float(pc.solid_level_min), int(pc.solid_level_max)
    rec = st.setdefault("solid_levels", {"status": "", "cuts": 0})
    vols = sorted(state.ids())
    topo = from_shapes(kernel, [state.shape(v) for v in vols], vols)
    cf = {v: sorted(set(topo.faces_of(v))) for v in vols}
    nrm, flat, fpts = {}, {}, {}
    for f in sorted({f for fs in cf.values() for f in fs}):
        face = topo.faces[f]
        nrm[f] = np.asarray(face.samples(), float).reshape(-1, 3)
        if face.planar:
            flat[f] = topo.face_area(f)
        fpts[f] = np.asarray(topo.face_vertices(f), float).reshape(-1, 3)
    axes = []
    for f in sorted(flat, key=lambda f: -flat[f]):  # the largest planar faces first: on a tie the caps' direction
        if not len(nrm[f]):
            continue
        n = nrm[f][0] / np.linalg.norm(nrm[f][0])
        n = n if n[int(np.argmax(np.abs(n)))] > 0 else -n
        if not any(abs(float(n @ a)) > 1 - 1e-9 for a in axes):
            axes.append(n)
    best = None
    for n in axes:
        side, ok = {}, True
        for f in nrm:
            dots = np.abs(nrm[f] @ n) if len(nrm[f]) else np.zeros(1)
            side[f] = bool(
                dots.max() <= sin_tol
                or (
                    f not in flat
                    and float(np.median(dots)) <= sin_tol
                    and dots.max() <= 0.15
                    and topo.face_area(f) < 5e-3
                )
            )
            if not side[f] and not (f in flat and dots.min() >= 1 - 1e-6):
                ok = False
                break
        if not ok:
            continue
        z_w: list[tuple[float, float]] = []
        body_zmin, body_zmax = float("inf"), float("-inf")
        for fs in cf.values():
            zv = np.concatenate([fpts[f] @ n for f in fs if len(fpts[f])] or [np.zeros(0)])
            if not len(zv):
                continue
            c_lo, c_hi = float(zv.min()), float(zv.max())
            body_zmin, body_zmax = min(body_zmin, c_lo), max(body_zmax, c_hi)
            for f in fs:
                if side[f] and len(fpts[f]):
                    zf = fpts[f] @ n
                    w = float(topo.face_area(f))
                    for z in (float(zf.min()), float(zf.max())):
                        if c_lo + EPS < z < c_hi - EPS:
                            z_w.append((z, w))
        # Deduplicate within EPS (summing face areas), then cluster close levels within skin_t
        # so small thickness steps (e.g. 25 mm vs 20 mm = 2.5 mm skin) do not slice thin layers.
        dedup: list[list[float]] = []
        for z, w in sorted(z_w, key=lambda x: x[0]):
            if not dedup or z - dedup[-1][0] > EPS:
                dedup.append([z, w])
            else:
                dedup[-1][1] += w
        body_span = max(0.0, body_zmax - body_zmin) if body_zmax > body_zmin else 0.0
        skin_t = max(min_t, min(4.5e-3, 0.22 * body_span))
        body_mid = 0.5 * (body_zmin + body_zmax) if body_span > 0.0 else 0.0
        lv = []
        i = 0
        while i < len(dedup):
            grp = [dedup[i]]
            while i + 1 < len(dedup) and dedup[i + 1][0] - grp[-1][0] < skin_t:
                i += 1
                grp.append(dedup[i])
            best_z = max(grp, key=lambda g: (g[1], abs(g[0] - body_mid)))[0]
            lv.append(best_z)
            i += 1
        if best is None or len(lv) < len(best[1]):
            best = (n, lv)
    if best is None:
        rec["status"] = "not a layered prism (no direction with only level faces and sides)"
        int_made = _solid_internal_face_cuts(kernel, state, body, st, pc, rec)
        if int_made:
            rec["internal_cuts"] = rec.get("internal_cuts", 0) + int_made
            rec["status"] = "internal_cut"
            ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
            ss["cuts"] = ss.get("cuts", 0) + int_made
            ss["solid_internal_cuts"] = ss.get("solid_internal_cuts", 0) + int_made
        return
    n, lv = best
    rec.update(
        axis=[round(float(x), 6) for x in n], levels=sorted(set(rec.get("levels") or []) | {round(z, 6) for z in lv})
    )
    rec["prism"] = len(lv) <= cap
    if len(lv) > cap:
        rec["status"] = f"{len(lv)} levels needed, more than {cap}: left alone"
        return
    u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
    u /= np.linalg.norm(u)
    made = 0
    for z in lv:
        p0 = n * z
        for cell in sorted(state.ids()):
            if cell not in state.ids():
                continue
            shape = state.shape(cell)
            pts_c = CellGeom(kernel, shape).samples()
            crosses, thin = crossing(pts_c, p0, n, EPS)
            if not crosses:
                continue
            c_span = float(np.ptp(pts_c @ n)) if len(pts_c) else 0.0
            cell_min_t = max(min_t, min(4.5e-3, 0.22 * c_span))
            if thin < cell_min_t:
                rec["thin"] = rec.get("thin", 0) + 1
                continue
            sec = plane_section(kernel, shape, p0, n, None, st)
            if not sec:
                continue
            at_ = kernel.inside_point(shape)
            sps_ = section_points(kernel, sec)
            pieces, _ = split(state, cell, sec, st, 1e-3)
            if pieces and len(pieces) >= 2:
                cut_record(
                    st,
                    "plane3",
                    body,
                    p0,
                    n,
                    at_,
                    len(sec) > 1,
                    ALGORITHMS["solid_levels"],
                    pieces,
                    points=[p0, p0 + u, p0 + np.cross(n, u)],
                    section_points=sps_,
                    why="a side face ends at this level of the body's prism direction",
                )
                made += 1
            else:
                rec["refused"] = rec.get("refused", 0) + 1
    rec["cuts"] += made
    rec["status"] = "cut" if rec["cuts"] else "no cut made"
    radial_made = _solid_radial_cuts(kernel, state, body, n, st, pc, rec) if getattr(pc, "solid_radial", False) else 0
    if radial_made:
        rec["radial_cuts"] = rec.get("radial_cuts", 0) + radial_made
        rec["status"] = "cut"
    int_made = _solid_internal_face_cuts(kernel, state, body, st, pc, rec)
    if int_made:
        rec["internal_cuts"] = rec.get("internal_cuts", 0) + int_made
        rec["status"] = "cut"
    ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
    ss["cuts"] = ss.get("cuts", 0) + made + radial_made + int_made
    ss["solid_level_cuts"] = ss.get("solid_level_cuts", 0) + made
    if radial_made:
        ss["solid_radial_cuts"] = ss.get("solid_radial_cuts", 0) + radial_made
    if int_made:
        ss["solid_internal_cuts"] = ss.get("solid_internal_cuts", 0) + int_made


def _solid_radial_cuts(kernel, state, body: str, axis: np.ndarray, st: dict, pc, rec: dict) -> int:
    """Cut non-sweepable cells of a prismatic solid along axial planes (containing ``axis``) induced by
    straight interior imprint edges on their planar end caps (e.g. radial stiffeners meeting a cylinder).

    Planes are ranked by total imprinted straight-edge length so the main structural partner planes cut
    first, bounded by ``pc.solid_radial_max`` and guarded by ``pc.solid_level_min``."""
    from ...classify.prism import analyse
    from ...classify.topology import from_shapes

    max_planes = int(getattr(pc, "solid_radial_max", 12))
    if max_planes <= 0 or not state.ids():
        return 0
    n = np.asarray(axis, float)
    n = n / np.linalg.norm(n)
    min_t = float(pc.solid_level_min)
    m2o = int(getattr(pc, "many_to_one_cap", 0))

    vols = sorted(state.ids())
    topo = from_shapes(kernel, [state.shape(v) for v in vols], vols)
    # Collect straight edges shared by >=2 planar cap faces of non-sweepable cells: these are the exact
    # footprint lines of touching perpendicular plates on the solid's end caps.
    plane_groups: list[list] = []  # [unit_normal, offset, point, total_len]
    unsweepable = 0
    for v in vols:
        pr = analyse(topo, v, n, many_to_one_cap=m2o)
        if pr.caps_match:
            continue
        unsweepable += 1
        cap_fs = list(pr.bottom) + list(pr.top)
        if not cap_fs:
            continue
        edge_cap_cnt: dict[int, int] = {}
        for f in cap_fs:
            for e in set(topo.faces[f].edges):
                edge_cap_cnt[e] = edge_cap_cnt.get(e, 0) + 1
        for e, cnt in edge_cap_cnt.items():
            if cnt < 2:
                continue
            eo = topo.edges[e]
            if eo.start is None or eo.end is None:
                continue
            a = np.asarray(eo.start, float)
            b = np.asarray(eo.end, float)
            v_e = b - a
            ln = float(np.linalg.norm(v_e))
            if ln < 2.0 * min_t:
                continue
            if eo.kind != "line":
                # Boolean imprints of planar cuts can emit degree-1 BSplines ("other"): accept
                # geometrically straight non-circular edges whose midpoint and arc length match the chord.
                if eo.kind == "circle" or eo.mid is None:
                    continue
                mid_dev = float(np.linalg.norm(np.asarray(eo.mid, float) - 0.5 * (a + b)))
                if mid_dev > 1e-4 * ln or abs(float(eo.length) - ln) > 1e-4 * ln:
                    continue
            u = np.cross(v_e, n)
            un = float(np.linalg.norm(u))
            if un < 1e-6 * ln:
                continue
            u = u / un
            if u[int(np.argmax(np.abs(u)))] < 0:
                u = -u
            off = float(a @ u)
            merged = False
            for grp in plane_groups:
                if abs(float(grp[0] @ u)) > 1.0 - 2e-4 and abs(grp[1] - off) < 1e-3:
                    grp[3] += ln
                    merged = True
                    break
            if not merged:
                plane_groups.append([u, off, 0.5 * (a + b), ln])
    if not unsweepable or not plane_groups:
        return 0
    plane_groups.sort(key=lambda g: -g[3])
    made = 0
    applied_planes = 0
    for u, _off, p0, _ln in plane_groups:
        if applied_planes >= max_planes:
            break
        plane_hit = False
        for cell in sorted(state.ids()):
            if cell not in state.ids():
                continue
            shape = state.shape(cell)
            cg = CellGeom(kernel, shape)
            if cg.prism(n, m2o).caps_match:
                continue
            crosses, thin = crossing(cg.samples(), p0, u, EPS)
            if not crosses or thin < min_t:
                continue
            sec = plane_section(kernel, shape, p0, u, None, st)
            if not sec:
                continue
            at_ = kernel.inside_point(shape)
            sps_ = section_points(kernel, sec)
            pieces, _ = split(state, cell, sec, st, 1e-3)
            if pieces and len(pieces) >= 2:
                w = np.cross(u, n)
                cut_record(
                    st,
                    "plane3",
                    body,
                    p0,
                    u,
                    at_,
                    len(sec) > 1,
                    ALGORITHMS["solid_radial"],
                    pieces,
                    points=[p0, p0 + w, p0 + n],
                    section_points=sps_,
                    why="axial plane of an interior straight cap imprint on a prismatic solid",
                )
                made += 1
                plane_hit = True
            else:
                rec["radial_refused"] = rec.get("radial_refused", 0) + 1
        if plane_hit:
            applied_planes += 1
    return made


def _solid_internal_face_cuts(kernel, state, body: str, st: dict, pc, rec: dict) -> int:
    """Extend internal planar partition faces shared between cells of a solid across adjacent
    non-sweepable cells of the same solid (e.g. a curved bend whose middle cells are already split
    along a symmetry or stiffener plane while its end cells still carry a side-face imprint hole).

    A candidate cut is accepted only when a trial split strictly improves sweepability (at least one
    resulting piece passes ``best_prism().caps_match``)."""
    from ...classify.prism import best_prism
    from ...classify.topology import from_shapes

    if len(state.ids()) < 2:
        return 0
    min_t = float(pc.solid_level_min)
    m2o = int(getattr(pc, "many_to_one_cap", 0))
    vols = sorted(state.ids())
    topo = from_shapes(kernel, [state.shape(v) for v in vols], vols)
    unsweepable = {
        v for v in vols if not best_prism(topo, v, face_dirs=6, fallback_vt=1e-3, max_source_faces=m2o).caps_match
    }
    if not unsweepable:
        return 0
    face_cells: dict[int, list[int]] = {}
    for v in vols:
        for f in set(topo.faces_of(v)):
            face_cells.setdefault(f, []).append(v)
    plane_groups: list[list] = []  # [unit_normal, offset, point, total_area]
    for f, cs in face_cells.items():
        if len(cs) < 2:
            continue
        tf = topo.faces[f]
        if not tf.planar or tf.normal is None or tf.centroid is None:
            continue
        u = np.asarray(tf.normal, float)
        un = float(np.linalg.norm(u))
        if un < 0.5:
            continue
        u = u / un
        if u[int(np.argmax(np.abs(u)))] < 0:
            u = -u
        p0 = np.asarray(tf.centroid, float)
        off = float(p0 @ u)
        area = float(topo.face_area(f))
        for grp in plane_groups:
            if abs(float(grp[0] @ u)) > 1.0 - 2e-4 and abs(grp[1] - off) < 1e-3:
                grp[3] += area
                break
        else:
            plane_groups.append([u, off, p0, area])
    if not plane_groups:
        return 0
    plane_groups.sort(key=lambda g: -g[3])
    made = 0
    for u, _off, p0, _area in plane_groups[:6]:
        for cell in sorted(state.ids()):
            if cell not in unsweepable or cell not in state.ids():
                continue
            shape = state.shape(cell)
            cg = CellGeom(kernel, shape)
            crosses, thin = crossing(cg.samples(), p0, u, EPS)
            if not crosses or thin < min_t:
                continue
            sec = plane_section(kernel, shape, p0, u, None, st)
            if not sec:
                continue
            trial = state.split(cell, sec, True, 1e-3)
            if not trial.ok or len(trial.shapes) < 2:
                continue
            t_tr = from_shapes(kernel, list(trial.shapes), list(range(len(trial.shapes))))
            if not any(
                best_prism(t_tr, i, face_dirs=6, fallback_vt=1e-3, max_source_faces=m2o).caps_match
                for i in range(len(trial.shapes))
            ):
                continue
            at_ = kernel.inside_point(shape)
            sps_ = section_points(kernel, sec)
            pieces, _ = split(state, cell, sec, st, 1e-3)
            if pieces and len(pieces) >= 2:
                w = np.cross(u, np.eye(3)[int(np.argmin(np.abs(u)))])
                w /= np.linalg.norm(w)
                cut_record(
                    st,
                    "plane3",
                    body,
                    p0,
                    u,
                    at_,
                    len(sec) > 1,
                    ALGORITHMS["solid_radial"],
                    pieces,
                    points=[p0, p0 + w, p0 + np.cross(u, w)],
                    section_points=sps_,
                    why="continuation of internal planar partition face across unsweepable solid cell",
                )
                made += 1
                unsweepable.discard(cell)
    return made
