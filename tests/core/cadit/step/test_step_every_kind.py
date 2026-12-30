"""Converting a STEP file gives a result whatever kind of solid, surface, mesh or set is in it, and each is either in
the result or named in the conversion report."""

import pathlib
import re

import pytest

from ada.cadit.step._not_kept import BREP_WRITER_HAS
from ada.cadit.step.write import _solid_source
from ada.fem.formats import conversion_report

from .box_with_more import box_file, reads_every_solid

_AXIS = "#9099=AXIS1_PLACEMENT('',#9001,#9002);\n"
_PROFILE = """\
#9091=CARTESIAN_POINT('',(0.,0.));
#9092=CARTESIAN_POINT('',(1.,0.));
#9093=CARTESIAN_POINT('',(1.,1.));
#9094=CARTESIAN_POINT('',(0.,1.));
#9095=POLYLINE('',(#9091,#9092,#9093,#9094,#9091));
#9096=ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#9095);
#9097=DIRECTION('',(0.,1.,0.));
#9098=AXIS1_PLACEMENT('',#9001,#9097);
"""
_TWO_SOLIDS = (
    _PROFILE
    + """\
#9103=EXTRUDED_AREA_SOLID('',#9096,#9004,#9002,2.);
#9104=EXTRUDED_AREA_SOLID('',#9096,#9004,#9002,1.);
"""
)
_POINTS = "#9098=COORDINATES_LIST('',4,((5.,0.,0.),(6.,0.,0.),(5.,1.,0.),(5.,0.,1.)));\n"
_TRIANGLES = "((1,3,2),(1,2,4),(2,3,4),(3,1,4))"
_STRIPS = "((1,3,2,4)),()"
_FACE = _POINTS + f"#9097=TRIANGULATED_FACE('',#9098,4,(),$,(),{_TRIANGLES});\n"
_STRIPS_FACE = _POINTS + f"#9097=COMPLEX_TRIANGULATED_FACE('',#9098,4,(),$,(),{_STRIPS});\n"
_FACE_SET = _POINTS + f"#9097=TRIANGULATED_FACE_SET('',#9098,4,(),(),{_TRIANGLES});\n"
_SHELL = "#9100=CLOSED_SHELL('',(#9017));\n"

