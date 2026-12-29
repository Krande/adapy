"""The native STEP writers raise on incomplete output so callers fall back to the complete path."""

import logging
import re
import sys
import types

import pytest

import ada
from ada.cadit.step.native_ifc_to_step import native_ifc_to_step
from ada.cadit.step.native_step_to_ifc import native_step_to_ifc
from ada.cadit.step.native_step_to_step import native_step_to_step
from ada.config import logger
from ada.fem.formats import conversion_report

OK = {"solids_in": 3, "solids_out": 3, "faces_in": 30, "faces_out": 30, "faces_dropped": 0, "drop_reasons": {}}


def _stub_adacpp(monkeypatch, stats):
    cad = types.SimpleNamespace(
        stream_step_to_ifc=lambda *a, **k: dict(stats),
        stream_step_to_step=lambda *a, **k: dict(stats),
        stream_ifc_to_step=lambda *a, **k: dict(stats),
    )
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))
    # These tests are on what is made of the stats of one file, by a build found to write good ones.
    monkeypatch.setattr("ada.cadit.step.native_step_to_step.native_step_to_step_fault", lambda: None)
    monkeypatch.setattr("ada.cadit.step.native_ifc_to_step.native_ifc_to_step_fault", lambda: None)


WRITERS = [native_step_to_ifc, native_step_to_step]


@pytest.mark.parametrize("writer", WRITERS)
def test_complete_output_is_returned(monkeypatch, tmp_path, writer):
    _stub_adacpp(monkeypatch, OK)
    (tmp_path / "out").write_text("ISO-10303-21;")
    assert writer(tmp_path / "a.step", tmp_path / "out", num_threads=1)["solids_out"] == 3


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize(
    "patch",
    [
        {"faces_dropped": 2},
        {"drop_reasons": {"unsupported surface": 1}},
        {"solids_out": 2},
    ],
)
def test_incomplete_output_raises(monkeypatch, tmp_path, writer, patch):
    _stub_adacpp(monkeypatch, {**OK, **patch})
    (tmp_path / "out").write_text("ISO-10303-21;")
    with pytest.raises(RuntimeError, match="incomplete"):
        writer(tmp_path / "a.step", tmp_path / "out", num_threads=1)


@pytest.mark.parametrize("writer", WRITERS)
def test_no_solids_still_raises(monkeypatch, tmp_path, writer):
    _stub_adacpp(monkeypatch, {**OK, "solids_out": 0})
    with pytest.raises(RuntimeError, match="no solids"):
        writer(tmp_path / "a.step", tmp_path / "out", num_threads=1)


def test_converters_fall_back_to_python_writer_on_incomplete_native(monkeypatch, tmp_path):
    from ada.cadit.step.write import stream_step_to_ifc as py_ifc
    from ada.cadit.step.write import stream_step_to_step as py_step
    from ada.comms.rest.converters import step_stream

    _stub_adacpp(monkeypatch, {**OK, "solids_out": 1})
    monkeypatch.setattr("ada.cadit.step.native_step_to_ifc.native_ifc_available", lambda: True)
    monkeypatch.setattr("ada.cadit.step.native_step_to_step.native_step_to_step_available", lambda: True)
    calls = []
    monkeypatch.setattr(py_ifc, "stream_step_to_ifc", lambda *a, **k: calls.append("ifc") or {"solids": 3})
    monkeypatch.setattr(py_step, "stream_step_to_step", lambda *a, **k: calls.append("step") or {"emitted": 3})
    src = tmp_path / "a.step"
    src.write_text("")

    step_stream._via_step_stream_to_ifc(src, lambda *a, **k: None)
    step_stream._via_step_stream_to_step(src, lambda *a, **k: None)
    assert calls == ["ifc", "step"]


IFC_OK = {**OK, "products_total": 3, "products_skipped": 0}


