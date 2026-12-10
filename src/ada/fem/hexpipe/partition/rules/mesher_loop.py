"""The mesher loop: cut the cells the mesher's own sweep classification refuses.

The sweep loop tests each cell on its own; the mesher classifies all cells of the body on one
virtual topology, with short cap edges and chains collapsed at mesh-size scale
(:func:`~ada.fem.hexpipe.classify.topo_sweep.classify_rounds`). Here the body's cells get exactly
that classification, and a refused cell is cut where the refusal points (``TopoPrism.defect``):

* side-face islands and steps: planes that contain the sweep direction, normal to the side face,
  through the island's / the face's end vertices and its through-thickness (step) edges
  (algorithm ``side_face``);
* cap imprints that do not correspond: the unmatched imprint edges extended through the thickness
  (``cap_imprint``);
* sharp cap corners (interior angle below ``cap_corner_deg``), refused or not: a plane along the
  sweep direction across the corner's bisector where the corner is ``cap_corner_width`` wide; a
  cusp (an arc leaving a line tangentially) is cut across the common tangent (``cap_corner``).

Cells still refused are listed in ``st["mesher_loop"]["leftovers_by_locator"]``.
"""

from __future__ import annotations

import time

import numpy as np

from ..features import CellGeom, _tangents
from ..split import (
    ALGORITHMS,
    crossing,
    cut_record,
    find_cells,
    plane_section,
    section_points,
    split,
)
from .sweep_loop import SIDE_EPS, _vetoed


def defect_candidates(vt, tp, d, cell_pts=None) -> list:
    """[(point, normal, anchor, source)] for a refused cell, best first."""
    d = np.asarray(d, float) / np.linalg.norm(d)
    out = []
    if tp.defect is None:
        return out
    kind, what = tp.defect
    if kind == "caps":
        segs = sorted(what, key=lambda s: -float(np.linalg.norm(s[1] - s[0])))
        for a, b in segs[:8]:
            n = np.cross(b - a, d)
            if np.linalg.norm(n) < 1e-9:
                continue
            out.append((a, n / np.linalg.norm(n), 0.5 * (a + b), "cap_imprint"))
        return out
    lp, vert = [], []  # per loop: its vertex positions; the through-thickness edges' positions
    for loop in vt.loops[vt.vf_face[what]]:
        ks = []
        for e, _ in loop:
            ks += [vt.ve_a[e], vt.ve_b[e]]
            a, b = vt.cpts[vt.ve_a[e]][0], vt.cpts[vt.ve_b[e]][0]
            if vt.ve_curve[e] is None and abs((b - a) @ d) > 0.9 * np.linalg.norm(b - a) > 0:
                vert.append(a)
        lp.append(np.array([vt.cpts[k][0] for k in dict.fromkeys(ks)]).reshape(-1, 3))
    P = np.vstack(lp)
    Q = P - np.outer(P @ d, d)
    Q = Q - Q.mean(0)
    if len(Q) < 2 or np.abs(Q).max() < 1e-9:
        return out
    t = np.linalg.svd(Q, full_matrices=False)[2][0]
    t = t - (t @ d) * d
    if np.linalg.norm(t) < 1e-9:
        return out
    t = t / np.linalg.norm(t)
    rng = [((q @ t).min(), (q @ t).max()) for q in lp]
    outer = int(np.argmax([b - a for a, b in rng]))
    cands = []
    for k, q in enumerate(lp):  # islands first, then the face's own ends
        if k != outer:
            cands += [q[int(np.argmin(q @ t))], q[int(np.argmax(q @ t))]]
    q = lp[outer]
    p_lo = q[int(np.argmin(q @ t))]
    p_hi = q[int(np.argmax(q @ t))]
    lo, hi = rng[outer]
    # Order the two ends of the defective face so the cut that isolates the defect onto the smaller
    # piece (freeing the larger clean side of the cell) is tried first.
    if cell_pts is not None and len(cell_pts):
        cu = np.asarray(cell_pts, float) @ t
        free_lo = float(lo - cu.min())
        free_hi = float(cu.max() - hi)
        cands += [p_lo, p_hi] if free_lo >= free_hi else [p_hi, p_lo]
    else:
        cands += [p_lo, p_hi]
    mid = 0.5 * (lo + hi)
    cands += sorted((p for p in vert if lo + 1e-6 < p @ t < hi - 1e-6), key=lambda p: abs(p @ t - mid))  # steps
    # Interior vertices of the outer loop along t (e.g. a curved rail or RRR/BR/TR imprint junction that is
    # not a straight vertical edge): cut planes containing d through those vertices resolve the non-mappable side.
    cands += sorted((p for p in q if lo + 1e-6 < p @ t < hi - 1e-6), key=lambda p: abs(p @ t - mid))
    seen = []
    for p in cands:
        u = float(p @ t)
        if any(abs(u - s) < 1e-4 for s in seen):
            continue
        seen.append(u)
        out.append((np.asarray(p, float), t.copy(), np.asarray(p, float), "side_face"))
    return out[:10]


