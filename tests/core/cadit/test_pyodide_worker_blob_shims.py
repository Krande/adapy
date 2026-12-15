"""The browser worker's cells: every blob crosses between JS and Python through a file.

``src/frontend/src/utils/pyodide/pyodide_worker.js`` runs Python cells that take and hand back
bytes: the storage facades of ``runPluginJob`` (a plugin job, a browser asset build) and
``runCoreJob`` (and the core job's outputs), ``runProceduralIo``'s workbook in and file out,
``compileProcedural``'s GLB, and ``runConversion`` / ``runConversionStream``'s range reads and
output. Converting a blob as a typed array (``to_py`` / ``to_js`` / ``toJs``) addresses the wasm
heap with a signed 32-bit pointer: once a long session's heap passes 2 GiB it throws
``RangeError: offset is out of bounds`` for a blob of any size. So the JS half writes a blob to a
MEMFS path the cell names (``stageBlob``) and reads back a file the cell wrote (``takeBlob`` /
``takeStagedBlob``, the cell's side being ``_blob_out``). This runs the cells extracted from the
worker source under CPython, with JS halves that stage through the test's directory and a
typed-array conversion that fails as it does past 2 GiB, so a cell that converts a blob fails here
as it did in the browser.
"""

from __future__ import annotations

import json
import pathlib
import sys
import types

import pytest

WORKER = (
    pathlib.Path(__file__).resolve().parents[3] / "src" / "frontend" / "src" / "utils" / "pyodide" / "pyodide_worker.js"
)

# The worker is the frontend's: a checkout has it, an installed package's test files do not.
pytestmark = pytest.mark.skipif(not WORKER.exists(), reason="the frontend's Pyodide worker is not in this tree")


_RUN = "runPythonAsync(`"


def _cell(marker: str) -> str:
    """The Python cell around ``marker``, with the worker's ``${...}`` preludes filled in."""
    src = WORKER.read_text(encoding="utf-8").replace("\r\n", "\n")
    at = src.index(marker)
    start = src.rindex(_RUN, 0, at) + len(_RUN)
    body = src[start : src.index("`);", start)]
    for name in ("PROGRESS_KW_PY", "BLOB_OUT_PY"):
        body = body.replace("${" + name + "}", src.split(f"const {name} = `", 1)[1].split("`;", 1)[0])
    assert "${" not in body, "a prelude this test does not know"
    return body


def _stub(monkeypatch, dotted: str, **attrs) -> None:
    """``dotted`` (and its parents) as stand-in modules for a cell's import."""
    names = dotted.split(".")
    mods = [types.ModuleType(".".join(names[: i + 1])) for i in range(len(names))]
    for parent, child in zip(mods, mods[1:]):
        setattr(parent, child.__name__.rsplit(".", 1)[1], child)
    for key, value in attrs.items():
        setattr(mods[-1], key, value)
    for mod in mods:
        monkeypatch.setitem(sys.modules, mod.__name__, mod)


def _exec(cell: str, name: str, **globals_) -> dict:
    g = dict(globals_)
    exec(compile(cell, f"pyodide_worker.js:{name}", "exec"), g)  # noqa: S102 - the worker's own cell
    return g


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
    cell = _cell("class BrowserStorageFacade:").replace('"/tmp/_pj_blob"', repr(stage))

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
    _exec(cell, "runPluginJob", **g)

    assert seen["tree"] == blobs["assets/c/s/r/tree.json"]
    assert seen["fetched"] == blobs["assets/c/c/r/source.bin"]
    assert written["_derived/x/model.glb"] == (b"\x00glb\xff" * 1000, "gzip")
    assert written["_derived/x/summary.json"] == (b'{"ok": true}', None)
    assert seen["put_path"] == {"key": "_derived/x/summary.json", "size": len(b'{"ok": true}')}
    assert sorted(seen["keys"]) == sorted(blobs)
    assert "404" in seen["missing"]
    assert not pathlib.Path(stage).exists(), "the staging file is removed after each crossing"


def test_core_job_facade_moves_blobs_and_outputs_through_files(monkeypatch, tmp_path, blobs):
    stage = (tmp_path / "stage").as_posix()
    cell = _cell("class _CoreJobStorage:").replace('"/tmp/_cj_blob"', repr(stage))

    seen: dict[str, object] = {}
    glb = bytes(range(256)) * 1024

    def run_json(claim, storage, progress):
        seen["many"] = storage.get_many(["assets/c/s/r/tree.json", "assets/missing"])
        dest = tmp_path / "deep" / "source.bin"
        storage.fetch_to_path("assets/c/c/r/source.bin", str(dest))
        seen["fetched"] = dest.read_bytes()
        with pytest.raises(FileNotFoundError):
            storage.get_bytes("assets/missing")
        return '{"state": "done"}', {"model.glb": glb, "report.json": '{"n": 1}', "empty": None}

    # The cell imports ada.comms.rest.wasm_jobs; a stand-in that runs the facade.
    _stub(monkeypatch, "ada.comms.rest.wasm_jobs", run_json=run_json)

    g = _exec(
        cell,
        "runCoreJob",
        _cj_claim="{}",
        _cj_get_bytes=_get_bytes(blobs, []),
        _cj_list_keys=lambda prefix: _JsList(blobs),
        _cj_progress=lambda stage_, fraction: None,
        _cj_out_prefix=(tmp_path / "out").as_posix(),
    )

    assert g["_cj_status"] == '{"state": "done"}'
    assert seen["many"] == {"assets/c/s/r/tree.json": blobs["assets/c/s/r/tree.json"], "assets/missing": None}
    assert seen["fetched"] == blobs["assets/c/c/r/source.bin"]
    assert not pathlib.Path(stage).exists()
    # The outputs come back as [name, path] pairs; the JS half reads each file (takeStagedBlob).
    outputs = {name: pathlib.Path(path).read_bytes() for name, path in json.loads(g["_cj_written"])}
    assert outputs == {"model.glb": glb, "report.json": b'{"n": 1}', "empty": b""}


