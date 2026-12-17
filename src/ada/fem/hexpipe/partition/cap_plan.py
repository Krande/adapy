"""Plan the cuts of a plate cell whose two caps both carry imprints, in the plane across its sweep
direction.

A cell sweeps when its two caps have the same faces, or when one cap is a single face. The two caps
of a cell are two maps of the same outline: the faces the neighbours imprinted on the bottom, and
those on the top. Any cut along the sweep direction puts its line on both maps, so the cheapest cuts
are the ones that follow lines one map already has. The plan therefore takes one cap (the *base*),
keeps its faces as they are and only decides which of them stay together:

* a base face with a line of the other cap inside it stands alone (it is one face on the base, and
  sweeps onto it);
* base faces without such a line stay together across the edges the other cap has too (their caps
  are equal), or across edges the other cap does not touch at all (the other cap is one face).

The cuts are the base's inner edges between two groups, each exactly as long as the edge: a cut
ends on vertices the cap already has, and no cut leaves the imprint it follows. The plan is made for
both caps as base and the one with fewer pieces is kept.

No kernel here: a cap is a list of faces, a face a list of edges, an edge a polyline ``(k, 2)`` in
the plane (two points for a straight edge, samples for a curve).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

KEY_DIGITS = 5  # edges of the two caps are the same when their ends and middle agree to 10 micron
IN_TOL = 1e-5  # a point this far inside a face's boundary is inside the face
ON_TOL = 1e-5  # a point this close to an edge is on it
MAX_GROUP = 8  # base faces of a piece with equal caps (the sweep test maps this many source faces)
EDGE_SAMPLES = 9  # points along a base edge for the test against the other cap's edges


@dataclass
class CapPlan:
    """``base``: the cap whose faces the pieces follow (``"b"`` or ``"t"``); ``groups``: the base
    faces of each piece; ``cuts``: for every cut edge ``(face, position of the edge in the face)``
    (one of the two faces that share it) and in ``between`` the two pieces it parts; ``length``: the
    cuts' total length."""

    base: str
    groups: list
    cuts: list
    length: float
    between: list = field(default_factory=list)
    dirty: list = field(default_factory=list)  # base faces with the other cap's lines inside
    mixed: int = 0  # base edges the other cap covers in part


