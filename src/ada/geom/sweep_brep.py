"""Exact and smooth B-rep shells of swept solids, without a CAD kernel.

A revolve, a swept disk, a fixed-reference sweep and a tapered extrusion are one thing: closed loops of
profile segments carried along a path. This module builds the shell of that as ``ada.geom`` faces with
shared vertices and edges, for writers that have no kernel to ask:

* along a **straight leg** a profile line sweeps a plane and an arc a cylinder;
* along a **circular leg** (and in a revolve) a line sweeps a plane, cylinder or cone, an arc a torus or
  sphere, and a spline a surface of revolution;
* along any **other path** (B-spline, clothoid, a gradient) the faces are B-splines, cubic along the path,
  that follow the exact swept surface within :data:`SMOOTH_TOLERANCE`;
* a sharp **corner between straight legs** is a mitre: both legs end in the plane that halves the corner.

Nothing here makes facets. What has no such shell raises :class:`SweepUnsupported`, which says why.

The profile is framed as the CAD backends frame it (``ada.cad.adacpp_backend._exact_planar_sweep``): carried
rigidly along the path, and turned to the fixed reference where that asks for another direction.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

#: How far a B-spline face may lie from the exact swept surface, as a fraction of the profile's extent.
SMOOTH_TOLERANCE = 1e-5
#: The same for an exact surface at a joint the path does not take quite smoothly.
EXACT_TOLERANCE = 1e-7
#: The sharpest corner that is mitred, in degrees of turn; beyond it the path doubles back on itself.
MAX_MITRE_DEG = 150.0
_MAX_INTERVALS = 20_000


class SweepUnsupported(NotImplementedError):
    """This solid has no exact or smooth shell here; the message says why."""


@dataclass
class SweptShell:
    """A solid's outer shell and the shells of its voids (a hollow ring encloses one)."""

    outer: su.ClosedShell
    voids: list[su.ClosedShell] = field(default_factory=list)
    #: True when some faces are B-splines within SMOOTH_TOLERANCE of the solid rather than exact.
    approximated: bool = False


# --------------------------------------------------------------------------- #
# Vectors
# --------------------------------------------------------------------------- #
def _vec(p) -> np.ndarray:
    a = np.zeros(3)
    q = [float(c) for c in p]
    a[: len(q)] = q[:3]
    return a


def _unit(v) -> np.ndarray:
    n = float(np.linalg.norm(v))
    if n < 1e-15:
        raise SweepUnsupported("a zero-length direction")
    return np.asarray(v, dtype=float) / n


def _rotated(v, k, a: float) -> np.ndarray:
    """``v`` turned by ``a`` radians about the unit axis ``k``."""
    c, s = math.cos(a), math.sin(a)
    return v * c + np.cross(k, v) * s + k * float(k @ v) * (1.0 - c)


def _any_normal(t) -> np.ndarray:
    a = np.array([0.0, 1.0, 0.0]) if abs(t[0]) >= 0.9 else np.array([1.0, 0.0, 0.0])
    return _unit(np.cross(t, a))


def _placement(location, axis, ref) -> Axis2Placement3D:
    axis = _unit(axis)
    ref = np.asarray(ref, dtype=float)
    ref = ref - float(ref @ axis) * axis
    ref = _any_normal(axis) if np.linalg.norm(ref) < 1e-12 else _unit(ref)
    return Axis2Placement3D(Point(*location), Direction(*axis), Direction(*ref))


# --------------------------------------------------------------------------- #
# B-splines, as (degree, homogeneous control points, full knot vector)
# --------------------------------------------------------------------------- #
@dataclass
class _Nurbs:
    degree: int
    cps: np.ndarray  # (n, dim)
    weights: np.ndarray  # (n,)
    knots: np.ndarray  # repeated by multiplicity

    @classmethod
    def of(cls, c: cu.BSplineCurveWithKnots) -> _Nurbs:
        cps = np.asarray([_vec(p) for p in c.control_points_list])
        weights = getattr(c, "weights_data", None)
        w = np.asarray(weights, dtype=float) if weights else np.ones(len(cps))
        knots = np.repeat(np.asarray(c.knots, dtype=float), np.asarray(c.knot_multiplicities, dtype=int))
        if int(c.degree) < 1 or len(knots) != len(cps) + int(c.degree) + 1:
            raise SweepUnsupported("a malformed B-spline")
        return cls(int(c.degree), cps, w, knots)

    @property
    def rational(self) -> bool:
        return bool(np.ptp(self.weights) > 1e-14 * abs(self.weights).max())

    @property
    def span(self) -> tuple[float, float]:
        return float(self.knots[self.degree]), float(self.knots[len(self.knots) - self.degree - 1])

    def _homogeneous(self) -> np.ndarray:
        return np.column_stack([self.cps * self.weights[:, None], self.weights])

    def derivatives(self, ts) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """Points, first and second derivatives at ``ts``."""
        ts = np.atleast_1d(np.asarray(ts, dtype=float))
        h, u, p = self._homogeneous(), self.knots, self.degree
        rows = [_de_boor(p, h, u, ts)]
        for _ in range(2):
            if p == 0:
                rows.append(np.zeros_like(rows[0]))
                continue
            den = u[p + 1 : p + len(h)] - u[1 : len(h)]
            h = p * np.diff(h, axis=0) / np.where(den > 0, den, 1.0)[:, None] * (den > 0)[:, None]
            u, p = u[1:-1], p - 1
            rows.append(_de_boor(p, h, u, ts))
        a0, a1, a2 = rows
        w0, w1, w2 = a0[:, 3:], a1[:, 3:], a2[:, 3:]
        c0 = a0[:, :3] / w0
        c1 = (a1[:, :3] - w1 * c0) / w0
        return c0, c1, (a2[:, :3] - 2.0 * w1 * c1 - w2 * c0) / w0

    def trimmed(self, t0: float, t1: float) -> _Nurbs:
        """The part between the parameters ``t0 < t1``, exactly, clamped at both ends."""
        h, u, p = self._homogeneous(), self.knots, self.degree
        for t in (t0, t1):
            while int(np.sum(np.abs(u - t) < 1e-12 * max(1.0, abs(t)))) < p:  # Boehm: insert t
                k = int(np.searchsorted(u, t, side="right")) - 1
                k = min(max(k, p), len(h) - 1)
                q = [h[i] for i in range(k - p + 1)]
                for i in range(k - p + 1, k + 1):
                    den = u[i + p] - u[i]
                    a = (t - u[i]) / den if den > 0 else 0.0
                    q.append((1.0 - a) * h[i - 1] + a * h[i])
                q.extend(h[i] for i in range(k, len(h)))
                h, u = np.asarray(q), np.insert(u, k + 1, t)
        eps = 1e-12 * max(1.0, abs(t0), abs(t1))
        inner = u[(u > t0 + eps) & (u < t1 - eps)]
        first = max(int(np.searchsorted(u, t0 + eps, side="right")) - p - 1, 0)
        n = len(inner) + p + 1
        # With t0 of multiplicity p the curve passes through the control point before the knots after t0.
        h = h[first : first + n]
        return _Nurbs(p, h[:, :3] / h[:, 3:], h[:, 3], np.concatenate([[t0] * (p + 1), inner, [t1] * (p + 1)]))

    def reversed(self) -> _Nurbs:
        a, b = self.span
        return _Nurbs(self.degree, self.cps[::-1], self.weights[::-1], (a + b - self.knots)[::-1])

    def mapped(self, fn) -> _Nurbs:
        return _Nurbs(self.degree, np.asarray([fn(p) for p in self.cps]), self.weights, self.knots)


def _de_boor(p: int, h: np.ndarray, u: np.ndarray, ts: np.ndarray) -> np.ndarray:
    ks = np.clip(np.searchsorted(u, ts, side="right") - 1, p, len(h) - 1)
    d = [h[j + ks - p] for j in range(p + 1)]
    for r in range(1, p + 1):
        for j in range(p, r - 1, -1):
            lo, hi = u[j + ks - p], u[j + 1 + ks - r]
            den = hi - lo
            a = np.divide(ts - lo, den, out=np.zeros_like(den), where=den != 0)[:, None]
            d[j] = (1.0 - a) * d[j - 1] + a * d[j]
    return d[p]


def _knots_and_multiplicities(full) -> tuple[list[float], list[int]]:
    knots: list[float] = []
    mults: list[int] = []
    for k in full:
        if knots and abs(k - knots[-1]) <= 1e-13 * max(1.0, abs(k)):
            mults[-1] += 1
        else:
            knots.append(float(k))
            mults.append(1)
    return knots, mults


def _bspline_curve(degree: int, cps, weights, full_knots) -> cu.BSplineCurveWithKnots:
    knots, mults = _knots_and_multiplicities(full_knots)
    common = dict(
        degree=degree,
        control_points_list=[Point(*p) for p in cps],
        curve_form=cu.BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=False,
        self_intersect=False,
        knot_multiplicities=mults,
        knots=knots,
        knot_spec=cu.KnotType.UNSPECIFIED,
    )
    if weights is not None and np.ptp(weights) > 1e-14:
        return cu.RationalBSplineCurveWithKnots(weights_data=[float(w) for w in weights], **common)
    return cu.BSplineCurveWithKnots(**common)


