"""The browser worker's storage shims: a blob crosses between JS and Python through a file.

``runPluginJob`` (a plugin job, a browser asset build) and ``runCoreJob`` in
``src/frontend/src/utils/pyodide/pyodide_worker.js`` hand their Python cells a synchronous storage
facade over the API's blob GETs. Converting a blob as a typed array (``to_py`` / ``to_js``)
addresses the wasm heap with a signed 32-bit pointer: once a long session's heap passes 2 GiB it
throws ``RangeError: offset is out of bounds`` for a blob of any size. So the JS half writes the
blob to a MEMFS path the cell names (``stageBlob``) and reads back a file the cell wrote
(``takeBlob``). This runs the cells extracted from the worker source under CPython, with JS halves
that stage through the test's directory and a typed-array conversion that fails as it does past
2 GiB, so a cell that converts a blob fails here as it did in the browser.
"""

from __future__ import annotations

import pathlib
import sys
import types

import pytest

WORKER = (
    pathlib.Path(__file__).resolve().parents[3] / "src" / "frontend" / "src" / "utils" / "pyodide" / "pyodide_worker.js"
)

# The worker is the frontend's: a checkout has it, an installed package's test files do not.
pytestmark = pytest.mark.skipif(not WORKER.exists(), reason="the frontend's Pyodide worker is not in this tree")


def _cell(head: str) -> str:
    src = WORKER.read_text(encoding="utf-8").replace("\r\n", "\n")
    start = src.index(head) + len(head)
    return src[start : src.index("`);", start)]


class _HeapPast2GiB:
    """A JS typed array as Pyodide converts it once the heap passes 2 GiB."""

    def to_py(self):
        raise RuntimeError("RangeError: offset is out of bounds")


class _JsList:
    def __init__(self, items):
        self._items = list(items)

    def to_py(self):
        return list(self._items)


def _get_bytes(blobs: dict[str, bytes], fetched: list[str]):
    """The JS half of ``get_bytes``: stageBlob at the cell's path; a converted array without one."""

    def get(key, path=None):
        fetched.append(str(key))
        if str(key) not in blobs:
            raise RuntimeError(f"blob GET 404 Not Found for {key}")
        if path is None:
            return _HeapPast2GiB()
        pathlib.Path(str(path)).write_bytes(blobs[str(key)])
        return len(blobs[str(key)])

    return get


@pytest.fixture(autouse=True)
def fake_pyodide(monkeypatch):
    ffi = types.ModuleType("pyodide.ffi")
    ffi.to_js = lambda data: _HeapPast2GiB()
    pkg = types.ModuleType("pyodide")
    pkg.ffi = ffi
    monkeypatch.setitem(sys.modules, "pyodide", pkg)
    monkeypatch.setitem(sys.modules, "pyodide.ffi", ffi)


@pytest.fixture
def blobs() -> dict[str, bytes]:
    # Bigger than any one chunk a reader might use, and not valid UTF-8: bytes, not text.
    return {"assets/c/s/r/tree.json": b'{"tree": 1}', "assets/c/c/r/source.bin": bytes(range(256)) * 4096}