@pytest.mark.parametrize("not_brep", [{"EXTRUDED_AREA_SOLID": 1}, {"REVOLVED_AREA_SOLID": 2, "CSG_SOLID": 1}, 1])
def test_solids_that_are_no_brep_are_refused(monkeypatch, tmp_path, not_brep):
    """Complete by every other count, and with a B-rep beside them; adacpp counts them by entity type."""
    _stub_adacpp(monkeypatch, {**IFC_OK, "not_brep": not_brep})
    (tmp_path / "a.ifc").write_text("ISO-10303-21;")
    (tmp_path / "out").write_text("#1=MANIFOLD_SOLID_BREP('',#2);")
    with pytest.raises(RuntimeError, match="no B-rep"):
        native_ifc_to_step(tmp_path / "a.ifc", tmp_path / "out", 1.0, 20.0)
    with pytest.raises(RuntimeError, match="no B-rep"):
        native_step_to_step(tmp_path / "a.step", tmp_path / "out", 1.0, 20.0, num_threads=1)


@pytest.mark.parametrize("not_brep", [{}, {"EXTRUDED_AREA_SOLID": 0}, 0, None])
def test_no_such_solids_are_no_reason(monkeypatch, tmp_path, not_brep):
    _stub_adacpp(monkeypatch, {**IFC_OK, "not_brep": not_brep})
    (tmp_path / "a.ifc").write_text("ISO-10303-21;")
    (tmp_path / "out").write_text("#1=MANIFOLD_SOLID_BREP('',#2);")
    assert native_ifc_to_step(tmp_path / "a.ifc", tmp_path / "out", 1.0, 20.0)["solids_out"] == 3


def test_ifc_to_step_returns_complete_output(monkeypatch, tmp_path):
    _stub_adacpp(monkeypatch, IFC_OK)
    (tmp_path / "a.ifc").write_text("ISO-10303-21;")
    (tmp_path / "out").write_text("#1=MANIFOLD_SOLID_BREP('',#2);")
    assert native_ifc_to_step(tmp_path / "a.ifc", tmp_path / "out", 1.0, 20.0)["solids_out"] == 3


@pytest.mark.parametrize(
    ("source", "written", "why"),
    [
        ("", "#1=GEOMETRIC_SET('',(#2));", "wrote no solid"),
        ("#9=IFCCOLOURRGB($,1.,0.,0.);", "#1=MANIFOLD_SOLID_BREP('',#2);", "lost the colours"),
    ],
)
def test_ifc_to_step_raises_on_what_the_counts_do_not_tell(monkeypatch, tmp_path, source, written, why):
    _stub_adacpp(monkeypatch, IFC_OK)
    (tmp_path / "a.ifc").write_text(source)
    (tmp_path / "out").write_text(written)
    with pytest.raises(RuntimeError, match=why):
        native_ifc_to_step(tmp_path / "a.ifc", tmp_path / "out", 1.0, 20.0)


@pytest.mark.parametrize(
    "patch",
    [
        {"faces_dropped": 2},
        {"drop_reasons": {"unsupported surface": 1}},
        {"products_skipped": 1},
        # Solids that were read and not written, with nothing else said about them.
        {"solids_out": 2},
    ],
)
def test_ifc_to_step_raises_on_incomplete_output(monkeypatch, tmp_path, patch):
    _stub_adacpp(monkeypatch, {**IFC_OK, **patch})
    with pytest.raises(RuntimeError, match="incomplete"):
        native_ifc_to_step(tmp_path / "a.ifc", tmp_path / "out", 1.0, 20.0)


