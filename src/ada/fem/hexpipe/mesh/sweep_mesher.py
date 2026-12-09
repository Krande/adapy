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
from collections import defaultdict

import numpy as np

from .gmsh_session import scratch_model
from .quality import _EDGES, scaled_jacobian

DENSE_MAX = 1500  # inner nodes up to which the Laplace system is solved densely
SEED_ROUNDS = 40  # balancing rounds before the cells that keep raising counts are dropped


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
    def __init__(self):
        self.x = [np.zeros(3)]  # ids are 1-based

    def add(self, p):
        self.x.append(np.asarray(p, float))
        return len(self.x) - 1

    def pos(self, ids):
        return np.array([self.x[int(i)] for i in ids]).reshape(-1, 3)


def _even(n):
    return n + (n % 2)


def _solve_laplace(n_int, edges_ii, edges_ib, deg, rhs_b):
    """Inner values of a harmonic field: deg_i x_i - sum_j x_j = sum_b r_b. edges_ii: (m,2) inner index
    pairs; edges_ib: (k,2) (inner index, boundary index); rhs_b: (nb, c) boundary values."""
    c = rhs_b.shape[1]
    b = np.zeros((n_int, c))
    if len(edges_ib):
        np.add.at(b, edges_ib[:, 0], rhs_b[edges_ib[:, 1]])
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


def _q2(P):
    """Worst corner sine of a planar polygon element (signed by its orientation): the in-plane part of the
    scaled Jacobian of the prism swept from it."""
    a = P - np.roll(P, 1, axis=0)
    b = np.roll(P, -1, axis=0) - P
    cr = a[:, 0] * b[:, 1] - a[:, 1] * b[:, 0]
    den = np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-300)
    return float(((1.0 if cr.sum() >= 0 else -1.0) * cr / den).min())


def _cap_repair(elems, X2, fixed, qmin):
    """Repair the elements of a free cap mesh whose worst corner sine is below ``qmin``. (1) their inner nodes
    (and their neighbours') are moved by a pattern search that only ever raises the worst quality of the
    elements on the node; (2) a quad still below is split along the diagonal that gives the better triangles
    when those are better than the quad (a quad with three nodes on a straight boundary has a zero Jacobian
    whatever the inner nodes do). ``X2``: {node: 2D position}, updated in place; ``fixed``: boundary nodes.
    Returns (elements, moved nodes, number of quads split)."""
    inc = defaultdict(list)
    for k, el in enumerate(elems):
        for n in el:
            inc[n].append(k)

    def q(k):
        return _q2(np.array([X2[n] for n in elems[k]]))

    bad = [k for k in range(len(elems)) if q(k) < qmin]
    moved = set()
    if bad:
        todo = {n for k in bad for n in elems[k]}
        todo |= {m for n in list(todo) for k in inc[n] for m in elems[k]}
        todo = sorted(todo - fixed)
        dirs = [np.array([math.cos(a), math.sin(a)]) for a in np.linspace(0, 2 * math.pi, 8, endpoint=False)]
        for _ in range(6):
            any_ = False
            for n in todo:
                q0 = min(q(k) for k in inc[n])
                if q0 >= 2 * qmin:
                    continue
                nb = {m for k in inc[n] for m in elems[k]} - {n}
                h = float(np.mean([np.linalg.norm(X2[m] - X2[n]) for m in nb]))
                best, xb = q0, X2[n]
                x0 = X2[n]
                cands = [np.mean([X2[m] for m in nb], axis=0)]
                for step in (0.3, 0.15, 0.07, 0.03):
                    cands += [x0 + step * h * u for u in dirs]
                for x in cands:
                    X2[n] = x
                    qn = min(q(k) for k in inc[n])
                    if qn > best + 1e-9:
                        best, xb = qn, x
                X2[n] = xb
                if best > q0 + 1e-9:
                    moved.add(n)
                    any_ = True
            if not any_:
                break
    out, nsplit = [], 0
    badset = set(bad)
    for k, el in enumerate(elems):
        if len(el) == 4 and k in badset:
            P = np.array([X2[n] for n in el])
            q0 = _q2(P)
            if q0 < qmin:
                opts = []
                for s in (0, 1):
                    t1, t2 = (s, s + 1, s + 2), (s, s + 2, (s + 3) % 4)
                    opts.append(
                        (min(_q2(P[list(t1)]), _q2(P[list(t2)])), [tuple(el[i] for i in t1), tuple(el[i] for i in t2)])
                    )
                qt, tris = max(opts, key=lambda o: o[0])
                if qt > q0 + 1e-9:
                    out += tris
                    nsplit += 1
                    continue
        out.append(el)
    return out, moved, nsplit


