"""Points on a B-spline surface, and how far points lie off it, without a kernel."""

from __future__ import annotations

import numpy as np

from ada.geom import surfaces as geo_su

#: Where the surface is sampled for the first guess at the nearest point, per knot span.
_SAMPLES_PER_SPAN = 8


class BSplineSurfacePoints:
    def __init__(self, surface: geo_su.BSplineSurfaceWithKnots):
        cp = np.array([[[float(c) for c in list(p)[:3]] for p in row] for row in surface.control_points_list])
        weights = getattr(surface, "weights_data", None)
        w = np.ones(cp.shape[:2]) if not weights else np.asarray(weights, dtype=float)
        self._cp = np.concatenate([cp * w[..., None], w[..., None]], axis=2)
        self._deg = (int(surface.u_degree), int(surface.v_degree))
        self._knots = (
            np.repeat(np.asarray(surface.u_knots, dtype=float), np.asarray(surface.u_multiplicities, dtype=int)),
            np.repeat(np.asarray(surface.v_knots, dtype=float), np.asarray(surface.v_multiplicities, dtype=int)),
        )
        for knots, deg, count in zip(self._knots, self._deg, cp.shape[:2]):
            if len(knots) != count + deg + 1:
                raise ValueError("malformed B-spline surface (degree / knot / control-point-count mismatch)")
        self._lo = np.array([k[d] for k, d in zip(self._knots, self._deg)])
        self._hi = np.array([k[len(k) - d - 1] for k, d in zip(self._knots, self._deg)])
        self._grid = None

    def points(self, uv: np.ndarray) -> np.ndarray:
        uv = np.clip(uv, self._lo, self._hi)
        bu, bv = (_basis(k, d, uv[:, i]) for i, (k, d) in enumerate(zip(self._knots, self._deg)))
        h = np.einsum("ni,nj,ijk->nk", bu, bv, self._cp)
        return h[:, :3] / h[:, 3:]

    def nearest(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """The parameters of the nearest point of the surface to each of ``pts``, and how far it is."""
        if self._grid is None:
            uu, vv = (np.unique(np.concatenate(self._spans(i))) for i in (0, 1))
            uv = np.stack(np.meshgrid(uu, vv, indexing="ij"), axis=-1).reshape(-1, 2)
            self._grid = uv, self.points(uv)
        grid_uv, grid_pts = self._grid
        uv = grid_uv[np.argmin(np.linalg.norm(grid_pts[None] - pts[:, None], axis=2), axis=1)]
        off = np.linalg.norm(self.points(uv) - pts, axis=1)
        h = 1e-6 * (self._hi - self._lo)
        for _ in range(20):
            r = pts - self.points(uv)
            lo, hi = np.maximum(uv - h, self._lo), np.minimum(uv + h, self._hi)
            du, dv = (
                (self.points(_with(uv, hi, i)) - self.points(_with(uv, lo, i))) / (hi - lo)[:, i, None] for i in (0, 1)
            )
            a, b, c = (np.einsum("ni,ni->n", p, q) for p, q in ((du, du), (du, dv), (dv, dv)))
            p, q = np.einsum("ni,ni->n", du, r), np.einsum("ni,ni->n", dv, r)
            det = a * c - b * b
            ok = det > 1e-12 * np.maximum(a * c, 1e-300)
            step = np.zeros_like(uv)
            step[ok] = np.stack([c * p - b * q, a * q - b * p], axis=1)[ok] / det[ok, None]
            new = np.clip(uv + step, self._lo, self._hi)
            new_off = np.linalg.norm(self.points(new) - pts, axis=1)
            better = new_off < off
            if not better.any():
                break
            uv, off = np.where(better[:, None], new, uv), np.where(better, new_off, off)
        return uv, off

    def _spans(self, i: int) -> list[np.ndarray]:
        k = np.unique(np.clip(self._knots[i], self._lo[i], self._hi[i]))
        return [np.linspace(a, b, _SAMPLES_PER_SPAN + 1) for a, b in zip(k, k[1:])]


def _with(uv: np.ndarray, other: np.ndarray, i: int) -> np.ndarray:
    out = uv.copy()
    out[:, i] = other[:, i]
    return out


def _basis(knots: np.ndarray, deg: int, x: np.ndarray) -> np.ndarray:
    """The B-spline basis functions at each of ``x``, as a row."""
    n = len(knots) - deg - 1
    span = np.clip(np.searchsorted(knots, x, side="right") - 1, deg, n - 1)
    b = np.zeros((len(x), len(knots) - 1))
    b[np.arange(len(x)), span] = 1.0
    for d in range(1, deg + 1):
        left, right = knots[d:-1] - knots[: -d - 1], knots[d + 1 :] - knots[1:-d]
        lo = np.divide(x[:, None] - knots[None, : -d - 1], left, out=np.zeros((len(x), len(left))), where=left != 0)
        hi = np.divide(knots[None, d + 1 :] - x[:, None], right, out=np.zeros((len(x), len(right))), where=right != 0)
        b = lo * b[:, :-1] + hi * b[:, 1:]
    return b
