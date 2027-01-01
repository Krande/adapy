"""An I or a T that a file gives as the points of its outline: with the T upside down, off the axis, or lying on its side.

The body is compared with the one ifcopenshell builds from the same file, and the section with numbers worked out by hand.
"""

from __future__ import annotations

import re

import numpy as np
import pytest
from tests.core.cadit.ifc.read.beams.test_profile_place import (
    ROLLED,
    STRAIGHT,
    _by_ifcopenshell,
    _by_member_scan,
    _File,
    _seen_by_ifcopenshell,
)

import ada
from ada.cad import shape_cache
from ada.cadit.ifc.native_caps import native_writes_typed
from ada.cadit.ifc.read.native_members import members_to_part
from ada.fem.formats import conversion_report
from ada.sections.from_geometry import section_from_polyline

TYPES = ada.Section.TYPES


@pytest.fixture(params=[_by_ifcopenshell, _by_member_scan], ids=["ifcopenshell", "member scan"])
def read(request):
    def one(path):
        (obj,) = request.param(path).get_all_physical_objects()
        return obj

    return one


@pytest.fixture
def measure(pinned_backend):
    """The volume and the box of the solid of an object"""

    def of(obj) -> tuple[float, np.ndarray]:
        shape_cache.invalidate(obj.guid)  # a beam read back has the guid, and so the kept body, of the one written
        solid = obj.shape_global()
        box = pinned_backend.bbox(solid, optimal=True, use_mesh=False)
        return pinned_backend.volume(solid), np.reshape(box, (2, 3))

    return of


def _both_sides(right: list[tuple]) -> list[tuple]:
    return right + [(-x, y) for x, y in reversed(right)]


#: A flange 200 x 20 on a web 10 x 280, and an I with two such flanges. Both are 300 high with the middle at 0, 0.
T_UP = _both_sides([(0.005, -0.15), (0.005, 0.13), (0.1, 0.13), (0.1, 0.15)])
T_DOWN = [(x, -y) for x, y in T_UP]
I_UP = _both_sides([(0.1, -0.15), (0.1, -0.13), (0.005, -0.13), (0.005, 0.13), (0.1, 0.13), (0.1, 0.15)])
OUTLINES = {"T": T_UP, "T upside down": T_DOWN, "I": I_UP}

#: h, w_top, w_btn, t_w, t_ftop, t_fbtn. A T has a stub as wide as its web for a bottom flange.
SIZES = {"T": (0.3, 0.2, 0.01, 0.01, 0.02, 0.02), "I": (0.3, 0.2, 0.2, 0.01, 0.02, 0.02)}

# By hand, with the thin-walled formulas the section properties follow:
#   T: Ax = 0.2 * 0.02 + 0.28 * 0.01, its centroid at (0.004 * 0.29 + 0.0028 * 0.14) / Ax = 0.228235 from the end of the web
#      Ix = 1.3 * (0.2 * 0.02**3 + 0.28 * 0.01**3) / 3,  Iz = (0.28 * 0.01**3 + 0.02 * 0.2**3) / 12
#      Iy = (0.2 * 0.02**3 + 0.01 * 0.28**3) / 12 + 0.004 * 0.061765**2 + 0.0028 * 0.088235**2
#      Sy = 0.004 * 0.061765 + 0.01 * 0.051765**2 / 2 = 2.604567e-4,  Sz = (0.02 * 0.2**2 + 0.28 * 0.01**2) / 8 = 1.035e-4
#      Shary = Iz / Sz * 0.02,  Sharz = Iy / Sy * 0.01
#   I: Sy = 0.004 * 0.14 + 0.01 * 0.13**2 / 2 = 6.445e-4,  Sz = (0.04 * 0.2**2 + 0.26 * 0.01**2) / 8 = 2.0325e-4
PROPERTIES = {
    "T": dict(Ax=0.0068, Ix=8.14667e-7, Iy=5.54855e-5, Iz=1.335667e-5, Shary=2.58100e-3, Sharz=2.13031e-3),
    "I": dict(Ax=0.0106, Ix=1.49933e-6, Iy=1.717133e-4, Iz=2.668833e-5, Shary=5.25232e-3, Sharz=2.66429e-3),
}