def test_ifc_to_step_falls_back_when_solids_are_missing(monkeypatch, tmp_path, capsys, caplog):
    """The converter then writes every solid with the B-rep writer, and the log and the engine record say so."""
    from ada.comms.rest.converters import engine_record, step_stream

    _stub_adacpp(monkeypatch, {**IFC_OK, "solids_in": 5, "solids_out": 2})
    monkeypatch.setattr(step_stream, "_via_ada_to_step", lambda src, ext, progress: tmp_path / "complete.step")
    monkeypatch.setattr("ada.cad.registry.stream_tess_defaults", lambda: (1.0, 20.0))
    monkeypatch.setattr(logger, "propagate", True)  # caplog listens on the root logger
    with caplog.at_level("WARNING", logger=logger.name):
        assert step_stream._via_ifc_to_step(tmp_path / "a.ifc", lambda *a: None) == tmp_path / "complete.step"

    assert "solids_in=5, solids_out=2" in caplog.text
    record = engine_record.parse(capsys.readouterr().err)
    assert record["engine"] == "occ STEP writer"
    assert record["fallbacks"][0]["from"] == "adacpp:native IFC->STEP"
    assert "solids_out=2" in record["fallbacks"][0]["reason"]


# --------------------------------------------------------------------------- faces without area

#: adacpp's name for a face without a surface whose boundary spans no area, which its STEP reader passes over.
NO_AREA = "face:degenerate-skipped(read)"


@pytest.fixture
def warnings():
    """WARNING messages of adapy's logger (it does not propagate, so caplog cannot see them)."""
    messages: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record):
            if record.levelno >= logging.WARNING:
                messages.append(record.getMessage())

    handler = _Collect()
    logger.addHandler(handler)
    try:
        yield messages
    finally:
        logger.removeHandler(handler)


def _left_out(messages):
    return [m for m in messages if m.startswith("native STEP->") and "left out" in m]


@pytest.mark.parametrize("writer", WRITERS)
def test_faces_without_area_are_reported_and_the_output_is_kept(monkeypatch, tmp_path, writer, warnings):
    _stub_adacpp(monkeypatch, {**OK, "drop_reasons": {NO_AREA: 4}})
    (tmp_path / "out").write_text("ISO-10303-21;")
    with conversion_report.collect() as report:
        assert writer(tmp_path / "a.step", tmp_path / "out", num_threads=1)["solids_out"] == 3

    (message,) = _left_out(warnings)
    assert "4 face(s)" in message and "a.step" in message
    (finding,) = report.of_kind("omitted")
    assert (finding.keyword, finding.count) == ("STEP face", 4)


@pytest.mark.parametrize("writer", WRITERS)
@pytest.mark.parametrize(
    ("patch", "why"),
    [
        ({"drop_reasons": {NO_AREA: 1, "surface:null": 1}}, "incomplete"),
        ({"drop_reasons": {NO_AREA: 1, "unsupported surface": 0}}, "incomplete"),
        ({"faces_dropped": 1}, "incomplete"),
        ({"faces_dropped": None}, "incomplete"),
        ({"solids_out": 2}, "incomplete"),
        ({"solids_in": None}, "incomplete"),
        # The name is matched whole
        ({"drop_reasons": {"face:degenerate-skipped": 1}}, "incomplete"),
        ({"drop_reasons": {NO_AREA + ":x": 1}}, "incomplete"),
        ({"not_brep": {"EXTRUDED_AREA_SOLID": 1}}, "no B-rep"),
    ],
)
def test_faces_without_area_excuse_nothing_else(monkeypatch, tmp_path, writer, patch, why, warnings):
    _stub_adacpp(monkeypatch, {**OK, "drop_reasons": {NO_AREA: 1}, **patch})
    (tmp_path / "out").write_text("ISO-10303-21;")
    with conversion_report.collect() as report, pytest.raises(RuntimeError, match=why):
        writer(tmp_path / "a.step", tmp_path / "out", num_threads=1)
    assert not _left_out(warnings) and not report.findings