def _bspline_surface(u: _Nurbs, v_degree: int, v_knots, rows, weights=None) -> su.BSplineSurfaceWithKnots:
    """A surface with the degree and knots of the profile segment ``u`` across, ``rows`` its control points
    (profile, path, 3) and ``weights`` (profile, path)."""
    uk, um = _knots_and_multiplicities(u.knots)
    vk, vm = _knots_and_multiplicities(v_knots)
    common = dict(
        u_degree=u.degree,
        v_degree=v_degree,
        control_points_list=[[Point(*p) for p in row] for row in rows],
        surface_form=su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=um,
        v_multiplicities=vm,
        u_knots=uk,
        v_knots=vk,
        knot_spec=cu.KnotType.UNSPECIFIED,
    )
    if weights is not None and np.ptp(weights) > 1e-14:
        return su.RationalBSplineSurfaceWithKnots(weights_data=[[float(w) for w in r] for r in weights], **common)
    return su.BSplineSurfaceWithKnots(**common)


def _arc_nurbs(c, x, y, sweep: float) -> _Nurbs:
    """The arc ``c + cos(a) x + sin(a) y`` for ``a`` from 0 to ``sweep``, at most half a turn, as one rational cubic,
    exactly. ``x`` and ``y`` need not be equal or normal: any affine image of a circle, such as an ellipse, is one
    too.

    The usual quadratic needs two pieces for half a turn. The knot between them is a kink in the parameters, and
    kernels that integrate over the face are then off by 1e-4 to 1e-3 of the volume."""
    if abs(sweep) > math.pi * (1.0 + 1e-6):
        raise ValueError("more than half a turn")
    h = 0.5 * sweep
    w = math.cos(h)
    # Homogeneous, so that the middle point may lie at infinity (half a turn); then raised by one degree.
    first = np.append(c + x, 1.0)
    last = np.append(c + math.cos(sweep) * x + math.sin(sweep) * y, 1.0)
    middle = np.append(w * c + math.cos(h) * x + math.sin(h) * y, w)
    hom = np.asarray([first, (first + 2.0 * middle) / 3.0, (2.0 * middle + last) / 3.0, last])
    return _Nurbs(3, hom[:, :3] / hom[:, 3:], hom[:, 3], np.array([0.0] * 4 + [1.0] * 4))


# --------------------------------------------------------------------------- #
# Curves as pieces: ("line", p0, p1) | ("arc", p0, pm, p1) | ("spline", _Nurbs) | ("curve", fn, t0, t1)
# --------------------------------------------------------------------------- #
def _line_piece(p0, p1) -> list[tuple]:
    p0, p1 = _vec(p0), _vec(p1)
    return [("line", p0, p1)] if np.linalg.norm(p1 - p0) > 0.0 else []


def _arc_piece(p0, pm, p1) -> list[tuple]:
    p0, pm, p1 = _vec(p0), _vec(pm), _vec(p1)
    a, b = pm - p0, p1 - p0
    size = max(float(np.linalg.norm(a)), float(np.linalg.norm(b)))
    if np.linalg.norm(np.cross(a, b)) <= 1e-12 * size * size:
        if size > 0.0 and np.linalg.norm(b) > 0.0 and 0.0 <= float(a @ b) <= float(b @ b):
            return _line_piece(p0, p1)
        raise SweepUnsupported("an arc through points on one line")
    return [("arc", p0, pm, p1)]


def _circle_pieces(c, x, y, a0: float, sweep: float) -> list[tuple]:
    """The arc from angle ``a0`` over ``sweep`` of the circle ``c + cos x + sin y``, cut to at most half a turn."""

    def at(a):
        return c + math.cos(a) * x + math.sin(a) * y

    n = max(1, math.ceil(abs(sweep) / math.pi - 1e-9))
    s = sweep / n
    return [("arc", at(a0 + i * s), at(a0 + (i + 0.5) * s), at(a0 + (i + 1) * s)) for i in range(n)]


def _frame(position) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    z = _unit(_vec(position.axis)) if position.axis is not None else np.array([0.0, 0.0, 1.0])
    x = _vec(position.ref_direction) if position.ref_direction is not None else np.array([1.0, 0.0, 0.0])
    x = x - float(x @ z) * z
    x = _any_normal(z) if np.linalg.norm(x) < 1e-12 else _unit(x)
    return _vec(position.location), x, np.cross(z, x), z


def _spline_pieces(n: _Nurbs) -> list[tuple]:
    """A B-spline cut where it is not smooth enough to follow in one go, its straight and circular parts named."""
    lo, hi = n.span
    knots, mults = _knots_and_multiplicities(n.knots)
    inner = [(k, m) for k, m in zip(knots, mults) if lo + 1e-12 * (hi - lo) < k < hi - 1e-12 * (hi - lo)]
    whole = _as_line_or_arc(n)
    if whole is not None:
        return whole
    cuts = [lo] + [k for k, m in inner if n.degree - m < 2] + [hi]
    out: list[tuple] = []
    for a, b in zip(cuts[:-1], cuts[1:]):
        part = n if len(cuts) == 2 else n.trimmed(a, b)
        out.extend(_as_line_or_arc(part) or [("spline", part)])
    return out


def _as_line_or_arc(n: _Nurbs) -> list[tuple] | None:
    """The line or arc a B-spline draws, or None. Writers state arcs as rational quadratics."""
    lo, hi = n.span
    pts = n.derivatives(np.linspace(lo, hi, 33))[0]
    p0, pm, p1 = pts[0], pts[16], pts[-1]
    size = float(np.linalg.norm(np.ptp(pts, axis=0)))
    chord = p1 - p0
    length = float(np.linalg.norm(chord))
    if size <= 0.0 or length < 1e-9 * size:
        return None
    t = chord / length
    along = (pts - p0) @ t
    if np.linalg.norm(pts - p0 - along[:, None] * t, axis=1).max() < 1e-12 * size and (np.diff(along) > 0).all():
        return [("line", p0, p1)]
    if n.degree < 2 or not n.rational:
        return None  # no polynomial draws an arc
    try:
        c, k, r, _ = _arc_data(p0, pm, p1)
    except SweepUnsupported:
        return None
    rel = pts - c
    if np.abs(np.linalg.norm(rel, axis=1) - r).max() > 1e-10 * r or np.abs(rel @ k).max() > 1e-10 * r:
        return None
    return [("arc", p0, pm, p1)]


def _trim_angle(trim, c, x, y) -> float:
    if isinstance(trim, (int, float)):
        return float(trim)
    d = _vec(trim) - c
    return math.atan2(float(d @ y) / float(y @ y), float(d @ x) / float(x @ x))


def _trimmed_pieces(tc: cu.TrimmedCurve) -> list[tuple]:
    basis = tc.basis_curve
    if isinstance(basis, cu.Line):
        p, d = _vec(basis.pnt), _vec(basis.dir)
        a, b = (p + float(t) * d if isinstance(t, (int, float)) else _vec(t) for t in (tc.trim1, tc.trim2))
        return _line_piece(a, b)
    if isinstance(basis, (cu.Circle, cu.Ellipse)):
        c, x, y, _ = _frame(basis.position)
        rx, ry = (basis.radius, basis.radius) if isinstance(basis, cu.Circle) else (basis.semi_axis1, basis.semi_axis2)
        x, y = float(rx) * x, float(ry) * y
        a0, a1 = _trim_angle(tc.trim1, c, x, y), _trim_angle(tc.trim2, c, x, y)
        turn = 2.0 * math.pi
        sweep = (a1 - a0) % turn if tc.sense_agreement else -((a0 - a1) % turn)
        if abs(sweep) < 1e-12:
            sweep = turn if tc.sense_agreement else -turn
        if isinstance(basis, cu.Circle):
            return _circle_pieces(c, x, y, a0, sweep)
        x0, y0 = math.cos(a0) * x + math.sin(a0) * y, math.cos(a0) * y - math.sin(a0) * x
        return _ellipse_pieces(c, x0, y0, sweep)
    if isinstance(basis, cu.BSplineCurveWithKnots):
        n = _Nurbs.of(basis)
        lo, hi = n.span
        ends = n.derivatives([lo, hi])[0]

        def at(trim) -> float:
            if isinstance(trim, (int, float)):
                return min(max(float(trim), lo), hi)
            dist = np.linalg.norm(ends - _vec(trim), axis=1)
            if dist.min() > 1e-6 * max(1.0, float(np.abs(ends).max())):
                raise SweepUnsupported("a B-spline trimmed at a point inside it")
            return (lo, hi)[int(dist.argmin())]

        t0, t1 = at(tc.trim1), at(tc.trim2)
        if t0 == t1:
            raise SweepUnsupported("a B-spline trimmed to a point")
        n = n if (min(t0, t1), max(t0, t1)) == (lo, hi) else n.trimmed(min(t0, t1), max(t0, t1))
        return _spline_pieces(n if t0 < t1 else n.reversed())
    raise SweepUnsupported(f"a trimmed {type(basis).__name__}")