def _assert_is(section: ada.Section, kind: str) -> None:
    assert section.type == {"T": TYPES.TPROFILE, "I": TYPES.IPROFILE}[kind]
    sizes = [getattr(section, k) for k in ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn")]
    assert sizes == pytest.approx(SIZES[kind])
    for name, value in PROPERTIES[kind].items():
        assert getattr(section.properties, name) == pytest.approx(value, rel=1e-5), name


def _moved(points, by) -> list[tuple]:
    return [(x + by[0], y + by[1]) for x, y in points]


def _profile(made: _File, points, name="prof"):
    curve = made.f.createIfcPolyline([made.point(*p) for p in [*points, points[0]]])
    return made.f.createIfcArbitraryClosedProfileDef("AREA", name, curve)


def _straight(path, points, unit=1.0, frame=STRAIGHT):
    made = _File(unit)
    return made.write(path, made.extruded(_profile(made, points), **frame))


@pytest.mark.parametrize("unit", [1.0, 0.001], ids=["m", "mm"])
# Of a beam that is not rolled the box is the same with its section upside down
@pytest.mark.parametrize("frame", [STRAIGHT, ROLLED], ids=["straight", "rolled"])
@pytest.mark.parametrize("by", [(0, 0), (0.1, 0.15)], ids=["centred", "corner on the axis"])
@pytest.mark.parametrize("outline", OUTLINES)
def test_an_outline_is_the_section_it_shows_where_the_file_has_it(tmp_path, read, measure, outline, by, frame, unit):
    path = _straight(tmp_path / "a.ifc", _moved(OUTLINES[outline], by), unit, frame)

    with conversion_report.collect() as report:
        beam = read(path)
        _assert_is(beam.section, outline[0])

    assert type(beam) is ada.Beam
    volume, box = measure(beam)
    expected_volume, expected_box = _seen_by_ifcopenshell(path)
    assert volume == pytest.approx(expected_volume, rel=1e-5)
    assert box == pytest.approx(expected_box, abs=1e-5)
    if frame is STRAIGHT:
        low = np.array([-0.1 + by[0], -0.15 + by[1], 0])
        assert box == pytest.approx(np.array([low, low + [0.2, 0.3, 2.0]]), abs=1e-6)
    assert report.findings == []


@pytest.mark.parametrize("by", [(0, 0), (0.05, 0.1)], ids=["centred", "off the axis"])
@pytest.mark.parametrize("outline", ["T", "I"])
def test_a_section_lying_on_its_side_keeps_its_outline(tmp_path, read, measure, outline, by):
    path = _straight(tmp_path / "a.ifc", _moved([(-y, x) for x, y in OUTLINES[outline]], by), frame=ROLLED)

    beam = read(path)

    assert beam.section.type == TYPES.POLY
    volume, box = measure(beam)
    expected_volume, expected_box = _seen_by_ifcopenshell(path)
    assert volume == pytest.approx(expected_volume, rel=1e-5)
    assert box == pytest.approx(expected_box, abs=1e-5)


@pytest.mark.parametrize("outline", ["T", "T upside down"])
def test_the_order_of_the_points_does_not_matter(outline):
    points = OUTLINES[outline]
    for start in range(len(points)):
        turned = points[start:] + points[:start]
        _assert_is(section_from_polyline(turned, name="a"), "T")
        _assert_is(section_from_polyline(turned[::-1], name="a"), "T")


@pytest.mark.parametrize("overhang", [0.0005, 0.002])
def test_a_narrow_flange_is_found_on_its_side(tmp_path, read, measure, overhang):
    """The centroid is next to the middle of the height then."""
    w = 0.005 + overhang
    points = _both_sides([(w, -0.15), (w, -0.145), (0.005, -0.145), (0.005, 0.15)])
    path = _straight(tmp_path / "a.ifc", points, frame=ROLLED)

    beam = read(path)

    assert (beam.section.w_top, beam.section.t_w) == pytest.approx((2 * w, 0.01))
    assert np.asarray(beam.up) == pytest.approx(-np.cross(ROLLED["z"], ROLLED["x"]))
    assert measure(beam)[1] == pytest.approx(_seen_by_ifcopenshell(path)[1], abs=1e-5)


def _along_an_arc(made: _File, points):
    """A leg of 1 m along z and a quarter bend to y: the body, and its path"""
    bend = 1.0 - np.sqrt(0.5)
    path = [[0, 0, 0], [0, 0, 1], [0, bend, 1 + np.sqrt(0.5)], [0, 1, 2]]
    f = made.f
    coords = f.createIfcCartesianPointList3D([[float(c) for c in p] for p in path])
    path = f.createIfcIndexedPolyCurve(coords, [f.createIfcLineIndex([1, 2]), f.createIfcArcIndex([2, 3, 4])], False)
    args = _profile(made, points), made.place(), path, None, None, made.direction(1, 0, 0)
    return f.createIfcFixedReferenceSweptAreaSolid(*args), path


def _along_a_polyline(made: _File, points):
    path = made.f.createIfcPolyline([made.point(0, 0, 0), made.point(0, 0, 1), made.point(0, 1, 2)])
    args = _profile(made, points), made.place(), path, None, None, made.direction(1, 0, 0)
    return made.f.createIfcFixedReferenceSweptAreaSolid(*args), path


def _swept(tmp_path, points, how=_along_an_arc):
    made = _File()
    solid, path = how(made, points)
    file = made.write(tmp_path / "a.ifc", solid)
    (axis,) = [r for r in made.f.by_type("IfcShapeRepresentation") if r.RepresentationIdentifier == "Axis"]
    axis.Items = [path]
    made.f.write(str(file))
    return file


@pytest.mark.parametrize("outline", ["T", "T upside down"])
def test_a_beam_swept_along_an_arc(tmp_path, measure, outline):
    path = _swept(tmp_path, OUTLINES[outline])

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamSweep
    _assert_is(beam.section, "T")
    # The flange is on the inside of the bend or on the outside: 5 % of the volume
    volume, box = measure(beam)
    expected_volume, expected_box = _seen_by_ifcopenshell(path)
    assert volume == pytest.approx(expected_volume, rel=2e-3)
    assert box == pytest.approx(expected_box, abs=1e-3)


def test_a_beam_swept_along_straight_legs_is_turned_too(tmp_path):
    up = {}
    for outline in ("T", "T upside down"):
        file = _swept(tmp_path, OUTLINES[outline], _along_a_polyline)
        (beam,) = _by_ifcopenshell(file).get_all_physical_objects()
        assert type(beam) is ada.BeamSweep
        _assert_is(beam.section, "T")
        up[outline] = np.asarray(beam.up)
    assert up["T upside down"] == pytest.approx(-up["T"])


@pytest.mark.parametrize("by", [(0, 0), (0.1, 0.15)], ids=["centred", "corner on the axis"])
@pytest.mark.parametrize("outline", ["T", "T upside down"])
def test_a_revolved_beam(tmp_path, measure, outline, by):
    made = _File()
    axis = made.f.createIfcAxis1Placement(made.point(0, -3, 0), made.direction(1, 0, 0))
    profile = _profile(made, _moved(OUTLINES[outline], by))
    path = made.write(tmp_path / "a.ifc", made.f.createIfcRevolvedAreaSolid(profile, made.place(), axis, 0.5))

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamRevolve
    _assert_is(beam.section, "T")
    # Pappus: the centroid of the T is 0.078235 from the middle, towards its flange
    to_centroid = 3 + by[1] + (0.078235 if outline == "T" else -0.078235)
    volume, box = measure(beam)
    assert volume == pytest.approx(0.0068 * 0.5 * to_centroid, rel=1e-5)
    assert box == pytest.approx(_seen_by_ifcopenshell(path)[1], abs=1e-3)


def _tapered(tmp_path, points, end_points):
    made = _File()
    solid = made.extruded(_profile(made, points), **ROLLED)
    solid = made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], _profile(made, end_points, "end"))
    return made.write(tmp_path / "a.ifc", solid)