#: The kind, and what tells apart two of it -> statements; #9101 is the one that stands in the file.
KINDS = {
    "MANIFOLD_SOLID_BREP": _SHELL + "#9101=MANIFOLD_SOLID_BREP('',#9100);\n",
    "BREP_WITH_VOIDS": _SHELL + "#9102=ORIENTED_CLOSED_SHELL('',*,#9100,.F.);\n"
    "#9101=BREP_WITH_VOIDS('',#9100,(#9102));\n",
    "FACETED_BREP": _SHELL + "#9101=FACETED_BREP('',#9100);\n",
    "SHELL_BASED_SURFACE_MODEL": "#9100=OPEN_SHELL('',(#9017));\n#9101=SHELL_BASED_SURFACE_MODEL('',(#9100));\n",
    "FACE_BASED_SURFACE_MODEL": "#9100=CONNECTED_FACE_SET('',(#9017));\n#9101=FACE_BASED_SURFACE_MODEL('',(#9100));\n",
    "EXTRUDED_AREA_SOLID": _PROFILE + "#9101=EXTRUDED_AREA_SOLID('',#9096,#9004,#9002,2.);\n",
    "REVOLVED_AREA_SOLID": _PROFILE + "#9101=REVOLVED_AREA_SOLID('',#9096,#9098,1.);\n",
    "EXTRUDED_AREA_SOLID of a surface": "#9100=CURVE_BOUNDED_SURFACE('',#9005,(#9018),.T.);\n"
    "#9101=EXTRUDED_AREA_SOLID('',#9100,#9002,2.);\n",
    "BOOLEAN_RESULT with a BLOCK": _PROFILE
    + "#9103=EXTRUDED_AREA_SOLID('',#9096,#9004,#9002,2.);\n#9102=BLOCK('',#9004,0.5,0.5,0.5);\n"
    "#9101=BOOLEAN_RESULT('',.DIFFERENCE.,#9103,#9102);\n",
    "BOOLEAN_RESULT with a half-space": _PROFILE
    + "#9103=EXTRUDED_AREA_SOLID('',#9096,#9004,#9002,2.);\n#9102=HALF_SPACE_SOLID('',#9005,.T.);\n"
    "#9101=BOOLEAN_RESULT('',.DIFFERENCE.,#9103,#9102);\n",
    "SWEPT_DISK_SOLID": "#9101=SWEPT_DISK_SOLID('',#9018,0.1,$,0.,1.);\n",
    "BOOLEAN_RESULT": _TWO_SOLIDS + "#9101=BOOLEAN_RESULT('',.DIFFERENCE.,#9103,#9104);\n",
    "BOOLEAN_RESULT in a CSG_SOLID": _TWO_SOLIDS + "#9102=BOOLEAN_RESULT('',.DIFFERENCE.,#9103,#9104);\n"
    "#9101=CSG_SOLID('',#9102);\n",
    "BLOCK": "#9101=BLOCK('',#9004,1.,1.,1.);\n",
    "SPHERE": "#9101=SPHERE('',0.5,#9001);\n",
    "TORUS": _AXIS + "#9101=TORUS('',#9099,1.,0.25);\n",
    "RIGHT_CIRCULAR_CYLINDER": _AXIS + "#9101=RIGHT_CIRCULAR_CYLINDER('',#9099,1.,0.5);\n",
    "RIGHT_CIRCULAR_CONE": _AXIS + "#9101=RIGHT_CIRCULAR_CONE('',#9099,1.,0.5,0.3);\n",
    "RIGHT_CIRCULAR_CONE with a point": _AXIS + "#9101=RIGHT_CIRCULAR_CONE('',#9099,1.,0.,0.3);\n",
    "BLOCK in a CSG_SOLID": "#9102=BLOCK('',#9004,1.,1.,1.);\n#9101=CSG_SOLID('',#9102);\n",
    "ELLIPSOID in a CSG_SOLID": "#9102=ELLIPSOID('',#9004,1.,1.,1.);\n#9101=CSG_SOLID('',#9102);\n",
    "TRIANGULATED_FACE_SET": _FACE_SET.replace("#9097", "#9101"),
    "COMPLEX_TRIANGULATED_FACE_SET": _POINTS + f"#9101=COMPLEX_TRIANGULATED_FACE_SET('',#9098,4,(),(),{_STRIPS});\n",
    "TRIANGULATED_SURFACE_SET": _POINTS + f"#9101=TRIANGULATED_SURFACE_SET('',#9098,4,(),(),{_TRIANGLES});\n",
    "COMPLEX_TRIANGULATED_SURFACE_SET": _POINTS
    + f"#9101=COMPLEX_TRIANGULATED_SURFACE_SET('',#9098,4,(),(),{_STRIPS});\n",
    "TESSELLATED_GEOMETRIC_SET": _FACE_SET + "#9101=TESSELLATED_GEOMETRIC_SET('',(#9097));\n",
    "GEOMETRIC_SET": "#9100=RECTANGULAR_TRIMMED_SURFACE('',#9005,0.,1.,0.,1.,.T.,.T.);\n"
    "#9101=GEOMETRIC_SET('',(#9100));\n",
    "GEOMETRIC_SET of curves": "#9101=GEOMETRIC_SET('',(#9018));\n",
    "GEOMETRIC_CURVE_SET": "#9101=GEOMETRIC_CURVE_SET('',(#9018));\n",
    "MAPPED_ITEM": "#9100=SHAPE_REPRESENTATION('',(#9004),#9);\n#9102=REPRESENTATION_MAP(#9004,#9100);\n"
    "#9101=MAPPED_ITEM('',#9102,#9004);\n",
}
for _kind in ("TESSELLATED_SHELL", "TESSELLATED_SOLID"):
    for _of, _item in {"": _FACE, " of strips": _STRIPS_FACE, " of face sets": _FACE_SET}.items():
        KINDS[_kind + _of] = _item + f"#9101={_kind}('',(#9097),$);\n"
    KINDS[_kind + " of a B-rep"] = _FACE + _SHELL + f"#9101={_kind}('',(#9097),#9100);\n"
# No reader looks into these.
for _kind in sorted(_solid_source.UNREAD_KINDS) + ["SOLID_WITH_CHAMFERED_EDGES", "SOLID_WITH_THROUGH_DEPRESSION"]:
    KINDS.setdefault(_kind, f"#9101={_kind}('',#9017);\n")

