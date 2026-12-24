"""The morphing sweep mesher on the virtual topology (nodes live on it, so the mesh is conformal by
construction):

- every virtual edge is seeded once (the finest requirement of the cells on it; rails take the
  layer count; counts are balanced across each side face and along the sweep chains);
- side faces are structured (transfinite, Coons) between their 4 chains;
- source cap faces are quad meshed (gmsh, on the virtual boundary nodes: gmsh is the mesher here,
  never a geometry query);
- each layer, and the target, is the source mesh MORPHED: boundary nodes are the side faces' own,
  inner nodes slide along d and take a harmonic (Laplace) interpolation of the boundary residual;
- a target already meshed (a neighbour's face) must be reproduced node for node;
- a cell is kept only if its elements pass the scaled Jacobian / aspect ratio limits.

Curved edges are sampled through ``VT.sampler`` (the CAD backend's ``edge_samples``).
"""

from __future__ import annotations

import math
from collections import defaultdict, deque

import numpy as np

from .gmsh_session import scratch_model
from .quality import _EDGES, _FACES, scaled_jacobian

DENSE_MAX = 1500  # inner nodes up to which the Laplace system is solved densely
SEED_ROUNDS = 80  # balancing rounds before the cells that keep raising counts are dropped
TIED_REACH = 400  # edges followed from one edge when looking for a count tied to the other chain
TIED_LIFT = 0.01  # the lift priority of an edge whose count is tied to the chain it should catch up with


def _min_weight_bijection(cost: np.ndarray) -> list[tuple[int, int]]:
    """Minimum-weight 1-to-1 matching on a square n x n cost matrix (Hungarian algorithm, O(n^3))."""
    n = int(cost.shape[0])
    u = np.zeros(n + 1, dtype=np.float64)
    v = np.zeros(n + 1, dtype=np.float64)
    p = np.zeros(n + 1, dtype=np.int64)
    way = np.zeros(n + 1, dtype=np.int64)
    for i in range(1, n + 1):
        p[0] = i
        j0 = 0
        minv = np.full(n + 1, np.inf, dtype=np.float64)
        used = np.zeros(n + 1, dtype=bool)
        row_cost = cost
        while True:
            used[j0] = True
            i0 = int(p[j0])
            delta = np.inf
            j1 = 0
            for j in range(1, n + 1):
                if not used[j]:
                    cur = float(row_cost[i0 - 1, j - 1]) - u[i0] - v[j]
                    if cur < minv[j]:
                        minv[j] = cur
                        way[j] = j0
                    if minv[j] < delta:
                        delta = minv[j]
                        j1 = j
            for j in range(n + 1):
                if used[j]:
                    u[p[j]] += delta
                    v[j] -= delta
                else:
                    minv[j] -= delta
            j0 = j1
            if p[j0] == 0:
                break
        while True:
            j1 = int(way[j0])
            p[j0] = p[j1]
            j0 = j1
            if j0 == 0:
                break
    return [(int(p[j]) - 1, j - 1) for j in range(1, n + 1)]


def cap_plane(vt, pr, faces):
    """The plane (n, c) of a cap given by its real ``faces`` of the prism ``pr``: that of its largest face."""
    return pr.planes[faces[int(np.argmax([vt.topo.face_area(f) for f in faces]))]]


def cap_in_several_planes(vt, pr, faces) -> bool:
    """Whether the cap's faces do not lie in one plane (a creased cap: the sweep cannot morph onto it)."""
    nt, ct = cap_plane(vt, pr, faces)
    lim = max(vt.tol, 1e-9)
    return any(abs(abs(n @ nt) - 1) > 1e-6 or abs(abs(c) - abs(ct)) > lim for n, c in (pr.planes[f] for f in faces))


def _info(exc, **kw):
    """A refusal with its structured data (what the refusal records turn into cut proposals)."""
    exc.info = kw
    return exc


def _ck(p):
    """A point's canonical sort key (rounded: the same point from two cells sorts the same)."""
    return tuple(np.round(np.asarray(p, float), 7).tolist())


