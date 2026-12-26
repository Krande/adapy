"""Points on a B-spline surface, and how far points lie off it, without a kernel."""

from __future__ import annotations

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.inner_edges import surrounds

#: Where the surface is sampled for the first guess at the nearest point, per knot span.
_SAMPLES_PER_SPAN = 8
#: Distances held in memory at a time in that search.
_DISTANCES_AT_ONCE = 1_000_000
#: A step that brings a point no nearer than this ends the search.
_NO_NEARER = 1e-13
#: How far a fitted pcurve may leave the line it stands for, on the surface.
_FIT_TOL = 1e-6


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
        bu, bv = (_basis(k, d, uv[:, i])[0] for i, (k, d) in enumerate(zip(self._knots, self._deg)))
        h = np.einsum("ni,nj,ijk->nk", bu, bv, self._cp, optimize=True)
        return h[:, :3] / h[:, 3:]

    def derivatives(self, uv: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points, and the derivatives there along both parameters."""
        uv = np.clip(uv, self._lo, self._hi)
        (bu, du), (bv, dv) = (_basis(k, d, uv[:, i]) for i, (k, d) in enumerate(zip(self._knots, self._deg)))
        across, along = np.tensordot(bv, self._cp, axes=(1, 1)), np.tensordot(dv, self._cp, axes=(1, 1))
        h, hu, hv = (np.einsum("ni,nik->nk", b, q) for b, q in ((bu, across), (du, across), (bu, along)))
        w, pts = h[:, 3:], h[:, :3] / h[:, 3:]
        return pts, (hu[:, :3] - pts * hu[:, 3:]) / w, (hv[:, :3] - pts * hv[:, 3:]) / w

    def nearest(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """The parameters of the nearest point of the surface to each of ``pts``, and how far it is."""
        if self._grid is None:
            uu, vv = (np.unique(np.concatenate(self._spans(i))) for i in (0, 1))
            uv = np.stack(np.meshgrid(uu, vv, indexing="ij"), axis=-1).reshape(-1, 2)
            self._grid = uv, self.points(uv)
        grid_uv, grid_pts = self._grid
        step = max(1, _DISTANCES_AT_ONCE // len(grid_pts))
        closest = [
            np.argmin(np.linalg.norm(grid_pts[None] - pts[n : n + step, None], axis=2), axis=1)
            for n in range(0, len(pts), step)
        ]
        uv = grid_uv[np.concatenate(closest)] if closest else np.empty((0, 2))
        on, du, dv = self.derivatives(uv)
        off = np.linalg.norm(on - pts, axis=1)
        for _ in range(20):
            r = pts - on
            a, b, c = (np.einsum("ni,ni->n", p, q) for p, q in ((du, du), (du, dv), (dv, dv)))
            p, q = np.einsum("ni,ni->n", du, r), np.einsum("ni,ni->n", dv, r)
            det = a * c - b * b
            ok = det > 1e-12 * np.maximum(a * c, 1e-300)
            step = np.zeros_like(uv)
            step[ok] = np.stack([c * p - b * q, a * q - b * p], axis=1)[ok] / det[ok, None]
            new = np.clip(uv + step, self._lo, self._hi)
            new_on, new_du, new_dv = self.derivatives(new)
            new_off = np.linalg.norm(new_on - pts, axis=1)
            better = new_off < off - _NO_NEARER
            if not better.any():
                break
            uv, on, du, dv = (
                np.where(better[:, None], n, o) for n, o in ((new, uv), (new_on, on), (new_du, du), (new_dv, dv))
            )
            off = np.where(better, new_off, off)
        return uv, off

    def _spans(self, i: int) -> list[np.ndarray]:
        k = np.unique(np.clip(self._knots[i], self._lo[i], self._hi[i]))
        return [np.linspace(a, b, _SAMPLES_PER_SPAN + 1) for a, b in zip(k, k[1:])]


class SplineMap:
    """A B-spline surface laid out flat in its own parameters, as :class:`~ada.geom.inner_edges.SurfaceMap`
    does a plane or a cylinder. The seam of a closed one has two parameters, and gets either."""

    radius = None
    period = None

    def __init__(self, surface: geo_su.BSplineSurfaceWithKnots, same_sense: bool = True):
        self.surface = BSplineSurfacePoints(surface)
        self.sense = 1.0 if same_sense else -1.0

    def flat(self, pts: np.ndarray) -> np.ndarray:
        pts = np.asarray(pts, dtype=float)
        return self.surface.nearest(pts.reshape(-1, 3))[0].reshape(*pts.shape[:-1], 2)

    def off(self, pts: np.ndarray) -> np.ndarray:
        """How far the points lie off the surface."""
        pts = np.asarray(pts, dtype=float)
        return self.surface.nearest(pts.reshape(-1, 3))[1].reshape(pts.shape[:-1])

    def normal(self, p) -> np.ndarray:
        """The face's normal at a point."""
        _, du, dv = self.surface.derivatives(self.flat(np.asarray(p, dtype=float)[None]))
        n = np.cross(du[0], dv[0])
        size = np.linalg.norm(n)
        if size <= 1e-9 * max(np.linalg.norm(du), np.linalg.norm(dv)) ** 2:
            raise ValueError("a B-spline surface with no normal at a corner")
        return self.sense * n / size

    def encloses(self, segments: np.ndarray, p) -> bool:
        """Whether loops, as ``(n, 2, 3)`` segments, enclose a point of the surface."""
        return bool(self.encloses_each(segments, np.asarray(p, dtype=float)[None])[0])

    def encloses_each(self, segments: np.ndarray, pts: np.ndarray) -> np.ndarray:
        flat = self.flat(segments)
        return np.array([surrounds(flat - at) for at in self.flat(pts)], dtype=bool)

    def area(self, segments: np.ndarray) -> float:
        """The area a loop encloses in the parameters, negative where it is a hole."""
        a, b = np.moveaxis(self.flat(segments), 1, 0)
        origin = a[0]
        a, b = a - origin, b - origin
        return self.sense * 0.5 * float(np.sum(a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]))

    def pcurve(self, points_at, t_lo: float, t_hi: float) -> geo_cu.Pcurve2dBSpline | None:
        """The curve ``points_at`` (of ``0..1``) in the surface's parameters, over ``t_lo..t_hi``.

        A straight one where that is exact, else a cubic through ever more points of it until it
        leaves the curve by no more than 1e-6 on the surface. None if it never gets there.
        """
        check = np.linspace(0.0, 1.0, 129)
        uv = self.flat(points_at(check))
        on = self.surface.points(uv)
        for n in (2, 5, 9, 17, 33, 65):
            deg = 1 if n == 2 else 3
            s = np.linspace(0.0, 1.0, n)
            inner = [] if deg == 1 else [float(s[j + 1 : j + 1 + deg].mean()) for j in range(n - deg - 1)]
            knots = np.array([0.0] * (deg + 1) + inner + [1.0] * (deg + 1))
            poles = np.linalg.solve(_basis(knots, deg, s)[0], uv[:: 128 // (n - 1)])
            fit = float(np.linalg.norm(self.surface.points(_basis(knots, deg, check)[0] @ poles) - on, axis=1).max())
            if fit <= _FIT_TOL:
                values = [0.0, *inner, 1.0]
                return geo_cu.Pcurve2dBSpline(
                    degree=deg,
                    control_points_2d=[(float(a), float(b)) for a, b in poles],
                    knots=[t_lo + k * (t_hi - t_lo) for k in values],
                    knot_multiplicities=[deg + 1, *[1] * len(inner), deg + 1],
                    fit_tolerance=fit,
                )
        return None


def _basis(knots: np.ndarray, deg: int, x: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The B-spline basis functions at each of ``x``, as a row, and their derivatives."""
    n = len(knots) - deg - 1
    span = np.clip(np.searchsorted(knots, x, side="right") - 1, deg, n - 1)
    b = np.zeros((len(x), len(knots) - 1))
    b[np.arange(len(x)), span] = 1.0
    slope = np.zeros((len(x), n))
    for d in range(1, deg + 1):
        width = knots[d:-1] - knots[: -d - 1], knots[d + 1 :] - knots[1:-d]
        left, right = (np.divide(1.0, w, out=np.zeros(len(w)), where=w != 0) for w in width)
        if d == deg:
            slope = deg * (b[:, :-1] * left - b[:, 1:] * right)
        b = (x[:, None] - knots[None, : -d - 1]) * left * b[:, :-1] + (knots[None, d + 1 :] - x[:, None]) * right * b[
            :, 1:
        ]
    return b, slope
