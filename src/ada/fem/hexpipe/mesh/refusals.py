"""The mesher's feedback to the partition: a structured record of every refused cell and up to
``REFINE_MAX`` cut planes (each containing the cell's sweep direction) that remove the cause of the
refusal or leave it in a small cell."""

from __future__ import annotations

import math
from collections import defaultdict

import numpy as np

REFINE_SNAP = (
    5e-3  # a cut plane closer than this to a vertex of the cell goes through it; no cut closer to the boundary
)
REFINE_MAX = 3  # cuts proposed per cell
REFINE_MARGIN = 2.0  # isolation: the cut lies this many in-plane element sizes from the bad spot


def _unit(x):
    x = np.asarray(x, float)
    n = float(np.linalg.norm(x))
    return x / n if n > 0 else x


def _inside_segs(Q, S):
    """Even-odd test of the points Q (m, 2) against the segments S (k, 2, 2) (no order needed)."""
    x1, y1, x2, y2 = S[:, 0, 0], S[:, 0, 1], S[:, 1, 0], S[:, 1, 1]
    out = np.zeros(len(Q), bool)
    for i in range(0, len(Q), 2048):
        qx, qy = Q[i : i + 2048, :1], Q[i : i + 2048, 1:]
        cond = (y1 > qy) != (y2 > qy)
        with np.errstate(divide="ignore", invalid="ignore"):
            xi = x1 + (qy - y1) * (x2 - x1) / (y2 - y1)
        out[i : i + 2048] = (cond & (qx < xi)).sum(1) % 2 == 1
    return out


def _dist_segs(Q, S):
    a, b = S[:, 0], S[:, 1]
    ab = b - a
    L2 = np.maximum((ab * ab).sum(1), 1e-30)
    out = np.zeros(len(Q))
    for i in range(0, len(Q), 2048):
        q = Q[i : i + 2048, None, :]
        t = np.clip(((q - a) * ab).sum(2) / L2, 0, 1)
        out[i : i + 2048] = np.linalg.norm(q - (a + t[..., None] * ab), axis=2).min(1)
    return out