def test_plugin_job_facade_reads_and_writes_blobs_through_files(monkeypatch, tmp_path, blobs):
    stage = (tmp_path / "stage").as_posix()
    # MEMFS's /tmp is the test's own directory here.
    cell = _cell("const summaryJson = await pyodide.runPythonAsync(`").replace('"/tmp/_pj_blob"', repr(stage))

    seen: dict[str, object] = {}

    def run_job(options, *, storage, scope, on_progress, derived_prefix):
        seen["tree"] = storage.get_bytes("assets/c/s/r/tree.json")
        dest = tmp_path / "deep" / "dir" / "source.bin"
        storage.fetch_to_path("assets/c/c/r/source.bin", str(dest))
        seen["fetched"] = dest.read_bytes()
        storage.put_bytes(f"{derived_prefix}model.glb", b"\x00glb\xff" * 1000, content_encoding="gzip")
        out = tmp_path / "summary.json"
        out.write_bytes(b'{"ok": true}')
        seen["put_path"] = storage.put_path(f"{derived_prefix}summary.json", str(out))
        seen["keys"] = storage.list_keys("assets/")
        try:
            storage.get_bytes("assets/missing")
        except Exception as exc:  # noqa: BLE001 - the JS error, as the facade passes it on
            seen["missing"] = str(exc)
        return {"options": options, "scope": scope.prefix()}

    mod = types.ModuleType("_fake_builder")
    mod.run_job = run_job
    monkeypatch.setitem(sys.modules, "_fake_builder", mod)

    fetched: list[str] = []
    written: dict[str, tuple[bytes, object]] = {}

    def put_path(key, path, encoding):
        # takeBlob: the JS half reads the file the cell names.
        written[str(key)] = (pathlib.Path(str(path)).read_bytes(), encoding)

    g = {
        "_pj_entrypoint": "_fake_builder:run_job",
        "_pj_scope_str": "shared",
        "_pj_options_json": '{"node": "n"}',
        "_pj_derived_prefix": "_derived/x/",
        "_pj_get_bytes": _get_bytes(blobs, fetched),
        "_pj_list_keys": lambda prefix: _JsList(k for k in blobs if k.startswith(str(prefix))),
        "_pj_put_path": put_path,
        "_pj_on_progress": lambda stage_, fraction: None,
    }
    exec(compile(cell, "pyodide_worker.js:runPluginJob", "exec"), g)  # noqa: S102 - the worker's own cell

    assert seen["tree"] == blobs["assets/c/s/r/tree.json"]
    assert seen["fetched"] == blobs["assets/c/c/r/source.bin"]
    assert written["_derived/x/model.glb"] == (b"\x00glb\xff" * 1000, "gzip")
    assert written["_derived/x/summary.json"] == (b'{"ok": true}', None)
    assert seen["put_path"] == {"key": "_derived/x/summary.json", "size": len(b'{"ok": true}')}
    assert sorted(seen["keys"]) == sorted(blobs)
    assert "404" in seen["missing"]
    assert not pathlib.Path(stage).exists(), "the staging file is removed after each crossing"


def test_core_job_facade_reads_blobs_through_files(monkeypatch, tmp_path, blobs):
    stage = (tmp_path / "stage").as_posix()
    cell = _cell("const status = await pyodide.runPythonAsync(`").replace('"/tmp/_cj_blob"', repr(stage))

    seen: dict[str, object] = {}

    def run_json(claim, storage, progress):
        seen["many"] = storage.get_many(["assets/c/s/r/tree.json", "assets/missing"])
        dest = tmp_path / "deep" / "source.bin"
        storage.fetch_to_path("assets/c/c/r/source.bin", str(dest))
        seen["fetched"] = dest.read_bytes()
        with pytest.raises(FileNotFoundError):
            storage.get_bytes("assets/missing")
        return '{"state": "done"}', {}

    # The cell imports ada.comms.rest.wasm_jobs; a stand-in that runs the facade.
    names = ["ada", "ada.comms", "ada.comms.rest", "ada.comms.rest.wasm_jobs"]
    mods = {name: types.ModuleType(name) for name in names}
    for parent, child in zip(names, names[1:]):
        setattr(mods[parent], child.rsplit(".", 1)[1], mods[child])
    mods["ada.comms.rest.wasm_jobs"].run_json = run_json
    for name, mod in mods.items():
        monkeypatch.setitem(sys.modules, name, mod)

    g = {
        "_cj_claim": "{}",
        "_cj_get_bytes": _get_bytes(blobs, []),
        "_cj_list_keys": lambda prefix: _JsList(blobs),
        "_cj_progress": lambda stage_, fraction: None,
    }
    exec(compile(cell, "pyodide_worker.js:runCoreJob", "exec"), g)  # noqa: S102 - the worker's own cell

    assert g["_cj_status"] == '{"state": "done"}'
    assert seen["many"] == {"assets/c/s/r/tree.json": blobs["assets/c/s/r/tree.json"], "assets/missing": None}
    assert seen["fetched"] == blobs["assets/c/c/r/source.bin"]
    assert not pathlib.Path(stage).exists()
