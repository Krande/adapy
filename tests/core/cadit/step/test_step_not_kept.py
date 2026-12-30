"""A STEP file written by a native writer that lacks a body is refused, and what else it lacks is reported.

adacpp counts what its STEP writer did not keep by entity type (``not_kept``), and the shells that do not close
(``shell_notes``). The Python writers say which solids their readers do not take."""

import logging
import re
import sys
import types

import pytest

import ada
from ada.cadit.step import _not_kept
from ada.cadit.step._native_audit import require_complete_native_output
from ada.cadit.step.native_ifc_to_step import native_ifc_to_step
from ada.cadit.step.native_step_to_step import native_step_to_step
from ada.cadit.step.write._solid_source import RootCensus
from ada.config import logger
from ada.fem.formats import conversion_report

from .box_with_more import (
    CURVES,
    EXTRUDED,
    SQUARE,
    box_faces,
    box_file,
    findings_of,
    reads_every_solid,
)

OK = {"solids_in": 1, "solids_out": 1, "faces_in": 6, "faces_out": 6, "faces_dropped": 0, "drop_reasons": {}}
NEW = {**OK, "not_brep": {}, "not_exact": {}, "shell_notes": {}, "not_kept": {}}


@pytest.fixture
def warnings():
    """WARNING messages of adapy's logger (it does not propagate, so caplog cannot see them), without the lines the
    conversion report logs for its findings."""
    messages: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING and not record.getMessage().startswith("["):
                messages.append(record.getMessage())

    handler = _Collect()
    logger.addHandler(handler)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)


#: The census of a file of one box.
BOX = RootCensus({"MANIFOLD_SOLID_BREP": 1})
_DRAWN = "#9300=TESSELLATED_ANNOTATION_OCCURRENCE('',(#9301),#%d);"


def _check(stats, source="a.stp", **kwargs):
    return require_complete_native_output(stats, "STEP->STEP", source, **kwargs)


# --------------------------------------------------------------------------- the statistics


@pytest.mark.parametrize("stats", [OK, NEW, {**NEW, "not_kept": {"FACETED_BREP": 0}, "shell_notes": None}])
def test_a_complete_file_and_an_older_build_give_no_message(stats, warnings):
    with conversion_report.collect() as report:
        _check(stats)
        _check(stats, refuse_open_shells=True)
    assert not warnings and not report.findings


@pytest.mark.parametrize(
    "kind",
    [
        "EXTRUDED_FACE_SOLID",
        "FACETED_BREP",
        "FACE_BASED_SURFACE_MODEL",
        "CURVE_BOUNDED_SURFACE",
        "A_KIND_NOBODY_KNOWS",
        "GEOMETRIC_CURVE_SET+A_KIND_NOBODY_KNOWS",  # the types of a complex record
        "GEOMETRIC_REPRESENTATION_ITEM",
        "GEOMETRIC_SET",  # there is no file to look into
        "MAPPED_ITEM",
    ],
)
def test_a_body_that_is_not_kept_refuses_the_result(kind, warnings):
    with conversion_report.collect() as report, pytest.raises(RuntimeError, match="left out 2 ") as exc:
        _check({**NEW, "not_kept": {kind: 2, "STYLED_ITEM": 5}} if kind != "MAPPED_ITEM" else _old({kind: 2}))
    assert f"2 {kind}" in str(exc.value) and "STYLED_ITEM" not in str(exc.value)
    assert not warnings and not report.findings  # nothing is said of a file that is thrown away


def _old(not_kept):
    return {**OK, "not_kept": not_kept, "shell_notes": {}}


def test_links_colours_properties_and_curves_are_reported_in_one_warning(warnings):
    not_kept = {
        "GEOMETRIC_CURVE_SET": 15,
        "NEXT_ASSEMBLY_USAGE_OCCURRENCE": 12,
        "PRODUCT": 11,
        "PROPERTY_DEFINITION": 358,
        "STYLED_ITEM": 45,
        "FLATNESS_TOLERANCE": 2,
        "BOUNDED_CURVE+RATIONAL_B_SPLINE_CURVE+REPRESENTATION_ITEM": 1,
    }
    with conversion_report.collect() as report:
        _check({**NEW, "not_kept": not_kept, "shell_notes": {"shell:open": 3}})
    (message,) = warnings
    assert all(f"{n} {kind}" in message for kind, n in not_kept.items()) and "3 shell:open" in message
    assert findings_of(report) == {
        **{("omitted", kind): n for kind, n in not_kept.items()},
        ("approximated", "shell:open"): 3,
    }


def test_faces_without_area_are_in_the_same_warning(warnings):
    stats = {**NEW, "drop_reasons": {"face:degenerate-skipped(read)": 4}, "not_kept": {"PRODUCT": 1}}
    _check(stats, allow_faces_without_area=True)
    (message,) = warnings
    assert "4 face(s)" in message and "1 PRODUCT" in message


@pytest.mark.parametrize("note", ["shell:open", "shell:edge-of-more-than-two-faces"])
def test_a_surface_that_became_a_solid(note, warnings):
    """Refused where the fallback writes a surface, reported where it does not."""
    stats = {**NEW, "shell_notes": {note: 1}}
    with pytest.raises(RuntimeError, match="open surfaces .* as closed solids"):
        _check(stats, refuse_open_shells=True)
    assert not warnings
    _check(stats)
    assert len(warnings) == 1 and note in warnings[0]


def test_a_shell_that_closes_is_no_reason_to_refuse(warnings):
    _check({**NEW, "shell_notes": {"shell:nesting-unknown": 1}}, refuse_open_shells=True)
    assert len(warnings) == 1


