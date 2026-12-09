"""The sweep loop: cut each cell that is not a sweepable prism along its body's sweep direction.

Per round, every cell (in id order) first gets its cusp cuts (a rectangle across the tip), then
the arc-block and cap-defect planes, best first; the first plane that divides the cell is taken
and the loop moves to the next cell. Rounds repeat while a round cut something.
"""

from __future__ import annotations

import time

import numpy as np

from ..features import CellGeom, arc_features, cap_features, cusp_features
from ..split import (
    ALGORITHMS,
    cut_record,
    plane_section,
    rect_section,
    section_points,
    split,
)

SIDE_EPS = 1e-6  # a plane crossing a cell by less than this does not cross it
ON_TOL = 1e-6  # a section point this close to the cell's boundary lies on it
OFF_TOL = 1e-4  # ... this far off it: the section ends inside the cell
MIN_RELATIVE_PIECE = 1e-3  # a plane cut refuses a piece below this x the cell's volume


def _vetoed(p0, n, removed) -> bool:
    """A cut on a face the user removed from the partition (journal ``remove_partition_face``)."""
    for r in removed:
        rn = np.asarray(r.get("normal") or n, float)
        if abs((np.asarray(r["locator"], float) - p0) @ n) <= 1e-4 and abs(n @ rn) >= 0.999 * np.linalg.norm(rn):
            return True
    return False


def _spans(kernel, cell, sec) -> bool:
    """Every section face's rim lies on the cell's boundary and its inside does not."""
    from ada.cad import POINT_ON

    bk = kernel.backend
    for f in sec:
        rim = [s[1:4] for s in bk.edge_samples(f, 5)]
        if rim and (kernel.classify(cell, np.vstack(rim), OFF_TOL) != POINT_ON).any():
            return False
        c = np.asarray(kernel.mass_props([f]).centroids[0], float)
        if kernel.classify(cell, c[None], ON_TOL)[0] == POINT_ON:
            return False  # the section lies on the cell's own face
    return True


def _cusp_tool(kernel, cell, cg, p0, n, mid, d):
    """The section of the rectangle that cuts a cusp's tip off: from ``p0`` across the tip
    (towards ``mid``), over the cell's height along ``d``."""
    P = cg.samples()
    if not len(P):
        return None
    m_ = (mid - p0) / np.linalg.norm(mid - p0)
    g_ = 2.0 * float(np.linalg.norm(mid - p0))
    h_ = P @ d
    a_ = p0 - 2e-3 * m_ + (float(h_.min()) - 1e-3 - float(p0 @ d)) * d
    b_ = a_ + (1.5 * g_ + 2e-3) * m_
    v_ = (float(h_.max() - h_.min()) + 2e-3) * d
    return rect_section(kernel, cell, a_, b_, v_) or None


