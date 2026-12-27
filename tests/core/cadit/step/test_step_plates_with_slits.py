"""A plate whose outline runs back along itself is one solid in STEP: a slit joins a hole to the outer edge, or a hole
to a hole, in one loop, and a fin goes out along a curve and straight back.

Every plate is written by both writers, with its loop in both directions and from several starting corners, and a CAD
kernel reads the file: one valid solid with the volume, the centre and the number of faces worked out by hand. The same
faces go to IFC."""

from __future__ import annotations

import math

import pytest

import ada
import ada.geom.curves as cu
import ada.geom.surfaces as su
from ada.cad import active_backend
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.loop_slits import loops_without_slits
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.geom.primitive_brep import _circle_arc_bspline, face_to_thick_shell

T = 0.02


def _circle(x, y, r):
    return cu.Circle(Axis2Placement3D(Point(x, y, 0), Direction(0, 0, 1), Direction(1, 0, 0)), r)


def _spline(*poles, knots=(0.0, 1.0)):
    degree = len(poles) - 1
    return cu.BSplineCurveWithKnots(
        degree=degree,
        control_points_list=[Point(x, y, 0) for x, y in poles],
        curve_form=cu.BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=False,
        self_intersect=False,
        knot_multiplicities=[degree + 1, degree + 1],
        knots=list(knots),
        knot_spec=cu.KnotType.UNSPECIFIED,
    )


def _loop(outline, turn=0, reverse=False):
    """The loop through the corners of ``outline``, each ``(x, y)`` or, with the curve to the next corner and whether it
    runs that way, ``(x, y, curve, along)``."""
    outline = outline[turn:] + outline[:turn]
    edges = []
    for a, b in zip(outline, outline[1:] + outline[:1]):
        p, q = Point(a[0], a[1], 0), Point(b[0], b[1], 0)
        curve, along = a[2:] if len(a) > 2 else (cu.Line(p, Direction(*(q - p))), True)
        if reverse:
            p, q, along = q, p, not along
        edge = cu.EdgeCurve(p, q, edge_geometry=curve, same_sense=along)
        edges.append(cu.OrientedEdge(p, q, edge_element=edge, orientation=True))
    return cu.EdgeLoop(edges[::-1] if reverse else edges)


def _face(outlines, turn=0, reverse=False):
    plane = su.Plane(Axis2Placement3D(Point(0, 0, 0), Direction(0, 0, 1), Direction(1, 0, 0)))
    loops = [_loop(o, turn % len(o), reverse) for o in outlines]
    return su.AdvancedFace([su.FaceBound(loop, True) for loop in loops], plane, not reverse)


def _box(x, y, w, h):
    """A hole, clockwise from its lower left corner."""
    return [(x, y), (x, y + h), (x + w, y + h), (x + w, y)]


def _round_hole(x, y, r, *angles):
    """A clockwise round hole as arcs of one circle, from ``angles[0]`` by way of the others."""
    circle = _circle(x, y, r)
    return [(x + r * math.cos(a), y + r * math.sin(a), circle, False) for a in angles]


# A plate of 2 by 1, and what is cut out of it: (area, x, y) of each hole.
A, B, C, D = (0, 0), (2, 0), (2, 1), (0, 1)
SQUARE = _box(0.5, 0.4, 0.2, 0.2)
SQUARE_CUT = (0.04, 0.6, 0.5)
OTHER = _box(1.2, 0.4, 0.2, 0.2)
OTHER_CUT = (0.04, 1.3, 0.5)
BOW = _spline((0.5, 0), (0.7, 0.2), (0.5, 0.4))
# The same curve from its middle on, and up to it.
BOW_LOW, BOW_HIGH = _spline((0.5, 0), (0.6, 0.1), (0.6, 0.2)), _spline((0.6, 0.2), (0.6, 0.3), (0.5, 0.4))
RING = _circle(0.5, 0.2, 0.2)
FIN = _spline((2, 0.4), (1.7, 0.3), (1.5, 0.8))
OUT_FIN = _spline((2, 0.4), (2.3, 0.3), (2.5, 0.8))
Q = math.pi / 2