def test_later_builds_count_solids_among_the_reasons(warnings):
    """Refused for one the Python reader takes and for an unknown one, kept for one that no route writes."""

    def stats(*kinds):
        reasons = {f"not-read:{kind}": 1 for kind in kinds}
        return {**NEW, "solids_in": 1 + len(kinds), "drop_reasons": reasons}

    for kinds in (["BLOCK"], ["A_KIND_NOBODY_KNOWS"], ["BLOCK", "RIGHT_ANGULAR_WEDGE"]):
        with pytest.raises(RuntimeError, match=f"left out 1 {kinds[0]}"):
            _check(stats(*kinds), census=BOX)
    with pytest.raises(RuntimeError, match="incomplete"):  # one more is missing, without a reason
        _check({**stats("MAPPED_ITEM"), "solids_in": 3}, census=BOX)
    with pytest.raises(RuntimeError, match="surface:null"):
        _check({**NEW, "solids_in": 2, "drop_reasons": {"not-read:ELLIPSOID": 1, "surface:null": 1}}, census=BOX)
    with pytest.raises(RuntimeError, match="not-read:ELLIPSOID"):  # nothing is known of a source that is not STEP
        _check(stats("ELLIPSOID"))
    assert not warnings
    with conversion_report.collect() as report:
        _check(stats("MAPPED_ITEM", "RIGHT_ANGULAR_WEDGE"), census=BOX)
    assert findings_of(report) == {("omitted", "MAPPED_ITEM"): 1, ("omitted", "RIGHT_ANGULAR_WEDGE"): 1}
    assert len(warnings) == 1


def test_an_output_that_lacks_whole_solids_is_told_from_a_damaged_one(warnings):
    """The first may be kept when no other route gives a result; one with faces missing never is."""
    from ada.cadit.step._native_audit import BodiesLeftOut

    whole = {**OK, "solids_in": 2, "drop_reasons": {"root:no-geometry": 1}}
    with pytest.raises(BodiesLeftOut):
        _check(whole, census=BOX)
    with pytest.raises(BodiesLeftOut):
        _check(OK, census=RootCensus({**BOX, "BLOCK": 1}))
    assert not warnings
    _check(whole, census=BOX, refuse_missing_bodies=False)
    assert len(warnings) == 1 and "left out 1 MANIFOLD_SOLID_BREP" in warnings[0]

    for damaged in (
        {"faces_dropped": 1},
        {"drop_reasons": {"root:no-geometry": 1, "surface:null": 1}},
        {"solids_in": 3},
    ):
        with pytest.raises(RuntimeError, match="incomplete") as raised:
            _check({**whole, **damaged}, census=BOX, refuse_missing_bodies=False)
        assert not isinstance(raised.value, BodiesLeftOut)


def test_a_kind_in_two_entries_is_counted_once(warnings):
    stats = {**NEW, "solids_in": 2, "not_kept": {"MAPPED_ITEM": 3}, "drop_reasons": {"not-read:MAPPED_ITEM": 1}}
    assert _not_kept.left_out(stats, BOX) == {"MAPPED_ITEM": 3}


def test_an_empty_census_is_a_census(warnings):
    """A file of which no root is known can still lack a solid, and have mapped items."""
    stats = {**OK, "solids_in": 2, "drop_reasons": {"root:no-geometry": 1}}
    _check(stats, census=RootCensus(), refuse_missing_bodies=False)
    assert len(warnings) == 1 and "left out 1 root:no-geometry" in warnings[0]
    assert _not_kept.left_out(OK, RootCensus(mapped_items=2)) == {"MAPPED_ITEM": 2}


@pytest.mark.parametrize("kind", ["GEOMETRIC_SET", "TESSELLATED_GEOMETRIC_SET", *sorted(_not_kept.FACE_SETS)])
def test_a_mesh_or_a_set_never_refuses_an_ifc_file(tmp_path, monkeypatch, warnings, kind):
    """Also by a build that lists it: the Python IFC writer has nothing for it either."""
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.step.native_step_to_ifc import native_step_to_ifc

    writer = adacpp.cad.stream_step_to_ifc
    monkeypatch.setattr(
        adacpp.cad, "stream_step_to_ifc", lambda *a, **k: {**writer(*a, **k), "not_kept": {kind: 1}}, raising=True
    )
    source = box_file(tmp_path / "a.stp", f"#9101={kind}('',(#9099));\n")
    with conversion_report.collect() as report:
        stats = native_step_to_ifc(source, tmp_path / "out.ifc")
    assert findings_of(report) == {("omitted", kind): 1} and stats["reasons"] == {kind: 1}


@pytest.mark.parametrize("name", ["step_to_step", "ifc_to_step", "ngeom_to_step", "ifc_sweep"])
def test_a_check_of_the_build_reports_nothing(monkeypatch, warnings, name):
    """Neither what the writer left out of the check's own file, nor what else is found on the way."""
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.step import _native_audit
    from ada.cadit.step._ifc_sweeps import Kind

    check = getattr(_native_audit, f"native_{name}_fault")
    if not hasattr(adacpp.cad, entry := f"stream_{name.replace('ifc_sweep', 'ifc_to_step')}"):
        pytest.skip("this adacpp has no such writer")
    writer, asked = getattr(adacpp.cad, entry), []

    def lists_a_product(*args, **kwargs):
        asked.append(entry)
        conversion_report.current().omitted("a stage", "SOMETHING", "", "found on the way")
        return {**writer(*args, **kwargs), "not_kept": {"PRODUCT": 1}, "shell_notes": {}}

    monkeypatch.setattr(adacpp.cad, entry, lists_a_product)
    check.cache_clear()
    try:
        with conversion_report.collect() as report:
            check(*([Kind("IfcSphere")] if name == "ifc_sweep" else []))
    finally:
        check.cache_clear()
    assert asked and not report.findings
    assert not [w for w in warnings if "PRODUCT" in w]


def test_a_build_that_counts_every_solid_is_not_held_against_the_census(warnings):
    _check(NEW, census=RootCensus({**BOX, "BLOCK": 1}))
    assert not warnings


def test_a_boolean_too_long_to_read_is_no_reason_to_refuse(warnings):
    _check(OK, census=RootCensus({**BOX, "BLOCK": 1}, exact=False))
    assert not warnings