def _ellipse_pieces(c, x, y, sweep: float) -> list[tuple]:
    n = max(1, math.ceil(abs(sweep) / math.pi - 1e-9))
    out = []
    for i in range(n):
        a = i * sweep / n
        out.append(
            (
                "spline",
                _arc_nurbs(c, math.cos(a) * x + math.sin(a) * y, math.cos(a) * y - math.sin(a) * x, sweep / n),
            )
        )
    return out


def reversed_pieces(pieces: list[tuple]) -> list[tuple]:
    out = []
    for p in reversed(pieces):
        if p[0] == "spline":
            out.append(("spline", p[1].reversed()))
        elif p[0] == "curve":
            fn, a, b = p[1:]

            def back(ts, fn=fn, a=a, b=b):
                c, d1, d2 = fn(a + b - np.asarray(ts, dtype=float))
                return c, -d1, d2

            out.append(("curve", back, a, b))
        else:
            out.append((p[0], *reversed(p[1:])))
    return out


def curve_pieces(curve) -> list[tuple]:
    """``curve`` as exact pieces in the order they are passed through."""
    if isinstance(curve, cu.SurfaceCurve):
        return curve_pieces(curve.curve_3d)
    if isinstance(curve, cu.ArcLine):
        return _arc_piece(curve.start, curve.midpoint, curve.end)
    if isinstance(curve, cu.Edge):
        return _line_piece(curve.start, curve.end)
    if isinstance(curve, cu.PolyLine):
        return [p for a, b in zip(curve.points[:-1], curve.points[1:]) for p in _line_piece(a, b)]
    if isinstance(curve, cu.IndexedPolyCurve):
        return [p for s in curve.segments for p in curve_pieces(s)]
    if isinstance(curve, cu.Circle):
        c, x, y, _ = _frame(curve.position)
        return _circle_pieces(c, float(curve.radius) * x, float(curve.radius) * y, 0.0, 2.0 * math.pi)
    if isinstance(curve, cu.Ellipse):
        c, x, y, _ = _frame(curve.position)
        return _ellipse_pieces(c, float(curve.semi_axis1) * x, float(curve.semi_axis2) * y, 2.0 * math.pi)
    if isinstance(curve, cu.BSplineCurveWithKnots):
        return _spline_pieces(_Nurbs.of(curve))
    if isinstance(curve, cu.TrimmedCurve):
        return _trimmed_pieces(curve)
    if isinstance(curve, cu.GradientCurve) or (
        isinstance(curve, cu.CompositeCurve) and any(isinstance(s, cu.CurveSegment) for s in curve.segments)
    ):
        from ada.cadit.ngeom._alignment_sweep import alignment_pieces

        try:
            return alignment_pieces(curve)
        except NotImplementedError as exc:
            raise SweepUnsupported(str(exc)) from exc
    if isinstance(curve, cu.CompositeCurve):
        out = []
        for s in curve.segments:
            pieces = curve_pieces(s.parent_curve)
            out.extend(pieces if s.same_sense else reversed_pieces(pieces))
        return out
    raise SweepUnsupported(f"a path or outline that is a {type(curve).__name__}")


def placed_pieces(pieces: list[tuple], rot: np.ndarray, loc: np.ndarray) -> list[tuple]:
    out = []
    for p in pieces:
        if p[0] == "spline":
            out.append(("spline", p[1].mapped(lambda q: rot @ q + loc)))
        elif p[0] == "curve":

            def placed(ts, fn=p[1]):
                c, d1, d2 = fn(ts)
                return c @ rot.T + loc, d1 @ rot.T, d2 @ rot.T

            out.append(("curve", placed, *p[2:]))
        else:
            out.append((p[0], *(rot @ q + loc for q in p[1:])))
    return out


def curve_from_pieces(pieces: list[tuple]) -> cu.IndexedPolyCurve:
    """The curve of lines, arcs and B-splines :func:`curve_pieces` took apart."""
    segments = []
    for p in pieces:
        if p[0] == "line":
            segments.append(cu.Edge(Point(*p[1]), Point(*p[2])))
        elif p[0] == "arc":
            segments.append(cu.ArcLine(*(Point(*q) for q in p[1:])))
        elif p[0] == "spline":
            segments.append(_bspline_curve(p[1].degree, p[1].cps, p[1].weights, p[1].knots))
        else:
            raise SweepUnsupported("a curve that is neither lines, arcs nor B-splines")
    return cu.IndexedPolyCurve(segments)


def _arc_data(p0, pm, p1) -> tuple[np.ndarray, np.ndarray, float, float]:
    """Centre, axis, radius and angle of the arc, counter-clockwise about the axis."""
    from ada.geom.sweep_frames import arc_center_normal

    try:
        return arc_center_normal(p0, pm, p1)
    except ValueError as exc:
        raise SweepUnsupported(str(exc)) from exc


# --------------------------------------------------------------------------- #
# Profile segments, in the profile's plane (z = 0)
# --------------------------------------------------------------------------- #
@dataclass
class _Seg:
    kind: str  # "line" | "arc" | "spline"
    a: np.ndarray
    b: np.ndarray
    centre: np.ndarray | None = None
    radius: float = 0.0
    sweep: float = 0.0  # signed angle, counter-clockwise positive
    spline: _Nurbs | None = None

    def reversed(self) -> _Seg:
        spline = self.spline.reversed() if self.spline is not None else None
        return _Seg(self.kind, self.b, self.a, self.centre, self.radius, -self.sweep, spline)

    def nurbs(self, cubic: bool = False) -> _Nurbs:
        """The segment as a B-spline, exactly; ``cubic`` states a line in the degree an arc has."""
        if self.kind == "spline":
            return self.spline
        if self.kind == "arc":
            x = self.a - self.centre
            return _arc_nurbs(self.centre, x, np.array([-x[1], x[0], 0.0]), self.sweep)
        n = 3 if cubic else 1
        return _Nurbs(n, np.linspace(self.a, self.b, n + 1), np.ones(n + 1), np.repeat([0.0, 1.0], n + 1))

    def middle(self) -> tuple[np.ndarray, np.ndarray]:
        """A point halfway and the direction of travel there."""
        if self.kind == "line":
            return 0.5 * (self.a + self.b), self.b - self.a
        if self.kind == "arc":
            z = np.array([0.0, 0.0, 1.0])
            r = _rotated(self.a - self.centre, z, 0.5 * self.sweep)
            return self.centre + r, math.copysign(1.0, self.sweep) * np.cross(z, r)
        p, d, _ = self.spline.derivatives([0.5 * sum(self.spline.span)])
        return p[0], d[0]

    def outline(self) -> np.ndarray:
        """Points along the segment, its end left out."""
        if self.kind == "line":
            return self.a[None]
        n = self.nurbs()
        return n.derivatives(np.linspace(*n.span, 33)[:-1])[0]


def _loop(curve, to2d) -> list[_Seg]:
    segs = []
    for p in curve_pieces(curve):
        if p[0] == "line":
            segs.append(_Seg("line", to2d(p[1]), to2d(p[2])))
        elif p[0] == "arc":
            a, m, b = (to2d(q) for q in p[1:])
            c, k, r, ang = _arc_data(a, m, b)
            sign = 1.0 if k[2] > 0 else -1.0
            half = ang > math.pi * (1.0 + 1e-9)  # at most half a turn a face
            cut = c + _rotated(a - c, k, 0.5 * ang)
            ends = [(a, cut), (cut, b)] if half else [(a, b)]
            segs.extend(_Seg("arc", s, e, c, r, sign * ang / len(ends)) for s, e in ends)
        elif p[0] == "spline":
            n = p[1].mapped(to2d)
            if np.linalg.norm(n.cps[0] - n.cps[-1]) < 1e-9 * max(1e-30, float(np.abs(n.cps).max())):
                lo, hi = n.span
                parts = [n.trimmed(lo, 0.5 * (lo + hi)), n.trimmed(0.5 * (lo + hi), hi)]
            else:
                parts = [n]
            segs.extend(_Seg("spline", q.cps[0], q.cps[-1], spline=q) for q in parts)
        else:
            raise SweepUnsupported("an outline that is neither lines, arcs nor B-splines")
    if not segs:
        raise SweepUnsupported("an empty outline")
    size = float(np.ptp(np.vstack([s.outline() for s in segs]), axis=0).max())
    segs = [s for s in segs if s.kind != "line" or np.linalg.norm(s.b - s.a) > 1e-9 * size]
    for i, s in enumerate(segs):  # one point where two segments meet, so they share a vertex
        nxt = segs[(i + 1) % len(segs)]
        if np.linalg.norm(s.b - nxt.a) > 1e-6 * size:
            raise SweepUnsupported("an outline that is not closed")
        s.b = nxt.a
    return segs


def _loop_area(segs: list[_Seg]) -> float:
    p = np.vstack([s.outline() for s in segs])
    q = np.roll(p, -1, axis=0)
    return 0.5 * float(np.sum(p[:, 0] * q[:, 1] - p[:, 1] * q[:, 0]))


