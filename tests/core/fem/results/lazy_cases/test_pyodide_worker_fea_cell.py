"""The browser worker's FEA bake cell, run as the worker runs it.

``runFeaBakeStream`` in ``src/frontend/src/utils/pyodide/pyodide_worker.js`` hands its Python cell
a set of globals, some of them absent: no staged source on the streamed path, no source key, no
manifest or case for a base bake. Pyodide turns a JS ``undefined`` into ``None`` but a JS ``null``
into ``pyodide.ffi.jsnull``; a cell that tests ``is None`` then takes a streamed bake for a staged one
and opens the file ``'jsnull'``. This runs the cell text extracted from the worker source under
CPython, with a stand-in ``pyodide.ffi`` and a ``JsNull`` for every absent value, so the cell must
map them to ``None`` itself. (The real-Pyodide leg is
``scripts/testing/pyodide-test/test_pyodide_sin_lazy_bake.js`` in the wasm-parity job.)
"""

from __future__ import annotations

import json
import pathlib
import re
import sys
import types

import pytest

WORKER = (
    pathlib.Path(__file__).resolve().parents[5] / "src" / "frontend" / "src" / "utils" / "pyodide" / "pyodide_worker.js"
)
_HEAD = "runPythonAsync(`${PROGRESS_KW_PY}\nimport ada.cadit.wasm_convert as _wc\nfrom pyodide.ffi import to_js\n"

# The worker is the frontend's: a checkout has it, an installed package's test files do not.
pytestmark = pytest.mark.skipif(not WORKER.exists(), reason="the frontend's Pyodide worker is not in this tree")


def _cell() -> str:
    src = WORKER.read_text(encoding="utf-8").replace("\r\n", "\n")
    kw = src.split("const PROGRESS_KW_PY = `", 1)[1].split("`;", 1)[0]
    start = src.index(_HEAD) + len("runPythonAsync(`${PROGRESS_KW_PY}")
    return kw + src[start : src.index("`);", start)]


class JsNull:
    """What a JS ``null`` arrives as in Pyodide (``pyodide.ffi.jsnull``): not ``None``, falsy."""

    def __bool__(self) -> bool:
        return False


def _staged(data: bytes):
    """The worker's range read (viaMemfs): the bytes written to the MEMFS path the cell names."""

    def fetch(offset: int, length: int, path: str) -> int:
        chunk = data[offset : offset + length]
        pathlib.Path(path).write_bytes(chunk)
        return len(chunk)

    return fetch


@pytest.fixture
def fake_pyodide(monkeypatch):
    ffi = types.ModuleType("pyodide.ffi")
    ffi.to_js = lambda data: data
    pkg = types.ModuleType("pyodide")
    pkg.ffi = ffi
    monkeypatch.setitem(sys.modules, "pyodide", pkg)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)


def _run(cell: str, **globals_) -> dict:
    g = dict(globals_)
    exec(compile(cell, "pyodide_worker.js:runFeaBakeStream", "exec"), g)  # noqa: S102 - the worker's own cell
    return json.loads(g["_wcs_out"])


def test_the_cell_bakes_streamed_when_its_absent_values_arrive_as_jsnull(fake_pyodide, synthetic_deck, tmp_path):
    data = synthetic_deck.deck.path.read_bytes()
    shipped: list[str] = []
    # MEMFS's /tmp is the test's own directory here.
    cell = _cell().replace('"/tmp/_wcs_range"', repr((tmp_path / "range").as_posix()))
    assert tmp_path.as_posix() in cell
    out = _run(
        cell,
        _wcs_fetch=_staged(data),
        _wcs_size=len(data),
        _wcs_upload=lambda name, payload: shipped.append(str(name)) or True,
        _wcs_ext="sin",
        _wcs_progress=lambda stage, fraction: None,
        _wcs_fmt="fea",
        _wcs_src=JsNull(),
        _wcs_src_key=JsNull(),
        _wcs_manifest=JsNull(),
        _wcs_case=JsNull(),
    )
    assert out["count"] == len(shipped)
    assert shipped[-2:] == ["fea.manifest.json", "fea.stamp.json"]


def test_the_cell_bakes_a_staged_source_when_one_is_given(fake_pyodide, synthetic_deck):
    shipped: list[str] = []
    out = _run(
        _cell(),
        _wcs_upload=lambda name, payload: shipped.append(str(name)) or True,
        _wcs_ext="sin",
        _wcs_progress=lambda stage, fraction: None,
        _wcs_fmt="fea",
        _wcs_src=str(synthetic_deck.deck.path),
        _wcs_src_key=None,
        _wcs_manifest=None,
        _wcs_case=None,
    )
    assert out["count"] == len(shipped) and "fea.mesh.glb" in shipped


def test_the_worker_hands_python_no_js_null():
    """Every nullable global goes through pyOpt (undefined, i.e. None), never ``|| null``."""
    src = WORKER.read_text(encoding="utf-8")
    sets = re.findall(r"pyodide\.globals\.set\(\"[^\"]+\",\s*([^;]*)\);", src)
    assert sets
    assert not [s for s in sets if re.search(r"\bnull\b", s)], "a JS null reaches Python as jsnull, not None"