def test_a_build_that_reads_more_kinds_than_are_known(warnings):
    census = RootCensus({**BOX, "SPHERE": 1, "BLOCK": 1, "TORUS": 1})
    routes = [_not_kept.NextRoute(lacks={"BLOCK", "SPHERE", "TORUS"})]
    _check({**OK, "solids_in": 4, "solids_out": 4}, census=census, next_routes=routes)
    assert not warnings
    # The first more is the sphere, which later builds read; which is the second is not known.
    for more, missing in ((1, "1 BLOCK, 1 TORUS;"), (2, "1 BLOCK or TORUS;")):
        _check({**OK, "solids_in": 1 + more, "solids_out": 1 + more}, census=census, next_routes=routes)
        assert f"left out {missing}" in warnings.pop()


@pytest.mark.parametrize(
    ("missing", "refused"),
    [
        ({"RIGHT_ANGULAR_WEDGE": 1, "SOLID_WITH_CURVED_SLOT": 2, "MAPPED_ITEM": 1}, None),
        ({"RIGHT_ANGULAR_WEDGE": 1, "SPHERE": 1}, "left out 1 SPHERE$"),
        ({"RIGHT_ANGULAR_WEDGE": 1, "A_KIND_NOBODY_KNOWS": 1}, "left out 1 A_KIND_NOBODY_KNOWS$"),
    ],
)
def test_only_a_body_another_route_may_write_refuses_the_result(missing, refused, warnings):
    if refused:
        with pytest.raises(RuntimeError, match=refused):
            _check(_old(missing), census=BOX)
        assert not warnings
    else:
        _check(_old(missing), census=BOX)
        assert len(warnings) == 1 and all(f"{n} {kind}" in warnings[0] for kind, n in missing.items())


@pytest.mark.parametrize(
    "why",
    ["extrusion:outline-is-a-polygon", "extrusion:nobody-knows", "extrusion:outlines-touch-a-bit", "nobody-knows"],
)
@pytest.mark.parametrize("beside", [{}, {"extrusion:outlines-touch": 1}])
@pytest.mark.parametrize("refuse", [True, False])
def test_a_solid_that_is_not_exact_refuses_the_result(warnings, why, beside, refuse):
    """Also for a reason that is not known, and where no other route gives a result."""
    stats = {**NEW, "solids_in": 2, "solids_out": 2, "not_exact": {why: 1, **beside}}
    with pytest.raises(RuntimeError, match=f"exact shape.*{why}"):
        _check(stats, census=BOX, refuse_missing_bodies=refuse, allow_definitions=True)
    assert not warnings


def test_outlines_that_touch_are_no_loss_of_shape(warnings):
    _check({**NEW, "not_exact": {"extrusion:outlines-touch": 1}}, census=BOX)
    assert not warnings


@pytest.mark.parametrize(
    ("why", "kind"),
    [
        ("root:no-geometry", "BOOLEAN_RESULT or EXTRUDED_AREA_SOLID or REVOLVED_FACE_SOLID"),
        ("extrusion:no-height", "BOOLEAN_RESULT or EXTRUDED_AREA_SOLID"),
        ("extrusion:nobody-knows", "BOOLEAN_RESULT or EXTRUDED_AREA_SOLID"),
        ("revolve:nobody-knows", "BOOLEAN_RESULT or REVOLVED_FACE_SOLID"),
        ("sweep:nobody-knows", "BOOLEAN_RESULT"),
        ("solid:operand-missing", "BOOLEAN_RESULT"),
    ],
)
def test_a_solid_that_nothing_was_made_of_is_never_passed_over(warnings, why, kind):
    """By what the reason starts with, so also for one that is not known: refused, and reported where the result is
    the only one there is."""
    from ada.cadit.step._native_audit import BodiesLeftOut

    kinds = ["EXTRUDED_AREA_SOLID", "BOOLEAN_RESULT", "REVOLVED_FACE_SOLID"]
    kinds = kinds if why != "root:no-geometry" else kinds[:2]
    kind = kind.removesuffix(" or REVOLVED_FACE_SOLID") if why == "root:no-geometry" else kind
    census = RootCensus(dict.fromkeys(kinds, 1))
    stats = {**NEW, "solids_in": 3, "solids_out": 2, "drop_reasons": {why: 1}}
    with pytest.raises(BodiesLeftOut, match=why) as raised:
        _check(stats, census=census)
    assert raised.value.written == 2 and not warnings
    with conversion_report.collect() as report:
        _check(stats, census=census, refuse_missing_bodies=False)
    assert findings_of(report) == {("omitted", kind): 1}
    assert len(warnings) == 1 and f"left out 1 {kind}" in warnings[0]


def test_an_unknown_reason_is_taken_for_a_damaged_solid(warnings):
    from ada.cadit.step._native_audit import BodiesLeftOut

    stats = {**NEW, "solids_in": 2, "drop_reasons": {"nobody-knows:it": 1}}
    with pytest.raises(RuntimeError, match="nobody-knows:it") as raised:
        _check(stats, census=BOX, refuse_missing_bodies=False)
    assert not isinstance(raised.value, BodiesLeftOut) and not warnings


