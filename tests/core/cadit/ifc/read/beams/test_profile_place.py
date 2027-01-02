"""The section of a beam from IFC: its rounded corners, and where the file has its profile.

IFC centres a parametric profile on its bounding box and lets it state a ``Position``; a section has an origin of its
own (of a channel the back of its web). Every file here is made from scratch, and what is read from it is compared with
the volume and the bounding box its numbers give."""

from __future__ import annotations

import math
import re

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest

import ada
from ada.cad import shape_cache
from ada.cadit.ifc.read.native_members import (
    ifc_members_to_part,
    native_members_available,
    scan_ifc_members,
)
from ada.config import Config
from ada.fem.formats import conversion_report

LENGTH = 2.0
CORNER = 1.0 - math.pi / 4.0
T = dict(Depth=0.2, FlangeWidth=0.2, WebThickness=0.01, FlangeThickness=0.015)
U = dict(Depth=0.2, FlangeWidth=0.075, WebThickness=0.0085, FlangeThickness=0.0115)
I = dict(OverallDepth=0.2, OverallWidth=0.1, WebThickness=0.0056, FlangeThickness=0.0085)
AREA = {"T": 0.2 * 0.015 + 0.185 * 0.01, "U": 2 * 0.075 * 0.0115 + 0.177 * 0.0085, "I": 0.0017 + 0.183 * 0.0056}
CORNERS = {"T": 2, "U": 2, "I": 4}
DIMENSIONS = {"T": T, "U": U, "I": I}
#: The centroid of the U from the back of its web: two flanges of 75 x 11.5 mm and 177 x 8.5 mm of web
U_CENTROID = (2 * 0.075 * 0.0115 * 0.0375 + 0.177 * 0.0085 * 0.00425) / AREA["U"]
SIZE = {"T": (0.2, 0.2), "U": (0.075, 0.2), "I": (0.1, 0.2)}


class _File:
    """An IFC file with one beam along the z axis of its extrusion, in metres or millimetres."""

    def __init__(self, unit: float = 1.0):
        self.f, self.unit = ifcopenshell.file(schema="IFC4"), unit

    def point(self, *c):
        return self.f.createIfcCartesianPoint([float(v) / self.unit for v in c])

    def direction(self, *c):
        return self.f.createIfcDirection([float(v) for v in c])

    def place(self, origin=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
        return self.f.createIfcAxis2Placement3D(self.point(*origin), self.direction(*z), self.direction(*x))

    def profile(self, kind, at=None, turned=(1, 0), name="prof", **more):
        given = {k: v if k.endswith("Slope") else v / self.unit for k, v in (DIMENSIONS[kind] | more).items()}
        at = at and self.f.createIfcAxis2Placement2D(self.point(*at), self.direction(*turned))
        return self.f.create_entity(f"Ifc{kind}ShapeProfileDef", "AREA", name, at, **given)

    def extruded(self, profile, **frame):
        return self.f.createIfcExtrudedAreaSolid(
            profile, self.place(**frame), self.direction(0, 0, 1), LENGTH / self.unit
        )

    def write(self, path, solid, placed=None, cut=None):
        f, new = self.f, ifcopenshell.guid.new
        context = f.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-6, self.place(), None)
        prefix = None if self.unit == 1.0 else "MILLI"
        units = [("LENGTHUNIT", prefix, "METRE"), ("PLANEANGLEUNIT", None, "RADIAN")]
        project = f.create_entity("IfcProject", new(), Name="p")
        project.RepresentationContexts = [context]
        project.UnitsInContext = f.createIfcUnitAssignment([f.createIfcSIUnit(None, *u) for u in units])
        site = f.create_entity("IfcSite", new(), Name="s")
        f.create_entity("IfcRelAggregates", new(), RelatingObject=project, RelatedObjects=[site])
        start = np.array(solid.Position.Location.Coordinates) * self.unit
        end = start + LENGTH * np.array(solid.Position.Axis.DirectionRatios)
        axis = f.createIfcPolyline([self.point(*start), self.point(*end)])
        if cut is not None:
            solid = f.createIfcBooleanClippingResult("DIFFERENCE", solid, cut)
        items = [("Axis", "Curve3D", axis), ("Body", "SweptSolid", solid)]
        shape = [f.createIfcShapeRepresentation(context, a, b, [item]) for a, b, item in items]
        beam = f.create_entity("IfcBeam", new(), Name="bm")
        beam.ObjectPlacement = f.createIfcLocalPlacement(None, placed or self.place())
        beam.Representation = f.createIfcProductDefinitionShape(None, None, shape)
        f.create_entity("IfcRelContainedInSpatialStructure", new(), RelatedElements=[beam], RelatingStructure=site)
        steel = f.createIfcMaterial("S355")
        f.create_entity("IfcRelAssociatesMaterial", new(), RelatedObjects=[beam], RelatingMaterial=steel)
        f.write(str(path))
        return path