def _oriented(segs: list[_Seg], ccw: bool) -> list[_Seg]:
    return segs if (_loop_area(segs) > 0.0) == ccw else [s.reversed() for s in reversed(segs)]


def _profile_loops(area, to2d=None) -> list[list[_Seg]]:
    """The outlines of a profile: the outer one, then the voids."""
    if getattr(area, "outer_curve", None) is None:
        from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

        try:
            area = parametric_profile_to_arbitrary(area)
        except NotImplementedError as exc:
            raise SweepUnsupported(str(exc)) from exc
    if area.profile_type != su.ProfileType.AREA:
        raise SweepUnsupported("a profile that is a line, not an area")

    def flat(p):
        return np.array([p[0], p[1], 0.0])

    return [_loop(c, to2d or flat) for c in [area.outer_curve, *(area.inner_curves or [])]]


# --------------------------------------------------------------------------- #
# The path
# --------------------------------------------------------------------------- #
@dataclass
class _Leg:
    kind: str  # "line" | "arc" | "curve" | "ruled"
    p0: np.ndarray
    p1: np.ndarray
    t0: np.ndarray | None = None  # unit tangents at the ends
    t1: np.ndarray | None = None
    centre: np.ndarray | None = None
    axis: np.ndarray | None = None
    angle: float = 0.0
    fn: object = None  # kind "curve": fn(ts) -> points, first and second derivatives
    nodes: np.ndarray | None = None
    #: kind "curve": the profile's vectors at the nodes and their derivatives, set by _frames_along
    table: tuple | None = None

    @property
    def curvature(self) -> float:
        if self.kind == "line":
            return 0.0
        if self.kind == "arc":
            return 1.0 / float(np.linalg.norm(self.p0 - self.centre))
        _, d1, d2 = self.fn(np.linspace(self.nodes[0], self.nodes[-1], 33))
        speed = np.linalg.norm(d1, axis=1)
        return float((np.linalg.norm(np.cross(d1, d2), axis=1) / speed**3).max())

    def as_curve(self) -> _Leg:
        """The leg as a general curve, for a profile that does not stay rigid along it."""
        if self.kind == "curve":
            return self
        if self.kind == "line":
            d = self.p1 - self.p0

            def fn(ts):
                ts = np.asarray(ts, dtype=float)[:, None]
                return self.p0 + ts * d, np.repeat(d[None], len(ts), axis=0), np.zeros((len(ts), 3))

        else:
            x = self.p0 - self.centre
            y = np.cross(self.axis, x)
            w = self.angle

            def fn(ts):
                a = w * np.asarray(ts, dtype=float)[:, None]
                c, s = np.cos(a), np.sin(a)
                return self.centre + c * x + s * y, w * (c * y - s * x), -w * w * (c * x + s * y)

        return _Leg("curve", self.p0, self.p1, self.t0, self.t1, fn=fn, nodes=np.linspace(0.0, 1.0, 5))


def _legs(pieces: list[tuple]) -> list[_Leg]:
    legs: list[_Leg] = []
    size = max([1e-30] + [float(np.abs(q).max()) for p in pieces if p[0] in ("line", "arc") for q in p[1:]])
    for p in pieces:
        if p[0] == "line":
            if np.linalg.norm(p[2] - p[1]) <= 1e-9 * size:
                continue  # round-off at a joint
            t = _unit(p[2] - p[1])
            legs.append(_Leg("line", p[1], p[2], t, t))
        elif p[0] == "arc":
            c, k, r, ang = _arc_data(*p[1:])
            if r * ang <= 1e-9 * size:
                continue
            n = max(1, math.ceil(ang / math.pi - 1e-9))  # at most half a turn a face
            stops = [p[1], *(c + _rotated(p[1] - c, k, i * ang / n) for i in range(1, n)), p[3]]
            for a, b in zip(stops[:-1], stops[1:]):
                legs.append(_Leg("arc", a, b, np.cross(k, a - c) / r, np.cross(k, b - c) / r, c, k, ang / n))
        else:
            if p[0] == "spline":
                n: _Nurbs = p[1]

                def fn(ts, n=n):
                    return n.derivatives(ts)

                nodes = np.asarray(_knots_and_multiplicities(n.knots)[0])
                nodes = nodes[(nodes >= n.span[0]) & (nodes <= n.span[1])]
            else:
                fn, nodes = p[1], np.linspace(p[2], p[3], 2)
            while len(nodes) < 5:
                nodes = np.sort(np.concatenate([nodes, 0.5 * (nodes[:-1] + nodes[1:])]))
            pts, d1, _ = fn(nodes[[0, -1]])
            legs.append(_Leg("curve", pts[0], pts[1], _unit(d1[0]), _unit(d1[1]), fn=fn, nodes=nodes))
    if not legs:
        raise SweepUnsupported("a path without length")
    for a, b in zip(legs[:-1], legs[1:]):
        if np.linalg.norm(a.p1 - b.p0) > 1e-6 * max(size, float(np.abs(a.p1).max())):
            raise SweepUnsupported("a path with a gap in it")
        b.p0 = a.p1
    return legs


def _turned(v, t_from, t_to) -> np.ndarray:
    """``v`` turned by the smallest rotation that takes ``t_from`` to ``t_to``."""
    axis = np.cross(t_from, t_to)
    s, c = float(np.linalg.norm(axis)), float(t_from @ t_to)
    return v if s < 1e-15 else _rotated(v, axis / s, math.atan2(s, c))


class _Frames:
    """How the profile stands along the path: ``e1`` normal to the tangent ``t``, ``e2 = e1 x t``, and the
    profile's x and y as fixed combinations of ``(e1, e2, t)``.

    ``reference`` turns ``e1`` to ``t x reference`` wherever that is defined; without it ``e1`` is carried
    along without twist."""

    def __init__(self, combination, start=None, reference=None):
        self.m = np.asarray(combination, dtype=float)  # (2, 3)
        self.start = start
        self.reference = None if reference is None else _unit(reference)

    def vectors(self, e1, t) -> tuple[np.ndarray, np.ndarray]:
        basis = np.asarray([e1, np.cross(e1, t), t])
        return self.m[0] @ basis, self.m[1] @ basis

    def lateral(self, t) -> np.ndarray | None:
        if self.reference is None:
            return None
        v = np.cross(t, self.reference)
        n = float(np.linalg.norm(v))
        return v / n if n > 1e-6 else None


def _off(e1, want) -> float:
    """Angle between two directions as undirected lines: a reference the path passes through turns the lateral
    round by half a turn, which is no twist of the solid."""
    return math.atan2(float(np.linalg.norm(np.cross(e1, want))), abs(float(e1 @ want)))


def _tangents(leg: _Leg, ts) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Points, their derivatives, unit tangents and the tangents' derivatives at ``ts`` of a curve leg."""
    p, d1, d2 = leg.fn(ts)
    speed = np.linalg.norm(d1, axis=1)
    if speed.min() < 1e-9 * speed.max():
        raise SweepUnsupported("a path that stands still at a point")
    t = d1 / speed[:, None]
    return p, d1, t, (d2 - t * np.sum(t * d2, axis=1)[:, None]) / speed[:, None]


def _transported(p, t, e1) -> np.ndarray:
    """``e1`` carried along the samples without twist (double reflection, as ``sweep_frames`` does)."""
    from ada.geom.sweep_frames import rotation_minimising_frames

    return rotation_minimising_frames(p, t, e1)[0]


