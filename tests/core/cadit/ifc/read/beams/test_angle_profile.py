"""An IfcLShapeProfileDef read as an angle section, or as the exact body of a product that is no beam.

IFC centres the profile on its bounding box, with the heel at the lower left. An angle of adapy hangs below the top of its
web. Every file here is made from scratch, and is compared with its numbers and with the body ifcopenshell builds."""

from __future__ import annotations

import math
import pathlib
import re

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest
from tests.core.cadit.ifc.read.beams.test_profile_place import (
    INCLINED,
    LENGTH,
    PLACES,
    ROLLED,
    STRAIGHT,
    _assert_same,
    _File,
    _seen_by_ifcopenshell,
    skip_reading_a_cylinder_back,
    skip_without_full_scan,
)

import ada
from ada.cad import shape_cache
from ada.cadit.ifc.read import left_out_products
from ada.cadit.ifc.read.native_members import (
    ifc_members_to_part,
    load_members_or_model,
    native_members_available,
    native_takeoff_part,
)
from ada.cadit.ifc.read.native_reader import native_adacpp_ifc_available
from ada.fem.formats import conversion_report

CORNER = 1.0 - math.pi / 4.0
UNEQUAL = dict(Depth=0.15, Width=0.1, Thickness=0.01)
EQUAL = dict(Depth=0.1, Thickness=0.01)  # no Width: that is IFC's equal angle
ROUND = UNEQUAL | {"FilletRadius": 0.012}
ANGLES = {"unequal": UNEQUAL, "equal": EQUAL, "rounded": ROUND}


def _area(of: dict) -> float:
    h, t = of["Depth"], of["Thickness"]
    round_corners = of.get("FilletRadius", 0.0) ** 2 - 2 * of.get("EdgeRadius", 0.0) ** 2
    return t * (h + of.get("Width", h) - t) + CORNER * round_corners


def _angle(made: _File, of: dict, at=None, turned=(1, 0), ifc_class="IfcLShapeProfileDef"):
    given = {k: v if k.endswith("Slope") else v / made.unit for k, v in of.items()}
    at = at and made.f.createIfcAxis2Placement2D(made.point(*at), made.direction(*turned))
    return made.f.create_entity(ifc_class, "AREA", "prof", at, **given)


def _as_class(path: pathlib.Path, ifc_class: str) -> pathlib.Path:
    path.write_text(path.read_text().replace("IFCBEAM(", f"{ifc_class.upper()}("))
    return path


def _file(path, of=UNEQUAL, unit=1.0, frame=STRAIGHT, **place) -> pathlib.Path:
    made = _File(unit)
    return made.write(path, made.extruded(_angle(made, of, **place), **frame))


def _with_another_beam(path, x=5.0) -> pathlib.Path:
    """The file with a second beam in the same storey, of an I profile, which the native reader knows."""
    f = ifcopenshell.open(str(path))
    (first,) = f.by_type("IfcBeam")
    profile = f.createIfcIShapeProfileDef("AREA", "other", None, 0.1, 0.2, 0.006, 0.01)
    place = f.by_type("IfcExtrudedAreaSolid")[0]
    solid = f.createIfcExtrudedAreaSolid(profile, place.Position, place.ExtrudedDirection, place.Depth)
    axis, body = first.Representation.Representations
    body = f.createIfcShapeRepresentation(body.ContextOfItems, "Body", "SweptSolid", [solid])
    second = f.create_entity("IfcBeam", ifcopenshell.guid.new(), Name="other")
    second.Representation = f.createIfcProductDefinitionShape(None, None, [axis, body])
    at = f.createIfcAxis2Placement3D(f.createIfcCartesianPoint((x, 0.0, 0.0)))
    second.ObjectPlacement = f.createIfcLocalPlacement(None, at)
    f.by_type("IfcRelContainedInSpatialStructure")[0].RelatedElements = [first, second]
    f.by_type("IfcRelAssociatesMaterial")[0].RelatedObjects = [first, second]
    f.write(str(path))
    return path


@pytest.fixture(params=["ifcopenshell", "native"])
def read(request):
    if request.param == "native" and not native_adacpp_ifc_available():
        pytest.skip("the installed adacpp has no IFC reader")

    def one(path):
        (obj,) = ada.from_ifc(path, reader=request.param).get_all_physical_objects()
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