def skip_without_full_scan(path) -> None:
    """The native reader makes no beam from the records of an older adacpp, but a shape."""
    if any("cuts" not in record for record in scan_ifc_members(path)):
        pytest.skip("the member scan of the installed adacpp states no curves of a profile and no cuts")


def skip_reading_a_cylinder_back(backend) -> None:
    if backend.name == "pythonocc-core":
        pytest.skip("with pythonocc, adapy builds no cylindrical FaceSurface of a STEP file")


def _by_ifcopenshell(path):
    return ada.from_ifc(path, reader="ifcopenshell")


def _by_member_scan(path):
    if not native_members_available():
        pytest.skip("the installed adacpp has no member scan")
    skip_without_full_scan(path)
    return ifc_members_to_part(path)


@pytest.fixture(params=[_by_ifcopenshell, _by_member_scan], ids=["ifcopenshell", "member scan"])
def read(request):
    def one(path):
        (obj,) = request.param(path).get_all_physical_objects()
        return obj

    return one


@pytest.fixture
def measure(pinned_backend):
    def of(obj) -> tuple[float, np.ndarray]:
        shape_cache.invalidate(obj.guid)  # a beam read back has the guid, and so the kept body, of the one written
        solid = obj.shape_global()
        box = pinned_backend.bbox(solid, optimal=True, use_mesh=False)
        return pinned_backend.volume(solid), np.reshape(box, (2, 3))

    return of


def _seen_by_ifcopenshell(path) -> tuple[float, np.ndarray]:
    """The one beam of a file as another program builds it."""
    import ifcopenshell.geom
    import ifcopenshell.util.shape as shape

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    settings.set("mesher-angular-deflection", 0.02)
    settings.set("mesher-linear-deflection", 1e-5)
    f = ifcopenshell.open(str(path))  # kept: the kernel reads it
    (beam,) = f.by_type("IfcBeam")
    geometry = ifcopenshell.geom.create_shape(settings, beam).geometry
    vertices = shape.get_vertices(geometry)
    return shape.get_volume(geometry), np.array([vertices.min(axis=0), vertices.max(axis=0)])


def _assert_same(a, b, volume=1e-6, place=1e-6):
    assert a[0] == pytest.approx(b[0], rel=volume)
    assert a[1] == pytest.approx(b[1], abs=place)


def _expected(kind, r, origin, x, y, z, at=(0.0, 0.0), turned=(1.0, 0.0)) -> tuple[float, np.ndarray]:
    """Volume and box of a profile extruded along ``z``, from the outermost corners of its outline: of an I and a U
    those of the bounding box, of a T those of its flange and of the end of its web."""
    w, h = (s / 2 for s in SIZE[kind])
    corners = [(-w, h), (w, h), (-w, -h), (w, -h)]
    if kind == "T":
        corners = [(-w, h), (w, h), (-w, h - 0.015), (w, h - 0.015), (-0.005, -h), (0.005, -h)]
    u = np.array(turned, dtype=float) / np.linalg.norm(turned)
    points = [np.array(at) + px * u + py * np.array([-u[1], u[0]]) for px, py in corners]
    x, y, z = (np.array(v, dtype=float) for v in (x, y, z))
    points = np.array([np.array(origin) + px * x + py * y + s * z for px, py in points for s in (0.0, LENGTH)])
    area = AREA[kind] + CORNERS[kind] * CORNER * r**2
    return area * LENGTH, np.array([points.min(axis=0), points.max(axis=0)])


HALF = math.sqrt(0.5)
STRAIGHT = dict(origin=(0, 0, 0), x=(1, 0, 0), z=(0, 0, 1))
INCLINED = dict(origin=(1, 2, 3), x=(1, 0, 0), z=(0, HALF, HALF))
ROLLED = dict(origin=(1, 2, 3), x=(0.6, 0.8 * HALF, -0.8 * HALF), z=(0, HALF, HALF))
PLACES = {
    "no Position": {},
    "Position at the origin": dict(at=(0, 0)),
    "Position at the web": dict(at=(0.0375, 0)),
    "moved": dict(at=(0.01, -0.06)),
    "facing the other way": dict(at=(0, 0), turned=(-1, 0)),
    "moved and turned": dict(at=(0.01, 0.02), turned=(math.cos(0.5), math.sin(0.5))),
}


