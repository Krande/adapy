"""A curved plate with a thickness is a solid in STEP, one without is a face, and the result says which.

The plates lie on a cylinder about the y axis. The thickness is laid on along one direction, z at the middle, so the
volume of a plate is the area of its outline seen along z, times the thickness, and that is known exactly."""

from __future__ import annotations

import math

import pytest

import ada
import ada.geom.curves as cu
import ada.geom.surfaces as su
from ada.cad import active_backend
from ada.config import logger
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.geom.primitive_brep import _circle_arc_bspline

pytestmark = pytest.mark.adacpp

R, T = 2.0, 0.02
WRITERS = ["occ", "stream"]
# Outlines as (angle from z, y).
PLAIN = [(-0.4, 0.0), (0.4, 0.0), (0.4, 1.0), (-0.4, 1.0)]
HOLE = [(-0.1, 0.3), (-0.1, 0.6), (0.1, 0.6), (0.1, 0.3)]


def _toothed(n):
    """The plain outline with ``n`` notches in its far side: 4 n + 4 edges."""
    x = [-0.4 + 0.8 * i / (2 * n + 1) for i in range(2 * n + 2)]
    out = PLAIN[:2]
    for i in range(2 * n + 1, 0, -1):
        y = 1.0 if i % 2 else 0.8
        out = out + [(x[i], y), (x[i - 1], y)]
    return out


def _seen_area(outline):
    q = [(R * math.sin(a), y) for a, y in outline]
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(q, q[1:] + q[:1]))) / 2


def _on_cylinder(k, a, y):
    return Point(k * R * math.sin(a), k * y, k * R * (math.cos(a) - 1.0))


def _circle(k, y, ref=(0, 0, 1)):
    return cu.Circle(Axis2Placement3D(Point(0, k * y, -k * R), Direction(0, 1, 0), Direction(*ref)), k * R)


def _loop(outline, k):
    edges = []
    for (a, y), (b, z) in zip(outline, outline[1:] + outline[:1]):
        p, q = _on_cylinder(k, a, y), _on_cylinder(k, b, z)
        if a == b:
            curve, along = cu.Line(p, Direction(0, 1 if z > y else -1, 0)), True
        else:
            curve, along = _circle(k, y), b > a
        edge = cu.EdgeCurve(p, q, edge_geometry=curve, same_sense=along)
        edges.append(cu.OrientedEdge(p, q, edge_element=edge, orientation=True))
    return cu.EdgeLoop(edges)


