"""Asymmetric I and channel sections through IFC and STEP.

An I or channel section whose top and bottom flanges differ cannot be stated by a symmetric IFC
profile (``IfcIShapeProfileDef`` / ``IfcUShapeProfileDef``). Writing it from its outline keeps its
exact body (including rounded web-flange corners) in every writer and reader, while an
``IfcAsymmetricIShapeProfileDef`` in a file is read back as an ``IPROFILE`` section with both
flanges and its stated placement.
"""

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
    load_members_or_model,
    native_members_available,
)
from ada.cadit.ifc.sections_props import write_profile_section_props
from ada.fem.formats import conversion_report

LENGTH = 2.0
CORNER = 1.0 - math.pi / 4.0
HALF = math.sqrt(0.5)
STRAIGHT = dict(origin=(0, 0, 0), x=(1, 0, 0), z=(0, 0, 1))
INCLINED = dict(origin=(1, 2, 3), x=(1, 0, 0), z=(0, HALF, HALF))
ROLLED = dict(origin=(1, 2, 3), x=(0.6, 0.8 * HALF, -0.8 * HALF), z=(0, HALF, HALF))


class _IfcFile:
    """Minimal IFC file with one straight beam, in IFC2X3, IFC4 or IFC4X3_ADD2 and in m or mm."""

    def __init__(self, schema: str = "IFC4", unit: float = 1.0):
        self.f = ifcopenshell.file(schema=schema)
        self.schema = schema
        self.unit = unit

    def point(self, *coords):
        return self.f.createIfcCartesianPoint([float(v) / self.unit for v in coords])

    def direction(self, *coords):
        return self.f.createIfcDirection([float(v) for v in coords])

    def place(self, origin=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
        return self.f.createIfcAxis2Placement3D(self.point(*origin), self.direction(*z), self.direction(*x))

    def asymmetric_i(
        self,
        *,
        h: float = 0.3,
        w_top: float = 0.1,
        w_btn: float = 0.3,
        t_w: float = 0.01,
        t_ftop: float | None = 0.02,
        t_fbtn: float = 0.02,
        r_top: float | None = None,
        r_btn: float | None = None,
        at=None,
        turned=(1, 0),
        name: str = "asym_i",
    ):
        s = self.unit
        pos = at and self.f.createIfcAxis2Placement2D(self.point(*at), self.direction(*turned))
        if self.schema == "IFC2X3":
            attrs = dict(
                OverallWidth=w_btn / s,
                OverallDepth=h / s,
                WebThickness=t_w / s,
                FlangeThickness=t_fbtn / s,
                TopFlangeWidth=w_top / s,
            )
            if t_ftop is not None:
                attrs["TopFlangeThickness"] = t_ftop / s
            if r_btn is not None:
                attrs["FilletRadius"] = r_btn / s
            if r_top is not None:
                attrs["TopFlangeFilletRadius"] = r_top / s
        else:
            attrs = dict(
                BottomFlangeWidth=w_btn / s,
                OverallDepth=h / s,
                WebThickness=t_w / s,
                BottomFlangeThickness=t_fbtn / s,
                TopFlangeWidth=w_top / s,
            )
            if t_ftop is not None:
                attrs["TopFlangeThickness"] = t_ftop / s
            if r_btn is not None:
                attrs["BottomFlangeFilletRadius"] = r_btn / s
            if r_top is not None:
                attrs["TopFlangeFilletRadius"] = r_top / s
        return self.f.create_entity("IfcAsymmetricIShapeProfileDef", "AREA", name, pos, **attrs)

    def extruded(self, profile, **frame):
        return self.f.createIfcExtrudedAreaSolid(
            profile, self.place(**frame), self.direction(0, 0, 1), LENGTH / self.unit
        )

    def write(self, path, solid):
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
        items = [("Axis", "Curve3D", axis), ("Body", "SweptSolid", solid)]
        shape = [f.createIfcShapeRepresentation(context, a, b, [item]) for a, b, item in items]
        beam = f.create_entity("IfcBeam", new(), Name="bm")
        beam.ObjectPlacement = f.createIfcLocalPlacement(None, self.place())
        beam.Representation = f.createIfcProductDefinitionShape(None, None, shape)
        f.create_entity("IfcRelContainedInSpatialStructure", new(), RelatedElements=[beam], RelatingStructure=site)
        steel = f.createIfcMaterial("S355")
        f.create_entity("IfcRelAssociatesMaterial", new(), RelatedObjects=[beam], RelatingMaterial=steel)
        f.write(str(path))
        return path


def _by_ifcopenshell(path):
    return ada.from_ifc(path, reader="ifcopenshell")


def _by_member_scan(path):
    if not native_members_available():
        pytest.skip("the installed adacpp has no member scan")
    return ifc_members_to_part(path)


@pytest.fixture(params=[_by_ifcopenshell, _by_member_scan], ids=["ifcopenshell", "member scan"])
def read(request):
    def one(path):
        (obj,) = request.param(path).get_all_physical_objects()
        return obj

    return one


def _measure(backend, obj) -> tuple[float, np.ndarray]:
    shape_cache.invalidate(obj.guid)
    solid = obj.shape_global()
    return backend.volume(solid), np.reshape(backend.bbox(solid, optimal=True, use_mesh=False), (2, 3))


def _seen_by_ifcopenshell(path) -> tuple[float, np.ndarray]:
    import ifcopenshell.geom
    import ifcopenshell.util.shape as shape

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    settings.set("mesher-angular-deflection", 0.02)
    settings.set("mesher-linear-deflection", 1e-5)
    f = ifcopenshell.open(str(path))
    (beam,) = f.by_type("IfcBeam")
    geometry = ifcopenshell.geom.create_shape(settings, beam).geometry
    vertices = shape.get_vertices(geometry)
    return shape.get_volume(geometry), np.array([vertices.min(axis=0), vertices.max(axis=0)])


def _assert_same(a, b, volume=1e-5, place=1e-5):
    assert a[0] == pytest.approx(b[0], rel=volume)
    assert a[1] == pytest.approx(b[1], abs=place)


def _write_beam(tmp_path, beam, writer, schema="IFC4X3_add2", units="m"):
    if writer == "native":
        from ada.cadit.ifc.native_caps import native_writes_typed

        if not native_writes_typed():
            pytest.skip("the installed adacpp has no complete IFC writer")
    model = ada.Assembly("a", schema=schema) / (ada.Part("p") / beam)
    if units != "m":
        model.units = units
    path = tmp_path / "out.ifc"
    model.to_ifc(path, writer=writer)
    return path


def _asymmetric_sections() -> dict[str, tuple[ada.Section, float, int]]:
    """Named asymmetric sections with their expected cross-sectional area and filleted corner count."""
    I = ada.Section.TYPES.IPROFILE
    U = ada.Section.TYPES.CHANNEL
    return {
        "wider bottom": (
            ada.Section("wb", I, h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=0.02, t_fbtn=0.02),
            0.1 * 0.02 + 0.3 * 0.02 + 0.26 * 0.01,
            0,
        ),
        "wider top": (
            ada.Section("wt", I, h=0.3, w_top=0.3, w_btn=0.1, t_w=0.01, t_ftop=0.02, t_fbtn=0.02),
            0.3 * 0.02 + 0.1 * 0.02 + 0.26 * 0.01,
            0,
        ),
        "unequal thickness": (
            ada.Section("ut", I, h=0.3, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.01, t_fbtn=0.03),
            0.2 * 0.01 + 0.2 * 0.03 + 0.26 * 0.01,
            0,
        ),
        "unequal flanges with fillet": (
            ada.Section("uf_r", I, h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=0.015, t_fbtn=0.025, r=0.01),
            0.1 * 0.015 + 0.3 * 0.025 + 0.26 * 0.01 + 4 * CORNER * 0.01**2,
            4,
        ),
        "vanishing top flange": (
            ada.Section("vtop", I, h=0.3, w_top=0.01, w_btn=0.2, t_w=0.01, t_ftop=0.0, t_fbtn=0.02),
            0.2 * 0.02 + 0.28 * 0.01,
            0,
        ),
        "vanishing bottom flange": (
            ada.Section("vbtn", I, h=0.3, w_top=0.2, w_btn=0.01, t_w=0.01, t_ftop=0.02, t_fbtn=0.0),
            0.2 * 0.02 + 0.28 * 0.01,
            0,
        ),
        "asymmetric channel width": (
            ada.Section("uc_w", U, h=0.2, w_top=0.1, w_btn=0.06, t_w=0.01, t_ftop=0.015, t_fbtn=0.015),
            0.1 * 0.015 + 0.06 * 0.015 + 0.17 * 0.01,
            0,
        ),
        "asymmetric channel thickness with fillet": (
            ada.Section("uc_tr", U, h=0.2, w_top=0.1, w_btn=0.08, t_w=0.01, t_ftop=0.01, t_fbtn=0.02, r=0.01),
            0.1 * 0.01 + 0.08 * 0.02 + 0.17 * 0.01 + 2 * CORNER * 0.01**2,
            2,
        ),
    }


@pytest.mark.parametrize("case", list(_asymmetric_sections()))
@pytest.mark.parametrize("writer", [None, "native", "ifcopenshell"], ids=["default", "native", "ifcopenshell"])
def test_asymmetric_section_written_and_seen_right(tmp_path, pinned_backend, read, case, writer):
    """All three writers emit the true outline; ifcopenshell and both adapy readers agree on volume and box."""
    sec, area, arcs = _asymmetric_sections()[case]
    beam = ada.Beam("bm", (0, 0, 0), (0, 0, LENGTH), sec=sec)
    here = _measure(pinned_backend, beam)
    assert here[0] == pytest.approx(area * LENGTH, rel=1e-5)

    path = _write_beam(tmp_path, beam, writer)
    f = ifcopenshell.open(str(path))
    assert not f.by_type("IfcIShapeProfileDef")
    assert not f.by_type("IfcUShapeProfileDef")
    (profile,) = f.by_type("IfcArbitraryClosedProfileDef")
    if arcs:
        assert sum(s.is_a("IfcArcIndex") for s in profile.OuterCurve.Segments) == arcs

    _assert_same(_seen_by_ifcopenshell(path), here, volume=2e-4, place=1e-4)
    again = read(path)
    assert type(again) is ada.Beam
    assert again.section.equal_props(sec)
    _assert_same(_measure(pinned_backend, again), here)


@pytest.mark.parametrize("schema", ["IFC4", "IFC4X3_add2"])
@pytest.mark.parametrize("units", ["m", "mm"])
@pytest.mark.parametrize("writer", [None, "native", "ifcopenshell"], ids=["default", "native", "ifcopenshell"])
def test_asymmetric_i_schemas_and_units(tmp_path, pinned_backend, read, schema, units, writer):
    sec = ada.Section(
        "asym", ada.Section.TYPES.IPROFILE, h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=0.02, t_fbtn=0.02, r=0.01
    )
    beam = ada.Beam("bm", (1, 2, 3), (1, 2 + LENGTH * HALF, 3 + LENGTH * HALF), sec=sec)
    here = _measure(pinned_backend, beam)

    path = _write_beam(tmp_path, beam, writer, schema=schema, units=units)
    _assert_same(_seen_by_ifcopenshell(path), here, volume=2e-4, place=1e-4)
    again = read(path)
    assert again.section.equal_props(sec)
    _assert_same(_measure(pinned_backend, again), here)


@pytest.mark.parametrize("writer", [None, "native", "ifcopenshell"], ids=["default", "native", "ifcopenshell"])
def test_symmetric_sections_stay_parametric(tmp_path, writer):
    I = ada.Section.TYPES.IPROFILE
    U = ada.Section.TYPES.CHANNEL
    T = ada.Section.TYPES.TPROFILE
    sections = [
        (
            ada.Section("sym_i", I, h=0.3, w_top=0.2, w_btn=0.2, t_w=0.01, t_ftop=0.02, t_fbtn=0.02, r=0.01),
            "IfcIShapeProfileDef",
        ),
        (
            ada.Section("sym_i_fp", I, h=0.3, w_top=0.2, w_btn=0.2 + 1e-8, t_w=0.01, t_ftop=0.02, t_fbtn=0.02, r=0.01),
            "IfcIShapeProfileDef",
        ),
        (
            ada.Section("sym_u", U, h=0.2, w_top=0.1, w_btn=0.1, t_w=0.01, t_ftop=0.015, t_fbtn=0.015, r=0.01),
            "IfcUShapeProfileDef",
        ),
        (
            ada.Section("sym_t", T, h=0.2, w_top=0.2, t_w=0.01, t_ftop=0.015, r=0.01),
            "IfcTShapeProfileDef",
        ),
    ]
    for sec, expected_class in sections:
        beam = ada.Beam(f"bm_{sec.name}", (0, 0, 0), (0, 0, LENGTH), sec=sec)
        sub = tmp_path / sec.name
        sub.mkdir()
        path = _write_beam(sub, beam, writer)
        f = ifcopenshell.open(str(path))
        (profile,) = f.by_type("IfcParameterizedProfileDef")
        assert profile.is_a(expected_class)


@pytest.mark.parametrize("schema", ["IFC2X3", "IFC4", "IFC4X3_ADD2"])
@pytest.mark.parametrize("unit", [1.0, 0.001], ids=["m", "mm"])
@pytest.mark.parametrize(
    "frame,place",
    [
        (STRAIGHT, {}),
        (INCLINED, dict(at=(0.05, -0.04))),
        (ROLLED, dict(at=(0.02, 0.03), turned=(math.cos(0.4), math.sin(0.4)))),
    ],
    ids=["straight", "moved", "rolled+turned"],
)
def test_read_ifc_asymmetric_i_profile_as_beam(tmp_path, pinned_backend, schema, unit, frame, place):
    """An IfcAsymmetricIShapeProfileDef is read as a Beam with an IPROFILE section in IFC2X3, IFC4 and IFC4X3."""
    made = _IfcFile(schema=schema, unit=unit)
    profile = made.asymmetric_i(
        h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=0.015, t_fbtn=0.025, r_top=0.01, r_btn=0.01, **place
    )
    path = made.write(tmp_path / "asym.ifc", made.extruded(profile, **frame))

    with conversion_report.collect() as report:
        (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.Beam
    assert beam.section.type == ada.Section.TYPES.IPROFILE
    assert beam.section.h == pytest.approx(0.3)
    assert beam.section.w_top == pytest.approx(0.1)
    assert beam.section.w_btn == pytest.approx(0.3)
    assert beam.section.t_w == pytest.approx(0.01)
    assert beam.section.t_ftop == pytest.approx(0.015)
    assert beam.section.t_fbtn == pytest.approx(0.025)
    assert beam.section.r == pytest.approx(0.01)
    assert not report.of_kind(conversion_report.APPROXIMATED)
    _assert_same(_measure(pinned_backend, beam), _seen_by_ifcopenshell(path), volume=2e-4, place=1e-4)


def test_read_ifc2x3_asymmetric_i_omitted_top_flange_thickness(tmp_path, pinned_backend):
    """When TopFlangeThickness is omitted, it equals the bottom flange thickness."""
    made = _IfcFile(schema="IFC2X3")
    profile = made.asymmetric_i(h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=None, t_fbtn=0.02)
    path = made.write(tmp_path / "asym2x3.ifc", made.extruded(profile, **STRAIGHT))

    (beam,) = _by_ifcopenshell(path).get_all_physical_objects()
    assert type(beam) is ada.Beam
    assert beam.section.t_ftop == pytest.approx(0.02)
    assert beam.section.t_fbtn == pytest.approx(0.02)
    _assert_same(_measure(pinned_backend, beam), _seen_by_ifcopenshell(path), volume=2e-4, place=1e-4)


@pytest.mark.parametrize(
    "r_top,r_btn,expected_r,reported_attr",
    [
        (0.01, 0.02, 0.01, "BottomFlangeFilletRadius"),
        (0.02, 0.01, 0.01, "TopFlangeFilletRadius"),
        (None, 0.015, None, "BottomFlangeFilletRadius"),
    ],
    ids=["larger bottom", "larger top", "only bottom"],
)
def test_read_asymmetric_i_different_fillet_radii_reported(
    tmp_path, pinned_backend, r_top, r_btn, expected_r, reported_attr
):
    """Two different fillet radii keep the smaller one and report the other."""
    made = _IfcFile(schema="IFC4")
    profile = made.asymmetric_i(
        h=0.3, w_top=0.12, w_btn=0.28, t_w=0.01, t_ftop=0.02, t_fbtn=0.02, r_top=r_top, r_btn=r_btn
    )
    path = made.write(tmp_path / "fillets.ifc", made.extruded(profile, **STRAIGHT))

    with conversion_report.collect() as report:
        (beam,) = _by_ifcopenshell(path).get_all_physical_objects()

    assert type(beam) is ada.Beam
    if expected_r is None:
        assert beam.section.r is None
    else:
        assert beam.section.r == pytest.approx(expected_r)
    (finding,) = report.of_kind(conversion_report.APPROXIMATED)
    assert reported_attr in finding.reason


def test_member_scan_reports_unknown_asymmetric_i_and_loader_falls_back(tmp_path, pinned_backend):
    """The native member scan never silently drops or misreads IfcAsymmetricIShapeProfileDef from its name."""
    if not native_members_available():
        pytest.skip("the installed adacpp has no member scan")
    made = _IfcFile(schema="IFC4")
    # Give it a parseable symmetric profile name to verify the scan does not substitute that name.
    profile = made.asymmetric_i(name="IPE300", h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=0.02, t_fbtn=0.02)
    path = made.write(tmp_path / "asym_named.ifc", made.extruded(profile, **STRAIGHT))

    with conversion_report.collect() as report:
        part = ifc_members_to_part(path)
    if not part.beams:
        (finding,) = report.of_kind(conversion_report.OMITTED)
        assert finding.entity_type == "IfcAsymmetricIShapeProfileDef"
    else:
        # When a future adacpp reads IfcAsymmetricIShapeProfileDef, it must have both flanges right.
        (bm,) = part.beams
        assert bm.section.w_top == pytest.approx(0.1) and bm.section.w_btn == pytest.approx(0.3)

    loaded = load_members_or_model(path, ".ifc", lambda p, _: ada.from_ifc(p, reader="ifcopenshell"))
    (beam,) = loaded.get_all_physical_objects()
    assert type(beam) is ada.Beam
    assert beam.section.w_top == pytest.approx(0.1) and beam.section.w_btn == pytest.approx(0.3)
    _assert_same(_measure(pinned_backend, beam), _seen_by_ifcopenshell(path), volume=2e-4, place=1e-4)


def test_legacy_adapy_asymmetric_i_and_channel_files_still_read(tmp_path, pinned_backend, read):
    """Old adapy files wrote a symmetric IFC profile plus ADA_SectionParameters; both readers keep both flanges."""
    I = ada.Section.TYPES.IPROFILE
    U = ada.Section.TYPES.CHANNEL
    cases = [
        (
            ada.Section("old_i", I, h=0.3, w_top=0.1, w_btn=0.3, t_w=0.01, t_ftop=0.015, t_fbtn=0.025),
            "IfcIShapeProfileDef",
            dict(OverallWidth=0.1, OverallDepth=0.3, WebThickness=0.01, FlangeThickness=0.015),
        ),
        (
            ada.Section("old_u", U, h=0.2, w_top=0.1, w_btn=0.06, t_w=0.01, t_ftop=0.01, t_fbtn=0.02),
            "IfcUShapeProfileDef",
            dict(Depth=0.2, FlangeWidth=0.1, WebThickness=0.01, FlangeThickness=0.01),
        ),
    ]
    for sec, ifc_cls, attrs in cases:
        made = _IfcFile(schema="IFC4")
        profile = made.f.create_entity(ifc_cls, "AREA", sec.name, None, **attrs)
        write_profile_section_props(made.f, profile, sec)
        path = made.write(tmp_path / f"{sec.name}.ifc", made.extruded(profile, **INCLINED))

        beam = read(path)
        up = np.cross(INCLINED["z"], INCLINED["x"])
        expected = ada.Beam("bm", (1, 2, 3), (1, 2 + LENGTH * HALF, 3 + LENGTH * HALF), sec=sec, up=up)
        assert beam.section.equal_props(sec)
        _assert_same(_measure(pinned_backend, beam), _measure(pinned_backend, expected))


@pytest.mark.parametrize(
    "case,cylinders,planes",
    [
        ("unequal flanges with fillet", 4, 14),
        ("asymmetric channel thickness with fillet", 2, 10),
    ],
)
def test_asymmetric_section_roundtrips_through_step_with_exact_surfaces(
    tmp_path, pinned_backend, case, cylinders, planes
):
    """IFC -> adapy -> STEP -> adapy preserves solid count, volume, bounding box, flat planes and fillet cylinders."""
    sec, _, _ = _asymmetric_sections()[case]
    beam = ada.Beam("bm", (1, 2, 3), (1, 2 + LENGTH * HALF, 3 + LENGTH * HALF), sec=sec)
    here = _measure(pinned_backend, beam)

    ifc_path = _write_beam(tmp_path, beam, writer="ifcopenshell")
    model = _by_ifcopenshell(ifc_path)
    stp_path = tmp_path / "out.stp"
    model.to_stp(stp_path)

    text = stp_path.read_text()
    assert len(re.findall(r"=\s*MANIFOLD_SOLID_BREP\s*\(", text)) == 1
    assert len(re.findall(r"=\s*CYLINDRICAL_SURFACE\s*\(", text)) == cylinders
    assert len(re.findall(r"=\s*PLANE\s*\(", text)) == planes
    assert "B_SPLINE_SURFACE" not in text

    (again,) = ada.from_step(stp_path).get_all_physical_objects()
    _assert_same(_measure(pinned_backend, again), here, volume=1e-5, place=1e-5)
