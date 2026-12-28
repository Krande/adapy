"""Points on a B-spline surface, and how far points lie off it, without a kernel."""

from __future__ import annotations

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.inner_edges import surrounds

#: Where the surface is sampled for the first guess at the nearest point, per knot span.
_SAMPLES_PER_SPAN = 8
#: All samples are tried for every point where that makes no more pairs than this.
_FEW_PAIRS = 500_000
#: Samples along each side of a patch, and patches along each side of the patch they are in.
_PATCH = 4
#: Pairs of a point and a patch or sample held in memory at a time in that search.
_PAIRS_AT_ONCE = 200_000
#: Samples whose distances differ by less than this part of the lengths involved are equally near.
_EQUALLY_NEAR = 1e-13
#: A step that brings a point no nearer than this ends the search.
_NO_NEARER = 1e-13
#: Points evaluated at a time to sample a surface.
_POINTS_AT_ONCE = 5_000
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
        self._width = self._hi - self._lo
        #: where the spans of the knots start and end, both ways
        self._breaks = [np.unique(np.clip(k, a, b)) for k, a, b in zip(self._knots, self._lo, self._hi)]
        self._patches = self._polynomials()
        self._samples = None

    def points(self, uv: np.ndarray) -> np.ndarray:
        return self.derivatives(uv)[0]

    def derivatives(self, uv: np.ndarray) -> np.ndarray:
        """The points, and the derivatives there along both parameters, as ``(3, n, 3)``."""
        uv = np.minimum(np.maximum(uv, self._lo), self._hi)
        if len(self._patches) == 1:
            patch, t = None, (uv - self._lo) / self._width
        else:
            i, j = (b[1:-1].searchsorted(uv[:, k], side="right") for k, b in enumerate(self._breaks))
            patch = i * (len(self._breaks[1]) - 1) + j
            starts, ends = (np.stack([b[i + n], c[j + n]], axis=1) for b, c in [self._breaks] for n in (0, 1))
            t = (uv - starts) / (ends - starts)
        nu, nv = (d + 1 for d in self._deg)
        powers = np.empty((max(nu, nv), len(uv), 2))
        powers[0], powers[1:] = 1.0, t
        np.multiply.accumulate(powers, axis=0, out=powers)
        powers = (powers[:nu, None, :, 0] * powers[None, :nv, :, 1]).reshape(nu * nv, len(uv)).T
        if patch is None:
            h = powers @ self._patches[0]
        else:
            h = np.einsum("np,npk->nk", powers, self._patches.take(patch, axis=0))
        h = h.reshape(len(uv), 3, 4).transpose(1, 0, 2)
        xyz, w = h[..., :3], h[..., 3:]
        xyz[0] /= w[0]
        xyz[1:] -= xyz[0] * w[1:]
        xyz[1:] /= w[0]
        return xyz

    def _polynomials(self) -> np.ndarray:
        """Per span both ways, one after the other, the surface and its derivatives along both parameters:
        polynomials of how far through the span, as ``(powers, 3 * 4)``."""
        (iu, mu), (iv, mv) = (
            _span_polynomials(k, d, breaks) for k, d, breaks in zip(self._knots, self._deg, self._breaks)
        )
        du, dv = (_derived(m, np.diff(breaks)) for m, breaks in zip((mu, mv), self._breaks))
        net = self._cp[iu[:, None, :, None], iv[None, :, None, :]]
        jet = [np.einsum("sia,tjb,stabk->stijk", a, b, net, optimize=True) for a, b in ((mu, mv), (du, mv), (mu, dv))]
        return np.concatenate(jet, axis=4).reshape(len(iu) * len(iv), -1, 12)

    def nearest(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """The parameters of the nearest point of the surface to each of ``pts``, and how far it is.

        The search goes from the nearest sample on, by Newton's method. Of samples that are equally near but
        for rounding, as those on both sides of a closed surface's seam, it is the one with the lowest u, then v.
        It does not go on over the seam: a point just before it can be given the seam itself.
        """
        pts = np.asarray(pts, dtype=float)
        if self._samples is None:
            self._samples = self._sampled()
        uu, vv, samples = self._samples
        i, j = np.divmod(samples.nearest(pts), len(vv))
        uv = np.stack([uu[i], vv[j]], axis=1)
        # the way still to go, and the derivatives along both parameters
        r, *_ = jet = self.derivatives(uv)
        np.subtract(pts, r, out=r)
        off = np.sqrt(np.einsum("nk,nk->n", r, r))
        # a point no step brings nearer would take the same step again: only the others go on
        moving, to, at, gap = np.arange(len(pts)), pts, uv, off
        for _ in range(20):
            if len(moving) == 0:
                break
            _, du, dv = jet
            products = (du, du), (du, dv), (dv, dv), (du, r), (dv, r)
            a, b, c, p, q = (np.einsum("nk,nk->n", x, y) for x, y in products)
            det = a * c - b * b
            ok = det > 1e-12 * np.maximum(a * c, 1e-300)
            step = np.array([c * p - b * q, a * q - b * p]) * (ok / np.where(ok, det, 1.0))
            at = np.minimum(np.maximum(at + step.T, self._lo), self._hi)
            r, *_ = jet = self.derivatives(at)
            np.subtract(to, r, out=r)
            was, gap = gap, np.sqrt(np.einsum("nk,nk->n", r, r))
            better = gap < was - _NO_NEARER
            if not better.all():
                moving, to, at, gap, jet = moving[better], to[better], at[better], gap[better], jet[:, better]
                r = jet[0]
            uv[moving], off[moving] = at, gap
        return uv, off

    def _sampled(self) -> tuple[np.ndarray, np.ndarray, _Samples]:
        """The parameters the surface is sampled at, both ways, and the samples."""
        uu, vv = (np.unique(np.concatenate(self._spans(i))) for i in (0, 1))
        uv = np.stack(np.meshgrid(uu, vv, indexing="ij"), axis=-1).reshape(-1, 2)
        starts = range(0, len(uv), _POINTS_AT_ONCE)
        pts = np.concatenate([self.points(uv[at : at + _POINTS_AT_ONCE]) for at in starts])
        return uu, vv, _Samples(pts.reshape(len(uu), len(vv), 3))

    def _spans(self, i: int) -> list[np.ndarray]:
        k = self._breaks[i]
        return [np.linspace(a, b, _SAMPLES_PER_SPAN + 1) for a, b in zip(k, k[1:])]


class _Samples:
    """A grid of points on a surface, and which of them is nearest to a point.

    The samples are in patches of 4 x 4, those in patches of 4 x 4 patches and so on. A patch has a
    box along its own diagonals, which is thin where the surface is smooth, so few patches can hold
    the nearest sample even of a point far off. Of samples equally near the first is taken.
    """

    def __init__(self, grid: np.ndarray):
        self._shape = grid.shape[:2]
        self._middle = grid.reshape(-1, 3).mean(axis=0)
        self._pts = grid.reshape(-1, 3) - self._middle
        self._squares = np.einsum("nk,nk->n", self._pts, self._pts)
        self._size = float(np.linalg.norm(np.ptp(self._pts, axis=0)))
        #: what rounding makes of a distance between places that far from the origin
        self._noise = 1e-15 * float(np.linalg.norm(self._middle))
        #: per level, the largest patches first: their number along both sides, and their boxes
        self._levels: list[tuple[tuple[int, int], tuple]] = []

    def _make_levels(self) -> None:
        grid, side = self._pts.reshape(*self._shape, 3), _PATCH
        while not self._levels or np.prod(self._levels[0][0]) > _PATCH**2:
            shape = tuple(-(-n // side) for n in self._shape)
            iu, iv = (np.minimum(np.arange(n * side), size - 1).reshape(n, side) for n, size in zip(shape, self._shape))
            patches = grid[iu[:, None, :, None], iv[None, :, None, :]].reshape(-1, side * side, 3)
            self._levels.insert(0, (shape, _boxes(patches, side)))
            side *= _PATCH

    def nearest(self, pts: np.ndarray) -> np.ndarray:
        """The number of the sample nearest to each of ``pts``, counted along the second side first."""
        pts = pts - self._middle
        if len(pts) * len(self._pts) <= _FEW_PAIRS:
            return self._of_all(pts)
        if not self._levels:
            self._make_levels()
        found = np.empty(len(pts), dtype=int)
        # points with the patches each may be nearest to, ``count`` of them per point in ``which``
        first = np.arange(np.prod(self._levels[0][0]))
        n = max(1, _PAIRS_AT_ONCE // len(first))
        blocks = [np.arange(at, min(at + n, len(pts))) for at in range(0, len(pts), n)]
        todo = [(0, who, np.full(len(who), len(first)), np.tile(first, len(who))) for who in blocks]
        while todo:
            level, who, count, which = todo.pop()
            starts = np.cumsum(count) - count
            p = pts[np.repeat(who, count)]
            if level == len(self._levels):
                found[who] = self._first_nearest(np.linalg.norm(self._pts[which] - p, axis=1), which, starts, count)
                continue
            shape, boxes = self._levels[level]
            least, most = _distances(boxes, which, p)
            most = np.repeat(np.minimum.reduceat(most, starts), count)
            keep = ~(least > most + self._rounding(most))  # a point that is not a number keeps all
            count, which = np.add.reduceat(keep, starts, dtype=int), which[keep]
            finer = self._levels[level + 1][0] if level + 1 < len(self._levels) else self._shape
            which, inside = _split(which, shape[1], finer)
            count = np.add.reduceat(inside.sum(axis=1), np.cumsum(count) - count)
            which = which[inside]
            ends = np.cumsum(count)
            # as many points at a time as there is room for, and one that needs more alone
            at = 0
            while at < len(who):
                before = ends[at - 1] if at else 0
                to = max(at + 1, int(np.searchsorted(ends, before + _PAIRS_AT_ONCE, side="right")))
                todo.append((level + 1, who[at:to], count[at:to], which[before : ends[to - 1]]))
                at = to
        return found

    def _of_all(self, pts: np.ndarray) -> np.ndarray:
        if len(pts) == 0:
            return np.empty(0, dtype=int)
        squares = np.einsum("nk,nk->n", pts, pts)[:, None]
        gap = self._squares - 2.0 * pts @ self._pts.T + squares
        # the rounding of squares is coarser than that of distances: the few within it are told apart by those
        reach = np.sqrt(squares) + self._size
        near = ~(gap > gap.min(axis=1, keepdims=True) + 4.0 * reach * self._rounding(reach))
        who, which = np.nonzero(near)
        if len(who) == len(pts):
            return which
        count = np.count_nonzero(near, axis=1)
        starts = np.cumsum(count) - count
        return self._first_nearest(np.linalg.norm(self._pts[which] - pts[who], axis=1), which, starts, count)

    def _first_nearest(self, gap, which, starts, count) -> np.ndarray:
        least = np.repeat(np.minimum.reduceat(gap, starts), count)
        near = ~(gap > least + self._rounding(least))
        return np.minimum.reduceat(np.where(near, which, len(self._pts)), starts)

    def _rounding(self, gap: np.ndarray) -> np.ndarray:
        return _EQUALLY_NEAR * (gap + self._size) + self._noise


def _boxes(patches: np.ndarray, side: int) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Per patch a sample in its middle, three axes, and the box of its samples from there along those."""
    middle = patches[:, side // 2 * side + side // 2]
    a, b = patches[:, -1] - patches[:, 0], patches[:, side - 1] - patches[:, -side]
    c = np.cross(a, b)
    la, lb, lc = (np.linalg.norm(v, axis=1, keepdims=True) for v in (a, b, c))
    flat = lc > 1e-6 * la * lb  # else the diagonals lie along each other, and any axes do
    x = np.where(flat, a, (1.0, 0.0, 0.0)) / np.where(flat, la, 1.0)
    z = np.where(flat, c, (0.0, 0.0, 1.0)) / np.where(flat, lc, 1.0)
    axes = np.stack([x, np.cross(z, x), z], axis=1)
    along = np.einsum("nsk,nak->nsa", patches - middle[:, None], axes)
    return middle, axes, along.min(axis=1), along.max(axis=1)


def _distances(boxes: tuple, which: np.ndarray, p: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """The least distance from each point to its patch, and one a sample of the patch has."""
    middle, axes, lo, hi = (b[which] for b in boxes)
    r = p - middle
    along = np.einsum("nk,nak->na", r, axes)
    out = np.maximum(np.maximum(lo - along, along - hi), 0.0)
    return np.linalg.norm(out, axis=1), np.linalg.norm(r, axis=1)


def _split(which: np.ndarray, columns: int, finer: tuple[int, int]) -> tuple[np.ndarray, np.ndarray]:
    """The patches or samples each patch is made of, as rows, and which of them are there."""
    i, j = np.divmod(which, columns)
    di, dj = np.divmod(np.arange(_PATCH**2), _PATCH)
    i, j = i[:, None] * _PATCH + di, j[:, None] * _PATCH + dj
    return i * finer[1] + j, (i < finer[0]) & (j < finer[1])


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


def _span_polynomials(knots: np.ndarray, deg: int, breaks: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Per span between ``breaks`` the ``deg + 1`` basis functions that are not zero there: which, and as
    polynomials of how far through the span, ``(spans, powers, functions)``."""
    start, width = breaks[:-1, None], np.diff(breaks)[:, None]
    span = np.clip(np.searchsorted(knots, breaks[:-1], side="right") - 1, deg, len(knots) - deg - 2)[:, None]
    b = np.ones((len(span), 1, 1))
    for d in range(1, deg + 1):
        i = span + np.arange(1 - d, 1)
        lo, hi = knots[i], knots[i + d]
        share = b / (hi - lo)[:, None]
        b = np.zeros((len(span), d + 1, d + 1))
        b[:, :-1, 1:] += share * (start - lo)[:, None]
        b[:, 1:, 1:] += share * width[:, None]
        b[:, :-1, :-1] += share * (hi - start)[:, None]
        b[:, 1:, :-1] -= share * width[:, None]
    return span + np.arange(-deg, 1), b


def _derived(polynomials: np.ndarray, widths: np.ndarray) -> np.ndarray:
    """The derivatives of :func:`_span_polynomials` along the parameter, with as many powers."""
    out = np.zeros_like(polynomials)
    n = np.arange(1, polynomials.shape[1])
    out[:, :-1] = polynomials[:, 1:] * n[:, None] / widths[:, None, None]
    return out