def _curve_table(leg: _Leg, frames: _Frames, e1, shear0, shear1, tol: float, extent: float):
    """Follow a curve leg: ``(nodes, values, derivatives)`` with origin, profile x and y (each 3) per node, close
    enough that the cubic between the nodes stays within ``tol``. Also the frame it ends with."""
    nodes = np.asarray(leg.nodes, dtype=float)
    lo, hi = float(nodes[0]), float(nodes[-1])
    while True:
        h = np.diff(nodes)
        grid = np.concatenate([(nodes[:-1, None] + h[:, None] * np.arange(4) / 4.0).ravel(), nodes[-1:]])
        p, dp, t, dt = _tangents(leg, grid)
        follows = frames.reference is not None
        if follows:
            lat = np.cross(t, frames.reference)
            n = np.linalg.norm(lat, axis=1)[:, None]
            follows = bool(n.min() > 1e-3)
        if follows:
            dlat = np.cross(dt, frames.reference)
            e = lat / n
            de = (dlat - e * np.sum(e * dlat, axis=1)[:, None]) / n
            if float(e[0] @ e1) < 0.0:
                e, de = -e, -de
            # What the profile came in with is turned into the reference's direction over the leg.
            roll = math.atan2(float(np.cross(e[0], e1) @ t[0]), float(e[0] @ e1))
            if abs(roll) > 1e-9:
                a = (roll * (hi - grid) / (hi - lo))[:, None]
                side, dside = np.cross(t, e), np.cross(dt, e) + np.cross(t, de)
                rate = -roll / (hi - lo)
                e, de = (
                    np.cos(a) * e + np.sin(a) * side,
                    np.cos(a) * de + np.sin(a) * dside + rate * (np.cos(a) * side - np.sin(a) * e),
                )
        else:
            e = _transported(p, t, e1)
            de = -t * np.sum(e * dt, axis=1)[:, None]
        up, dup = np.cross(e, t), np.cross(de, t) + np.cross(e, dt)
        values, slopes = [p], [dp]
        s = ((grid - lo) / (hi - lo))[:, None]
        for i in range(2):
            a, b, c = frames.m[i]
            # The mitre's lean fades out over the leg: the section slides along the path, on its own surface.
            c = c + shear0[i] * (1.0 - s) + shear1[i] * s
            dc = (shear1[i] - shear0[i]) / (hi - lo)
            values.append(a * e + b * up + c * t)
            slopes.append(a * de + b * dup + c * dt + dc * t)
        v, d = np.stack(values, axis=1), np.stack(slopes, axis=1)  # (grid, 3 vectors, 3)
        v0, v1, d0, d1 = v[:-1:4], v[4::4], d[:-1:4], d[4::4]
        err = np.zeros(len(h))
        for k in (1, 2, 3):
            x = k / 4.0
            hh = h[:, None, None]
            cubic = (
                (1 + 2 * x) * (1 - x) ** 2 * v0
                + x * (1 - x) ** 2 * hh * d0
                + x * x * (3 - 2 * x) * v1
                + x * x * (x - 1) * hh * d1
            )
            gap = np.linalg.norm(cubic - v[k::4], axis=2)
            err = np.maximum(err, gap[:, 0] + extent * (gap[:, 1] + gap[:, 2]))
        bad = err > tol
        if not bad.any():
            return (nodes, v[::4], d[::4]), e[-1]
        if len(nodes) > _MAX_INTERVALS:
            raise SweepUnsupported("a path too rough to follow within the tolerance")
        nodes = np.sort(np.concatenate([nodes, 0.5 * (nodes[:-1] + nodes[1:])[bad]]))


# --------------------------------------------------------------------------- #
# The shell
# --------------------------------------------------------------------------- #
@dataclass
class _Ring:
    """The profile placed in space: profile point (u, v) lies at ``o + u x + v y``."""

    o: np.ndarray
    x: np.ndarray
    y: np.ndarray
    loops: list[list[_Seg]]
    points: list[list[Point]] = field(default_factory=list)
    edges: list[list[cu.EdgeCurve]] = field(default_factory=list)

    def at(self, p) -> np.ndarray:
        return self.o + p[0] * self.x + p[1] * self.y

    def along(self, d) -> np.ndarray:
        return d[0] * self.x + d[1] * self.y

    def finish(self) -> None:
        if self.points:
            return
        self.points = [[Point(*self.at(s.a)) for s in segs] for segs in self.loops]
        for segs, pts in zip(self.loops, self.points):
            row = []
            for j, s in enumerate(segs):
                row.append(cu.EdgeCurve(pts[j], pts[(j + 1) % len(pts)], *self._curve(s)))
            self.edges.append(row)

    def _curve(self, s: _Seg):
        if s.kind == "line":
            return None, True
        if s.kind == "spline":
            n = s.spline.mapped(self.at)
            return _bspline_curve(n.degree, n.cps, n.weights, n.knots), True
        a, b = s.radius * self.x, s.radius * self.y
        normal = np.cross(a, b)
        centre = self.at(s.centre)
        la, lb = float(np.linalg.norm(a)), float(np.linalg.norm(b))
        if abs(la - lb) <= 1e-9 * la and abs(float(a @ b)) <= 1e-9 * la * lb:
            return cu.Circle(_placement(centre, normal, self.along(s.a - s.centre)), la), s.sweep > 0
        # An affine image of a circle: its main axes come from the vectors' singular values.
        u, sv, _ = np.linalg.svd(np.column_stack([a, b]), full_matrices=False)
        return cu.Ellipse(_placement(centre, normal, u[:, 0]), float(sv[0]), float(sv[1])), s.sweep > 0


def _oe(ec: cu.EdgeCurve, forward: bool) -> cu.OrientedEdge:
    a, b = (ec.start, ec.end) if forward else (ec.end, ec.start)
    return cu.OrientedEdge(a, b, edge_element=ec, orientation=forward)


