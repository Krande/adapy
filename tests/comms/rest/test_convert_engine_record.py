"""The conversion audit names the engine that made the output, not the one predicted.

The worker predicts the tessellator from the requested pipeline; the fallbacks happen in the
convert child and used to be only logged there. The child now reports them on its marker channel
(``converters.engine_record``) and the audit takes them over the prediction."""

from __future__ import annotations

import pathlib

import pytest

from ada.comms.rest.converters import engine_record
from ada.comms.rest.worker.audit import _attach_cpp_profiles


def test_parse_reads_the_last_engine_and_every_fallback(capsys):
    engine_record.fell_back("adacpp:native", "libtess2", RuntimeError("no entry point"))
    engine_record.ran("adacpp:libtess2", {"skipped": 2, "total": 9, "reasons": {"bspline": 2}})
    err = capsys.readouterr().err
    record = engine_record.parse(("other output\n" + err + "[CONVERTENGINE-JSON] {torn").encode())
    assert record == {
        "fallbacks": [{"from": "adacpp:native", "to": "libtess2", "reason": "RuntimeError: no entry point"}],
        "engine": "adacpp:libtess2",
        "skipped": 2,
        "total": 9,
        "reasons": {"bspline": 2},
    }
    assert engine_record.parse(b"nothing to see") is None


def test_the_audit_takes_the_engine_the_child_reports(capsys):
    engine_record.fell_back("adacpp:native", "libtess2", "unavailable")
    engine_record.ran("adacpp:libtess2", {"skipped": 1, "total": 4})
    meta = {"tessellator": "adacpp:native", "step_glb_pipeline": "adacpp-native"}
    _attach_cpp_profiles(meta, capsys.readouterr().err.encode())
    assert meta["tessellator"] == "adacpp:libtess2"
    assert meta["tessellator_requested"] == "adacpp:native"
    assert meta["engine_fallbacks"][0]["from"] == "adacpp:native"
    assert meta["solids_skipped"] == {"skipped": 1, "total": 4}


def test_a_run_as_predicted_changes_nothing_but_the_engine_field(capsys):
    engine_record.ran("adacpp:native", {"solids": 3, "total": 3, "skipped": 0})
    meta = {"tessellator": "adacpp:native"}
    _attach_cpp_profiles(meta, capsys.readouterr().err.encode())
    assert meta == {"tessellator": "adacpp:native", "engine": "adacpp:native"}


def test_the_step_glb_child_reports_a_native_failure_and_the_skips_it_kept(tmp_path, monkeypatch, capsys):
    """The real dispatch: native raises, the libtess2 stream run skips a solid (non-strict keeps it)."""
    from ada.cad.registry import tess_track_by_name
    from ada.cadit.step import native_step_to_glb as native_mod
    from ada.cadit.step import stream_to_glb as stream_mod
    from ada.comms.rest.converters import ada_export
    from ada.comms.rest.converters.pipelines import _pipeline_to_track_name

    if tess_track_by_name(_pipeline_to_track_name("libtess2") or "") is None:
        pytest.skip("no libtess2 track in this environment")

    def native_fails(*a, **k):
        raise RuntimeError("native reader gave up")

    def stream_skips(src, out, **k):
        pathlib.Path(out).write_bytes(b"glTF")
        return {"total": 5, "skipped": 1, "reasons": {"unsupported": 1}}

    monkeypatch.setattr(native_mod, "native_adacpp_available", lambda: True)
    monkeypatch.setattr(native_mod, "native_step_to_glb", native_fails)
    monkeypatch.setattr(stream_mod, "stream_step_to_glb", stream_skips)
    src = tmp_path / "m.step"
    src.write_text("ISO-10303-21;")
    out = ada_export._via_ada(src, ".step", "glb", lambda *a: None, step_glb_pipeline="adacpp-native")
    assert pathlib.Path(out).read_bytes() == b"glTF"

    record = engine_record.parse(capsys.readouterr().err)
    assert record["fallbacks"][0]["from"] == "adacpp:native"
    assert "native reader gave up" in record["fallbacks"][0]["reason"]
    assert record["engine"].startswith("adacpp:")
    assert record["skipped"] == 1 and record["total"] == 5