# name: (outer loop, inner loops, what is cut out, side faces)
PLATES = {
    "one_slit": ([A, (0.5, 0), *SQUARE, (0.5, 0.4), (0.5, 0), B, C, D], [], [SQUARE_CUT], 9),
    "slit_from_a_corner": ([A, *SQUARE, (0.5, 0.4), A, B, C, D], [], [SQUARE_CUT], 8),
    "slit_to_the_middle_of_an_edge": (
        [A, (0.6, 0), (0.6, 0.4), *SQUARE, (0.6, 0.4), (0.6, 0), B, C, D],
        [],
        [SQUARE_CUT],
        10,
    ),
    "slit_divided_differently": (
        [A, (0.5, 0), (0.5, 0.1), (0.5, 0.3), *SQUARE, (0.5, 0.4), (0.5, 0.22), (0.5, 0), B, C, D],
        [],
        [SQUARE_CUT],
        9,
    ),
    # The slit and a side of the hole, or of the plate, are one edge on one of the two ways.
    "slit_in_one_with_the_hole": ([A, (0.5, 0), *SQUARE[1:], (0.5, 0.4), (0.5, 0), B, C, D], [], [SQUARE_CUT], 9),
    # The lower right quarter is missing. No corner is there twice: up the outline, the slit and the hole in one edge.
    "slit_in_one_with_the_outline": (
        [A, (1, 0), (1, 0.6), (1.2, 0.6), (1.2, 0.4), (1, 0.4), (1, 0.2), (2, 0.2), C, D],
        [],
        [(0.2, 1.5, 0.1), (0.04, 1.1, 0.5)],
        10,
    ),
    "way_back_off_by_less_than_the_tolerance": (
        [A, (0.5, 0), *SQUARE, (0.5 + 1e-7, 0.4), (0.5 + 1e-7, 0), B, C, D],
        [],
        [SQUARE_CUT],
        9,
    ),
    "two_slits": (
        [A, (0.5, 0), *SQUARE, (0.5, 0.4), (0.5, 0), (1.2, 0), *OTHER, (1.2, 0.4), (1.2, 0), B, C, D],
        [],
        [SQUARE_CUT, OTHER_CUT],
        14,
    ),
    "hole_to_hole": (
        [
            A,
            (0.5, 0),
            *SQUARE[:3],
            (0.7, 0.4),
            OTHER[0],
            *OTHER[1:],
            OTHER[0],
            (0.7, 0.4),
            (0.5, 0.4),
            (0.5, 0),
            B,
            C,
            D,
        ],
        [],
        [SQUARE_CUT, OTHER_CUT],
        13,
    ),
    "slit_between_holes_inside": (
        [A, B, C, D],
        [[*SQUARE[:3], (0.7, 0.4), *OTHER, OTHER[0], (0.7, 0.4)]],
        [SQUARE_CUT, OTHER_CUT],
        12,
    ),
    "round_hole": (
        [A, (0.5, 0), *_round_hole(0.5, 0.5, 0.2, -Q, math.pi, Q, 0), (0.5, 0.3), (0.5, 0), B, C, D],
        [],
        [(math.pi * 0.04, 0.5, 0.5)],
        9,  # an arc is not joined to the next one without its parameters
    ),
    "round_hole_in_one_edge": (
        [A, (0.5, 0), *_round_hole(0.5, 0.5, 0.2, -Q), (0.5, 0.3), (0.5, 0), B, C, D],
        [],
        [(math.pi * 0.04, 0.5, 0.5)],
        6,
    ),
    "slit_along_an_arc": (
        [
            A,
            (0.5, 0, RING, True),
            (0.7, 0.2, RING, True),
            *SQUARE,
            (0.5, 0.4, RING, False),
            (0.5 + 0.2 * math.cos(1), 0.2 + 0.2 * math.sin(1), RING, False),
            (0.5 + 0.2 * math.cos(-1), 0.2 + 0.2 * math.sin(-1), RING, False),
            (0.5, 0),
            B,
            C,
            D,
        ],
        [],
        [SQUARE_CUT],
        9,
    ),
    "slit_along_a_spline": (
        [A, (0.5, 0, BOW, True), *SQUARE, (0.5, 0.4, BOW, False), (0.5, 0), B, C, D],
        [],
        [SQUARE_CUT],
        9,
    ),
    "slit_back_along_two_splines": (
        [A, (0.5, 0, BOW, True), *SQUARE, (0.5, 0.4, BOW_HIGH, False), (0.6, 0.2, BOW_LOW, False), (0.5, 0), B, C, D],
        [],
        [SQUARE_CUT],
        9,
    ),
    "fin_along_a_spline": ([A, B, (2, 0.4, FIN, True), (1.5, 0.8, FIN, False), (2, 0.4), C, D], [], [], 5),
    "fin_outwards": ([A, B, (2, 0.4, OUT_FIN, True), (2.5, 0.8, OUT_FIN, False), (2, 0.4), C, D], [], [], 5),
    "fin_and_slit": (
        [A, (0.5, 0), *SQUARE, (0.5, 0.4), (0.5, 0), B, (2, 0.4, FIN, True), (1.5, 0.8, FIN, False), (2, 0.4), C, D],
        [],
        [SQUARE_CUT],
        10,
    ),
}