def _arc_span(e) -> float:
    """The angle a circle edge spans (start -> mid -> end)."""
    c = e["centre"]
    a, m, b = (np.asarray(x, float) - c for x in (e["start"], e["mid"], e["end"]))

    def ang(x, y):
        return float(np.arccos(np.clip(x @ y / (np.linalg.norm(x) * np.linalg.norm(y)), -1.0, 1.0)))

    return ang(a, m) + ang(m, b)


def corner_candidates(kernel, cg: CellGeom, d, deg: float, width: float) -> list:
    """Sharp corners of the cell's cap faces: [(point, normal, anchor, "cap_corner")], at most 6."""
    from ada.cad import POINT_ON

    dn = np.asarray(d, float) / np.linalg.norm(d)
    out = []

    def on_face(p):
        return kernel.classify(cg.shape, np.asarray(p, float)[None], 1e-6)[0] == POINT_ON

    for f in cg.faces():
        if f["kind"] != "plane" or f["normal"] is None or abs(float(np.asarray(f["normal"], float) @ dn)) < 0.999:
            continue
        ends: dict = {}
        for e in f["edges"]:
            if e["kind"] not in ("line", "circle") or (e["kind"] == "circle" and e["centre"] is None):
                continue
            if np.linalg.norm(e["start"] - e["end"]) <= 1e-12:
                continue  # a closed circle has no corner
            for p, t in _tangents(e):
                ends.setdefault(tuple(np.round(p, 6)), []).append((t, p, e))
        for lst in ends.values():
            if len(lst) != 2:
                continue
            (t1, p, e1), (t2, _, e2) = lst
            ang = float(np.degrees(np.arccos(np.clip(t1 @ t2, -1.0, 1.0))))
            if ang <= 0.05:  # a cusp: cut across the common tangent where the two are `width` apart
                arc = [(e_, t_) for e_, t_ in ((e1, t1), (e2, t2)) if e_["kind"] == "circle"]
                if len(arc) != 1:
                    continue
                e_, t_ = arc[0]
                R = float(e_["radius"])
                L = float(np.sqrt(2.0 * R * width))
                if L > 0.8 * R or L / R > 0.9 * _arc_span(e_):
                    continue
                phi = 0.5 * L / R
                pa = e_["centre"] + np.cos(phi) * (p - e_["centre"]) + np.sin(phi) * R * t_
                if not on_face(0.5 * (p + 0.5 * L * t1 + pa)):
                    continue
                b_ = t1 - (t1 @ dn) * dn
                b_ = b_ / np.linalg.norm(b_)
                q = p + L * b_
                out.append((q, b_.copy(), q, "cap_corner"))
                continue
            if not ang < deg:
                continue
            b_ = t1 + t2
            b_ = b_ - (b_ @ dn) * dn
            if np.linalg.norm(b_) < 1e-9:
                continue
            b_ = b_ / np.linalg.norm(b_)
            L = 0.5 * width / np.tan(np.radians(0.5 * ang))
            if not on_face(p + min(L, 0.02) * b_):  # the material lies between the two edges
                continue
            q = p + L * b_
            out.append((q, b_.copy(), q, "cap_corner"))
    return out[:6]