def sweep_loop(kernel, state, body: str, d, st: dict, tol: float, cfg=None, removed=(), opt_budget=None) -> None:
    """Run the sweep loop on every cell of ``state`` (the cells of ``body``, sweep direction ``d``).
    ``cfg``: a :class:`~ada.fem.hexpipe.config.PartitionConfig` (``sweep_iters``, ``sweep_min``,
    ``arc_cuts``, ``cusp_cuts``, ``opt_budget``, ``loop_seconds``) or None (defaults);
    ``opt_budget``: the job's cap on the arc cuts (None: the config's)."""
    from ...config import PartitionConfig

    cfg = cfg or PartitionConfig()
    iters = int(cfg.sweep_iters)
    min_t = float(cfg.sweep_min)
    arc_on = bool(cfg.arc_cuts)
    cusp_on = bool(cfg.cusp_cuts)
    ob_ = int(cfg.opt_budget if opt_budget is None else opt_budget)
    soft_ = float(cfg.loop_seconds)
    d = np.asarray(d, float)
    du = d / np.linalg.norm(d)
    geoms: dict[int, CellGeom] = {}

    def geom(cid):
        if cid not in geoms:
            geoms[cid] = CellGeom(kernel, state.shape(cid))
        return geoms[cid]

    def forget(ids):
        for t in ids:
            geoms.pop(t, None)

    ss = {"cuts": 0, "iterations": 0, "tried": 0, "thin_rejects": 0}
    t0 = time.perf_counter()
    cusp_seen: set = set()
    for it in range(iters):
        progress = 0
        for cell in list(state.ids()):
            if cell not in state.ids():
                continue
            if soft_ and time.perf_counter() - t0 > soft_:
                ss["budget_stop"] = f"stopped after {time.perf_counter() - t0:.0f} s"
                break
            if cusp_on and cell not in cusp_seen:
                cusp_seen.add(cell)
                cut_ = False
                try:
                    cf_ = cusp_features(geom(cell), du, float(cfg.cusp_gap), float(cfg.cusp_deg))
                except Exception:  # noqa: BLE001 - no cusp verdict: no cusp cut
                    cf_ = []
                for p0, n, mid in cf_:
                    if _vetoed(p0, n, removed):
                        ss["vetoed_by_removed_face"] = ss.get("vetoed_by_removed_face", 0) + 1
                        continue
                    shape = state.shape(cell)
                    sec = _cusp_tool(kernel, shape, geom(cell), p0, n, mid, du)
                    if not sec or not _spans(kernel, shape, sec):
                        continue
                    trial = state.split(cell, sec, True)
                    if not trial.ok or len(trial.shapes) < 2:
                        continue
                    at_ = kernel.inside_point(shape)
                    pieces, touched = split(state, cell, sec, st)
                    forget(touched)
                    if pieces and len(pieces) >= 2:
                        cut_record(st, "plane3", body, p0, n, at_, True, ALGORITHMS["cusp"], pieces)
                        ss["cusp_cuts"] = ss.get("cusp_cuts", 0) + 1
                        ss["cuts"] += 1
                        progress += 1
                        cut_ = True
                        break
                if cut_:
                    continue
            cg = geom(cell)
            pr = cg.prism(d)
            if pr.caps_match:
                continue
            P = cg.samples()
            if not len(P):
                continue
            arcs_ = []
            if arc_on and (ob_ < 0 or ss.get("arc_cuts", 0) < ob_):
                try:
                    arcs_ = arc_features(cg, pr, du)[:8]
                except Exception:  # noqa: BLE001 - no arc blocks for this cell
                    arcs_ = []
            cands_ = [(a_, True) for a_ in arcs_] + [(a_, False) for a_ in cap_features(cg, pr, du, tol)[:8]]
            for (p0, n, mid), arc_ in cands_:
                sd = (P - p0) @ n
                if sd.min() > -SIDE_EPS or sd.max() < SIDE_EPS:
                    continue
                if _vetoed(p0, n, removed):
                    ss["vetoed_by_removed_face"] = ss.get("vetoed_by_removed_face", 0) + 1
                    continue
                if min(-sd.min(), sd.max()) < min_t:
                    ss["thin_rejects"] += 1
                    continue
                ss["tried"] += 1
                shape = state.shape(cell)
                fs_ = plane_section(kernel, shape, p0, n, mid, st)
                if not fs_:
                    continue
                at_ = kernel.inside_point(shape)
                sps_ = section_points(kernel, fs_)
                pieces, touched = split(state, cell, fs_, st, MIN_RELATIVE_PIECE)
                if pieces is None:
                    continue
                forget(touched)
                if len(pieces) >= 2:
                    u_ = np.cross(n, du)
                    algo = ALGORITHMS["arc"] if arc_ else ALGORITHMS["cap"]
                    cut_record(
                        st,
                        "plane3",
                        body,
                        p0,
                        n,
                        at_,
                        len(fs_) > 1,
                        algo,
                        pieces,
                        points=[p0, p0 + u_, p0 + du],
                        section_points=sps_,
                    )
                    if arc_:
                        ss["arc_cuts"] = ss.get("arc_cuts", 0) + 1
                    ss["cuts"] += 1
                    progress += 1
                    break
        ss["iterations"] = it + 1
        if not progress or ss.get("budget_stop"):
            break
    left = []
    for cell in state.ids():
        pr = geom(cell).prism(d)
        if not pr.caps_match:
            mp = kernel.mass_props([state.shape(cell)])
            left.append(
                {
                    "at": np.round(mp.centroids[0], 4).tolist(),
                    "volume": round(float(mp.volumes[0]), 7),
                    "why": pr.reason[:60],
                }
            )
    left.sort(key=lambda x: -x["volume"])
    ss["leftovers"] = len(left)
    ss["leftover_volume"] = round(sum(x["volume"] for x in left), 6)
    ss["leftovers_by_locator"] = left[:40]
    ss["seconds"] = round(time.perf_counter() - t0, 2)
    st["sweep_loop"] = ss