@pytest.mark.parametrize(
    ("beside", "patch", "refused"),
    [
        ({}, {}, 4),  # the Python route writes them all, with faces
        ({"SWEPT_DISK_SOLID": 1}, {}, None),  # it would lose the disk
        ({"EXTRUDED_FACE_SOLID": 1}, {}, None),
        ({"SWEPT_DISK_SOLID": 1}, {"solids_in": 5, "drop_reasons": {"not-read:BLOCK": 1}}, 2),  # a body is missing
        ({"SWEPT_DISK_SOLID": 1}, {"not_kept": {"TORUS": 1}}, 2),
        ({"SWEPT_DISK_SOLID": 1}, {"not_kept": {"PRODUCT": 1, "GEOMETRIC_CURVE_SET": 1}}, None),  # none is
    ],
)
def test_a_result_with_every_body_gives_way_only_to_one_that_loses_none(tmp_path, warnings, beside, patch, refused):
    """Four solids, two of them definitions. ``refused``: the number a later result is held against."""
    from ada.cadit.step._native_audit import BodiesLeftOut
    from ada.cadit.step.native_step_to_step import _routes_after

    stats = {**NEW, "solids_in": 4, "solids_out": 4, "not_brep": {"CSG_SOLID": 2}, **patch}
    how = {
        "census": RootCensus({"MANIFOLD_SOLID_BREP": 1 if beside else 2, "SPHERE": 2, **beside}),
        "next_routes": _routes_after(True),
        "allow_definitions": True,
    }
    if refused:
        with pytest.raises(BodiesLeftOut) as raised:
            _check(stats, tmp_path / "a.stp", **how)
        assert raised.value.written == refused and not warnings
        return
    with conversion_report.collect() as report:
        _check(stats, tmp_path / "a.stp", **how)
    assert findings_of(report)[("approximated", "CSG_SOLID")] == 2 and len(warnings) == 1


def test_a_swept_face_is_lost_only_where_the_python_reader_is_needed(tmp_path):
    """Beside a boolean the native reader gives it to the Python writer."""
    from ada.cadit.step.native_step_to_step import _routes_after

    python = _routes_after(False)[0]
    for kind, lost in {"BOOLEAN_RESULT": {}, "SPHERE": {"EXTRUDED_FACE_SOLID": 1}}.items():
        census = RootCensus({**BOX, "EXTRUDED_FACE_SOLID": 1, kind: 1})
        assert _not_kept.lost_by(python, tmp_path / "a.stp", census) == lost


@pytest.mark.parametrize(
    ("patch", "how", "why"),
    [
        ({"not_exact": {"extrusion:nobody-knows": 1}}, {"allow_definitions": True}, "exact shape"),
        ({"not_brep": {"CSG_SOLID": 1}}, {}, "no B-rep"),
        ({"shell_notes": {"shell:open": 1}}, {"refuse_open_shells": True}, "open surfaces"),
    ],
)
@pytest.mark.parametrize(
    "missing", [{"drop_reasons": {"root:no-geometry": 1}}, {"drop_reasons": {"not-read:BLOCK": 1}}]
)
def test_what_refuses_a_result_for_good_comes_before_a_missing_body(patch, how, why, missing):
    """Else it counts as one to go back to, and is refused once more there."""
    from ada.cadit.step._native_audit import BodiesLeftOut

    stats = {**NEW, "solids_in": 3, "solids_out": 2, **missing}
    with pytest.raises(BodiesLeftOut):
        _check(stats, census=BOX, **how)
    for refuse in (True, False):
        with pytest.raises(RuntimeError, match=why) as raised:
            _check({**stats, **patch}, census=BOX, refuse_missing_bodies=refuse, **how)
        assert not isinstance(raised.value, BodiesLeftOut)


def test_a_solid_written_as_a_definition(tmp_path, warnings):
    """Refused where another route may write its faces, with those of its kind that are missing; else it is told as
    what it is, and is not among the missing ones of the engine record."""
    from ada.cadit.step._native_audit import BodiesLeftOut

    stats = {**NEW, "solids_in": 4, "solids_out": 4, "not_brep": {"CSG_SOLID": 2}, "not_kept": {"CSG_SOLID": 1}}
    with pytest.raises(BodiesLeftOut, match="left out 3 CSG_SOLID") as raised:
        _check(stats, census=BOX, allow_definitions=True)
    assert raised.value.written == 2
    with pytest.raises(RuntimeError, match="no B-rep") as raised:  # the caller has not said that it may
        _check(stats, census=BOX, refuse_missing_bodies=False)
    assert not isinstance(raised.value, BodiesLeftOut) and not warnings

    stats["not_kept"] = {}
    with conversion_report.collect() as report:
        _check(stats, census=BOX, allow_definitions=True, refuse_missing_bodies=False)
    assert findings_of(report) == {("approximated", "CSG_SOLID"): 2}
    assert len(warnings) == 1 and "2 CSG_SOLID as an exact definition" in warnings[0] and "left out" not in warnings[0]
    assert _not_kept.as_skipped(stats, tmp_path / "a.stp", BOX) == {}


# --------------------------------------------------------------------------- what the file holds


@pytest.mark.parametrize(
    ("kind", "more", "bodies"),
    [
        ("GEOMETRIC_SET", "#9200=GEOMETRIC_SET('',(#9001,#9018,#9111));", 0),
        ("GEOMETRIC_SET", "#9200 = GEOMETRIC_SET ('a;b',(#9018,#9110));", 1),  # a surface with an edge
        ("GEOMETRIC_SET", "#9200=GEOMETRIC_SET('',(#9999));", 1),  # a statement that is not there
        ("TESSELLATED_GEOMETRIC_SET", "#9200=TESSELLATED_GEOMETRIC_SET('',(#9112));", 1),
        ("TRIANGULATED_SURFACE_SET", "#9200=TESSELLATED_GEOMETRIC_SET('',(#9112));", 0),  # counted with the set
        ("TRIANGULATED_SURFACE_SET", "", 1),
        ("TESSELLATED_GEOMETRIC_SET", "#9200=TESSELLATED_GEOMETRIC_SET('',(#9112));\n" + _DRAWN % 9200, 0),
        ("TRIANGULATED_SURFACE_SET", _DRAWN % 9112, 0),
        ("TESSELLATED_SOLID", "#9200=TESSELLATED_SOLID('',(#9113),$);", 1),
        ("TESSELLATED_SOLID", "#9200=TESSELLATED_SOLID('',(#9113),#9114);", 0),  # the mesh of a B-rep in the file
        ("TESSELLATED_SHELL", "#9200=TESSELLATED_SHELL('',(#9113),#9114);", 0),
    ],
)
def test_sets_and_meshes_are_bodies_by_what_the_file_says(tmp_path, kind, more, bodies):
    path = tmp_path / "sets.stp"
    path.write_text(
        "DATA;\n" + SQUARE + "#9110=CURVE_BOUNDED_SURFACE('',#9005,(#9018),.T.);\n"
        "#9111=(BOUNDED_CURVE()CURVE()RATIONAL_B_SPLINE_CURVE((1.,1.))REPRESENTATION_ITEM(''));\n"
        f"#9112=TRIANGULATED_SURFACE_SET('',#9115,3,(),(),((1,2,3)));\n{more}\nENDSEC;\n"
    )
    assert _not_kept.bodies_of({kind: 1}, path) == ({kind: 1} if bodies else {})