_WRITTEN = re.compile(
    r"=\s*(?:MANIFOLD_SOLID_BREP|BREP_WITH_VOIDS|SHELL_BASED_SURFACE_MODEL|TESSELLATED_SOLID|TESSELLATED_SHELL)\s*\("
)
#: Something the native reader takes and the strict Python reader stops at: a curve, in a B-rep.
_STOPS_PYTHON = """\
#9300=VERTEX_POINT('',#9001);
#9301=VERTEX_POINT('',#9012);
#9302=POLYLINE('',(#9001,#9012));
#9303=BOUNDED_SURFACE_CURVE('',#9302,(#9005),.CURVE_3D.);
#9304=EDGE_CURVE('',#9300,#9301,#9303,.T.);
#9305=ORIENTED_EDGE('',*,*,#9304,.T.);
#9306=EDGE_LOOP('',(#9305));
#9307=FACE_OUTER_BOUND('',#9306,.T.);
#9308=ADVANCED_FACE('',(#9307),#9005,.T.);
#9309=OPEN_SHELL('',(#9308));
#9310=SHELL_BASED_SURFACE_MODEL('',(#9309));
"""


#: Those of a kind the native reader takes that give no geometry: a revolution or an extrusion by the attributes of the
#: STEP schema, and a boolean with a primitive or a half-space.
_NATIVE_MAKES_NOTHING_OF = {
    "REVOLVED_AREA_SOLID",
    "EXTRUDED_AREA_SOLID of a surface",
    "BOOLEAN_RESULT with a BLOCK",
    "BOOLEAN_RESULT with a half-space",
}


def _convert(source, monkeypatch, capsys, over_the_limit: bool):
    """The converter's own way: its record, how many bodies the result has, and how many of each kind are reported."""
    native = pytest.importorskip("adacpp").cad
    if "not_kept" not in (getattr(getattr(native, "stream_step_to_step", None), "__doc__", None) or ""):
        pytest.skip("this adacpp does not say what it did not keep")
    from ada.comms.rest.converters import engine_record, step_stream

    monkeypatch.setenv("ADA_STEP_STREAM_WORKERS", "2")
    monkeypatch.setattr(step_stream, "_BREP_REEXPORT_LIMIT", source.stat().st_size - over_the_limit)
    with conversion_report.collect() as report:
        out = step_stream._via_step_stream_to_step(source, lambda *_: None)
    try:
        # A primitive in the native result; the Python writer writes it as faces.
        written = len(_WRITTEN.findall(text := out.read_text())) + len(re.findall(r"=\s*CSG_SOLID\(", text))
    finally:
        out.unlink()
    omitted: dict[str, int] = {}
    for f in report.of_kind("omitted"):
        omitted[f.keyword] = omitted.get(f.keyword, 0) + f.count
    return engine_record.parse(capsys.readouterr().err), written, omitted


def test_every_kind_of_the_census_is_here():
    kinds = _solid_source.NATIVE_ROOT_KINDS | _solid_source._python_root_kinds() | _solid_source.UNREAD_KINDS
    assert kinds - {"CSG_SOLID"} <= {name.split()[0] for name in KINDS}


@pytest.mark.parametrize("over", [False, True], ids=["under-the-limit", "over-the-limit"])
@pytest.mark.parametrize("beside", ["", "a-sphere"], ids=["alone", "beside-a-sphere"])
@pytest.mark.parametrize("name", KINDS)
def test_a_file_with_one_of_each_kind_gives_a_result(tmp_path, monkeypatch, capsys, name, beside, over):
    """A box, one of the kind, and a sphere, which only the Python writer writes."""
    kind = name.split()[0]
    more, items = KINDS[name], "#9101"
    if beside:
        more, items = more + "#9200=SPHERE('',0.25,#9014);\n", items + ",#9200"
    source = box_file(tmp_path / "a.stp", more, items=items)
    record, written, omitted = _convert(source, monkeypatch, capsys, over)
    assert written >= 1 + (kind in _solid_source.NATIVE_ROOT_KINDS and name not in _NATIVE_MAKES_NOTHING_OF)
    bodies = 1 + (kind != "MAPPED_ITEM" or "MAPPED_ITEM" in omitted) + bool(beside)  # that one places nothing
    assert written + sum(omitted.values()) == bodies, (record, omitted)
    if omitted and record["engine"].startswith("adacpp"):
        # A solid the native reader makes nothing of is counted, but not which one it is.
        kinds = {kind}
        if kind == "BOOLEAN_RESULT" and reads_every_solid():  # these name the operand
            kinds |= {"BLOCK", "HALF_SPACE_SOLID"}
        named = [found for found in omitted if kinds & set(found.split(" or "))]
        assert len(named) == (kind != "SWEPT_DISK_SOLID") and omitted.keys() - named == (
            {"SPHERE"} if beside and not reads_every_solid() else set()
        )