@pytest.mark.parametrize(
    ("written", "kept"),
    [
        ("#1=ARBITRARY_CLOSED_PROFILE_DEF(.AREA.,'',#2);", False),
        ("#1=MANIFOLD_SOLID_BREP('',#2);", True),
    ],
)
def test_faces_without_area_are_reported_only_for_a_step_file_that_is_kept(
    monkeypatch, tmp_path, written, kept, warnings
):
    """A file refused for an entity only IFC has is thrown away: nothing is said of the faces it lacks."""
    stats = {**OK, "drop_reasons": {NO_AREA: 1}}
    _stub_adacpp(monkeypatch, stats)

    def _write(source, out, **kwargs):
        (tmp_path / "out").write_text(written)
        return dict(stats)

    monkeypatch.setattr(sys.modules["adacpp"].cad, "stream_step_to_step", _write)
    with conversion_report.collect() as report:
        if kept:
            assert native_step_to_step(tmp_path / "a.step", tmp_path / "out", num_threads=1)["solids_out"] == 3
        else:
            with pytest.raises(RuntimeError, match="ARBITRARY_CLOSED_PROFILE_DEF"):
                native_step_to_step(tmp_path / "a.step", tmp_path / "out", num_threads=1)
    assert len(report.findings) == len(_left_out(warnings)) == (1 if kept else 0)
    assert kept or not warnings  # the report logs its finding too


def test_ifc_to_step_does_not_excuse_faces_without_area(monkeypatch, tmp_path):
    """The reason is one of the STEP reader; from the IFC reader it would mean something else."""
    _stub_adacpp(monkeypatch, {**IFC_OK, "drop_reasons": {NO_AREA: 1}})
    (tmp_path / "a.ifc").write_text("ISO-10303-21;")
    (tmp_path / "out").write_text("#1=MANIFOLD_SOLID_BREP('',#2);")
    with pytest.raises(RuntimeError, match="incomplete"):
        native_ifc_to_step(tmp_path / "a.ifc", tmp_path / "out", 1.0, 20.0)


#: A face without a surface, bounded by one line there and back.
_FACE_WITHOUT_AREA = """\
#9001=CARTESIAN_POINT('',(0.,0.,0.));
#9002=CARTESIAN_POINT('',(1.,0.,0.));
#9003=VERTEX_POINT('',#9001);
#9004=VERTEX_POINT('',#9002);
#9005=DIRECTION('',(1.,0.,0.));
#9006=VECTOR('',#9005,1.);
#9007=LINE('',#9001,#9006);
#9008=EDGE_CURVE('',#9003,#9004,#9007,.T.);
#9009=EDGE_CURVE('',#9003,#9004,#9007,.T.);
#9010=ORIENTED_EDGE('',*,*,#9008,.T.);
#9011=ORIENTED_EDGE('',*,*,#9009,.F.);
#9012=EDGE_LOOP('',(#9010,#9011));
#9013=FACE_OUTER_BOUND('',#9012,.T.);
#9014=ADVANCED_FACE('',(#9013),$,.T.);
"""


def _box_with_a_face_without_area(path):
    """A STEP file of one box, 1 x 2 x 3, whose shell has a seventh face without area."""
    from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
    from ada.geom.sweep_brep import extrusion_to_shell

    box = ada.PrimExtrude("box", [(0, 0), (1, 0), (1, 2), (0, 2)], 3.0).solid_geom().geometry
    with open(path, "w") as fh, Ap242StreamWriter(fh) as writer:
        assert writer.add_solid_instances(extrusion_to_shell(box).outer, name="box", instances=[(None, None)]) == 1
    text = path.read_text()
    assert "#9001=" not in text
    text, shells = re.subn(r"(CLOSED_SHELL\('[^']*',\([^)]*)\)\)", r"\1,#9014))", text)
    head, end, tail = text.rpartition("ENDSEC;")
    path.write_text(head + _FACE_WITHOUT_AREA + end + tail)
    assert (shells, text.count("MANIFOLD_SOLID_BREP("), path.read_text().count("ADVANCED_FACE(")) == (1, 1, 7)
    return path