def _key(p: np.ndarray):
    a, b = tuple(np.round(p[0], KEY_DIGITS)), tuple(np.round(p[-1], KEY_DIGITS))
    m = p[len(p) // 2] if len(p) > 2 else 0.5 * (p[0] + p[-1])
    return (min(a, b), max(a, b), tuple(np.round(m, KEY_DIGITS)))


def _segments(edges) -> np.ndarray:
    """The straight pieces of the edges, (m, 4): x0, y0, x1, y1."""
    out = [np.c_[p[:-1], p[1:]] for p in edges if len(p) >= 2]
    return np.vstack(out) if out else np.zeros((0, 4))


def _dist(pts: np.ndarray, segs: np.ndarray) -> np.ndarray:
    """The distance of every point to the nearest segment."""
    if not len(segs):
        return np.full(len(pts), np.inf)
    a, b = segs[None, :, :2], segs[None, :, 2:]
    ab = b - a
    ap = pts[:, None, :] - a
    t = np.clip((ap * ab).sum(2) / np.maximum((ab * ab).sum(2), 1e-300), 0.0, 1.0)
    return np.linalg.norm(ap - t[..., None] * ab, axis=2).min(1)


def _inside(pts: np.ndarray, segs: np.ndarray, tol: float) -> np.ndarray:
    """Which points lie inside the face bounded by ``segs`` (outer loop and holes, any order) and
    more than ``tol`` off its boundary."""
    if not len(segs) or not len(pts):
        return np.zeros(len(pts), bool)
    x, y = pts[:, 0][:, None], pts[:, 1][:, None]
    x0, y0, x1, y1 = (segs[:, i][None, :] for i in range(4))
    cr = (y0 > y) != (y1 > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        xc = x0 + (y - y0) * (x1 - x0) / (y1 - y0)
    odd = (np.sum(cr & (xc > x), axis=1) % 2).astype(bool)
    return odd & (_dist(pts, segs) > tol)


def _crosses(seg: np.ndarray, segs: np.ndarray, tol: float) -> bool:
    """Does part of the segment (4,) lie inside the face bounded by ``segs``? The segment is cut
    where it meets the boundary and the middle of every part is tested."""
    p, q = seg[:2], seg[2:]
    r = q - p
    ln = float(np.linalg.norm(r))
    if ln <= tol:
        return False
    a = segs[:, :2]
    s = segs[:, 2:] - a
    den = r[0] * s[:, 1] - r[1] * s[:, 0]
    ts = [0.0, 1.0]
    ok = np.abs(den) > 1e-14 * ln * np.maximum(np.linalg.norm(s, axis=1), 1e-300)
    if ok.any():
        ap = a[ok] - p
        t = (ap[:, 0] * s[ok, 1] - ap[:, 1] * s[ok, 0]) / den[ok]
        w = (ap[:, 0] * r[1] - ap[:, 1] * r[0]) / den[ok]
        pad = tol / np.maximum(np.linalg.norm(s[ok], axis=1), 1e-300)
        ts += [float(x) for x in t[(t > 0) & (t < 1) & (w > -pad) & (w < 1 + pad)]]
    ts = sorted(ts)
    mids = np.array([p + 0.5 * (t0 + t1) * r for t0, t1 in zip(ts[:-1], ts[1:]) if (t1 - t0) * ln > 2 * tol])
    return bool(len(mids)) and bool(_inside(mids, segs, tol).any())


def _resample(p: np.ndarray, n: int) -> np.ndarray:
    """``n`` points at equal steps along the polyline, its two ends left out."""
    seg = np.linalg.norm(np.diff(p, axis=0), axis=1)
    s = np.r_[0.0, np.cumsum(seg)]
    t = np.linspace(0.0, s[-1], n + 2)[1:-1]
    return np.c_[np.interp(t, s, p[:, 0]), np.interp(t, s, p[:, 1])]


def _centre(segs: np.ndarray) -> tuple:
    """The centre of the segments' lines and their total length."""
    ln = np.linalg.norm(segs[:, 2:] - segs[:, :2], axis=1)
    tot = float(ln.sum()) or 1.0
    return (0.5 * (segs[:, 2:] + segs[:, :2]) * ln[:, None]).sum(axis=0) / tot, tot


def _ranks(fsegs: list) -> list:
    """Orders of the faces that a mirrored or turned copy of the cap has too, so the two of a
    mirrored pair of cells are planned alike: the faces far from the cap's centre first, or those
    with a short outline first; the face's number only between faces alike in both."""
    mid = _centre(np.vstack(fsegs))[0]
    far, short = [], []
    for f, segs in enumerate(fsegs):
        c, tot = _centre(segs)
        away = round(float(np.linalg.norm(c - mid)), 4)
        far.append((-away, round(tot, 4), f))
        short.append((round(tot, 4), -away, f))
    return [far, short]


def _inner(faces) -> dict:
    """The cap's inner edges: {key: [(face, position), (face, position)]} of the edges two faces share."""
    at: dict = {}
    for f, es in enumerate(faces):
        for j, p in enumerate(es):
            at.setdefault(_key(p), []).append((f, j))
    return {k: v for k, v in at.items() if len({f for f, _ in v}) >= 2}


def plan_base(base, other, name: str = "b", max_faces: int = 0, max_group: int = MAX_GROUP) -> CapPlan | None:
    """The plan that keeps the faces of cap ``base``. None when a piece would not sweep: a base face
    holding more than ``max_faces`` faces of the other cap (0: no limit). A piece with equal caps
    has ``max_group`` base faces at most, one facing a single face ``max_faces``."""
    base = [[np.asarray(p, float) for p in es] for es in base]
    other = [[np.asarray(p, float) for p in es] for es in other]
    inner = _inner(base)
    o_inner = _inner(other)
    o_edges = [other[v[0][0]][v[0][1]] for v in o_inner.values()]
    o_segs = _segments(o_edges)
    o_each = [_segments([p]) for p in o_edges]
    n = len(base)
    fsegs = [_segments(es) for es in base]
    ranks = _ranks(fsegs)
    dirty = []
    for f in range(n):
        x0, y0 = fsegs[f][:, [0, 2]].min(), fsegs[f][:, [1, 3]].min()
        x1, y1 = fsegs[f][:, [0, 2]].max(), fsegs[f][:, [1, 3]].max()
        hit = 0
        for es in o_each:
            if es[:, [0, 2]].max() < x0 or es[:, [0, 2]].min() > x1 or es[:, [1, 3]].max() < y0:
                continue
            if es[:, [1, 3]].min() > y1:
                continue
            hit += any(_crosses(s, fsegs[f], IN_TOL) for s in es)
        if hit:
            dirty.append(f)
            if max_faces and min(hit + 1, len(other)) > max_faces:  # (an edge adds one face at most)
                return None
    clean = set(range(n)) - set(dirty)
    # how the other cap sees each inner edge of the base: all of it, none of it, or a part
    state = {}
    mixed = 0
    for k, v in inner.items():
        p = base[v[0][0]][v[0][1]]
        if k in o_inner:
            state[k] = "both"
            continue
        on = _dist(_resample(p, EDGE_SAMPLES), o_segs) <= ON_TOL
        state[k] = "both" if on.all() and len(p) == 2 else ("base" if not on.any() else "part")
        mixed += state[k] == "part" and all(f in clean for f, _ in v)

    def chunks(g: list, kind: str, limit: int) -> list:
        """The group in connected parts of ``limit`` faces at most."""
        if limit <= 0 or len(g) <= limit:
            return [g]
        adj: dict = {f: set() for f in g}
        for k, v in inner.items():
            fs = sorted({f for f, _ in v})
            if state[k] == kind and len(fs) == 2 and fs[0] in adj and fs[1] in adj:
                adj[fs[0]].add(fs[1])
                adj[fs[1]].add(fs[0])
        best = None
        for rank in ranks:  # (the order with the fewest parts)
            left, out = set(g), []
            while left:  # (depth first, so what is left of a ring or a chain stays in one part)
                part, stack = [], [min(left, key=rank.__getitem__)]
                while stack and len(part) < limit:
                    x = stack.pop()
                    if x not in left:
                        continue
                    left.discard(x)
                    part.append(x)
                    stack += sorted(adj[x] & left, key=rank.__getitem__, reverse=True)
                out.append(sorted(part))
            if best is None or len(out) < len(best):
                best = out
        return best

    def groups_over(kind: str, nodes: set, limit: int) -> list:
        par = {f: f for f in nodes}

        def find(a):
            while par[a] != a:
                par[a] = par[par[a]]
                a = par[a]
            return a

        for k, v in inner.items():
            fs = sorted({f for f, _ in v})
            if state[k] == kind and all(f in nodes for f in fs):
                for f in fs[1:]:
                    par[find(f)] = find(fs[0])
        out: dict = {}
        for f in sorted(nodes):
            out.setdefault(find(f), []).append(f)
        good, rest = [], []
        for g in out.values():
            gs = set(g)
            # (every edge between two faces of a group must be of the one kind, or the caps differ)
            ok = all(state[k] == kind for k, v in inner.items() if len({f for f, _ in v} & gs) >= 2)
            (good if ok and len(g) > 1 else rest).extend(chunks(g, kind, limit) if ok else [[f] for f in g])
        return good + rest

    groups = []
    single = set()
    for g in groups_over("both", clean, max_group):  # (equal caps)
        if len(g) > 1:
            groups.append(g)
        else:
            single.add(g[0])
    groups += groups_over("base", single, max_faces)  # (the other cap is one face)
    groups += [[f] for f in dirty]
    groups.sort()
    of = {f: i for i, g in enumerate(groups) for f in g}
    cuts, between, length = [], [], 0.0
    for k in sorted(inner):
        v = inner[k]
        if len({of[f] for f, _ in v}) >= 2:
            cuts.append(v[0])
            between.append(tuple(sorted({of[f] for f, _ in v})))
            p = base[v[0][0]][v[0][1]]
            length += float(np.linalg.norm(np.diff(p, axis=0), axis=1).sum())
    return CapPlan(name, groups, cuts, length, between, dirty, mixed)


def conflict(bottom, top) -> bool:
    """Do both caps carry an imprint the other does not have?"""
    kb = set(_inner([[np.asarray(p, float) for p in es] for es in bottom]))
    kt = set(_inner([[np.asarray(p, float) for p in es] for es in top]))
    return bool(kb - kt) and bool(kt - kb)


def plan_cell(bottom, top, max_faces: int = 0, bases: str = "bt", max_group: int = MAX_GROUP) -> CapPlan | None:
    """The better of the two plans of a cell (fewer pieces, then shorter cuts, then the bottom's), or
    None when its caps do not conflict or no plan has more than one piece. ``bases``: the caps a
    plan may follow."""
    if not bases or not conflict(bottom, top):
        return None
    plans = []
    if "b" in bases:
        plans.append(plan_base(bottom, top, "b", max_faces, max_group))
    if "t" in bases:
        plans.append(plan_base(top, bottom, "t", max_faces, max_group))
    plans = [p for p in plans if p is not None and len(p.groups) >= 2]
    if not plans:
        return None
    return min(plans, key=lambda p: (len(p.groups), round(p.length, 6), len(p.cuts), p.base))
