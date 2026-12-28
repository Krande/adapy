"""The native STEP writers raise on incomplete output so callers fall back to the complete path."""

import sys
import types

import pytest

from ada.cadit.step.native_ifc_to_step import native_ifc_to_step
from ada.cadit.step.native_step_to_ifc import native_step_to_ifc
from ada.cadit.step.native_step_to_step import native_step_to_step
from ada.config import logger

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
    monkeypatch.setattr(py_step, "stream_step_to_step", lambda *a, **k: calls.append("step") or {"solids": 3})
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
