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
            side[f] = bool(dots.max() <= sin_tol)
            if not side[f] and not (f in flat and dots.min() >= 1 - 1e-6):
                ok = False
                break
        if not ok:
            continue
        zs = []
        for fs in cf.values():
            zv = np.concatenate([fpts[f] @ n for f in fs if len(fpts[f])] or [np.zeros(0)])
            if not len(zv):
                continue
            for f in fs:
                if side[f] and len(fpts[f]):
                    zf = fpts[f] @ n
                    zs += [float(z) for z in (zf.min(), zf.max()) if zv.min() + EPS < z < zv.max() - EPS]
        lv = []
        for z in sorted(zs):
            if not lv or z - lv[-1] > EPS:
                lv.append(z)
        if best is None or len(lv) < len(best[1]):
            best = (n, lv)
    if best is None:
        rec["status"] = "not a layered prism (no direction with only level faces and sides)"
        return
    n, lv = best
    rec.update(
        axis=[round(float(x), 6) for x in n], levels=sorted(set(rec.get("levels") or []) | {round(z, 6) for z in lv})
    )
    rec["prism"] = len(lv) <= cap
    if not lv:
        rec["status"] = "cut" if rec["cuts"] else "no side face ends inside a cell: nothing to cut"
        return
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
            crosses, thin = crossing(CellGeom(kernel, shape).samples(), p0, n, EPS)
            if not crosses:
                continue
            if thin < min_t:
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
    ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
    ss["cuts"] = ss.get("cuts", 0) + made
    ss["solid_level_cuts"] = ss.get("solid_level_cuts", 0) + made