@pytest.mark.parametrize("unit", [1.0, 0.001], ids=["m", "mm"])
@pytest.mark.parametrize("frame", [STRAIGHT, INCLINED, ROLLED], ids=["straight", "inclined", "rolled"])
@pytest.mark.parametrize("place", PLACES)
@pytest.mark.parametrize("angle", ANGLES)
def test_a_beam_is_an_angle_where_the_file_has_it(tmp_path, read, measure, angle, place, frame, unit):
    of = ANGLES[angle]
    path = _file(tmp_path / "a.ifc", of, unit, frame, **PLACES[place])

    beam = read(path)

    assert type(beam) is ada.Beam
    sec = beam.section
    assert sec.type == ada.Section.TYPES.ANGULAR
    assert (sec.h, sec.w_btn, sec.t_w, sec.t_fbtn) == pytest.approx((of["Depth"], of.get("Width", 0.1), 0.01, 0.01))
    assert (sec.r or 0.0) == pytest.approx(of.get("FilletRadius", 0.0))
    here = measure(beam)
    assert here[0] == pytest.approx(_area(of) * LENGTH, rel=1e-6)
    _assert_same(here, _seen_by_ifcopenshell(path), volume=2e-4, place=1e-5)


def test_the_beam_keeps_the_line_of_the_file(tmp_path, read):
    beam = read(_file(tmp_path / "a.ifc"))
    assert np.asarray(beam.n1.p) == pytest.approx([0, 0, 0])
    assert np.asarray(beam.e1) == pytest.approx([0.05, -0.075, 0])


# -- a section by no more than the name of its profile ------------------------------------------------------------------- #
#: Profiles adapy cannot read, each with the name of a section that has the box of its dimensions
NAMED = {
    "C as an I": ("IfcCShapeProfileDef", "HEA200", (0.19, 0.2, 0.0085, 0.02)),
    "C as a channel": ("IfcCShapeProfileDef", "UNP200x10", (0.2, 0.075, 0.0085, 0.02)),
    "Z as an angle": ("IfcZShapeProfileDef", "L150x100x10", (0.15, 0.1, 0.01, 0.01)),
}


def _swept(made: _File, profile, how: str):
    if how == "revolved":
        axis = made.f.createIfcAxis1Placement(made.point(1, 0, 0), made.direction(0, 1, 0))
        return made.f.createIfcRevolvedAreaSolid(profile, made.place(), axis, math.pi / 2)
    solid = made.extruded(profile)
    if how == "tapered":
        solid = made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], profile)
    return solid


SWEPT = pytest.mark.parametrize("how", ["straight", "revolved", "tapered"])


@SWEPT
@pytest.mark.parametrize("named", NAMED)
def test_the_name_of_an_unknown_profile_makes_no_section(tmp_path, named, how):
    ifc_class, name, dimensions = NAMED[named]
    made = _File()
    profile = made.f.create_entity(ifc_class, "AREA", name, None, *dimensions)
    path = made.write(tmp_path / "a.ifc", _swept(made, profile, how))
    for reader in ["ifcopenshell"] + ["native"] * native_adacpp_ifc_available():
        with conversion_report.collect() as report:
            model = ada.from_ifc(path, reader=reader)
        kept = list(model.get_all_physical_objects())  # the exact body, where pythonocc is there to build it
        assert not [o for o in kept if isinstance(o, ada.Beam)]
        assert len(kept) + sum(f.count for f in report.of_kind(conversion_report.OMITTED)) == 1


@SWEPT
@pytest.mark.parametrize(
    "ifc_class,name,dimensions,area",
    [
        ("IfcRectangleProfileDef", "HEA200", (0.2, 0.19), 0.038),
        # the net area of a HEA200, in another outline
        ("IfcRectangleHollowProfileDef", "HEA200", (0.2, 0.19, 0.00667), 0.038 - 0.18666 * 0.17666),
        ("IfcCircleProfileDef", "TUB100x10", (0.1,), math.pi * 0.01),
    ],
    ids=["rectangle", "hollow", "circle"],
)
def test_the_name_of_another_section_is_not_believed(tmp_path, measure, ifc_class, name, dimensions, area, how):
    made = _File()
    profile = made.f.create_entity(ifc_class, "AREA", name, None, *dimensions)
    path = made.write(tmp_path / "a.ifc", _swept(made, profile, how))
    with conversion_report.collect() as report:
        (obj,) = ada.from_ifc(path, reader="ifcopenshell").get_all_physical_objects()
    assert not isinstance(obj, ada.Beam)
    assert any(f.reason.endswith("not as a beam with a section") for f in report.of_kind(conversion_report.NOTE))
    assert measure(obj)[0] == pytest.approx(area * (math.pi / 2 if how == "revolved" else LENGTH), rel=1e-6)


