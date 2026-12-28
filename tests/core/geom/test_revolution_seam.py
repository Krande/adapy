"""The generatrix of a surface of revolution is turned away from the face, and nowhere else."""

from __future__ import annotations

import math

import numpy as np
import pytest

import ada.geom.curves as cu
import ada.geom.surfaces as su
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point
from ada.geom.revolution_seam import with_seam_off_the_face

#: The axis stands on (1, 2, 0) along z; the generatrix goes from radius 2 at the bottom to 3 at z = 1.
AT = np.array([1.0, 2.0, 0.0])


def _on(r, z, degrees):
    a = math.radians(degrees)
    return Point(*(AT + (r * math.cos(a), r * math.sin(a), z)))


def _spline(points):
    n, form, spec = len(points), cu.BSplineCurveFormEnum.UNSPECIFIED, cu.KnotType.UNSPECIFIED
    return cu.BSplineCurveWithKnots(n - 1, points, form, False, False, [n, n], [0.0, 1.0], spec)


def _meridian(degrees):
    return _spline([_on(2, 0, degrees), _on(2.2, 0.6, degrees), _on(3, 1, degrees)])


def _surface(generatrix):
    return su.SurfaceOfRevolution(generatrix, Axis1Placement(Point(*AT), Direction(0, 0, 1)))


def _arc(r, z, start, end):
    """An edge from ``start`` to ``end`` degrees, clockwise when that is less."""
    circle = cu.Circle(Axis2Placement3D(Point(*(AT + (0, 0, z))), Direction(0, 0, 1), Direction(0, 1, 0)), r)
    return cu.EdgeCurve(_on(r, z, start), _on(r, z, end), circle, end > start)


def _bounds(start, end):
    side0, side1 = (cu.EdgeCurve(_on(2, 0, a), _on(3, 1, a), _meridian(a), True) for a in (start, end))
    edges = [(_arc(2, 0, start, end), True), (side1, True), (_arc(3, 1, end, start), True), (side0, False)]
    loop = cu.EdgeLoop([cu.OrientedEdge(*((e.start, e.end) if f else (e.end, e.start)), e, f) for e, f in edges])
    return [su.FaceBound(loop, True)]


def _seam(surface):
    points = np.array(surface.swept_curve.sample(9)) - AT
    angles = np.degrees(np.unwrap(np.arctan2(points[:, 1], points[:, 0])))
    assert np.ptp(angles) < 1e-9
    assert np.hypot(points[:, 0], points[:, 1])[[0, -1]] == pytest.approx([2.0, 3.0], abs=1e-12)
    assert points[[0, -1], 2] == pytest.approx([0.0, 1.0], abs=1e-12)
    return angles[0] % 360.0


@pytest.mark.parametrize("off", [0.0, 1e-13, -1e-13, 0.1, -0.1], ids=str)
@pytest.mark.parametrize(("start", "end"), [(0, 45), (170, 230), (-30, 60), (90, 270), (10, 350)])
def test_the_seam_goes_opposite_the_middle_of_the_face(start, end, off):
    for generatrix in (start + off, end + off, 0.5 * (start + end)):
        turned = with_seam_off_the_face(_surface(_meridian(generatrix)), _bounds(start, end))
        away = (_seam(turned) - 0.5 * (start + end)) % 360.0
        assert away == pytest.approx(180.0, abs=1e-6)


def test_a_seam_clear_of_the_face_stays():
    surface = _surface(_meridian(200.0))
    assert with_seam_off_the_face(surface, _bounds(0, 45)) is surface


def test_a_face_of_the_full_turn_keeps_its_seam():
    surface = _surface(_meridian(0.0))
    side = cu.EdgeCurve(_on(2, 0, 0), _on(3, 1, 0), _meridian(0.0), True)
    rings = [_arc(2, 0, 0, 0), _arc(3, 1, 0, 0)]
    edges = [(rings[0], True), (side, True), (rings[1], False), (side, False)]
    loop = cu.EdgeLoop([cu.OrientedEdge(e.start, e.end, e, f) for e, f in edges])
    assert with_seam_off_the_face(surface, [su.FaceBound(loop, True)]) is surface


def test_a_face_between_two_meridians_keeps_its_seam():
    """From pole to pole nothing says on which side of its two edges the face is."""

    def half(a):
        return _spline([_on(0, 0, a), _on(1, 0.5, a), _on(0, 1, a)])

    surface = _surface(half(0.0))
    a, b = (cu.EdgeCurve(_on(0, 0, d), _on(0, 1, d), half(d), True) for d in (0.0, 90.0))
    loop = cu.EdgeLoop([cu.OrientedEdge(a.start, a.end, a, True), cu.OrientedEdge(b.end, b.start, b, False)])
    assert with_seam_off_the_face(surface, [su.FaceBound(loop, True)]) is surface


