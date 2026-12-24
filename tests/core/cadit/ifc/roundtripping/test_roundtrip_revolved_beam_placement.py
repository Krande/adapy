"""Where a revolved beam stands after a round trip through IFC: its arc, and the solid built from it.

Volume says nothing about place or direction, so the solids are compared by box, centre of mass and points on the
section. The section has no symmetry: a turned or mirrored one has material somewhere else.
"""

from __future__ import annotations

import logging

import ifcopenshell
import ifcopenshell.util.placement
import numpy as np
import pytest
import trimesh

import ada
from ada.cad import active_backend
from ada.cad.shape_cache import occ_solid_cache
from ada.config import logger

R = 1.0
AXES = {
    "+X": (1, 0, 0),
    "+Y": (0, 1, 0),
    "+Z": (0, 0, 1),
    "-Z": (0, 0, -1),
    "tilted": (0.3, -0.5, 0.7),
}
CENTERS = {"origin": (0.0, 0.0, 0.0), "away": (2.0, -1.0, 0.5)}
PARTS = {
    "part at the origin": None,
    "part moved": dict(origin=(3.0, 1.0, -2.0)),
    "part moved and rotated": dict(origin=(3.0, 1.0, -2.0), xdir=(0, 0.6, 0.8), zdir=(1, 0, 0)),
}


@pytest.fixture(autouse=True)
def nothing_cached():
    """Bodies are cached by GUID: that of the source would stand in for the one that is read"""
    occ_solid_cache.clear()
    yield
    occ_solid_cache.clear()


@pytest.fixture
def warnings_visible(monkeypatch, caplog):
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger=logger.name):
        yield caplog


def _unit(v):
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


def _turn(p, center, axis, angle):
    axis, center = _unit(axis), np.asarray(center, dtype=float)
    v = np.asarray(p, dtype=float) - center
    c, s = np.cos(np.deg2rad(angle)), np.sin(np.deg2rad(angle))
    return center + v * c + np.cross(axis, v) * s + axis * (axis @ v) * (1 - c)


def _arc(axis, center=(0, 0, 0), angle=90.0):
    axis = _unit(axis)
    radial = _unit(np.cross(axis, (0.2, 1.0, 0.1)))
    p1 = np.asarray(center, dtype=float) + R * radial
    return p1, _turn(p1, center, axis, angle)


def _angle_section():
    return ada.Section("L1", sec_type=ada.Section.TYPES.ANGULAR, h=0.2, w_btn=0.1, t_w=0.012, t_fbtn=0.012)


def _beam(axis, center=(0, 0, 0), angle=90.0, sec=None, **kwargs):
    p1, p2 = _arc(axis, center, angle)
    curve = ada.CurveRevolve(tuple(p1), tuple(p2), radius=R, angle=angle, rot_axis=axis, rot_origin=center)
    return ada.BeamRevolve("bm", curve, sec or _angle_section(), **kwargs)


def _model(beam, part=None):
    placement = ada.Placement(**part) if part else None
    return ada.Assembly("A") / (ada.Part("P", placement=placement) / beam)


def _part_matrix(part):
    m = np.eye(4)
    if part:
        m[:3, 3] = part["origin"]
        if "xdir" in part:
            x, z = _unit(part["xdir"]), _unit(part["zdir"])
            m[:3, :3] = np.column_stack([x, np.cross(z, x), z])
    return m


def _read(path, cls=ada.BeamRevolve, **kwargs):
    occ_solid_cache.clear()
    (obj,) = ada.from_ifc(path, **kwargs).get_all_physical_objects()
    assert isinstance(obj, cls)
    return obj


def _world_body(obj):
    be = active_backend()
    m = obj.placement.get_absolute_placement(include_rotations=True).get_matrix4x4()
    return be.transform(be.build(obj.solid_geom()), np.asarray(m, dtype=float))