@pytest.mark.skipif(not native_members_available(), reason="the installed adacpp has no member scan")
def test_the_native_reader_does_not_believe_it_either(tmp_path, measure):
    made = _File()
    profile = made.f.createIfcRectangleProfileDef("AREA", "HEA200", None, 0.2, 0.19)
    path = made.write(tmp_path / "a.ifc", made.extruded(profile))
    (obj,) = ada.from_ifc(path, reader="native").get_all_physical_objects()
    assert not isinstance(obj, ada.Beam)
    assert measure(obj)[0] == pytest.approx(0.038 * LENGTH, rel=1e-6)


def test_the_name_of_the_right_section_is_taken(tmp_path, read, measure, request):
    """A box with rounded corners: the section has them sharp, which is reported."""
    made = _File()
    dimensions = (0.1, 0.2, 0.01, 0.01, 0.02)
    profile = made.f.createIfcRectangleHollowProfileDef("AREA", "RHS200x100x10x10", None, *dimensions)
    path = made.write(tmp_path / "a.ifc", made.extruded(profile))
    if request.node.callspec.params["read"] == "native":
        skip_without_full_scan(path)
    with conversion_report.collect() as report:
        beam = read(path)
    assert type(beam) is ada.Beam and beam.section.type == ada.Section.TYPES.BOX
    assert measure(beam)[0] == pytest.approx((0.02 - 0.08 * 0.18) * LENGTH, rel=1e-6)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert finding.reason.startswith("OuterFilletRadius, InnerFilletRadius left out")


# -- what a section has no value for ---------------------------------------------------------------------------------- #
def test_edge_radius_and_slope_are_reported(tmp_path, read, measure):
    path = _file(tmp_path / "a.ifc", ROUND | {"EdgeRadius": 0.005, "LegSlope": 0.02})
    with conversion_report.collect() as report:
        beam = read(path)
    assert beam.section.r == pytest.approx(0.012)
    assert measure(beam)[0] == pytest.approx(_area(ROUND) * LENGTH, rel=1e-6)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert finding.reason.startswith("EdgeRadius, LegSlope left out") and finding.count == 1


def test_a_radius_that_does_not_fit_is_reported(tmp_path, read, measure):
    path = _file(tmp_path / "a.ifc", UNEQUAL | {"FilletRadius": 0.095})
    with conversion_report.collect() as report:
        beam = read(path)
    assert measure(beam)[0] == pytest.approx(_area(UNEQUAL) * LENGTH, rel=1e-6)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert "does not fit" in finding.reason


def test_legs_thicker_than_the_profile_are_reported_as_lost(tmp_path):
    path = _file(tmp_path / "a.ifc", UNEQUAL | {"Thickness": 0.1})
    for reader in ("ifcopenshell", "native"):
        with conversion_report.collect() as report:
            model = ada.from_ifc(path, reader=reader)
        assert not list(model.get_all_physical_objects())
        (finding,) = report.of_kind(conversion_report.OMITTED)
        assert finding.count == 1 and "no legs of the thickness" in finding.reason


# -- what is no straight beam with an angle ---------------------------------------------------------------------------- #
@pytest.mark.parametrize("ifc_class", ["IfcBuildingElementProxy", "IfcColumn", "IfcPlate"])
def test_another_product_has_its_exact_body(tmp_path, read, measure, ifc_class):
    of = ROUND | {"EdgeRadius": 0.005}
    path = _file(tmp_path / "a.ifc", of, 0.001, ROLLED, **PLACES["moved and turned"])
    there = _seen_by_ifcopenshell(path)
    with conversion_report.collect() as report:
        obj = read(_as_class(path, ifc_class))
    assert not isinstance(obj, ada.Beam)
    here = measure(obj)
    # The corners of a plate's turned outline are rounded a little, whatever its profile
    assert here[0] == pytest.approx(_area(of) * LENGTH, rel=2e-5 if ifc_class == "IfcPlate" else 1e-6)
    _assert_same(here, there, volume=2e-4, place=1e-5)
    assert not report.of_kind(conversion_report.APPROXIMATED)