def _face(outline=PLAIN, holes=(), k=1.0, surface=None):
    """The part of the cylinder inside ``outline``, the cylinder stated as the rational B-spline it is exactly."""
    if surface is None:
        arc = _circle_arc_bspline(_circle(k, -0.25), _on_cylinder(k, -0.7, -0.25), _on_cylinder(k, 0.7, -0.25), True)
        surface = su.RationalBSplineSurfaceWithKnots(
            u_degree=2,
            v_degree=1,
            control_points_list=[[p, Point(p[0], k * 1.5, p[2])] for p in arc.control_points_list],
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
    return su.AdvancedFace([su.FaceBound(_loop(o, k), True) for o in (outline, *holes)], surface, True)


def _arch():
    """A B-spline arch over the unit square, 0.15 high."""
    rows = [(0.0, 0.0), (0.5, 0.3), (1.0, 0.0)]
    surface = su.BSplineSurfaceWithKnots(
        u_degree=2,
        v_degree=1,
        control_points_list=[[Point(x, 0, z), Point(x, 1, z)] for x, z in rows],
        surface_form=su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=[3, 3],
        v_multiplicities=[2, 2],
        u_knots=[0.0, 1.0],
        v_knots=[0.0, 1.0],
        knot_spec=cu.KnotType.UNSPECIFIED,
    )

    def edge(p, q, y=None, along=True):
        if y is None:
            curve = cu.Line(p, Direction(*(q - p)))
        else:
            points = [Point(x, y, z) for x, z in rows]
            curve = cu.BSplineCurveWithKnots(
                degree=2,
                control_points_list=points,
                curve_form=cu.BSplineCurveFormEnum.UNSPECIFIED,
                closed_curve=False,
                self_intersect=False,
                knot_multiplicities=[3, 3],
                knots=[0.0, 1.0],
                knot_spec=cu.KnotType.UNSPECIFIED,
            )
        element = cu.EdgeCurve(p, q, edge_geometry=curve, same_sense=along)
        return cu.OrientedEdge(p, q, edge_element=element, orientation=True)

    a, b, c, d = Point(0, 0, 0), Point(1, 0, 0), Point(1, 1, 0), Point(0, 1, 0)
    loop = cu.EdgeLoop([edge(a, b, 0.0), edge(b, c), edge(c, d, 1.0, False), edge(d, a)])
    return su.AdvancedFace([su.FaceBound(loop, True)], surface, True)


FACES = {
    "cylinder": (lambda k: _face(k=k), _seen_area(PLAIN)),
    "hole": (lambda k: _face(holes=[HOLE], k=k), _seen_area(PLAIN) - _seen_area(HOLE)),
    "42_faces": (lambda k: _face(_toothed(9), k=k), _seen_area(_toothed(9))),
    "arch": (lambda k: _arch(), 1.0),
}


def _plate(face, t=T, name="plate", **kwargs):
    return ada.PlateCurved(name, Geometry(name, face), t, **kwargs)


def _written(tmp_path, writer, *objects, units="m"):
    """The stats, and the volumes in m3 of the solids a CAD kernel finds, all of them valid."""
    a = ada.Assembly("a", units=units) / (ada.Part("p", units=units) / list(objects))
    stats = a.to_stp(tmp_path / "a.stp", writer=writer)
    backend = active_backend()
    shapes = backend.read_step_shapes((tmp_path / "a.stp").read_bytes(), "M")
    solids = [s for d in shapes for s in backend.solids(d.shape)]
    assert all(backend.is_valid(s) for s in solids)
    return stats, sorted(backend.volume(s) for s in solids)


ALL_SOLID = {"emitted": 1, "skipped": 0}


def _all_shells(*names):
    return {"emitted": len(names), "skipped": 0, "shells": len(names), "shell_names": list(names)}


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("name", list(FACES))
def test_a_curved_plate_is_a_solid(tmp_path, name, writer):
    face, area = FACES[name]
    assert _written(tmp_path, writer, _plate(face(1.0))) == (ALL_SOLID, pytest.approx([area * T], rel=1e-6))


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("name", ["cylinder", "hole", "42_faces"])
def test_a_plate_in_millimetres(tmp_path, name, writer):
    face, area = FACES[name]
    plate = _plate(face(1000.0), T * 1000, units="mm")
    assert _written(tmp_path, writer, plate, units="mm") == (ALL_SOLID, pytest.approx([area * T], rel=1e-6))


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("k", [1.0, 1000.0])
def test_a_cut_goes_through_the_plate(tmp_path, writer, k):
    units = "m" if k == 1.0 else "mm"
    plate = _plate(_face(k=k), T * k, units=units)
    low, high = [(x * k, y * k, z * k) for x, y, z in ((-0.2, 0.2, -1), (0.1, 0.5, 1))]
    plate.add_boolean(ada.PrimBox("cut", low, high, units=units))
    want = (_seen_area(PLAIN) - 0.3 * 0.3) * T
    for _ in range(2):  # the cut is not kept in the shell the plate holds on to
        assert _written(tmp_path, writer, plate, units=units) == (ALL_SOLID, pytest.approx([want], rel=1e-6))
        plate.parent = None


@pytest.mark.parametrize("writer", WRITERS)
def test_a_plate_lies_where_it_is_placed(tmp_path, writer):
    placement = ada.Placement(origin=(5, 6, 7), xdir=(0, 1, 0), zdir=(0, 0, 1))
    _written(tmp_path, writer, _plate(_arch(), placement=placement))
    backend = active_backend()
    shapes = backend.read_step_shapes((tmp_path / "a.stp").read_bytes(), "M")
    (solid,) = [s for d in shapes for s in backend.solids(d.shape)]
    # x of the plate goes along y, y along -x
    assert list(backend.bbox(solid)) == pytest.approx([4, 6, 7, 5, 7, 7.15 + T], abs=1e-3)


@pytest.mark.parametrize("writer", WRITERS)
def test_faces_are_counted_as_shells(tmp_path, writer):
    """No thickness, or a surface no thickness is made for: a face is all there is to write."""
    cylinder = su.CylindricalSurface(Axis2Placement3D(Point(0, 0, -R), Direction(0, 1, 0), Direction(0, 0, -1)), R)
    objects = [
        ada.SurfaceCurved("no_thickness", Geometry("f", _face())),
        _plate(_face(surface=cylinder), name="no_solid_form"),
        _plate(_arch(), name="solid"),
    ]
    stats, volumes = _written(tmp_path, writer, *objects)
    assert stats == {**_all_shells("no_solid_form", "no_thickness"), "emitted": 3}
    assert volumes == pytest.approx([T], rel=1e-6)


@pytest.mark.parametrize("writer", WRITERS)
def test_a_shell_no_solid_is_found_in(tmp_path, writer, monkeypatch, caplog):
    from ada.cadit.step.write import cut_solids

    monkeypatch.setattr(cut_solids, "shell_solid", lambda *a, **k: None)
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level("WARNING", logger=logger.name):
        assert _written(tmp_path, writer, _plate(_arch())) == (_all_shells("plate"), [])
    assert "'plate' is written as a shell" in caplog.text


def test_a_body_of_its_own_goes_first(tmp_path):
    """The face extruded by the backend, and a body given from outside, are written as they are, cut where they are."""
    extruded = _plate(_arch(), extrude_as_solid=True, name="extruded")
    box = ada.PrimBox("b", (5, 0, 0), (6, 1, 1)).solid_occ()
    given = ada.PlateCurved.from_occ_face("given", box, T)
    cut = ada.PlateCurved.from_occ_face("cut", box, T)
    cut.add_boolean(ada.PrimBox("c", (5, 0, -1), (5.5, 1, 2)))
    want = active_backend().volume(extruded.solid_occ())

    stats, volumes = _written(tmp_path, "occ", extruded, given, cut)

    assert stats == {"emitted": 3, "skipped": 0}
    assert volumes == pytest.approx([want, 0.5, 1.0], rel=1e-6)


def test_the_geometry_of_a_plate_is_made_once(tmp_path, monkeypatch):
    from ada.api.plates import base_pl
    from ada.geom import primitive_brep

    calls = []
    real = primitive_brep.face_to_thick_shell
    monkeypatch.setattr(primitive_brep, "face_to_thick_shell", lambda *a, **k: calls.append(1) or real(*a, **k))
    flat = []
    solid_geom = base_pl.Plate.solid_geom
    monkeypatch.setattr(base_pl.Plate, "solid_geom", lambda self: flat.append(1) or solid_geom(self))
    objects = [_plate(_arch()), ada.Plate("flat", [(5, 0), (6, 0), (6, 1)], T)]
    stats, _ = _written(tmp_path, "occ", *objects)
    assert stats == {"emitted": 2, "skipped": 0}
    assert (len(calls), len(flat)) == (1, 1)


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("gap", [1e-8, 1e-6, 5e-6])
def test_edges_that_miss_each_other_in_a_corner(tmp_path, writer, gap):
    """Each of the two edges had a side face to a connector of its own there, and the shell was open between them."""
    face = _face(_toothed(9))
    loop = face.bounds[0].bound.edge_list
    old = loop[7].edge_element
    end = Point(old.end[0], old.end[1] + gap, old.end[2])
    missing = cu.EdgeCurve(old.start, end, edge_geometry=old.edge_geometry, same_sense=old.same_sense)
    loop[7] = cu.OrientedEdge(old.start, end, edge_element=missing, orientation=True)

    want = pytest.approx([_seen_area(_toothed(9)) * T], rel=1e-4)
    assert _written(tmp_path, writer, _plate(face)) == (ALL_SOLID, want)


@pytest.mark.parametrize("sense", [True, False])
@pytest.mark.parametrize("name", ["cylinder", "arch", "slit"])
def test_no_solid_is_inside_out(tmp_path, name, sense):
    """The kernel reads the shell of an outline with a slit in it as a solid of negative volume."""
    from ada.cadit.step.write.cut_solids import shell_solid

    slit = [*PLAIN[:2], (0.4, 0.3), (0.1, 0.3), (0.4, 0.3), *PLAIN[2:]]
    face = _face(slit) if name == "slit" else FACES[name][0](1.0)
    face = su.AdvancedFace(face.bounds, face.face_surface, sense)
    solid = shell_solid(_plate(face).solid_geom().geometry, active_backend(), thickened=True)
    assert name == "slit" or solid is not None
    assert solid is None or active_backend().volume(solid) > 0.0


def _flat(outline):
    points = [Point(x, y, 0) for x, y in outline]
    edges = []
    for p, q in zip(points, points[1:] + points[:1]):
        edge = cu.EdgeCurve(p, q, edge_geometry=cu.Line(p, Direction(*(q - p))), same_sense=True)
        edges.append(cu.OrientedEdge(p, q, edge_element=edge, orientation=True))
    plane = su.Plane(Axis2Placement3D(Point(0, 0, 0), Direction(0, 0, 1), Direction(1, 0, 0)))
    return su.AdvancedFace([su.FaceBound(cu.EdgeLoop(edges), True)], plane, True)


#: Detours from the side x = 1 of the unit square, out along a line and straight back.
FINS = {
    "outwards": [(1, 0.4), (1.3, 0.4), (1, 0.4)],
    "inwards": [(1, 0.4), (0.7, 0.4), (1, 0.4)],
    "back_in_two_steps": [(1, 0.4), (1.3, 0.4), (1.1, 0.4), (1, 0.4)],
    "out_in_two_steps": [(1, 0.4), (1.1, 0.4), (1.3, 0.4), (1, 0.4)],
    "round_a_corner": [(1, 0.4), (1.3, 0.4), (1.3, 0.6), (1.3, 0.4), (1, 0.4)],
    "two": [(1, 0.4), (1.3, 0.4), (1, 0.4), (1, 0.6), (0.8, 0.6), (1, 0.6)],
}


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize("fin", list(FINS))
@pytest.mark.parametrize("turn", [0, 2, 3])
def test_an_outline_with_a_fin_of_no_width(tmp_path, fin, writer, turn):
    """The side faces of the fin lie on each other: the plate came back with a second solid of no volume, with a
    cavity of none, or inside out."""
    outline = [(0, 0), (1, 0), *FINS[fin], (1, 1), (0, 1)]
    plate = _plate(_flat(outline[turn:] + outline[:turn]))
    assert _written(tmp_path, writer, plate) == (ALL_SOLID, pytest.approx([T], rel=1e-6))


@pytest.mark.parametrize("writer", WRITERS)
def test_areas_joined_by_a_bridge_of_no_width(tmp_path, writer):
    """One closed shell round two volumes is no solid, and one of the two alone is another plate."""
    left, right = [(0, 0), (1, 0), (1, 0.5)], [(1.5, 0.5), (1.5, 0), (2, 0), (2, 1), (1.5, 1), (1.5, 0.5)]
    plate = _plate(_flat([*left, *right, (1, 0.5), (1, 1), (0, 1)]))
    assert _written(tmp_path, writer, plate) == (_all_shells("plate"), [])


def test_a_part_of_the_enclosed_volume_is_not_the_solid(monkeypatch):
    """The kernel is asked for the volume between faces that bound no solid as they are, and may answer with a part."""
    from ada.cadit.step.write.cut_solids import shell_solid

    backend = active_backend()
    outline = [(0, 0), (1, 0), (1, 0.5), (1.5, 0.5), (1.5, 0), (2, 0), (2, 1), (1.5, 1), (1.5, 0.5), (1, 0.5)]
    shell = _plate(_flat([*outline, (1, 1), (0, 1)])).solid_geom().geometry
    part = ada.PrimBox("part", (0, 0, 0), (1, 1, T)).solid_occ()
    monkeypatch.setattr(type(backend), "build", lambda self, geom: part)
    assert shell_solid(shell, backend, thickened=True) is None