def _assert_same_body(body, beam, matrix, scale=1.0):
    """``body`` is that of ``beam``, as it was made, moved by ``matrix`` and scaled"""
    be = active_backend()
    expected = be.transform(be.build(beam.solid_geom()), matrix)
    np.testing.assert_allclose(np.array(be.bbox(body)) / scale, be.bbox(expected), atol=1e-4)
    np.testing.assert_allclose(np.array(be.center_of_mass(body)) / scale, be.center_of_mass(expected), atol=1e-5)
    assert be.volume(body) / scale**3 == pytest.approx(be.volume(expected), rel=1e-5)

    # Points in both legs of the angle, and their mirror images, along the arc
    curve = beam.curve
    axis, center = _unit(curve.rot_axis), np.asarray(curve.rot_origin, dtype=float)
    p1 = np.asarray(curve.p1, dtype=float)
    radial = _unit(p1 - center)
    for part_of_turn in (0.01, 0.5, 0.99):
        for x, y, inside in (
            (0.006, -0.05, True),
            (0.09, -0.194, True),
            (0.09, -0.05, False),
            (-0.09, -0.194, False),
            (0.006, 0.05, False),
            (0.09, 0.194, False),
        ):
            p = _turn(p1 + x * radial - y * axis, center, axis, part_of_turn * curve.angle)
            p = (matrix[:3, :3] @ p + matrix[:3, 3]) * scale
            assert be.point_in_solid(body, p).name == ("IN" if inside else "OUT"), (part_of_turn, x, y)


def _assert_same_arc(read, beam, matrix, scale=1.0):
    def world(p):
        return (matrix[:3, :3] @ np.asarray(p, dtype=float) + matrix[:3, 3]) * scale

    curve = beam.curve
    for name in ("p1", "p2", "rot_origin"):
        np.testing.assert_allclose(getattr(read.curve, name), world(getattr(curve, name)), atol=1e-6 * scale)
    np.testing.assert_allclose(read.n1.p, world(curve.p1), atol=1e-6 * scale)
    np.testing.assert_allclose(read.n2.p, world(curve.p2), atol=1e-6 * scale)
    # The axis has a sign, together with that of the angle
    np.testing.assert_allclose(
        np.sign(read.curve.angle) * _unit(read.curve.rot_axis),
        matrix[:3, :3] @ (np.sign(curve.angle) * _unit(curve.rot_axis)),
        atol=1e-7,
    )
    assert abs(read.curve.angle) == pytest.approx(abs(curve.angle), abs=1e-6)
    assert read.curve.radius == pytest.approx(R * scale)


def _old_axis(path):
    """The Axis representation as it was written before: its circle on +Z, whatever the arc is about"""
    f = ifcopenshell.open(str(path))
    (circle,) = f.by_type("IfcCircle")
    circle.Position.Axis = f.create_entity("IfcDirection", (0.0, 0.0, 1.0))
    circle.Position.RefDirection = f.create_entity("IfcDirection", (1.0, 0.0, 0.0))
    f.write(str(path))


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("center", CENTERS)
@pytest.mark.parametrize("axis", AXES)
def test_arc_and_solid_come_back_in_place(axis, center, part, tmp_path, warnings_visible):
    beam = _beam(AXES[axis], CENTERS[center])
    _model(beam, PARTS[part]).to_ifc(tmp_path / "a.ifc")

    read = _read(tmp_path / "a.ifc")
    _assert_same_arc(read, beam, _part_matrix(PARTS[part]))
    _assert_same_body(_world_body(read), beam, _part_matrix(PARTS[part]))
    assert warnings_visible.records == []


@pytest.mark.parametrize("read_units, scale", [("m", 1.0), ("mm", 1000.0)])
@pytest.mark.parametrize("axis", AXES)
def test_a_file_in_mm(axis, read_units, scale, tmp_path, warnings_visible):
    part = PARTS["part moved and rotated"]
    model = _model(_beam(AXES[axis], CENTERS["away"]), part)
    model.units = "mm"
    model.to_ifc(tmp_path / "a.ifc")

    f = ifcopenshell.open(str(tmp_path / "a.ifc"))
    assert f.by_type("IfcCircle")[0].Radius == pytest.approx(1000.0 * R)

    beam = _beam(AXES[axis], CENTERS["away"])
    read = _read(tmp_path / "a.ifc", units=read_units)
    _assert_same_arc(read, beam, _part_matrix(part), scale)
    _assert_same_body(_world_body(read), beam, _part_matrix(part), scale)
    assert warnings_visible.records == []