def test_the_slope_of_another_product_is_reported(tmp_path, read):
    path = _as_class(_file(tmp_path / "a.ifc", UNEQUAL | {"LegSlope": 0.02}), "IfcBuildingElementProxy")
    with conversion_report.collect() as report:
        read(path)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert finding.reason.startswith("LegSlope is not read")


def test_a_mirrored_angle_is_a_shape_and_said_to_be(tmp_path, read, measure):
    """No turning makes an angle of unequal legs from its mirror image. Its name says one, and is not believed."""
    made = _File()
    f, parent = made.f, _angle(made, ROUND, at=(0.05, 0.075))
    axes = made.direction(-1, 0), made.direction(0, 1)
    operator = f.createIfcCartesianTransformationOperator2D(*axes, made.point(0, 0), 1.0)
    profile = f.createIfcDerivedProfileDef("AREA", "L150x100x10", parent, operator)
    path = made.write(tmp_path / "a.ifc", made.extruded(profile))

    with conversion_report.collect() as report:
        obj = read(path)

    assert not isinstance(obj, ada.Beam)
    # By the numbers of the file: ifcopenshell 0.9 leaves the operator of a parametric profile out
    volume, box = measure(obj)
    assert volume == pytest.approx(_area(ROUND) * LENGTH, rel=1e-6)
    assert box == pytest.approx(np.array([[-0.1, 0, 0], [0, 0.15, LENGTH]]), abs=1e-6)
    assert any(f.reason.endswith("not as a beam with a section") for f in report.of_kind(conversion_report.NOTE))


@pytest.mark.parametrize("place", ["no Position", "top of the web at the origin"])
def test_a_tapered_angle_has_its_body(tmp_path, read, measure, place):
    """A tapered beam has no solid with an angle: not a beam then, but the body."""
    at = {} if place == "no Position" else dict(at=(0.05, -0.075))
    made = _File()
    solid = made.extruded(_angle(made, UNEQUAL, **at))
    end = _angle(made, UNEQUAL | {"Thickness": 0.02}, **at)
    solid = made.f.createIfcExtrudedAreaSolidTapered(*list(solid)[:4], end)
    volume, box = measure(read(made.write(tmp_path / "a.ifc", solid)))
    x, y = at.get("at", (0.0, 0.0))
    assert box == pytest.approx(np.array([[x - 0.05, y - 0.075, 0], [x + 0.05, y + 0.075, LENGTH]]), abs=1e-6)
    # the outline runs from t = 10 to 20 mm: the integral of t (h + w - t)
    assert volume == pytest.approx(LENGTH * (0.25 * 0.015 - 0.0007 / 3), rel=1e-6)


def test_a_revolved_angle_is_a_beam(tmp_path, read, measure):
    made = _File()
    axis = made.f.createIfcAxis1Placement(made.point(1, 0, 0), made.direction(0, 1, 0))
    profile = _angle(made, ROUND, at=(0.02, 0.01), turned=(0.6, 0.8))
    path = made.write(tmp_path / "a.ifc", made.f.createIfcRevolvedAreaSolid(profile, made.place(), axis, math.pi / 2))
    beam = read(path)
    assert type(beam) is ada.BeamRevolve and beam.section.type == ada.Section.TYPES.ANGULAR
    _assert_same(measure(beam), _seen_by_ifcopenshell(path), volume=2e-4, place=2e-4)


# -- the native reader, whose stream does not know the profile ---------------------------------------------------------- #
native = pytest.mark.skipif(not native_adacpp_ifc_available(), reason="the installed adacpp has no IFC reader")