def mesher_loop(kernel, state, body: str, d, st: dict, cfg=None, removed=(), opt_budget=None) -> None:
    """See the module docstring. ``cfg``: a :class:`~ada.fem.hexpipe.config.HexPipeConfig` (its
    ``partition`` side_* / cap_* fields and ``mesh`` sizes) or None. Adds its cuts to ``st["cuts"]``
    and its counts to ``st["sweep_loop"]``."""
    from ...classify.topo_sweep import VT_DEFAULT, classify_rounds
    from ...classify.topology import from_shapes
    from ...config import HexPipeConfig

    cfg = cfg or HexPipeConfig()
    pc, mc = cfg.partition, cfg.mesh
    if not pc.mesher_test or d is None or not state.ids():
        return
    d = np.asarray(d, float)
    du = d / np.linalg.norm(d)
    esize = float(mc.element_size)
    nl = int(mc.min_layers)
    lsize = float(mc.layer_size or esize)
    vtol = float(mc.vt or VT_DEFAULT)
    min_t = float(pc.side_min)
    ob_ = int(pc.opt_budget if opt_budget is None else opt_budget)
    t0 = time.perf_counter()
    ms = {"cuts": 0, "side_cuts": 0, "cap_cuts": 0, "tried": 0, "rounds": 0, "thin_rejects": 0, "refused": 0}
    tried: set = set()
    corner_cache: dict[int, list] = {}
    why_not: dict = {}
    for it in range(int(pc.side_iters) + 1):
        vols = sorted(state.ids())
        dir_of = {v: (d, v, None) for v in vols}
        try:
            topo = from_shapes(kernel, [state.shape(v) for v in vols], vols)
            vt, _tps, why_not, _, _ = classify_rounds(
                topo,
                dir_of,
                vols,
                vtol,
                lsize,
                esize,
                nl,
                float(mc.ar_inplane),
                float(mc.short_edge_rel),
                (),
                on_segment_batch_fn=kernel.vt_on_segment_batch,
            )
        except Exception as exc:  # noqa: BLE001 - the partition stands as it is
            ms["error"] = str(exc)[:160]
            why_not = {}
            break
        fails = dict(vt.failed)
        if it == 0:
            ms["refused_first"] = len(why_not)
            ms["refused_first_volume"] = round(float(sum(state.volume(v) for v in why_not if v in vols)), 6)
        if it == pc.side_iters or time.perf_counter() - t0 > pc.side_seconds:
            if it < pc.side_iters:
                ms["budget_stop"] = f"stopped after {time.perf_counter() - t0:.0f} s"
            break
        todo = []
        for v, tp in fails.items():
            if state.volume(v) < pc.side_min_vol:
                continue
            try:
                c_pts = np.vstack([topo.face_vertices(f) for f in topo.faces_of(v)] or [np.zeros((0, 3))])
                cs = defect_candidates(vt, tp, d, cell_pts=c_pts)
            except Exception:  # noqa: BLE001 - no candidates for this defect
                cs = []
            if not pc.cap_imprint_cuts:
                cs = [c for c in cs if c[3] != "cap_imprint"]
            if cs:
                todo.append((state.volume(v), v, kernel.inside_point(state.shape(v)), cs))
        if pc.cap_corner_deg > 0:
            have = {x[1] for x in todo}
            for v in vols:
                if v in have:
                    continue
                m_ = state.volume(v)
                if m_ < pc.cap_corner_min_vol:
                    continue
                if v in corner_cache:
                    cs = corner_cache[v]
                else:
                    try:
                        cs = corner_candidates(
                            kernel,
                            CellGeom(kernel, state.shape(v)),
                            d,
                            pc.cap_corner_deg,
                            max(min_t, pc.cap_corner_width),
                        )
                    except Exception:  # noqa: BLE001 - no corner verdict: no corner cut
                        cs = []
                    corner_cache[v] = cs
                if cs:
                    todo.append((m_, v, kernel.inside_point(state.shape(v)), cs))
        todo.sort(key=lambda x: -x[0])
        progress = 0
        for _, v, at, cs in todo:
            if time.perf_counter() - t0 > pc.side_seconds:
                break
            if ob_ >= 0 and ms["cuts"] + (st.get("sweep_loop") or {}).get("arc_cuts", 0) >= ob_:
                ms["capped"] = f"small plate: no more than {ob_} arc / side cuts"
                break
            if v in state.ids() and kernel.inside(state.shape(v), np.asarray(at)[None])[0]:
                cell = v
            else:
                cell = next(iter(find_cells(kernel, state, at)), None)
            if cell is None:
                continue
            P = CellGeom(kernel, state.shape(cell)).samples()
            if not len(P):
                continue
            for p0, n, anchor, src in cs:
                nn = n if n[int(np.argmax(np.abs(n)))] > 0 else -n
                key = (tuple(np.round(nn, 5)), round(float(p0 @ nn), 4), tuple(np.round(at, 3)))
                if key in tried:
                    continue
                tried.add(key)
                crosses, thin = crossing(P, p0, n, SIDE_EPS)
                if not crosses:
                    continue
                if thin < min_t:
                    ms["thin_rejects"] += 1
                    continue
                if _vetoed(p0, n, removed):
                    ms["vetoed_by_removed_face"] = ms.get("vetoed_by_removed_face", 0) + 1
                    continue
                ms["tried"] += 1
                shape = state.shape(cell)
                sec = plane_section(kernel, shape, p0, n, anchor, st, anchored=True)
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
                        ALGORITHMS[src],
                        pieces,
                        points=[p0, p0 + np.cross(n, du), p0 + du],
                        section_points=sps_,
                        why=str(why_not.get(v, ""))[:80],
                    )
                    ms["cuts"] += 1
                    ms["side_cuts" if src == "side_face" else "cap_cuts"] += 1
                    if src == "cap_corner":
                        ms["corner_cuts"] = ms.get("corner_cuts", 0) + 1
                    progress += 1
                    break
                ms["refused"] += 1
        ms["rounds"] = it + 1
        if not progress:
            break
    left = []
    for v, why in why_not.items():
        if v not in state.ids():
            continue
        left.append(
            {
                "at": np.round(kernel.inside_point(state.shape(v)), 4).tolist(),
                "volume": round(state.volume(v), 7),
                "why": str(why)[:90],
            }
        )
    left.sort(key=lambda x: -x["volume"])
    ms["leftovers"] = len(left)
    ms["leftover_volume"] = round(sum(x["volume"] for x in left), 6)
    ms["leftovers_by_locator"] = left[:25]
    ms["seconds"] = round(time.perf_counter() - t0, 2)
    st["mesher_loop"] = ms
    ss = st.setdefault("sweep_loop", {"cuts": 0, "tried": 0, "thin_rejects": 0})
    ss["cuts"] = ss.get("cuts", 0) + ms["cuts"]
    for k in ("side_cuts", "cap_cuts"):
        ss[k] = ss.get(k, 0) + ms[k]