def _ifc_content(path):
    """The solids and faces of an IFC file, and the volume of each of its products."""
    import ifcopenshell
    import ifcopenshell.geom
    import numpy as np

    model = ifcopenshell.open(str(path))
    volumes = []
    for product in model.by_type("IfcBuildingElementProxy"):
        mesh = ifcopenshell.geom.create_shape(ifcopenshell.geom.settings(), product).geometry
        a, b, c = np.array(mesh.verts).reshape(-1, 3)[np.array(mesh.faces).reshape(-1, 3)].transpose(1, 0, 2)
        volumes.append(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0))
    return len(model.by_type("IfcAdvancedBrep")), len(model.by_type("IfcAdvancedFace")), volumes


def test_a_step_file_with_a_face_without_area_keeps_the_native_ifc(monkeypatch, tmp_path, capsys, warnings):
    """The per-solid Python writer leaves out the same face, so writing the file again with it recovers nothing."""
    pytest.importorskip("adacpp")
    from ada.cadit.step.native_step_to_ifc import native_ifc_available
    from ada.cadit.step.write import stream_step_to_ifc as python_writer
    from ada.comms.rest.converters import engine_record, step_stream

    if not native_ifc_available():
        pytest.skip("this adacpp has no STEP to IFC writer")
    # adacpp counts the faces its reader passed over only when it is asked for more than one thread
    monkeypatch.setenv("ADA_STEP_STREAM_WORKERS", "2")
    source = _box_with_a_face_without_area(tmp_path / "box.stp")

    python_writer.stream_step_to_ifc(source, tmp_path / "python.ifc")
    solids, faces, volumes = _ifc_content(tmp_path / "python.ifc")
    assert (solids, faces, volumes) == (1, 6, [pytest.approx(6.0)])

    def _not_wanted(*args, **kwargs):
        raise AssertionError("the file was written again by the Python writer")

    monkeypatch.setattr(python_writer, "stream_step_to_ifc", _not_wanted)
    with conversion_report.collect() as report:
        native = step_stream._via_step_stream_to_ifc(source, lambda *a: None)
    try:
        assert _ifc_content(native) == (solids, faces, [pytest.approx(v) for v in volumes])
    finally:
        native.unlink()

    record = engine_record.parse(capsys.readouterr().err)
    assert (record["engine"], record["fallbacks"]) == ("adacpp:native IFC writer", [])
    (message,) = _left_out(warnings)
    assert "1 face(s)" in message
    assert [(f.keyword, f.count) for f in report.of_kind("omitted")] == [("STEP face", 1)]


def test_a_step_file_with_a_face_without_area_keeps_the_native_step(monkeypatch, tmp_path, capsys, warnings):
    adacpp = pytest.importorskip("adacpp")
    from ada.cadit.step.write import stream_step_to_step as python_writer
    from ada.comms.rest.converters import engine_record, step_stream

    # adacpp counts the faces its reader passed over only when it is asked for more than one thread
    monkeypatch.setenv("ADA_STEP_STREAM_WORKERS", "2")
    source = _box_with_a_face_without_area(tmp_path / "box.stp")

    def _not_wanted(*args, **kwargs):
        raise AssertionError("the file was written again by the Python writer")

    monkeypatch.setattr(python_writer, "stream_step_to_step", _not_wanted)
    native = step_stream._via_step_stream_to_step(source, lambda *a: None)
    try:
        text, shapes = native.read_text(), adacpp.cad.read_step_shapes(native.read_bytes(), "M")
    finally:
        native.unlink()
    assert (text.count("MANIFOLD_SOLID_BREP("), text.count("ADVANCED_FACE(")) == (1, 6)
    assert [adacpp.cad.volume(s.shape) for s in shapes] == [pytest.approx(6.0)]

    record = engine_record.parse(capsys.readouterr().err)
    assert (record["engine"], record["fallbacks"]) == ("adacpp:native STEP writer", [])
    (message,) = warnings
    assert message.startswith("native STEP->STEP left out 1 face(s)")