# --------------------------------------------------------------------------- the conversion


@pytest.fixture
def convert(tmp_path, monkeypatch, capsys):
    """STEP to STEP, or to IFC, as the converter runs it: ``(engine, reasons of the fallbacks, text of the result,
    findings)``."""
    cad = getattr(pytest.importorskip("adacpp"), "cad", None)
    if "not_kept" not in (getattr(getattr(cad, "stream_step_to_step", None), "__doc__", None) or ""):
        pytest.skip("this adacpp does not say what it did not keep")
    from ada.cadit.step._native_audit import native_step_to_step_fault
    from ada.comms.rest.converters import engine_record, step_stream

    if native_step_to_step_fault():
        pytest.skip("this adacpp's STEP to STEP writer is not used")
    monkeypatch.setenv("ADA_STEP_STREAM_WORKERS", "2")

    def run(source, target="step"):
        via = {"step": step_stream._via_step_stream_to_step, "ifc": step_stream._via_step_stream_to_ifc}[target]
        with conversion_report.collect() as report:
            out = via(source, lambda *a: None)
        try:
            text = out.read_text()
        finally:
            out.unlink()
        record = engine_record.parse(capsys.readouterr().err)
        return record.get("engine"), [f["reason"] for f in record["fallbacks"]], text, findings_of(report)

    return run


NATIVE, PYTHON, BREP = "adacpp:native STEP writer", "python STEP writer", "occ STEP writer"
NATIVE_IFC = "adacpp:native IFC writer"


def test_converting_a_complete_file_gives_no_warning(tmp_path, convert, warnings):
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp"))
    assert (engine, fallbacks, findings, warnings) == (NATIVE, [], {}, [])
    assert text.count("MANIFOLD_SOLID_BREP(") == 1


_AXIS = "#9099=AXIS1_PLACEMENT('',#9001,#9002);\n"
_WEDGE = "#9101=RIGHT_ANGULAR_WEDGE('',#9004,1.,1.,1.,0.5);\n"
#: kind -> statements of one. The Python reader takes the first, and no reader the second.
READ = {
    "BLOCK": "#9101=BLOCK('',#9004,1.,1.,1.);\n",
    "SPHERE": "#9101=SPHERE('',0.5,#9001);\n",
    "TORUS": _AXIS + "#9101=TORUS('',#9099,1.,0.25);\n",
    "RIGHT_CIRCULAR_CYLINDER": _AXIS + "#9101=RIGHT_CIRCULAR_CYLINDER('',#9099,1.,0.5);\n",
}
SWEPT = ("EXTRUDED_FACE_SOLID", "REVOLVED_FACE_SOLID")  #: Builds after 0.63.1 read these.
UNREAD = {
    "EXTRUDED_FACE_SOLID": EXTRUDED,
    "REVOLVED_FACE_SOLID": "#9098=DIRECTION('',(0.,1.,0.));\n#9099=AXIS1_PLACEMENT('',#9001,#9098);\n"
    "#9101=REVOLVED_FACE_SOLID('',#9017,#9099,1.);\n",
    "SWEPT_FACE_SOLID": "#9101=SWEPT_FACE_SOLID('',#9017);\n",
    "RIGHT_ANGULAR_WEDGE": _WEDGE,
    "ELLIPSOID": "#9101=ELLIPSOID('',#9004,1.,1.,1.);\n",
    "FACE_BASED_SURFACE_MODEL": "#9100=CONNECTED_FACE_SET('',(#9017));\n#9101=FACE_BASED_SURFACE_MODEL('',(#9100));\n",
}
MESH = (
    "#9100=COORDINATES_LIST('',3,((5.,0.,0.),(6.,0.,0.),(6.,1.,0.)));\n"
    "#9101=TRIANGULATED_FACE_SET('',#9100,3,$,$,((1,2,3)));\n"
)


@pytest.mark.parametrize("wrapped", [False, True], ids=["alone", "in-a-csg-solid"])
@pytest.mark.parametrize("kind", READ)
def test_converting_a_file_with_a_solid_only_python_reads(tmp_path, convert, kind, wrapped):
    more = READ[kind] + ("#9102=CSG_SOLID('',#9101);\n" if wrapped else "")
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp", more))
    assert engine == PYTHON and len(fallbacks) == 1
    assert f"left out 1 {kind}" in fallbacks[0] or (reads_every_solid() and "left out 1 CSG_SOLID" in fallbacks[0])
    assert text.count("MANIFOLD_SOLID_BREP(") == 2 and not findings


#: kind -> statements of one that the Python reader takes and the Python STEP writer has no form for.
NO_FORM = {
    "FACETED_BREP": "#9100=CLOSED_SHELL('',(#9017));\n#9101=FACETED_BREP('',#9100);\n",
    "TRIANGULATED_FACE_SET": MESH,
    "COMPLEX_TRIANGULATED_FACE_SET": MESH.replace("=TRIANGULATED_FACE_SET", "=COMPLEX_TRIANGULATED_FACE_SET").replace(
        "((1,2,3))", "((1,2,3)),()"
    ),
    "TRIANGULATED_SURFACE_SET": MESH.replace("_FACE_SET", "_SURFACE_SET").replace("$,$", "(),()"),
    "GEOMETRIC_SET": "#9100=RECTANGULAR_TRIMMED_SURFACE('',#9005,0.,1.,0.,1.,.T.,.T.);\n"
    "#9101=GEOMETRIC_SET('',(#9100));\n",
}