@pytest.mark.parametrize("angle", [35.0, 200.0, -90.0])
@pytest.mark.parametrize("axis", ["+X", "tilted"])
def test_other_angles(axis, angle, tmp_path, warnings_visible):
    beam = _beam(AXES[axis], CENTERS["away"], angle)
    _model(beam).to_ifc(tmp_path / "a.ifc")

    read = _read(tmp_path / "a.ifc")
    _assert_same_arc(read, beam, np.eye(4))
    be = active_backend()
    body, expected = be.build(read.solid_geom()), be.build(beam.solid_geom())
    np.testing.assert_allclose(be.bbox(body), be.bbox(expected), atol=1e-4)
    np.testing.assert_allclose(be.center_of_mass(body), be.center_of_mass(expected), atol=1e-5)
    assert warnings_visible.records == []


@pytest.mark.parametrize("units", ["m", "mm"])
@pytest.mark.parametrize("axis", AXES)
def test_the_written_axis_runs_from_the_first_point_to_the_second(axis, units, tmp_path):
    import ifcopenshell.geom

    beam = _beam(AXES[axis], CENTERS["away"])
    p1, p2 = (np.asarray(p, dtype=float) for p in (beam.curve.p1, beam.curve.p2))
    middle = _turn(p1, CENTERS["away"], AXES[axis], 45.0)
    model = _model(beam)
    model.units = units
    model.to_ifc(tmp_path / "a.ifc")

    f = ifcopenshell.open(str(tmp_path / "a.ifc"))
    (curve,) = f.by_type("IfcTrimmedCurve")
    f_scale = 1000.0 if units == "mm" else 1.0
    circle = curve.BasisCurve
    for trim, p in ((curve.Trim1, p1), (curve.Trim2, p2)):
        parameter = next(v.wrappedValue for v in trim if v.is_a("IfcParameterValue"))
        point = next(v.Coordinates for v in trim if v.is_a("IfcCartesianPoint"))
        x, z = _unit(circle.Position.RefDirection.DirectionRatios), _unit(circle.Position.Axis.DirectionRatios)
        on_circle = np.asarray(circle.Position.Location.Coordinates) + circle.Radius * (
            np.cos(parameter) * x + np.sin(parameter) * np.cross(z, x)
        )
        np.testing.assert_allclose(point, p * f_scale, atol=1e-6 * f_scale)
        np.testing.assert_allclose(on_circle, p * f_scale, atol=1e-6 * f_scale)

    # and by another reader of the format: the result is in metres
    settings = ifcopenshell.geom.settings()
    settings.set("dimensionality", ifcopenshell.ifcopenshell_wrapper.CURVES_SURFACES_AND_SOLIDS)
    shape = ifcopenshell.geom.create_shape(settings, curve)
    verts = np.array(shape.verts).reshape(-1, 3)
    for p in (p1, p2):
        assert np.linalg.norm(verts - p, axis=1).min() < 1e-5
    chord = np.linalg.norm(p2 - p1)
    assert np.linalg.norm(verts - middle, axis=1).max() < chord  # the short way round
    np.testing.assert_allclose(np.linalg.norm(verts - CENTERS["away"], axis=1), R, atol=1e-5)


@pytest.mark.parametrize("axis", ["+X", "+Y", "-Z", "tilted"])
def test_a_wrong_axis_is_outvoted_by_the_body_with_one_warning(axis, tmp_path, warnings_visible):
    beam = _beam(AXES[axis], CENTERS["away"])
    _model(beam).to_ifc(tmp_path / "a.ifc")
    _old_axis(tmp_path / "a.ifc")

    read = _read(tmp_path / "a.ifc")
    _assert_same_arc(read, beam, np.eye(4))
    _assert_same_body(_world_body(read), beam, np.eye(4))
    (record,) = warnings_visible.records
    assert '"bm"' in record.getMessage()
    assert "rotation axis" in record.getMessage()


def test_a_body_without_an_axis_representation(tmp_path):
    beam = _beam(AXES["tilted"])
    _model(beam).to_ifc(tmp_path / "a.ifc")
    f = ifcopenshell.open(str(tmp_path / "a.ifc"))
    definition = f.by_type("IfcBeam")[0].Representation
    definition.Representations = [r for r in definition.Representations if r.RepresentationIdentifier == "Body"]
    f.write(str(tmp_path / "a.ifc"))

    _assert_same_arc(_read(tmp_path / "a.ifc"), beam, np.eye(4))


