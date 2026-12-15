"""native_step_to_glb reports how many solids it did not write, instead of a hard-coded 0, and
reports through the logger rather than print()."""

from __future__ import annotations

import pytest

from ada.cadit.step import native_step_to_glb as mod

pytestmark = pytest.mark.skipif(not mod.native_adacpp_available(), reason="adacpp without native STEP->GLB")

STEP = "step_files/as1-oc-214.stp"


def test_a_clean_conversion_counts_every_solid(example_files, tmp_path, capsys):
    stats = mod.native_step_to_glb(example_files / STEP, tmp_path / "out.glb")
    assert stats["total"] == stats["solids"] > 0
    assert stats["skipped"] == 0
    assert capsys.readouterr().out == ""  # library code logs, it does not print


def test_a_solid_the_binding_did_not_write_is_reported(example_files, tmp_path, monkeypatch):
    import adacpp

    real = adacpp.cad.stream_step_to_glb
    monkeypatch.setattr(adacpp.cad, "stream_step_to_glb", lambda *a, **k: real(*a, **k) - 1)
    warned = []
    monkeypatch.setattr(mod.logger, "warning", lambda msg, *a: warned.append(msg % a))
    stats = mod.native_step_to_glb(example_files / STEP, tmp_path / "out.glb")
    assert stats["skipped"] == 1 and stats["total"] == stats["solids"] + 1
    assert any("1 of" in w and "were not written" in w for w in warned)


def test_counting_can_be_skipped(example_files, tmp_path):
    stats = mod.native_step_to_glb(example_files / STEP, tmp_path / "out.glb", count_skipped=False)
    assert stats["solids"] > 0 and stats["total"] is None and stats["skipped"] is None
