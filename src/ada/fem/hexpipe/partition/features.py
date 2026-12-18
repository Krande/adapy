"""Per-cell features that propose cut planes: cap defects, arc blocks and cusps.

Everything is read through the kernel facade from one cell's shape: faces and edges in the
kernel's order (the order the cell's BREP lists them), edge samples at equal parameter steps, and
the cell's :class:`~ada.fem.hexpipe.classify.topology.CellTopology` for the prism test. A feature
is ``(point, normal, anchor)``: a cut plane and a point on the cell the cut must pass through.
"""

from __future__ import annotations

import math

import numpy as np

from ..classify.prism import analyse, apply, shear_map
from ..classify.topo_sweep import SIDE_TILT_DEG
from ..classify.topology import from_shapes

ARC_SAMPLES = 33  # points per arc for its extreme points
CELL_SAMPLES = 5  # points per edge for the side test of a cut
CUSP_GAP = 0.010  # the cusp cut sits where line and arc are this far apart
CUSP_DEG = 12.0  # line and arc leave a vertex within this angle: a cusp


class CellGeom:
    """The kernel's view of one cell, computed lazily and cached until the cell changes."""

    def __init__(self, kernel, shape):
        self.kernel = kernel
        self.bk = kernel.backend
        self.shape = shape
        self._topo = None
        self._faces = None
        self._samples = None
        self._prism = {}

    # ---- topology and the prism test
    @property
    def topo(self):
        if self._topo is None:
            self._topo = from_shapes(self.kernel, [self.shape], [0])
        return self._topo

    def prism(self, d, many_to_one_cap: int = 0):
        key = (tuple(np.round(np.asarray(d, float), 12)), int(many_to_one_cap))
        if key not in self._prism:
            self._prism[key] = analyse(self.topo, 0, np.asarray(d, float), many_to_one_cap=int(many_to_one_cap))
        return self._prism[key]

    # ---- faces with their edges (kernel order)
    def faces(self) -> list[dict]:
        """Per face: kind, normal (planar), and its edges in the face's own order, each with kind,
        start, end, length, centre/radius (circles) and the topology's edge id."""
        if self._faces is not None:
            return self._faces
        bk, topo = self.bk, self.topo
        out = []
        for k, (f, fi) in enumerate(zip(bk.faces(self.shape), bk.face_infos(self.shape))):
            tf = topo.faces[k]
            edges = []
            for j, ei in enumerate(bk.edge_infos(f)):
                edges.append(
                    {
                        "id": tf.edges[j] if j < len(tf.edges) else None,
                        "kind": ei.kind,
                        "start": np.asarray(ei.start, float),
                        "end": np.asarray(ei.end, float),
                        "mid": np.asarray(ei.mid, float),
                        "length": float(ei.length),
                        "centre": None if ei.centre is None else np.asarray(ei.centre, float),
                        "radius": ei.radius,
                        "face": k,
                        "pos": j,
                    }
                )
            out.append({"index": k, "kind": fi.kind, "normal": fi.normal, "edges": edges, "shape": f})
        self._faces = out
        return out

    def edge_samples(self, face: int, pos: int, n: int) -> np.ndarray:
        return np.asarray(self.bk.edge_samples(self.faces()[face]["shape"], n)[pos], float)

    def samples(self) -> np.ndarray:
        """CELL_SAMPLES points on every edge of the cell, (m, 3)."""
        if self._samples is None:
            S = self.bk.edge_samples(self.shape, CELL_SAMPLES)
            self._samples = np.vstack(S) if len(S) else np.zeros((0, 3))
        return self._samples


def _closed(e) -> bool:
    return bool(np.linalg.norm(e["start"] - e["end"]) <= 1e-12)


def _ends(e) -> list:
    return [e["start"], e["end"]]


def _dedupe(cands, keys: list | None = None) -> list:
    """The candidates without repeated planes; ``keys`` (aligned with ``cands``) is cut down alike."""
    out, seen, kept = [], [], []
    for i, (p0, n, mid) in enumerate(cands):
        nn = n if n[int(np.argmax(np.abs(n)))] > 0 else -n
        key = (nn, float(p0 @ nn))
        if any(abs(key[0] @ k[0]) > 1 - 1e-9 and abs(key[1] - k[1]) < 1e-6 for k in seen):
            continue
        seen.append(key)
        kept.append(i)
        out.append((np.asarray(p0, float), np.asarray(n, float), np.asarray(mid, float)))
    if keys is not None:
        keys[:] = [keys[i] for i in kept]
    return out