@pytest.mark.parametrize("kind", [*NO_FORM, *READ])
def test_what_the_python_step_writer_has_a_form_for(tmp_path, kind):
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step

    source = box_file(tmp_path / "a.stp", {**NO_FORM, **READ}[kind])
    lacks = kind in _not_kept.PYTHON_STEP_WRITER_LACKS
    assert lacks is (kind in NO_FORM)
    assert stream_step_to_step(source, tmp_path / "out.stp")["emitted"] == (1 if lacks else 2)


@pytest.mark.parametrize("beside", [None, "SPHERE"])
@pytest.mark.parametrize("kind", NO_FORM)
@pytest.mark.parametrize("over", [False, True], ids=["under-the-limit", "over-the-limit"])
def test_converting_a_body_the_python_writer_has_no_form_for(
    tmp_path, convert, monkeypatch, warnings, kind, beside, over
):
    """The B-rep writer copies some, but not for a file over its limit, and it has no spheres. Where no route has the
    body the native result is kept, unless something the Python writer does write is missing with it."""
    from ada.comms.rest.converters import step_stream

    more = NO_FORM[kind] + (READ[beside].replace("#9101", "#9105") if beside else "")
    source = box_file(tmp_path / "a.stp", more, items="#9101")
    monkeypatch.setattr(step_stream, "_BREP_REEXPORT_LIMIT", source.stat().st_size - over)
    engine, fallbacks, text, findings = convert(source)
    sphere = "CSG_SOLID" if reads_every_solid() else "SPHERE"
    if kind in _not_kept.BREP_WRITER_HAS and not over:
        assert engine == BREP and f"1 {sphere if beside else kind}" in fallbacks[0]
        assert text.count("SHELL_BASED_SURFACE_MODEL(") == 1
        # The one of FACETED_BREP has one face, so it does not close.
        loose = {("approximated", "FACETED_BREP or MANIFOLD_SOLID_BREP"): 1} if kind == "FACETED_BREP" else {}
        assert findings == loose | ({("omitted", beside): 1} if beside else {})
    elif beside:
        assert engine == PYTHON and text.count("MANIFOLD_SOLID_BREP(") == 2 and f"1 {sphere}" in fallbacks[0]
        assert list(findings.values()) == [1]
    else:
        assert (engine, fallbacks) == (NATIVE, []) and text.count("MANIFOLD_SOLID_BREP(") == 1
        assert findings == {("omitted", kind): 1}
        assert len([w for w in warnings if f"left out 1 {kind}" in w]) == 1


@pytest.mark.parametrize("kind", UNREAD)
def test_converting_a_file_with_a_solid_nobody_reads(tmp_path, convert, warnings, kind):
    """The Python route would lose it too, and take many times as long."""
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp", UNREAD[kind]))
    if kind in SWEPT and reads_every_solid():
        # The native writer states a revolution in IFC's form, which is refused: Python writes its faces.
        assert (engine, len(fallbacks)) == ((PYTHON, 1) if "REVOLVED" in kind else (NATIVE, 0))
        assert text.count("MANIFOLD_SOLID_BREP(") == 2 and not findings
        return
    assert (engine, fallbacks) == (NATIVE, []) and text.count("MANIFOLD_SOLID_BREP(") == 1
    assert findings == {("omitted", kind): 1}
    assert len(warnings) == 1 and f"left out 1 {kind}" in warnings[0]


def test_converting_a_file_the_python_reader_stops_at(tmp_path, convert):
    """A CSG_SOLID around a primitive it does not take: it raises there, whatever else is in the file."""
    more = _WEDGE + "#9102=CSG_SOLID('',#9101);\n#9103=SPHERE('',0.5,#9001);\n"
    engine, fallbacks, _, findings = convert(box_file(tmp_path / "a.stp", more))
    assert (engine, fallbacks) == (NATIVE, [])
    sphere = ("approximated", "CSG_SOLID") if reads_every_solid() else ("omitted", "SPHERE")
    assert findings == {("omitted", "RIGHT_ANGULAR_WEDGE"): 1, sphere: 1}


@pytest.mark.parametrize(
    ("kind", "more"), [*READ.items(), *UNREAD.items(), ("TRIANGULATED_FACE_SET", MESH), ("GEOMETRIC_CURVE_SET", CURVES)]
)
def test_converting_to_ifc_reports_what_the_reader_passes_over(tmp_path, convert, warnings, kind, more):
    """The Python writer has no form for any of them, so the native result is kept."""
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp", more), "ifc")
    if kind in ("SPHERE", *SWEPT) and reads_every_solid():
        assert (engine, fallbacks, findings) == (NATIVE_IFC, [], {})
        return
    assert (engine, fallbacks) == (NATIVE_IFC, []) and text.upper().count("IFCADVANCEDBREP(") == 1
    assert findings == {("omitted", kind): 1}
    assert len(warnings) == 1 and f"left out 1 {kind}" in warnings[0]


def _shells_of_the_box(path) -> str:
    return re.search(r"MANIFOLD_SOLID_BREP\('[^']*',(#\d+)\)", box_file(path).read_text())[1]


@pytest.mark.parametrize("target", ["step", "ifc"])
def test_converting_a_complete_file_of_booleans_and_cavities(tmp_path, convert, warnings, target):
    """A boolean of its own, one in a CSG_SOLID, a solid with a cavity: all are written, none is missed."""
    path = tmp_path / "a.stp"
    shell = _shells_of_the_box(path)
    more = "".join(f"#{n}=MANIFOLD_SOLID_BREP('part',{shell});\n" for n in range(9101, 9105)) + (
        "#9110=BOOLEAN_RESULT('',.UNION.,#9101,#9102);\n#9111=BOOLEAN_RESULT('',.UNION.,#9103,#9104);\n"
        "#9112=CSG_SOLID('',#9111);\n"
        f"#9113=ORIENTED_CLOSED_SHELL('',*,{shell},.F.);\n#9114=BREP_WITH_VOIDS('',{shell},(#9113));\n"
    )
    engine, fallbacks, _, findings = convert(box_file(path, more), target)
    if target == "step" and reads_every_solid():  # it says that a boolean is no B-rep, which Python makes it
        assert engine == PYTHON and "2 BOOLEAN_RESULT" in fallbacks[0]
    else:
        assert engine == (NATIVE if target == "step" else NATIVE_IFC) and fallbacks == []
        assert not [w for w in warnings if "left out" in w]
    assert not [found for found in findings if found[0] == "omitted"]