@pytest.mark.parametrize("turned", [30.0, 90.0, 180.0])
def test_a_section_turned_about_the_axis_of_the_beam(turned, tmp_path, warnings_visible):
    plain = _beam(AXES["tilted"], CENTERS["away"])
    radial = _unit(np.asarray(plain.curve.p1, dtype=float) - CENTERS["away"])
    tangent = np.cross(_unit(AXES["tilted"]), radial)
    xdir = _turn(radial, (0, 0, 0), tangent, turned)
    beam = _beam(AXES["tilted"], CENTERS["away"], profile_xdir=xdir)
    part = PARTS["part moved and rotated"]
    _model(beam, part).to_ifc(tmp_path / "a.ifc")

    matrix = _part_matrix(part)
    read = _read(tmp_path / "a.ifc")
    np.testing.assert_allclose(read.profile_xdir, matrix[:3, :3] @ xdir, atol=1e-9)
    be = active_backend()
    body = _world_body(read)
    expected = be.transform(be.build(beam.solid_geom()), matrix)
    np.testing.assert_allclose(be.bbox(body), be.bbox(expected), atol=1e-4)
    np.testing.assert_allclose(be.center_of_mass(body), be.center_of_mass(expected), atol=1e-5)
    other = be.center_of_mass(be.transform(be.build(plain.solid_geom()), matrix))
    assert np.linalg.norm(np.asarray(be.center_of_mass(body)) - other) > 0.01
    # The point at the end of the lower leg follows the turn of the section
    p1 = np.asarray(beam.curve.p1, dtype=float)
    p = p1 + 0.09 * xdir - 0.194 * np.cross(tangent, xdir)
    p = _turn(p, CENTERS["away"], AXES["tilted"], 45.0)
    assert be.point_in_solid(body, matrix[:3, :3] @ p + matrix[:3, 3]).name == "IN"
    assert warnings_visible.records == []


def _with_profile(path, **attributes):
    f = ifcopenshell.open(str(path))
    (solid,) = f.by_type("IfcRevolvedAreaSolid")
    solid.SweptArea = f.create_entity(attributes.pop("entity"), ProfileType="AREA", **attributes)
    f.write(str(path))


def test_a_profile_with_its_origin_elsewhere_is_drawn_where_the_file_has_it(tmp_path, warnings_visible):
    """A parametric angle has its origin in the middle of its box, adapy's angle at the end of its leg"""
    beam = _beam(AXES["+X"])
    _model(beam).to_ifc(tmp_path / "a.ifc")
    _with_profile(
        tmp_path / "a.ifc",
        entity="IfcLShapeProfileDef",
        ProfileName="L200x100x12",
        Depth=0.2,
        Width=0.1,
        Thickness=0.012,
    )
    read = _read(tmp_path / "a.ifc")

    # The same angle on an arc through the end of its leg, half a width further in and half a depth along the axis
    axis, p1 = np.array([1.0, 0.0, 0.0]), np.asarray(beam.curve.p1, dtype=float)
    start, center = 0.95 * p1 - 0.1 * axis, -0.1 * axis
    curve = ada.CurveRevolve(
        start, _turn(start, center, axis, 90.0), radius=0.95, angle=90.0, rot_axis=axis, rot_origin=center
    )
    expected = ada.BeamRevolve("expected", curve, _angle_section())
    be = active_backend()
    body = _world_body(read)
    np.testing.assert_allclose(be.bbox(body), be.bbox(be.build(expected.solid_geom())), atol=1e-4)
    np.testing.assert_allclose(be.center_of_mass(body), be.center_of_mass(be.build(expected.solid_geom())), atol=1e-4)
    assert read.curve.radius == pytest.approx(0.95)
    assert warnings_visible.records == []


def test_a_section_that_is_not_that_of_the_body_leaves_the_geometry_of_the_file(tmp_path, warnings_visible):
    _model(_beam(AXES["+X"])).to_ifc(tmp_path / "a.ifc")
    _with_profile(tmp_path / "a.ifc", entity="IfcRectangleProfileDef", ProfileName="IPE200", XDim=0.06, YDim=0.3)

    read = _read(tmp_path / "a.ifc", cls=ada.Shape)
    assert read.name == "bm"
    be = active_backend()
    flat = _beam(AXES["+X"], sec=ada.Section("flat", sec_type=ada.Section.TYPES.FLATBAR, h=0.3, w_top=0.06, w_btn=0.06))
    np.testing.assert_allclose(be.bbox(_world_body(read)), be.bbox(be.build(flat.solid_geom())), atol=1e-4)
    (record,) = warnings_visible.records
    assert '"bm"' in record.getMessage() and "generic shape" in record.getMessage()