class _Builder:
    def __init__(self):
        self.faces: list[list[su.AdvancedFace]] = []  # per loop
        self.caps: list[su.AdvancedFace] = []

    def side(self, a: _Ring, b: _Ring, leg: _Leg) -> None:
        """The faces between two rings."""
        a.finish(), b.finish()
        for li, segs in enumerate(a.loops):
            while len(self.faces) <= li:
                self.faces.append([])
            n = len(segs)
            tracks = [self._track(a, b, li, j, leg) for j in range(n)]
            for j, seg in enumerate(segs):
                k = (j + 1) % n
                edges = [_oe(a.edges[li][j], True)]
                if tracks[k] is not None:
                    edges.append(_oe(tracks[k], True))
                edges.append(_oe(b.edges[li][j], False))
                if tracks[j] is not None:
                    edges.append(_oe(tracks[j], False))
                if leg.kind == "arc" and tracks[j] is None and tracks[k] is None and seg.kind == "line":
                    continue  # on the axis: it sweeps nothing
                surface, same = self._surface(a, b, li, j, leg)
                bound = su.FaceBound(cu.EdgeLoop(edges), True)
                self.faces[li].append(su.AdvancedFace([bound], surface, same))

    def cap(self, ring: _Ring, outward, *, end: bool) -> None:
        ring.finish()
        bounds = []
        for edges in ring.edges:
            oes = [_oe(e, True) for e in edges] if end else [_oe(e, False) for e in reversed(edges)]
            bounds.append(su.FaceBound(cu.EdgeLoop(oes), True))
        normal = np.cross(ring.x, ring.y)
        normal = normal if float(normal @ outward) > 0 else -normal
        plane = su.Plane(_placement(_vec(ring.points[0][0]), normal, ring.x))
        self.caps.append(su.AdvancedFace(bounds, plane, True))

    # -- the edge a profile corner sweeps ----------------------------------- #
    def _track(self, a: _Ring, b: _Ring, li: int, j: int, leg: _Leg) -> cu.EdgeCurve | None:
        p, q = a.points[li][j], b.points[li][j]
        if leg.kind in ("line", "ruled"):
            return cu.EdgeCurve(p, q, None, True)
        if leg.kind == "arc":
            v = _vec(p)
            foot = leg.centre + float((v - leg.centre) @ leg.axis) * leg.axis
            r = float(np.linalg.norm(v - foot))
            if r <= 1e-9 * max(1e-30, float(np.linalg.norm(a.x)) * _extent(a.loops)):
                b.points[li][j] = p
                return None
            return cu.EdgeCurve(p, q, cu.Circle(_placement(foot, leg.axis, v - foot), r), True)
        cps, knots = self._path_cps(leg)
        s = a.loops[li][j].a
        return cu.EdgeCurve(p, q, _bspline_curve(3, cps[:, 0] + s[0] * cps[:, 1] + s[1] * cps[:, 2], None, knots), True)

    @staticmethod
    def _path_cps(leg: _Leg) -> tuple[np.ndarray, np.ndarray]:
        """Control points (n, 3 vectors, 3) and full knots of the cubic through the leg's table."""
        nodes, v, d = leg.table
        h = np.diff(nodes)[:, None, None] / 3.0
        cps = np.empty((2 * len(nodes), *v.shape[1:]))
        cps[0], cps[-1] = v[0], v[-1]
        cps[1:-1:2] = v[:-1] + h * d[:-1]
        cps[2:-1:2] = v[1:] - h * d[1:]
        return cps, np.concatenate([nodes[:1].repeat(4), nodes[1:-1].repeat(2), nodes[-1:].repeat(4)])

    # -- the surface a profile segment sweeps ------------------------------- #
    def _surface(self, a: _Ring, b: _Ring, li: int, j: int, leg: _Leg):
        seg, other = a.loops[li][j], b.loops[li][j]
        mid2, dir2 = seg.middle()
        mid, tangent = a.at(mid2), a.along(dir2)
        if leg.kind == "curve":
            cps, knots = self._path_cps(leg)
            n = seg.nurbs()
            rows = (
                cps[None, :, 0] + n.cps[:, 0, None, None] * cps[None, :, 1] + n.cps[:, 1, None, None] * cps[None, :, 2]
            )
            weights = np.repeat(n.weights[:, None], len(cps), axis=1) if n.rational else None
            return _bspline_surface(n, 3, knots, rows, weights), True
        if leg.kind == "arc":
            return self._revolved(a, seg, leg, mid, tangent)
        if leg.kind == "ruled":
            return self._ruled(a, b, seg, other)
        outward = np.cross(tangent, leg.t0)
        if seg.kind == "line":
            return su.Plane(_placement(a.at(seg.a), outward, tangent)), True
        if seg.kind == "arc":
            x, y = (v - float(v @ leg.t0) * leg.t0 for v in (a.x, a.y))
            if abs(float(x @ x) - float(y @ y)) < 1e-6 and abs(float(x @ y)) < 1e-6:
                c = a.at(seg.centre)
                radial = (mid - c) - float((mid - c) @ leg.t0) * leg.t0
                first = seg.a - seg.centre
                place = _placement(c, leg.t0, first[0] * x + first[1] * y)
                r = seg.radius * float(np.linalg.norm(x))
                return su.CylindricalSurface(place, r), float(radial @ outward) > 0
        return self._ruled(a, b, seg, other)

    def _revolved(self, a: _Ring, seg: _Seg, leg: _Leg, mid, tangent):
        c, k = leg.centre, leg.axis

        def split(p):  # height on the axis, radial vector
            h = float((p - c) @ k)
            return h, p - c - h * k

        def rho(p) -> float:
            return float(np.linalg.norm(split(p)[1]))

        p, q = a.at(seg.a), a.at(seg.b)
        size = max(rho(p), rho(q), rho(mid), float(np.linalg.norm(q - p)))
        far = p if rho(p) >= rho(q) else q
        if max(rho(p), rho(q)) < 1e-9 * size:
            far = mid
        ref = split(far)[1]
        outward = np.cross(tangent, np.cross(k, split(mid)[1]))
        # The segment's plane holds the axis for a profile square to the path; only then are these exact.
        side = np.cross(k, _unit(ref))
        flat = max(abs(float((x - c) @ side)) for x in (p, q, mid)) < 1e-7 * size
        if seg.kind == "line" and flat:
            (hp, _), (hq, _), rp, rq = split(p), split(q), rho(p), rho(q)
            if abs(hq - hp) < 1e-9 * size:
                return su.Plane(_placement(c + hp * k, outward, ref)), True
            if abs(rq - rp) < 1e-9 * size:
                place = _placement(c + hp * k, k, ref)
                return su.CylindricalSurface(place, rp), float(split(mid)[1] @ outward) > 0
            # Radius grows along the cone's own axis; stated where it is largest.
            axis = k if (rq - rp) * (hq - hp) > 0 else -k
            place = _placement(c + split(far)[0] * k, axis, ref)
            cone = su.ConicalSurface(place, rho(far), math.atan2(abs(rq - rp), abs(hq - hp)))
            return cone, float(split(mid)[1] @ outward) > 0
        if seg.kind == "arc" and flat and _is_similar(a):
            centre = a.at(seg.centre)
            r = seg.radius * float(np.linalg.norm(a.x))
            h, radial = split(centre)
            major = float(np.linalg.norm(radial))
            same = float((mid - centre) @ outward) > 0
            if major < 1e-9 * size:
                return su.SphericalSurface(_placement(centre, k, ref), r), same
            if major > r * (1.0 + 1e-9) and float(radial @ ref) > 0:
                return su.ToroidalSurface(_placement(c + h * k, k, radial), major, r), same
        n = seg.nurbs().mapped(a.at)
        curve = _bspline_curve(n.degree, n.cps, n.weights, n.knots)
        # Its own normal is (along the path) x (along the segment), the reverse of the outward one.
        return su.SurfaceOfRevolution(curve, None, _axis1(c, k)), False

    def _ruled(self, a: _Ring, b: _Ring, s: _Seg, t: _Seg):
        """Straight lines from each point of segment ``s`` on ``a`` to its partner on ``t`` on ``b``."""
        if s.kind == "line" and t.kind == "line":
            p, q, r, w = a.at(s.a), a.at(s.b), b.at(t.a), b.at(t.b)
            normal = np.cross(q - p, r - p) + np.cross(w - r, w - q)
            size = max(float(np.linalg.norm(v)) for v in (q - p, r - p, w - p))
            normal = _unit(normal)
            if max(abs(float((v - p) @ normal)) for v in (q, r, w)) < 1e-9 * size:
                return su.Plane(_placement(p, normal, q - p)), True
        elif s.kind == "arc" and t.kind == "arc":
            cone = self._coaxial(a, b, s, t)
            if cone is not None:
                return cone
        if "spline" in (s.kind, t.kind):
            n, m = s.nurbs(), t.nurbs()
        elif s.kind == t.kind == "line":
            n, m = s.nurbs(), t.nurbs()
        else:
            n, m = s.nurbs(cubic=True), t.nurbs(cubic=True)
        lo, hi = m.span
        same_knots = len(n.knots) == len(m.knots) and n.degree == m.degree
        if same_knots:
            scaled = (m.knots - lo) / (hi - lo) * (n.span[1] - n.span[0]) + n.span[0]
            same_knots = bool(np.allclose(n.knots, scaled, atol=1e-9 * (n.span[1] - n.span[0])))
        if not same_knots:
            raise SweepUnsupported("two end profiles whose outlines do not correspond")
        rows = np.stack([[a.at(p) for p in n.cps], [b.at(p) for p in m.cps]], axis=1)
        weights = np.column_stack([n.weights, m.weights])
        return _bspline_surface(n, 1, np.array([0.0, 0.0, 1.0, 1.0]), rows, weights), True

    @staticmethod
    def _coaxial(a: _Ring, b: _Ring, s: _Seg, t: _Seg):
        """The cylinder or cone between two arcs over the same angles about one axis, or None."""
        ca, cb = a.at(s.centre), b.at(t.centre)
        axis, height = cb - ca, float(np.linalg.norm(cb - ca))
        if height <= 0.0 or not (_is_similar(a) and _is_similar(b)):
            return None
        axis = axis / height
        ua, ub = a.along(s.a - s.centre), b.along(t.a - t.centre)
        ra, rb = float(np.linalg.norm(ua)), float(np.linalg.norm(ub))
        square = max(abs(float(axis @ _unit(v))) for v in (a.x, a.y, b.x, b.y)) < 1e-9
        if not square or abs(s.sweep - t.sweep) > 1e-9 or np.linalg.norm(ua / ra - ub / rb) > 1e-9:
            return None
        same = s.sweep > 0
        if float(np.cross(a.x, a.y) @ axis) < 0:
            same = not same
        if abs(ra - rb) < 1e-12 * max(ra, rb):
            return su.CylindricalSurface(_placement(ca, axis, ua), ra), same
        big, rmax, grows = (cb, rb, axis) if rb > ra else (ca, ra, -axis)
        return su.ConicalSurface(_placement(big, grows, ua), rmax, math.atan2(abs(ra - rb), height)), same

    def result(self, closed: bool, approximated: bool) -> SweptShell:
        if not closed:
            return SweptShell(su.ClosedShell([f for fs in self.faces for f in fs] + self.caps), [], approximated)
        outer, *voids = self.faces  # without caps nothing joins the voids to the outside
        return SweptShell(su.ClosedShell(outer), [su.ClosedShell(v) for v in voids], approximated)


def _axis1(c, k):
    from ada.geom.placement import Axis1Placement

    return Axis1Placement(Point(*c), Direction(*k))


def _is_similar(r: _Ring) -> bool:
    """Whether the ring shows the profile undistorted: its circles are circles."""
    lx, ly = float(np.linalg.norm(r.x)), float(np.linalg.norm(r.y))
    return abs(lx - ly) < 1e-6 * lx and abs(float(r.x @ r.y)) < 1e-6 * lx * ly


def _extent(loops: list[list[_Seg]]) -> float:
    """The largest distance of the profile from its origin or across, whichever is more."""
    p = np.vstack([s.outline() for s in loops[0]])
    return max(float(np.linalg.norm(p, axis=1).max()), float(np.ptp(p, axis=0).max()))


