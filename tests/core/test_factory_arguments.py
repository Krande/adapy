"""Factory arguments are checked and applied where the factory is called."""

from __future__ import annotations

import pytest

import ada
from ada.cad import CadConfig


def test_iter_from_step_rejects_an_unknown_reader_at_the_call(tmp_path):
    # Not iterated: the error must not wait for the first next().
    with pytest.raises(ValueError, match="unknown reader"):
        ada.iter_from_step(tmp_path / "missing.stp", reader="bogus")


def test_iter_from_step_native_without_adacpp_fails_at_the_call(tmp_path, monkeypatch):
    from ada.cadit.step.read import native_reader

    monkeypatch.setattr(native_reader, "native_adacpp_step_available", lambda: False)
    with pytest.raises(RuntimeError, match="reader='native'"):
        ada.iter_from_step(tmp_path / "missing.stp", reader="native")


def test_from_dexpi_attaches_cad_config(monkeypatch, tmp_path):
    from ada.api.systems.model import SystemModel

    class _Model:
        def to_assembly(self, spec):
            return ada.Assembly("plant")

    monkeypatch.setattr(SystemModel, "from_dexpi", classmethod(lambda cls, path, **kw: _Model()))
    config = CadConfig.default()
    assert ada.from_dexpi(tmp_path / "unit.xml", cad_config=config).cad_config is config
