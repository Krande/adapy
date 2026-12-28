"""The part of a curve an edge runs: points on it, and where points lie along it."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ada.geom import curves as geo_cu

#: Where a B-spline is sampled for the first guess at a point's place on it, per control point.
_SAMPLES_PER_POLE = 8
#: How far beside a sample, as a part of the edge, the derivatives on its two sides are taken.
_BESIDE = 1e-9
#: The search for a place ends with a step shorter than this part of the edge. The steps shrink
#: quadratically, so what is left after the last one is far less.
_LAST_STEP = 1e-10
#: Steps before the search is left to the bracketing, which needs no derivatives. It takes 3-5.
_MAX_STEPS = 16


@dataclass(slots=True)
class _Samples:
    """A B-spline edge at the places the search starts from, and the numbers it was sampled from."""

    arrays: tuple
    trim: tuple[float, float]
    at: np.ndarray
    even: np.ndarray  # which of them are evenly spaced; the others are knots
    rank: np.ndarray  # how many of those come before each
    points: np.ndarray
    before: tuple[np.ndarray, np.ndarray]  # first and second derivative on the near side of each
    after: tuple[np.ndarray, np.ndarray]  # and on its far side: they differ at a kink
    size: float  # the largest coordinate
    last_step: float

    def is_of(self, arrays: tuple, trim: tuple[float, float]) -> bool:
        return (
            self.trim == trim
            and self.arrays[0] == arrays[0]
            and all(np.array_equal(a, b) for a, b in zip(self.arrays[1:], arrays[1:]))
        )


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
    _samples: _Samples | None = field(default=None, init=False, repr=False, compare=False)
    #: a conic's axes in its plane, after the numbers they were worked out from
    _axes: tuple[bytes, bytes, np.ndarray, np.ndarray] | None = field(
        default=None, init=False, repr=False, compare=False
    )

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
            return self._nearest_on_spline(pts)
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
        x = np.asarray(cu.position.ref_direction, dtype=float)
        made_from = z.tobytes(), x.tobytes()
        if self._axes is None or self._axes[:2] != made_from:
            z = z / np.linalg.norm(z)
            x = x - z * float(x @ z)
            x = x / np.linalg.norm(x)
            self._axes = *made_from, x, np.cross(z, x)
        return np.asarray(cu.position.location, dtype=float), *self._axes[2:], a, b

    def _nearest_on_spline(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Where the points are nearest and how far off, from the nearest sample on by Newton's method.

        The place is found to ``_LAST_STEP`` of the edge or better. Only the curve about the nearest
        sample is searched, on both sides of the seam if that is where a closed curve has it. Of two
        samples that are equally near it is the first.
        """
        s = self._sampled()
        gaps = np.linalg.norm(s.points[None, :, :] - pts[:, None, :], axis=2)
        k = s.even[np.argmin(gaps[:, s.even], axis=1)]
        # the pieces between the even samples on both sides of it: two, and one more for every knot there
        first, last = s.even[np.maximum(s.rank[k] - 1, 0)], s.even[np.minimum(s.rank[k] + 1, len(s.even) - 1)]
        n = last - first
        i = np.repeat(np.arange(len(pts)), n)
        j = first[i] + np.arange(len(i)) - np.repeat(np.cumsum(n) - n, n)
        knot = j > first[i]
        own, end = len(i), len(s.at) - 1
        if np.abs(s.points[0] - s.points[end]).max() <= 4e-15 * s.size:
            at_start, at_end = np.flatnonzero(k == 0), np.flatnonzero(k == end)
            i = np.concatenate([i, at_start, at_end])
            j = np.concatenate([j, np.full(len(at_start), end - 1), np.zeros(len(at_end), dtype=int)])
            knot = np.concatenate([knot, np.zeros(len(at_start) + len(at_end), dtype=bool)])

        # A piece has a minimum inside where the distance falls into it from both ends, or from one end while
        # the other is no nearer.
        falls = np.einsum("ij,ij->i", s.points[j] - pts[i], s.after[0][j]) < 0.0
        rises = np.einsum("ij,ij->i", s.points[j + 1] - pts[i], s.before[0][j + 1]) > 0.0
        from_end = gaps[i, j + 1] < gaps[i, j]
        inside = (falls & rises) | (falls & ~from_end) | (rises & from_end)
        a, c, from_end = i[inside], j[inside], from_end[inside]
        d1, d2 = (np.where(from_end[:, None], b[c + 1], f[c]) for b, f in zip(s.before, s.after))
        at, found = self._newton(s, pts[a], c + from_end, s.at[c], s.at[c + 1], d1, d2)

        rest = np.flatnonzero(~found)
        if len(rest):
            at[rest] = self._bracketed(pts[a[rest]], s.at[c[rest]], s.at[c[rest] + 1])
        off_by = np.linalg.norm(self._derivatives(s, at)[0] - pts[a], axis=1) if len(a) else np.zeros(0)
        beyond = np.flatnonzero(inside) >= own
        everyone = np.arange(len(pts))
        # in the order one is taken if they are equally near: a closed curve's seam is 0 or 1, not either
        among = [
            (a[~beyond], at[~beyond], off_by[~beyond]),
            (i[knot], s.at[j[knot]], gaps[i[knot], j[knot]]),
            (everyone, s.at[k], gaps[everyone, k]),
            (a[beyond], at[beyond], off_by[beyond]),
        ]
        i, along, gap = (np.concatenate(some) for some in zip(*among))
        least = np.full(len(pts), np.inf)
        np.minimum.at(least, i, gap)
        near = np.flatnonzero(~(gap > least[i] + 4e-15 * s.size))  # as near as rounding can tell
        best = near[np.unique(i[near], return_index=True)[1]]
        return along[best], gap[best]

    def _newton(self, s: _Samples, pts, start, lo, hi, d1, d2) -> tuple[np.ndarray, np.ndarray]:
        """The minimum of the distance between ``lo`` and ``hi``, and whether it was found. ``start``: samples.

        A step that leaves the bracket, or that leads to a maximum, is a halving of it instead.
        """
        at, off = s.at[start], s.points[start] - pts
        found, todo = np.zeros(len(at), dtype=bool), np.arange(len(at))
        for step in range(_MAX_STEPS):
            if len(todo) == 0:
                break
            if step:
                p, d1, d2 = self._derivatives(s, at[todo])
                off = p - pts[todo]
            slope = np.einsum("ij,ij->i", off, d1)
            bend = np.einsum("ij,ij->i", d1, d1) + np.einsum("ij,ij->i", off, d2)
            if step:
                past = slope > 0.0
                hi[todo[past]], lo[todo[~past]] = at[todo[past]], at[todo[~past]]
            up = bend > 0.0
            to = at[todo] - np.divide(slope, bend, out=np.zeros_like(slope), where=up)
            ok = up & (to >= lo[todo]) & (to <= hi[todo])
            to = np.where(ok, to, 0.5 * (lo[todo] + hi[todo]))
            found[todo] = np.abs(to - at[todo]) <= s.last_step
            at[todo] = to
            todo = todo[~found[todo]]
        return at, found

    def _bracketed(self, pts: np.ndarray, lo: np.ndarray, hi: np.ndarray) -> np.ndarray:
        """The minimum of the distance between ``lo`` and ``hi`` by the distances alone."""
        for _ in range(50):
            m0, m1 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
            nearer = np.linalg.norm(self.points(m0) - pts, axis=1) <= np.linalg.norm(self.points(m1) - pts, axis=1)
            lo, hi = np.where(nearer, lo, m0), np.where(nearer, m1, hi)
        return 0.5 * (lo + hi)

    def _derivatives(self, s: _Samples, along: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The B-spline's points, and their derivatives by ``along``."""
        t0, t1 = s.trim
        p, d1, d2 = self.curve.derivatives_at(t0 + along * (t1 - t0), s.arrays)
        return p, d1 * (t1 - t0), d2 * (t1 - t0) ** 2

    def _sampled(self) -> _Samples:
        """The samples, taken again if the curve or its trim is no longer what they were taken from."""
        arrays, trim = self.curve.arrays(), (float(self.t0), float(self.t1))
        if self._samples is not None and self._samples.is_of(arrays, trim):
            return self._samples
        deg, poles, knots = arrays
        at = np.linspace(0.0, 1.0, max(_SAMPLES_PER_POLE * len(poles), 33))
        # Every knot is a sample itself: the curve can have a kink there, and is one polynomial between samples.
        breaks = (np.unique(knots[deg : len(knots) - deg]) - trim[0]) / (trim[1] - trim[0])
        breaks = breaks[(breaks > _BESIDE) & (breaks < 1.0 - _BESIDE)]
        even = np.ones(len(at), dtype=bool)
        if len(breaks):
            close = np.abs(at[:, None] - breaks[None, :]) <= _BESIDE
            at = np.where(close.any(axis=1), breaks[close.argmax(axis=1)], at)
            breaks = breaks[~close.any(axis=0)]
            order = np.argsort(np.concatenate([at, breaks]), kind="stable")
            at, even = np.concatenate([at, breaks])[order], order < len(at)
        s = _Samples(arrays, trim, at, np.flatnonzero(even), np.cumsum(even) - 1, at, (), (), 0.0, 0.0)
        s.points = self._derivatives(s, at)[0]
        _, *s.before = self._derivatives(s, at - _BESIDE)
        _, *s.after = self._derivatives(s, at + _BESIDE)
        s.size = float(np.abs(s.points).max())
        # far from the origin the coordinates cannot tell places apart that well
        length = float(np.linalg.norm(np.diff(s.points, axis=0), axis=1).sum())
        s.last_step = _LAST_STEP + (4e-15 * s.size / length if length > 0.0 else 0.0)
        self._samples = s
        return s