def _sweep(loops: list[list[_Seg]], pieces: list[tuple], frames: _Frames) -> SweptShell:
    """The profile carried along the path."""
    legs = _legs(pieces)
    extent = _extent(loops)
    n = len(legs)

    size = max(float(np.linalg.norm(lg.p1 - legs[0].p0)) for lg in legs)
    closed = n > 1 and np.linalg.norm(legs[-1].p1 - legs[0].p0) < 1e-9 * size
    e1 = _first_frame(legs, frames)

    # Corners: joint i lies between leg i and the next one. (tangent in, tangent out, unit bisector)
    corners: dict[int, tuple] = {}
    for i in range(n if closed else n - 1):
        t_in, t_out = legs[i].t1, legs[(i + 1) % n].t0
        turn = math.atan2(float(np.linalg.norm(np.cross(t_in, t_out))), float(t_in @ t_out))
        if turn > math.radians(MAX_MITRE_DEG):
            raise SweepUnsupported("a path that turns back on itself at a corner")
        if turn > 1e-9:
            corners[i] = (t_in, t_out, _unit(t_in + t_out))

    def shear(x_y, t, joint) -> np.ndarray:
        """How far x and y slide along ``t`` to lie in the joint's bisecting plane."""
        if joint not in corners:
            return np.zeros(2)
        b = corners[joint][2]
        return np.asarray([-float(v @ b) / float(t @ b) for v in x_y])

    rings: list[_Ring] = []
    approximated = False
    start_e1 = e1
    for i, leg in enumerate(legs):
        xy0 = frames.vectors(e1, leg.t0)
        rigid = _stays_rigid(leg, frames, e1)
        lean0 = shear(xy0, leg.t0, (i - 1) % n if (i or closed) else None)
        end = _carried(leg, e1) if leg.kind != "curve" else None
        lean1 = shear(frames.vectors(end, leg.t1), leg.t1, i) if end is not None else np.zeros(2)
        lean = extent * float(max(np.abs(lean0).max(), np.abs(lean1).max()))
        bow = leg.curvature * lean * lean
        if leg.kind == "arc" and rigid and bow > EXACT_TOLERANCE * extent:
            rigid = False
        if leg.kind == "curve" or not rigid:
            leg = legs[i] = leg.as_curve()
            tol = SMOOTH_TOLERANCE * extent
            for _ in range(2):  # the lean at the far end depends on the frame the leg ends with
                leg.table, end = _curve_table(leg, frames, e1, lean0, lean1, tol, extent)
                again = shear(frames.vectors(end, leg.t1), leg.t1, i)
                if np.allclose(again, lean1, atol=1e-12):
                    break
                lean1 = again
            lean = extent * float(max(np.abs(lean0).max(), np.abs(lean1).max()))
            if leg.curvature * lean * lean > tol:
                raise SweepUnsupported("a sharp corner at the end of a curved part of the path")
            approximated = True
        if i == 0:
            x, y = (v + s * leg.t0 for v, s in zip(xy0, lean0))
            rings.append(_Ring(leg.p0, x, y, loops))
        x, y = (v + s * leg.t1 for v, s in zip(frames.vectors(end, leg.t1), lean1))
        rings.append(_Ring(leg.p1, x, y, loops))
        if leg.table is not None:  # the rings are what the neighbours share: end on them exactly
            for k, r in ((0, rings[-2]), (-1, rings[-1])):
                leg.table[1][k] = [r.o, r.x, r.y]
        e1 = _turned(end, leg.t1, corners[i][1]) if i in corners else end

    if closed:
        if max(np.linalg.norm(e1 - start_e1) * extent, 0.0) > 1e-6 * extent:
            raise SweepUnsupported("a closed path the profile does not come back round unturned")
        rings[-1] = rings[0]

    hand = float(np.cross(rings[0].x, rings[0].y) @ legs[0].t0) > 0
    oriented = [_oriented(segs, (li == 0) == hand) for li, segs in enumerate(loops)]
    for r in rings:
        r.loops = oriented

    build = _Builder()
    for i, leg in enumerate(legs):
        a, b = rings[i], rings[i + 1]
        _check_leg(leg, a, b, extent)
        build.side(a, b, leg)
    if not closed:
        build.cap(rings[0], -legs[0].t0, end=False)
        build.cap(rings[-1], legs[-1].t1, end=True)
    return build.result(closed, approximated)


def _check_leg(leg: _Leg, a: _Ring, b: _Ring, extent: float) -> None:
    """Refuse a leg the profile folds over on: too short for its mitres, or bent tighter than the profile."""
    pts = np.vstack([s.outline() for s in a.loops[0]])
    pa = a.o + pts[:, :1] * a.x + pts[:, 1:2] * a.y
    if leg.kind == "line":
        pb = b.o + pts[:, :1] * b.x + pts[:, 1:2] * b.y
        if float(((pb - pa) @ leg.t0).min()) <= 0.0:
            raise SweepUnsupported("a leg too short for the corners at its ends")
    elif leg.kind == "arc":
        out = leg.p0 - leg.centre
        if float(((pa - leg.centre) @ out).min()) < -1e-9 * extent * float(np.linalg.norm(out)):
            raise SweepUnsupported("a bend tighter than the profile is wide")
    else:
        nodes, v, _ = leg.table
        p, _, t, dt = _tangents(leg, nodes)
        speed = np.linalg.norm(leg.fn(nodes)[1], axis=1)
        bend = dt / speed[:, None]  # curvature vector: a point beyond its centre runs backwards
        off = v[:, 1, None] * pts[None, :, :1] + v[:, 2, None] * pts[None, :, 1:2]
        if float(np.einsum("npk,nk->np", off, bend).max()) >= 1.0:
            raise SweepUnsupported("a path bent tighter than the profile is wide")


def _first_frame(legs: list[_Leg], frames: _Frames) -> np.ndarray:
    """``e1`` at the start: as given, or the reference's where the path first has one, carried back."""
    t0 = legs[0].t0
    if frames.start is not None:
        e = frames.start - float(frames.start @ t0) * t0
        return _unit(e)
    if frames.reference is None:
        for lg in legs:
            if lg.kind == "arc":  # in the bend's plane, so that a pipe's halves meet along its symmetry
                e = lg.p0 - lg.centre
                break
        else:
            return _any_normal(t0)
        e = e - float(e @ t0) * t0
        return _unit(e) if np.linalg.norm(e) > 1e-6 * np.linalg.norm(lg.p0 - lg.centre) else _any_normal(t0)
    e = guess = _any_normal(t0)
    for i, lg in enumerate(legs):
        for t, at in ((lg.t0, e), (lg.t1, None)):
            if at is None:
                at = _carried(lg, e)
            want = frames.lateral(t)
            if want is not None:
                roll = math.atan2(float(np.cross(at, want) @ t), float(at @ want))
                return _rotated(guess, t0, roll)
        e = at
        if i + 1 < len(legs):
            e = _turned(e, lg.t1, legs[i + 1].t0)
    return guess


def _carried(leg: _Leg, e1) -> np.ndarray:
    """``e1`` at the leg's end, carried along it without twist."""
    if leg.kind == "line":
        return e1
    if leg.kind == "arc":
        return _rotated(e1, leg.axis, leg.angle)
    ts = np.linspace(leg.nodes[0], leg.nodes[-1], 257)
    p, _, t, _ = _tangents(leg, ts)
    return _transported(p, t, e1)[-1]


def _stays_rigid(leg: _Leg, frames: _Frames, e1) -> bool:
    """Whether the reference asks for nothing but the profile carried along a line or an arc as it is."""
    if frames.reference is None or leg.kind == "curve":
        return True
    fractions = (0.0,) if leg.kind == "line" else (0.0, 0.31, 0.5, 0.77, 1.0)
    for f in fractions:
        turn = (lambda v: v) if leg.kind == "line" else (lambda v, f=f: _rotated(v, leg.axis, f * leg.angle))
        want = frames.lateral(turn(leg.t0))
        if want is not None and _off(turn(e1), want) > 1e-6:
            return False
    return True


# --------------------------------------------------------------------------- #
# The solids
# --------------------------------------------------------------------------- #
def _fixed_reference_sweep(s: so.FixedReferenceSweptAreaSolid) -> SweptShell:
    from ada.geom.sweep_frames import swept_area_is_planar_2d

    alignment = isinstance(s.directrix, cu.GradientCurve)
    pieces = curve_pieces(s.directrix)
    reference = _vec(s.fixed_reference) if s.fixed_reference is not None else np.array([0.0, 0.0, 1.0])
    parametric = getattr(s.swept_area, "outer_curve", None) is None

    if s.precomputed_frames is not None:
        _, dir_x, dir_y = (np.asarray(a, dtype=float) for a in s.precomputed_frames)
        frames = _carried_frames(_legs(pieces)[0].t0, dir_x[0], dir_y[0])
        _check_stations(pieces, frames, s.precomputed_frames)
        return _sweep(_profile_loops(s.swept_area), pieces, frames)
    if alignment:
        o, x, y, z = _frame(s.position)
        rot = np.column_stack([x, y, z])
        # Profile x is up and y the lateral (directrix_frames).
        frames = _Frames([[0, 1, 0], [1, 0, 0]], reference=rot @ reference)
        return _sweep(_profile_loops(s.swept_area), placed_pieces(pieces, rot, o), frames)
    if parametric or swept_area_is_planar_2d(s.swept_area):
        # Profile x is the lateral and y up (general_directrix_frames).
        return _sweep(_profile_loops(s.swept_area), pieces, _Frames([[1, 0, 0], [0, 1, 0]], reference=reference))

    # A profile that lies in space at the start of the path: state it in its own plane, and carry that.
    pts = np.vstack([_piece_points(p) for p in curve_pieces(s.swept_area.outer_curve)])
    q = np.roll(pts, -1, axis=0)
    normal = _unit(np.cross(pts - pts[0], q - pts[0]).sum(axis=0))
    legs = _legs(pieces)
    if float(normal @ legs[0].t0) < 0:
        normal = -normal
    if float(normal @ legs[0].t0) < 1e-6:
        raise SweepUnsupported("a profile that lies along its path")
    x = _any_normal(normal)
    y = np.cross(normal, x)
    o = legs[0].p0
    if np.abs((pts - pts[0]) @ normal).max() > 1e-6 * float(np.ptp(pts, axis=0).max()):
        raise SweepUnsupported("a profile that is not flat")
    # Off the start point along the path the section keeps its own place: its plane need not hold that point.
    lift = float((pts[0] - o) @ normal) / float(legs[0].t0 @ normal)
    if abs(lift) > 1e-9 * max(1.0, float(np.ptp(pts, axis=0).max())):
        raise SweepUnsupported("a profile that does not start where its path does")

    def to2d(p):
        return np.array([float((p - o) @ x), float((p - o) @ y), 0.0])

    return _sweep(_profile_loops(s.swept_area, to2d), pieces, _carried_frames(legs[0].t0, x, y))