@pytest.mark.parametrize("over", [False, True], ids=["under-the-limit", "over-the-limit"])
def test_the_native_result_is_kept_when_the_python_reader_stops(tmp_path, monkeypatch, capsys, over):
    """Refused for the spheres, which Python writes; but its reader raises at the curve. The SWEPT_DISK_SOLID is in the
    result, so what the Python route said of it must not be in the report. A build that writes the spheres too would
    not be refused beside that one, so it gets a file without it."""
    more = _STOPS_PYTHON + KINDS["SPHERE"] + _BALL % 9202
    if not reads_every_solid():
        more += _DISK % 9201
    record, written, omitted = _convert(box_file(tmp_path / "a.stp", more), monkeypatch, capsys, over)
    if reads_every_solid():  # the spheres are in it, but not as faces
        assert (record["engine"], written, omitted) == ("adacpp:native STEP writer", 4, {})
    else:
        assert (record["engine"], written, omitted) == ("adacpp:native STEP writer", 3, {"SPHERE": 2})
        assert (record["skipped"], record["total"], record["reasons"]) == (2, 5, {"SPHERE": 2})
    assert [step["to"] for step in record["fallbacks"]] == ["python STEP writer", "adacpp:native STEP writer"]
    assert "BOUNDED_SURFACE_CURVE" in record["fallbacks"][1]["reason"]


@pytest.mark.parametrize("name", [name for name in KINDS if name.split()[0] not in _solid_source.UNREAD_KINDS])
def test_what_the_b_rep_writer_copies(tmp_path, name):
    """A tessellated solid or shell of face sets ends the process in the CAD kernel's reader, so it is not tried."""
    from ada.comms.rest.converters.step_stream import _copy_step_shapes

    if "face sets" in name:
        pytest.skip("the CAD kernel's STEP reader crashes at it")
    if name == "MAPPED_ITEM":
        pytest.skip("this one places nothing")
    source, out = box_file(tmp_path / "a.stp", KINDS[name], items="#9101"), tmp_path / "out.stp"
    _copy_step_shapes(source, out)
    has = name.split()[0] in BREP_WRITER_HAS and name != "GEOMETRIC_SET of curves"
    assert (len(_WRITTEN.findall(out.read_text())) > 1) is has


_DISK = "#%d=SWEPT_DISK_SOLID('',#9018,0.1,$,0.,1.);\n"
_BALL = "#%d=SPHERE('',0.25,#9014);\n"


@pytest.mark.parametrize("over", [False, True], ids=["under-the-limit", "over-the-limit"])
@pytest.mark.parametrize(
    ("disks", "balls", "engine", "written", "omitted"),
    [
        (3, 1, "adacpp:native STEP writer", 4, {"SPHERE": 1}),
        (1, 1, "adacpp:native STEP writer", 2, {"SPHERE": 1}),
        (1, 2, "python STEP writer", 3, {"SWEPT_DISK_SOLID": 1}),
    ],
)
def test_the_result_with_the_most_bodies_wins(
    tmp_path, monkeypatch, capsys, disks, balls, engine, written, omitted, over
):
    """Only the native reader takes a SWEPT_DISK_SOLID, and only the Python one a SPHERE."""
    more = "".join(_DISK % (9201 + i) for i in range(disks)) + "".join(_BALL % (9301 + i) for i in range(balls))
    if reads_every_solid():  # the native result has every body, the spheres as definitions
        engine, written, omitted = "adacpp:native STEP writer", 1 + disks + balls, {}
    record, *found = _convert(box_file(tmp_path / "a.stp", more), monkeypatch, capsys, over)
    assert (record["engine"], *found) == (engine, written, omitted)
    assert len(record["fallbacks"]) == (engine == "python STEP writer")  # known before the slow route runs
    if left_out := sum(omitted.values()):
        assert (record["skipped"], record["total"], record["reasons"]) == (left_out, written + left_out, omitted)


def _definitions(report) -> dict[str, int]:
    return {f.keyword: f.count for f in report.findings if f.kind == "approximated"}


def test_a_complete_native_result_is_not_replaced_by_one_that_loses_a_body(tmp_path):
    """The Python route would write three B-reps, and lose the disk."""
    pytest.importorskip("adacpp")
    from ada.comms.rest.converters import step_stream

    if not reads_every_solid():
        pytest.skip("this adacpp does not write a SPHERE")
    source = box_file(tmp_path / "a.stp", _DISK % 9201 + _BALL % 9301 + _BALL % 9302)
    with conversion_report.collect() as report:
        out = step_stream._via_step_stream_to_step(source, lambda *_: None)
    text = out.read_text()
    out.unlink()
    assert len(_WRITTEN.findall(text)) == 2 and len(re.findall(r"=\s*CSG_SOLID\(", text)) == 2
    assert _definitions(report) == {"CSG_SOLID": 2} and len(report.findings) == 1


