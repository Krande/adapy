"""TessSettings: one resolved value for a tessellation run, never written to os.environ."""

import os
import threading

import pytest

from ada.cad.registry import CadConfig, TessellationPath, stream_tess_defaults
from ada.cad.tess_settings import TessSettings, tess_settings_scope


def test_environment_is_the_default(monkeypatch):
    monkeypatch.setenv("ADA_STREAM_TESS_PIPELINE", "cdt")
    monkeypatch.setenv("ADA_STREAM_TESS_DEFLECTION", "0.5")
    monkeypatch.setenv("ADA_STREAM_TESS_ADAPTIVE", "0")
    monkeypatch.delenv("ADA_STREAM_TESS_MODEL_SCALE", raising=False)
    s = TessSettings.current()
    assert (s.pipeline, s.deflection, s.adaptive, s.model_scale) == ("cdt", 0.5, False, None)


def test_an_occ_track_config_clears_the_ambient_stream_pipeline(monkeypatch):
    """A config selects its track completely: the OCC mesher must not inherit an ambient pipeline."""
    monkeypatch.setenv("ADA_STREAM_TESS_PIPELINE", "libtess2")
    monkeypatch.setattr(CadConfig, "validate", lambda self: None)  # OCC need not be installed here
    s = TessSettings.resolve(CadConfig(path=TessellationPath.OCC))
    assert s.pipeline is None and s.backend == "occ"


def test_scope_is_local_to_the_thread(monkeypatch):
    monkeypatch.delenv("ADA_STREAM_TESS_PIPELINE", raising=False)
    seen = {}

    def other_thread():
        seen["pipeline"] = TessSettings.current().pipeline

    with tess_settings_scope(TessSettings(pipeline="libtess2", angular_deg=33.0)):
        assert TessSettings.current().pipeline == "libtess2"
        assert stream_tess_defaults()[1] == 33.0  # the registry readers honour the scope
        t = threading.Thread(target=other_thread)
        t.start()
        t.join()
        assert "ADA_STREAM_TESS_PIPELINE" not in os.environ
    assert seen["pipeline"] is None
    assert TessSettings.current().pipeline is None


@pytest.mark.adacpp  # needs the adacpp kernel; deselected where it is absent
def test_stream_step_to_glb_leaves_the_environment_alone(example_files, tmp_path, monkeypatch):
    pytest.importorskip("adacpp")
    from ada.cadit.step.stream_to_glb import stream_step_to_glb

    monkeypatch.delenv("ADA_STREAM_TESS_PIPELINE", raising=False)
    monkeypatch.delenv("ADA_STREAM_TESS_MODEL_SCALE", raising=False)
    before = dict(os.environ)
    stream_step_to_glb(
        example_files / "step_files/flat_plate_abaqus_10x10_m.stp",
        tmp_path / "out.glb",
        cad_config=CadConfig(path=TessellationPath.ADACPP_LIBTESS2),
    )
    assert dict(os.environ) == before