def _edge_key(x, ns):
    """An edge's canonical sort key from its nodes: its end points (unordered), then its middle node."""
    a, b = sorted((_ck(x[ns[0]]), _ck(x[ns[-1]])))
    return a + b + _ck(x[ns[len(ns) // 2]])


def _reversed(x, ns):
    """Whether the edge's nodes run against its canonical sense (from the smaller end, then second node)."""
    return (_ck(x[ns[-1]]), _ck(x[ns[-2]])) < (_ck(x[ns[0]]), _ck(x[ns[1]]))


def _ccw(loop, x, en, e1, e2):
    """The loop running counter-clockwise in the (e1, e2) plane (not in the first cell's sense)."""
    P = np.array([x[n] for e, d in loop for n in (en(e) if d > 0 else en(e)[::-1])[:-1]])
    u, v = P @ e1, P @ e2
    if np.sum(u * np.roll(v, -1) - np.roll(u, -1) * v) >= 0:
        return list(loop)
    return [(e, -d) for e, d in reversed(loop)]


def _rotate(loop, ekey):
    """The loop started at its canonically first edge (same sense)."""
    k = min(range(len(loop)), key=lambda i: ekey[loop[i][0]])
    return list(loop[k:]) + list(loop[:k])


class _Nodes:
    def __init__(self, cap: int = 4096):
        self._buf = np.zeros((cap, 3), dtype=np.float64)
        self._n = 1  # ids are 1-based

    @property
    def x(self):
        return self._buf[: self._n]

    def add(self, p):
        idx = self._n
        if idx >= len(self._buf):
            nb = np.empty((len(self._buf) * 2, 3), dtype=np.float64)
            nb[:idx] = self._buf
            self._buf = nb
        self._buf[idx] = p
        self._n = idx + 1
        return idx

    def add_many(self, pts: np.ndarray) -> np.ndarray:
        pts = np.asarray(pts, dtype=np.float64).reshape(-1, 3)
        k = len(pts)
        if not k:
            return np.zeros(0, dtype=np.int64)
        idx = self._n
        need = idx + k
        if need > len(self._buf):
            cap = len(self._buf)
            while cap < need:
                cap *= 2
            nb = np.empty((cap, 3), dtype=np.float64)
            nb[:idx] = self._buf[:idx]
            self._buf = nb
        self._buf[idx:need] = pts
        self._n = need
        return np.arange(idx, need, dtype=np.int64)

    def truncate(self, n: int):
        if 1 <= n < self._n:
            self._n = n

    def pos(self, ids):
        arr = np.asarray(ids, dtype=np.int64)
        if not arr.size:
            return np.zeros((0, 3), dtype=np.float64)
        return self._buf[arr].reshape(-1, 3)


def _even(n):
    return n + (n % 2)


def _solve_laplace(n_int, edges_ii, edges_ib, deg, rhs_b):
    """Inner values of a harmonic field: deg_i x_i - sum_j x_j = sum_b r_b. edges_ii: (m,2) inner index
    pairs; edges_ib: (k,2) (inner index, boundary index); rhs_b: (nb, c) boundary values.
    """
    c = rhs_b.shape[1]
    b = np.zeros((n_int, c))
    if len(edges_ib):
        np.add.at(b, edges_ib[:, 0], rhs_b[edges_ib[:, 1]])
    if n_int > 48:
        try:
            from scipy import sparse
            from scipy.sparse.linalg import spsolve

            rows = [np.arange(n_int, dtype=np.int64)]
            cols = [np.arange(n_int, dtype=np.int64)]
            vals = [np.asarray(deg, dtype=np.float64)]
            if len(edges_ii):
                ei0, ei1 = edges_ii[:, 0], edges_ii[:, 1]
                neg = np.full(len(edges_ii), -1.0, dtype=np.float64)
                rows += [ei0, ei1]
                cols += [ei1, ei0]
                vals += [neg, neg]
            A = sparse.coo_matrix(
                (np.concatenate(vals), (np.concatenate(rows), np.concatenate(cols))),
                shape=(n_int, n_int),
            ).tocsc()
            sol = spsolve(A, b)
            return np.asarray(sol, dtype=np.float64).reshape(n_int, c)
        except Exception:  # noqa: BLE001 - fall back to dense/CG below
            pass
    if n_int <= DENSE_MAX:
        A = np.zeros((n_int, n_int))
        A[np.arange(n_int), np.arange(n_int)] = deg
        if len(edges_ii):
            np.add.at(A, (edges_ii[:, 0], edges_ii[:, 1]), -1.0)
            np.add.at(A, (edges_ii[:, 1], edges_ii[:, 0]), -1.0)
        return np.linalg.solve(A, b)

    def mv(x):
        y = deg[:, None] * x
        if len(edges_ii):
            np.subtract.at(y, edges_ii[:, 0], x[edges_ii[:, 1]])
            np.subtract.at(y, edges_ii[:, 1], x[edges_ii[:, 0]])
        return y

    x = b / deg[:, None]
    r = b - mv(x)
    z = r / deg[:, None]
    p = z.copy()
    rz = (r * z).sum(0)
    scale = np.abs(b).max() + 1e-300
    for _ in range(4 * int(math.sqrt(n_int)) + 200):
        Ap = mv(p)
        alpha = rz / np.maximum((p * Ap).sum(0), 1e-300)
        x += alpha * p
        r -= alpha * Ap
        if np.abs(r).max() < 1e-10 * scale:
            break
        z = r / deg[:, None]
        rz2 = (r * z).sum(0)
        p = z + (rz2 / np.maximum(rz, 1e-300)) * p
        rz = rz2
    return x


def _q2d(P) -> np.ndarray:
    """The smallest corner sine of planar elements ``P`` (..., k, 2), counter-clockwise, k = 3 or 4; a triangle's
    is scaled to 1 for the equilateral one. Zero or less: a flat, reflex or inverted corner."""
    a = P - np.roll(P, 1, axis=-2)
    b = np.roll(P, -1, axis=-2) - P
    cr = a[..., 0] * b[..., 1] - a[..., 1] * b[..., 0]
    den = np.maximum(np.hypot(a[..., 0], a[..., 1]) * np.hypot(b[..., 0], b[..., 1]), 1e-300)
    q = (cr / den).min(axis=-1)
    return np.minimum(q / 0.8660254037844386, 1.0) if P.shape[-2] == 3 else q


def _ladder_cap(Q: np.ndarray, tri_cost: float = 0.15, q_floor: float = 0.05):
    """A mesh without inner nodes of the narrow simple polygon ``Q`` (n, 2), counter-clockwise: rungs from one
    side to the other, placed by dynamic programming. From a start node the boundary is walked both ways; a
    step is a quad on a rung (one node on along each side), a triangle (one side only) or a quad around a
    corner (two nodes on along one side). The sum of (1 - q)^2 over the elements (q: :func:`_q2d`) plus
    ``tri_cost`` per triangle is minimised over the start nodes tried (the sharpest corners and the two nodes
    furthest apart). Returns (elements as index tuples, their smallest q) or None."""
    n = len(Q)
    if n < 4 or n > 240:
        return None
    v1 = Q - np.roll(Q, 1, axis=0)
    v2 = np.roll(Q, -1, axis=0) - Q
    turn = np.abs(np.arctan2(v1[:, 0] * v2[:, 1] - v1[:, 1] * v2[:, 0], (v1 * v2).sum(axis=1)))
    # (integer costs and a geometric order of the starts: two congruent caps get the same mesh, whatever the
    # noise in their coordinates and wherever their loops begin)
    Qk = np.round(Q - Q.min(axis=0), 7)
    order = sorted(range(n), key=lambda i: (-round(float(turn[i]), 4), Qk[i, 0], Qk[i, 1]))
    starts = [i for i in order[:6] if turn[i] > 0.35]
    d2 = np.round(((Q[:, None, :] - Q[None, :, :]) ** 2).sum(axis=2), 10)
    far = np.argwhere(d2 >= d2.max() - 1e-10)
    starts += sorted({int(x) for x in far.ravel()}, key=lambda i: (Qk[i, 0], Qk[i, 1]))[:2]
    area = 0.5 * float(np.sum(Q[:, 0] * np.roll(Q[:, 1], -1) - np.roll(Q[:, 0], -1) * Q[:, 1]))
    band = 6 + n // 8
    ii, jj = np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij")
    inf = 1 << 50
    ext = Q.max(axis=0) - Q.min(axis=0)
    t_dir = np.array([1.0, 0.37]) if ext[0] >= ext[1] else np.array([0.37, 1.0])
    t_len = max(float(ext @ t_dir), 1e-12)
    best = None
    for s in dict.fromkeys(starts):
        a0, a1, a2 = Q[(s + ii) % n], Q[(s + ii + 1) % n], Q[(s + ii + 2) % n]
        b0, b1, b2 = Q[(s - jj) % n], Q[(s - jj - 1) % n], Q[(s - jj - 2) % n]
        tot = ii + jj

        def cost(P, tri, ok):
            q = _q2d(P)
            c = (1.0 - q) ** 2
            if tri:  # (dearer along the polygon: where a triangle is as good in two places, the place is the same
                # for two caps that differ by a little in their boundary nodes)
                c = c + tri_cost * (1.0 + ((P.mean(axis=-2) - Q.min(axis=0)) @ t_dir) / t_len)
            c = np.round(c * 1e5).astype(np.int64)
            return np.where(ok & (q > q_floor), c, inf)

        point = tot == 0
        # (move, di, dj, cost grid); "q": the rung quad, a triangle where the two sides start or meet again
        c_q = cost(np.stack([a0, a1, b1, b0], axis=-2), False, (tot + 2 < n) & ~point)
        c_q = np.minimum(c_q, cost(np.stack([a0, a1, b1], axis=-2), True, point))
        c_q = np.minimum(c_q, cost(np.stack([a0, a1, b0], axis=-2), True, (tot + 2 == n) & ~point))
        c_ta = cost(np.stack([a0, a1, b0], axis=-2), True, (tot + 1 < n) & ~point)
        c_tb = cost(np.stack([a0, b1, b0], axis=-2), True, (tot + 1 < n) & ~point)
        c_qa = cost(np.stack([a0, a1, a2, b0], axis=-2), False, (tot + 2 < n) & ~point)
        c_qb = cost(np.stack([a0, b2, b1, b0], axis=-2), False, (tot + 2 < n) & ~point)
        moves = ((1, 1, c_q), (1, 0, c_ta), (0, 1, c_tb), (2, 0, c_qa), (0, 2, c_qb))
        D = {(0, 0): (0, None), (0, 1): (0, None)}
        end = None
        for t in range(0, n + 1):
            for i in range(max(0, (t - band) // 2), min(t, (t + band) // 2) + 1):
                j = t - i
                cur = D.get((i, j))
                if cur is None:
                    continue
                if t >= n - 1:
                    if t == n - 1 or (i, j) != (0, 0):
                        if end is None or cur[0] < end[0]:
                            end = (cur[0], (i, j))
                    if t == n:
                        continue
                for k, (di, dj, cg) in enumerate(moves):
                    c = int(cg[i, j])
                    if c >= inf:
                        continue
                    key = (i + di, j + dj)
                    if key[0] + key[1] > n:
                        continue
                    old = D.get(key)
                    if old is None or cur[0] + c < old[0]:
                        D[key] = (cur[0] + c, (i, j, k))
        if end is None or (best is not None and end[0] >= best[0]):
            continue
        els = []
        key = end[1]
        while D[key][1] is not None:
            i, j, k = D[key][1]
            A = [(s + i + x) % n for x in range(3)]
            B = [(s - j - x) % n for x in range(3)]
            if k == 0:
                el = (A[0], A[1], B[1], B[0])
                if i + j == 0:
                    el = (A[0], A[1], B[1])
                elif i + j + 2 == n:
                    el = (A[0], A[1], B[0])
            elif k == 1:
                el = (A[0], A[1], B[0])
            elif k == 2:
                el = (A[0], B[1], B[0])
            elif k == 3:
                el = (A[0], A[1], A[2], B[0])
            else:
                el = (A[0], B[2], B[1], B[0])
            els.append(el)
            key = (i, j)
        got = 0.0
        qmin = 1.0
        for el in els:
            P = Q[list(el)]
            got += 0.5 * float(np.sum(P[:, 0] * np.roll(P[:, 1], -1) - np.roll(P[:, 0], -1) * P[:, 1]))
            qmin = min(qmin, float(_q2d(P)))
        if abs(got - area) > 1e-9 * max(abs(area), 1e-12) + 1e-14:
            continue  # (the elements overlap or leave a gap: not a mesh of the polygon)
        best = (end[0], els[::-1], qmin)
    return None if best is None else (best[1], best[2])


def _has_crossing(polys: list[np.ndarray]) -> bool:
    """True when any two non-adjacent segments of the 2D boundary loop(s) cross."""
    segs_a, segs_b, owners = [], [], []
    for li, poly in enumerate(polys):
        m = len(poly)
        if m < 3:
            return True
        segs_a.append(poly)
        segs_b.append(np.roll(poly, -1, axis=0))
        owners.extend((li, j, m) for j in range(m))
    a = np.vstack(segs_a)
    b = np.vstack(segs_b)
    d = b - a
    lo = np.minimum(a, b)
    hi = np.maximum(a, b)
    n = len(a)
    for i in range(n - 1):
        ov = (
            (lo[i + 1 :, 0] <= hi[i, 0])
            & (hi[i + 1 :, 0] >= lo[i, 0])
            & (lo[i + 1 :, 1] <= hi[i, 1])
            & (hi[i + 1 :, 1] >= lo[i, 1])
        )
        if not ov.any():
            continue
        js = np.nonzero(ov)[0] + (i + 1)
        li, ji, mi = owners[i]
        keep = [
            int(j)
            for j in js
            if not (
                owners[int(j)][0] == li and (owners[int(j)][1] == (ji + 1) % mi or ji == (owners[int(j)][1] + 1) % mi)
            )
        ]
        if not keep:
            continue
        ks = np.asarray(keep, dtype=np.int64)
        o1 = d[i, 0] * (a[ks, 1] - a[i, 1]) - d[i, 1] * (a[ks, 0] - a[i, 0])
        o2 = d[i, 0] * (b[ks, 1] - a[i, 1]) - d[i, 1] * (b[ks, 0] - a[i, 0])
        o3 = d[ks, 0] * (a[i, 1] - a[ks, 1]) - d[ks, 1] * (a[i, 0] - a[ks, 0])
        o4 = d[ks, 0] * (b[i, 1] - a[ks, 1]) - d[ks, 1] * (b[i, 0] - a[ks, 0])
        if np.any((o1 * o2 < 0.0) & (o3 * o4 < 0.0)):
            return True
    return False


def _q2(P):
    """Worst corner sine of a planar polygon element (signed by its orientation): the in-plane part of the
    scaled Jacobian of the prism swept from it."""
    a = P - np.roll(P, 1, axis=0)
    b = np.roll(P, -1, axis=0) - P
    cr = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    den = np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-300)
    return float(((1.0 if cr.sum() >= 0 else -1.0) * cr / den).min())


def _q2_fast(xs, ys):
    """Worst corner sine of a planar polygon (3 or 4 vertices) from plain float tuples/lists."""
    m = len(xs)
    csum = 0.0
    vals = []
    for i in range(m):
        ip = i - 1
        in_ = 0 if i + 1 == m else i + 1
        ax = xs[i] - xs[ip]
        ay = ys[i] - ys[ip]
        bx = xs[in_] - xs[i]
        by = ys[in_] - ys[i]
        cr = ax * by - ay * bx
        csum += cr
        den = math.hypot(ax, ay) * math.hypot(bx, by)
        vals.append(cr / (den if den > 1e-300 else 1e-300))
    return min(vals) if csum >= 0.0 else min(-v for v in vals)


def _area2(xs, ys):
    """Twice the signed area of a planar polygon."""
    return sum(xs[i - 1] * ys[i] - xs[i] * ys[i - 1] for i in range(len(xs)))


def _unfold_triangles(elems, X2):
    """The elements of a cap with each pair of triangles that lie on one side of their common edge replaced by
    the two triangles of the other diagonal. gmsh leaves such a pair where its recombination gives up a concave
    quad and cuts it along the diagonal outside it. Returns (elements, number of pairs)."""
    at = defaultdict(list)
    for k, el in enumerate(elems):
        if len(el) == 3:
            for i in range(3):
                at[frozenset((el[i - 1], el[i]))].append(k)
    out, n = list(elems), 0
    done = set()
    for edge, ks in at.items():
        if len(ks) != 2 or done & set(ks):
            continue
        a, b = sorted(edge)
        c, d = (next(x for x in elems[k] if x not in edge) for k in ks)

        def area(*tri):
            return _area2([X2[i][0] for i in tri], [X2[i][1] for i in tri])

        if c == d or area(a, b, c) * area(a, b, d) <= 0.0:
            continue
        t1, t2 = area(a, c, d), area(c, b, d)
        if t1 * t2 <= 0.0:
            continue
        ccw = area(*elems[ks[0]]) > 0.0
        for k, tri, s in ((ks[0], (a, c, d), t1), (ks[1], (c, b, d), t2)):
            out[k] = tri if (s > 0.0) == ccw else tri[::-1]
        done |= set(ks)
        n += 1
    return out, n


def _cap_repair(elems, X2, fixed, qmin, split: bool = True):
    """Repair the elements of a free cap mesh whose worst corner sine is below ``qmin``. (1) their inner nodes
    (and their neighbours') are moved by a pattern search that only ever raises the worst quality of the
    elements on the node; (2) a quad still below is split along the diagonal that gives the better triangles
    when those are better than the quad (a quad with three nodes on a straight boundary has a zero Jacobian
    whatever the inner nodes do). A concave quad has one such diagonal, from its reentrant corner: the other
    folds a triangle over its neighbour, outside the quad. ``X2``: {node: 2D position}, updated in place; ``fixed``: boundary nodes.
    ``split`` False: the nodes are moved only (a polish of a cap that is good enough to keep).
    Returns (elements, moved nodes, number of quads split)."""
    inc = defaultdict(list)
    for k, el in enumerate(elems):
        for n in el:
            inc[n].append(k)
    px = {n: float(p[0]) for n, p in X2.items()}
    py = {n: float(p[1]) for n, p in X2.items()}

    def q(k):
        el = elems[k]
        return _q2_fast([px[n] for n in el], [py[n] for n in el])

    def stretch(k):
        """Longest over shortest edge of element ``k``."""
        el = elems[k]
        ls = [math.hypot(px[el[i]] - px[el[i - 1]], py[el[i]] - py[el[i - 1]]) for i in range(len(el))]
        return max(ls) / max(min(ls), 1e-300)

    bad = [k for k in range(len(elems)) if q(k) < qmin]
    moved = set()
    if bad:
        todo = {n for k in bad for n in elems[k]}
        todo |= {m for n in list(todo) for k in inc[n] for m in elems[k]}
        todo = sorted(todo - fixed)
        dirs = [
            (math.cos(a), math.sin(a))
            for a in (
                0.0,
                0.7853981633974483,
                1.5707963267948966,
                2.356194490192345,
                3.141592653589793,
                3.9269908169872414,
                4.71238898038469,
                5.497787143782138,
            )
        ]
        for _ in range(4):
            any_ = False
            for n in todo:
                inc_n = inc[n]
                q0 = min(q(k) for k in inc_n)
                if q0 >= 2.0 * qmin:
                    continue
                nb = {m for k in inc_n for m in elems[k]} - {n}
                x0, y0 = px[n], py[n]
                inv_nb = 1.0 / len(nb)
                h = sum(math.hypot(px[m] - x0, py[m] - y0) for m in nb) * inv_nb
                best, bx, by = q0, x0, y0
                # (a polish must not buy its corners with stretched elements)
                s_lim = 0.0 if split else max(2.5, max(stretch(k) for k in inc_n))
                cands = [(sum(px[m] for m in nb) * inv_nb, sum(py[m] for m in nb) * inv_nb)]
                for step in (0.3, 0.14, 0.05):
                    sh = step * h
                    for ux, uy in dirs:
                        cands.append((x0 + sh * ux, y0 + sh * uy))
                for cx, cy in cands:
                    px[n], py[n] = cx, cy
                    qn = min(q(k) for k in inc_n)
                    if qn > best + 1e-9 and (split or max(stretch(k) for k in inc_n) <= s_lim):
                        best, bx, by = qn, cx, cy
                px[n], py[n] = bx, by
                if best > q0 + 1e-9:
                    moved.add(n)
                    any_ = True
            if not any_:
                break
        for n in moved:
            X2[n] = np.array([px[n], py[n]])
    if not split:
        return list(elems), moved, 0
    out, nsplit = [], 0
    badset = set(bad)
    for k, el in enumerate(elems):
        if len(el) == 4 and k in badset:
            xs = [px[n] for n in el]
            ys = [py[n] for n in el]
            q0 = _q2_fast(xs, ys)
            if q0 < qmin:
                opts = []
                sgn = _area2(xs, ys)
                for s in (0, 1):
                    t1, t2 = (s, s + 1, s + 2), (s, s + 2, (s + 3) % 4)
                    if any(sgn * _area2([xs[i] for i in t], [ys[i] for i in t]) <= 0.0 for t in (t1, t2)):
                        continue
                    opts.append(
                        (
                            min(
                                _q2_fast([xs[i] for i in t1], [ys[i] for i in t1]),
                                _q2_fast([xs[i] for i in t2], [ys[i] for i in t2]),
                            ),
                            [tuple(el[i] for i in t1), tuple(el[i] for i in t2)],
                        )
                    )
                qt, tris = max(opts, key=lambda o: o[0], default=(q0, None))
                if qt > q0 + 1e-9:
                    out += tris
                    nsplit += 1
                    continue
        out.append(el)
    return out, moved, nsplit


def _hot_scc_culprits(links, hot_edges):
    """Return cells participating in a feedback cycle (non-trivial SCC) of actively growing edges.

    ``links`` is an iterable of ``(src_edge, dst_edge, cell_id, amp_level)`` tuples where
    ``amp_level`` is 2 for strict amplification (``len(src) > len(dst)``), 1 for multi-edge
    redistribution (``len(src) >= 2``), and 0 for 1:1 propagation.
    """
    adj = defaultdict(set)
    radj = defaultdict(set)
    nodes = set()
    for es, ed, _v, _al in links:
        adj[es].add(ed)
        radj[ed].add(es)
        nodes.add(es)
        nodes.add(ed)
    if not nodes:
        return []
    seen = set()
    order = []
    for start in nodes:
        if start in seen:
            continue
        stack = [(start, iter(adj[start]))]
        seen.add(start)
        while stack:
            u, it_nb = stack[-1]
            nxt = next(it_nb, None)
            if nxt is None:
                order.append(u)
                stack.pop()
            elif nxt not in seen:
                seen.add(nxt)
                stack.append((nxt, iter(adj[nxt])))
    comp_id = {}
    hot_sccs = set()
    cid = 0
    for start in reversed(order):
        if start in comp_id:
            continue
        comp = []
        stack = [start]
        comp_id[start] = cid
        while stack:
            u = stack.pop()
            comp.append(u)
            for nxt in radj[u]:
                if nxt not in comp_id:
                    comp_id[nxt] = cid
                    stack.append(nxt)
        if (len(comp) >= 2 or start in adj[start]) and (set(comp) & hot_edges):
            hot_sccs.add(cid)
        cid += 1
    if not hot_sccs:
        return []
    by_level = {2: set(), 1: set(), 0: set()}
    for es, ed, v, al in links:
        cs = comp_id.get(es)
        if cs is not None and cs == comp_id.get(ed) and cs in hot_sccs:
            by_level[al].add(v)
    for lvl in (2, 1, 0):
        if by_level[lvl]:
            return sorted(by_level[lvl])
    return []


def _tied_edges(chains: list, rails: list) -> set:
    """The edges that cannot close the gap of a chain pair they are in. ``chains``: the pairs
    ``(a, b)`` of edge chains that must carry the same count; ``rails``: per cell its rails, all with
    the same count.

    Counts are only ever raised. Raising an edge raises every chain it is in, and where the chain's
    partner is a single edge, that edge follows with the same amount. An edge of ``a`` whose raise
    arrives, through other pairs, at an edge of ``b`` raises both sides of ``(a, b)`` alike: the gap
    stays, and each balancing round adds one interval until another edge of ``a`` becomes the
    coarser one. Such an edge is returned when its chain has another edge that can take the raise."""
    follow: dict = defaultdict(list)  # edge -> (edge that follows it, the pair that says so)
    for c, (a, b) in enumerate(chains):
        for x, y in ((a, b), (b, a)):
            if len(y) == 1:
                for e in x:
                    if e != y[0]:
                        follow[e].append((y[0], c))
    for k, rs in enumerate(rails):
        single = [r[0] for r in rs if len(r) == 1]
        if not single:
            continue
        for r in rs:
            for e in r:
                if e != single[0]:
                    follow[e].append((single[0], -1 - k))
        for s0, s1 in zip(single, single[1:] + single[:1]):
            if s0 != s1:
                follow[s0].append((s1, -1 - k))

    def reaches(e: int, goal: set, skip: int) -> bool:
        seen, stack = {e}, [e]
        while stack and len(seen) < TIED_REACH:
            for y, c in follow.get(stack.pop(), ()):
                if c == skip or y in seen:
                    continue
                if y in goal:
                    return True
                seen.add(y)
                stack.append(y)
        return False

    tied: set = set()
    for c, (a, b) in enumerate(chains):
        for x, y in ((a, b), (b, a)):
            if len(x) < 2:
                continue
            goal = set(y) - set(x)
            hit = [e for e in x if e not in goal and e in follow and reaches(e, goal, c)]
            if len(hit) < len(set(x)):
                tied.update(hit)
    return tied


class Mesher:
    """The mesher of one virtual topology ``vt``: ``cells`` {cell: an object with ``id`` and
    ``volume``}, ``tps`` {cell: its TopoPrism}, ``opts`` a :class:`~ada.fem.hexpipe.config.MeshConfig`.
    ``cap_variant`` (None, or (algorithm, recombination, size factor[, "repair" | "tri"])) is the
    cell retry's setting for the free caps meshed next."""

    def __init__(
        self,
        vt,
        cells,
        tps,
        opts,
        quality_fn=None,
        seed_balance_fn=None,
        laplace_fn=None,
        cap_repair_fn=None,
        fallback_cids=(),
        extra_pairs=None,
    ):
        self.vt, self.cells, self.tps, self.opts = vt, cells, tps, opts
        self._quality_fn = quality_fn
        self._seed_balance_fn = seed_balance_fn
        self._laplace_fn = laplace_fn
        self._cap_repair_fn = cap_repair_fn
        self.fallback_cids = set(fallback_cids)
        self.extra_pairs = {int(k): list(v) for k, v in (extra_pairs or {}).items()}
        self.cap_variant = None
        self.last_fresh = 1
        self.cap_repairs = [0, 0]
        self.cap_polished = 0
        self.flat_splits = 0
        self.recombine_fallbacks = 0
        self.ladder_caps = 0
        self.odd_cap_ears = 0
        self.cap_unfolded = 0
        self.N = _Nodes()
        self.cnode = {}
        self.enodes = {}
        self.ndiv = {}
        self.fmesh = {}  # virtual face -> list of element node-id tuples
        self.fgrid = {}  # virtual face -> node grid (structured)
        self.fkind = {}
        self.size = {}  # vol -> in-plane size
        self.nl = {}
        self.fail = {}

    # -- seeds
    def seed(self):
        vt, o = self.vt, self.opts
        esize = defaultdict(lambda: o.element_size)
        lsize = o.layer_size or o.element_size
        nlmin = {}
        ar = o.ar_inplane
        for v, tp in self.tps.items():
            ext = tp.prism.extent
            # Thin sub-slices (e.g. a narrow level of a multi-layer solid) should not demand
            # multiple layers and crush neighbouring cap edge sizes below a sane aspect ratio.
            min_l = 1 if ext < 0.25 * lsize else o.min_layers
            nl = max(min_l, math.ceil(ext / lsize - 1e-9))
            nlmin[v] = nl
            s_ar = ar * ext / nl
            s_safe = min(o.element_size, 0.5 * o.max_aspect_ratio * ext / nl)
            s = min(o.element_size, max(s_ar, min(s_safe, 0.5 * o.element_size)))
            self.size[v] = s
            for f in tp.bottom + tp.top:
                for loop in vt.loops[vt.vf_face[f]]:
                    for e, _ in loop:
                        esize[e] = min(esize[e], s)
        # Identify tangent-cusp flank edges (a straight edge and a curved arc meeting at < 15 deg
        # on a cap loop, both short cusp-tip spans <= 2.5 * esize). Subdividing a 0 deg cusp tip
        # halves the tip triangle angle (~ h / (2R)) and produces needle wedges; keep base seed 1
        # and deprioritize lifting cusp flanks when other edges in a chain can absorb the lift.
        cusp_cos = math.cos(math.radians(15.0))
        cusp_flanks: set[int] = set()
        cusp_straight: set[int] = set()

        def _edge_tangent(e_id: int, at_v: int) -> np.ndarray | None:
            va, vb = vt.ve_a[e_id], vt.ve_b[e_id]
            if va == vb:
                return None
            pa, pb = vt.rep[va], vt.rep[vb]
            if vt.ve_curve[e_id] is None:
                tv = (pb - pa) if at_v == va else (pa - pb)
            else:
                mid = np.asarray(vt.ve_curve[e_id][1], float)
                tv = (4.0 * mid - 3.0 * pa - pb) if at_v == va else (4.0 * mid - 3.0 * pb - pa)
            ln = float(np.linalg.norm(tv))
            return (tv / ln) if ln > 1e-12 else None

        seen_cap_f: set[int] = set()
        for tp in self.tps.values():
            for vf in tp.bottom + tp.top:
                rf = vt.vf_face[vf]
                if rf in seen_cap_f:
                    continue
                seen_cap_f.add(rf)
                for loop in vt.loops[rf]:
                    m_lp = len(loop)
                    if m_lp < 2:
                        continue
                    for idx_l in range(m_lp):
                        e1, d1 = loop[idx_l]
                        e2, d2 = loop[(idx_l + 1) % m_lp]
                        if (vt.ve_curve[e1] is None) == (vt.ve_curve[e2] is None):
                            continue
                        if vt.ve_a[e1] == vt.ve_b[e1] or vt.ve_a[e2] == vt.ve_b[e2]:
                            continue
                        vc = vt.ve_b[e1] if d1 > 0 else vt.ve_a[e1]
                        t1 = _edge_tangent(e1, vc)
                        t2 = _edge_tangent(e2, vc)
                        if t1 is None or t2 is None or float(t1 @ t2) < cusp_cos:
                            continue
                        lim = 2.5 * min(esize[e1], esize[e2])
                        if vt.ve_len[e1] <= lim and vt.ve_len[e2] <= lim:
                            # Keep the curved cusp-flank edge single-span (its quadratic midside
                            # node still tracks the arc); keep the straight flank at nominal global
                            # element-size rounding and deprioritize lifting it so adjacent plates
                            # stay aligned without bisecting the 0 deg tip into a needle wedge.
                            e_arc = e1 if vt.ve_curve[e1] is not None else e2
                            e_str = e2 if e_arc == e1 else e1
                            cusp_flanks.add(e_arc)
                            cusp_straight.add(e_str)

        base = {}
        for e in range(len(vt.ve_a)):
            if e in cusp_flanks:
                base[e] = 1
                continue
            if e in cusp_straight:
                base[e] = max(1, int(round(vt.ve_len[e] / max(o.element_size, 1e-9))))
                continue
            n = max(1, math.ceil(vt.ve_len[e] / esize[e] - 1e-9))
            if vt.ve_curve[e] is not None:
                n = max(n, 8 if vt.ve_a[e] == vt.ve_b[e] else 2)
            base[e] = n

        # an edge whose count is tied to the chain it would have to catch up with is the last to be raised
        chains, rails_of = [], []
        for v, tp in self.tps.items():
            rails_of.append([list(r) for r in tp.rails])
            for r1, r2 in list(tp.rail_pairs) + list(tp.inner_pairs) + list(self.extra_pairs.get(v, ())):
                chains.append((list(r1), list(r2)))
            for ch in tp.sides.values():
                chains.append(([e for e, _ in ch[0]], [e for e, _ in ch[2]]))
        self.seed_tied = _tied_edges(chains, rails_of)
        lift_len = [
            (0.01 if (e in cusp_flanks or e in cusp_straight) else 1.0)
            * (TIED_LIFT if e in self.seed_tied else 1.0)
            * float(vt.ve_len[e])
            for e in range(len(vt.ve_a))
        ]

        def total(ch):
            return sum(self.ndiv[e] for e in ch)

        def lift(ch, target):
            ch = list(ch)
            rem = target - total(ch)
            if rem <= 0:
                return True
            if len(ch) == 1:
                self.ndiv[ch[0]] += rem
                return True
            # Distribute bulk increments proportional to edge length in O(len(ch)) so an
            # exponential seed cycle never stalls inside a +1 increment loop.
            if rem > 4 * len(ch):
                lens = [max(lift_len[e], 1e-12) for e in ch]
                ltot = sum(lens)
                for e, le in zip(ch, lens):
                    add = int(target * le / ltot) - self.ndiv[e]
                    if add >= 1:
                        self.ndiv[e] += add
            while total(ch) < target:
                e = max(ch, key=lambda e: lift_len[e] / self.ndiv[e])
                self.ndiv[e] += 1
            return True

        # balance the counts (only ever raised, so shared seeds take the finer requirement and it
        # propagates through the sweep / structured chains). First drop cells whose own side face
        # carries a mathematically impossible strict-subset constraint (e.g. b < t sharing every edge
        # of b plus extras, which forces ndiv(extras) == 0) so they never poison innocent neighbours.
        self.seed_iterations = 0
        self.seed_dropped = {}
        self.seed_info = {}
        if self._seed_balance_fn is not None and self.tps:
            cell_ids = list(self.tps)
            cell_vols = [float(self.cells[v].volume) * (1e-9 if v in self.fallback_cids else 1.0) for v in cell_ids]
            cell_rails = [[[int(e) for e in r] for r in self.tps[v].rails] for v in cell_ids]
            cell_rail_pairs = [
                [([int(e) for e in r1], [int(e) for e in r2]) for r1, r2 in self.tps[v].rail_pairs]
                + [([int(e) for e in r1], [int(e) for e in r2]) for r1, r2 in self.tps[v].inner_pairs]
                + [([int(e) for e in r1], [int(e) for e in r2]) for r1, r2 in self.extra_pairs.get(v, ())]
                for v in cell_ids
            ]
            cell_sides = [
                [
                    (int(f_), [int(e) for e, _ in ch[0]], [int(e) for e, _ in ch[2]])
                    for f_, ch in self.tps[v].sides.items()
                ]
                for v in cell_ids
            ]
            cell_nlmin = [int(nlmin[v]) for v in cell_ids]
            n_edges = len(vt.ve_a)
            base_arr = [int(base[e]) for e in range(n_edges)]
            len_arr = lift_len
            max_cap = max(600, 10 * max(base_arr, default=2))
            res = self._seed_balance_fn(
                n_edges,
                base_arr,
                len_arr,
                cell_ids,
                cell_vols,
                cell_rails,
                cell_rail_pairs,
                cell_sides,
                cell_nlmin,
                SEED_ROUNDS,
                max_cap,
                1,
            )
            if res is not None:
                self.seed_iterations = int(res["iterations"])
                self.ndiv = {e: int(v) for e, v in enumerate(res["ndiv"])}
                for v, d_sides, d_rails in zip(res["dropped_cells"], res["dropped_sides"], res["dropped_rails"]):
                    v = int(v)
                    lifting_items = [("side", int(f_)) for f_ in d_sides] + [
                        ("rail", tuple(int(e) for e in r_)) for r_ in d_rails
                    ]
                    self.seed_dropped[v] = (
                        "seed counts cannot be balanced (a sweep chain closes on itself with another count)"
                    )
                    self.seed_info[v] = {
                        "kind": "seed_cycle",
                        "lifting": sorted(set(lifting_items), key=str),
                    }
                    self.tps.pop(v, None)
                for v, tp in self.tps.items():
                    self.nl[v] = sum(self.ndiv[e] for e in tp.rails[0])
                self._build_eparam()
                return
        for v in list(self.tps):
            tp = self.tps[v]
            bad_f = []
            for f_, ch in tp.sides.items():
                sb = {e for e, _ in ch[0]}
                st_ = {e for e, _ in ch[2]}
                if sb and st_ and (sb < st_ or st_ < sb):
                    bad_f.append(("side", f_))
            if bad_f:
                self.seed_dropped[v] = (
                    "seed counts cannot be balanced (a sweep chain closes on itself with another count)"
                )
                self.seed_info[v] = {
                    "kind": "seed_cycle",
                    "lifting": sorted(bad_f, key=str),
                }
                del self.tps[v]
        max_cap = max(600, 10 * max(base.values(), default=2))
        while True:
            self.ndiv = dict(base)
            hist_ndiv = []
            hist_links = []
            for it in range(SEED_ROUNDS):
                hist_ndiv.append(dict(self.ndiv))
                lifting = set()
                lift_f = defaultdict(set)  # (refine records: the side faces / rails of a cell still raising)
                lifted_edges = defaultdict(set)
                amplifiers = set()
                amp_edges = defaultdict(set)
                it_links = []
                for v, tp in self.tps.items():
                    best_r = max(tp.rails, key=total)
                    tr = max(total(best_r), nlmin[v])
                    for r in tp.rails:
                        if total(r) < tr:
                            lift(r, tr)
                            lifting.add(v)
                            lift_f[v].add(("rail", r))
                            lifted_edges[v].update(r)
                            if total(best_r) == tr:
                                al = 2 if len(best_r) > len(r) else (1 if len(best_r) >= 2 else 0)
                                for es in best_r:
                                    for ed in r:
                                        it_links.append((es, ed, v, al))
                                if al == 2:
                                    amplifiers.add(v)
                                    amp_edges[v].update(r)
                    for r1, r2 in (
                        list(tp.rail_pairs) + list(tp.inner_pairs) + list(self.extra_pairs.get(v, ()))
                    ):  # (storey rails + matching inner cap edges)
                        t1, t2 = total(r1), total(r2)
                        if t1 != t2:
                            src_, dst_ = (r1, r2) if t1 > t2 else (r2, r1)
                            lift(dst_, max(t1, t2))
                            lifting.add(v)
                            lifted_edges[v].update(dst_)
                            al = 2 if len(src_) > len(dst_) else (1 if len(src_) >= 2 else 0)
                            for es in src_:
                                for ed in dst_:
                                    it_links.append((es, ed, v, al))
                            if al == 2:
                                amplifiers.add(v)
                                amp_edges[v].update(dst_)
                    for f_, ch in tp.sides.items():
                        b, t = [e for e, _ in ch[0]], [e for e, _ in ch[2]]
                        tb, tt = total(b), total(t)
                        if tb != tt:
                            src_, dst_ = (b, t) if tb > tt else (t, b)
                            lift(dst_, max(tb, tt))
                            lifting.add(v)
                            lift_f[v].add(("side", f_))
                            lifted_edges[v].update(dst_)
                            al = 2 if len(src_) > len(dst_) else (1 if len(src_) >= 2 else 0)
                            for es in src_:
                                for ed in dst_:
                                    it_links.append((es, ed, v, al))
                            if al == 2:
                                amplifiers.add(v)
                                amp_edges[v].update(dst_)
                hist_links.append(it_links)
                self.seed_iterations += 1
                if not lifting:
                    break
                if max(self.ndiv.values(), default=0) > max_cap:
                    break
            if not lifting:
                break
            # Find the actual feedback cycle (non-trivial SCC of actively growing edges) so downstream
            # cells that merely inherit pumped counts are never dropped before the cycle culprit.
            mid_idx = len(hist_ndiv) // 2
            ref_ndiv = hist_ndiv[mid_idx] if hist_ndiv else base
            growth = {e: self.ndiv[e] - ref_ndiv.get(e, 0) for e in self.ndiv}
            max_g = max(growth.values(), default=0)
            hot_edges = {e for e, g in growth.items() if g >= max(2, 0.5 * max_g)}
            tail_links = [lnk for batch in hist_links[mid_idx:] for lnk in batch]
            culprits = _hot_scc_culprits(tail_links, hot_edges)
            if not culprits:
                culprits = [v for v in amplifiers if amp_edges[v] & hot_edges]
            if not culprits:
                culprits = list(amplifiers)
            if not culprits:
                culprits = [v for v in lifting if lifted_edges[v] & hot_edges] or list(lifting)
            v = min(
                culprits,
                key=lambda v: self.cells[v].volume * (1e-9 if v in self.fallback_cids else 1.0),
            )
            self.seed_dropped[v] = "seed counts cannot be balanced (a sweep chain closes on itself with another count)"
            self.seed_info[v] = {
                "kind": "seed_cycle",
                "lifting": sorted(lift_f.get(v, ()), key=str),
            }
            del self.tps[v]
        for v, tp in self.tps.items():
            self.nl[v] = total(tp.rails[0])
        self._build_eparam()

    def _even_caps(self):
        """Make the boundary seed count of the caps even where a single extra interval does it.

        A region has an all-quad mesh only when its boundary has an even number of intervals; a cap with
        an odd count is left with triangles (wedge columns) by any recombination. The balanced seeds are
        taken as they are; for a cap with an odd count one of its edges gets one more interval, the
        equalities of the sweep (rails, storeys, side faces: bottom chain = top chain) are restored by
        raising the other chains, and the change is kept when fewer caps are odd afterwards. Small caps
        (``even_caps_min`` intervals or fewer, e.g. a triangle with one interval per edge) are not
        targets: one wedge column is the better mesh there. The result is reported in ``parity_info``."""
        vt = self.vt
        ndiv = self.ndiv
        min_nb = int(getattr(self.opts, "even_caps_min", 8))
        max_added = int(getattr(self.opts, "even_caps_max_added", 48))
        cons: list[tuple[tuple, tuple]] = []
        for v, tp in self.tps.items():
            rails = [tuple(int(e) for e in r) for r in tp.rails]
            for r in rails[1:]:
                cons.append((rails[0], r))
            for r1, r2 in list(tp.rail_pairs) + list(tp.inner_pairs) + list(self.extra_pairs.get(v, ())):
                cons.append((tuple(int(e) for e in r1), tuple(int(e) for e in r2)))
            for ch in tp.sides.values():
                cons.append((tuple(int(e) for e, _ in ch[0]), tuple(int(e) for e, _ in ch[2])))
        # (a constraint the balance left open is not this pass's to close; one chain inside the other cannot move)
        cons = [
            (a, b)
            for a, b in dict.fromkeys(cons)
            if a and b and sum(ndiv[e] for e in a) == sum(ndiv[e] for e in b) and not (set(a) & set(b))
        ]
        by_edge = defaultdict(list)
        for i, (a, b) in enumerate(cons):
            for e in set(a) | set(b):
                by_edge[e].append(i)
        faces: dict[int, list[int]] = {}
        for tp in self.tps.values():
            for f in tp.bottom + tp.top:
                rf = vt.vf_face[f]
                if rf not in faces:
                    faces[rf] = [int(e) for loop in vt.loops[rf] for e, _ in loop]
        by_edge_f = defaultdict(set)
        for rf, es in faces.items():
            for e in es:
                by_edge_f[e].add(rf)
        ve_len = vt.ve_len

        def weight(e, n):  # (the edge whose intervals are longest takes the extra one)
            return float(ve_len[e]) / n

        def trial(e0):
            nd = {e0: ndiv[e0] + 1}
            work = list(by_edge[e0])
            steps = 0
            while work:
                a, b = cons[work.pop()]
                ta = sum(nd.get(e, ndiv[e]) for e in a)
                tb = sum(nd.get(e, ndiv[e]) for e in b)
                if ta == tb:
                    continue
                dst = b if ta > tb else a
                for _ in range(abs(ta - tb)):
                    e = max(dst, key=lambda x: weight(x, nd.get(x, ndiv[x])))
                    nd[e] = nd.get(e, ndiv[e]) + 1
                    work.extend(by_edge[e])
                steps += 1
                if steps > 4000 or sum(n - ndiv[e] for e, n in nd.items()) > max_added:
                    return None
            return nd

        def is_odd(rf, nd=None):
            if nd is None:
                return sum(ndiv[e] for e in faces[rf]) % 2 == 1
            return sum(nd.get(e, ndiv[e]) for e in faces[rf]) % 2 == 1

        odd = {rf for rf in faces if is_odd(rf)}
        info = {"odd_before": len(odd), "raised": 0, "intervals_added": 0}
        skip: set[int] = set()
        while True:
            targets = sorted(
                (rf for rf in odd if rf not in skip and len(faces[rf]) and sum(ndiv[e] for e in faces[rf]) > min_nb),
                key=lambda rf: (-sum(ndiv[e] for e in faces[rf]), rf),
            )
            if not targets:
                break
            rf = targets[0]
            best = None
            cands = sorted(set(faces[rf]), key=lambda e: (-weight(e, ndiv[e]), e))
            for e0 in cands[:12]:
                if vt.ve_a[e0] == vt.ve_b[e0]:
                    continue  # (a closed edge: a full circle keeps its count)
                nd = trial(e0)
                if nd is None:
                    continue
                touched = set().union(*(by_edge_f[e] for e in nd))
                now_odd = {x for x in touched if is_odd(x, nd)}
                gain = len(odd & touched) - len(now_odd)
                # (a small cap turned odd costs one wedge column; a large one is what this pass removes)
                big_new = sum(1 for x in now_odd - odd if sum(nd.get(e, ndiv[e]) for e in faces[x]) > min_nb)
                added = sum(n - ndiv[e] for e, n in nd.items())
                if gain <= 0 or rf in now_odd:
                    continue
                key = (big_new, -gain, added)
                if best is None or key < best[0]:
                    best = (key, nd, touched, now_odd)
            if best is None:
                skip.add(rf)
                continue
            _, nd, touched, now_odd = best
            info["raised"] += 1
            info["intervals_added"] += sum(n - ndiv[e] for e, n in nd.items())
            ndiv.update(nd)
            odd = (odd - touched) | now_odd
        info["odd_after"] = len(odd)
        info["odd_large_after"] = sum(1 for rf in odd if sum(ndiv[e] for e in faces[rf]) > min_nb)
        self.parity_info = info
        for v, tp in self.tps.items():
            self.nl[v] = sum(ndiv[e] for e in tp.rails[0])

    def _build_eparam(self):
        """Seed breakpoints: where the nodes of an edge sit when they are not at equal steps.

        Across a side face the columns run from a node of the bottom chain to the node of the same
        number on the top chain. When one of the chains is a single edge and the other one is several
        edges (the side face is met by other cells on one cap only), the single edge takes the
        positions of the other chain's nodes, slid onto it along the sweep direction, so the columns
        stay along the sweep and the cap of the single edge gets the same shapes as the cap across.
        A single edge facing a single edge that has breakpoints takes them as well, which carries
        them through a stack of cells. Straight and curved edges alike; a closed edge keeps its equal
        steps. ``eparam[e]``: the positions as fractions of the edge's length, from its a end."""
        vt = self.vt
        if getattr(self.opts, "even_caps", True):
            self._even_caps()
        self.eparam = {}
        self._ecurve = {}
        src: dict[int, tuple] = {}
        jobs = []
        for v in sorted(self.tps):
            tp = self.tps[v]
            d = np.asarray(tp.d, float)
            nd = float(np.linalg.norm(d))
            if nd <= 0:
                continue
            for f_ in sorted(tp.sides):
                ch = tp.sides[f_]
                for w, (single, multi) in enumerate(((ch[0], ch[2]), (ch[2], ch[0]))):
                    if len(single) == 1 and multi and vt.ve_a[single[0][0]] != vt.ve_b[single[0][0]]:
                        jobs.append(((v, f_, w), single[0][0], list(multi), d / nd))

        def carry():
            for _ in range(8):
                changed = False
                for many in (True, False):
                    for key, e, multi, d in jobs:
                        if (len(multi) >= 2) != many or src.get(e, key) != key:
                            continue
                        if not many and (
                            multi[0][0] not in self.eparam or src.get(multi[0][0]) == (key[0], key[1], 1 - key[2])
                        ):
                            continue  # (nothing to take, or the other edge took its positions from this one)
                        if sum(self.ndiv[x] for x, _ in multi) != self.ndiv[e] or self.ndiv[e] < 2:
                            continue
                        t = self._slid_positions(e, multi, d)
                        if t is None or (e in self.eparam and np.allclose(self.eparam[e], t, atol=1e-9)):
                            continue
                        self.eparam[e] = t
                        src[e] = key
                        changed = True
                if not changed:
                    break

        carry()
        if self._align_cusps(src):
            carry()  # (through the stacks of the edges that moved)

    def _align_cusps(self, src) -> int:
        """Nodes across the gap of a cusp of a cap's outline: the number of edges whose nodes moved.

        Where two consecutive edges of a cap leave their common vertex nearly along each other (an
        arc tangent to a line, a taper), the cap between them is a sliver: narrower than
        ``cusp_align`` element sizes for some length. Its elements are good only when the nodes of
        the two edges face each other. The side with fewer nodes in that length takes, node by node,
        the position across from the nearest node of the other side (no node moves further than
        half its interval, nor closer than 0.3 intervals to the next one). Edges that have seed
        breakpoints already keep them."""
        vt = self.vt
        w_rel = float(getattr(self.opts, "cusp_align", 0.0) or 0.0)
        if w_rel <= 0:
            return 0
        fsize: dict = {}
        for v, tp in self.tps.items():
            for f in list(tp.bottom) + list(tp.top):
                fsize[f] = min(fsize.get(f, np.inf), float(self.size.get(v, self.opts.element_size)))
        moved = 0
        self.cusp_info = info = {"cusps": 0, "edges": 0, "nodes": 0}

        def chain(lp, i, step, size):
            """[(edge, forward from the vertex)] and the polyline away from the cusp vertex."""
            out, X, m = [], None, len(lp)
            for k in range(m - 1):
                e, dr = lp[(i + step * k) % m] if step > 0 else lp[(i - 1 - k) % m]
                fw = (dr > 0) == (step > 0)
                P = self._edge_curve(e)[0]
                P = P if fw else P[::-1]
                if X is not None:
                    a, b = X[-1] - X[-2], P[min(1, len(P) - 1)] - P[0]
                    if a @ b < 0.94 * np.linalg.norm(a) * np.linalg.norm(b):
                        break  # (the outline turns: the sliver ends here)
                out.append((e, fw, 0.0 if X is None else float(np.linalg.norm(np.diff(X, axis=0), axis=1).sum())))
                X = P if X is None else np.vstack([X, P[1:]])
                if float(np.linalg.norm(np.diff(X, axis=0), axis=1).sum()) > 12 * size:
                    break
            return out, X

        def project(Q, X):
            """Arc length along polyline X of the points nearest to Q, and the distances."""
            A, B = X[:-1], X[1:]
            seg = B - A
            ln = np.linalg.norm(seg, axis=1)
            u = np.clip(((Q[:, None, :] - A[None]) * seg[None]).sum(2) / np.maximum(ln * ln, 1e-300)[None], 0.0, 1.0)
            dist = np.linalg.norm(Q[:, None, :] - (A[None] + u[:, :, None] * seg[None]), axis=2)
            k = np.argmin(dist, axis=1)
            i = np.arange(len(Q))
            s0 = np.concatenate([[0.0], np.cumsum(ln)])
            return s0[k] + u[i, k] * ln[k], dist[i, k]

        def nodes(ch, pend):
            """[(arc length from the vertex, is a vertex)] of the nodes of a side, the cusp vertex left out."""
            out = []
            for e, fw, s0 in ch:
                L = float(vt.ve_len[e])
                t = pend[e][0] if e in pend else self.eparam.get(e)
                t = np.linspace(0.0, 1.0, self.ndiv[e] + 1) if t is None else t
                out += [(s0 + (x if fw else 1.0 - x) * L, False) for x in t[1:-1]]
                out.append((s0 + L, True))
            return out

        def across(side, S, X_from, X_to, only_vertices):
            """Where the nodes of one side (within S) are across on the other: lengths along it."""
            ss_ = [x for x, v_ in side if x <= S + 1e-9 and (v_ or not only_vertices)]
            if not ss_:
                return np.zeros(0)
            s_f = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(X_from, axis=0), axis=1))])
            Q = np.stack([np.interp(ss_, s_f, X_from[:, k]) for k in range(3)], axis=1)
            return np.sort(project(Q, X_to)[0])

        def snap(ch, S, cand, pend):
            """Move the free nodes of a side (within S) onto the nearest of ``cand``."""
            for e, fw, s0 in ch:
                n = self.ndiv[e]
                if n < 2 or e in src or (e in self.eparam and e not in pend) or not len(cand):
                    continue
                L = float(vt.ve_len[e])
                h = L / n
                new, lock = pend.get(e) or (np.linspace(0.0, 1.0, n + 1), frozenset())
                new, lock = new.copy(), set(lock)
                prev = s0
                for j in range(1, n) if fw else range(n - 1, 0, -1):
                    s_j = s0 + (new[j] if fw else 1.0 - new[j]) * L
                    if j not in lock:
                        if s_j > S:
                            break
                        c = cand[(cand > prev + 0.3 * h) & (cand < s0 + L - 0.3 * h)]
                        if len(c):
                            c_ = float(c[int(np.argmin(np.abs(c - s_j)))])
                            if 1e-9 < abs(c_ - s_j) <= 0.5 * h:
                                x = (c_ - s0) / L
                                new[j] = x if fw else 1.0 - x
                                lock.add(j)
                                s_j = c_
                            elif abs(c_ - s_j) <= 1e-9:
                                lock.add(j)
                    prev = s_j
                if np.all(np.diff(new) > 0.2 / n):
                    pend[e] = (new, frozenset(lock))

        seen = set()
        for f in sorted(fsize):
            size = fsize[f]
            w = w_rel * size
            for lp in vt.loops[vt.vf_face[f]]:
                if len(lp) < 3:
                    continue
                for i in range(len(lp)):
                    ea, eb = lp[i - 1][0], lp[i][0]
                    if ea == eb or (min(ea, eb), max(ea, eb)) in seen:
                        continue
                    if vt.ve_a[ea] == vt.ve_b[ea] or vt.ve_a[eb] == vt.ve_b[eb]:
                        continue
                    cA, XA = chain(lp, i, -1, size)
                    cB, XB = chain(lp, i, 1, size)
                    if not cA or not cB or {e for e, _, _ in cA} & {e for e, _, _ in cB}:
                        continue
                    # the sliver: from the vertex for as long as the two sides stay within w
                    sA = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(XA, axis=0), axis=1))])
                    n_s = max(8, int(sA[-1] / (0.1 * size)))
                    ss = np.linspace(0.0, sA[-1], n_s + 1)[1:]
                    QA = np.stack([np.interp(ss, sA, XA[:, k]) for k in range(3)], axis=1)
                    sB, gap = project(QA, XB)
                    far = np.nonzero(gap > w)[0]
                    k_end = int(far[0]) if len(far) else len(ss)
                    if k_end == 0 or ss[k_end - 1] < 0.6 * size:
                        continue  # (an ordinary corner)
                    S_a, S_b = float(ss[k_end - 1]), float(sB[k_end - 1])
                    seen.add((min(ea, eb), max(ea, eb)))
                    info["cusps"] += 1
                    pend: dict = {}
                    # the vertices of either side first: they cannot move, the nodes across can
                    snap(cA, S_a, across(nodes(cB, pend), S_b, XB, XA, True), pend)
                    snap(cB, S_b, across(nodes(cA, pend), S_a, XA, XB, True), pend)
                    # then the side with fewer nodes takes the positions of the other side's nodes
                    nA = [x for x in nodes(cA, pend) if x[0] <= S_a + 1e-9]
                    nB = [x for x in nodes(cB, pend) if x[0] <= S_b + 1e-9]
                    a_few = len(nA) < len(nB)
                    if len(nA) == len(nB):  # (a tie goes by the geometry, not by the loop's sense)
                        la = tuple(np.round(XA[min(len(XA) - 1, 1)], 6).tolist())
                        lb = tuple(np.round(XB[min(len(XB) - 1, 1)], 6).tolist())
                        a_few = (vt.ve_curve[ea] is None, la) >= (vt.ve_curve[eb] is None, lb)
                    if a_few:
                        snap(cA, S_a, across(nodes(cB, pend), S_b, XB, XA, False), pend)
                    else:
                        snap(cB, S_b, across(nodes(cA, pend), S_a, XA, XB, False), pend)
                    for e, (new, lock) in sorted(pend.items()):
                        if lock and not np.allclose(new, np.linspace(0.0, 1.0, len(new)), atol=1e-9):
                            self.eparam[e] = new
                            src[e] = ("cusp", f)
                            moved += 1
                            info["edges"] += 1
                            info["nodes"] += len(lock)
        return moved

    def _edge_curve(self, e):
        """(points, fractions of the length) of a fine polyline along edge e, from a to b."""
        if e not in self._ecurve:
            vt = self.vt
            if vt.ve_curve[e] is None:
                X = np.array([vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]]], float)
            else:
                X = np.asarray(vt.points(e, 2048), float)  # (an arc of a quarter turn: 0.02 um off the curve)
            s = np.concatenate([[0.0], np.cumsum(np.linalg.norm(np.diff(X, axis=0), axis=1))])
            self._ecurve[e] = (X, s / s[-1] if s[-1] > 0 else s)
        return self._ecurve[e]

    def _edge_points(self, e):
        """The node positions along edge e from a to b (no nodes are made)."""
        vt = self.vt
        n = self.ndiv[e]
        if e in self.eparam:
            X, s = self._edge_curve(e)
            t = self.eparam[e]
            return np.stack([np.interp(t, s, X[:, k]) for k in range(3)], axis=1)
        if vt.ve_curve[e] is None:  # (straight: sampled from its canonically first end, so the node
            # coordinates do not depend on which cell made the edge)
            a, b = vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]]
            t = np.linspace(0, 1, n + 1)[:, None]
            rv = tuple(np.round(b, 7).tolist()) < tuple(np.round(a, 7).tolist())
            return (b + t * (a - b))[::-1] if rv else a + t * (b - a)
        return np.asarray(vt.points(e, n), float)

    def _slid_positions(self, e, multi, d):
        """The positions on edge e (fractions of its length) of the nodes of the chain ``multi``, slid
        along ``d``; None when they do not come out in order."""
        P = []
        for x, dr in multi:
            Q = self._edge_points(x)
            Q = Q if dr > 0 else Q[::-1]
            P += list(Q if not P else Q[1:])
        P = np.asarray(P, float)
        if len(P) != self.ndiv[e] + 1:
            return None
        X, s = self._edge_curve(e)
        Xp = X - np.outer(X @ d, d)
        Pp = P - np.outer(P @ d, d)
        A, B = Xp[:-1], Xp[1:]
        seg = B - A
        L2 = np.maximum((seg * seg).sum(1), 1e-300)
        u = np.clip(((Pp[:, None, :] - A[None]) * seg[None]).sum(2) / L2[None], 0.0, 1.0)
        dist = np.linalg.norm(Pp[:, None, :] - (A[None] + u[:, :, None] * seg[None]), axis=2)
        k = np.argmin(dist, axis=1)
        i = np.arange(len(P))
        t = s[k] + u[i, k] * (s[k + 1] - s[k])
        if t[0] > t[-1]:
            t = t[::-1]
        t[0], t[-1] = 0.0, 1.0  # (the ends are the edge's own, also where a slanted side face ends beside them)

        return t if np.all(np.diff(t) > 1e-6) else None

    # -- nodes
    def cn(self, c):
        if c not in self.cnode:
            self.cnode[c] = self.N.add(self.vt.rep[c])
        return self.cnode[c]

    def en(self, e):
        """Node ids along virtual edge e, from a to b."""
        if e not in self.enodes:
            pts = self._edge_points(e)

            self.enodes[e] = (
                [self.cn(self.vt.ve_a[e])] + [self.N.add(p) for p in pts[1:-1]] + [self.cn(self.vt.ve_b[e])]
            )
        return self.enodes[e]

    def chain_nodes(self, ch):
        out = []
        for e, d in ch:
            ns = self.en(e)
            ns = ns if d > 0 else ns[::-1]
            out += ns if not out else ns[1:]
        return out

    # -- structured side faces
    def grid(self, f, ch):
        """Node grid G[i][k] of side face f for the chains ch = (B, R1, T, R2): G[:,0] the bottom chain,
        G[i,:] the column of bottom node i."""
        B, R1, T, R2 = (self.chain_nodes(c) for c in ch)
        m, n = len(B) - 1, len(R1) - 1
        if len(T) - 1 != m or len(R2) - 1 != n:
            raise _info(
                RuntimeError(f"side face seeds unbalanced ({m} vs {len(T) - 1}, {n} vs {len(R2) - 1})"),
                kind="seed",
                face=f,
                ch=ch,
                counts=(m, len(T) - 1, n, len(R2) - 1),
            )
        Tr, L = (
            T[::-1],
            R2[::-1],
        )  # top nodes above the bottom ones; left column upwards
        if f in self.fgrid:
            G0 = self.fgrid[f]
            for G in (G0, G0.T):
                for A in (G, G[::-1], G[:, ::-1], G[::-1, ::-1]):
                    if (
                        A.shape == (m + 1, n + 1)
                        and list(A[:, 0]) == B
                        and list(A[:, -1]) == Tr
                        and list(A[-1, :]) == R1
                        and list(A[0, :]) == L
                    ):
                        return A
            raise RuntimeError("side face already structured between other corners")
        if f in self.fmesh:
            raise RuntimeError("side face already meshed as a cap of a neighbour")
        X = self.N.pos
        PB, PT, PL, PR = X(B), X(Tr), X(L), X(R1)
        G = np.zeros((m + 1, n + 1), dtype=np.int64)
        G[:, 0], G[:, -1], G[0, :], G[-1, :] = B, Tr, L, R1
        if m > 1 and n > 1:
            u = np.linspace(0.0, 1.0, m + 1)[1:-1, None, None]
            w = np.linspace(0.0, 1.0, n + 1)[None, 1:-1, None]
            P_in = (
                (1.0 - w) * PB[1:-1, None, :]
                + w * PT[1:-1, None, :]
                + (1.0 - u) * PL[None, 1:-1, :]
                + u * PR[None, 1:-1, :]
                - ((1.0 - u) * (1.0 - w) * PB[0] + u * (1.0 - w) * PB[-1] + (1.0 - u) * w * PT[0] + u * w * PT[-1])
            )
            G[1:m, 1:n] = self.N.add_many(P_in.reshape(-1, 3)).reshape(m - 1, n - 1)
        self.fgrid[f] = G
        self.fmesh[f] = [
            (int(G[i, k]), int(G[i + 1, k]), int(G[i + 1, k + 1]), int(G[i, k + 1])) for i in range(m) for k in range(n)
        ]
        self.fkind[f] = "structured"
        return G

    def _try_structured_cap(self, f, loop, org, e1, e2, uv) -> bool:
        """Fast pure-NumPy transfinite Coons quad mesh for a clean 4-sided single-loop planar cap whose
        opposite logical sides carry equal seed counts. Returns True when meshed (skipping gmsh), False
        to fall through to gmsh."""
        if self.cap_variant is not None or len(loop) < 4:
            return False
        # Group consecutive edges along the loop into logical chains, breaking at corners > 15 deg.
        edge_nodes = []
        for e, d in loop:
            ns = self.en(e)
            edge_nodes.append(ns if d > 0 else ns[::-1])
        k_edges = len(loop)
        corners = []
        cos_straight = math.cos(math.radians(15.0))
        for i in range(k_edges):
            prev_ns = edge_nodes[i - 1]
            curr_ns = edge_nodes[i]
            p_prev = np.asarray(uv[prev_ns[-2]], float)
            p_mid = np.asarray(uv[curr_ns[0]], float)
            p_next = np.asarray(uv[curr_ns[1]], float)
            v1 = p_mid - p_prev
            v2 = p_next - p_mid
            n1 = float(np.hypot(v1[0], v1[1]))
            n2 = float(np.hypot(v2[0], v2[1]))
            if n1 < 1e-12 or n2 < 1e-12:
                return False
            if float((v1[0] * v2[0] + v1[1] * v2[1]) / (n1 * n2)) < cos_straight:
                corners.append(i)
        if len(corners) != 4:
            if k_edges == 4:
                corners = [0, 1, 2, 3]
            else:
                return False
        # Build the 4 chains of node ids in CCW order: C0 (bottom), C1 (right), C2 (top), C3 (left).
        chains = []
        for ci in range(4):
            i0 = corners[ci]
            i1 = corners[(ci + 1) % 4]
            idxs = list(range(i0, i1)) if i1 > i0 else list(range(i0, k_edges)) + list(range(0, i1))
            ns_c = []
            for j in idxs:
                ns = edge_nodes[j]
                ns_c += ns if not ns_c else ns[1:]
            chains.append(ns_c)
        B, R1, T, R2 = chains
        m, n = len(B) - 1, len(R1) - 1
        if m < 1 or n < 1 or len(T) - 1 != m or len(R2) - 1 != n:
            return False
        Tr, L = T[::-1], R2[::-1]
        if B[0] != L[0] or B[-1] != R1[0] or Tr[0] != L[-1] or Tr[-1] != R1[-1]:
            return False
        PB = np.array([uv[nid] for nid in B], dtype=np.float64)
        PT = np.array([uv[nid] for nid in Tr], dtype=np.float64)
        PL = np.array([uv[nid] for nid in L], dtype=np.float64)
        PR = np.array([uv[nid] for nid in R1], dtype=np.float64)
        P2 = np.empty((m + 1, n + 1, 2), dtype=np.float64)
        P2[:, 0], P2[:, -1], P2[0, :], P2[-1, :] = PB, PT, PL, PR
        if m > 1 and n > 1:
            u = np.linspace(0.0, 1.0, m + 1)[1:-1, None, None]
            w = np.linspace(0.0, 1.0, n + 1)[None, 1:-1, None]
            P2[1:m, 1:n] = (
                (1.0 - w) * PB[1:-1, None, :]
                + w * PT[1:-1, None, :]
                + (1.0 - u) * PL[None, 1:-1, :]
                + u * PR[None, 1:-1, :]
                - ((1.0 - u) * (1.0 - w) * PB[0] + u * (1.0 - w) * PB[-1] + (1.0 - u) * w * PT[0] + u * w * PT[-1])
            )
        # Quality guard: verify every quad corner has positive 2D scaled Jacobian comfortably above gate.
        Q = np.stack([P2[:-1, :-1], P2[1:, :-1], P2[1:, 1:], P2[:-1, 1:]], axis=2).reshape(-1, 4, 2)
        a = Q - np.roll(Q, 1, axis=1)
        b = np.roll(Q, -1, axis=1) - Q
        cr = a[:, :, 0] * b[:, :, 1] - a[:, :, 1] * b[:, :, 0]
        den = np.maximum(np.hypot(a[:, :, 0], a[:, :, 1]) * np.hypot(b[:, :, 0], b[:, :, 1]), 1e-300)
        q_min = float((cr / den).min())
        if q_min <= max(float(self.opts.min_scaled_jacobian) + 0.05, 0.20):
            return False
        flat = float(self.opts.flat_corner_deg or 0.0)
        if flat > 0.0:
            cos_flat = math.cos(math.radians(flat))
            dot_c = (-(a[:, :, 0] * b[:, :, 0] + a[:, :, 1] * b[:, :, 1])) / den
            if float(dot_c.min()) < cos_flat:
                return False
        G = np.zeros((m + 1, n + 1), dtype=np.int64)
        G[:, 0], G[:, -1], G[0, :], G[-1, :] = B, Tr, L, R1
        if m > 1 and n > 1:
            uv_in = P2[1:m, 1:n].reshape(-1, 2)
            pts3 = org + uv_in[:, :1] * e1 + uv_in[:, 1:2] * e2
            G[1:m, 1:n] = self.N.add_many(pts3).reshape(m - 1, n - 1)
        self.fmesh[f] = [
            (int(G[i, k]), int(G[i + 1, k]), int(G[i + 1, k + 1]), int(G[i, k + 1])) for i in range(m) for k in range(n)
        ]
        self.fkind[f] = "structured"
        return True

    def _odd_cap_ear(self, loops, uv):
        """The corner an odd cap gives up as one triangle: ((loop index, index of the edge before the corner), the
        node before it, the corner node, the node after it), or None.

        A cap whose boundary has an odd number of intervals has no all-quad mesh, and the full-quad recombination
        fails on it as a whole (what is left is a mesh with triangles all over). With one triangle cut off at a
        corner the rest has an even boundary. The corner is a convex one of the outer loop, the nearest to a
        right angle with legs of like length (``MeshConfig.odd_cap_ear``; ties go by position)."""
        if not getattr(self.opts, "odd_cap_ear", True):
            return None
        vt = self.vt
        nb = sum(self.ndiv[e] for loop in loops for e, _ in loop)
        if nb % 2 == 0 or nb < 5:
            return None
        used = defaultdict(int)
        ends = defaultdict(int)
        for loop in loops:
            for e, _ in loop:
                used[e] += 1
                ends[vt.ve_a[e]] += 1
                ends[vt.ve_b[e]] += 1
        rings = []
        for loop in loops:
            Q = np.array([uv[n] for e, d in loop for n in (self.en(e) if d > 0 else self.en(e)[::-1])[:-1]])
            rings.append(0.5 * abs(float(np.sum(Q[:, 0] * np.roll(Q[:, 1], -1) - np.roll(Q[:, 0], -1) * Q[:, 1]))))
        li = int(np.argmax(rings))
        loop = loops[li]
        m = len(loop)
        if m < 2:
            return None
        bn = sorted(uv)
        B = np.array([uv[n] for n in bn], dtype=np.float64)
        best = None
        for k in range(m):
            (ea, da), (eb, db) = loop[k], loop[(k + 1) % m]
            if ea == eb or used[ea] != 1 or used[eb] != 1:
                continue
            if vt.ve_a[ea] == vt.ve_b[ea] or vt.ve_a[eb] == vt.ve_b[eb]:
                continue
            na = self.en(ea) if da > 0 else self.en(ea)[::-1]
            nb_ = self.en(eb) if db > 0 else self.en(eb)[::-1]
            p, c, n = na[-2], na[-1], nb_[1]
            vc = vt.ve_b[ea] if da > 0 else vt.ve_a[ea]
            if nb_[0] != c or p == n or ends[vc] != 2:
                continue
            P0, P1, P2 = (np.asarray(uv[x], float) for x in (p, c, n))
            a, b = P1 - P0, P2 - P1
            la, lb = float(np.hypot(*a)), float(np.hypot(*b))
            cr = float(a[0] * b[1] - a[1] * b[0])
            if min(la, lb) < 1e-12 or cr <= 0.0:
                continue
            ang = 180.0 - math.degrees(math.atan2(cr, float(a @ b)))
            ratio = max(la, lb) / min(la, lb)
            if not 60.0 <= ang <= 120.0 or ratio > 2.0:
                continue
            # (no other boundary node in or on the triangle)
            w0 = (B[:, 0] - P0[0]) * a[1] - (B[:, 1] - P0[1]) * a[0]
            w1 = (B[:, 0] - P1[0]) * b[1] - (B[:, 1] - P1[1]) * b[0]
            ch = P0 - P2
            w2 = (B[:, 0] - P2[0]) * ch[1] - (B[:, 1] - P2[1]) * ch[0]
            eps = 1e-9 * max(la, lb) ** 2
            inside = (w0 <= eps) & (w1 <= eps) & (w2 <= eps)
            if int(inside.sum()) > 3:
                continue
            key = (round(abs(ang - 90.0) / 30.0 + (ratio - 1.0), 3), _ck(self.N.x[c]))
            if best is None or key < best[0]:
                best = (key, ((li, k), p, c, n))
        return None if best is None else best[1]

    # -- free quad mesh of a planar virtual face on its boundary nodes
    def free(self, f, size):
        vt = self.vt
        rf = vt.vf_face[f]
        loops = vt.loops[rf]
        nrm = self._normal(rf)
        nrm = np.round(nrm / np.linalg.norm(nrm), 12)  # (no kernel noise: ties in the cap mesh go the same way)
        nrm = nrm / np.linalg.norm(nrm)
        nrm = nrm if nrm[int(np.argmax(np.abs(nrm)))] > 0 else -nrm  # (the sense as well: not the first cell's)
        e1 = np.cross(nrm, [1.0, 0, 0] if abs(nrm[0]) < 0.9 else [0, 1.0, 0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(nrm, e1)
        # gmsh's cap mesh depends on the order its curves are created in: the curves, the loops' first curve
        # and the plane origin follow the geometry (never the edge / node ids, i.e. the cells' order)
        en_map = {e: self.en(e) for loop in loops for e, _ in loop}
        nx = self.N.x
        ekey = {e: _edge_key(nx, ns) for e, ns in en_map.items()}
        loops = [_rotate(_ccw(loop, nx, en_map.__getitem__, e1, e2), ekey) for loop in loops]
        bn = sorted({n for ns in en_map.values() for n in ns})
        org = self.N.x[min(bn, key=lambda n: _ck(self.N.x[n]))]
        uv = {n: ((self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2) for n in bn}
        tri_only = bool(self.cap_variant and len(self.cap_variant) > 3 and self.cap_variant[3] == "tri")
        if len(loops) == 1 and not tri_only and self._try_structured_cap(f, loops[0], org, e1, e2, uv):
            return
        # a narrow cap (no room for inner nodes) is meshed as a ladder: rungs across, no gmsh
        ladder = None
        if len(loops) == 1 and not tri_only and getattr(self.opts, "ladder_caps", True):
            ring = []
            for e, d in loops[0]:
                ns = self.en(e) if d > 0 else self.en(e)[::-1]
                ring += ns[:-1]
            if len(set(ring)) == len(ring):
                Qr = np.array([uv[n] for n in ring], dtype=np.float64)
                seg = np.linalg.norm(np.roll(Qr, -1, axis=0) - Qr, axis=1)
                ar2 = 0.5 * abs(float(np.sum(Qr[:, 0] * np.roll(Qr[:, 1], -1) - np.roll(Qr[:, 0], -1) * Qr[:, 1])))
                h_loc = max(float(np.median(seg)), 1e-12)
                if (
                    2.0 * ar2 / max(float(seg.sum()), 1e-12)
                    <= float(getattr(self.opts, "ladder_caps_width", 0.8)) * h_loc
                ):
                    got = _ladder_cap(Qr)
                    if got is not None:
                        ladder = ([tuple(ring[i] for i in el) for el in got[0]], got[1])
                        if got[1] >= float(getattr(self.opts, "ladder_caps_q", 0.7)):
                            self.fmesh[f] = ladder[0]
                            self.fkind[f] = "free"
                            self.ladder_caps += 1
                            return
        elems = []
        ear = None if tri_only else self._odd_cap_ear(loops, uv)
        trim = {}  # edge -> (intervals dropped at its start, at its end), in the order its curves are made
        with scratch_model("fb_free") as gmsh:
            geo = gmsh.model.geo
            pt = {}

            def P(n):
                if n not in pt:
                    pt[n] = geo.addPoint(uv[n][0], uv[n][1], 0.0)
                return pt[n]

            lines = {}
            trans = []
            segs = []
            rev = {}
            for e in sorted(ekey, key=ekey.get):
                rev[e] = _reversed(self.N.x, self.en(e))
            if ear is not None:
                # the ear's corner node is left out: the edge before it loses its last interval, the one after it
                # its first, and the chord between their neighbours closes the loop
                (li, k), chord_nodes = ear[0], (ear[1], ear[3])
                for (e, d), at_end in ((loops[li][k], True), (loops[li][(k + 1) % len(loops[li])], False)):
                    last = at_end == ((d > 0) != rev[e])
                    trim[e] = (0, 1) if last else (1, 0)
            for e in sorted(ekey, key=ekey.get):
                ns = self.en(e)
                ns = ns[::-1] if rev[e] else ns
                if e in trim:
                    ns = ns[trim[e][0] : len(ns) - trim[e][1]]
                    if len(ns) < 2:
                        lines[e] = []
                        continue
                if vt.ve_curve[e] is None and e not in self.eparam:
                    lt = geo.addLine(P(ns[0]), P(ns[-1]))
                    lines[e] = [lt]
                    trans.append((lt, len(ns)))
                    segs.append((lt, ns))
                elif vt.ve_curve[e] is None:  # straight with seed breakpoints: one line per 1..2 intervals
                    lines[e] = []
                    for i in range(0, len(ns) - 1, 2):
                        step = min(2, len(ns) - 1 - i)
                        lt = geo.addLine(P(ns[i]), P(ns[i + step]))
                        lines[e].append(lt)
                        trans.append((lt, step + 1))
                        segs.append((lt, ns[i : i + step + 1]))
                else:  # curved: a spline through the edge's own nodes (chords would cut the corner of a coarse arc)
                    lines[e] = []
                    nseg = len(ns) - 1
                    cut = [0, nseg] if ns[0] != ns[-1] else [0, 2 * ((nseg // 2 + 1) // 2), nseg]
                    for i0, i1 in zip(cut[:-1], cut[1:]):
                        lt = geo.addSpline([P(n) for n in ns[i0 : i1 + 1]])
                        lines[e].append(lt)
                        trans.append((lt, i1 - i0 + 1))
                        segs.append((lt, ns[i0 : i1 + 1]))
            cls = []
            polys = []
            for li_, loop in enumerate(loops):
                tags, poly = [], []
                for k_, (e, d) in enumerate(loop):
                    tags += lines[e] if (d > 0) != rev[e] else [-t for t in reversed(lines[e])]
                    ns = self.en(e) if d > 0 else self.en(e)[::-1]
                    if ear is not None and ear[0] == (li_, k_):
                        lt = geo.addLine(P(chord_nodes[0]), P(chord_nodes[1]))
                        tags.append(lt)
                        trans.append((lt, 2))
                        segs.append((lt, list(chord_nodes)))
                    poly += [uv[n] for n in ns[:-1] if ear is None or n != ear[2]]
                poly = np.array(poly)
                area = 0.5 * abs(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
                if area < 1e-10:
                    raise RuntimeError("free cap mesh: degenerate zero-area loop")
                segs_len = np.linalg.norm(np.roll(poly, -1, axis=0) - poly, axis=1)
                perim = float(np.sum(segs_len))
                if float(np.min(segs_len)) < 1e-9 or (perim > 0.0 and 2.0 * area / perim < 1e-6):
                    raise RuntimeError("free cap mesh: degenerate sliver loop")
                if len(set(map(tuple, np.round(poly, 9)))) < len(poly):
                    raise RuntimeError("free cap mesh: pinched 2D boundary loop")
                polys.append(poly)
                cls.append((area, geo.addCurveLoop(tags, reorient=True), poly))
            if _has_crossing(polys):
                raise RuntimeError("free cap mesh: self-intersecting 2D boundary loop")
            cls.sort(key=lambda item: -item[0])
            # Classify multiple loops by 2D containment: a face whose boundary splits into disjoint
            # outer loops (e.g. a cap bridged across by a neighbour imprint) needs one PlaneSurface per
            # outer loop rather than passing disjoint loops as holes of the largest loop.
            n_lp = len(cls)
            parent = [-1] * n_lp
            for i in range(1, n_lp):
                pi = cls[i][2]
                # Test edge midpoints so shared boundary vertices never confuse the even-odd test.
                mids_i = 0.5 * (pi + np.roll(pi, -1, axis=0))
                for p in range(i - 1, -1, -1):
                    if any(_inside(q, cls[p][2]) % 2 == 1 for q in mids_i):
                        parent[i] = p
                        break
            depth = [0] * n_lp
            for i in range(n_lp):
                if parent[i] >= 0:
                    depth[i] = depth[parent[i]] + 1
            children: dict[int, list[int]] = defaultdict(list)
            for i in range(n_lp):
                if parent[i] >= 0:
                    children[parent[i]].append(i)
            outer_loops = [i for i in range(n_lp) if depth[i] % 2 == 0]
            outer_area = sum(cls[i][0] for i in outer_loops)
            n_bseg = sum(n - 1 for _, n in trans)
            if n_bseg > 4000:
                raise RuntimeError(f"free cap mesh: excessive boundary node count ({n_bseg})")
            var_ = self.cap_variant or (
                self.opts.surface_algorithm,
                self.opts.recombine_algorithm,
                1.0,
            )
            h_max = max(size * var_[2], 1e-9)
            if outer_area / (h_max * h_max) > 25_000:
                # A sliver cell whose tiny extent crushed ``size`` would ask gmsh for millions of
                # interior elements and hang recombination; clamp to a safe interior density bound.
                h_max = math.sqrt(outer_area / 25_000.0)
            surfs = [geo.addPlaneSurface([cls[i][1]] + [cls[c][1] for c in children[i]]) for i in outer_loops]
            geo.synchronize()
            for lt, n in trans:
                gmsh.model.mesh.setTransfiniteCurve(lt, n)
            if not (
                len(var_) > 3 and var_[3] == "tri"
            ):  # ("tri": the last resort of the cell retry, a triangle cap = a wedge cell)
                for s in surfs:
                    gmsh.model.mesh.setRecombine(2, s)
            gmsh.option.setNumber("Mesh.MeshSizeMax", h_max)
            gmsh.option.setNumber("Mesh.MeshSizeMin", 0)
            gmsh.option.setNumber("Mesh.Algorithm", var_[0])
            gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1 if n_bseg > 800 else var_[1])
            gmsh.option.setNumber("Mesh.MeshSizeExtendFromBoundary", int(bool(self.opts.cap_size_from_boundary)))
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
            gmsh.option.setNumber("Mesh.MeshOnlyVisible", 0)
            gmsh.option.setNumber("Mesh.Smoothing", int(bool(self.opts.cap_smoothing)))
            try:
                gmsh.model.mesh.generate(2)
            except Exception:  # (the recombination failed: gmsh's simple one; algorithm mesh.cap.recombine_fallback)
                self.recombine_fallbacks += 1
                gmsh.model.mesh.clear()
                gmsh.option.setNumber("Mesh.RecombinationAlgorithm", 1)
                gmsh.model.mesh.generate(2)
            # gmsh nodes -> mine: end points by entity, curve nodes in order along each curve, inner nodes new
            g2n = {}
            for n, ptag in pt.items():
                tg, _, _ = gmsh.model.mesh.getNodes(0, ptag)
                if len(tg):
                    g2n[int(tg[0])] = n
            for lt, mine in segs:
                tg, _, par = gmsh.model.mesh.getNodes(1, lt)
                if len(tg) != len(mine) - 2:
                    raise RuntimeError(
                        f"free cap mesh: boundary nodes do not correspond ({len(tg)} for {len(mine) - 2})"
                    )
                for k, i in enumerate(np.argsort(np.asarray(par))):
                    g2n[int(tg[i])] = mine[k + 1]
            for s in surfs:
                itags, ixyz, _ = gmsh.model.mesh.getNodes(2, s)
                for t, x in zip(itags.tolist(), np.asarray(ixyz).reshape(-1, 3)):
                    g2n[int(t)] = self.N.add(org + x[0] * e1 + x[1] * e2)
                etypes, _, enodes = gmsh.model.mesh.getElements(2, s)
                for et, conn in zip(etypes, enodes):
                    nper = {3: 4, 2: 3}.get(int(et))
                    if nper:
                        for row in np.asarray(conn, dtype=np.int64).reshape(-1, nper):
                            elems.append(tuple(g2n[int(t)] for t in row))
        if elems:
            X2 = {n: ((self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2) for el in elems for n in el}
            elems, unfolded = _unfold_triangles(elems, X2)
            self.cap_unfolded += unfolded
            covered = 0.5 * sum(abs(_area2([X2[n][0] for n in el], [X2[n][1] for n in el])) for el in elems)
            inside = sum((1.0 if depth[i] % 2 == 0 else -1.0) * cls[i][0] for i in range(n_lp))
            if covered > inside * (1.0 + 1e-6) + 1e-12:
                raise RuntimeError("free cap mesh: elements overlap")
        if ear is not None and elems:
            elems.append(tuple(ear[1:]))
            self.odd_cap_ears += 1
        if ladder is not None and elems:
            # (gmsh's mesh and the ladder: the one with fewer corners under 45 degrees, then the better worst corner)
            def _score(els):
                qs = []
                for el in els:
                    P_ = np.array([((self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2) for n in el])
                    if float(np.sum(P_[:, 0] * np.roll(P_[:, 1], -1) - np.roll(P_[:, 0], -1) * P_[:, 1])) < 0.0:
                        P_ = P_[::-1]
                    qs.append(float(_q2d(P_)))
                return (sum(1 for q_ in qs if q_ < 0.7071), -min(qs))

            if _score(ladder[0]) < _score(elems):
                elems = ladder[0]
                self.ladder_caps += 1
        if not elems:
            raise RuntimeError("free cap mesh: no elements")
        if len(var_) > 3 and var_[3] == "repair" and len(elems) <= 2500:
            # retry of a cell refused at the quality gate: the cap's bad quads are repaired in the plane (inner nodes
            # only; the boundary nodes are the neighbours'), what cannot be repaired is split into two triangles
            if self._cap_repair_fn is not None:
                all_n = sorted({n for el in elems for n in el})
                n2i = {n: i for i, n in enumerate(all_n)}
                P_all = self.N.x[all_n] - org
                xy = np.column_stack([P_all @ e1, P_all @ e2]).astype(np.float64, copy=False)
                bset = set(bn)
                fmask = np.array([1 if n in bset else 0 for n in all_n], dtype=np.uint8)
                q_in = np.array(
                    [[n2i[n] for n in el] for el in elems if len(el) == 4],
                    dtype=np.int32,
                ).reshape(-1, 4)
                t_in = np.array(
                    [[n2i[n] for n in el] for el in elems if len(el) == 3],
                    dtype=np.int32,
                ).reshape(-1, 3)
                cr = self._cap_repair_fn(q_in, t_in, xy, fmask, float(self.opts.cap_repair_q))
                # (the native repair splits a concave quad along either diagonal: a cap it had to split is done here)
                if cr is not None and not int(cr["nsplit"]):
                    xy_out = np.asarray(cr["xy"], dtype=np.float64)
                    moved_idx = np.asarray(cr["moved"], dtype=np.int64).tolist()
                    for idx_m in moved_idx:
                        self.N.x[all_n[idx_m]] = org + xy_out[idx_m, 0] * e1 + xy_out[idx_m, 1] * e2
                    q_out = np.asarray(cr["quads"], dtype=np.int64).reshape(-1, 4)
                    t_out = np.asarray(cr["tris"], dtype=np.int64).reshape(-1, 3)
                    elems = [tuple(all_n[i] for i in row) for row in q_out.tolist()] + [
                        tuple(all_n[i] for i in row) for row in t_out.tolist()
                    ]
                    self.cap_repairs[0] += len(moved_idx)
                else:
                    X2 = {n: np.array([(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2]) for el in elems for n in el}
                    elems, moved, nsplit = _cap_repair(elems, X2, bset, self.opts.cap_repair_q)
                    for n in moved:
                        self.N.x[n] = org + X2[n][0] * e1 + X2[n][1] * e2
                    self.cap_repairs[0] += len(moved)
                    self.cap_repairs[1] += nsplit
            else:
                X2 = {n: np.array([(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2]) for el in elems for n in el}
                elems, moved, nsplit = _cap_repair(elems, X2, set(bn), self.opts.cap_repair_q)
                for n in moved:
                    self.N.x[n] = org + X2[n][0] * e1 + X2[n][1] * e2
                self.cap_repairs[0] += len(moved)
                self.cap_repairs[1] += nsplit
        polish = float(getattr(self.opts, "cap_polish_q", 0.0) or 0.0)
        if polish > 0 and not tri_only and 2 <= len(elems) <= 2500:
            # every free cap: its inner nodes are moved where that raises the worst corner sine of an element
            # below ``cap_polish_q`` (the corners a solver flags are those under 45 degrees: sine 0.707)
            X2 = {n: np.array([(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2]) for el in elems for n in el}
            _, moved, _ = _cap_repair(elems, X2, set(bn), polish, split=False)
            for n in moved:
                self.N.x[n] = org + X2[n][0] * e1 + X2[n][1] * e2
            self.cap_polished += len(moved)
        # a quad with a (nearly) straight corner - two of its edges on a smooth boundary, e.g. at the tangent
        # end of an arc - has a zero Jacobian there whatever the inner nodes do. With ``flat_corner_deg`` > 0 it
        # is split along the diagonal from that corner into two triangles (two wedges per layer); off by
        # default (on the reference subset the triangles were as bad as the quad).
        flat = float(self.opts.flat_corner_deg or 0.0)
        if flat > 0:
            out_ = []
            cf_ = np.cos(np.radians(flat))
            for el in elems:
                if len(el) != 4:
                    out_.append(el)
                    continue
                X = np.array([[(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2] for n in el])
                worst, kw = 1.0, -1
                for k in range(4):
                    a, b = X[k - 1] - X[k], X[(k + 1) % 4] - X[k]
                    c = float(a @ b) / max(float(np.linalg.norm(a) * np.linalg.norm(b)), 1e-300)
                    if c < worst:
                        worst, kw = c, k
                if worst < cf_:
                    out_.append((el[kw], el[(kw + 1) % 4], el[(kw + 2) % 4]))
                    out_.append((el[kw], el[(kw + 2) % 4], el[(kw + 3) % 4]))
                    self.flat_splits += 1
                else:
                    out_.append(el)
            elems = out_
        self.fmesh[f] = elems
        self.fkind[f] = "free"

    # -- one cell
    def sweep(self, v, flip=False, sj_gate: float | None = None):
        vt, tp, N = self.vt, self.tps[v], self.N
        min_sj = float(self.opts.min_scaled_jacobian if sj_gate is None else sj_gate)
        # (this attempt's own finding: a sharp corner seen on an earlier cell must not steer this cell's retries)
        self.last_sharp = False
        nl = self.nl[v]
        if any(sum(self.ndiv[e] for e in r) != nl for r in tp.rails):
            raise RuntimeError("layer counts differ between the cell's rails")
        grids = {f: self.grid(f, ch) for f, ch in tp.sides.items()}
        done_b = sum(f in self.fmesh for f in tp.bottom)
        done_t = sum(f in self.fmesh for f in tp.top)
        if tp.source_top is None:
            src_top = (done_t > done_b) != flip
        else:
            src_top = tp.source_top
        src, tgt = (tp.top, tp.bottom) if src_top else (tp.bottom, tp.top)
        col = {}
        if not tp.partial:
            for G in grids.values():
                for i in range(G.shape[0]):
                    c = [int(x) for x in (G[i, ::-1] if src_top else G[i, :])]
                    col[c[0]] = c
        else:  # stacked sides: a column runs through the storeys' grids, from the source cap to the target
            part, ends = {}, set()
            for G in grids.values():
                for i in range(G.shape[0]):
                    c = [int(x) for x in (G[i, ::-1] if src_top else G[i, :])]
                    ends.add(c[-1])
                    if len(c) > len(part.get(c[0], ())):
                        part[c[0]] = c
            for n, c in part.items():
                if n in ends:
                    continue
                c = list(c)
                while len(c) < nl + 1 and c[-1] in part:
                    c += part[c[-1]][1:]
                if len(c) != nl + 1:
                    raise RuntimeError("stacked side faces: a column does not span the layers")
                col[n] = c
        fresh = []
        proj_nodes0 = len(N.x)
        pinned_target: dict[int, int] = {}

        # If any target-cap face already carries a mesh from a neighbour (e.g. a perpendicular
        # plate's structured side grid or an adjacent cell's cap):
        # 1) When its exact 1-to-1 opposite face on the source cap is still unmeshed, project
        #    that existing target mesh back onto the source face before calling gmsh on the rest.
        # 2) When BOTH opposite faces are already meshed with matching topology (or just projected),
        #    pin every node n_s -> n_t directly so columns run straight to the exact target nodes
        #    without Laplace drift causing false `capnodes` rejections.
        # 3) For a many-to-one cell (len(tgt) == 1 already meshed, len(src) >= 2 all unmeshed),
        #    if the target mesh conforms to the source's inner imprint nodes/edges, project and
        #    partition it across the source faces so sweeping forward matches element-for-element.
        def _project_interior(t_els_, fixed_map: dict[int, int], t_int_: list[int], ns__, cs__, nd_s__, d__):
            Pi_ = N.pos(t_int_)
            Pi_s_ = Pi_ + np.outer((cs__ - Pi_ @ ns__) / nd_s__, d__)
            if not fixed_map:
                return Pi_s_
            b_ids = sorted(fixed_map)
            Pb_t = N.pos(b_ids)
            Pb_t_s = Pb_t + np.outer((cs__ - Pb_t @ ns__) / nd_s__, d__)
            Pb_s = N.pos([fixed_map[n_] for n_ in b_ids])
            disp_b = Pb_s - Pb_t_s
            if float(np.max(np.abs(disp_b))) <= 1e-5:
                return Pi_s_
            int_idx = {n_: i for i, n_ in enumerate(t_int_)}
            bnd_idx = {n_: i for i, n_ in enumerate(b_ids)}
            nbrs_i: list[set[int]] = [set() for _ in t_int_]
            nbrs_b: list[set[int]] = [set() for _ in t_int_]
            for el_ in t_els_:
                k_len = len(el_)
                for kk in range(k_len):
                    u_, w_ = el_[kk], el_[(kk + 1) % k_len]
                    if u_ in int_idx:
                        iu = int_idx[u_]
                        if w_ in int_idx:
                            nbrs_i[iu].add(int_idx[w_])
                        elif w_ in bnd_idx:
                            nbrs_b[iu].add(bnd_idx[w_])
                    if w_ in int_idx:
                        iw = int_idx[w_]
                        if u_ in int_idx:
                            nbrs_i[iw].add(int_idx[u_])
                        elif u_ in bnd_idx:
                            nbrs_b[iw].add(bnd_idx[u_])
            eii_ = [(i, j) for i, s_ in enumerate(nbrs_i) for j in s_ if i < j]
            eib_ = [(i, j) for i, s_ in enumerate(nbrs_b) for j in s_]
            deg_ = np.array([len(nbrs_i[i]) + len(nbrs_b[i]) for i in range(len(t_int_))], dtype=np.float64)
            if eib_:
                eii_a = np.array(eii_, dtype=np.int64).reshape(-1, 2)
                eib_a = np.array(eib_, dtype=np.int64).reshape(-1, 2)
                deg_safe = np.maximum(deg_, 1.0)
                disp_i = (
                    self._laplace_fn(len(t_int_), eii_a, eib_a, deg_safe, disp_b)
                    if self._laplace_fn is not None
                    else None
                )
                if disp_i is None:
                    disp_i = _solve_laplace(len(t_int_), eii_a, eib_a, deg_safe, disp_b)
                Pi_s_ = Pi_s_ + disp_i
                Pi_s_ = Pi_s_ + np.outer((cs__ - Pi_s_ @ ns__) / nd_s__, d__)
            return Pi_s_

        if any(f in self.fmesh for f in tgt):
            pr_ = tp.prism
            sfaces_ = pr_.top if src_top else pr_.bottom
            if pr_ is not None and sfaces_:
                splanes_ = [pr_.planes[f] for f in sfaces_]
                ns_, cs_ = splanes_[int(np.argmax([vt.topo.face_area(f) for f in sfaces_]))]
                nd_s = float(ns_ @ tp.d)
                if abs(nd_s) > 1e-9 and not any(
                    abs(abs(n_ @ ns_) - 1) > 1e-6 or abs(abs(c_) - abs(cs_)) > max(vt.tol, 1e-9) for n_, c_ in splanes_
                ):
                    col_t2s = {c_[-1]: c_[0] for c_ in col.values()}
                    h_min = min(
                        vt.ve_len[e] / self.ndiv[e]
                        for f_ in src + tgt
                        for loop_ in vt.loops[vt.vf_face[f_]]
                        for e, _ in loop_
                    )
                    ptol = max(self.opts.weld_rel * h_min, 2.0 * vt.tol)
                    src_bnodes = {}
                    src_bpos = {}
                    for fs_ in src:
                        bn = sorted({n_ for lp_ in vt.loops[vt.vf_face[fs_]] for e_, _ in lp_ for n_ in self.en(e_)})
                        src_bnodes[fs_] = bn
                        src_bpos[fs_] = N.pos(bn) if bn else np.zeros((0, 3))
                    used_src = set()
                    for ft_ in tgt:
                        if ft_ not in self.fmesh:
                            continue
                        bt = sorted({n_ for lp_ in vt.loops[vt.vf_face[ft_]] for e_, _ in lp_ for n_ in self.en(e_)})
                        if not bt:
                            continue
                        Pt = N.pos(bt)
                        Pt_s = Pt + np.outer((cs_ - Pt @ ns_) / nd_s, tp.d)
                        for fs_ in src:
                            if fs_ in used_src or len(src_bnodes[fs_]) != len(bt):
                                continue
                            bs = src_bnodes[fs_]
                            Ps = src_bpos[fs_]
                            bmap = {}
                            bs_set = set(bs)
                            ok_m = True
                            for k_, nt_id in enumerate(bt):
                                mapped = col_t2s.get(nt_id)
                                if mapped is not None and mapped in bs_set:
                                    bmap[nt_id] = mapped
                                else:
                                    dd = np.linalg.norm(Ps - Pt_s[k_], axis=1)
                                    j_ = int(np.argmin(dd))
                                    if dd[j_] <= ptol:
                                        bmap[nt_id] = bs[j_]
                                    else:
                                        ok_m = False
                                        break
                            if not (ok_m and len(set(bmap.values())) == len(bs)):
                                continue
                            t_els = self.fmesh[ft_]
                            if fs_ not in self.fmesh:
                                t_all = sorted({n_ for el_ in t_els for n_ in el_})
                                t_int = [n_ for n_ in t_all if n_ not in bmap]
                                nmap = dict(bmap)
                                if t_int:
                                    Pi_s = _project_interior(t_els, bmap, t_int, ns_, cs_, nd_s, tp.d)
                                    new_ids = N.add_many(Pi_s)
                                    for nt_id, ns_id in zip(t_int, new_ids.tolist()):
                                        nmap[nt_id] = int(ns_id)
                                self.fmesh[fs_] = [tuple(nmap[n_] for n_ in el_) for el_ in t_els]
                                self.fkind[fs_] = "projected"
                                fresh.append(fs_)
                                for nt_id, ns_id in nmap.items():
                                    pinned_target[ns_id] = nt_id
                                used_src.add(fs_)
                                break
                            else:
                                # Both faces already carry meshes: match interior nodes by slid proximity
                                s_els = self.fmesh[fs_]
                                if len(s_els) != len(t_els):
                                    continue
                                s_all = sorted({n_ for el_ in s_els for n_ in el_})
                                t_all = sorted({n_ for el_ in t_els for n_ in el_})
                                if len(s_all) != len(t_all):
                                    continue
                                s_int = [n_ for n_ in s_all if n_ not in bs_set]
                                t_int = [n_ for n_ in t_all if n_ not in bmap]
                                if len(s_int) != len(t_int):
                                    continue
                                nmap = dict(bmap)
                                ok_i = True
                                if t_int:
                                    Pi = N.pos(t_int)
                                    Pi_s = Pi + np.outer((cs_ - Pi @ ns_) / nd_s, tp.d)
                                    Ps_i = N.pos(s_int)
                                    # Match each slid target node to its nearest source node within half edge size
                                    itol = max(2.0 * ptol, 0.25 * self.size[v])
                                    for k_, nt_id in enumerate(t_int):
                                        dd = np.linalg.norm(Ps_i - Pi_s[k_], axis=1)
                                        j_ = int(np.argmin(dd))
                                        if dd[j_] <= itol:
                                            nmap[nt_id] = s_int[j_]
                                        else:
                                            ok_i = False
                                            break
                                if ok_i and len(set(nmap.values())) == len(s_all):
                                    s_set = {frozenset(el_) for el_ in s_els}
                                    if all(frozenset(nmap[n_] for n_ in el_) in s_set for el_ in t_els):
                                        for nt_id, ns_id in nmap.items():
                                            pinned_target[ns_id] = nt_id
                                        used_src.add(fs_)
                                        break
                    # Many-to-one projection: single already-meshed target face projected across >=2 source faces
                    if (
                        len(tgt) == 1
                        and tgt[0] in self.fmesh
                        and len(src) >= 2
                        and any(f_ not in self.fmesh for f_ in src)
                    ):
                        ft_ = tgt[0]
                        t_els = self.fmesh[ft_]
                        t_all = sorted({n_ for el_ in t_els for n_ in el_})
                        Pt_all = N.pos(t_all)
                        Pt_all_s = Pt_all + np.outer((cs_ - Pt_all @ ns_) / nd_s, tp.d)
                        src_all_b = sorted({n_ for bn_ in src_bnodes.values() for n_ in bn_})
                        src_all_b_set = set(src_all_b)
                        t_to_s: dict[int, int] = {}
                        used_t = set()
                        for nt_id in t_all:
                            mapped = col_t2s.get(nt_id)
                            if mapped is not None and mapped in src_all_b_set:
                                t_to_s[nt_id] = mapped
                                used_t.add(nt_id)
                        # Match remaining source boundary/imprint nodes (plus interior nodes of any
                        # already-meshed source face) to slid target nodes
                        exist_src_nodes = sorted(
                            src_all_b_set
                            | {n_ for fs_ in src if fs_ in self.fmesh for el_ in self.fmesh[fs_] for n_ in el_}
                        )
                        inner_sb = [n_ for n_ in exist_src_nodes if n_ not in set(t_to_s.values())]
                        ok_m2o = True
                        if inner_sb:
                            Ps_in = N.pos(inner_sb)
                            m2o_tol = max(ptol, 0.25 * self.size[v])
                            for k_, ns_id in enumerate(inner_sb):
                                dd = np.linalg.norm(Pt_all_s - Ps_in[k_], axis=1)
                                j_ = int(np.argmin(dd))
                                nt_id = t_all[j_]
                                if dd[j_] <= m2o_tol and nt_id not in used_t:
                                    t_to_s[nt_id] = ns_id
                                    used_t.add(nt_id)
                                else:
                                    ok_m2o = False
                                    break
                        if ok_m2o and src_all_b_set <= set(t_to_s.values()):
                            # Check that every required source boundary/imprint edge exists in t_els (no straddling elements)
                            t_edges = set()
                            for el_ in t_els:
                                for k_ in range(len(el_)):
                                    a_, b_ = el_[k_], el_[(k_ + 1) % len(el_)]
                                    if a_ in t_to_s and b_ in t_to_s:
                                        sa_, sb_ = t_to_s[a_], t_to_s[b_]
                                        t_edges.add((min(sa_, sb_), max(sa_, sb_)))
                            req_edges = set()
                            for fs_ in src:
                                for lp_ in vt.loops[vt.vf_face[fs_]]:
                                    for e_, _ in lp_:
                                        en_ = self.en(e_)
                                        for a_, b_ in zip(en_[:-1], en_[1:]):
                                            req_edges.add((min(a_, b_), max(a_, b_)))
                            if req_edges <= t_edges:
                                t_int = [n_ for n_ in t_all if n_ not in t_to_s]
                                nmap = dict(t_to_s)
                                if t_int:
                                    Pi_s = _project_interior(t_els, t_to_s, t_int, ns_, cs_, nd_s, tp.d)
                                    new_ids = N.add_many(Pi_s)
                                    for nt_id, ns_id in zip(t_int, new_ids.tolist()):
                                        nmap[nt_id] = int(ns_id)
                                polys_s = {fs_: self._poly(fs_) for fs_ in src}
                                buckets: dict[int, list] = {fs_: [] for fs_ in src}
                                for el_ in t_els:
                                    sel_ = tuple(nmap[n_] for n_ in el_)
                                    c_el = N.pos(sel_).mean(0)
                                    placed = False
                                    for fs_, (org_, e1_, e2_, lps_) in polys_s.items():
                                        q_ = np.array([(c_el - org_) @ e1_, (c_el - org_) @ e2_])
                                        if sum(_inside(q_, lp_) for lp_ in lps_) % 2:
                                            buckets[fs_].append(sel_)
                                            placed = True
                                            break
                                    if not placed:
                                        sel_set = set(sel_)
                                        best_fs = max(src, key=lambda fs_: len(sel_set & set(src_bnodes[fs_])))
                                        buckets[best_fs].append(sel_)
                                if all(buckets[fs_] for fs_ in src) and all(
                                    fs_ not in self.fmesh
                                    or (
                                        len(buckets[fs_]) == len(self.fmesh[fs_])
                                        and {frozenset(e_) for e_ in buckets[fs_]}
                                        == {frozenset(e_) for e_ in self.fmesh[fs_]}
                                    )
                                    for fs_ in src
                                ):
                                    for fs_ in src:
                                        if fs_ not in self.fmesh:
                                            self.fmesh[fs_] = buckets[fs_]
                                            self.fkind[fs_] = "projected"
                                            fresh.append(fs_)
                                    for nt_id, ns_id in nmap.items():
                                        pinned_target[ns_id] = nt_id
        self.last_fresh = sum(f not in self.fmesh for f in src)
        for f in src:
            if f not in self.fmesh:
                try:
                    self.free(f, self.size[v])
                except Exception:
                    N.truncate(proj_nodes0)
                    for g in fresh:  # (the caps made for this attempt go with it)
                        self.fmesh.pop(g, None)
                        self.fkind.pop(g, None)
                    raise
                fresh.append(f)
        elems = [el for f in src for el in self.fmesh[f]]
        if fresh and self.opts.cap_precheck:
            # a source cap element whose worst corner sine is at or below the gate cannot give a prism above it (the
            # scaled Jacobian of the swept element is at most that sine): refused before the morph is solved
            qs, kq = 2.0, -1
            buf = N._buf
            for nper in (4, 3):
                idxs = [k_ for k_, el in enumerate(elems) if len(el) == nper]
                if not idxs:
                    continue
                P = buf[np.array([elems[k_] for k_ in idxs], dtype=np.int64)]
                a = P - np.roll(P, 1, axis=1)
                b = np.roll(P, -1, axis=1) - P
                cr = np.cross(a, b)
                sg = np.einsum("ijk,ik->ij", cr, cr.sum(axis=1))
                den = np.maximum(np.linalg.norm(a, axis=2) * np.linalg.norm(b, axis=2), 1e-300)
                q_all = (np.sign(sg) * np.linalg.norm(cr, axis=2) / den).min(axis=1)
                jmin = int(np.argmin(q_all))
                if float(q_all[jmin]) < qs:
                    qs, kq = float(q_all[jmin]), idxs[jmin]
            if qs <= min_sj:
                at_ = N.pos(elems[kq]).mean(0)
                # is the worst corner the cap's OWN corner (both element edges there on the cap's edges)? Then no mesh
                # on these seeds passes: the partition has to remove the sharp corner (reported with its angle)
                el = elems[kq]
                P = N.pos(el)
                a, b = P - np.roll(P, 1, axis=0), np.roll(P, -1, axis=0) - P
                sn = np.linalg.norm(np.cross(a, b), axis=1) / np.maximum(
                    np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-300
                )
                kc = int(np.argmin(sn))
                eset = set()
                for f in src:
                    for loop in vt.loops[vt.vf_face[f]]:
                        for e, _ in loop:
                            ns_ = self.en(e)
                            eset.update(zip(ns_[:-1], ns_[1:]))
                            eset.update(zip(ns_[1:], ns_[:-1]))
                own = (el[kc - 1], el[kc]) in eset and (
                    el[kc],
                    el[(kc + 1) % len(el)],
                ) in eset
                ang = math.degrees(
                    math.atan2(
                        float(sn[kc]),
                        float(-(a[kc] @ b[kc]) / max(np.linalg.norm(a[kc]) * np.linalg.norm(b[kc]), 1e-300)),
                    )
                )
                self.last_sharp = own and ang < 90
                for f in fresh:
                    self.fmesh.pop(f, None)
                    self.fkind.pop(f, None)
                raise _info(
                    RuntimeError(
                        f"swept elements distorted, inverted or collapsed (scaled Jacobian {qs:.2f} at {','.join(f'{x:.3f}' for x in at_)}; "
                        f"source cap mesh" + (f", own corner {ang:.1f} deg" if own else "") + ")"
                    ),
                    kind="quality",
                    point=np.array(at_),
                    corner=np.array(P[kc]),
                    own=bool(own),
                    angle=float(ang),
                    ea=np.array(-a[kc]),
                    eb=np.array(b[kc]),
                )
        snodes = sorted({n for el in elems for n in el})
        # Pin matched source->target face nodes directly into `col` with straight columns so
        # already-meshed opposite faces match node-for-node without Laplace drift.
        pin_nodes0 = len(N.x)
        pin_pairs = [(ns_id, pinned_target[ns_id]) for ns_id in snodes if ns_id not in col and ns_id in pinned_target]
        if pin_pairs:
            if nl > 1:
                Ps_p = N.pos([a_ for a_, _ in pin_pairs])
                Pt_p = N.pos([b_ for _, b_ in pin_pairs])
                fracs_p = np.arange(1, nl, dtype=np.float64)[None, :, None] / nl
                P_mid = Ps_p[:, None, :] + fracs_p * (Pt_p - Ps_p)[:, None, :]
                mid_ids = N.add_many(P_mid.reshape(-1, 3)).reshape(len(pin_pairs), nl - 1)
                for idx_p, (a_, b_) in enumerate(pin_pairs):
                    col[a_] = [a_] + mid_ids[idx_p].tolist() + [b_]
            else:
                for a_, b_ in pin_pairs:
                    col[a_] = [a_, b_]
        inner = [n for n in snodes if n not in col]
        # target plane, base map along d
        pr = tp.prism
        tfaces = pr.bottom if src_top else pr.top
        nt, ct = cap_plane(vt, pr, tfaces)
        if cap_in_several_planes(vt, pr, tfaces):
            for f in fresh:
                self.fmesh.pop(f, None)
                self.fkind.pop(f, None)
            raise _info(RuntimeError("target cap in several planes"), kind="planes")
        d = tp.d

        def slide(P):
            return P + np.outer((ct - P @ nt) / (nt @ d), d)

        if inner:
            ii = {n: k for k, n in enumerate(inner)}
            ring = sorted(col)
            bi = {n: k for k, n in enumerate(ring)}
            pairs = set()
            for el in elems:
                for a, b in zip(el, el[1:] + el[:1]):
                    pairs.add((a, b) if a < b else (b, a))
            eii, eib = [], []
            deg = np.zeros(len(inner))
            for a, b in pairs:
                if a in ii and b in ii:
                    eii.append((ii[a], ii[b]))
                    deg[ii[a]] += 1
                    deg[ii[b]] += 1
                elif a in ii:
                    eib.append((ii[a], bi[b]))
                    deg[ii[a]] += 1
                elif b in ii:
                    eib.append((ii[b], bi[a]))
                    deg[ii[b]] += 1
            eii = np.array(eii, dtype=np.int64).reshape(-1, 2)
            eib = np.array(eib, dtype=np.int64).reshape(-1, 2)
            PI, PB = N.pos(inner), N.pos(ring)
            TI, TB = slide(PI), slide(PB)
            res = np.hstack([N.pos([col[n][k] for n in ring]) - (PB + (k / nl) * (TB - PB)) for k in range(1, nl + 1)])
            if float(np.max(np.abs(res))) <= 1e-12:
                sol = np.zeros((len(inner), res.shape[1]))
            else:
                deg_safe = np.maximum(deg, 1)
                sol = self._laplace_fn(len(inner), eii, eib, deg_safe, res) if self._laplace_fn is not None else None
                if sol is None:
                    sol = _solve_laplace(len(inner), eii, eib, deg_safe, res)
            # target layer: adopt the nodes that are already there
            exist = set()
            for f in tgt:
                for loop in vt.loops[vt.vf_face[f]]:
                    for e, _ in loop:
                        exist.update(self.en(e))
                for el in self.fmesh.get(f, ()):
                    exist.update(el)
            exist -= {c[-1] for c in col.values()}
            exist = sorted(exist)
            top_pos = TI + sol[:, 3 * (nl - 1) :]
            adopt = {}
            if exist:
                EX = N.pos(exist)
                h = min(
                    vt.ve_len[e] / self.ndiv[e] for f in src + tgt for loop in vt.loops[vt.vf_face[f]] for e, _ in loop
                )
                wtol_base = self.opts.weld_rel * h
                if len(EX) >= 2:
                    dmat = np.linalg.norm(EX[:, None, :] - EX[None, :, :], axis=2)
                    np.fill_diagonal(dmat, np.inf)
                    local_sep = dmat.min(axis=1)
                    wtol_per = np.maximum(wtol_base, np.minimum(0.2 * self.size[v], 0.42 * local_sep))
                else:
                    wtol_per = np.full(len(EX), max(wtol_base, 0.2 * self.size[v]))
                for k, p in enumerate(top_pos):
                    dd = np.linalg.norm(EX - p, axis=1)
                    j = int(np.argmin(dd))
                    if dd[j] <= wtol_per[j]:
                        adopt[k] = exist[j]
                if len(set(adopt.values())) < len(exist):
                    # Straight projection fallback: when a distant beveled boundary shifts the
                    # harmonic displacement `sol` slightly past `wtol_per` at an aligned inner
                    # imprint edge, match remaining nodes against the unshifted projection TI.
                    used_ex = set(adopt.values())
                    for k, p_ti in enumerate(TI):
                        if k in adopt:
                            continue
                        dd = np.linalg.norm(EX - p_ti, axis=1)
                        j = int(np.argmin(dd))
                        if exist[j] not in used_ex and dd[j] <= wtol_per[j]:
                            adopt[k] = exist[j]
                            used_ex.add(exist[j])
                if (
                    len(inner) == len(exist)
                    and len(exist) <= 500
                    and (len(set(adopt.values())) != len(exist) or len(adopt) != len(exist))
                ):
                    # Anisotropic structured grid fallback: when source and target carry the exact
                    # same interior node count (1-to-1 bijection), solve optimal minimum-weight
                    # bipartite matching on top_pos -> EX (verified below by the exact element-for-
                    # element topology check and scaled Jacobian gate).
                    max_d = 0.5 * max(self.size[v], self.opts.element_size)
                    D_all = np.linalg.norm(top_pos[:, None, :] - EX[None, :, :], axis=2)
                    matching = _min_weight_bijection(D_all)
                    if all(float(D_all[k_, j_]) <= max_d for k_, j_ in matching):
                        adopt = {k_: exist[j_] for k_, j_ in matching}
                if len(set(adopt.values())) != len(exist) or len(adopt) != len(exist):
                    for f in fresh:
                        self.fmesh.pop(f, None)
                        self.fkind.pop(f, None)
                    raise _info(
                        RuntimeError(
                            f"target cap already carries {len(exist)} nodes the morphed source does not reproduce "
                            f"({len(set(adopt.values()))} matched; {len(adopt)} source nodes adopt, "
                            f"{sum(f in self.fmesh for f in tgt)} of {len(tgt)} target faces meshed, {len(inner)} inner)"
                        ),
                        kind="capnodes",
                        unmatched=N.pos(sorted(set(exist) - set(adopt.values()))),
                    )
            new_nodes = pin_nodes0
            fracs = np.arange(1, nl + 1, dtype=np.float64)[None, :, None] / nl
            P_all = PI[:, None, :] + fracs * (TI - PI)[:, None, :] + sol.reshape(len(inner), nl, 3)
            if not adopt:
                ids_in = N.add_many(P_all.reshape(-1, 3)).reshape(len(inner), nl)
            else:
                mask_new = np.ones((len(inner), nl), dtype=bool)
                for k in adopt:
                    mask_new[k, nl - 1] = False
                ids_in = np.empty((len(inner), nl), dtype=np.int64)
                ids_in[mask_new] = N.add_many(P_all[mask_new])
                for k, aid in adopt.items():
                    ids_in[k, nl - 1] = aid
            for k, n in enumerate(inner):
                col[n] = [n] + ids_in[k].tolist()
        else:
            new_nodes = len(N.x)
        # target faces already meshed must be reproduced element for element
        tops = {frozenset(col[n][-1] for n in el) for el in elems}
        for f in tgt:
            if f in self.fmesh and any(frozenset(el) not in tops for el in self.fmesh[f]):
                N.truncate(new_nodes)
                for g in fresh:
                    self.fmesh.pop(g, None)
                    self.fkind.pop(g, None)
                raise _info(
                    RuntimeError("target cap is meshed differently by a neighbour"),
                    kind="capnodes",
                )
        s_all = list(col)
        s_idx = {n: i for i, n in enumerate(s_all)}
        col_mat = np.array([col[n] for n in s_all], dtype=np.int64)
        buf = N._buf

        def _extrude_group(group_elems, nper):
            if not group_elems:
                return np.zeros((0, 2 * nper), dtype=np.int64)
            E_src = np.array([[s_idx[n] for n in el] for el in group_elems], dtype=np.int64)
            C0 = col_mat[E_src, 0]
            C1 = col_mat[E_src, 1]
            P0 = buf[C0]
            c0 = P0.mean(axis=1, keepdims=True)
            w = buf[C1].mean(axis=1) - c0[:, 0, :]
            nrm = np.cross(P0 - c0, np.roll(P0, -1, axis=1) - c0).sum(axis=1)
            flip_mask = np.einsum("ij,ij->i", nrm, w) < 0
            if flip_mask.any():
                E_src[flip_mask] = E_src[flip_mask, ::-1]
            cols = col_mat[E_src]
            bot = cols[:, :, :-1].transpose(0, 2, 1)
            top = cols[:, :, 1:].transpose(0, 2, 1)
            return np.concatenate([bot, top], axis=2).reshape(-1, 2 * nper)

        quads = [el for el in elems if len(el) == 4]
        tris = [el for el in elems if len(el) == 3]
        hexes = _extrude_group(quads, 4)
        wedges = _extrude_group(tris, 3)
        worst, ar_max, where, where_sj = 1.0, 1.0, "", ""
        pt_sj = pt_ar = short_ar = None
        for name, etype, conn in (("hex", "hex8", hexes), ("wedge", "wedge6", wedges)):
            if len(conn):
                conn_arr = conn.astype(np.int32, copy=False)
                mq = self._quality_fn(N.x, conn_arr, etype) if self._quality_fn is not None else None
                if mq is not None:
                    sj_ = np.asarray(mq["sj"], dtype=np.float64)
                    ar = np.asarray(mq["ar"], dtype=np.float64)
                else:
                    P = N._buf[conn_arr.astype(np.int64)]
                    sj_ = scaled_jacobian(name, P)
                    e = np.asarray(_EDGES[name])
                    Ls = np.linalg.norm(P[:, e[:, 0]] - P[:, e[:, 1]], axis=2)
                    ar = Ls.max(1) / np.maximum(Ls.min(1), 1e-30)
                if float(sj_.min()) < worst:
                    worst = float(sj_.min())
                    k_ = int(np.argmin(sj_))
                    Pk = N._buf[conn_arr[k_]]
                    pt_sj = Pk.mean(0)
                    where_sj = (
                        f" at {','.join(f'{x:.3f}' for x in pt_sj)}; {int((sj_ <= min_sj).sum())} of {len(sj_)} elements,"
                        f" source {'top' if src_top else 'bottom'} {len(src)} face(s), target {len(tgt)}"
                    )
                if float(ar.max()) > ar_max:
                    ar_max = float(ar.max())
                    k = int(np.argmax(ar))
                    Pk = N._buf[conn_arr[k]]
                    pt_ar = Pk.mean(0)
                    e = np.asarray(_EDGES[name])
                    Lsk = np.linalg.norm(Pk[e[:, 0]] - Pk[e[:, 1]], axis=1)
                    short_ar = float(Lsk.min())
                    where = f"; edges {Lsk.min() * 1e3:.2f}..{Lsk.max() * 1e3:.1f} mm at " + ",".join(
                        f"{x:.3f}" for x in pt_ar
                    )
        why = ""
        if worst <= min_sj:
            why = f"swept elements distorted, inverted or collapsed (scaled Jacobian {worst:.2f}{where_sj})"
        elif ar_max > self.opts.max_aspect_ratio:
            why = f"swept elements too stretched (aspect ratio {ar_max:.3g}{where})"
        if why:
            if not any(f in self.fmesh for f in tgt):
                N.truncate(new_nodes)
            for f in fresh:  # the cap meshes made for this attempt go (a neighbour, or the retry, makes its own)
                self.fmesh.pop(f, None)
                self.fkind.pop(f, None)
            raise _info(
                RuntimeError(why),
                kind="quality",
                point=pt_sj if worst <= min_sj else pt_ar,
                own=False,
                short=short_ar if worst > min_sj else None,
            )
        # the target's mesh: the morphed source
        todo = [f for f in tgt if f not in self.fmesh]
        if todo:
            tel = [tuple(col[n][-1] for n in el) for el in elems]
            if len(tgt) == 1:
                self.fmesh[todo[0]] = tel
                self.fkind[todo[0]] = "morphed"
            else:
                polys = {f: self._poly(f) for f in todo}
                for f in todo:
                    self.fmesh[f] = []
                    self.fkind[f] = "morphed"
                done_els = {frozenset(e) for f in tgt if f in self.fmesh for e in self.fmesh[f]}
                f_bnds = {}
                ed_owners: dict[tuple[int, int], list[int]] = defaultdict(list)
                for f in todo:
                    ns_f = set()
                    ed_f = set()
                    for lp in vt.loops[vt.vf_face[f]]:
                        for e_, _ in lp:
                            en_ = self.en(e_)
                            ns_f.update(en_)
                            for a_, b_ in zip(en_[:-1], en_[1:]):
                                ek = (min(a_, b_), max(a_, b_))
                                ed_f.add(ek)
                                ed_owners[ek].append(f)
                    f_bnds[f] = (ed_f, ns_f)
                for el in tel:
                    if done_els and frozenset(el) in done_els:
                        continue
                    el_eds = {
                        (
                            min(el[k], el[(k + 1) % len(el)]),
                            max(el[k], el[(k + 1) % len(el)]),
                        )
                        for k in range(len(el))
                    }
                    # An element carrying an outer boundary edge exclusive to one target face belongs to it.
                    excl_f = {ed_owners[ek][0] for ek in el_eds if len(ed_owners.get(ek, ())) == 1}
                    if len(excl_f) == 1:
                        self.fmesh[next(iter(excl_f))].append(el)
                        continue
                    c = N.pos(el).mean(0)
                    placed = False
                    for f, (org, e1, e2, loops) in polys.items():
                        q = np.array([(c - org) @ e1, (c - org) @ e2])
                        if sum(_inside(q, lp) for lp in loops) % 2:
                            self.fmesh[f].append(el)
                            placed = True
                            break
                    if not placed:
                        # Element centroid fell outside chord polygons (e.g. concave curved arc):
                        # assign to the target face sharing the most boundary edges/nodes with el.
                        el_ns = set(el)
                        best_f = max(
                            todo,
                            key=lambda f: (
                                len(el_eds & f_bnds[f][0]),
                                len(el_ns & f_bnds[f][1]),
                            ),
                        )
                        self.fmesh[best_f].append(el)
        return (
            hexes,
            wedges,
            {
                "layers": nl,
                "source": "top" if src_top else "bottom",
                "min_sj": worst,
                "max_ar": ar_max,
                "source_faces": len(src),
                "target_faces": len(tgt),
            },
        )

    def _normal(self, rf):
        """The unit normal of planar real face ``rf`` (the topology's, from the CAD backend)."""
        face = self.vt.topo.faces[rf]
        n = face.normal if face.normal is not None else face.samples()[0]
        n = np.asarray(n, float)
        return n / np.linalg.norm(n)

    def _poly(self, f):
        vt = self.vt
        rf = vt.vf_face[f]
        loops = vt.loops[rf]
        ns = [[n for e, d in loop for n in (self.en(e) if d > 0 else self.en(e)[::-1])[:-1]] for loop in loops]
        org = self.N.x[ns[0][0]]
        nrm = self._normal(rf)
        e1 = np.cross(nrm, [1.0, 0, 0] if abs(nrm[0]) < 0.9 else [0, 1.0, 0])
        e1 /= np.linalg.norm(e1)
        e2 = np.cross(nrm, e1)
        e2 /= np.linalg.norm(e2)
        return (
            org,
            e1,
            e2,
            [np.array([[(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2] for n in l]) for l in ns],
        )

    def _tri_curved_face(self, f, size: float):
        """Triangulate a curved virtual face conformally on its boundary nodes ``self.en(e)``.

        Uses exact cylinder unrolling when the face is cylindrical, otherwise projects onto its
        PCA best-fit plane, triangulates in 2D with gmsh (no recombination), and lifts interior
        nodes back into 3D via harmonic (Laplace) interpolation of the out-of-plane coordinate.
        """
        vt = self.vt
        rf = vt.vf_face[f]
        loops = vt.loops[rf]
        face = vt.topo.faces[rf]
        en_map = {e: self.en(e) for loop in loops for e, _ in loop}
        bn = sorted({n for ns in en_map.values() for n in ns})
        P = self.N.pos(bn)
        if len(bn) < 3:
            raise RuntimeError("curved face mesh: too few boundary nodes")

        # Try exact cylinder unroll for cylindrical faces
        uv: dict[int, tuple[float, float]] | None = None
        lift_fn = None
        if face.surface == "cylinder":
            nn = face.samples()
            if len(nn) >= 2:
                _, svals, vh = np.linalg.svd(nn, full_matrices=False)
                if svals[-1] < 0.15:
                    ax = vh[-1] / np.linalg.norm(vh[-1])
                    u1 = np.cross(ax, [1.0, 0.0, 0.0] if abs(ax[0]) < 0.9 else [0.0, 1.0, 0.0])
                    u1 /= np.linalg.norm(u1)
                    u2 = np.cross(ax, u1)
                    X2 = np.column_stack([P @ u1, P @ u2])
                    A = np.column_stack([2.0 * X2[:, 0], 2.0 * X2[:, 1], np.ones(len(X2))])
                    rhs = X2[:, 0] ** 2 + X2[:, 1] ** 2
                    sol, _, _, _ = np.linalg.lstsq(A, rhs, rcond=None)
                    cx, cy, d_val = float(sol[0]), float(sol[1]), float(sol[2])
                    r2 = d_val + cx * cx + cy * cy
                    if r2 > 1e-12:
                        R = math.sqrt(r2)
                        res = np.abs(np.hypot(X2[:, 0] - cx, X2[:, 1] - cy) - R)
                        if float(res.max()) <= max(2e-3 * R, 5e-4):
                            angs = np.arctan2(X2[:, 1] - cy, X2[:, 0] - cx)
                            s_ang = np.sort(angs)
                            gaps = np.diff(np.append(s_ang, s_ang[0] + 2.0 * math.pi))
                            ig = int(np.argmax(gaps))
                            ang0 = float(s_ang[ig] + 0.5 * gaps[ig])
                            h_vals = P @ ax
                            uv_c = {
                                n: (
                                    R * float((angs[k] - ang0) % (2.0 * math.pi)),
                                    float(h_vals[k]),
                                )
                                for k, n in enumerate(bn)
                            }
                            # Check that no single boundary segment wraps across the branch cut
                            max_du = 0.0
                            for ns in en_map.values():
                                for a, b in zip(ns[:-1], ns[1:]):
                                    max_du = max(max_du, abs(uv_c[b][0] - uv_c[a][0]))
                            if max_du < math.pi * R:
                                uv = uv_c

                                def _cyl_lift(
                                    xy_in,
                                    _cx=cx,
                                    _cy=cy,
                                    _R=R,
                                    _ang0=ang0,
                                    _u1=u1,
                                    _u2=u2,
                                    _ax=ax,
                                ):
                                    th = _ang0 + xy_in[:, 0] / _R
                                    return (
                                        (_cx + _R * np.cos(th))[:, None] * _u1
                                        + (_cy + _R * np.sin(th))[:, None] * _u2
                                        + xy_in[:, 1:2] * _ax
                                    )

                                lift_fn = _cyl_lift

        pca_frame = None
        if uv is None:
            org = P.mean(axis=0)
            _, _, vh = np.linalg.svd(P - org, full_matrices=False)
            e1, e2, nrm = vh[0], vh[1], np.cross(vh[0], vh[1])
            nrm = nrm / np.linalg.norm(nrm)
            uv = {n: (float((self.N.x[n] - org) @ e1), float((self.N.x[n] - org) @ e2)) for n in bn}
            zb = {n: float((self.N.x[n] - org) @ nrm) for n in bn}
            pca_frame = (org, e1, e2, nrm, zb)

        # Build 2D triangulation in gmsh matching boundary nodes node-for-node
        nx = self.N.x
        ekey = {e: _edge_key(nx, ns) for e, ns in en_map.items()}
        elems: list[tuple[int, ...]] = []
        inner_nodes: list[int] = []
        inner_uv: list[tuple[float, float]] = []
        with scratch_model("fb_curved") as gmsh:
            geo = gmsh.model.geo
            pt: dict[int, int] = {}

            def _P(n):
                if n not in pt:
                    pt[n] = geo.addPoint(uv[n][0], uv[n][1], 0.0)
                return pt[n]

            lines: dict[int, list[int]] = {}
            trans: list[tuple[int, int]] = []
            segs: list[tuple[int, list[int]]] = []
            rev: dict[int, bool] = {}
            for e in sorted(ekey, key=ekey.get):
                ns = self.en(e)
                rev[e] = _reversed(nx, ns)
                ns = ns[::-1] if rev[e] else ns
                lines[e] = []
                for a, b in zip(ns[:-1], ns[1:]):
                    lt = geo.addLine(_P(a), _P(b))
                    lines[e].append(lt)
                    trans.append((lt, 2))
                    segs.append((lt, [a, b]))
            cls = []
            polys = []
            for loop in loops:
                tags, poly = [], []
                for e, d in loop:
                    tags += lines[e] if (d > 0) != rev[e] else [-t for t in reversed(lines[e])]
                    ns = self.en(e) if d > 0 else self.en(e)[::-1]
                    poly += [uv[n] for n in ns[:-1]]
                poly = np.asarray(poly, dtype=float)
                area = 0.5 * abs(
                    float(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
                )
                if area < 1e-10:
                    raise RuntimeError("curved face mesh: degenerate zero-area loop")
                if len(set(map(tuple, np.round(poly, 9)))) < len(poly):
                    raise RuntimeError("curved face mesh: pinched 2D boundary loop")
                polys.append(poly)
                cls.append((area, geo.addCurveLoop(tags, reorient=True), poly))
            if _has_crossing(polys):
                raise RuntimeError("curved face mesh: self-intersecting 2D projection")
            cls.sort(key=lambda item: -item[0])
            n_lp = len(cls)
            parent = [-1] * n_lp
            for i in range(1, n_lp):
                mids_i = 0.5 * (cls[i][2] + np.roll(cls[i][2], -1, axis=0))
                for p in range(i - 1, -1, -1):
                    if any(_inside(q, cls[p][2]) % 2 == 1 for q in mids_i):
                        parent[i] = p
                        break
            depth = [0] * n_lp
            for i in range(n_lp):
                if parent[i] >= 0:
                    depth[i] = depth[parent[i]] + 1
            children: dict[int, list[int]] = defaultdict(list)
            for i in range(n_lp):
                if parent[i] >= 0:
                    children[parent[i]].append(i)
            outer_loops = [i for i in range(n_lp) if depth[i] % 2 == 0]
            outer_area = sum(cls[i][0] for i in outer_loops)
            h_max = max(size, 1e-6)
            if outer_area / (h_max * h_max) > 10_000:
                h_max = math.sqrt(outer_area / 10_000.0)
            surfs = [geo.addPlaneSurface([cls[i][1]] + [cls[c][1] for c in children[i]]) for i in outer_loops]
            geo.synchronize()
            for lt, n in trans:
                gmsh.model.mesh.setTransfiniteCurve(lt, n)
            gmsh.option.setNumber("Mesh.MeshSizeMax", h_max)
            gmsh.option.setNumber("Mesh.MeshSizeMin", 0)
            gmsh.option.setNumber("Mesh.Algorithm", self.opts.surface_algorithm)
            gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
            gmsh.option.setNumber("Mesh.Smoothing", 1)
            gmsh.model.mesh.generate(2)
            g2n: dict[int, int] = {}
            for n, ptag in pt.items():
                tg, _, _ = gmsh.model.mesh.getNodes(0, ptag)
                if len(tg):
                    g2n[int(tg[0])] = n
            for s in surfs:
                itags, ixyz, _ = gmsh.model.mesh.getNodes(2, s)
                ixyz_arr = np.asarray(ixyz, dtype=float).reshape(-1, 3)
                if len(itags):
                    if lift_fn is not None:
                        pts3 = lift_fn(ixyz_arr[:, :2])
                    else:
                        org, e1, e2, _nrm, _zb = pca_frame
                        pts3 = org + ixyz_arr[:, :1] * e1 + ixyz_arr[:, 1:2] * e2
                    new_ids = self.N.add_many(pts3).tolist()
                    for t, nid, xy in zip(itags.tolist(), new_ids, ixyz_arr[:, :2].tolist()):
                        g2n[int(t)] = nid
                        inner_nodes.append(nid)
                        inner_uv.append((xy[0], xy[1]))
                etypes, _, enodes = gmsh.model.mesh.getElements(2, s)
                for et, conn in zip(etypes, enodes):
                    if int(et) == 2:
                        for row in np.asarray(conn, dtype=np.int64).reshape(-1, 3):
                            elems.append(tuple(g2n[int(t)] for t in row))
        if not elems:
            raise RuntimeError("curved face mesh: no elements")
        if pca_frame is not None and inner_nodes:
            org, e1, e2, nrm, zb = pca_frame
            ii = {n: k for k, n in enumerate(inner_nodes)}
            b_list = list(bn)
            bi = {n: k for k, n in enumerate(b_list)}
            pairs = set()
            for el in elems:
                for a, b in zip(el, el[1:] + el[:1]):
                    pairs.add((a, b) if a < b else (b, a))
            eii, eib = [], []
            deg = np.zeros(len(inner_nodes))
            for a, b in pairs:
                if a in ii and b in ii:
                    eii.append((ii[a], ii[b]))
                    deg[ii[a]] += 1
                    deg[ii[b]] += 1
                elif a in ii and b in bi:
                    eib.append((ii[a], bi[b]))
                    deg[ii[a]] += 1
                elif b in ii and a in bi:
                    eib.append((ii[b], bi[a]))
                    deg[ii[b]] += 1
            if eib:
                eii_a = np.array(eii, dtype=np.int64).reshape(-1, 2)
                eib_a = np.array(eib, dtype=np.int64).reshape(-1, 2)
                rhs_b = np.array([[zb[n]] for n in b_list], dtype=np.float64)
                z_in = _solve_laplace(len(inner_nodes), eii_a, eib_a, np.maximum(deg, 1.0), rhs_b).ravel()
                for nid, (u_, v_), z_ in zip(inner_nodes, inner_uv, z_in.tolist()):
                    self.N.x[nid] = org + u_ * e1 + v_ * e2 + z_ * nrm
        self.fmesh[f] = elems
        self.fkind[f] = "free"

    def fill_unstructured(self, v: int):
        """Conformally fill a non-sweepable cell ``v`` with hybrid ``pyramid5`` + ``tet4`` elements.

        Reuses every boundary face already meshed by swept or previously filled neighbours verbatim
        (node for node), triangulates remaining unmeshed faces conformally on their seeded virtual
        edges, orients the closed manifold surface outward, and runs gmsh 3D Delaunay on the
        discrete surface shell (which places a pyramid on every boundary quad and tets inside).
        """
        vt, N = self.vt, self.N
        size = float(self.size.get(v, self.opts.element_size))
        vfs = sorted({vt.vface[f] for f in vt.topo.faces_of(v) if vt.vface.get(f) is not None})
        if len(vfs) < 4:
            raise RuntimeError("unstructured fill: too few boundary faces")

        n0 = len(N.x)
        added_ndiv: list[int] = []
        added_enodes: list[int] = []
        added_cnode: list[int] = []
        fresh_faces: list[int] = []
        old_variant = self.cap_variant

        def _rollback():
            for f_ in fresh_faces:
                self.fmesh.pop(f_, None)
                self.fkind.pop(f_, None)
            for e_ in added_enodes:
                self.enodes.pop(e_, None)
            for c_ in added_cnode:
                self.cnode.pop(c_, None)
            for e_ in added_ndiv:
                self.ndiv.pop(e_, None)
            N.truncate(n0)
            self.cap_variant = old_variant

        try:
            # 1. Seed any unseeded virtual edges on this cell's faces and materialize their nodes
            for vf in vfs:
                rf = vt.vf_face[vf]
                for loop in vt.loops[rf]:
                    for e, _ in loop:
                        if e not in self.ndiv:
                            self.ndiv[e] = max(1, math.ceil(vt.ve_len[e] / max(size, 1e-6) - 1e-9))
                            added_ndiv.append(e)
                        for c_ in (vt.ve_a[e], vt.ve_b[e]):
                            if c_ not in self.cnode:
                                self.cn(c_)
                                added_cnode.append(c_)
                        if e not in self.enodes:
                            self.en(e)
                            added_enodes.append(e)

            # 2. Mesh any unmeshed boundary faces conformally (triangles only)
            self.cap_variant = (
                self.opts.surface_algorithm,
                self.opts.recombine_algorithm,
                1.0,
                "tri",
            )
            for vf in vfs:
                if vf in self.fmesh:
                    continue
                rf = vt.vf_face[vf]
                if vt.topo.faces[rf].planar:
                    try:
                        self.free(vf, size)
                    except RuntimeError:
                        self._tri_curved_face(vf, size)
                else:
                    self._tri_curved_face(vf, size)
                fresh_faces.append(vf)
            self.cap_variant = old_variant

            # 3. Collect boundary shell elements and verify closed manifold + consistent outward orientation
            b_elems = [tuple(int(x) for x in el) for vf in vfs for el in self.fmesh[vf]]
            if len(b_elems) < 4:
                raise RuntimeError("unstructured fill: incomplete boundary shell")
            edge_adj: dict[tuple[int, int], list[tuple[int, int, int]]] = defaultdict(list)
            for ei, el in enumerate(b_elems):
                m = len(el)
                for k in range(m):
                    a, b = el[k], el[(k + 1) % m]
                    key = (a, b) if a < b else (b, a)
                    edge_adj[key].append((ei, a, b))
            if any(len(lst) != 2 for lst in edge_adj.values()):
                bad_e = sum(1 for lst in edge_adj.values() if len(lst) != 2)
                raise RuntimeError(f"unstructured fill: non-manifold or open surface shell ({bad_e} bad edges)")

            oriented: list[tuple[int, ...] | None] = [None] * len(b_elems)
            oriented[0] = b_elems[0]
            q_bfs: deque[int] = deque([0])
            while q_bfs:
                cur = q_bfs.popleft()
                cel = oriented[cur]
                m = len(cel)
                for k in range(m):
                    a, b = cel[k], cel[(k + 1) % m]
                    key = (a, b) if a < b else (b, a)
                    for nb, na, nb_ in edge_adj[key]:
                        if nb == cur:
                            continue
                        same_dir = na == a and nb_ == b
                        if oriented[nb] is None:
                            oriented[nb] = b_elems[nb][::-1] if same_dir else b_elems[nb]
                            q_bfs.append(nb)
                        else:
                            # Verify consistency on already-visited neighbour
                            nel = oriented[nb]
                            nm = len(nel)
                            has_rev = any(nel[j] == b and nel[(j + 1) % nm] == a for j in range(nm))
                            if not has_rev:
                                raise RuntimeError("unstructured fill: non-orientable boundary shell")
            if any(x is None for x in oriented):
                raise RuntimeError("unstructured fill: disconnected boundary shell")
            shell = [x for x in oriented if x is not None]

            # Ensure outward orientation via signed enclosed volume
            buf = N._buf
            vol6 = 0.0
            for el in shell:
                p0, p1, p2 = buf[el[0]], buf[el[1]], buf[el[2]]
                vol6 += float(np.dot(p0, np.cross(p1, p2)))
                if len(el) == 4:
                    p3 = buf[el[3]]
                    vol6 += float(np.dot(p0, np.cross(p2, p3)))
            if abs(vol6) < 1e-13:
                raise RuntimeError("unstructured fill: zero enclosed volume")
            if vol6 < 0.0:
                shell = [el[::-1] for el in shell]

            # 4. Generate conformal hybrid pyramid5 + tet4 volume mesh in gmsh
            snodes = sorted({n for el in shell for n in el})
            n2g = {n: i + 1 for i, n in enumerate(snodes)}
            s_tris = [el for el in shell if len(el) == 3]
            s_quads = [el for el in shell if len(el) == 4]

            with scratch_model("fb_tet") as gmsh:
                gmsh.model.addDiscreteEntity(2, 1)
                gmsh.model.mesh.addNodes(
                    2,
                    1,
                    list(range(1, len(snodes) + 1)),
                    N.pos(snodes).ravel().tolist(),
                )
                et_id = 1
                if s_tris:
                    conn_t = [n2g[n] for el in s_tris for n in el]
                    gmsh.model.mesh.addElementsByType(1, 2, list(range(et_id, et_id + len(s_tris))), conn_t)
                    et_id += len(s_tris)
                if s_quads:
                    conn_q = [n2g[n] for el in s_quads for n in el]
                    gmsh.model.mesh.addElementsByType(1, 3, list(range(et_id, et_id + len(s_quads))), conn_q)
                sl = gmsh.model.geo.addSurfaceLoop([1])
                vtag = gmsh.model.geo.addVolume([sl])
                gmsh.model.geo.synchronize()
                gmsh.option.setNumber("Mesh.Algorithm3D", 1)
                gmsh.option.setNumber("Mesh.MeshSizeMax", max(size, 1e-6))
                gmsh.option.setNumber("Mesh.MeshSizeMin", 0)
                gmsh.option.setNumber("Mesh.MeshSizeFromCurvature", 0)
                gmsh.option.setNumber("Mesh.Optimize", 1)
                gmsh.model.mesh.generate(3)

                g2n = {i + 1: n for i, n in enumerate(snodes)}
                itags, ixyz, _ = gmsh.model.mesh.getNodes(3, vtag)
                if len(itags):
                    ixyz_arr = np.asarray(ixyz, dtype=float).reshape(-1, 3)
                    new_ids = N.add_many(ixyz_arr).tolist()
                    for t, nid in zip(itags.tolist(), new_ids):
                        g2n[int(t)] = nid
                etypes, _, enodes = gmsh.model.mesh.getElements(3, vtag)
                pyrs_l: list[list[int]] = []
                tets_l: list[list[int]] = []
                for et, conn in zip(etypes, enodes):
                    et_i = int(et)
                    if et_i == 4:
                        for row in np.asarray(conn, dtype=np.int64).reshape(-1, 4).tolist():
                            tets_l.append([g2n[t] for t in row])
                    elif et_i == 7:
                        for row in np.asarray(conn, dtype=np.int64).reshape(-1, 5).tolist():
                            pyrs_l.append([g2n[t] for t in row])
                    else:
                        raise RuntimeError(f"unstructured fill: unexpected gmsh element type {et_i}")

            pyrs = np.asarray(pyrs_l, dtype=np.int64).reshape(-1, 5)
            tets = np.asarray(tets_l, dtype=np.int64).reshape(-1, 4)
            if not len(pyrs) and not len(tets):
                raise RuntimeError("unstructured fill: gmsh produced no 3D elements")

            # 5. Verify exact boundary face conformity (gmsh must not split or alter any surface face)
            face_cnt: dict[frozenset[int], int] = defaultdict(int)
            for tp_name, conn_arr in (("pyramid", pyrs), ("tet", tets)):
                if len(conn_arr):
                    for fc in _FACES[tp_name]:
                        for row in conn_arr[:, list(fc)].tolist():
                            face_cnt[frozenset(row)] += 1
            skin_set = {k for k, cnt in face_cnt.items() if cnt == 1}
            want_set = {frozenset(el) for el in shell}
            if skin_set != want_set:
                raise RuntimeError(
                    f"unstructured fill: boundary faces altered ({len(skin_set)} skin vs {len(want_set)} input)"
                )

            # 6. Fix element orientation if needed and enforce strictly positive Jacobian + volume match
            buf = N._buf
            worst_sj = 1.0
            ar_max = 1.0
            mvol = 0.0
            if len(tets):
                P_t = buf[tets]
                sj_t = scaled_jacobian("tet", P_t)
                neg = sj_t < 0.0
                if neg.any():
                    tets[neg] = tets[neg][:, [0, 2, 1, 3]]
                    P_t = buf[tets]
                    sj_t = scaled_jacobian("tet", P_t)
                worst_sj = min(worst_sj, float(sj_t.min()))
                et_e = np.asarray(_EDGES["tet"])
                Lt = np.linalg.norm(P_t[:, et_e[:, 0]] - P_t[:, et_e[:, 1]], axis=2)
                ar_max = max(ar_max, float((Lt.max(1) / np.maximum(Lt.min(1), 1e-30)).max()))
                mvol += float(
                    np.abs(
                        np.einsum(
                            "ij,ij->i",
                            P_t[:, 1] - P_t[:, 0],
                            np.cross(P_t[:, 2] - P_t[:, 0], P_t[:, 3] - P_t[:, 0]),
                        )
                    ).sum()
                    / 6.0
                )
            if len(pyrs):
                P_p = buf[pyrs]
                sj_p = scaled_jacobian("pyramid", P_p)
                neg = sj_p < 0.0
                if neg.any():
                    pyrs[neg] = pyrs[neg][:, [0, 3, 2, 1, 4]]
                    P_p = buf[pyrs]
                    sj_p = scaled_jacobian("pyramid", P_p)
                worst_sj = min(worst_sj, float(sj_p.min()))
                ep_e = np.asarray(_EDGES["pyramid"])
                Lp = np.linalg.norm(P_p[:, ep_e[:, 0]] - P_p[:, ep_e[:, 1]], axis=2)
                ar_max = max(ar_max, float((Lp.max(1) / np.maximum(Lp.min(1), 1e-30)).max()))
                v1 = np.einsum(
                    "ij,ij->i",
                    P_p[:, 1] - P_p[:, 0],
                    np.cross(P_p[:, 2] - P_p[:, 0], P_p[:, 4] - P_p[:, 0]),
                )
                v2 = np.einsum(
                    "ij,ij->i",
                    P_p[:, 2] - P_p[:, 0],
                    np.cross(P_p[:, 3] - P_p[:, 0], P_p[:, 4] - P_p[:, 0]),
                )
                mvol += float((np.abs(v1) + np.abs(v2)).sum() / 6.0)
            if worst_sj <= 1e-6:
                raise RuntimeError(f"unstructured fill: inverted or degenerate element (SJ {worst_sj:.4g})")
            cad_vol = float(self.cells[v].volume)
            if cad_vol > 0.0 and abs(mvol - cad_vol) > max(0.25 * cad_vol, 1e-6):
                raise RuntimeError(f"unstructured fill: volume mismatch ({mvol:.6g} vs {cad_vol:.6g})")

            return (
                pyrs,
                tets,
                {
                    "layers": 1,
                    "source": "unstructured",
                    "min_sj": worst_sj,
                    "max_ar": ar_max,
                    "pyramids": int(len(pyrs)),
                    "tets": int(len(tets)),
                },
            )
        except Exception:
            _rollback()
            raise


def _inside(q, poly):
    x, y = poly[:, 0], poly[:, 1]
    x2, y2 = np.roll(x, -1), np.roll(y, -1)
    cond = (y > q[1]) != (y2 > q[1])
    with np.errstate(divide="ignore", invalid="ignore"):
        xi = x + (q[1] - y) * (x2 - x) / (y2 - y)
    return int(np.sum(cond & (q[0] < xi)))


def _dist(a):
    a = np.asarray(a, float)
    if not len(a):
        return {}
    return {
        k: float(np.percentile(a, p))
        for k, p in (
            ("min", 0),
            ("p01", 1),
            ("p10", 10),
            ("p50", 50),
            ("p90", 90),
            ("p99", 99),
            ("max", 100),
        )
    }