@pytest.mark.parametrize("unit", [1.0, 0.001], ids=["m", "mm"])
@pytest.mark.parametrize("frame", [STRAIGHT, INCLINED, ROLLED], ids=["straight", "inclined", "rolled"])
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("kind,r", [("T", 0.018), ("T", 0.0), ("U", 0.0115), ("U", 0.0), ("I", 0.012)])
def test_the_body_is_where_the_file_has_it(tmp_path, read, kind, r, place, frame, unit, measure):
    made = _File(unit)
    profile = made.profile(kind, **PLACES[place], **({"FilletRadius": r} if r else {}))
    path = made.write(tmp_path / "a.ifc", made.extruded(profile, **frame))

    beam = read(path)

    assert type(beam) is ada.Beam
    assert (beam.section.r or 0.0) == pytest.approx(r)
    y = np.cross(frame["z"], frame["x"])
    _assert_same(measure(beam), _expected(kind, r, y=y, **frame, **PLACES[place]))


def test_a_channel_keeps_the_line_of_the_file_and_states_the_rest(tmp_path, read, measure):
    """The nodes are where the file's axis is, and other beams meet this one there."""
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile("U"), **INCLINED))

    beam = read(path)

    assert np.asarray(beam.n1.p) == pytest.approx([1, 2, 3])
    assert np.asarray(beam.n2.p) == pytest.approx([1, 2 + LENGTH * HALF, 3 + LENGTH * HALF])
    assert np.asarray(beam.e1) == pytest.approx([0.0375, 0, 0])
    assert np.asarray(beam.e2) == pytest.approx([0.0375, 0, 0])
    box = measure(beam)[1]
    assert np.asarray(beam.bbox().minmax) == pytest.approx(box, abs=1e-6)


def test_a_section_on_the_line_of_the_file_states_no_eccentricity(tmp_path, read):
    """A channel and a T with their centroid there. A channel with the back of its web there, which an eccentricity runs
    from, states a zero one."""
    from ada.api.beams.justification import section_centroid_offset_local

    made = _File()
    beam = read(made.write(tmp_path / "u.ifc", made.extruded(made.profile("U", at=(0.0375 - U_CENTROID, 0)))))
    assert beam.e1 is None and np.asarray(beam.n1.p) == pytest.approx([0, 0, 0])
    made = _File()
    beam = read(made.write(tmp_path / "web.ifc", made.extruded(made.profile("U", at=(0.0375, 0)))))
    assert np.asarray(beam.e1) == pytest.approx([0, 0, 0]) and np.asarray(beam.n1.p) == pytest.approx([0, 0, 0])

    shift = section_centroid_offset_local(beam_section := read(_t_file(tmp_path, (0, 0))).section)[2]
    assert beam_section.type == ada.Section.TYPES.TPROFILE
    beam = read(_t_file(tmp_path, (0, -shift)))
    assert beam.e1 is None and np.asarray(beam.n1.p) == pytest.approx([0, 0, 0])


def _t_file(tmp_path, at):
    made = _File()
    return made.write(tmp_path / "t.ifc", made.extruded(made.profile("T", at=at)))


def test_the_offset_is_the_same_in_the_solid_and_the_fe_mesh_of_a_turned_product(tmp_path, read, measure):
    made = _File()
    turned = made.place((5, 6, 7), (0, 1, 0), (0, 0, 1))  # z of the product along y, x along z
    beam = read(made.write(tmp_path / "a.ifc", made.extruded(made.profile("U")), placed=turned))

    part = ada.Part("p") / beam
    ada.Assembly("a") / part
    _, box = measure(beam)
    assert box == pytest.approx(np.array([[4.9, 6, 6.9625], [5.1, 8, 7.0375]]), abs=1e-6)
    elements = list(part.to_fem_obj(1.0, "line").elements.lines)
    assert elements
    for element in elements:
        # to the centroid, which is beside the back of the web
        assert np.asarray(element.eccentricity.end1.ecc_vector) == pytest.approx([0, 0, U_CENTROID - 0.0375])


