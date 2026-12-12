"""The interface check: strict face matching between bodies.

Two planar faces of different bodies *touch* when they are coplanar (the same unit normal, sign
fixed, and offset within ``tol``), their boxes overlap in an area, and a point inside one (off its
rim) lies inside the other. Every touching face must have a partner on the other body with the same
vertex set (within ``match_tol``): then the contact is conformal. Inside points and the inside test
come from the faces' tessellations (pure numpy on the kernel's triangles).
"""

from __future__ import annotations

from collections import defaultdict

import numpy as np

from ..geom.facade import Kernel

RIM = 2e-5  # a sample this close to its face's rim is no evidence of overlap
SAMPLES = 16  # inside samples per face


def _mesh(kernel: Kernel, face):
    try:
        m = kernel.backend.tessellate(face)
    except Exception:  # noqa: BLE001 - degenerate/zero-bbox face cannot be tessellated
        return np.zeros((0, 3), float), np.zeros((0, 3), np.int64)
    P = np.asarray(m.positions, float).reshape(-1, 3)
    idx = getattr(m, "indices", None)
    T = np.asarray(idx if idx is not None else m.faces, np.int64).reshape(-1, 3)
    return P, T


class _Face:
    def __init__(self, kernel: Kernel, body: str, face, tol: float):
        bk = kernel.backend
        self.body, self.face = body, face
        self.P, self.T = _mesh(kernel, face)
        n = None
        pl = bk.face_plane(face)
        if pl is not None:
            n = np.asarray([float(x) for x in pl[1]], float)
        elif len(self.T):
            c = np.cross(self.P[self.T[:, 1]] - self.P[self.T[:, 0]], self.P[self.T[:, 2]] - self.P[self.T[:, 0]])
            n = c[int(np.argmax(np.linalg.norm(c, axis=1)))]
        n = n / np.linalg.norm(n)
        if n[np.argmax(np.abs(n))] < 0:
            n = -n
        self.n = n
        cm = np.asarray([float(x) for x in bk.center_of_mass(face)], float)
        self.key = (tuple(np.round(n, 5)), round(float(cm @ n) / tol))
        self.bb = np.asarray([float(x) for x in bk.bbox(face)], float)
        self.verts = np.asarray(bk.vertex_points(face), float).reshape(-1, 3)
        self.centre = tuple(np.round(cm, 4))
        u = np.cross(n, np.eye(3)[int(np.argmin(np.abs(n)))])
        u /= np.linalg.norm(u)
        self.uv = np.c_[self.P @ u, self.P @ np.cross(n, u)]
        self._u, self._w = u, np.cross(n, u)
        self._samples = None

    def to2d(self, pts):
        return np.c_[pts @ self._u, pts @ self._w]

    def samples(self) -> np.ndarray:
        """Inside points: centroids of the largest triangles, off the rim."""
        if self._samples is None:
            P, T = self.P, self.T
            if not len(T):
                self._samples = np.zeros((0, 3))
                return self._samples
            area = np.linalg.norm(np.cross(P[T[:, 1]] - P[T[:, 0]], P[T[:, 2]] - P[T[:, 0]]), axis=1)
            order = np.argsort(-area, kind="stable")[: 4 * SAMPLES]
            C = P[T[order]].mean(axis=1)
            # the rim: the tessellation's edges used by one triangle
            e = np.sort(np.concatenate([T[:, [0, 1]], T[:, [1, 2]], T[:, [2, 0]]]), axis=1)
            uniq, cnt = np.unique(e, axis=0, return_counts=True)
            rim = uniq[cnt == 1]
            A, B = P[rim[:, 0]], P[rim[:, 1]]
            AB = B - A
            L2 = np.maximum((AB * AB).sum(1), 1e-30)
            t = np.clip(((C[:, None, :] - A[None]) * AB[None]).sum(2) / L2[None], 0, 1)
            d = np.linalg.norm(C[:, None, :] - (A[None] + t[..., None] * AB[None]), axis=2).min(1)
            self._samples = C[d > RIM][:SAMPLES]
        return self._samples

    def contains(self, pts: np.ndarray, eps: float = 1e-9) -> np.ndarray:
        """True where a point (on the face's plane) lies in one of its triangles."""
        if not len(pts) or not len(self.T):
            return np.zeros(len(pts), bool)
        q = self.to2d(pts)
        uv = self.to2d(self.P)
        a, b, c = uv[self.T[:, 0]], uv[self.T[:, 1]], uv[self.T[:, 2]]
        out = np.zeros(len(q), bool)
        for i, p in enumerate(q):
            d1 = (b[:, 0] - a[:, 0]) * (p[1] - a[:, 1]) - (b[:, 1] - a[:, 1]) * (p[0] - a[:, 0])
            d2 = (c[:, 0] - b[:, 0]) * (p[1] - b[:, 1]) - (c[:, 1] - b[:, 1]) * (p[0] - b[:, 0])
            d3 = (a[:, 0] - c[:, 0]) * (p[1] - c[:, 1]) - (a[:, 1] - c[:, 1]) * (p[0] - c[:, 0])
            neg = (d1 < -eps) | (d2 < -eps) | (d3 < -eps)
            pos = (d1 > eps) | (d2 > eps) | (d3 > eps)
            out[i] = bool(np.any(~(neg & pos)))
        return out