class _CellGeo:
    """A refused cell as the cut proposals see it: its vertices (its own and the neighbours' on its boundary: the
    virtual topology's), its footprint (the bottom cap's outline) sampled on a grid in the in-plane axes (u, w) -
    the dominant directions of its straight cap edges - at mid height."""

    def __init__(self, vt, v, d, tp, hs, inside):
        """``inside``: points (m, 3) -> bool (m,), in or on the cell (the CAD backend's classification)."""
        self.vt, self.v, self.hs, self.tp, self.inside = vt, v, hs, tp, inside
        self.d = d = _unit(d)
        alle = set()
        for f in vt.topo.faces_of(v):
            if vt.vface.get(f) is not None:
                alle.update(e for lp in vt.loops[f] for e, _ in lp)
        cl = sorted({x for e in alle for x in (vt.ve_a[e], vt.ve_b[e])})
        self.V = vt.rep[cl].reshape(-1, 3)
        self.M3, self.ext, self.area = np.zeros((0, 3)), 0.0, 0.0
        if not cl:  # (a cell collapsed by the virtual topology)
            return
        h = self.V @ d
        self.w0, self.ext = 0.5 * float(h.min() + h.max()), float(h.max() - h.min())
        pr = getattr(tp, "prism", None)
        cnt, seen = defaultdict(int), set()
        for f in pr.bottom if pr is not None else ():
            vf = vt.vface.get(f)
            if vf is None or vf in seen or f not in vt.loops:
                continue
            seen.add(vf)
            for lp in vt.loops[f]:
                for e, _ in lp:
                    cnt[e] += 1
        self.bedges = sorted(e for e, n in cnt.items() if n == 1)
        segs = []
        for e in self.bedges:
            P = vt.points(e, 1 if vt.ve_curve[e] is None else 8)
            segs += [(P[i], P[i + 1]) for i in range(len(P) - 1)]
        axs = (
            [s for s in segs]
            if segs
            else [(vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]]) for e in alle if vt.ve_curve[e] is None]
        )
        self.u = self._axis(axs)
        self.w = np.cross(d, self.u)
        cu, cw = self.V @ self.u, self.V @ self.w

        def ax(lo, hi):
            n = int(np.clip(math.ceil((hi - lo) / (0.5 * hs)), 6, 96))
            g = max(hi - lo, 1e-9) / n
            return lo + g * (np.arange(n) + 0.5), g

        gu, self.gu = ax(float(cu.min()), float(cu.max()))
        gw, self.gw = ax(float(cw.min()), float(cw.max()))
        self.ga = self.gu * self.gw
        Q = np.array(np.meshgrid(gu, gw, indexing="ij")).reshape(2, -1).T
        P3 = Q[:, :1] * self.u + Q[:, 1:] * self.w + self.w0 * d
        if segs:
            S2 = np.array([[[a @ self.u, a @ self.w], [b @ self.u, b @ self.w]] for a, b in segs])
            ins = _inside_segs(Q, S2)
            self.depth = _dist_segs(Q[ins], S2) if ins.any() else np.zeros(0)
        else:  # (no cap known: the solid itself)
            ins = np.asarray(inside(P3), bool)
            out = Q[~ins]
            self.depth = (
                np.array([np.linalg.norm(out - q, axis=1).min() for q in Q[ins]])
                if len(out) and ins.any()
                else np.full(int(ins.sum()), min(self.gu, self.gw))
            )
        self.M3 = P3[ins]
        self.area = len(self.M3) * self.ga

    def flat(self, x):
        x = np.asarray(x, float)
        return x - np.multiply.outer(x @ self.d, self.d)

    def _axis(self, segs):
        d = self.d
        e1 = _unit(np.cross(d, [1.0, 0, 0] if abs(d[0]) < 0.9 else [0, 1.0, 0]))
        e2 = np.cross(d, e1)
        if not segs:
            return e1
        A = np.array([b - a for a, b in segs])
        x, y = A @ e1, A @ e2
        L = np.hypot(x, y)
        ang = np.degrees(np.arctan2(y, x)) % 90.0  # (perpendicular edges count together)
        H = np.bincount(np.floor(ang).astype(int) % 90, weights=L, minlength=90)
        k = int(np.argmax(H + np.roll(H, 1) + np.roll(H, -1)))
        df = (ang - (k + 0.5) + 45.0) % 90.0 - 45.0
        sel = np.abs(df) <= 1.5
        if (
            sel.any()
        ):  # (the direction of the longest edge there and of those parallel to it, not a mean over near-parallel ones)
            sel &= np.abs(df - df[int(np.argmax(np.where(sel, L, -1.0)))]) <= 0.02
        a = math.radians(k + 0.5 + (float((df[sel] * L[sel]).sum() / L[sel].sum()) if L[sel].sum() > 0 else 0.0))
        return math.cos(a) * e1 + math.sin(a) * e2

    def locator(self):
        """A point well inside the cell: the footprint sample furthest from the outline, checked on the solid."""
        for i in np.argsort(-self.depth)[:12]:
            p = self.M3[i]
            try:
                if bool(self.inside(np.asarray(p, float)[None])[0]):
                    return p
            except Exception:
                break
        return None

    # -- planes (n, o): n . x = o, n across d
    def snap(self, n, o):
        off = self.V @ n - o
        a = np.abs(off)
        if (a <= 1e-6).any() or not (a < REFINE_SNAP).any():
            return o
        return o + float(off[int(np.argmin(a))])

    def splits(self, n, o):
        off = self.V @ n - o
        # (vertices of the footprint on both sides: the plane, which contains d, crosses the cell)
        return bool(len(off) and off.max() > REFINE_SNAP and off.min() < -REFINE_SNAP)

    def plane(self, n, p):
        """The snapped plane through p with the normal n (made perpendicular to d), or None when it does not split the cell."""
        n = _unit(self.flat(n))
        if not np.linalg.norm(n) > 0.5:
            return None
        o = self.snap(n, float(n @ np.asarray(p, float)))
        return (n, o) if self.splits(n, o) else None

    def record(self, n, o, sub=None, extra=None):
        if extra and extra.get("point") is not None:  # (a local cut given by its own segment)
            p = np.asarray(extra["point"], float)
            p = p - (p @ n - o) * n + (self.w0 - p @ self.d) * self.d
            if n[int(np.argmax(np.abs(n)))] < 0:
                n = -n
            return {
                "point": [round(float(x), 6) for x in p],
                "normal": [round(float(x), 9) for x in n],
                "extent": round(float(extra["extent"]), 4),
            }
        s = self.M3 @ n - o
        t = np.cross(self.d, n)
        band = max(self.gu, self.gw)
        near = np.abs(s) <= band
        if not near.any():
            near = np.abs(s) <= np.abs(s).min() + 1e-12
        loc = near & sub if sub is not None and (near & sub).any() else near
        tt = self.M3[loc] @ t
        mid = 0.5 * float(tt.min() + tt.max())
        i = int(np.nonzero(loc)[0][int(np.argmin(np.abs(tt - mid)))])
        p = self.M3[i] - s[i] * n
        if n[int(np.argmax(np.abs(n)))] < 0:
            n = -n
        out = {"point": [round(float(x), 6) for x in p], "normal": [round(float(x), 9) for x in n]}
        return out

    # -- proposals
    def hole_cuts(self):
        """Single cut plane through any internal hole loop on a cap face (containing d): splits an
        annular cell into two clean 1-loop C-shaped halves."""
        vt, tp = self.vt, self.tp
        if tp is None:
            return []
        for f in list(tp.bottom) + list(tp.top):
            rf = vt.vf_face[f]
            loops = vt.loops.get(rf, ())
            if len(loops) < 2:
                continue
            l_pts = []
            l_span = []
            for lp in loops:
                pts = []
                for e, _ in lp:
                    P = vt.points(e, 1 if vt.ve_curve[e] is None else 12)
                    pts.append(P)
                X = np.vstack(pts) if pts else np.zeros((0, 3))
                if not len(X):
                    l_pts.append(X)
                    l_span.append(0.0)
                    continue
                lu, lw = X @ self.u, X @ self.w
                l_pts.append(X)
                l_span.append(float((lu.max() - lu.min()) * (lw.max() - lw.min())))
            if not l_span or max(l_span) <= 0.0:
                continue
            outer_i = int(np.argmax(l_span))
            outer_P = l_pts[outer_i]
            span_u = float((outer_P @ self.u).max() - (outer_P @ self.u).min())
            span_w = float((outer_P @ self.w).max() - (outer_P @ self.w).min())
            normals = (self.u, self.w) if span_w <= span_u else (self.w, self.u)
            out = []
            for li, X in enumerate(l_pts):
                if li == outer_i or not len(X):
                    continue
                hc = X.mean(axis=0)
                for idx_n, n_ in enumerate(normals):
                    pl = self.plane(n_, hc)
                    if pl is not None:
                        ex = {"hole": True, **({"fallback": True} if idx_n > 0 else {})}
                        out.append(pl + (None, ex))
            if out:
                return out[:2]
        return []

    def isolate(self, pts, axes=None, kmax=REFINE_MAX):
        """Planes that leave the bad spot ``pts`` in a small cell: on each in-plane axis the two planes at REFINE_MARGIN
        element sizes from it, taken in the order of the area they free. [(n, o, the region the cut has to cross or None)]
        """
        a1, a2 = axes or (self.u, self.w)
        pts = np.atleast_2d(np.asarray(pts, float))
        m = REFINE_MARGIN * self.hs
        cand = []
        for n in (a1, a2):
            n = _unit(self.flat(n))
            c = pts @ n
            for sg, b in ((1.0, float(c.max())), (-1.0, float(c.min()))):
                o = self.snap(n, b + sg * m)
                if sg * (o - b) < 0.5 * self.hs:  # (snapped onto the bad spot)
                    continue
                if self.splits(n, o):
                    cand.append((n, o, sg))
        cur = np.ones(len(self.M3), bool)
        out = []
        while cand and len(out) < kmax:
            fr, k = max((int((cur & (sg * (self.M3 @ n - o) > 0)).sum()), -k) for k, (n, o, sg) in enumerate(cand))
            if fr * self.ga < 4 * self.hs**2:
                break
            n, o, sg = cand.pop(-k)
            cur &= ~(sg * (self.M3 @ n - o) > 0)
            out.append((n, o, None, {"tip_volume": round(float(cur.sum() * self.ga * self.ext), 9)}))
        self.rest = float(cur.sum() * self.ga)  # (what stays with the bad spot)
        return out

    def tip(self, corner, ea=None, eb=None):
        """The cut that removes a sharp own corner of the cap (two cap edges meeting at a few degrees, or an arc
        running out tangent to an edge): across the straighter / longer of the two edges, where the tip is one
        element wide (or at the end of the shorter edge). ((n, o) or None, {angle, lengths, offset})"""
        vt, tp = self.vt, self.tp
        adj = defaultdict(set)
        for e in {e for f in list(tp.bottom) + list(tp.top) for lp in vt.loops[vt.vf_face[f]] for e, _ in lp}:
            if vt.ve_a[e] != vt.ve_b[e]:
                adj[vt.ve_a[e]].add((e, vt.ve_b[e]))
                adj[vt.ve_b[e]].add((e, vt.ve_a[e]))
        if not adj:
            return None, None, {}
        ks = list(adj)
        dd = np.linalg.norm(vt.rep[ks] - np.asarray(corner, float), axis=1)
        c = ks[int(np.argmin(dd))]
        if dd.min() > 1e-4 + vt.tol or len(adj[c]) < 2:
            return None, None, {}
        pc = vt.rep[c]

        def pts(e, frm):
            P = vt.points(e, 1 if vt.ve_curve[e] is None else 24)
            return P if vt.ve_a[e] == frm else P[::-1]

        nbs = sorted(adj[c])
        dirs = [_unit(self.flat(pts(e, c)[1] - pc)) for e, _ in nbs]
        if len(nbs) > 2:  # (a vertex of the cap's imprints: the two edges the bad element lies between)
            if ea is None or eb is None:
                return None, None, {}
            k1 = int(np.argmax([x @ _unit(self.flat(ea)) for x in dirs]))
            k2 = int(np.argmax([x @ _unit(self.flat(eb)) if k != k1 else -2.0 for k, x in enumerate(dirs)]))
            nbs, dirs = [nbs[k1], nbs[k2]], [dirs[k1], dirs[k2]]
        arms = []
        for (e, nb), d0 in zip(nbs, dirs):
            P = [self.flat(x - pc) for x in pts(e, c)]
            prev, cur, straight = c, nb, vt.ve_curve[e] is None
            for _ in range(256 if straight else 0):  # (a straight arm goes on over the vertices on its line)
                nx = [
                    (e2, x)
                    for e2, x in adj[cur]
                    if x != prev
                    and vt.ve_curve[e2] is None
                    and _unit(self.flat(vt.rep[x] - vt.rep[cur])) @ d0 >= math.cos(math.radians(2.0))
                ]
                if len(nx) != 1 or cur == c:
                    break
                prev, cur = cur, nx[0][1]
                P.append(self.flat(vt.rep[cur] - pc))
            P = np.array(P)
            arms.append((straight, float(np.linalg.norm(np.diff(P, axis=0), axis=1).sum()), P, e))
        arms.sort(key=lambda x: (not x[0], -x[1]))
        (s1, L1, P1, e1_), (s2, L2, P2, e2_) = arms
        # is an arm an edge of the cap's OUTLINE (a boundary of the cell) or an imprint on the cap (the cell goes on under it)?
        outl = set()
        for cap in (tp.bottom, tp.top):
            cnt = defaultdict(int)
            for f in cap:
                for lp in vt.loops[vt.vf_face[f]]:
                    for e, _ in lp:
                        cnt[e] += 1
            outl.update(e for e, n_ in cnt.items() if n_ == 1)
        o1, o2 = e1_ in outl, e2_ in outl
        w1 = _unit(P1[-1])
        ang = math.acos(float(np.clip(dirs[0] @ dirs[1], -1, 1)))
        t2 = P2 @ w1
        gap = np.linalg.norm(P2 - np.outer(t2, w1), axis=1)
        det = {
            "angle_deg": round(math.degrees(ang), 2),
            "edges_mm": [round(L1 * 1e3, 2), round(L2 * 1e3, 2)],
            "curved": not (s1 and s2),
            "offset_mm": round(float(gap[-1]) * 1e3, 3),
            "corner": [round(float(x), 5) for x in pc],
        }
        det["_edges"] = [e for e, _ in nbs]
        if ang > math.radians(30.0):
            return None, det, {}
        k = next((k for k in range(1, len(gap)) if gap[k] >= self.hs), None)
        if k is None:
            t = float(t2.max())
        else:
            t = float(t2[k - 1] + (t2[k] - t2[k - 1]) * (self.hs - gap[k - 1]) / max(gap[k] - gap[k - 1], 1e-30))
            if t >= float(t2.max()) - REFINE_SNAP:
                t = float(t2.max())
        det["tip_area"] = float(0.5 * np.abs(np.diff(t2) * (gap[1:] + gap[:-1]))[: (k or len(gap))].sum())
        if t > float(np.linalg.norm(P1[-1])) - REFINE_SNAP:
            t = float(np.linalg.norm(P1[-1]))  # (the straight edge ends first: through its end)
        tv = {"tip_volume": round(det["tip_area"] * self.ext, 9)}
        det["arms_on_outline"] = [bool(o1), bool(o2)]
        # the THROUGH plane along a straight arm that is an imprint (tangent to the other arm at the corner): the cusp
        # between the arms becomes its own cell (an across cut alone would end on the imprint: a crack, not a cut)
        along = None
        for st_, P_, on_ in ((s2, P2, o2), (s1, P1, o1)):
            if st_ and not on_:
                along = self.plane(np.cross(self.d, _unit(P_[-1])), pc)
                if along is not None:
                    break
        sliver = k is None and float(gap.max()) < REFINE_SNAP
        if sliver:
            # two straight edges a few mm apart at their far ends (an imprint beside an edge): no cut across removes it
            det["sliver"] = True
            hint = {
                "hint": f"sliver {det['offset_mm']} mm wide, {det['edges_mm'][1]} mm long: better removed in the partition (snap the imprint)"
            }
            if along is None:
                for st_, P_ in ((s2, P2), (s1, P1)):
                    if st_:
                        along = self.plane(np.cross(self.d, _unit(P_[-1])), pc)
                        if along is not None:
                            break
            if along is not None:
                return (
                    [
                        along
                        + (
                            None,
                            {
                                **hint,
                                "tip_volume": round(
                                    float(0.5 * np.abs(np.diff(t2) * (gap[1:] + gap[:-1])).sum()) * self.ext, 9
                                ),
                            },
                        )
                    ],
                    det,
                    {},
                )
        out = [along + (None, dict(tv, hint="along the imprint arm of the cusp"))] if along is not None else []
        if t >= REFINE_SNAP:
            across = self.plane(w1, pc + t * w1)
            if across is not None:
                ex = dict(tv)
                mono = bool(np.all(np.diff(t2) > 0))
                gt = float(np.interp(t, t2, gap)) if mono else float(gap[-1])
                # a LOCAL cut only where both its ends lie on the cell's boundary (both arms on the outline, or the
                # imprint arm made a boundary by the cut along it); from arm to arm, the point at mid gap
                if ((o1 and o2) or along is not None) and mono and gt < 0.5 * float(np.linalg.norm(P1[-1])):
                    q2 = np.array([np.interp(t, t2, P2[:, i]) for i in range(3)])
                    ex.update(point=pc + 0.5 * (t * w1 + q2), extent=0.5 * float(np.linalg.norm(q2 - t * w1)))
                out.append(across + (None, ex))
        return (out or None), det, {}

    def seg_planes(self, segs, near=None):
        """The planes through the segments and d, the longest total length (the most of the points ``near``) first."""
        groups = []
        for a, b in segs:
            t = self.flat(np.asarray(b, float) - np.asarray(a, float))
            L = float(np.linalg.norm(t))
            if L < 1e-9:
                continue
            n = _unit(np.cross(self.d, t))
            if n[int(np.argmax(np.abs(n)))] < 0:
                n = -n
            o = float(n @ np.asarray(a, float))
            for g in groups:
                if abs(g[0] @ n) > 0.99995 and abs(g[1] - o * np.sign(g[0] @ n)) < 1e-3:
                    g[2] += L
                    break
            else:
                groups.append([n, o, L])
        if near is not None and len(near):
            for g in groups:
                g[2] *= 1 + int((np.abs(np.asarray(near) @ g[0] - g[1]) < 0.5 * self.hs).sum())
        out = []
        self.rejected = []  # (planes that would leave a strip narrower than REFINE_SNAP: [strip width, a point])
        for n, o, L in sorted(groups, key=lambda g: -g[2]):
            pl = self.plane(n, o * n)
            if pl is not None:
                out.append(pl)
            else:
                off = self.V @ n - o
                k = int(np.argmin(np.abs(off)))
                self.rejected.append((float(min(off.max(), -off.min())), self.V[k]))
        return out

    def chain_pts(self, ch):
        vt = self.vt
        return vt.rep[[vt.start(ch[0])] + [vt.end(s) for s in ch]]

    def side_split(self, ch):
        """Planes across a side face (chains B, R, T, R) through the vertices of one cap chain that the other has
        not: [(how central, plane)], and the near misses (a vertex within REFINE_SNAP of one on the other chain)."""
        B, T = self.chain_pts(ch[0]), self.chain_pts(ch[2])
        t = _unit(self.flat(B[-1] - B[0]))
        if not np.linalg.norm(t) > 0.5:
            t = _unit(self.flat(T[-1] - T[0]))
        sB, sT = B @ t, T @ t
        lo, hi = float(min(sB.min(), sT.min())), float(max(sB.max(), sT.max()))
        out, miss = [], []
        for P_, s_, oth in ((B, sB, sT), (T, sT, sB)):
            for p, s in zip(P_[1:-1], s_[1:-1]):
                gap = float(np.abs(oth - s).min())
                if gap > REFINE_SNAP:
                    pl = self.plane(t, p)
                    if pl is not None:
                        out.append((min(s - lo, hi - s), pl))
                elif gap > 1e-6:
                    miss.append({"at": [round(float(x), 5) for x in p], "offset_mm": round(gap * 1e3, 3)})
        return out, miss

    def bisect(self):
        c = [(float((self.M3 @ n).max() - (self.M3 @ n).min()), k) for k, n in enumerate((self.u, self.w))]
        for _, k in sorted(c, reverse=True):
            n = (self.u, self.w)[k]
            pl = self.plane(n, float(np.median(self.M3 @ n)) * n)
            if pl is not None:
                return [pl]
        return []


