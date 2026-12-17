"""The sweep loop: cut each cell that is not a sweepable prism along its body's sweep direction.

Per round, every cell (in id order) first gets its cusp cuts (a rectangle across the tip), then
the arc-block and cap-defect planes, best first; the first plane that divides the cell is taken
and the loop moves to the next cell. Rounds repeat while a round cut something.
"""

from __future__ import annotations

import time

import numpy as np

from ...classify.prism import analyse as _analyse_prism
from ...classify.topo_sweep import SIDE_TILT_DEG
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
TIE_TRIAL = True  # tied cut candidates are ranked by a trial split (the pieces that sweep first)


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


def _best_by_trial(kernel, state, cell: int, planes: list, du, st: dict, many_to_one_cap: int = 0) -> int:
    """The index of the tied plane whose trial split sweeps best: the largest share of pieces that are
    prisms along ``du``, then the fewest pieces; the first on a tie (0 when no trial splits)."""
    scores = []
    for p0, n, mid in planes:
        sc = (-1.0, 0)
        try:
            fs_ = plane_section(kernel, state.shape(cell), p0, n, mid, {})
            tr = state.split(cell, fs_, True, MIN_RELATIVE_PIECE) if fs_ else None
            if tr is not None and tr.ok and len(tr.shapes) >= 2:
                sweeps = sum(1 for s in tr.shapes if CellGeom(kernel, s).prism(du, many_to_one_cap).caps_match)
                sc = (sweeps / len(tr.shapes), -len(tr.shapes))
        except Exception:  # noqa: BLE001 - a trial the kernel cannot run ranks last
            pass
        scores.append(sc)
    best = max(range(len(scores)), key=lambda i: (scores[i], -i))
    st.setdefault("tie_breaks", []).append({"cell": cell, "candidates": len(planes), "chosen": best, "scores": scores})
    return best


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
    m2o = int(getattr(cfg, "many_to_one_cap", 0))
    planned = set((st.get("cap_plan") or {}).get("piece_ids") or ())  # (the pieces of the planned cap cuts)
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
            done_cells.discard(t)

    ss = {"cuts": 0, "iterations": 0, "tried": 0, "thin_rejects": 0}
    t0 = time.perf_counter()
    cusp_seen: set = set()
    done_cells: set[int] = set()
    for it in range(iters):
        progress = 0
        for cell in list(state.ids()):
            if cell not in state.ids() or cell in done_cells:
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
                        if cell in planned:
                            planned.update(pieces)
                        cut_record(st, "plane3", body, p0, n, at_, True, ALGORITHMS["cusp"], pieces)
                        ss["cusp_cuts"] = ss.get("cusp_cuts", 0) + 1
                        ss["cuts"] += 1
                        progress += 1
                        cut_ = True
                        break
                if cut_:
                    continue
            cg = geom(cell)
            pr = cg.prism(d, m2o)
            if pr.caps_match:
                done_cells.add(cell)
                continue
            P = cg.samples()
            if not len(P):
                done_cells.add(cell)
                continue
            if cell in planned and pr.bottom and pr.top and "side face" in pr.reason:
                if min(len(pr.bottom), len(pr.top)) == 1 and max(len(pr.bottom), len(pr.top)) <= max(m2o, 1):
                    # (a planned piece with one face on a cap needs no cut along a cap edge: what keeps it
                    # from sweeping is a side face, and those are the mesher loop's)
                    ss["side_only"] = ss.get("side_only", 0) + 1
                    done_cells.add(cell)
                    continue
            ckeys: list = []
            caps_ = cap_features(cg, pr, du, tol, ckeys, bool(getattr(cfg, "cap_minority", True)))[:8]
            cands_ = [(a_, False, k_) for a_, k_ in zip(caps_, ckeys)]
            arcs_loaded = False

            def why_not(p0, n):
                sd = (P - p0) @ n
                if sd.min() > -SIDE_EPS or sd.max() < SIDE_EPS:
                    return "side"
                if _vetoed(p0, n, removed):
                    return "vetoed"
                if min(-sd.min(), sd.max()) < min_t:
                    return "thin"
                return None

            resolved: set = set()
            did_split = False
            i_ = -1
            while True:
                if i_ + 1 >= len(cands_):
                    if not arcs_loaded and arc_on and (ob_ < 0 or ss.get("arc_cuts", 0) < ob_):
                        arcs_loaded = True
                        akeys: list = []
                        try:
                            arcs_ = arc_features(cg, pr, du, akeys)[:8]
                        except Exception:  # noqa: BLE001 - no arc blocks for this cell
                            arcs_ = []
                        cands_.extend((a_, True, k_) for a_, k_ in zip(arcs_, akeys))
                    if i_ + 1 >= len(cands_):
                        break
                i_ += 1
                (p0, n, mid), arc_, key_ = cands_[i_]
                why = why_not(p0, n)
                if why == "vetoed":
                    ss["vetoed_by_removed_face"] = ss.get("vetoed_by_removed_face", 0) + 1
                if why == "thin":
                    ss["thin_rejects"] += 1
                if why:
                    continue
                if TIE_TRIAL and key_ not in resolved:
                    # (candidates that tie - the planes at one arc's ends, caps of equal score and length - are
                    # ranked by a trial split: the cut whose pieces sweep first, not the edge's orientation)
                    resolved.add(key_)
                    group = [
                        j for j in range(i_, len(cands_)) if cands_[j][2] == key_ and not why_not(*cands_[j][0][:2])
                    ]
                    if len(group) > 1:
                        best = _best_by_trial(kernel, state, cell, [cands_[j][0] for j in group], du, st, m2o)
                        if best:
                            cands_.insert(i_, cands_.pop(group[best]))
                            (p0, n, mid), arc_, key_ = cands_[i_]
                            ss["tie_trials"] = ss.get("tie_trials", 0) + 1
                ss["tried"] += 1
                shape = state.shape(cell)
                fs_ = plane_section(kernel, shape, p0, n, mid, st)
                if not fs_:
                    continue
                # Guard: never slice off a capless mild-bevel wedge along du when the parent cell
                # has both bottom and top caps (such wedges cannot sweep along du and imprint slivers).
                if abs(float(n @ du)) < 1e-3:
                    pr_parent = _analyse_prism(
                        cg.topo, 0, du, side_tilt_deg=SIDE_TILT_DEG, match=False, topo_fallback=False
                    )
                    if pr_parent.bottom and pr_parent.top:
                        tr_w = state.split(cell, fs_, True, MIN_RELATIVE_PIECE)
                        if tr_w.ok and len(tr_w.shapes) >= 2:
                            parent_wd = float((P @ du).max() - (P @ du).min())
                            makes_bevel_sliver = False
                            for s_p in tr_w.shapes:
                                cg_s = CellGeom(kernel, s_p)
                                pr_s = _analyse_prism(
                                    cg_s.topo,
                                    0,
                                    du,
                                    side_tilt_deg=SIDE_TILT_DEG,
                                    match=False,
                                    topo_fallback=False,
                                )
                                if (not pr_s.bottom or not pr_s.top) and not pr_s.bad:
                                    makes_bevel_sliver = True
                                    break
                                # Also reject multi-piece (>=3) perpendicular cuts that carve off a
                                # thin kink sliver (caps sharing an edge with thickness < 35% of the
                                # parent plate along du): it cannot sweep along du and imprints
                                # degenerate acute quads onto neighbouring walls.
                                if len(tr_w.shapes) >= 3 and pr_s.bottom and pr_s.top:
                                    b_es = {e for f in pr_s.bottom for e in cg_s.topo.faces[f].edges}
                                    t_es = {e for f in pr_s.top for e in cg_s.topo.faces[f].edges}
                                    if b_es & t_es:
                                        Ps = cg_s.samples()
                                        wd_s = float((Ps @ du).max() - (Ps @ du).min()) if len(Ps) else 0.0
                                        if parent_wd > 1e-6 and wd_s < 0.35 * parent_wd:
                                            makes_bevel_sliver = True
                                            break
                            if makes_bevel_sliver:
                                ss["thin_rejects"] += 1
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
                    did_split = True
                    break
            if not did_split:
                done_cells.add(cell)
        ss["iterations"] = it + 1
        if not progress or ss.get("budget_stop"):
            break
    left = []
    for cell in state.ids():
        pr = geom(cell).prism(d, m2o)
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