@pytest.mark.parametrize(("emitted", "native"), [(2, True), (3, False)])
def test_a_later_route_is_held_against_every_body_of_a_complete_native_result(
    tmp_path, monkeypatch, capsys, emitted, native
):
    """On made-up statistics of three solids, two of them definitions: the Python route should lose none, and may
    write fewer all the same."""
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.step._native_audit import native_step_to_step_fault
    from ada.cadit.step.write import stream_step_to_step as module

    if native_step_to_step_fault():  # asked before the statistics are replaced
        pytest.skip("this adacpp's STEP to STEP writer is not used")
    stats = {"solids_in": 3, "solids_out": 3, "faces_dropped": 0, "drop_reasons": {}, "not_kept": {}}
    stats |= {"not_brep": {"CSG_SOLID": 2}, "not_exact": {}, "shell_notes": {}}

    def native_writer(_, out, **__):
        pathlib.Path(out).write_text("#1=MANIFOLD_SOLID_BREP('',#9);\n#2=CSG_SOLID('',#9);\n#3=CSG_SOLID('',#9);\n")
        return dict(stats)

    def python_writer(_, out, **__):
        out.write_text("#1=MANIFOLD_SOLID_BREP('',#9);\n" * emitted)
        skipped = 3 - emitted
        reasons = {"surface:OffsetSurface": skipped} if skipped else {}
        return {"emitted": emitted, "skipped": skipped, "total": 3, "reasons": reasons, "not_read": {}}

    native_writer.__doc__ = "not_kept"  # what a build that says what it did not keep is known by
    monkeypatch.setattr(adacpp.cad, "stream_step_to_step", native_writer)
    monkeypatch.setattr(module, "stream_step_to_step", python_writer)
    source = box_file(tmp_path / "a.stp", _BALL % 9301 + _BALL % 9302)
    record, written, omitted = _convert(source, monkeypatch, capsys, True)
    assert (record["engine"], written, omitted) == (
        "adacpp:native STEP writer" if native else "python STEP writer",
        3,
        {},
    )


@pytest.mark.parametrize("emitted", [0, 1])
def test_the_native_result_is_kept_when_python_writes_fewer_bodies(tmp_path, monkeypatch, capsys, emitted):
    """It says so in its statistics only, and does not raise."""
    from ada.cadit.step.write import stream_step_to_step as module

    def writes_less(source, out, **_):
        out.write_text("ISO-10303-21;")
        conversion_report.current().omitted("python step reader", "SWEPT_DISK_SOLID", str(source), "not read")
        skipped = 4 - emitted
        reasons = {"surface:OffsetSurface": skipped}
        return {"emitted": emitted, "skipped": skipped, "total": 4, "reasons": reasons, "not_read": {}}

    monkeypatch.setattr(module, "stream_step_to_step", writes_less)
    more = _DISK % 9201 + _BALL % 9301 + _BALL % 9302
    record, *found = _convert(box_file(tmp_path / "a.stp", more), monkeypatch, capsys, True)
    expected = (4, {}) if reads_every_solid() else (2, {"SPHERE": 2})
    assert (record["engine"], *found) == ("adacpp:native STEP writer", *expected)
    if reads_every_solid():  # it has every body, and the Python route is known to lose the disk
        assert record["fallbacks"] == []
        return
    assert f"wrote {emitted} bodies, fewer than the 2" in record["fallbacks"][-1]["reason"]


def test_a_solid_in_several_places_counts_once(tmp_path, monkeypatch, capsys):
    """Python writes three bodies and the native writer two, one of them in four places."""
    from ada.cadit.step._native_audit import BodiesLeftOut
    from ada.cadit.step.native_step_to_step import native_step_to_step
    from ada.cadit.step.write.ap242_stream import Ap242StreamWriter

    from .box_with_more import SQUARE, box_faces

    moved = [(1.0, 0.0, 0.0, 9.0 * i, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0) for i in range(4)]
    path = tmp_path / "a.stp"
    with open(path, "w") as fh, Ap242StreamWriter(fh) as writer:
        writer.add_solid_instances(box_faces(False), name="box", instances=[(place, None) for place in moved])
    head, end, tail = path.read_text().rpartition("ENDSEC;")
    path.write_text(head + SQUARE + _DISK % 9201 + _BALL % 9301 + _BALL % 9302 + end + tail)
    if reads_every_solid():
        assert native_step_to_step(path, tmp_path / "out.stp")["solids_out"] == 4  # nothing is missing
        return
    record, _, omitted = _convert(path, monkeypatch, capsys, False)
    assert (record["engine"], omitted) == ("python STEP writer", {"SWEPT_DISK_SOLID": 1})
    assert (record["skipped"], record["total"]) == (1, 4)
    with pytest.raises(BodiesLeftOut) as refused:
        native_step_to_step(path, tmp_path / "out.stp")
    assert refused.value.written == 2