def _piece_points(p: tuple) -> np.ndarray:
    if p[0] == "line":
        return p[1][None]
    if p[0] == "arc":
        return np.asarray(p[1:3])
    if p[0] == "spline":
        return p[1].derivatives(np.linspace(*p[1].span, 9)[:-1])[0]
    raise SweepUnsupported("an outline that is neither lines, arcs nor B-splines")


def _carried_frames(t, x, y) -> _Frames:
    """Frames that start with the profile's axes ``x`` and ``y`` and carry them along rigidly."""
    e1 = x - float(x @ t) * t
    e1 = _unit(e1) if np.linalg.norm(e1) > 1e-9 else _any_normal(t)
    basis = np.asarray([e1, np.cross(e1, t), t])
    return _Frames([basis @ x, basis @ y], start=e1)


def _check_stations(pieces, frames: _Frames, stations) -> None:
    """Refuse given frames that turn the profile otherwise than carrying it along does."""
    origins, dir_x, _ = (np.asarray(a, dtype=float) for a in stations)
    legs = _legs(pieces)
    e1 = _first_frame(legs, frames)
    for i, lg in enumerate(legs):
        end = _carried(lg, e1)
        for p, t, e in ((lg.p0, lg.t0, e1), (lg.p1, lg.t1, end)):
            k = int(np.linalg.norm(origins - p, axis=1).argmin())
            corner = i + 1 < len(legs) and float(lg.t1 @ legs[i + 1].t0) < 1.0 - 1e-6
            corner = corner or (i > 0 and float(legs[i - 1].t1 @ lg.t0) < 1.0 - 1e-6)
            if corner or np.linalg.norm(origins[k] - p) > 1e-6 * max(1.0, float(np.ptp(origins, axis=0).max())):
                continue
            x = frames.vectors(e, t)[0]
            if _off(_unit(x), _unit(dir_x[k])) > 1e-3:
                raise SweepUnsupported("given frames that twist the profile along the path")
        e1 = _turned(end, lg.t1, legs[i + 1].t0) if i + 1 < len(legs) else end


def _filleted(points, radius: float) -> list[tuple]:
    """A polyline with an arc of ``radius`` in each corner."""
    pts = [_vec(p) for p in points]
    pieces: list[tuple] = []
    at = pts[0]
    for a, b, c in zip(pts[:-2], pts[1:-1], pts[2:]):
        u, v = _unit(a - b), _unit(c - b)
        half = 0.5 * math.acos(max(-1.0, min(1.0, float(u @ v))))
        if math.pi / 2 - half < 1e-9:
            continue
        cut = radius / math.tan(half)
        if cut > min(np.linalg.norm(at - b), np.linalg.norm(c - b)) * (1.0 + 1e-9):
            raise SweepUnsupported("a fillet longer than the leg it rounds")
        m = _unit(u + v)
        mid = b + (radius / math.sin(half) - radius) * m
        pieces += _line_piece(at, b + cut * u) + _arc_piece(b + cut * u, mid, b + cut * v)
        at = b + cut * v
    return pieces + _line_piece(at, pts[-1])


def _swept_disk(s: so.SweptDiskSolid) -> SweptShell:
    if s.fillet_radius and isinstance(s.directrix, cu.PolyLine):
        pieces = _filleted(s.directrix.points, float(s.fillet_radius))
    else:
        pieces = curve_pieces(s.directrix)
    radii = [float(s.radius)] + ([float(s.inner_radius)] if s.inner_radius else [])
    loops = [_loop(cu.Circle(Axis2Placement3D(), r), lambda p: p) for r in radii]
    return _sweep(loops, pieces, _Frames([[1, 0, 0], [0, -1, 0]]))


def _revolved_area(s: so.RevolvedAreaSolid) -> SweptShell:
    o, x, y, _ = _frame(s.position)
    loops = _profile_loops(s.swept_area)
    c, k = _vec(s.axis.location), _unit(_vec(s.axis.axis))
    angle = math.radians(float(s.angle))
    if angle < 0:
        k, angle = -k, -angle
    if angle <= 0 or angle > 2.0 * math.pi * (1.0 + 1e-9):
        raise SweepUnsupported(f"a revolve by {s.angle} degrees")
    closed = angle > 2.0 * math.pi * (1.0 - 1e-9)
    angle = min(angle, 2.0 * math.pi)

    first = _Ring(o, x, y, loops)
    pts = np.vstack([seg.outline() for seg in loops[0]])
    rel = o + pts[:, :1] * x + pts[:, 1:2] * y - c
    travel = np.cross(k, rel) @ np.cross(x, y)  # along the profile's normal; its sign is the side of the axis
    size = float(np.abs(rel).max())
    if float(travel.max()) > 1e-7 * size and float(travel.min()) < -1e-7 * size:
        raise SweepUnsupported("a profile that crosses the axis it is revolved about")
    hand = float(travel.max()) > -float(travel.min())
    if max(abs(float(travel.max())), abs(float(travel.min()))) < 1e-9 * size:
        raise SweepUnsupported("a profile revolved in its own plane")
    first.loops = [_oriented(segs, (li == 0) == hand) for li, segs in enumerate(loops)]

    # At most half a turn a face; less where a curve runs from the axis to the axis. Half a turn of such a face
    # is bounded by the two halves of one great circle, which readers do not tell from the other side of it.
    def on_axis(p) -> bool:
        rel = first.at(p) - c
        return float(np.linalg.norm(rel - float(rel @ k) * k)) < 1e-9 * size

    poles = any(s.kind != "line" and on_axis(s.a) and on_axis(s.b) for segs in loops for s in segs)
    n = max(1, math.ceil(angle / (math.pi / 2.0 if poles else math.pi) - 1e-9))
    rings = [first]
    for i in range(1, n + 1):
        a = i * angle / n
        rings.append(_Ring(c + _rotated(o - c, k, a), _rotated(x, k, a), _rotated(y, k, a), first.loops))
    if closed:
        rings[-1] = first
    build = _Builder()
    normal = np.cross(x, y) * (1.0 if hand else -1.0)
    for i in range(n):
        build.side(rings[i], rings[i + 1], _Leg("arc", rings[i].o, rings[i + 1].o, centre=c, axis=k, angle=angle / n))
    if not closed:
        build.cap(rings[0], -normal, end=False)
        build.cap(rings[-1], _rotated(normal, k, angle), end=True)
    return build.result(closed, False)


def _tapered(s: so.ExtrudedAreaSolidTapered) -> SweptShell:
    for area, name in ((s.swept_area, "swept_area"), (s.end_swept_area, "end_swept_area")):
        so.reject_degenerate_section(area, name)
    o, x, y, z = _frame(s.position)
    d = _vec(so.resolve_extrusion_direction(s.extruded_direction))
    if d[2] <= 1e-9:
        raise SweepUnsupported("an extrusion that does not leave its profile's plane upwards")
    start, end = _profile_loops(s.swept_area), _profile_loops(s.end_swept_area)
    if [len(a) for a in start] != [len(b) for b in end]:
        raise SweepUnsupported("two end profiles whose outlines do not correspond")
    a = _Ring(o, x, y, [_oriented(segs, li == 0) for li, segs in enumerate(start)])
    top = o + float(s.depth) * (d[0] * x + d[1] * y + d[2] * z)
    b = _Ring(top, x, y, [_oriented(segs, li == 0) for li, segs in enumerate(end)])
    build = _Builder()
    build.side(a, b, _Leg("ruled", a.o, b.o))
    build.cap(a, -z, end=False)
    build.cap(b, z, end=True)
    return build.result(False, False)


def extrusion_to_shell(s: so.ExtrudedAreaSolid) -> SweptShell:
    """The exact shell of a plain extrusion, for a writer without an entity of its own for one."""
    return swept_solid_to_shell(
        so.ExtrudedAreaSolidTapered(s.swept_area, s.position, s.depth, s.extruded_direction, s.swept_area)
    )


_BUILDERS = {
    so.FixedReferenceSweptAreaSolid: _fixed_reference_sweep,
    so.SweptDiskSolid: _swept_disk,
    so.RevolvedAreaSolid: _revolved_area,
    so.ExtrudedAreaSolidTapered: _tapered,
}


def is_swept_solid(solid) -> bool:
    return type(solid) in _BUILDERS


def swept_solid_to_shell(solid) -> SweptShell | None:
    """The shell of a swept solid, exact or within :data:`SMOOTH_TOLERANCE`; None for a geometry that is not one
    (a plain extrusion included: writers have that natively). Raises :class:`SweepUnsupported`."""
    build = _BUILDERS.get(type(solid))
    if build is None:
        return None
    try:
        return build(solid)
    except (ValueError, ZeroDivisionError, np.linalg.LinAlgError) as exc:
        raise SweepUnsupported(f"{type(exc).__name__}: {exc}") from exc