def _read_back(tmp_path, writer, face):
    a = ada.Assembly("a") / (ada.Part("p") / ada.PlateCurved("plate", Geometry("plate", face), T))
    stats = a.to_stp(tmp_path / "a.stp", writer=writer)
    backend = active_backend()
    shapes = backend.read_step_shapes((tmp_path / "a.stp").read_bytes(), "M")
    return stats, backend, [s for d in shapes for s in backend.solids(d.shape)]


@pytest.mark.adacpp
@pytest.mark.parametrize("writer", ["occ", "stream"])
@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("name", list(PLATES))
def test_a_plate_with_a_slit_or_a_fin_is_one_solid(tmp_path, name, reverse, writer):
    outer, inner, cut, sides = PLATES[name]
    area = 2.0 - sum(c[0] for c in cut)
    centre = [(2.0 * at - sum(c[0] * c[k] for c in cut)) / area for k, at in ((1, 1.0), (2, 0.5))]
    for turn in {0, 2, len(outer) // 2, len(outer) - 1}:
        stats, backend, solids = _read_back(tmp_path, writer, _face([outer, *inner], turn, reverse))
        assert stats == {"emitted": 1, "skipped": 0}
        assert len(solids) == 1 and backend.is_valid(solids[0])
        assert backend.volume(solids[0]) == pytest.approx(area * T, rel=1e-6)
        assert list(backend.center_of_mass(solids[0]))[:2] == pytest.approx(centre, abs=1e-6)
        assert len(backend.faces(solids[0])) == 2 + sides


@pytest.mark.adacpp
@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
@pytest.mark.parametrize("name", ["one_slit", "slit_divided_differently", "fin_along_a_spline"])
def test_a_plate_with_a_slit_or_a_fin_in_ifc(tmp_path, name, writer):
    """The faces of the plate were read back as an open set of faces, in which there is no solid."""
    from ada.cadit.ifc.write.native_ifc_writer import native_ifc_writer_available
    from ada.cadit.step.write.cut_solids import shell_solid

    if writer == "native" and not native_ifc_writer_available():
        pytest.skip("adacpp without the native IFC writer")
    outer, inner, cut, sides = PLATES[name]
    a = ada.Assembly("a") / (ada.Part("p") / ada.PlateCurved("plate", Geometry("plate", _face([outer, *inner])), T))
    a.to_ifc(tmp_path / "a.ifc", writer=writer)

    (plate,) = ada.from_ifc(tmp_path / "a.ifc").get_all_physical_objects()

    shell, backend = plate.solid_geom().geometry, active_backend()
    assert isinstance(shell, su.ClosedShell) and len(shell.cfs_faces) == 2 + sides
    assert [len(f.bounds) for f in shell.cfs_faces].count(1 + len(cut)) == (2 if cut else 2 + sides)
    solid = shell_solid(shell, backend)  # of what was read: the kernel's cache goes by the GUID both plates have
    assert solid is not None and backend.is_valid(solid)
    assert backend.volume(solid) == pytest.approx((2.0 - sum(c[0] for c in cut)) * T, rel=1e-6)


@pytest.mark.adacpp
@pytest.mark.parametrize("writer", ["occ", "stream"])
def test_a_slit_on_a_curved_surface(tmp_path, writer):
    """A quarter of a cylinder with a slit along an arc of it, the way back in two edges."""
    r, h = 1.0, 0.4

    def at(a, y):
        return Point(r * math.sin(a), y, r * math.cos(a) - r)

    def ring(y):
        return cu.Circle(Axis2Placement3D(Point(0, y, -r), Direction(0, 1, 0), Direction(0, 0, 1)), r)

    arc = _circle_arc_bspline(ring(0.0), at(-0.7, 0), at(0.7, 0), True)
    surface = su.RationalBSplineSurfaceWithKnots(
        u_degree=2,
        v_degree=1,
        control_points_list=[[p, Point(p[0], 1.0, p[2])] for p in arc.control_points_list],
        surface_form=su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=arc.knot_multiplicities,
        v_multiplicities=[2, 2],
        u_knots=arc.knots,
        v_knots=[0.0, 1.0],
        knot_spec=cu.KnotType.UNSPECIFIED,
        weights_data=[[w, w] for w in arc.weights_data],
    )
    hole = [(0.2, h), (0.0, h), (0.0, 0.6), (0.2, 0.6), (0.2, h)]
    corners = [(-0.5, 0), (0.5, 0), (0.5, h), *hole, (0.35, h), (0.5, h), (0.5, 1), (-0.5, 1)]
    edges = []
    for (a, y), (b, z) in zip(corners, corners[1:] + corners[:1]):
        p, q = at(a, y), at(b, z)
        curve, along = (cu.Line(p, Direction(*(q - p))), True) if a == b else (ring(y), b > a)
        edge = cu.EdgeCurve(p, q, edge_geometry=curve, same_sense=along)
        edges.append(cu.OrientedEdge(p, q, edge_element=edge, orientation=True))
    face = su.AdvancedFace([su.FaceBound(cu.EdgeLoop(edges), True)], surface, True)

    stats, backend, solids = _read_back(tmp_path, writer, face)

    assert stats == {"emitted": 1, "skipped": 0}
    assert len(solids) == 1 and backend.is_valid(solids[0])
    # The thickness goes along z, so the volume is the area seen along z times it.
    assert backend.volume(solids[0]) == pytest.approx((2 * math.sin(0.5) - 0.2 * math.sin(0.2)) * T, rel=1e-6)
    assert len(backend.faces(solids[0])) == 2 + 9


NARROW = 1e-4
KEPT = {
    "plain": [A, B, C, D],
    "touching_in_a_corner": [A, (1, 0), (0.8, 0.5), (1.2, 0.5), (1, 0), B, C, D],
    "a_slit_with_a_width": [A, (0.5, 0), *SQUARE, (0.5 + NARROW, 0.4), (0.5 + NARROW, 0), B, C, D],
    "back_along_another_curve": [A, B, (2, 0.4, FIN, True), (1.5, 0.8), (2, 0.4), C, D],
    "bridge": [A, (0.5, 0), (0.5, 0.5), (1, 0.5), (1, 0), B, C, (1, 1), (1, 0.5), (0.5, 0.5), (0.5, 1), D],
    "hole_beside_the_plate": [A, (0.5, 0), (0.5, -0.4), (0.7, -0.4), (0.7, -0.2), (0.5, -0.2), (0.5, 0), B, C, D],
}


@pytest.mark.parametrize("name", list(KEPT))
def test_other_loops_stay_as_they_are(name):
    loop = _loop(KEPT[name]).edge_list
    ((kept,),) = loops_without_slits([loop], (0, 0, 1))
    assert kept is loop


def test_curves_stay_what_they_are():
    """Only ends are new: the arcs of a hole are arcs of the same circle."""
    outer = PLATES["round_hole"][0]
    ((edge, hole),) = loops_without_slits([_loop(outer).edge_list], (0, 0, 1))
    assert len(edge) == 5 and all(isinstance(e.edge_element.edge_geometry, cu.Line) for e in edge)
    assert len(hole) == 4 and all(e.edge_element.edge_geometry is outer[2][2] for e in hole)


def test_the_faces_of_an_outline_without_a_slit_are_the_same(monkeypatch):
    from ada.geom import loop_slits

    face = _face([[A, B, C, D], _box(0.5, 0.4, 0.2, 0.2), _round_hole(1.3, 0.5, 0.2, 0, -Q, -2 * Q, -3 * Q)])
    new = face_to_thick_shell(face, (0, 0, 1), T)
    monkeypatch.setattr(loop_slits, "loops_without_slits", lambda loops, normal: [[loop] for loop in loops])
    assert repr(new) == repr(face_to_thick_shell(face, (0, 0, 1), T))