def test_the_report_has_the_findings_of_the_writer_whose_result_it_is(tmp_path, monkeypatch, capsys):
    """The B-rep writer writes the first three. The Python reader and writer lack two of them, and would write the
    third as a solid."""
    more = """\
#9200=CLOSED_SHELL('',(#9017));
#9201=FACETED_BREP('',#9200);
#9202=CONNECTED_FACE_SET('',(#9017));
#9203=FACE_BASED_SURFACE_MODEL('',(#9202));
#9204=OPEN_SHELL('',(#9017));
#9205=SHELL_BASED_SURFACE_MODEL('',(#9204));
#9206=RIGHT_ANGULAR_WEDGE('',#9004,1.,1.,1.,0.5);
"""
    source = box_file(tmp_path / "a.stp", more, items="#9201,#9203,#9205,#9206")
    record, written, omitted = _convert(source, monkeypatch, capsys, False)
    assert (record["engine"], written, omitted) == ("occ STEP writer", 4, {"RIGHT_ANGULAR_WEDGE": 1})
    assert (record["skipped"], record["total"], record["reasons"]) == (1, 5, {"RIGHT_ANGULAR_WEDGE": 1})


def test_what_python_said_of_a_surface_is_not_in_the_report_of_the_b_rep_writer(tmp_path, monkeypatch, capsys):
    from ada.cadit.step.write import stream_step_to_step as module
    from ada.comms.rest.converters import step_stream

    python = module.stream_step_to_step

    def with_a_finding(source, out, **how):
        conversion_report.current().approximated("python step writer", "SHELL_BASED_SURFACE_MODEL", "", "a solid")
        return python(source, out, **how)

    monkeypatch.setattr(module, "stream_step_to_step", with_a_finding)
    source = box_file(tmp_path / "a.stp", KINDS["GEOMETRIC_SET"], items="#9101")
    with conversion_report.collect() as report:
        step_stream._via_step_stream_to_step(source, lambda *_: None).unlink()
    assert "occ STEP writer" in capsys.readouterr().err
    assert not report.findings


def test_the_record_of_a_python_result_has_what_its_reader_left_out(tmp_path, monkeypatch, capsys):
    more = KINDS["SPHERE"] + "#9201=RIGHT_ANGULAR_WEDGE('',#9004,1.,1.,1.,0.5);\n"
    record, written, omitted = _convert(box_file(tmp_path / "a.stp", more), monkeypatch, capsys, False)
    assert (record["engine"], written, omitted) == ("python STEP writer", 2, {"RIGHT_ANGULAR_WEDGE": 1})
    assert (record["skipped"], record["total"], record["reasons"]) == (1, 3, {"RIGHT_ANGULAR_WEDGE": 1})


def _to_ifc(source, capsys):
    from ada.comms.rest.converters import engine_record, step_stream

    with conversion_report.collect() as report:
        step_stream._via_step_stream_to_ifc(source, lambda *_: None).unlink()
    omitted = {f.keyword: f.count for f in report.findings if f.kind == "omitted"}
    return engine_record.parse(capsys.readouterr().err), omitted


def test_the_record_of_a_python_ifc_file_has_what_its_reader_left_out(tmp_path, monkeypatch, capsys):
    pytest.importorskip("adacpp")
    from ada.cadit.step import native_step_to_ifc as module

    monkeypatch.setattr(module, "native_ifc_available", lambda: False)
    more = KINDS["RIGHT_ANGULAR_WEDGE"] + _FACE + "#9201=TESSELLATED_GEOMETRIC_SET('',(#9097));\n"
    more += "#9300=SHAPE_REPRESENTATION('',(#9004),#9);\n#9302=REPRESENTATION_MAP(#9004,#9300);\n"
    more += "#9301=MAPPED_ITEM('',#9302,#9004);\n"
    record, _ = _to_ifc(box_file(tmp_path / "a.stp", more), capsys)
    kinds = ("RIGHT_ANGULAR_WEDGE", "TESSELLATED_GEOMETRIC_SET", "MAPPED_ITEM")
    assert record["engine"] == "python IFC writer"
    assert (record["skipped"], record["total"]) == (3, 4)
    assert record["reasons"] == {f"not read:{kind}": 1 for kind in kinds}


