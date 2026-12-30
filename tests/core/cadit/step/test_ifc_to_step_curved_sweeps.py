"""IFC to STEP keeps the round faces of swept solids: adacpp's own writer is taken only for the kinds of them that it
writes exactly, which the installed build is asked."""

from __future__ import annotations

import gzip
import math
import re

import ifcopenshell
import pytest

import ada
from ada.cad import active_backend
from ada.cadit.step import _ifc_sweeps, _native_audit
from ada.cadit.step._ifc_sweeps import Kind, curved_sweeps, may_have_curved_sweeps
from ada.comms.rest.converters import engine_record
from ada.comms.rest.converters.step_stream import _via_ifc_to_step

pytestmark = pytest.mark.adacpp

NATIVE, B_REP = "adacpp:native IFC->STEP", "occ STEP writer"
TUBE = Kind("IfcExtrudedAreaSolid", "IfcCircleHollowProfileDef")
ARC_VOID = Kind("IfcExtrudedAreaSolid", "IfcArcIndex with voids")


@pytest.fixture(autouse=True)
def asked_anew():
    _native_audit.native_ifc_sweep_fault.cache_clear()
    yield
    _native_audit.native_ifc_sweep_fault.cache_clear()


def _convert(source, capsys):
    """The volume, the round faces and the engine record of the STEP file made of ``source``."""
    capsys.readouterr()
    out = _via_ifc_to_step(source, lambda *a, **k: None)
    data = out.read_bytes()
    out.unlink()
    backend = active_backend()
    volume = sum(backend.volume(s) for d in backend.read_step_shapes(data, "M") for s in backend.solids(d.shape))
    round_faces = len(re.findall(rb"\b(?:CYLINDRICAL|TOROIDAL|CONICAL|SPHERICAL)_SURFACE\s*\(", data))
    return volume, round_faces, engine_record.parse(capsys.readouterr().err)


def _beam(path, section):
    (ada.Assembly("a") / (ada.Part("p") / ada.Beam("beam", (0, 0, 0), (3, 0, 0), section))).to_ifc(path)
    return path


def test_a_tube_keeps_its_two_cylinders(tmp_path, capsys):
    volume, round_faces, record = _convert(_beam(tmp_path / "a.ifc", "TUB200x10"), capsys)

    assert volume == pytest.approx(3 * math.pi * (0.2**2 - 0.19**2), rel=1e-6)
    assert round_faces >= 2
    if record["engine"] != NATIVE:
        assert record["engine"] == B_REP
        reason = record["fallbacks"][0]["reason"]
        assert str(TUBE) in reason or "extrusion:outline-is-a-polygon" in reason  # what later builds say themselves


#: A kind, the least number of round faces.
KINDS = [
    (TUBE, 2),
    (Kind("IfcExtrudedAreaSolid", "IfcRectangleHollowProfileDef with InnerFilletRadius, OuterFilletRadius"), 8),
    (Kind("IfcExtrudedAreaSolid", "IfcRectangleHollowProfileDef with OuterFilletRadius"), 4),
    (Kind("IfcExtrudedAreaSolid", "IfcIShapeProfileDef with FilletRadius"), 4),
    (Kind("IfcExtrudedAreaSolid", "IfcRoundedRectangleProfileDef with RoundingRadius"), 4),
    (Kind("IfcExtrudedAreaSolid", "IfcArcIndex"), 1),
    (ARC_VOID, 2),
    (Kind("IfcExtrudedAreaSolid", "a part of IfcCircle with voids"), 2),
    (Kind("IfcExtrudedAreaSolid", "IfcCircle with voids"), 2),
    (Kind("IfcRevolvedAreaSolid", "IfcCircleHollowProfileDef"), 2),
    (Kind("IfcRevolvedAreaSolid", path="a circle"), 2),
    (Kind("IfcFixedReferenceSweptAreaSolid", "IfcCircleHollowProfileDef"), 2),
    (Kind("IfcFixedReferenceSweptAreaSolid", "IfcIShapeProfileDef with FilletRadius"), 4),
    (Kind("IfcFixedReferenceSweptAreaSolid", path="IfcArcIndex"), 2),
    (Kind("IfcFixedReferenceSweptAreaSolid", path="bends"), 0),
    (Kind("IfcSurfaceCurveSweptAreaSolid", path="a part of IfcCircle"), 2),
    (Kind("IfcSweptDiskSolid", "a disk"), 1),
    (Kind("IfcSweptDiskSolid", "a ring"), 2),
    (Kind("IfcSweptDiskSolid", path="IfcArcIndex"), 2),
    (Kind("IfcRightCircularCylinder"), 1),
    (Kind("IfcSphere"), 1),
]


