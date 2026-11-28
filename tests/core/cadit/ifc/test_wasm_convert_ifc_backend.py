"""The Pyodide converter's IFC legs go through the IFC backend: native where it covers the job.

IFC -> GLB is the one GLB export path (``ada.visit.glb_export.export_glb``), as on the worker and
for ``to_gltf`` of an IFC-read model: the IFC backend reads the file -- adacpp's native reader where
it covers it, with no ifcopenshell -- and the native record writer draws the model.
"""

from __future__ import annotations

import pytest

import ada
from ada.cadit import wasm_convert
from ada.cadit.ifc import backend as ib

_native_read = ib.NativeIfcBackend().available()


@pytest.fixture
def model(tmp_path):
    src = tmp_path / "m.ifc"
    beams = [ada.Beam(f"bm{i}", (i, 0, 0), (i, 0, 1), "IPE300") for i in range(2)]
    (ada.Assembly("a") / (ada.Part("p") / beams)).to_ifc(src)
    return src


@pytest.mark.skipif(not _native_read, reason="adacpp without the native IFC reader")
def test_ifc_to_glb_uses_the_native_backend(model, monkeypatch):
    from ada.visit.glb_export import last_report

    # The browser's selection: there is no ifcopenshell there, so the native reader reads. On
    # CPython the typed ifcopenshell reader is preferred where it is installed; the variable picks
    # native as the browser does.
    monkeypatch.setenv(ib.ENV_VAR, "native")

    def _not_used(*a, **k):
        raise AssertionError("an ifcopenshell IFC path ran although the native reader covers the file")

    monkeypatch.setattr(ib.IfcOpenShellBackend, "read", _not_used)
    monkeypatch.setattr(wasm_convert, "_ifc_to_glb", _not_used)
    glb = wasm_convert.run("ifc", "ifc", "glb", str(model))
    assert glb[:4] == b"glTF"
    assert last_report().writer == "native", last_report()
    stl = wasm_convert.run("ifc", "ifc", "stl", str(model))
    assert len(stl) > 0


@pytest.mark.skipif(not _native_read, reason="adacpp without the native IFC reader")
def test_ifc_to_glb_falls_back_when_native_fails(model, monkeypatch):
    monkeypatch.setenv(ib.ENV_VAR, "native")

    def _boom(self, *a, **k):
        raise RuntimeError("native failure")

    monkeypatch.setattr(ib.NativeIfcBackend, "read", _boom)
    assert wasm_convert.run("ifc", "ifc", "glb", str(model))[:4] == b"glTF"


def test_ifc_to_glb_falls_back_to_ifcopenshell_when_adapy_fails(model, monkeypatch):
    monkeypatch.setenv(ib.ENV_VAR, "ifcopenshell")  # no native tessellation

    def _boom(*a, **k):
        raise RuntimeError("adapy failure")

    monkeypatch.setattr(wasm_convert, "_read_source", _boom)
    assert wasm_convert.run("ifc", "ifc", "glb", str(model))[:4] == b"glTF"


def test_ifc_to_glb_with_ifcopenshell(model, monkeypatch):
    monkeypatch.setenv(ib.ENV_VAR, "ifcopenshell")
    assert wasm_convert.run("ifc", "ifc", "glb", str(model))[:4] == b"glTF"