@native
def test_the_native_reader_puts_it_beside_the_others(tmp_path):
    path = _with_another_beam(_file(tmp_path / "a.ifc"))
    skip_without_full_scan(path)
    with conversion_report.collect() as report:
        model = ada.from_ifc(path, reader="native")
    beams = {b.name: b for b in model.get_all_physical_objects()}
    assert set(beams) == {"bm", "other"} and all(type(b) is ada.Beam for b in beams.values())
    assert beams["bm"].parent is beams["other"].parent and beams["bm"].parent.name == "s"
    assert not report.of_kind(conversion_report.OMITTED)
    assert beams["bm"]._ifc_store is None and beams["bm"].material._ifc_store is None  # else it holds the file open


@native
@pytest.mark.parametrize("installed", [True, False], ids=["ifcopenshell", "no ifcopenshell"])
def test_what_the_native_reader_has_no_way_to_read_is_reported(tmp_path, monkeypatch, installed):
    from ada.cadit.ifc.backend import IfcOpenShellBackend

    path, opened = _with_another_beam(_file(tmp_path / "a.ifc")), []
    if installed:
        # A profile no reader knows: the text has none that is asked for, so the file is not opened again
        monkeypatch.setattr(left_out_products, "NOT_IN_STREAM", ("IfcNoSuchProfileDef",))
        monkeypatch.setattr(left_out_products, "_add_with_ifcopenshell", lambda *args: opened)
        monkeypatch.setattr(IfcOpenShellBackend, "available", lambda self: opened.append(self) or True)
    else:
        monkeypatch.setattr(IfcOpenShellBackend, "available", lambda self: False)
    with conversion_report.collect() as report:
        model = ada.from_ifc(path, reader="native")
    assert [b.name for b in model.get_all_physical_objects()] == ["other"]
    assert not opened
    (finding,) = report.of_kind(conversion_report.OMITTED)
    assert finding.count == 1 and "1 of 2 product(s) not read" in finding.reason


@pytest.mark.parametrize("cut_at", [1, 4 * 1024 * 1024 - 10], ids=["short file", "across two pieces"])
def test_the_profile_is_found_in_the_text(tmp_path, cut_at):
    path = tmp_path / "a.ifc"
    path.write_bytes(b" " * cut_at + b"#1=IFCLSHAPEPROFILEDEF(")
    assert left_out_products._names_a_profile(path)
    path.write_bytes(b" " * cut_at + b"#1=IFCUSHAPEPROFILEDEF(")
    assert not left_out_products._names_a_profile(path)


@native
def test_what_was_read_before_an_error_stays(tmp_path, monkeypatch):
    path = _with_another_beam(_file(tmp_path / "a.ifc"))

    def fails(*args):
        yield True
        raise RuntimeError("no more")

    monkeypatch.setattr(left_out_products, "_add_with_ifcopenshell", fails)
    assert left_out_products.add_left_out(path, set(), lambda names: None) == (1, 0)


@native
def test_an_angle_that_cuts_another_product(tmp_path, measure):
    """The stream leaves out a product with an opening it cannot read, though it knows the body."""
    made = _File()
    path = made.write(
        tmp_path / "a.ifc", made.extruded(made.f.createIfcRectangleProfileDef("AREA", "r", None, 0.4, 0.4))
    )
    f = made.f
    (beam,) = f.by_type("IfcBeam")
    solid = made.extruded(_angle(made, UNEQUAL))
    context = f.by_type("IfcGeometricRepresentationContext")[0]
    opening = f.create_entity("IfcOpeningElement", ifcopenshell.guid.new(), Name="cut")
    body = f.createIfcShapeRepresentation(context, "Body", "SweptSolid", [solid])
    opening.Representation = f.createIfcProductDefinitionShape(None, None, [body])
    opening.ObjectPlacement = f.createIfcLocalPlacement(beam.ObjectPlacement, made.place())
    f.create_entity(
        "IfcRelVoidsElement", ifcopenshell.guid.new(), RelatingBuildingElement=beam, RelatedOpeningElement=opening
    )
    f.write(str(path))
    for reader in ("ifcopenshell", "native"):
        if reader == "native":
            skip_without_full_scan(path)  # nor does its stream state that the product has an opening
        (obj,) = ada.from_ifc(path, reader=reader).get_all_physical_objects()
        assert measure(obj)[0] == pytest.approx((0.16 - _area(UNEQUAL)) * LENGTH, rel=1e-6)