def cap_features(cg: CellGeom, pr, d, tol: float, keys: list | None = None, minority: bool = False) -> list:
    """Cut planes from the cell's own sweep defects along ``d``: cap edges whose end vertices have no
    partner on the other cap (best: through most unmatched vertices), then the kink edges of the
    faces that are neither ends nor sides. ``keys``: filled with each plane's tie key (candidates of
    equal score and edge length tie)."""
    d = np.asarray(d, float)
    du = d / max(1e-12, float(np.linalg.norm(d)))
    sin_strict = math.sin(math.radians(1.0))
    sin_tilt = math.sin(math.radians(SIDE_TILT_DEG))
    topo = cg.topo
    faces = cg.faces()
    # Planar side faces with mild bevels (<= SIDE_TILT_DEG) are valid swept sides under topo_sweep.
    # Never slice through their rim edges along d (that creates capless razor-thin triangular wedges).
    tilted_sides: set[int] = set()
    tilted_edges: set[int] = set()
    for fi, fd in enumerate(faces):
        if fd["kind"] == "plane" and fd["normal"] is not None:
            nd = abs(float(np.asarray(fd["normal"], float) @ du))
            if sin_strict < nd <= sin_tilt:
                tilted_sides.add(fi)
                for e in fd["edges"]:
                    if e["id"] is not None:
                        tilted_edges.add(e["id"])
    cands = []
    if pr.bottom and pr.top:
        vb = np.vstack([topo.face_vertices(f) for f in pr.bottom] or [np.zeros((0, 3))])
        vt = np.vstack([topo.face_vertices(f) for f in pr.top] or [np.zeros((0, 3))])
        nb_, cb_ = pr.planes[pr.bottom[0]]
        nt_, ct_ = pr.planes[pr.top[0]]
        m = shear_map(d, nb_, cb_, nt_, ct_)
        mi = np.linalg.inv(m)
        vb2t, vt2b = apply(m, vb), apply(mi, vt)
        tl = max(10 * tol, 1e-5)
        unb = [p for p, q in zip(vb, vb2t) if np.min(np.linalg.norm(vt - q, axis=1)) > tl] if len(vt) else list(vb)
        unt = [p for p, q in zip(vt, vt2b) if np.min(np.linalg.norm(vb - q, axis=1)) > tl] if len(vb) else list(vt)
        un = np.asarray(unb + unt).reshape(-1, 3)
        un_all = (
            np.vstack([np.asarray(unb).reshape(-1, 3), apply(mi, np.asarray(unt).reshape(-1, 3))]) if len(un) else un
        )

        def flat(ids):  # (one plane: the cap's faces differ by imprints only, not by a step)
            n0, c0 = pr.planes[ids[0]]
            return all(abs(float(pr.planes[f][0] @ n0)) > 1 - 1e-9 and abs(pr.planes[f][1] - c0) < 1e-6 for f in ids)

        only = None  # (the cap whose edges propose; None: both)
        if minority and unb and unt and flat(pr.bottom) and flat(pr.top):
            only = set(pr.bottom if len(unb) <= len(unt) else pr.top)
            un = np.asarray(unb if len(unb) <= len(unt) else unt).reshape(-1, 3)
        for f in pr.bottom + pr.top:
            if only is not None and f not in only:
                continue
            for e in faces[f]["edges"]:
                if e["kind"] != "line":
                    continue
                if e["id"] is not None and e["id"] in tilted_edges:
                    continue
                ends = _ends(e)
                v = ends[1] - ends[0]
                n = np.cross(v, d)
                if np.linalg.norm(n) < 1e-9:
                    continue
                n = n / np.linalg.norm(n)
                hit = sum(1 for p in ends if len(un) and bool(np.any(np.linalg.norm(un - p, axis=1) <= tl)))
                if not hit:
                    continue
                score = int(np.sum(np.abs((un_all - ends[0]) @ n) <= tl)) if len(un_all) else 0
                cands.append((score, float(np.linalg.norm(v)), ends[0], n, 0.5 * (ends[0] + ends[1])))
    for f in pr.bad:
        if f in tilted_sides:
            continue
        for e in faces[f]["edges"]:
            if e["kind"] != "line":
                continue
            ends = _ends(e)
            v = ends[1] - ends[0]
            if abs(v @ d) > 1e-3 * np.linalg.norm(v):
                continue  # only kink edges across d
            n = np.cross(v, d)
            if np.linalg.norm(n) < 1e-9:
                continue
            cands.append((-1, float(np.linalg.norm(v)), ends[0], n / np.linalg.norm(n), 0.5 * (ends[0] + ends[1])))
    cands.sort(key=lambda x: (-x[0], -x[1]))
    out, seen, ks = [], [], []
    for sc, ln, p0, n, mid in cands:
        nn = n if n[np.argmax(np.abs(n))] > 0 else -n
        key = (nn, float(p0 @ nn))
        if any(abs(key[0] @ k[0]) > 1 - 1e-9 and abs(key[1] - k[1]) < 1e-6 for k in seen):
            continue
        seen.append(key)
        out.append((p0, n, mid))
        ks.append(("cap", sc, round(ln, 9)))
    if keys is not None:
        keys[:] = ks
    return out