def test_a_line_through_the_axis_keeps_its_place():
    """It generates both sides of the axis, half a turn apart."""
    surface = _surface(cu.Line(_on(2, 0, 0), Direction(1, 0, 1)))
    assert with_seam_off_the_face(surface, _bounds(0, 45)) is surface


def test_a_line_and_a_circle_are_turned():
    line = with_seam_off_the_face(_surface(cu.Line(_on(2, 0, 0), Direction(0, 0, 1))), _bounds(0, 90)).swept_curve
    assert tuple(line.pnt) == pytest.approx(tuple(_on(2, 0, 225)), abs=1e-12)
    assert tuple(line.dir) == pytest.approx((0, 0, 1), abs=1e-12)

    place = Axis2Placement3D(_on(3, 0, 0), Direction(0, 1, 0), Direction(1, 0, 0))
    circle = with_seam_off_the_face(_surface(cu.Circle(place, 1.0)), _bounds(0, 90)).swept_curve
    s = math.sqrt(0.5)
    assert circle.radius == 1.0
    assert tuple(circle.position.location) == pytest.approx(tuple(_on(3, 0, 225)), abs=1e-12)
    assert tuple(circle.position.axis) == pytest.approx((s, -s, 0), abs=1e-12)
    assert tuple(circle.position.ref_direction) == pytest.approx((-s, -s, 0), abs=1e-12)


@pytest.mark.parametrize("reference", [None, Direction(1, 0, 0)], ids=["none", "along_the_axis"])
@pytest.mark.parametrize("ellipse", [False, True], ids=["circles", "one_ellipse"])
@pytest.mark.parametrize(("start", "end"), [(0, 45), (170, 230)])
def test_an_axis_along_the_reference_direction(start, end, ellipse, reference):
    """The arcs run about x, which is also where a reference direction points that is not stated."""

    def on(r, x, degrees):
        a = math.radians(degrees)
        return Point(x, r * math.cos(a), r * math.sin(a))

    def meridian(degrees):
        return _spline([on(2, 0, degrees), on(3, 1, degrees)])

    def arc(r, x, a, b, oval=False):
        place = Axis2Placement3D(Point(x, 0, 0), Direction(1, 0, 0), reference)
        curve = cu.Ellipse(place, r, r) if oval else cu.Circle(place, r)
        return cu.EdgeCurve(on(r, x, a), on(r, x, b), curve, b > a)

    sides = [cu.EdgeCurve(on(2, 0, a), on(3, 1, a), meridian(a), True) for a in (start, end)]
    edges = [(arc(2, 0, start, end), True), (sides[1], True), (arc(3, 1, end, start, ellipse), True), (sides[0], False)]
    loop = cu.EdgeLoop([cu.OrientedEdge(*((e.start, e.end) if f else (e.end, e.start)), e, f) for e, f in edges])
    axis = Axis1Placement(Point(0, 0, 0), Direction(1, 0, 0))

    for seam in (start, end):
        turned = with_seam_off_the_face(su.SurfaceOfRevolution(meridian(seam), axis), [su.FaceBound(loop, True)])
        for _, y, z in turned.swept_curve.sample(5):
            away = (math.degrees(math.atan2(z, y)) - 0.5 * (start + end)) % 360.0
            assert away == pytest.approx(180.0, abs=1e-6)


NAN = (math.nan, 0.0, 0.0)


@pytest.mark.parametrize("where", ["edge", "arc", "generatrix", "axis"])
def test_what_is_not_a_number_leaves_the_surface_as_it_is(where):
    surface, bounds = _surface(_meridian(0.0)), _bounds(0, 45)
    edges = bounds[0].bound.edge_list
    if where == "edge":
        edges[1].edge_element = cu.EdgeCurve(NAN, _on(3, 1, 45), None, True)
    elif where == "arc":
        edges[0].edge_element.edge_geometry.position.location = NAN
    elif where == "generatrix":
        surface.swept_curve = cu.Line(_on(2, 0, 0), (0.0, 0.0, 0.0))
    else:
        surface.axis_position.axis = (0.0, 0.0, 0.0)
    assert with_seam_off_the_face(surface, bounds) is surface