@pytest.mark.parametrize(("kind", "at_least"), KINDS, ids=lambda v: str(v))
def test_each_kind_arrives_with_its_volume_and_its_round_faces(tmp_path, capsys, kind, at_least):
    wanted = _ifc_sweeps.sample(kind, tmp_path / "a.ifc")
    volume, round_faces, _ = _convert(tmp_path / "a.ifc", capsys)
    assert volume == pytest.approx(wanted, rel=1e-6)
    assert round_faces >= at_least


@pytest.mark.parametrize(("kind", "_"), KINDS, ids=lambda v: str(v))
def test_a_kind_is_found_in_a_file(tmp_path, kind, _):
    _ifc_sweeps.sample(kind, tmp_path / "a.ifc")
    assert may_have_curved_sweeps(tmp_path / "a.ifc")
    assert kind in curved_sweeps(ifcopenshell.open(str(tmp_path / "a.ifc")))


# -- files that keep the writer --------------------------------------------------------------------- #
def _hollow_rectangle(made):
    return made.make("IfcRectangleHollowProfileDef", "AREA", "RHS 'a', b", None, 0.4, 0.2, 0.02, None, 0.0)


def _polygon_with_a_void(made):
    outer, inner = (made.line((0, 0), (s, 0), (0, s), (0, 0)) for s in (0.4, 0.1))
    return made.make("IfcArbitraryProfileDefWithVoids", "AREA", None, outer, [inner])


def _extruded(path, profile_of, more=lambda made: None):
    made = _ifc_sweeps._Sample()
    solid = made.make("IfcExtrudedAreaSolid", profile_of(made), made.place(), made.direction(0, 0, 1), 1.0)
    more(made)
    made.write(solid, path)
    return path


@pytest.mark.parametrize(
    ("profile", "area"), [(_hollow_rectangle, 0.08 - 0.36 * 0.16), (_polygon_with_a_void, 0.08 - 0.005)]
)
def test_flat_profiles_keep_the_native_writer_and_the_file_is_not_opened(tmp_path, capsys, monkeypatch, profile, area):
    source = _extruded(tmp_path / "a.ifc", profile)
    monkeypatch.setattr("ada.cadit.ifc.store.open_ifc_file", lambda *a: pytest.fail("opened"))
    assert not may_have_curved_sweeps(source)
    volume, _, record = _convert(source, capsys)
    assert record["engine"] == NATIVE
    assert volume == pytest.approx(area, rel=1e-6)


def test_a_circle_that_is_no_profile_changes_nothing(tmp_path, capsys):
    source = _extruded(tmp_path / "a.ifc", _polygon_with_a_void, lambda m: m.make("IfcCircle", m.place(), 1.0))
    assert may_have_curved_sweeps(source)  # by its text: it is opened to be sure
    assert curved_sweeps(ifcopenshell.open(str(source))) == []
    assert _convert(source, capsys)[2]["engine"] == NATIVE


@pytest.fixture
def exact_writer(monkeypatch):
    """A build that keeps round faces."""
    import adacpp

    calls = []

    def write(source, target, *_, **__):
        calls.append(source)
        ada.from_ifc(source).to_stp(target)
        n = open(target).read().count("MANIFOLD_SOLID_BREP(")
        return {"solids_in": n, "solids_out": n, "products_skipped": 0}

    monkeypatch.setattr(adacpp.cad, "stream_ifc_to_step", write, raising=False)
    _native_audit.native_ifc_to_step_fault.cache_clear()
    yield calls
    _native_audit.native_ifc_to_step_fault.cache_clear()


def test_a_build_that_keeps_the_round_faces_is_used_and_asked_once(tmp_path, capsys, exact_writer):
    source = _beam(tmp_path / "a.ifc", "TUB200x10")
    for asked in (3, 1):  # the general check, the check of the kind, and the file; then the file alone
        exact_writer.clear()
        assert _convert(source, capsys)[2]["engine"] == NATIVE
        assert len(exact_writer) == asked