def test_a_cut_stays_on_a_beam_with_an_eccentricity(tmp_path, read, measure):
    made = _File()
    turned = made.place((5, 6, 7), (0, 1, 0), (0, 0, 1))
    plane = made.f.createIfcPlane(made.place((0, 0, 1.5)))
    path = made.write(
        tmp_path / "a.ifc",
        made.extruded(made.profile("U", FilletRadius=0.0115)),
        placed=turned,
        cut=made.f.createIfcHalfSpaceSolid(plane, False),
    )
    volume, box = measure(read(path))
    assert volume == pytest.approx(1.5 * (AREA["U"] + 2 * CORNER * 0.0115**2), rel=1e-6)
    assert box == pytest.approx(np.array([[4.9, 6, 6.9625], [5.1, 7.5, 7.0375]]), abs=1e-6)


def test_a_free_outline_recognised_as_a_section_stays_where_it_is(tmp_path, read, measure):
    """An I whose top is on the line of the file."""
    right = [(0.05, 0), (0.05, -0.01), (0.003, -0.01), (0.003, -0.19), (0.05, -0.19), (0.05, -0.2)]
    points = right + [(-x, y) for x, y in reversed(right)]
    made = _File()
    curve = made.f.createIfcPolyline([made.point(*p) for p in [*points, points[0]]])
    profile = made.f.createIfcArbitraryClosedProfileDef("AREA", "prof", curve)

    beam = read(made.write(tmp_path / "a.ifc", made.extruded(profile)))

    assert beam.section.type == ada.Section.TYPES.IPROFILE
    volume, box = measure(beam)
    assert volume == pytest.approx((0.002 + 0.18 * 0.006) * LENGTH)
    assert box == pytest.approx(np.array([[-0.05, -0.2, 0], [0.05, 0, LENGTH]]), abs=1e-6)


def test_a_mirrored_channel_is_not_read_as_the_section_of_its_name(tmp_path, measure):
    made = _File()
    f = made.f
    axes = made.direction(-1, 0), made.direction(0, 1)
    operator = f.createIfcCartesianTransformationOperator2D(*axes, made.point(0, 0), 1.0)
    parent = made.profile("U", at=(0.0375, 0))
    profile = f.createIfcDerivedProfileDef("AREA", "UNP200x10", parent, operator)
    path = made.write(tmp_path / "a.ifc", made.extruded(profile))

    (obj,) = _by_ifcopenshell(path).get_all_physical_objects()

    volume, box = measure(obj)
    assert volume == pytest.approx(AREA["U"] * LENGTH)
    assert box == pytest.approx(np.array([[-0.075, -0.1, 0], [0, 0.1, LENGTH]]), abs=1e-6)


def test_a_tapered_t_is_where_the_file_has_it(tmp_path, measure):
    made = _File()
    end = made.profile("T", name="end", Depth=0.16)
    solid = made.extruded(made.profile("T"))
    solid = made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], end)

    (beam,) = _by_ifcopenshell(made.write(tmp_path / "a.ifc", solid)).get_all_physical_objects()

    assert type(beam) is ada.BeamTapered
    assert measure(beam)[1] == pytest.approx(np.array([[-0.1, -0.1, 0], [0.1, 0.1, LENGTH]]), abs=1e-6)


# -- what is left out ------------------------------------------------------------------------------------------------- #
def test_a_radius_that_does_not_fit_gives_sharp_corners_and_a_report(tmp_path, read, measure):
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile("T", FilletRadius=0.12)))
    with conversion_report.collect() as report:
        beam = read(path)
    assert measure(beam)[0] == pytest.approx(AREA["T"] * LENGTH)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert "FilletRadius" in finding.reason and "does not fit" in finding.reason


def test_an_edge_radius_is_reported(tmp_path, read):
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile("U", FilletRadius=0.0115, EdgeRadius=0.004)))
    with conversion_report.collect() as report:
        beam = read(path)
    assert beam.section.r == pytest.approx(0.0115)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert finding.reason.startswith("EdgeRadius left out")


def test_a_slope_is_reported(tmp_path):
    """The member scan does not give it."""
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile("U", FlangeSlope=0.08)))
    with conversion_report.collect() as report:
        _by_ifcopenshell(path)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert finding.reason.startswith("FlangeSlope left out")


# -- writing ---------------------------------------------------------------------------------------------------------- #
def _written(tmp_path, beam, writer, placement=None):
    if writer == "native":
        from ada.cadit.ifc.native_caps import native_writes_typed

        if not native_writes_typed():
            pytest.skip("the installed adacpp has no complete IFC writer")
    part = ada.Part("p", **({} if placement is None else {"placement": placement})) / beam
    (ada.Assembly("a") / part).to_ifc(tmp_path / "own.ifc", writer=writer)
    return tmp_path / "own.ifc"