def arc_features(cg: CellGeom, pr, d, keys: list | None = None) -> list:
    """Blocks around the arcs of the caps (rim arcs, cut-outs, scallops): planes containing ``d``
    through each arc's end vertices and its extreme points, normal to (or along) the straight edges
    next to the arc. Ends first. Curves the kernel cannot sample are skipped (counted in ``skipped``).
    ``keys``: filled with each plane's tie key (the planes at one arc's ends tie, as do those at its
    extreme points: their order is only the edge's orientation)."""
    d = np.asarray(d, float)
    faces = cg.faces()
    ends_c, ext_c, ends_k, ext_k = [], [], [], []
    for f in pr.bottom + pr.top:
        es = sorted({e["id"]: e for e in faces[f]["edges"]}.values(), key=lambda e: e["id"])
        for e in es:
            if e["kind"] == "line":
                continue
            ends = [e["start"], e["start"]] if _closed(e) else _ends(e)
            try:
                S = cg.edge_samples(e["face"], e["pos"], ARC_SAMPLES)
            except NotImplementedError:
                continue
            dirs = []
            for v in ends:
                for e2 in es:
                    if (
                        e2["kind"] != "line"
                        or min(np.linalg.norm(e2["start"] - v), np.linalg.norm(e2["end"] - v)) > 1e-6
                    ):
                        continue
                    t = e2["end"] - e2["start"]
                    t = t - (t @ d) * d
                    if np.linalg.norm(t) < 1e-9:
                        continue
                    t = t / np.linalg.norm(t)
                    dirs.append(t)
                    w = np.cross(t, d)
                    ends_c += [(v, t, v), (v, w / np.linalg.norm(w), v)]
                    ends_k += [("arc_end", e["id"])] * 2
            for t in dirs:  # extreme points of the arc along the neighbouring directions
                for a in (t, np.cross(t, d)):
                    for kk in (int(np.argmax(S @ a)), int(np.argmin(S @ a))):
                        if 0 < kk < len(S) - 1:
                            ext_c.append((S[kk], a / np.linalg.norm(a), S[kk]))
                            ext_k.append(("arc_ext", e["id"]))
    ks = ends_k + ext_k
    out = _dedupe(ends_c + ext_c, ks)
    if keys is not None:
        keys[:] = ks
    return out


def _tangents(e):
    """(point, unit tangent into the edge) at both ends of a line or circle edge."""
    a, b = e["start"], e["end"]
    if e["kind"] == "line":
        t = (b - a) / np.linalg.norm(b - a)
        return [(a, t), (b, -t)]
    c = e["centre"]
    ax = np.cross(a - c, e["mid"] - c)
    ax = ax / np.linalg.norm(ax)
    ta, tb = np.cross(ax, a - c), np.cross(ax, b - c)
    return [(a, ta / np.linalg.norm(ta)), (b, -tb / np.linalg.norm(tb))]


def cusp_features(cg: CellGeom, d, gap: float = CUSP_GAP, deg: float = CUSP_DEG) -> list:
    """Cusps on the caps: a straight edge and an arc leaving one vertex in nearly the same direction
    (no quad fits the zero angle between them). A plane normal to the straight edge where the gap
    between line and arc has opened to ``gap`` cuts the tip off. [(point, normal, anchor)]."""
    cmax = np.cos(np.radians(deg))
    d = np.asarray(d, float) / np.linalg.norm(d)
    out, seen = [], []
    for f in cg.faces():
        if f["kind"] != "plane" or f["normal"] is None or abs(float(np.asarray(f["normal"], float) @ d)) < 0.99:
            continue
        at = {}
        for e in f["edges"]:
            if e["kind"] not in ("line", "circle") or _closed(e):
                continue
            if e["kind"] == "circle" and e["centre"] is None:
                continue
            for x, t in _tangents(e):
                at.setdefault(tuple(np.round(x, 5)), []).append((e, x, t))
        for lst in at.values():
            for L in (x for x in lst if x[0]["kind"] == "line"):
                for A in (x for x in lst if x[0]["kind"] == "circle"):
                    if float(L[2] @ A[2]) < cmax:
                        continue
                    k = 1.0 / float(A[0]["radius"])
                    if k <= 1e-9 or gap * k >= 1.0:
                        continue
                    r = 1.0 / k
                    sdist = r * np.sin(np.arccos(1.0 - gap / r))
                    if sdist >= 0.9 * L[0]["length"]:
                        continue  # the straight edge is too short for the cut
                    p0 = L[1] + sdist * L[2]
                    p0 = p0 - ((p0 - L[1]) @ d) * d
                    side = A[2] - (A[2] @ L[2]) * L[2]  # towards the arc
                    m = np.cross(L[2], d)
                    if np.linalg.norm(side) > 1e-9:
                        m = m * (1.0 if m @ side > 0 else -1.0)
                    else:  # exactly tangent: the arc's centre side
                        m = m * (1.0 if m @ (A[0]["centre"] - A[1]) > 0 else -1.0)
                    m = m / np.linalg.norm(m)
                    q = np.round(p0, 4)
                    if any(np.linalg.norm(q - s_) < 1e-3 for s_ in seen):
                        continue
                    seen.append(q)
                    out.append((p0, L[2].copy(), p0 + 0.5 * gap * m))
    return out