def refine_cuts(vt, cells, tps_all, dir_of, why_all, fail_info, M, opts, inside_of):
    """For every refused cell: a structured record of the refusal and up to REFINE_MAX cut planes (each containing the
    cell's sweep direction) that remove its cause or leave it in a small cell. See the report keys
    ``refine_cuts`` / ``refusal_records`` / ``refine_skipped``."""
    ar_in = opts.ar_inplane
    lsize = opts.layer_size or opts.element_size
    cuts, records, offs = [], [], []
    vvert_faces: dict[int, set[int]] = defaultdict(set)
    for nf_, lps_ in vt.loops.items():
        if vt.topo.faces[nf_].planar and vt.topo.faces[nf_].normal is not None:
            for lp_ in lps_:
                for ve_, _ in lp_:
                    vvert_faces[vt.ve_a[ve_]].add(nf_)
                    vvert_faces[vt.ve_b[ve_]].add(nf_)
    skipped = {"count": 0, "volume": 0.0, "cells": []}

    def skip(rec, reason):
        skipped["count"] += 1
        skipped["volume"] += rec["volume"]
        skipped["cells"].append({"cell": rec["cell"], "plate": rec["plate"], "volume": rec["volume"], "reason": reason})

    def r5(p):
        return [round(float(x), 5) for x in p]

    for v, why in why_all.items():
        c = cells[v]
        d_ = dir_of[v][0]
        tp = tps_all.get(v)
        info = fail_info.get(v) or {}
        kind = info.get("kind")
        defect = tp.defect if tp is not None and not tp.ok else None
        cls = (
            "mesh_quality"
            if kind == "quality"
            else (
                "mesh_seed"
                if kind in ("seed", "seed_cycle")
                else (
                    "mesh_caps"
                    if kind in ("planes", "capnodes") or (defect and defect[0] == "caps")
                    else "mesh_side_face" if defect and defect[0] == "side" else "mesh_other"
                )
            )
        )
        rec = {
            "cell": c.id,
            "plate": c.body,
            "volume": float(c.volume),
            "class": cls,
            "why": why,
            "point": None,
            "sweepable": d_ is not None,
            "proposals": 0,
        }
        records.append(rec)
        if d_ is None:
            skip(rec, "no sweep direction")
            continue
        try:
            ext0 = tp.prism.extent if tp is not None and tp.prism is not None and tp.prism.extent > 0 else None
            hs = M.size.get(v) or (
                min(opts.element_size, ar_in * ext0 / max(opts.min_layers, math.ceil(ext0 / lsize - 1e-9)))
                if ext0
                else opts.element_size
            )
            g = _CellGeo(vt, v, d_, tp, hs, inside_of(v))
            d = g.d
            if not len(g.M3):
                skip(rec, "footprint too thin to sample")
                continue
            loc = g.locator()
            det, props, low = {}, [], False  # props: (n, o, region or None)
            if kind == "quality":
                p = np.asarray(info["point"], float)
                rec["point"] = r5(p)
                if info.get("short") is not None and info["short"] < REFINE_SNAP:
                    det["short_edge_mm"] = round(info["short"] * 1e3, 3)
                    offs.append(
                        {
                            "cell": c.id,
                            "plate": rec["plate"],
                            "kind": "stretched elements on a short edge",
                            "at": rec["point"],
                            "offset_mm": det["short_edge_mm"],
                            "length_mm": None,
                            "_edges": [],
                        }
                    )
                if info.get("own"):
                    pl, cd, ex = g.tip(info["corner"], info.get("ea"), info.get("eb"))
                    if isinstance(pl, list):
                        props += pl
                        pl = None
                    det["corner"] = cd
                    if cd and cd.get("offset_mm", 1e9) < REFINE_SNAP * 1e3:
                        offs.append(
                            {
                                "cell": c.id,
                                "plate": rec["plate"],
                                "kind": "cap edges meeting at %.2f deg%s"
                                % (cd["angle_deg"], " (arc)" if cd["curved"] else ""),
                                "at": cd["corner"],
                                "offset_mm": cd["offset_mm"],
                                "length_mm": cd["edges_mm"][1],
                                "_edges": cd["_edges"],
                            }
                        )
                    if pl is not None:
                        props.append(pl + (None, ex))
                    elif not props and cd and cd.get("tip_area") and g.area < 3 * cd["tip_area"] + 4 * hs**2:
                        det["residual_tip"] = True
                if not det.get("residual_tip"):
                    if not props:
                        props += g.hole_cuts()
                    if not props:
                        props += g.isolate(p)
                    elif len(props) < REFINE_MAX:
                        # Fallback isolation cuts: executed by refine only if the primary tip cut is refused.
                        for n_, o_, sub_, ex_ in g.isolate(p, kmax=REFINE_MAX - len(props)):
                            props.append((n_, o_, sub_, {**ex_, "fallback": True}))
            elif kind == "seed":
                f, ch = info["face"], info["ch"]
                m, mt, n, n2 = info["counts"]
                rec["point"] = r5(vt.rep[[vt.ve_a[e] for x in ch for e, _ in x]].mean(0))
                if m != mt:
                    sp, det["near_miss"] = g.side_split(ch)
                    offs.extend(
                        {
                            "cell": c.id,
                            "plate": rec["plate"],
                            "kind": "vertices of the two cap chains of a side face nearly above each other",
                            "_edges": [e for e, _ in ch[0] + ch[2]],
                            **x,
                        }
                        for x in det["near_miss"]
                    )
                    props += [pl + (None,) for _, pl in sorted(sp, key=lambda x: -x[0])]
                if n != n2 or not props:
                    r = ch[1] if n > n2 else ch[3]
                    # Prefer planar faces of neighbouring cells touching the unbalanced side face
                    # whose normals are nearly perpendicular to ``d`` (e.g. outer side faces of a
                    # butt-welded nearly-parallel plate): cutting along those exact neighbour faces
                    # aligns the partition with the neighbour interface instead of an arbitrary offset.
                    cell_fset = set(vt.topo.faces_of(v))
                    side_verts = {k for x in ch for e, _ in x for k in (vt.ve_a[e], vt.ve_b[e])}
                    cand_nbs = {nf_ for vk in side_verts for nf_ in vvert_faces.get(vk, ())} - cell_fset
                    nb_planes = []
                    for nf_ in cand_nbs:
                        fo = vt.topo.faces[nf_]
                        if fo.normal is None or fo.centroid is None:
                            continue
                        nn_f = _unit(fo.normal)
                        if abs(float(nn_f @ d)) > math.sin(math.radians(15.0)):
                            continue
                        pl = g.plane(nn_f, fo.centroid)
                        if pl is not None:
                            nb_planes.append((vt.topo.face_area(nf_), pl))
                    for _, pl in sorted(nb_planes, key=lambda x: -x[0])[:1]:
                        props.append(pl + (None,))
                    t = _unit(g.flat(g.chain_pts(ch[0])[-1] - g.chain_pts(ch[0])[0]))
                    iso = g.isolate(
                        g.chain_pts(r), axes=(t, np.cross(d, t)) if np.linalg.norm(t) > 0.5 else None, kmax=2
                    )
                    if nb_planes:
                        props += [(n_, o_, sub_, {**ex_, "fallback": True}) for n_, o_, sub_, ex_ in iso]
                    else:
                        props += iso
            elif kind == "seed_cycle":
                sp, miss = [], []
                for what, f in info.get("lifting", ()):
                    if what == "side" and f in tp.sides:
                        a, b = g.side_split(tp.sides[f])
                        sp += a
                        miss += b
                det["near_miss"] = miss
                offs.extend(
                    {
                        "cell": c.id,
                        "plate": rec["plate"],
                        "kind": "vertices of the two cap chains of a side face nearly above each other (seed cycle)",
                        "_edges": [],
                        **x,
                    }
                    for x in miss
                )
                det["lifting"] = [what for what, _ in info.get("lifting", ())]
                props += [pl + (None,) for _, pl in sorted(sp, key=lambda x: -x[0])]
                if not props:
                    # A rail-driven seed cycle (a multi-segment rail amplifying counts across
                    # single-segment rails): isolate the multi-segment rail so the rest of the cell
                    # sweeps cleanly with uniform rails.
                    multi_rails = sorted((r for r in tp.rails if len(r) >= 2), key=lambda r: -len(r))
                    for r in multi_rails[:2]:
                        r_pts = vt.rep[sorted({k for e in r for k in (vt.ve_a[e], vt.ve_b[e])})]
                        props += g.isolate(r_pts, kmax=2)
            elif cls == "mesh_caps":
                segs, near = [], info.get("unmatched")
                if kind == "capnodes" and tp is not None and tp.source_top is not None:
                    # If our target cap is currently a SIDE face of a same-body sibling cell w,
                    # check whether w could sweep along our direction d once split along the
                    # interior straight edges of w's opposite cap. Cutting both w and v on that
                    # plane lets w align to d in the next round so v morphs cleanly into w.
                    from ..classify.topo_sweep import topo_prism as _topo_prism

                    tgt_fs = set(tp.bottom if tp.source_top else tp.top)
                    for w, tp_w in tps_all.items():
                        if w == v or cells[w].body != c.body or not tp_w.ok:
                            continue
                        hit_fs = tgt_fs & set(tp_w.sides)
                        if not hit_fs:
                            continue
                        tp_alt = _topo_prism(vt, w, d)
                        if not tp_alt.ok:
                            continue
                        f_hit = next(iter(hit_fs))
                        if f_hit not in tp_alt.bottom and f_hit not in tp_alt.top:
                            continue
                        opp_w = tp_alt.top if f_hit in tp_alt.bottom else tp_alt.bottom
                        if len(opp_w) < 2:
                            continue
                        cnt_w: dict[int, int] = defaultdict(int)
                        for fo in opp_w:
                            for lp_o in vt.loops[vt.vf_face[fo]]:
                                for e_o, _ in lp_o:
                                    cnt_w[e_o] += 1
                        w_segs = [
                            (vt.rep[vt.ve_a[e_o]], vt.rep[vt.ve_b[e_o]])
                            for e_o, k_o in cnt_w.items()
                            if k_o >= 2 and vt.ve_curve[e_o] is None
                        ]
                        if not w_segs:
                            continue
                        gw = _CellGeo(vt, w, d, tp_alt, hs, inside_of(w))
                        loc_w = gw.locator() if len(gw.M3) else None
                        if loc_w is None:
                            continue
                        for a_s, b_s in w_segs[:REFINE_MAX]:
                            n_s = _unit(np.cross(b_s - a_s, d))
                            if float(np.linalg.norm(n_s)) < 0.5:
                                continue
                            p_s = 0.5 * (a_s + b_s)
                            pl_w = gw.plane(n_s, p_s)
                            if pl_w is None:
                                continue
                            cuts.append(
                                {
                                    "cell": cells[w].id,
                                    "plate": cells[w].body,
                                    "locator": [round(float(x), 6) for x in loc_w],
                                    **gw.record(pl_w[0], pl_w[1]),
                                    "source": cls,
                                    "why": f"align sibling cap for target of cell {c.id}",
                                    "priority": 0,
                                    "id": f"{c.id}:sib:{w}",
                                }
                            )
                            pl_v = g.plane(n_s, p_s)
                            if pl_v is not None:
                                props.append(pl_v + (None,))
                if defect:
                    segs = list(defect[1])
                elif kind == "planes":  # the creases of a cap
                    pr = tp.prism
                    for cap in (pr.bottom, pr.top):
                        of = defaultdict(list)
                        for f in cap:
                            if vt.vface.get(f) is not None:
                                for e in {e for lp in vt.loops[f] for e, _ in lp}:
                                    of[e].append(f)
                        for e, fs in of.items():
                            if len(fs) == 2 and vt.ve_curve[e] is None:
                                (n1, c1), (n2_, c2) = pr.planes[fs[0]], pr.planes[fs[1]]
                                if abs(abs(n1 @ n2_) - 1) > 1e-6 or abs(abs(c1) - abs(c2)) > max(vt.tol, 1e-9):
                                    segs.append((vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]]))
                                    det.setdefault("creases", []).append(
                                        {
                                            "mid": r5(0.5 * (segs[-1][0] + segs[-1][1])),
                                            "length_mm": round(float(vt.ve_len[e]) * 1e3, 2),
                                            "angle_deg": round(
                                                math.degrees(math.acos(min(1.0, abs(float(n1 @ n2_))))), 3
                                            ),
                                            "step_mm": round(abs(abs(c1) - abs(c2)) * 1e3, 3),
                                        }
                                    )
                    det["cap_planes"] = [
                        [r5(pr.planes[f][0]), round(float(pr.planes[f][1]), 5), round(float(vt.topo.face_area(f)), 6)]
                        for cap in (pr.bottom, pr.top)
                        for f in cap
                    ][:12]
                if not segs:  # the imprints of both caps, carried through the cell
                    for cap in (tp.bottom, tp.top):
                        cnt = defaultdict(int)
                        for f in cap:
                            for lp in vt.loops[vt.vf_face[f]]:
                                for e, _ in lp:
                                    cnt[e] += 1
                        segs += [
                            (vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]])
                            for e, k in cnt.items()
                            if k >= 2 and vt.ve_curve[e] is None
                        ]
                if segs:
                    rec["point"] = r5(np.mean([0.5 * (np.asarray(a) + np.asarray(b)) for a, b in segs], axis=0))
                det["imprint_edges"] = len(segs)
                props += [pl + (None,) for pl in g.seg_planes(segs, near)]
                offs.extend(
                    {
                        "cell": c.id,
                        "plate": rec["plate"],
                        "kind": "cap imprint beside the cell's edge (the cut through it would leave a strip)",
                        "at": r5(q),
                        "offset_mm": round(max(wd, 0.0) * 1e3, 3),
                        "length_mm": None,
                        "_edges": [],
                    }
                    for wd, q in g.rejected
                )
                if not props and near is not None and len(near):
                    props += g.isolate(near)
            elif cls == "mesh_side_face":
                f = defect[1]
                lp = max(vt.loops[vt.vf_face[f]], key=len)
                P = vt.rep[[vt.start(s) for s in lp]]
                rec["point"] = r5(P.mean(0))
                Q = g.flat(P - P.mean(0))
                t = _unit(np.linalg.svd(Q, full_matrices=False)[2][0]) if len(Q) > 1 else g.u
                cb = {e for f_ in tp.bottom for l_ in vt.loops[vt.vf_face[f_]] for e, _ in l_}
                ct = {e for f_ in tp.top for l_ in vt.loops[vt.vf_face[f_]] for e, _ in l_}
                lab = ["B" if e in cb else "T" if e in ct else "R" for e, _ in lp]
                s = P @ t
                det.update(
                    labels="".join(lab)[:24],
                    loops=len(vt.loops[vt.vf_face[f]]),
                    width_mm=round(float(s.max() - s.min()) * 1e3, 2),
                    height_mm=round(float((P @ d).max() - (P @ d).min()) * 1e3, 2),
                    cap_edges_mm=[round(float(vt.ve_len[e]) * 1e3, 2) for (e, _), l in zip(lp, lab) if l != "R"][:6],
                )
                if min(det["width_mm"], det["height_mm"]) < 2 * REFINE_SNAP * 1e3:
                    offs.append(
                        {
                            "cell": c.id,
                            "plate": rec["plate"],
                            "kind": "sliver side face " + det["labels"],
                            "at": rec["point"],
                            "offset_mm": min(det["width_mm"], det["height_mm"]),
                            "length_mm": max(det["width_mm"], det["height_mm"]),
                            "_edges": [e for e, _ in lp],
                        }
                    )
                # the vertices where the reading breaks (a cap run starts or ends) inside the face's width: planes across the face there
                tj = [
                    (min(s[i] - s.min(), s.max() - s[i]), i)
                    for i in range(len(lp))
                    if lab[i] != lab[i - 1] and min(s[i] - s.min(), s.max() - s[i]) > REFINE_SNAP
                ]
                for _, i in sorted(tj, reverse=True):
                    pl = g.plane(t, P[i])
                    if pl is not None:
                        props.append(pl + (None,))
                if len(props) < REFINE_MAX:
                    props += g.isolate(P, axes=(t, np.cross(d, t)), kmax=REFINE_MAX - len(props))
            elif why and "side face with a hole" in str(why):
                # Find the side face carrying an inner hole loop and cut through its centroid along d.
                for f_ in vt.topo.faces_of(v):
                    vf_ = vt.vface.get(f_)
                    if vf_ is None or f_ not in vt.loops or len(vt.loops[f_]) < 2:
                        continue
                    lps = sorted(vt.loops[f_], key=len)
                    hole_pts = vt.rep[[vt.start(s) for s in lps[0]]]
                    if not len(hole_pts):
                        continue
                    hc = hole_pts.mean(0)
                    rec["point"] = r5(hc)
                    for ax_ in (g.u, g.w):
                        pl = g.plane(ax_, hc)
                        if pl is not None:
                            props.append(pl + (None,))
                    if props:
                        break
            if not props and not det.get("residual_tip"):
                props += [pl + (None,) for pl in g.bisect()]
                low = bool(props)
            # one plane once
            uniq = []
            for x in props:
                n, o, sub = x[:3]
                if not any(abs(n @ y[0]) > 0.9999 and abs(o - y[1] * np.sign(n @ y[0])) < REFINE_SNAP for y in uniq):
                    uniq.append((n, o, sub, x[3] if len(x) > 3 else {}))
            uniq = uniq[:REFINE_MAX]
            if det:
                rec["detail"] = det
            if rec["point"] is None and loc is not None:
                rec["point"] = r5(loc)
            small = c.volume < (2 * hs) ** 2 * max(g.ext, 1e-9)
            if small or loc is None or not uniq:
                skip(
                    rec,
                    (
                        "smaller than (2 element sizes)^2 x thickness"
                        if small
                        else (
                            "no interior point found"
                            if loc is None
                            else (
                                "sharp tip left over by a cut"
                                if det.get("residual_tip")
                                else "no plane splits the cell"
                            )
                        )
                    ),
                )
                continue
            for k, (n, o, sub, ex) in enumerate(uniq):
                cuts.append(
                    {
                        "cell": c.id,
                        "plate": rec["plate"],
                        "locator": [round(float(x), 6) for x in loc],
                        **g.record(n, o, sub, ex),
                        "source": cls,
                        "why": why,
                        "priority": k,
                        "id": f"{c.id}:{k}",
                        **({"hint": ex["hint"]} if ex.get("hint") else {}),
                        **({"tip_volume": ex["tip_volume"]} if ex.get("tip_volume") is not None else {}),
                        **({"fallback": True} if ex.get("fallback") else {}),
                        **(
                            {
                                "confidence": "low",
                                "hint": "fallback: the cell bisected (no cut is known to cure this refusal)",
                            }
                            if low
                            else {}
                        ),
                    }
                )
            rec["proposals"] = len(uniq)
        except Exception as exc:
            rec["error"] = f"{type(exc).__name__}: {exc}"[:200]
            skip(rec, "proposal failed: " + rec["error"][:80])
    # the small offsets met on the way (edges / imprints a few mm beside each other): for the partition to remove.
    # `plates`: every plate with a cell on one of the edges there
    e2p = defaultdict(set)
    if offs:
        for v, c in cells.items():
            pn = c.body
            for f in vt.topo.faces_of(v):
                if vt.vface.get(f) is not None:
                    for lp in vt.loops[f]:
                        for e, _ in lp:
                            e2p[e].add(pn)
    for o in offs:
        o["plates"] = sorted({p_ for e in o.pop("_edges") for p_ in e2p.get(e, ())} | {o["plate"]})
    for r in records:
        if isinstance((r.get("detail") or {}).get("corner"), dict):
            r["detail"]["corner"].pop("_edges", None)
    return {"refine_cuts": cuts, "refusal_records": records, "refine_skipped": skipped, "refine_offsets": offs}