#: A set of one mesh: a face, which no reader takes, and each kind the Python reader takes.
_MESH_SETS = {
    "a face": _FACE + "#9101=TESSELLATED_GEOMETRIC_SET('',(#9097));\n",
    **{
        kind: KINDS[kind].replace("#9101", "#9097") + "#9101=TESSELLATED_GEOMETRIC_SET('',(#9097));\n"
        for kind in sorted(_solid_source.FACE_SETS)
    },
}


@pytest.mark.parametrize("of", _MESH_SETS)
def test_a_set_of_meshes_is_one_body_in_every_record(tmp_path, monkeypatch, capsys, of):
    """In IFC, and in STEP by the native writer and, beside a sphere, by the Python one."""
    one = {"TESSELLATED_GEOMETRIC_SET": 1}
    source = box_file(tmp_path / "a.stp", _MESH_SETS[of], items="#9101")
    record, _, omitted = _convert(source, monkeypatch, capsys, False)
    assert (record["engine"], omitted, record["reasons"]) == ("adacpp:native STEP writer", one, one)
    record, omitted = _to_ifc(source, capsys)
    assert (record["engine"], omitted) == ("adacpp:native IFC writer", one)
    assert (record["skipped"], record["total"], record["reasons"]) == (1, 2, one)
    source = box_file(tmp_path / "b.stp", _MESH_SETS[of] + _BALL % 9301, items="#9101,#9301")
    record, _, omitted = _convert(source, monkeypatch, capsys, False)
    assert (record["engine"], omitted, record["reasons"]) == ("python STEP writer", one, one)


def test_a_mesh_beside_a_long_set_is_a_body_of_its_own(tmp_path):
    """The set is longer than the piece of the file the census has of two chunks at once."""
    many = ",".join(["#9097"] * 3000)
    more = _FACE_SET + _FACE_SET.replace("#9097", "#9096").replace("#9098", "#9095")
    more += f"#9101=TESSELLATED_GEOMETRIC_SET('a;b',({many}));\n"
    census = _solid_source.step_root_census(box_file(tmp_path / "a.stp", more))
    assert (census.mesh_sets, census.unread_mesh_sets) == (1, 0)
    assert (census["TRIANGULATED_FACE_SET"], census.in_meshes) == (2, {"TRIANGULATED_FACE_SET": 1})
    rest = _solid_source.roots_but(census, _solid_source.NATIVE_ROOT_KINDS)
    assert rest == {"TRIANGULATED_FACE_SET": 1, "TESSELLATED_GEOMETRIC_SET": 1}


def _native_that_gives(monkeypatch, written: str, **stats) -> None:
    """A native writer that writes the statements ``written`` and gives made-up statistics."""
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.step._native_audit import native_step_to_step_fault

    if native_step_to_step_fault():  # asked before the writer is replaced
        pytest.skip("this adacpp's STEP to STEP writer is not used")
    complete = {"faces_dropped": 0, "drop_reasons": {}, "not_kept": {}, "not_exact": {}, "shell_notes": {}}

    def writer(_, out, **__):
        pathlib.Path(out).write_text(written)
        return {**complete, **stats}

    writer.__doc__ = "not_kept"  # what a build that says what it did not keep is known by
    monkeypatch.setattr(adacpp.cad, "stream_step_to_step", writer)


def _python_that_gives(monkeypatch, emitted: int | None) -> None:
    """A Python writer of so many bodies; None for one that raises."""
    from ada.cadit.step.write import stream_step_to_step as module

    def writer(_, out, **__):
        if emitted is None:
            raise ValueError("a statement the reader does not know")
        out.write_text("#1=MANIFOLD_SOLID_BREP('',#9);\n" * emitted)
        return {"emitted": emitted, "skipped": 0, "total": emitted, "reasons": {}, "not_read": {}}

    monkeypatch.setattr(module, "stream_step_to_step", writer)