def test_converting_a_file_with_curves_beside_a_solid(tmp_path, convert, warnings):
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp", CURVES))
    assert (engine, fallbacks) == (NATIVE, []) and text.count("MANIFOLD_SOLID_BREP(") == 1
    assert findings == {("omitted", "GEOMETRIC_CURVE_SET"): 1}
    assert len(warnings) == 1 and "1 GEOMETRIC_CURVE_SET" in warnings[0]


def test_converting_an_open_shell(tmp_path, convert, warnings):
    """A build that counts the surfaces it writes keeps it one itself."""
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp", open_=True))
    if engine == NATIVE:
        assert fallbacks == []
    else:
        assert engine == PYTHON and "1 of 1 surface models" in fallbacks[0]
    assert not findings and "MANIFOLD_SOLID_BREP(" not in text and "OPEN_SHELL(" in text


@pytest.mark.parametrize("target", ["step", "ifc"])
def test_converting_a_file_that_places_its_solid_twice(tmp_path, convert, warnings, target):
    """The Python STEP writer has both. No IFC route has the second one, and the result says so."""
    text = box_file(tmp_path / "a.stp").read_text()
    shape = re.search(r"#(\d+)=ADVANCED_BREP_SHAPE_REPRESENTATION\('[^']*',\(#(\d+),", text)
    mapped = (
        f"#9200=REPRESENTATION_MAP(#{shape[2]},#{shape[1]});\n#9201=MAPPED_ITEM('',#9200,#9004);\n"
        "#9202=SHAPE_REPRESENTATION('',(#9004,#9201),#9);\n"
    )
    engine, fallbacks, text, findings = convert(box_file(tmp_path / "a.stp", mapped), target)
    if target == "step":
        assert engine == PYTHON and len(fallbacks) == 1 and "1 MAPPED_ITEM" in fallbacks[0]
        assert findings == {} and text.count("MANIFOLD_SOLID_BREP(") == 1
        return
    assert engine == NATIVE_IFC and fallbacks == []
    assert findings == {("omitted", "MAPPED_ITEM"): 1}
    assert len(warnings) == 1 and "1 MAPPED_ITEM" in warnings[0]


def test_converting_with_a_kind_nobody_knows(tmp_path, convert, monkeypatch):
    """By what a build says that counts a kind this code has never heard of."""
    import adacpp

    write = adacpp.cad.stream_step_to_step
    source = box_file(tmp_path / "a.stp")
    monkeypatch.setattr(
        adacpp.cad,
        "stream_step_to_step",
        lambda *a, **k: {**write(*a, **k), "not_kept": {"A_KIND_NOBODY_KNOWS": 1}},
    )
    engine, fallbacks, _, _ = convert(source)
    assert engine == PYTHON and "1 A_KIND_NOBODY_KNOWS" in fallbacks[0]


@pytest.fixture
def record_of(convert, monkeypatch):
    """The engine record of a conversion."""
    from ada.comms.rest.converters import engine_record

    def run(source, target):
        logs = []
        parse = engine_record.parse
        monkeypatch.setattr(engine_record, "parse", lambda log: logs.append(log) or parse(log))
        convert(source, target)
        monkeypatch.setattr(engine_record, "parse", parse)
        return parse(logs[0])

    return run


@pytest.mark.parametrize("target", ["step", "ifc"])
def test_the_record_of_a_kept_result_counts_the_missing_bodies(tmp_path, record_of, target):
    """Curves and a property are missing too, and are no bodies."""
    more = UNREAD["RIGHT_ANGULAR_WEDGE"] + CURVES.replace("#9100", "#9105")
    more += "#9106=PROPERTY_DEFINITION('a','',#1);\n#9107=MAPPED_ITEM('',#9108,#9004);\n"
    record = record_of(box_file(tmp_path / "a.stp", more), target)
    mapped = {} if target == "step" and reads_every_solid() else {"MAPPED_ITEM": 1}  # it places no solid here
    assert record == {
        "engine": NATIVE if target == "step" else NATIVE_IFC,
        "fallbacks": [],
        "skipped": 1 + len(mapped),
        "total": 2 + len(mapped),
        "reasons": {**mapped, "RIGHT_ANGULAR_WEDGE": 1},
    }


@pytest.mark.parametrize("more", ["", CURVES], ids=["complete", "without-its-curves"])
@pytest.mark.parametrize("target", ["step", "ifc"])
def test_the_record_of_a_file_with_all_its_bodies(tmp_path, record_of, target, more):
    record = record_of(box_file(tmp_path / "a.stp", more), target)
    assert record == {"engine": NATIVE if target == "step" else NATIVE_IFC, "fallbacks": []}


def test_a_later_build_tells_which_mapped_items_are_solids(tmp_path):
    stats = {**NEW, "not_kept": {"MAPPED_ITEM": 3}}
    assert _not_kept.as_skipped(stats, tmp_path / "a.stp", BOX) == {}
    stats["drop_reasons"] = {"not-read:MAPPED_ITEM": 1}
    assert _not_kept.as_skipped(stats, tmp_path / "a.stp", BOX)["reasons"] == {"MAPPED_ITEM": 1}


# --------------------------------------------------------------------------- the other native routes


