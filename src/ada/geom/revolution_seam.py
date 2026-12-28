"""Where a surface of revolution begins, seen from a face on it.

The angle of a surface of revolution counts from its generatrix and jumps by a full turn there: the seam. When a
border of the face lies on it, the last digit of a coordinate says whether an edge begins at 0 or just short of a full
turn. A CAD kernel that reads the face from a file can then take it the long way round, and gives a solid it calls valid
with a wrong volume. The surface is the same whichever of its meridians generates it, so one is stated that is far
from the face.
"""

from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

import ada.geom.curves as cu
import ada.geom.surfaces as su
from ada.geom.direction import Direction
from ada.geom.points import Point

#: The seam stays where it is when it is this far from the face, in radians; a face that leaves less than twice this
#: free has no better place for it.
CLEAR = 0.01
#: How far a generatrix may lie beside a plane through the axis, in radians as seen from the axis.
_ONE_ANGLE = 1e-4
#: Angles closer than this are one place.
_SAME = 1e-6
_SAMPLES = 65


def with_seam_off_the_face(surface: su.SurfaceOfRevolution, bounds) -> su.SurfaceOfRevolution:
    """``surface`` with its generatrix turned to the middle of the angle that a face with these ``bounds`` leaves free;
    as it is where the generatrix is clear of the face already, or the free angle cannot be told."""
    axis = _Axis(surface.axis_position)
    generatrix = _curve_points(surface.swept_curve)
    if not _all_known([generatrix, axis.at, axis.z]):
        return surface
    seams = axis.angles(generatrix)
    if len(seams) == 0:
        return surface
    seam = float(seams[len(seams) // 2])
    if np.abs(_wrapped(seams - seam)).max() > _ONE_ANGLE:
        return surface  # it runs through the axis, or beside it: a point's own angle is not the surface's
    lines = [pts for b in bounds for pts in _bound_points(b.bound)]
    if not lines or not _all_known(lines):
        return surface
    gap = _free_angle([np.unwrap(a) for a in map(axis.angles, lines) if len(a)])
    if gap is None:
        return surface
    start, width = gap
    if width < 2.0 * CLEAR or CLEAR <= (seam - start) % (2.0 * math.pi) <= width - CLEAR:
        return surface
    turned = axis.turned(surface.swept_curve, start + 0.5 * width - seam)
    return replace(surface, swept_curve=turned)


class _Axis:
    def __init__(self, position):
        self.at = _vec(position.location)
        self.z = _unit(_vec((0, 0, 1) if position.axis is None else position.axis))
        self.x = _unit(np.cross(self.z, (1.0, 0.0, 0.0) if abs(self.z[0]) < 0.9 else (0.0, 1.0, 0.0)))
        self.y = np.cross(self.z, self.x)

    def angles(self, pts) -> np.ndarray:
        """About the axis, without the points that lie on it."""
        d = np.atleast_2d(pts) - self.at
        x, y = d @ self.x, d @ self.y
        r = np.hypot(x, y)
        off = r > 1e-6 * max(1e-30, float(np.ptp(np.atleast_2d(pts), axis=0).max()), float(r.max()))
        return np.arctan2(y[off], x[off])

    def turned(self, curve, angle: float):
        c, s = math.cos(angle), math.sin(angle)

        def turn(v):
            return v * c + np.cross(self.z, v) * s + self.z * float(self.z @ v) * (1.0 - c)

        def point(p):
            return Point(*(self.at + turn(_vec(p) - self.at)))

        def direction(d, default):
            return Direction(*turn(_vec(default if d is None else d)))

        if isinstance(curve, cu.BSplineCurveWithKnots):
            return replace(curve, control_points_list=[point(p) for p in curve.control_points_list])
        if isinstance(curve, cu.Line):
            return cu.Line(point(curve.pnt), direction(curve.dir, None))
        place = curve.position
        place = replace(
            place,
            location=point(place.location),
            axis=direction(place.axis, (0, 0, 1)),
            ref_direction=direction(place.ref_direction, (1, 0, 0)),
        )
        return replace(curve, position=place)


def _vec(p) -> np.ndarray:
    return np.array([float(c) for c in p], dtype=float)


def _unit(v) -> np.ndarray:
    """NaN for a vector without a direction, which makes what is worked out from it unknown."""
    length = float(np.linalg.norm(v))
    return v / length if 0.0 < length < math.inf else np.full(3, math.nan)


def _all_known(points) -> bool:
    """Whether there are numbers for all of them: a point that is not one must not pass for a point on the axis."""
    return all(pts is not None and bool(np.isfinite(pts).all()) for pts in points)


def _wrapped(a):
    return (a + math.pi) % (2.0 * math.pi) - math.pi


def _free_angle(spans: list[np.ndarray]) -> tuple[float, float] | None:
    """Start and width of the one angle no edge reaches into. None if there is none, or several: with nothing but two
    meridians for a border the face can be on either side of them."""
    full = 2.0 * math.pi
    ranges = sorted((float(a.min()) % full, float(np.ptp(a))) for a in spans)
    if not ranges:
        return None
    gaps, reach = [], ranges[0][0]
    for start, width in [*ranges, (ranges[0][0] + full, 0.0)]:
        if start - reach > _SAME:
            gaps.append((reach, start - reach))
        reach = max(reach, start + width)
    # A range that runs past the full turn covers the beginning again.
    over = reach - full
    gaps = [(max(at, over), at + width - max(at, over)) for at, width in gaps]
    gaps = [g for g in gaps if g[1] > _SAME]
    return gaps[0] if len(gaps) == 1 else None


def _conic_points(curve, t) -> np.ndarray:
    c, x, y, a, b = _conic(curve)
    return c + a * np.cos(t)[:, None] * x + b * np.sin(t)[:, None] * y


def _conic(curve):
    a, b = (curve.radius,) * 2 if isinstance(curve, cu.Circle) else (curve.semi_axis1, curve.semi_axis2)
    place = curve.position
    z = _unit(_vec((0, 0, 1) if place.axis is None else place.axis))
    ref = _vec((1, 0, 0) if place.ref_direction is None else place.ref_direction)
    x = ref - z * float(ref @ z)
    if np.linalg.norm(x) <= 1e-9 * np.linalg.norm(ref):
        # Along the axis it gives no direction. STEP has y then for an axis along x.
        y = np.array([0.0, 1.0, 0.0] if abs(z[1]) < 0.9 else [0.0, 0.0, 1.0])
        x = y - z * float(y @ z)
    x = _unit(x)
    return _vec(place.location), x, np.cross(z, x), float(a), float(b)


def _curve_points(curve) -> np.ndarray | None:
    """Points along a whole curve. None for a kind that is not turned here."""
    if isinstance(curve, cu.BSplineCurveWithKnots):
        try:
            return np.asarray(curve.sample(_SAMPLES), dtype=float)
        except ValueError:
            return None
    if isinstance(curve, (cu.Circle, cu.Ellipse)):
        return _conic_points(curve, np.linspace(0.0, 2.0 * math.pi, _SAMPLES))
    if isinstance(curve, cu.Line):
        # Both ways, as it has no ends: one that leans towards the axis goes through it.
        p, d = _vec(curve.pnt), _unit(_vec(curve.dir))
        reach = 1e3 * (1.0 + float(np.abs(p).max()))
        return np.array([p - reach * d, p, p + reach * d])
    return None


def _bound_points(loop) -> list:
    """Points along every edge of a loop, None for an edge of an unknown kind."""
    if isinstance(loop, cu.VertexLoop):
        return [_vec(loop.loop_vertex)[None]]
    if isinstance(loop, cu.PolyLoop):
        pts = [_vec(p) for p in loop.polygon]
        return [np.linspace(a, b, _SAMPLES) for a, b in zip(pts, pts[1:] + pts[:1])]
    if not isinstance(loop, cu.EdgeLoop):
        return [None]
    return [_edge_points(getattr(oe, "edge_element", oe)) for oe in loop.edge_list]


def _edge_points(edge) -> np.ndarray | None:
    if not isinstance(edge, cu.EdgeCurve):
        return None
    a, b, curve = _vec(edge.start), _vec(edge.end), edge.edge_geometry
    if curve is None or isinstance(curve, cu.Line):
        return np.linspace(a, b, _SAMPLES)
    if isinstance(curve, (cu.Circle, cu.Ellipse)):
        c, x, y, ra, rb = _conic(curve)
        if not (ra > 0.0 and rb > 0.0):
            return None
        t0, t1 = (math.atan2(float((p - c) @ y) / rb, float((p - c) @ x) / ra) for p in (a, b))
        turn = (t1 - t0 if edge.same_sense else t0 - t1) % (2.0 * math.pi)
        if float(np.linalg.norm(b - a)) <= 1e-9 * ra:
            turn = 2.0 * math.pi
        return _conic_points(curve, np.linspace(t0, t0 + (turn if edge.same_sense else -turn), _SAMPLES))
    # The whole of a spline, of which the edge may run a part
    return _curve_points(curve) if isinstance(curve, cu.BSplineCurveWithKnots) else None