def _overlap_area(a, b, tol) -> float:
    ext = np.sort(np.minimum(a[3:], b[3:]) - np.maximum(a[:3], b[:3]))
    return float(ext[1] * ext[2]) if ext[0] > -tol and ext[1] > tol and ext[2] > tol else 0.0


def _only(a, b, t):
    """Rows of ``a`` with no row of ``b`` within ``t``."""
    if len(b) == 0:
        return list(a)
    d = np.linalg.norm(a[:, None, :] - b[None, :, :], axis=2).min(1)
    return [a[i] for i in np.nonzero(d > t)[0]]


def check_interfaces(kernel: Kernel, cells: dict, tol: float, match_tol: float = 5e-5) -> dict:
    """Strict face matching between bodies. ``cells``: ``{body: [cell shapes]}`` or ``{body: cells
    BREP text}``. Returns ``{(a, b): {"matched": n, "mismatched": n, "where": [...], "faces": [...]}}``
    for each pair of bodies that touch (a, b sorted)."""
    bk = kernel.backend
    out: dict = defaultdict(lambda: {"matched": 0, "mismatched": 0, "where": []})
    recs = []
    for s, cs in cells.items():
        shapes = kernel.cells_from_brep(cs) if isinstance(cs, str) else list(cs)
        for c in shapes:
            for f, fi in zip(bk.faces(c), bk.face_infos(c)):
                if fi.kind == "plane" and fi.area > 1e-12:
                    rec = _Face(kernel, s, f, tol)
                    if len(rec.T):
                        recs.append(rec)
    by_plane = defaultdict(list)
    for r in recs:
        by_plane[r.key].append(r)

    def touches(fa: _Face, fb: _Face) -> bool:
        return bool(fb.contains(fa.samples()).any() or fa.contains(fb.samples()).any())

    for group in by_plane.values():
        for r in group:
            others = [g for g in group if g.body != r.body and _overlap_area(r.bb, g.bb, tol) > 0 and touches(r, g)]
            for o in sorted({g.body for g in others}):
                key = tuple(sorted((r.body, o)))
                best = None
                for g in others:
                    if g.body != o:
                        continue
                    oa, ob = _only(r.verts, g.verts, match_tol), _only(g.verts, r.verts, match_tol)
                    if best is None or len(oa) + len(ob) < len(best[0]) + len(best[1]):
                        best = (oa, ob)
                if best is not None and not best[0] and not best[1]:
                    out[key]["matched"] += 1
                    continue
                out[key]["mismatched"] += 1
                if len(out[key]["where"]) < 5:
                    out[key]["where"].append(r.centre)
                if best is not None and len(out[key].setdefault("faces", [])) < 6:
                    out[key]["faces"].append(
                        {
                            "body": r.body,
                            "at": list(r.centre),
                            "only_here": [np.round(v, 4).tolist() for v in best[0][:4]],
                            "only_there": [np.round(v, 4).tolist() for v in best[1][:4]],
                        }
                    )
    return dict(out)


def interface_summary(result: dict) -> dict:
    """Run-level numbers: touching body pairs, pairs with a mismatched face, and those pairs."""
    bad = sorted(k for k, v in result.items() if v["mismatched"])
    return {"interfaces": len(result), "mismatched": len(bad), "mismatched_pairs": [list(k) for k in bad]}