def test_ifc_to_step_says_what_it_lacks_only_of_a_file_it_keeps(monkeypatch, tmp_path, warnings):
    stats = {**OK, "products_skipped": 0, "not_kept": {"IFCSTYLEDITEM": 1}, "shell_notes": {}}
    cad = types.SimpleNamespace(stream_ifc_to_step=lambda *a, **k: dict(stats))
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))
    monkeypatch.setattr("ada.cadit.step.native_ifc_to_step.native_ifc_to_step_fault", lambda: None)
    source, out = tmp_path / "a.ifc", tmp_path / "out"
    source.write_text("ISO-10303-21;")
    out.write_text("#1=GEOMETRIC_SET('',(#2));")
    with pytest.raises(RuntimeError, match="wrote no solid"):
        native_ifc_to_step(source, out, 1.0, 20.0)
    assert not warnings
    out.write_text("#1=MANIFOLD_SOLID_BREP('',#2);")
    assert native_ifc_to_step(source, out, 1.0, 20.0)["solids_out"] == 1
    assert len(warnings) == 1 and "1 IFCSTYLEDITEM" in warnings[0]

    stats["shell_notes"] = {"shell:open": 1}
    with pytest.raises(RuntimeError, match="open surfaces"):
        native_ifc_to_step(source, out, 1.0, 20.0)
    assert len(warnings) == 1


def _upright_plates():
    """Two squares side by side, and a third that stands on the edge between them: three faces at one edge."""
    from ada.geom.curves import PolyLoop
    from ada.geom.direction import Direction
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.points import Point
    from ada.geom.surfaces import FaceBound, FaceSurface, Plane

    def face(corners, axis, ref):
        at = Axis2Placement3D(Point(*corners[0]), axis=Direction(*axis), ref_direction=Direction(*ref))
        loop = PolyLoop([Point(*map(float, c)) for c in corners])
        return FaceSurface(bounds=[FaceBound(loop, True)], face_surface=Plane(at), same_sense=True)

    return [
        face([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], (0, 0, 1), (1, 0, 0)),
        face([(1, 0, 0), (2, 0, 0), (2, 1, 0), (1, 1, 0)], (0, 0, 1), (1, 0, 0)),
        face([(1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1)], (1, 0, 0), (0, 1, 0)),
    ]


@pytest.mark.parametrize("three_at_an_edge", [False, True])
def test_a_model_with_an_open_surface_is_not_written_as_a_solid(tmp_path, monkeypatch, three_at_an_edge):
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.ngeom import export
    from ada.geom import Geometry
    from ada.geom.surfaces import OpenShell

    if "shell_notes" not in (getattr(adacpp.cad, "stream_ngeom_to_step", None).__doc__ or ""):
        pytest.skip("this adacpp says nothing of shells")
    # What the build makes of solids is asked elsewhere, and may be a reason of its own
    monkeypatch.setattr("ada.cadit.step._native_audit.native_ngeom_to_step_fault", lambda: None)
    shell = OpenShell(cfs_faces=_upright_plates()) if three_at_an_edge else box_faces(True)
    part = ada.Part("p") / ada.Shape("s", Geometry("s", shell))
    with pytest.raises(export.NativeExportUnsupported, match="open surfaces of p as closed solids"):
        part.to_stp(tmp_path / "native.stp", writer="native")
    assert not list(tmp_path.iterdir())
    part.to_stp(tmp_path / "stream.stp", writer="stream")
    assert "OPEN_SHELL(" in (tmp_path / "stream.stp").read_text()


@pytest.mark.parametrize("three_at_an_edge", [False, True])
def test_converting_an_open_surface_from_ifc_keeps_it_open(tmp_path, capsys, three_at_an_edge):
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.step._native_audit import native_ifc_to_step_fault
    from ada.comms.rest.converters import engine_record, step_stream
    from ada.geom import Geometry
    from ada.geom.surfaces import OpenShell, ShellBasedSurfaceModel

    if "shell_notes" not in (getattr(adacpp.cad, "stream_ifc_to_step", None).__doc__ or ""):
        pytest.skip("this adacpp says nothing of shells")
    if native_ifc_to_step_fault():
        pytest.skip("this adacpp's IFC to STEP writer is not used")
    shell = OpenShell(cfs_faces=_upright_plates()) if three_at_an_edge else box_faces(True)
    shape = ada.Shape("s", Geometry("s", ShellBasedSurfaceModel([shell])))
    source = tmp_path / "a.ifc"
    (ada.Assembly("a") / (ada.Part("p") / shape)).to_ifc(source)
    text = source.read_text()  # the IFC writer states any shell as a closed one of a solid
    text, shells = re.subn("IfcClosedShell(?=\\()", "IfcOpenShell", text, flags=re.I)
    text, models = re.subn(r"IfcAdvancedBrep\((#\d+)\)", r"IfcShellBasedSurfaceModel((\1))", text, flags=re.I)
    assert (shells, models) == (1, 1)
    source.write_text(text.replace("'AdvancedBrep'", "'SurfaceModel'"))
    out = step_stream._via_ifc_to_step(source, lambda *a, **k: None)
    try:
        text = out.read_text()
    finally:
        out.unlink()
    record = engine_record.parse(capsys.readouterr().err)
    assert "open surfaces" in record["fallbacks"][0]["reason"]
    assert "OPEN_SHELL" in text and "MANIFOLD_SOLID_BREP" not in text


def test_step_to_step_keeps_the_native_result_for_curves(monkeypatch, tmp_path, warnings):
    stats = {**NEW, "not_kept": {"GEOMETRIC_CURVE_SET": 1}}
    cad = types.SimpleNamespace(stream_step_to_step=lambda *a, **k: dict(stats))
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))
    monkeypatch.setattr("ada.cadit.step.native_step_to_step.native_step_to_step_fault", lambda: None)
    (tmp_path / "out").write_text("ISO-10303-21;")
    assert native_step_to_step(tmp_path / "a.stp", tmp_path / "out", 1.0, 20.0, num_threads=1)["solids_out"] == 1
    assert len(warnings) == 1
