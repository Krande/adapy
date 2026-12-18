import pytest

import ada.cad as cad
from ada.cad.registry import CadBackendName


class _Fake:
    built = 0

    def __init__(self):
        type(self).built += 1

    def is_handle(self, obj):
        return obj == "body"


@pytest.fixture
def fake_backends(monkeypatch):
    cad.reset_active_backend()
    _Fake.built = 0
    monkeypatch.setattr("ada.cad.registry.backend_available", lambda name: name is CadBackendName.OCC)
    monkeypatch.setattr(cad, "select_backend", lambda prefer=None: _Fake())
    yield
    cad.reset_active_backend()


def test_backend_for_body_builds_each_backend_once(fake_backends):
    for _ in range(3):
        assert cad.backend_for_body("body") is not None
        assert cad.backend_for_body("other") is None
    assert _Fake.built == 1
    cad.reset_active_backend()
    cad.backend_for_body("body")
    assert _Fake.built == 2


def test_backend_for_body_propagates_construction_errors(fake_backends, monkeypatch):
    def boom(prefer=None):
        raise RuntimeError("broken backend")

    monkeypatch.setattr(cad, "select_backend", boom)
    with pytest.raises(RuntimeError, match="broken backend"):
        cad.backend_for_body("body")


def test_backend_for_body_skips_unavailable_backends(monkeypatch):
    cad.reset_active_backend()
    monkeypatch.setattr("ada.cad.registry.backend_available", lambda name: False)
    assert cad.backend_for_body("body") is None