def test_a_kind_without_a_sample_is_not_left_to_the_native_writer():
    kind = Kind("IfcExtrudedAreaSolid", "IfcOffsetCurve2D")
    assert _native_audit.native_ifc_sweep_fault(kind) == "not checked"


# -- what counts as a curved sweep ------------------------------------------------------------------ #
def _kinds_of(tmp_path, profile_of):
    source = _extruded(tmp_path / "a.ifc", profile_of)
    assert may_have_curved_sweeps(source)
    return curved_sweeps(ifcopenshell.open(str(source)))


def _tube(made):
    return made.profile("IfcCircleHollowProfileDef")[0]


def test_a_derived_and_a_composite_profile_have_the_kinds_of_their_parts(tmp_path):
    def derived(made):
        operator = made.make("IfcCartesianTransformationOperator2D", None, None, made.point(1, 0), 2.0)
        return made.make("IfcDerivedProfileDef", "AREA", None, _tube(made), operator)

    def composite(made):
        flat = made.outline([(2, 0), (3, 0), (3, 1)])
        return made.make("IfcCompositeProfileDef", "AREA", None, [flat, _tube(made), made.profile("IfcArcIndex")[0]])

    assert _kinds_of(tmp_path, derived) == [TUBE]
    assert _kinds_of(tmp_path, composite) == [Kind("IfcExtrudedAreaSolid", "IfcArcIndex"), TUBE]


def test_a_round_void_in_a_polygon_counts(tmp_path):
    def profile(made):
        outer = made.line((-1, -1), (1, -1), (1, 1), (-1, 1), (-1, -1))
        return made.make(
            "IfcArbitraryProfileDefWithVoids", "AREA", None, outer, [made.closed("IfcArcIndex", 0.5, 0)[0]]
        )

    assert _kinds_of(tmp_path, profile) == [ARC_VOID]


@pytest.mark.parametrize("packed", [False, True])
@pytest.mark.parametrize("chunk", [1, 64, 2047, 1 << 20])
def test_a_profile_is_found_wherever_a_chunk_ends(tmp_path, monkeypatch, chunk, packed):
    monkeypatch.setattr(_ifc_sweeps, "_CHUNK", chunk)
    text = b"#1=IFCWALL($);" * 200 + b"#2=IFCCIRCLEHOLLOWPROFILEDEF(.AREA.,$,$,1.,0.1);" + b"#3=IFCWALL($);" * 200
    (tmp_path / "a.ifc").write_bytes(gzip.compress(text) if packed else text)
    assert may_have_curved_sweeps(tmp_path / "a.ifc")


@pytest.mark.parametrize(
    ("statement", "found"),
    [
        ("IFCISHAPEPROFILEDEF(.AREA.,'it''s',$,0.1,0.2,0.006,0.01,$,$,$)", False),
        ("IFCISHAPEPROFILEDEF(.AREA.,$,#4,0.1,0.2,0.006,0.01,0.,$,$)", False),
        ("IFCISHAPEPROFILEDEF(.AREA.,$,#4,0.1,0.2,0.006,0.01,0.012,$,$)", True),
        ("IFCISHAPEPROFILEDEF(.AREA.,$,#4,0.1,0.2,0.006,0.01,$,0.004,$)", True),
        ("IFCRECTANGLEHOLLOWPROFILEDEF(.AREA.,$,$,0.4,0.2,0.02,$,$)", False),
        ("IFCRECTANGLEHOLLOWPROFILEDEF(.AREA.,$,$,0.4,0.2,0.02,0.02,$)", True),
        ("IFCRECTANGLEPROFILEDEF(.AREA.,$,$,0.4,0.2)", False),
        ("IFCLSHAPEPROFILEDEF(.AREA.,$,$,0.4,0.2,0.02,0.02,$,$)", True),
        ("IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,#5)", False),
        ("IFCCIRCLE(#6,1.)", False),
        ("IFCEXTRUDEDAREASOLID(#1,#2,#3,1.)", False),
        ("IFCSPHERE(#1,1.)", True),
        ("IFCSPHERICALSURFACE(#1,1.)", False),
    ],
)
def test_what_the_text_of_a_file_tells(tmp_path, statement, found):
    (tmp_path / "a.ifc").write_text(f"#9={statement};\n")
    assert may_have_curved_sweeps(tmp_path / "a.ifc") is found