def _rounded(kind) -> ada.Section:
    types = {"T": ada.Section.TYPES.TPROFILE, "U": ada.Section.TYPES.CHANNEL, "I": ada.Section.TYPES.IPROFILE}
    (w, h), d = SIZE[kind], DIMENSIONS[kind]
    tw, tf = d["WebThickness"], d["FlangeThickness"]
    r = {"T": 0.018, "U": 0.0115, "I": 0.012}[kind]
    w_btn = tw if kind == "T" else w
    return ada.Section(f"round {kind}", types[kind], h=h, w_top=w, w_btn=w_btn, t_w=tw, t_ftop=tf, t_fbtn=tf, r=r)


BEAMS = {
    "along z": dict(n1=(0, 0, 0), n2=(0, 0, 2)),
    "inclined": dict(n1=(1, 1, 1), n2=(2, 2.5, 3)),
    "turned": dict(n1=(0, 0, 0), n2=(0, 0, 2), up=(0.6, 0.8, 0)),
    "offset": dict(n1=(0, 0, 0), n2=(0, 0, 2), e1=(0.1, 0.05, 0), e2=(0.1, 0.05, 0)),
}
PARTS = {
    "plain": None,
    "turned part": ada.Placement(origin=(1, 2, 3), xdir=(0, 1, 0), zdir=(0, 0, 1)),
    "mirrored part": ada.Placement(origin=(1, 2, 3), xdir=(1, 0, 0), ydir=(0, -1, 0), zdir=(0, 0, 1)),
}


@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("at", BEAMS)
@pytest.mark.parametrize("kind", ["T", "U", "I", "UNP200x10", "TG200x200x10x15", "L200x100x10"])
@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
def test_another_program_sees_the_body_where_adapy_has_it(tmp_path, read, writer, kind, at, part, measure):
    if part != "plain" and at == "offset":
        pytest.skip("an eccentricity in a turned part is another matter")
    beam = ada.Beam("bm", sec=_rounded(kind) if kind in SIZE else kind, **BEAMS[at])
    path = _written(tmp_path, beam, writer, PARTS[part])
    here = measure(beam)

    _assert_same(_seen_by_ifcopenshell(path), here, volume=2e-4, place=1e-4)
    again = read(path)
    _assert_same(measure(again), here)
    assert again.section.equal_props(beam.section)


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@pytest.mark.parametrize("kind", ["T", "U", "I"])
def test_the_writers_state_radius_and_place(tmp_path, writer, kind):
    beam = ada.Beam("bm", (0, 0, 0), (0, 0, 2), _rounded(kind))
    f = ifcopenshell.open(str(_written(tmp_path, beam, writer)))
    (profile,) = f.by_type("IfcParameterizedProfileDef")
    assert profile.is_a(f"Ifc{kind}ShapeProfileDef")
    assert profile.FilletRadius == pytest.approx(beam.section.r)
    if kind == "U":
        assert profile.Position.Location.Coordinates == pytest.approx((0.0375, 0))
    else:
        assert profile.Position is None


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@pytest.mark.parametrize("kind", ["T", "U", "I"])
def test_an_outline_keeps_its_arcs(tmp_path, monkeypatch, writer, kind, measure):
    monkeypatch.setattr(Config(), "general_force_param_profiles", False)
    beam = ada.Beam("bm", (0, 0, 0), (0, 0, 2), _rounded(kind))
    path = _written(tmp_path, beam, writer)
    (profile,) = ifcopenshell.open(str(path)).by_type("IfcArbitraryClosedProfileDef")
    assert sum(s.is_a("IfcArcIndex") for s in profile.OuterCurve.Segments) == CORNERS[kind]
    _assert_same(_seen_by_ifcopenshell(path), measure(beam), volume=2e-4, place=1e-4)


