"""Guard: the in-browser (Pyodide) engine start-up path imports no heavy optional package.

Under Pyodide, module imports dominate an engine worker's cold start: pandas, trimesh and
ifcopenshell each cost seconds there. None of them is needed to import ada, select the CAD backend
or load the procedural compile entry point, so they stay function-level imports, imported by the
operations that use them. These tests run in a fresh interpreter, as a worker starts.
"""

from __future__ import annotations

import importlib.util
import os
import pathlib
import subprocess
import sys

import pytest

import ada

HEAVY = ("pandas", "trimesh", "ifcopenshell", "meshio", "scipy")


def _loaded_heavy(code: str) -> list[str]:
    # The subprocess does not inherit pytest's ``pythonpath=["src"]``: hand it the imported ada's tree.
    src_dir = str(pathlib.Path(ada.__file__).resolve().parent.parent)
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in [src_dir, os.environ.get("PYTHONPATH", "")] if p)}
    probe = f"; import sys; print('LOADED:' + ','.join(m for m in {HEAVY!r} if m in sys.modules))"
    out = subprocess.run([sys.executable, "-c", code + probe], capture_output=True, text=True, env=env)
    assert out.returncode == 0, out.stderr
    return [m for m in out.stdout.rsplit("LOADED:", 1)[1].strip().split(",") if m]


def test_engine_startup_imports_no_heavy_package():
    loaded = _loaded_heavy("import ada; import ada.cad; import ada.topo_model.wasm_compile")
    assert loaded == [], f"the engine start-up path imported {loaded}"


@pytest.mark.skipif(importlib.util.find_spec("adacpp") is None, reason="the native GLB writer needs adacpp")
def test_native_glb_export_imports_no_trimesh():
    code = (
        "import io, ada; import ada.cad; ada.cad.select_backend(prefer='adacpp'); "
        "from ada.visit import glb_export; "
        "a = ada.Assembly('a') / (ada.Part('p') / ada.Beam('bm1', (0, 0, 0), (2, 0, 0), 'IPE300')); "
        "a.to_gltf(io.BytesIO()); "
        "assert glb_export._LAST.writer == 'native', glb_export._LAST"
    )
    # trimesh is the scene writer's (the fallback's); the native record writer never needs it.
    assert _loaded_heavy(code) == []
