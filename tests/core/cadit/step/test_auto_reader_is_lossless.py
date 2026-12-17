"""``iter_from_step(reader="auto")`` is lossless: an unsupported solid raises, never silently vanishes."""

import pytest

import ada
from ada import Beam, Plate, Section
from ada.cadit.step.read.stream_reader import StepStreamUnsupported
from ada.cadit.step.write import _solid_source


@pytest.fixture
def python_only(monkeypatch):
    monkeypatch.setattr(_solid_source, "native_available", lambda: False)


def _step_with_unsupported_solid(tmp_path):
    tub = Beam("tub", (0, 0, 0), (0, 0, 3), Section("tub", from_str="TUB300x20"))
    pl = Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
    out = tmp_path / "m.stp"
    (ada.Assembly("m") / (ada.Part("pp") / [tub, pl])).to_stp(out, writer="stream")
    text = out.read_text()
    assert "CYLINDRICAL_SURFACE(" in text
    # Only the tubular beam carries cylinders: its solid becomes one the reader cannot build.
    out.write_text(text.replace("CYLINDRICAL_SURFACE(", "UNSUPPORTED_TEST_SURFACE("))
    return out


def test_auto_raises_on_an_unsupported_solid(tmp_path, python_only):
    src = _step_with_unsupported_solid(tmp_path)
    with pytest.raises(StepStreamUnsupported):
        list(ada.iter_from_step(src))


def test_tolerant_reader_still_skips_it_explicitly(tmp_path, python_only):
    src = _step_with_unsupported_solid(tmp_path)
    geoms = list(ada.iter_from_step(src, reader="tolerant"))
    assert [g.id for g in geoms] == ["pl"]


def test_auto_reads_a_supported_file_completely(tmp_path, python_only):
    out = tmp_path / "ok.stp"
    pl = Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
    (ada.Assembly("m") / (ada.Part("pp") / [pl])).to_stp(out, writer="stream")
    assert [g.id for g in ada.iter_from_step(out)] == ["pl"]
