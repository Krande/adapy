"""The native STEP writers raise on incomplete output so callers fall back to the complete path."""

import sys
import types

import pytest

from ada.cadit.step.native_step_to_ifc import native_step_to_ifc
from ada.cadit.step.native_step_to_step import native_step_to_step

OK = {"solids_in": 3, "solids_out": 3, "faces_in": 30, "faces_out": 30, "faces_dropped": 0, "drop_reasons": {}}


def _stub_adacpp(monkeypatch, stats):
    cad = types.SimpleNamespace(
        stream_step_to_ifc=lambda *a, **k: dict(stats),
        stream_step_to_step=lambda *a, **k: dict(stats),
    )
    monkeypatch.setitem(sys.modules, "adacpp", types.SimpleNamespace(cad=cad))


WRITERS = [native_step_to_ifc, native_step_to_step]


@pytest.mark.parametrize("writer", WRITERS)
def test_complete_output_is_returned(monkeypatch, tmp_path, writer):
    _stub_adacpp(monkeypatch, OK)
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