def test_procedural_io_takes_its_input_and_answers_through_files(monkeypatch, tmp_path):
    workbook = bytes(range(256)) * 512
    calls: list[tuple] = []

    def run(action, payload, data):
        calls.append((action, payload, data))
        return '{"imported": 3}' if action == "import_xlsx" else b"PK\x03\x04" + (data or b"")

    _stub(monkeypatch, "ada.topo_model.wasm_io", run=run)
    cell = _cell("import ada.topo_model.wasm_io as _pio")

    for action, data, expected in (
        ("import_xlsx", workbook, b'{"imported": 3}'),
        ("export_xlsx", b"", b"PK\x03\x04"),
    ):
        src, out = tmp_path / f"{action}.in", tmp_path / f"{action}.out"
        src.write_bytes(data)  # stageBlob
        _exec(
            cell,
            "runProceduralIo",
            _pio_action=action,
            _pio_payload="{}",
            _pio_in_path=str(src),
            _pio_out_path=str(out),
            _pio_progress=lambda stage_, fraction: None,
        )
        assert out.read_bytes() == expected
    # An empty input reaches the engine as None, as before.
    assert calls == [("import_xlsx", "{}", workbook), ("export_xlsx", "{}", None)]


def test_procedural_io_hands_the_engine_the_progress_callback_when_it_takes_one(monkeypatch, tmp_path):
    # A long export is one synchronous call: the page's watchdog hears the job only through this.
    told: list[tuple[str, float]] = []

    def run(action, payload, data, on_progress=None):
        on_progress("Writing Genie XML", 0.5)
        return b"PK"

    _stub(monkeypatch, "ada.topo_model.wasm_io", run=run)
    src, out = tmp_path / "in", tmp_path / "out"
    src.write_bytes(b"")
    _exec(
        _cell("import ada.topo_model.wasm_io as _pio"),
        "runProceduralIo",
        _pio_action="export_model",
        _pio_payload="{}",
        _pio_in_path=str(src),
        _pio_out_path=str(out),
        _pio_progress=lambda stage_, fraction: told.append((stage_, fraction)),
    )
    assert told == [("Writing Genie XML", 0.5)]


def test_procedural_compile_answers_its_glb_through_a_file(monkeypatch, tmp_path):
    glb = b"glTF" + bytes(range(256)) * 512
    _stub(monkeypatch, "ada.topo_model.wasm_compile", compile_doc=lambda doc, engine=None, lod="sim": glb)
    out = tmp_path / "pc.out"
    cell = _cell("import ada.topo_model.wasm_compile as _pc\n_blob_out(")
    _exec(cell, "compileProcedural", _pc_doc="{}", _pc_engine=None, _pc_lod="sim", _pc_out_path=str(out))
    assert out.read_bytes() == glb


def test_conversion_answers_its_output_through_a_file(monkeypatch, tmp_path):
    glb = b"glTF" + bytes(range(256)) * 512
    src = tmp_path / "input.step"
    src.write_bytes(b"ISO-10303-21;")

    def run(fmt, ext, target, path, src_key=None):
        assert pathlib.Path(path).read_bytes() == b"ISO-10303-21;"
        return glb

    _stub(monkeypatch, "ada.cadit.wasm_convert", run=run)
    out = tmp_path / "wc.out"
    cell = _cell("_wc.run(_wc_fmt, _wc_ext, _wc_target, _wc_src")
    _exec(
        cell,
        "runConversion",
        _wc_fmt="step",
        _wc_ext="step",
        _wc_target="glb",
        _wc_src=str(src),
        _wc_src_key=None,
        _wc_progress=lambda stage_, fraction: None,
        _wc_out_path=str(out),
    )
    assert out.read_bytes() == glb


def test_streamed_conversion_reads_ranges_and_answers_through_files(monkeypatch, tmp_path):
    source = bytes(range(256)) * 4096
    glb = b"glTF" + source[:1000]

    def run_stream(fmt, ext, target, fetcher):
        assert fetcher.size() == len(source)
        got = b"".join(fetcher.fetch(o, min(65536, len(source) - o)) for o in range(0, len(source), 65536))
        assert got == source
        return glb

    _stub(monkeypatch, "ada.cadit.wasm_convert", run_stream=run_stream)
    stage = (tmp_path / "range").as_posix()
    cell = _cell("_wc.run_stream(\n        _wcs_fmt, _wcs_ext, _wcs_target").replace(
        '"/tmp/_wcs_stream_range"', repr(stage)
    )

    def fetch(offset, length, path=None):
        # The JS half: stageBlob at the cell's path; a converted array without one.
        if path is None:
            return _HeapPast2GiB()
        chunk = source[offset : offset + length]
        pathlib.Path(str(path)).write_bytes(chunk)
        return len(chunk)

    out = tmp_path / "wcs.out"
    _exec(
        cell,
        "runConversionStream",
        _wcs_fetch=fetch,
        _wcs_size=len(source),
        _wcs_fmt="step",
        _wcs_ext="step",
        _wcs_target="glb",
        _wcs_progress=lambda stage_, fraction: None,
        _wcs_out_path=str(out),
    )
    assert out.read_bytes() == glb
    assert not pathlib.Path(stage).exists()