def test_a_channel_is_written_from_its_outline_where_the_writer_takes_no_position(monkeypatch):
    from ada.cadit.ifc import native_caps
    from ada.cadit.ifc.write.native_member_records import section_profile_record

    sec = ada.Section.from_str("UNP200x10")
    monkeypatch.setattr(native_caps, "writer_records_version", lambda: 3)
    record = section_profile_record(sec, parametric=True)
    assert record["kind"] == "curves" and min(x for x, *_ in record["outer"]["points"]) == 0.0
    monkeypatch.setattr(native_caps, "writer_records_version", lambda: 4)
    assert section_profile_record(sec, parametric=True)["ifc_class"] == "IfcUShapeProfileDef"


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
def test_a_channel_adapy_wrote_without_a_position_stays_where_it_was(tmp_path, read, writer, measure):
    """Its own section parameters tell that it was drawn about the back of its web."""
    beam = ada.Beam("bm", (1, 1, 1), (2, 2.5, 3), "UNP200x10")
    path = _written(tmp_path, beam, writer)
    f = ifcopenshell.open(str(path))
    (profile,) = f.by_type("IfcUShapeProfileDef")
    profile.Position = None
    f.write(str(path))

    old = read(path)

    assert old.e1 is None and np.asarray(old.n1.p) == pytest.approx([1, 1, 1])
    _assert_same(measure(old), measure(beam))


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
def test_writing_a_channel_out_again_leaves_it_in_its_place(tmp_path, writer):
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile("U", FilletRadius=0.0115), **ROLLED))
    first = _seen_by_ifcopenshell(path)
    for _ in range(2):
        (read,) = _by_member_scan(path).get_all_physical_objects()
        path = _written(tmp_path, read, writer)
        _assert_same(_seen_by_ifcopenshell(path), first, volume=2e-4, place=1e-4)


@pytest.mark.parametrize("kind", ["T", "U"])
def test_a_rounded_corner_is_a_cylinder_in_step(tmp_path, kind, measure, pinned_backend):
    made = _File()
    r = {"T": 0.018, "U": 0.0115}[kind]
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile(kind, FilletRadius=r), **INCLINED))
    model = _by_ifcopenshell(path)
    (beam,) = model.get_all_physical_objects()
    here = measure(beam)
    model.to_stp(tmp_path / "a.stp")

    text = (tmp_path / "a.stp").read_text()
    assert len(re.findall(r"=\s*MANIFOLD_SOLID_BREP\s*\(", text)) == 1
    assert len(re.findall(r"=\s*CYLINDRICAL_SURFACE\s*\(", text)) == 2
    assert len(re.findall(r"=\s*PLANE\s*\(", text)) == {"T": 10, "U": 10}[kind]
    assert "B_SPLINE_SURFACE" not in text
    skip_reading_a_cylinder_back(pinned_backend)
    (again,) = ada.from_step(tmp_path / "a.stp").get_all_physical_objects()
    _assert_same(measure(again), here)


def test_a_second_file_read_into_a_model_keeps_its_own_places(tmp_path, measure):
    """The two files have the same ids: what was found of a profile in one says nothing of the other."""
    model = ada.Assembly("a")
    for i, at in enumerate([(0.0375, 0.0), (0.1, 0.02)]):
        new = _File()
        path = new.write(tmp_path / f"{i}.ifc", new.extruded(new.profile("U", at=at)))
        f = ifcopenshell.open(str(path))
        f.by_type("IfcSite")[0].Name, f.by_type("IfcBeam")[0].Name = f"s{i}", f"bm{i}"
        model.read_ifc(f)
        (beam,) = [b for b in model.get_all_physical_objects() if b.name == f"bm{i}"]
        _assert_same(measure(beam), _expected("U", 0.0, (0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1), at=at))


@pytest.mark.parametrize("reader", [_by_ifcopenshell, _by_member_scan], ids=["ifcopenshell", "member scan"])
def test_beams_that_share_a_profile_are_each_in_their_place(tmp_path, reader, measure):
    new = _File()
    profile = new.profile("U", FilletRadius=0.0115)
    path = new.write(tmp_path / "shared.ifc", new.extruded(profile))
    f = ifcopenshell.open(str(path))
    (first,) = f.by_type("IfcBeam")
    second = f.create_entity("IfcBeam", ifcopenshell.guid.new(), Name="bm2", Representation=first.Representation)
    at = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((3.0, 0.0, 0.0)))
    second.ObjectPlacement = f.createIfcLocalPlacement(None, at)
    f.by_type("IfcRelContainedInSpatialStructure")[0].RelatedElements = [first, second]
    f.by_type("IfcRelAssociatesMaterial")[0].RelatedObjects = [first, second]
    f.write(str(path))
    beams = {b.name: b for b in reader(path).get_all_physical_objects()}
    for name, x in (("bm", 0.0), ("bm2", 3.0)):
        _assert_same(measure(beams[name]), _expected("U", 0.0115, (x, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1)))