@pytest.mark.parametrize("emitted", [None, 0])
def test_a_native_result_of_definitions_only_is_kept_when_python_gives_nothing(tmp_path, monkeypatch, capsys, emitted):
    """It has no body as faces, and lacks another one: still more than an error or an empty file."""
    counts = {"solids_in": 2, "solids_out": 1, "not_brep": {"CSG_SOLID": 1}}
    _native_that_gives(monkeypatch, "#1=CSG_SOLID('',#9);\n", drop_reasons={"not-read:BLOCK": 1}, **counts)
    _python_that_gives(monkeypatch, emitted)
    source = box_file(tmp_path / "a.stp", KINDS["BLOCK"])
    record, written, omitted = _convert(source, monkeypatch, capsys, False)
    assert (record["engine"], written, omitted) == ("adacpp:native STEP writer", 1, {"BLOCK": 1})
    assert ("does not know" if emitted is None else "wrote no body") in record["fallbacks"][-1]["reason"]


def test_a_native_result_that_is_not_exact_does_not_replace_the_one_of_python(tmp_path, monkeypatch, capsys):
    """It has more bodies, and lacks one, but can never be kept."""
    counts = {"solids_in": 4, "solids_out": 3, "not_exact": {"extrusion:outline-is-a-polygon": 1}}
    three = "#1=MANIFOLD_SOLID_BREP('',#9);\n" * 3
    _native_that_gives(monkeypatch, three, drop_reasons={"root:no-geometry": 1}, **counts)
    _python_that_gives(monkeypatch, 2)
    record, written, _ = _convert(box_file(tmp_path / "a.stp", KINDS["BLOCK"]), monkeypatch, capsys, False)
    assert (record["engine"], written, len(record["fallbacks"])) == ("python STEP writer", 2, 1)


@pytest.mark.parametrize("known", [True, False], ids=["counted", "not-counted"])
@pytest.mark.parametrize("copied", [None, 1, 3])
def test_the_b_rep_copy_replaces_the_python_result_only_with_as_many_bodies(
    tmp_path, monkeypatch, capsys, copied, known
):
    """Python writes a box and a sphere, and has no form for the FACETED_BREP. ``copied``: what the copy has, None
    where the CAD kernel finds no shape."""
    from ada.cadit.step import _not_kept, native_step_to_step
    from ada.comms.rest.converters import step_stream

    files = []

    def copy(_, out):
        files.append(out)
        if copied is None:
            raise RuntimeError("the CAD kernel finds no shape in the STEP file")
        out.write_text("#1=MANIFOLD_SOLID_BREP('',#9);\n" * copied)
        return copied, copied

    def no_native(*_, **__):
        raise RuntimeError("not this time")

    monkeypatch.setattr(native_step_to_step, "native_step_to_step", no_native)
    monkeypatch.setattr(_not_kept, "bodies_for_brep_writer", lambda _: 3 if known else None)
    monkeypatch.setattr(step_stream, "_copy_step_shapes", copy)
    source = box_file(tmp_path / "a.stp", KINDS["SPHERE"] + KINDS["FACETED_BREP"].replace("#9101", "#9102"))
    record, written, omitted = _convert(source, monkeypatch, capsys, False)
    if copied == 3:
        assert (record["engine"], written, omitted) == ("occ STEP writer", 3, {"SPHERE": 1})
    else:
        assert (record["engine"], written, omitted) == ("python STEP writer", 2, {"FACETED_BREP": 1})
        assert (record["skipped"], record["total"], record["reasons"]) == (1, 3, {"FACETED_BREP": 1})
        why = "finds no shape" if copied is None else "copied 1 bodies, and 2 are written"
        assert why in record["fallbacks"][-1]["reason"]
    assert len(files) == 1 and not files[0].exists()


def test_a_kind_that_the_reader_and_the_writer_leave_out_is_counted_for_both(tmp_path, monkeypatch, capsys):
    """One set of meshes that no reader takes, and one the Python writer has no form for."""
    from ada.cadit.step import native_step_to_step

    def no_native(*_, **__):
        raise RuntimeError("not this time")

    monkeypatch.setattr(native_step_to_step, "native_step_to_step", no_native)
    more = _FACE + "#9101=TESSELLATED_GEOMETRIC_SET('',(#9097));\n"
    more += KINDS["TRIANGULATED_FACE_SET"].replace("#9101", "#9197").replace("#9100", "#9196")
    more += "#9201=TESSELLATED_GEOMETRIC_SET('',(#9197));\n"
    record, written, omitted = _convert(box_file(tmp_path / "a.stp", more), monkeypatch, capsys, True)
    both = {"TESSELLATED_GEOMETRIC_SET": 2}
    assert (record["engine"], written, omitted) == ("python STEP writer", 1, both)
    assert (record["skipped"], record["total"], record["reasons"]) == (2, 3, both)