@pytest.mark.parametrize("outline", ["T", "T upside down"])
def test_a_tapered_beam(tmp_path, measure, outline):
    smaller = [(0.8 * x, 0.8 * y) for x, y in OUTLINES[outline]]
    path = _tapered(tmp_path, OUTLINES[outline], smaller)

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamTapered
    _assert_is(beam.section, "T")
    assert (beam.taper.h, beam.taper.w_top, beam.taper.t_w) == pytest.approx((0.24, 0.16, 0.008))
    volume, box = measure(beam)
    assert volume == pytest.approx(2.0 * 0.0068 * (1 + 0.8 + 0.64) / 3, rel=1e-5)
    assert box == pytest.approx(_seen_by_ifcopenshell(path)[1], abs=1e-5)


def test_a_tapered_beam_whose_parametric_profiles_are_turned(tmp_path, measure):
    made = _File()
    half_turn = dict(at=(0, 0), turned=(-1, 0))
    solid = made.extruded(made.profile("T", **half_turn), **ROLLED)
    end = made.profile("T", name="end", Depth=0.16, **half_turn)
    solid = made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], end)
    path = made.write(tmp_path / "a.ifc", solid)

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.BeamTapered
    assert measure(beam)[1] == pytest.approx(_seen_by_ifcopenshell(path)[1], abs=1e-5)


