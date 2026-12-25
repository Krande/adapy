"""The part of a curve an edge runs: points on it, and where points lie along it."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ada.geom import curves as geo_cu

#: Where a B-spline is sampled for the first guess at a point's place on it, per control point.
_SAMPLES_PER_POLE = 8


@dataclass(slots=True)
class TrimmedCurve:
    """``curve`` from ``start`` to ``end``, which are at its parameters ``t0`` and ``t1``.

    Places on it are given as ``along``: 0 at the start and 1 at the end, linear in the parameter
    and whichever way the parameter runs. A line needs no parameters.
    """

    curve: object
    start: np.ndarray
    end: np.ndarray
    t0: float | None = None
    t1: float | None = None

    @classmethod
    def of(cls, curve, start, end, t0=None, t1=None) -> TrimmedCurve | None:
        """None for a curve this knows nothing of, or one without the parameters it needs."""
        curve = curve.curve_3d if isinstance(curve, geo_cu.SurfaceCurve) else curve
        if not isinstance(curve, geo_cu.Line):
            if not isinstance(curve, (geo_cu.Circle, geo_cu.Ellipse, geo_cu.BSplineCurveWithKnots)):
                return None
            if t0 is None or t1 is None or t0 == t1:
                return None
        ends = (np.array([float(c) for c in p], dtype=float) for p in (start, end))
        return cls(curve, *ends, t0, t1)

    def points(self, along) -> np.ndarray:
        along = np.asarray(along, dtype=float)
        if isinstance(self.curve, geo_cu.Line):
            return self.start + along[:, None] * (self.end - self.start)
        t = self.t0 + along * (self.t1 - self.t0)
        if isinstance(self.curve, geo_cu.BSplineCurveWithKnots):
            return self.curve.points_at(t)
        c, x, y, a, b = self._conic()
        return c + a * np.cos(t)[:, None] * x + b * np.sin(t)[:, None] * y

    def locate(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """How far along each point lies, and how far off the curve. Outside 0..1 is past an end."""
        if isinstance(self.curve, geo_cu.Line):
            d = self.end - self.start
            along = (pts - self.start) @ d / float(d @ d)
        elif isinstance(self.curve, geo_cu.BSplineCurveWithKnots):
            along = self._nearest_on_spline(pts)
        else:
            c, x, y, a, b = self._conic()
            lo = min(self.t0, self.t1)
            t = lo + np.mod(np.arctan2((pts - c) @ y / b, (pts - c) @ x / a) - lo, 2 * np.pi)
            along = (t - self.t0) / (self.t1 - self.t0)
        return along, np.linalg.norm(pts - self.points(along), axis=1)

    def _conic(self):
        cu = self.curve
        a, b = (cu.radius, cu.radius) if isinstance(cu, geo_cu.Circle) else (cu.semi_axis1, cu.semi_axis2)
        z = np.asarray(cu.position.axis, dtype=float)
        z = z / np.linalg.norm(z)
        x = np.asarray(cu.position.ref_direction, dtype=float)
        x = x - z * float(x @ z)
        x = x / np.linalg.norm(x)
        return np.asarray(cu.position.location, dtype=float), x, np.cross(z, x), a, b

    def _nearest_on_spline(self, pts: np.ndarray) -> np.ndarray:
        n = max(_SAMPLES_PER_POLE * len(self.curve.control_points_list), 33)
        grid = np.linspace(0.0, 1.0, n)
        k = np.argmin(np.linalg.norm(self.points(grid)[None, :, :] - pts[:, None, :], axis=2), axis=1)
        lo, hi = grid[np.maximum(k - 1, 0)], grid[np.minimum(k + 1, n - 1)]
        # the distance has one minimum between the neighbours of the nearest sample
        for _ in range(50):
            m0, m1 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
            nearer = np.linalg.norm(self.points(m0) - pts, axis=1) <= np.linalg.norm(self.points(m1) - pts, axis=1)
            lo, hi = np.where(nearer, lo, m0), np.where(nearer, m1, hi)
        return 0.5 * (lo + hi)