def test_a_half_space_cut_is_put_back_in_place(tmp_path):
    part = PARTS["part moved and rotated"]
    beam = _beam(AXES["+X"], CENTERS["away"])
    middle = _turn(beam.curve.p1, CENTERS["away"], AXES["+X"], 45.0)
    along = np.cross(AXES["+X"], middle - CENTERS["away"])
    beam.add_boolean(ada.BoolHalfSpace(tuple(middle), tuple(_unit(along)), name="cut"))
    _model(beam, part).to_ifc(tmp_path / "a.ifc")

    be = active_backend()
    expected = be.transform(be.build(beam.solid_geom()), _part_matrix(part))
    body = _world_body(_read(tmp_path / "a.ifc"))
    np.testing.assert_allclose(be.center_of_mass(body), be.center_of_mass(expected), atol=1e-5)
    assert be.volume(body) == pytest.approx(be.volume(expected), rel=1e-5)


@pytest.mark.parametrize("axis", AXES)
def test_step_and_glb_of_the_beam_that_is_read(axis, tmp_path):
    part = PARTS["part moved and rotated"]
    beam = _beam(AXES[axis], CENTERS["away"])
    _model(beam, part).to_ifc(tmp_path / "a.ifc")
    be = active_backend()
    box = np.array(be.bbox(be.transform(be.build(beam.solid_geom()), _part_matrix(part)))).reshape(2, 3)

    occ_solid_cache.clear()
    read = ada.from_ifc(tmp_path / "a.ifc")
    read.to_stp(tmp_path / "a.stp")
    shapes = [getattr(s, "shape", s) for s in be.read_step_shapes((tmp_path / "a.stp").read_bytes())]
    (solid,) = [s for s in shapes if be.shape_type(s) == "solid"]
    np.testing.assert_allclose(np.array(be.bbox(solid)).reshape(2, 3), box, atol=1e-4)

    occ_solid_cache.clear()
    read.to_gltf(tmp_path / "a.glb")
    scene = trimesh.load(tmp_path / "a.glb")
    vertices = np.vstack([trimesh.transform_points(scene.geometry[g].vertices, m) for m, g in
                          (scene.graph[n] for n in scene.graph.nodes_geometry)])  # fmt: skip
    assert np.isfinite(vertices).all()
    np.testing.assert_allclose([vertices.min(axis=0), vertices.max(axis=0)], box, atol=5e-3)


@pytest.mark.parametrize("axis", AXES)
def test_the_file_of_the_native_writer(axis, tmp_path, warnings_visible):
    """It has neither an Axis representation nor a name on the profile of the body"""
    part = PARTS["part moved and rotated"]
    beam = _beam(AXES[axis], CENTERS["away"], sec="IPE200")
    _model(beam, part).to_ifc(tmp_path / "a.ifc", writer="native")

    read = _read(tmp_path / "a.ifc")
    assert (read.section.name, read.section.type) == ("IPE200", beam.section.type)
    _assert_same_arc(read, beam, _part_matrix(part))
    be = active_backend()
    expected = be.transform(be.build(beam.solid_geom()), _part_matrix(part))
    np.testing.assert_allclose(be.bbox(_world_body(read)), be.bbox(expected), atol=1e-4)
    assert warnings_visible.records == []


def test_profiles_without_a_name_are_not_taken_for_each_other(tmp_path):
    model = ada.Assembly("A") / (part := ada.Part("P"))
    for i, h in enumerate((0.2, 0.3, 0.2)):
        curve = _beam(AXES["+X"], (float(i), 0.0, 0.0)).curve
        sec = ada.Section(f"s{h}", sec_type=ada.Section.TYPES.FLATBAR, h=h, w_top=0.05, w_btn=0.05)
        part.add_beam(ada.BeamRevolve(f"bm{i}", curve, sec))
    model.to_ifc(tmp_path / "a.ifc", writer="native")
    f = ifcopenshell.open(str(tmp_path / "a.ifc"))
    for beam in f.by_type("IfcBeam"):
        beam.Description = "same"
    f.write(str(tmp_path / "a.ifc"))

    beams = {b.name: b for b in ada.from_ifc(tmp_path / "a.ifc").get_all_physical_objects()}
    assert [beams[f"bm{i}"].section.h for i in range(3)] == pytest.approx([0.2, 0.3, 0.2])