def test_a_tapered_beam_with_its_end_the_other_way_up_is_a_shape_and_said_to_be(tmp_path):
    path = _tapered(tmp_path, T_UP, T_DOWN)

    with conversion_report.collect() as report:
        (obj,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert not isinstance(obj, ada.Beam)
    assert ["read as a shape" in f.reason for f in report.findings] == [True]


@pytest.mark.parametrize("outline", ["T", "T upside down"])
def test_a_member_record_without_an_extrusion(outline):
    """Only its reference line says where the beam is, and the frame of its profile which way is up."""
    points = [*OUTLINES[outline], OUTLINES[outline][0]]
    record = dict(
        id=1, name="bm", ifc_class="IFCBEAM", profile_type="IFCARBITRARYCLOSEDPROFILEDEF", profile_name="prof"
    )
    record |= dict(p1=(0, 0, 0), p2=(0, 0, 2), normal=(0, 0, 1), xdir=(1, 0, 0), placement=np.eye(4).ravel().tolist())
    record |= dict(outline=points, outer_curve=dict(kind="polyline", points=points))

    (beam,) = members_to_part([record]).get_all_physical_objects()

    _assert_is(beam.section, "T")
    assert np.asarray(beam.up) == pytest.approx([0, 1 if outline == "T" else -1, 0])


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@pytest.mark.parametrize("by", [(0, 0), (0.1, 0.15)], ids=["centred", "corner on the axis"])
def test_written_out_again_it_is_where_it_was(tmp_path, measure, writer, by):
    if writer == "native" and not native_writes_typed():
        pytest.skip("the installed adacpp has no complete IFC writer")
    path = _straight(tmp_path / "a.ifc", _moved(T_DOWN, by), frame=ROLLED)
    _by_ifcopenshell(path).to_ifc(tmp_path / "b.ifc", writer=writer)

    expected_volume, expected_box = _seen_by_ifcopenshell(path)
    volume, box = _seen_by_ifcopenshell(tmp_path / "b.ifc")
    assert volume == pytest.approx(expected_volume, rel=1e-5)
    assert box == pytest.approx(expected_box, abs=1e-5)
    (beam,) = _by_ifcopenshell(tmp_path / "b.ifc").get_all_physical_objects()
    _assert_is(beam.section, "T")
    assert measure(beam)[1] == pytest.approx(expected_box, abs=1e-5)


def _deck(path, points, fem_format, suffix) -> str:
    path.mkdir()
    model = _by_ifcopenshell(_straight(path / "a.ifc", points))
    (beam,) = model.get_all_physical_objects()
    beam.parent.fem = beam.parent.to_fem_obj(1.0, "line")
    model.to_fem("m", fem_format, scratch_dir=path, overwrite=True)
    (deck,) = path.rglob(f"*{suffix}")
    return deck.read_text()


def test_a_sesam_deck_has_the_same_section_and_the_opposite_up(tmp_path):
    """GBEAMG (area, IX, IY, IZ, ...) and GIORH (the plates) state the section, GUNIVEC its local z."""
    cards = {}
    for outline, points in (("up", T_UP), ("down", T_DOWN)):
        lines = iter(_deck(tmp_path / outline, points, "sesam", "T1.FEM").splitlines())
        for line in lines:
            name, *values = line.split()
            if name in ("GBEAMG", "GIORH", "GUNIVEC"):
                rows = {"GBEAMG": 3, "GIORH": 2, "GUNIVEC": 0}[name]
                values += " ".join(next(lines) for _ in range(rows)).split()
                cards[outline, name] = [float(v) for v in values]

    assert cards["down", "GBEAMG"][2:6] == pytest.approx([0.0068, 8.14667e-7, 5.54855e-5, 1.335667e-5], rel=1e-5)
    assert cards["down", "GBEAMG"] == pytest.approx(cards["up", "GBEAMG"])
    assert cards["down", "GIORH"] == pytest.approx(cards["up", "GIORH"])
    assert cards["up", "GUNIVEC"][1:] == [0, 1, 0]
    assert cards["down", "GUNIVEC"][1:] == [0, -1, 0]


def test_a_code_aster_deck_has_its_torsion_constant(tmp_path):
    deck = _deck(tmp_path / "down", T_DOWN, "code_aster", ".comm")
    values = re.search(r"CARA = \('A', 'IY', 'IZ', 'JX'\),\s*VALE = \(([^)]*)\)", deck).group(1)
    assert [float(v) for v in values.split(",")] == pytest.approx(
        [0.0068, 5.54855e-5, 1.335667e-5, 8.14667e-7], rel=1e-5
    )