@pytest.mark.skipif(not native_members_available(), reason="the installed adacpp has no member scan")
def test_the_member_scan_refuses_a_file_it_cannot_place_a_beam_of(tmp_path):
    """It does not give the ``Position`` of the profile: whoever asks for the members gets them by the full reader."""
    path = _with_another_beam(_file(tmp_path / "a.ifc"))
    with pytest.raises(ValueError, match="does not say where the IFCLSHAPEPROFILEDEF is"):
        ifc_members_to_part(path)
    assert native_takeoff_part(path, ".ifc") is None
    whole = load_members_or_model(path, ".ifc", lambda src, ext: ada.from_ifc(src, reader="ifcopenshell"))
    assert {b.name for b in whole.get_all_physical_objects()} == {"bm", "other"}


# -- STEP -------------------------------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("unit", [1.0, 0.001], ids=["m", "mm"])
@pytest.mark.parametrize("ifc_class", ["IfcBeam", "IfcBuildingElementProxy"])
def test_in_step_a_flat_face_is_a_plane_and_a_round_corner_a_cylinder(
    tmp_path, read, measure, pinned_backend, ifc_class, unit
):
    path = _as_class(_file(tmp_path / "a.ifc", ROUND, unit, INCLINED), ifc_class)
    obj = read(path)
    here = measure(obj)
    obj.get_assembly().to_stp(tmp_path / "a.stp")

    text = (tmp_path / "a.stp").read_text()
    counts = {
        k: len(re.findall(rf"=\s*{k}\s*\(", text)) for k in ("MANIFOLD_SOLID_BREP", "CYLINDRICAL_SURFACE", "PLANE")
    }
    assert counts == {"MANIFOLD_SOLID_BREP": 1, "CYLINDRICAL_SURFACE": 1, "PLANE": 8}
    skip_reading_a_cylinder_back(pinned_backend)
    (again,) = ada.from_step(tmp_path / "a.stp").get_all_physical_objects()
    _assert_same(measure(again), here)


def test_the_direct_way_to_step_refuses_the_file(tmp_path):
    """So that a converter takes the way through the model, which has the beam."""
    from ada.cadit.step.native_ifc_to_step import (
        native_ifc_to_step,
        native_ifc_to_step_available,
    )

    if not native_ifc_to_step_available():
        pytest.skip("the installed adacpp has no IFC to STEP writer")
    with pytest.raises(RuntimeError):
        native_ifc_to_step(_with_another_beam(_file(tmp_path / "a.ifc")), tmp_path / "a.stp")


# -- writing ----------------------------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("writer", [None, "native", "ifcopenshell"], ids=["default", "native", "ifcopenshell"])
@pytest.mark.parametrize("angle", ANGLES)
def test_written_out_again_it_is_the_same_beam(tmp_path, read, measure, writer, angle, request):
    if writer == "native":
        from ada.cadit.ifc.native_caps import native_writes_typed

        if not native_writes_typed():
            pytest.skip("the installed adacpp has no complete IFC writer")
    source = _file(tmp_path / "a.ifc", ANGLES[angle], 0.001, ROLLED, **PLACES["moved and turned"])
    beam = read(source)
    beam.get_assembly().to_ifc(tmp_path / "own.ifc", writer=writer)

    there = _seen_by_ifcopenshell(source)
    _assert_same(_seen_by_ifcopenshell(tmp_path / "own.ifc"), there, volume=2e-4, place=1e-5)
    if request.node.callspec.params["read"] == "native":
        skip_without_full_scan(tmp_path / "own.ifc")
    again = read(tmp_path / "own.ifc")
    assert again.section.equal_props(beam.section)
    _assert_same(measure(again), measure(beam))
    written = ifcopenshell.open(str(tmp_path / "own.ifc"))
    if kept := written.by_type("IfcLShapeProfileDef"):  # a model that ifcopenshell read has its file still
        assert len(kept) == 1 and writer != "native"
        return
    (profile,) = written.by_type("IfcArbitraryClosedProfileDef")
    if angle == "rounded":
        assert sum(s.is_a("IfcArcIndex") for s in profile.OuterCurve.Segments) == 1
    else:
        assert profile.OuterCurve.is_a("IfcPolyline")