def test_a_file_with_angles_in_degrees(tmp_path, warnings_visible):
    import ifcopenshell.api.unit

    from ada.cadit.ifc.write.beams.revolved_beam import create_ifc_trimmed_curve
    from ada.cadit.ifc.write.geom.solids import revolved_area_solid

    beam = _beam(AXES["tilted"], CENTERS["away"], 70.0)
    _model(beam).to_ifc(tmp_path / "a.ifc")
    f = ifcopenshell.open(str(tmp_path / "a.ifc"))
    degree = ifcopenshell.api.unit.add_conversion_based_unit(f, name="degree")
    (units,) = f.by_type("IfcUnitAssignment")
    units.Units = [u for u in units.Units if getattr(u, "UnitType", None) != "PLANEANGLEUNIT"] + [degree]

    curve = create_ifc_trimmed_curve(beam.curve, f)
    solid = revolved_area_solid(beam.solid_geom().geometry, f)
    assert next(v.wrappedValue for v in curve.Trim2 if v.is_a("IfcParameterValue")) == pytest.approx(70.0)
    assert solid.Angle == pytest.approx(70.0)

    for representation in f.by_type("IfcBeam")[0].Representation.Representations:
        representation.Items = [curve if representation.RepresentationIdentifier == "Axis" else solid]
    f.write(str(tmp_path / "a.ifc"))
    _assert_same_arc(_read(tmp_path / "a.ifc"), beam, np.eye(4))
    assert warnings_visible.records == []


def _old_placement(path, application=None):
    """The placement as it was written before: where the part is in the world, without its rotation"""
    f = ifcopenshell.open(str(path))
    (beam,) = f.by_type("IfcBeam")
    origin = [float(c) for c in ifcopenshell.util.placement.get_local_placement(beam.ObjectPlacement)[:3, 3]]
    position = f.create_entity(
        "IfcAxis2Placement3D",
        f.create_entity("IfcCartesianPoint", origin),
        f.create_entity("IfcDirection", (0.0, 0.0, 1.0)),
        f.create_entity("IfcDirection", (1.0, 0.0, 0.0)),
    )
    beam.ObjectPlacement = f.create_entity("IfcLocalPlacement", None, position)
    if application is not None:
        (app,) = f.by_type("IfcApplication")
        app.ApplicationFullName = app.ApplicationIdentifier = application
    f.write(str(path))


@pytest.mark.parametrize("part", PARTS)
def test_a_placement_that_lacks_the_rotation_of_the_part_is_warned_of(part, tmp_path, warnings_visible):
    beam = _beam(AXES["+X"], CENTERS["away"])
    _model(beam, PARTS[part]).to_ifc(tmp_path / "a.ifc")
    _old_placement(tmp_path / "a.ifc")

    read = _read(tmp_path / "a.ifc")
    # The place is that of the file, warned of or not
    as_in_file = np.eye(4)
    as_in_file[:3, 3] = _part_matrix(PARTS[part])[:3, 3]
    _assert_same_arc(read, beam, as_in_file)
    messages = [r.getMessage() for r in warnings_visible.records]
    if part == "part moved and rotated":
        (message,) = messages
        assert '"bm"' in message and "place may be wrong" in message and "from the source model" in message
    else:
        assert messages == []


def test_a_rotation_further_up_is_warned_of(tmp_path, warnings_visible):
    inner = ada.Part("inner") / _beam(AXES["+X"])
    model = ada.Assembly("A") / (ada.Part("outer", placement=ada.Placement(xdir=(0, 1, 0), zdir=(0, 0, 1))) / inner)
    model.to_ifc(tmp_path / "a.ifc")
    _read(tmp_path / "a.ifc")
    assert warnings_visible.records == []

    _old_placement(tmp_path / "a.ifc")
    _read(tmp_path / "a.ifc")
    (record,) = warnings_visible.records
    assert "place may be wrong" in record.getMessage()


def test_the_placement_of_another_program_is_not_warned_of(tmp_path, warnings_visible):
    _model(_beam(AXES["+X"]), PARTS["part moved and rotated"]).to_ifc(tmp_path / "a.ifc")
    _old_placement(tmp_path / "a.ifc", application="Another program")
    _read(tmp_path / "a.ifc")
    assert warnings_visible.records == []