class Mesher:
    """The mesher of one virtual topology ``vt``: ``cells`` {cell: an object with ``id`` and
    ``volume``}, ``tps`` {cell: its TopoPrism}, ``opts`` a :class:`~ada.fem.hexpipe.config.MeshConfig`.
    ``cap_variant`` (None, or (algorithm, recombination, size factor[, "repair" | "tri"])) is the
    cell retry's setting for the free caps meshed next."""

    def __init__(self, vt, cells, tps, opts):
        self.vt, self.cells, self.tps, self.opts = vt, cells, tps, opts
        self.cap_variant = None
        self.last_fresh = 1
        self.cap_repairs = [0, 0]
        self.flat_splits = 0
        self.recombine_fallbacks = 0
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
            nl = _even(max(o.min_layers, math.ceil(tp.prism.extent / lsize - 1e-9)))
            nlmin[v] = nl
            s = min(o.element_size, ar * tp.prism.extent / nl)
            self.size[v] = s
            for f in tp.bottom + tp.top:
                for loop in vt.loops[vt.vf_face[f]]:
                    for e, _ in loop:
                        esize[e] = min(esize[e], s)
        base = {}
        for e in range(len(vt.ve_a)):
            n = max(2, _even(math.ceil(vt.ve_len[e] / esize[e] - 1e-9)))
            if vt.ve_curve[e] is not None:
                n = max(n, 8 if vt.ve_a[e] == vt.ve_b[e] else 2)
            base[e] = n

        def total(ch):
            return sum(self.ndiv[e] for e in ch)

        def lift(ch, target):
            ch = list(ch)
            while total(ch) < target:
                e = max(ch, key=lambda e: vt.ve_len[e] / self.ndiv[e])
                self.ndiv[e] += 2
            return True

        # balance the counts (only ever raised, so shared seeds take the finer requirement and it
        # propagates through the sweep / structured chains). A chain that closes on itself with a
        # different count cannot be balanced: the cells still raising after SEED_ROUNDS are dropped.
        self.seed_iterations = 0
        self.seed_dropped = {}
        self.seed_info = {}
        while True:
            self.ndiv = dict(base)
            for it in range(SEED_ROUNDS):
                lifting = set()
                lift_f = defaultdict(set)  # (refine records: the side faces / rails of a cell still raising)
                for v, tp in self.tps.items():
                    tr = max(max(total(r) for r in tp.rails), nlmin[v])
                    for r in tp.rails:
                        if total(r) < tr:
                            lift(r, tr)
                            lifting.add(v)
                            lift_f[v].add(("rail", r))
                    for r1, r2 in tp.rail_pairs:  # (stacked sides: a storey's two rails)
                        m = max(total(r1), total(r2))
                        for x in (r1, r2):
                            if total(x) < m:
                                lift(x, m)
                                lifting.add(v)
                    for f_, ch in tp.sides.items():
                        b, t = [e for e, _ in ch[0]], [e for e, _ in ch[2]]
                        m = max(total(b), total(t))
                        for x in (b, t):
                            if total(x) < m:
                                lift(x, m)
                                lifting.add(v)
                                lift_f[v].add(("side", f_))
                self.seed_iterations += 1
                if not lifting:
                    break
            if not lifting:
                break
            # the smallest first; a quarter of the cells still raising per restart (one by one on small models)
            for v in sorted(lifting, key=lambda v: self.cells[v].volume)[: max(1, len(lifting) // 4)]:
                self.seed_dropped[v] = (
                    "seed counts cannot be balanced (a sweep chain closes on itself with another count)"
                )
                self.seed_info[v] = {"kind": "seed_cycle", "lifting": sorted(lift_f.get(v, ()), key=str)}
                del self.tps[v]
        for v, tp in self.tps.items():
            self.nl[v] = total(tp.rails[0])
        # a single cap edge facing a chain of several edges across a side face takes the chain's vertices as
        # seed breakpoints (slid onto it), so the side face's columns stay close to the sweep direction
        self.eparam = {}
        for v, tp in self.tps.items():
            for ch in tp.sides.values():
                for single, multi in ((ch[0], ch[2]), (ch[2], ch[0])):
                    if len(single) != 1 or len(multi) < 2:
                        continue
                    e = single[0][0]
                    if (
                        e in self.eparam
                        or vt.ve_curve[e] is not None
                        or any(vt.ve_curve[x] is not None for x, _ in multi)
                    ):
                        continue
                    a, b = vt.rep[vt.ve_a[e]], vt.rep[vt.ve_b[e]]
                    u = b - a
                    L2 = float(u @ u)
                    pieces = []
                    for x, _ in multi:
                        t0_, t1_ = sorted(
                            (float((vt.rep[vt.ve_a[x]] - a) @ u) / L2, float((vt.rep[vt.ve_b[x]] - a) @ u) / L2)
                        )
                        pieces.append((t0_, t1_, self.ndiv[x]))
                    pieces.sort()
                    if sum(p[2] for p in pieces) != self.ndiv[e] or any(p[1] - p[0] <= 1e-6 for p in pieces):
                        continue
                    ts = [
                        np.linspace(
                            max(p[0], 0.0) if i else 0.0, min(p[1], 1.0) if i < len(pieces) - 1 else 1.0, p[2] + 1
                        )
                        for i, p in enumerate(pieces)
                    ]
                    t = np.concatenate([ts[0]] + [x[1:] for x in ts[1:]])
                    if np.all(np.diff(t) > 1e-9):
                        self.eparam[e] = t

    # -- nodes
    def cn(self, c):
        if c not in self.cnode:
            self.cnode[c] = self.N.add(self.vt.rep[c])
        return self.cnode[c]

    def en(self, e):
        """Node ids along virtual edge e, from a to b."""
        if e not in self.enodes:
            n = self.ndiv[e]
            if e in self.eparam:
                a, b = self.vt.rep[self.vt.ve_a[e]], self.vt.rep[self.vt.ve_b[e]]
                pts = a + self.eparam[e][:, None] * (b - a)
            elif self.vt.ve_curve[e] is None:  # (straight: sampled from its canonically first end, so the
                # node coordinates do not depend on which cell made the edge)
                a, b = self.vt.rep[self.vt.ve_a[e]], self.vt.rep[self.vt.ve_b[e]]
                t = np.linspace(0, 1, n + 1)[:, None]
                rv = tuple(np.round(b, 7).tolist()) < tuple(np.round(a, 7).tolist())
                pts = (b + t * (a - b))[::-1] if rv else a + t * (b - a)
            else:
                pts = self.vt.points(e, n)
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
        Tr, L = T[::-1], R2[::-1]  # top nodes above the bottom ones; left column upwards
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
        u = np.linspace(0, 1, m + 1)
        w = np.linspace(0, 1, n + 1)
        for i in range(1, m):
            for k in range(1, n):
                p = (
                    (1 - w[k]) * PB[i]
                    + w[k] * PT[i]
                    + (1 - u[i]) * PL[k]
                    + u[i] * PR[k]
                    - (
                        (1 - u[i]) * (1 - w[k]) * PB[0]
                        + u[i] * (1 - w[k]) * PB[-1]
                        + (1 - u[i]) * w[k] * PT[0]
                        + u[i] * w[k] * PT[-1]
                    )
                )
                G[i, k] = self.N.add(p)
        self.fgrid[f] = G
        self.fmesh[f] = [
            (int(G[i, k]), int(G[i + 1, k]), int(G[i + 1, k + 1]), int(G[i, k + 1])) for i in range(m) for k in range(n)
        ]
        self.fkind[f] = "structured"
        return G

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
        ekey = {e: _edge_key(self.N.x, self.en(e)) for loop in loops for e, _ in loop}
        loops = [_rotate(_ccw(loop, self.N.x, self.en, e1, e2), ekey) for loop in loops]
        bn = sorted({n for loop in loops for e, _ in loop for n in self.en(e)})
        org = self.N.x[min(bn, key=lambda n: _ck(self.N.x[n]))]
        uv = {n: ((self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2) for n in bn}
        elems = []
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
                ns = self.en(e)
                rev[e] = _reversed(self.N.x, ns)
                ns = ns[::-1] if rev[e] else ns
                if vt.ve_curve[e] is None and e not in self.eparam:
                    lt = geo.addLine(P(ns[0]), P(ns[-1]))
                    lines[e] = [lt]
                    trans.append((lt, len(ns)))
                    segs.append((lt, ns))
                elif vt.ve_curve[e] is None:  # straight with seed breakpoints: one line per pair of intervals
                    lines[e] = []
                    for i in range(0, len(ns) - 1, 2):
                        lt = geo.addLine(P(ns[i]), P(ns[i + 2]))
                        lines[e].append(lt)
                        trans.append((lt, 3))
                        segs.append((lt, ns[i : i + 3]))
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
            for loop in loops:
                tags, poly = [], []
                for e, d in loop:
                    tags += lines[e] if (d > 0) != rev[e] else [-t for t in reversed(lines[e])]
                    ns = self.en(e) if d > 0 else self.en(e)[::-1]
                    poly += [uv[n] for n in ns[:-1]]
                poly = np.array(poly)
                area = 0.5 * abs(np.sum(poly[:, 0] * np.roll(poly[:, 1], -1) - np.roll(poly[:, 0], -1) * poly[:, 1]))
                cls.append((area, geo.addCurveLoop(tags, reorient=True)))
            cls.sort(reverse=True)
            s = geo.addPlaneSurface([c for _, c in cls])
            geo.synchronize()
            for lt, n in trans:
                gmsh.model.mesh.setTransfiniteCurve(lt, n)
            var_ = self.cap_variant or (self.opts.surface_algorithm, self.opts.recombine_algorithm, 1.0)
            if not (
                len(var_) > 3 and var_[3] == "tri"
            ):  # ("tri": the last resort of the cell retry, a triangle cap = a wedge cell)
                gmsh.model.mesh.setRecombine(2, s)
            gmsh.option.setNumber("Mesh.MeshSizeMax", size * var_[2])
            gmsh.option.setNumber("Mesh.MeshSizeMin", 0)
            gmsh.option.setNumber("Mesh.Algorithm", var_[0])
            gmsh.option.setNumber("Mesh.RecombinationAlgorithm", var_[1])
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
            itags, ixyz, _ = gmsh.model.mesh.getNodes(2, s)
            for t, x in zip(itags.tolist(), np.asarray(ixyz).reshape(-1, 3)):
                g2n[int(t)] = self.N.add(org + x[0] * e1 + x[1] * e2)
            etypes, _, enodes = gmsh.model.mesh.getElements(2, s)
            for et, conn in zip(etypes, enodes):
                nper = {3: 4, 2: 3}.get(int(et))
                if nper:
                    for row in np.asarray(conn, dtype=np.int64).reshape(-1, nper):
                        elems.append(tuple(g2n[int(t)] for t in row))
        if not elems:
            raise RuntimeError("free cap mesh: no elements")
        if len(var_) > 3 and var_[3] == "repair":
            # retry of a cell refused at the quality gate: the cap's bad quads are repaired in the plane (inner nodes
            # only; the boundary nodes are the neighbours'), what cannot be repaired is split into two triangles
            X2 = {n: np.array([(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2]) for el in elems for n in el}
            elems, moved, nsplit = _cap_repair(elems, X2, set(bn), self.opts.cap_repair_q)
            for n in moved:
                self.N.x[n] = org + X2[n][0] * e1 + X2[n][1] * e2
            self.cap_repairs[0] += len(moved)
            self.cap_repairs[1] += nsplit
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
    def sweep(self, v, flip=False):
        vt, tp, N = self.vt, self.tps[v], self.N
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
        fresh = []
        self.last_fresh = sum(f not in self.fmesh for f in src)
        for f in src:
            if f not in self.fmesh:
                try:
                    self.free(f, self.size[v])
                except Exception:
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
            for k_, el in enumerate(elems):
                P = N.pos(el)
                a, b = P - np.roll(P, 1, axis=0), np.roll(P, -1, axis=0) - P
                cr = np.cross(a, b)
                sg = cr @ cr.sum(0)
                q_ = float(
                    (
                        np.sign(sg)
                        * np.linalg.norm(cr, axis=1)
                        / np.maximum(np.linalg.norm(a, axis=1) * np.linalg.norm(b, axis=1), 1e-300)
                    ).min()
                )
                if q_ < qs:
                    qs, kq = q_, k_
            if qs <= self.opts.min_scaled_jacobian:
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
                own = (el[kc - 1], el[kc]) in eset and (el[kc], el[(kc + 1) % len(el)]) in eset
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
        snodes = sorted({n for el in elems for n in el})
        inner = [n for n in snodes if n not in col]
        # target plane, base map along d
        pr = tp.prism
        tfaces = pr.bottom if src_top else pr.top
        planes = [pr.planes[f] for f in tfaces]
        nt, ct = planes[int(np.argmax([vt.topo.face_area(f) for f in tfaces]))]
        if any(abs(abs(n @ nt) - 1) > 1e-6 or abs(abs(c) - abs(ct)) > max(vt.tol, 1e-9) for n, c in planes):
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
            sol = _solve_laplace(len(inner), eii, eib, np.maximum(deg, 1), res)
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
                wtol = self.opts.weld_rel * h
                for k, p in enumerate(top_pos):
                    dd = np.linalg.norm(EX - p, axis=1)
                    j = int(np.argmin(dd))
                    if dd[j] <= wtol:
                        adopt[k] = exist[j]
                if len(set(adopt.values())) != len(exist) or len(adopt) != len(exist):
                    raise _info(
                        RuntimeError(
                            f"target cap already carries {len(exist)} nodes the morphed source does not reproduce "
                            f"({len(set(adopt.values()))} matched; {len(adopt)} source nodes adopt, "
                            f"{sum(f in self.fmesh for f in tgt)} of {len(tgt)} target faces meshed, {len(inner)} inner)"
                        ),
                        kind="capnodes",
                        unmatched=N.pos(sorted(set(exist) - set(adopt.values()))),
                    )
            new_nodes = len(N.x)
            for k, n in enumerate(inner):
                c = [n]
                for layer in range(1, nl + 1):
                    if layer == nl and k in adopt:
                        c.append(adopt[k])
                    else:
                        p = PI[k] + (layer / nl) * (TI[k] - PI[k]) + sol[k, 3 * (layer - 1) : 3 * layer]
                        c.append(N.add(p))
                col[n] = c
        else:
            new_nodes = len(N.x)
        # target faces already meshed must be reproduced element for element
        tops = {frozenset(col[n][-1] for n in el) for el in elems}
        for f in tgt:
            if f in self.fmesh and any(frozenset(el) not in tops for el in self.fmesh[f]):
                del N.x[new_nodes:]
                raise _info(RuntimeError("target cap is meshed differently by a neighbour"), kind="capnodes")
        hexes, wedges = [], []
        for el in elems:
            P = N.pos(el)
            w = N.pos([col[n][1] for n in el]).mean(0) - P.mean(0)
            c0 = P.mean(0)
            nrm = np.cross(P - c0, np.roll(P, -1, axis=0) - c0).sum(0)  # (area normal: safe for a concave quad)
            if nrm @ w < 0:
                el = el[::-1]
            cs = [col[n] for n in el]
            for k in range(nl):
                (hexes if len(el) == 4 else wedges).append([c[k] for c in cs] + [c[k + 1] for c in cs])
        worst, ar_max, where, where_sj = 1.0, 1.0, "", ""
        pt_sj = pt_ar = short_ar = None
        for name, conn in (("hex", hexes), ("wedge", wedges)):
            if conn:
                P = np.array([[N.x[t] for t in el] for el in conn])
                sj_ = scaled_jacobian(name, P)
                if float(sj_.min()) < worst:
                    worst = float(sj_.min())
                    k_ = int(np.argmin(sj_))
                    pt_sj = P[k_].mean(0)
                    where_sj = (
                        f" at {','.join(f'{x:.3f}' for x in P[k_].mean(0))}; {int((sj_ <= self.opts.min_scaled_jacobian).sum())} of {len(sj_)} elements,"
                        f" source {'top' if src_top else 'bottom'} {len(src)} face(s), target {len(tgt)}"
                    )
                e = np.asarray(_EDGES[name])
                Ls = np.linalg.norm(P[:, e[:, 0]] - P[:, e[:, 1]], axis=2)
                ar = Ls.max(1) / np.maximum(Ls.min(1), 1e-30)
                if ar.max() > ar_max:
                    ar_max = float(ar.max())
                    k = int(np.argmax(ar))
                    pt_ar = P[k].mean(0)
                    short_ar = float(Ls[k].min())
                    where = f"; edges {Ls[k].min() * 1e3:.2f}..{Ls[k].max() * 1e3:.1f} mm at " + ",".join(
                        f"{x:.3f}" for x in P[k].mean(0)
                    )
        why = ""
        if worst <= self.opts.min_scaled_jacobian:
            why = f"swept elements distorted, inverted or collapsed (scaled Jacobian {worst:.2f}{where_sj})"
        elif ar_max > self.opts.max_aspect_ratio:
            why = f"swept elements too stretched (aspect ratio {ar_max:.3g}{where})"
        if why:
            if not any(f in self.fmesh for f in tgt):
                del N.x[new_nodes:]
            for f in fresh:  # the cap meshes made for this attempt go (a neighbour, or the retry, makes its own)
                self.fmesh.pop(f, None)
                self.fkind.pop(f, None)
            raise _info(
                RuntimeError(why),
                kind="quality",
                point=pt_sj if worst <= self.opts.min_scaled_jacobian else pt_ar,
                own=False,
                short=short_ar if worst > self.opts.min_scaled_jacobian else None,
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
                for el in tel:
                    c = N.pos(el).mean(0)
                    for f, (org, e1, e2, loops) in polys.items():
                        q = np.array([(c - org) @ e1, (c - org) @ e2])
                        if sum(_inside(q, lp) for lp in loops) % 2:
                            self.fmesh[f].append(el)
                            break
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
        return org, e1, e2, [np.array([[(self.N.x[n] - org) @ e1, (self.N.x[n] - org) @ e2] for n in l]) for l in ns]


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
        for k, p in (("min", 0), ("p01", 1), ("p10", 10), ("p50", 50), ("p90", 90), ("p99", 99), ("max", 100))
    }
