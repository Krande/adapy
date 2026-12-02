"""``reader="kernel_free"``: adacpp's C++ parser, then the pure-Python reader, never OCC.

What Pyodide reads STEP with. ``"auto"`` reads the same way but hands a file the streaming
readers cannot finish to the document backend's whole-file OCC/OCAF reader -- and the adacpp
wasm wheel links OCCT, so under Pyodide that fallback would run inside the wasm heap.
``"kernel_free"`` raises instead, and an empty read stays empty.

Also pinned: both Pyodide loaders (the conversion dispatcher and the shared source loader the
browser's core jobs use) ask for it, so the two no longer read STEP differently.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

import ada
from ada.cad.registry import CadConfig, StepReader
from ada.cadit.step.read import native_reader, stream_reader
from ada.cadit.step.read.native_reader import native_adacpp_step_available
from ada.cadit.step.read.runtime import BROWSER_STEP_READER, runtime_step_reader
from ada.cadit.step.read.stream_reader import StepStreamUnsupported

ROOT = pathlib.Path(__file__).resolve().parents[5]
AS1 = ROOT / "files/step_files/as1-oc-214.stp"  # 5 products, placements + product names


def _forbid_occ(monkeypatch):
    """Fail the test if anything reaches for the whole-file OCC/OCAF reader."""
    import ada.cad.doc as doc

    def _forbidden(*_a, **_k):
        raise AssertionError("kernel_free reached the OCC/OCAF document reader")

    monkeypatch.setattr(doc, "active_doc_backend", _forbidden)


@pytest.fixture
def no_occ(monkeypatch):
    _forbid_occ(monkeypatch)


@pytest.fixture
def python_reader_only(monkeypatch):
    monkeypatch.setattr(native_reader, "native_adacpp_step_available", lambda: False)


def _n_shapes(a) -> int:
    return sum(len(p.shapes) for p in a.get_all_parts_in_assembly(include_self=True))


def test_kernel_free_is_a_step_reader():
    assert StepReader("kernel_free") is StepReader.KERNEL_FREE
    assert BROWSER_STEP_READER == StepReader.KERNEL_FREE.value


def test_kernel_free_reads_with_the_python_reader(no_occ, python_reader_only):
    a = ada.from_step(AS1, reader="kernel_free")
    assert _n_shapes(a) == len(list(stream_reader.stream_read_step(AS1, local_pool=False)))
    assert _n_shapes(a) > 0


def test_kernel_free_from_cad_config(no_occ, python_reader_only):
    a = ada.from_step(AS1, cad_config=CadConfig(step_reader=StepReader.KERNEL_FREE))
    assert _n_shapes(a) > 0


@pytest.mark.adacpp
@pytest.mark.skipif(not native_adacpp_step_available(), reason="adacpp StepNgeomStream unavailable")
def test_kernel_free_tries_the_native_parser_first(no_occ, monkeypatch):
    calls = []
    real = native_reader.native_stream_read_step_blobs

    def _spy(path):
        calls.append(path)
        yield from real(path)

    monkeypatch.setattr(native_reader, "native_stream_read_step_blobs", _spy)
    a = ada.from_step(AS1, reader="kernel_free")
    assert calls, "the native C++ parser was not tried"
    assert _n_shapes(a) == _n_shapes(ada.from_step(AS1, reader="auto"))


def _unsupported(*_a, **_k):
    raise StepStreamUnsupported("an entity outside the streaming reader's scope")
    yield  # pragma: no cover - makes this a generator, like stream_read_step


def test_kernel_free_raises_where_auto_would_read_with_occ(monkeypatch, python_reader_only):
    monkeypatch.setattr(stream_reader, "stream_read_step", _unsupported)
    import ada.cad.doc as doc

    reached = []

    def _doc_backend():
        reached.append(True)
        raise RuntimeError("OCC reader reached")

    monkeypatch.setattr(doc, "active_doc_backend", _doc_backend)

    with pytest.raises(StepStreamUnsupported):
        ada.from_step(AS1, reader="kernel_free")
    assert not reached

    # auto, for contrast, hands the file to the whole-file reader.
    with pytest.raises(RuntimeError, match="OCC reader reached"):
        ada.from_step(AS1, reader="auto")


def test_kernel_free_keeps_an_empty_read_empty(monkeypatch, no_occ, python_reader_only):
    monkeypatch.setattr(stream_reader, "stream_read_step", lambda *_a, **_k: iter(()))
    assert _n_shapes(ada.from_step(AS1, reader="kernel_free")) == 0


# --------------------------------------------------------------------------- the runtime switch


def test_runtime_step_reader(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert runtime_step_reader() is None
    monkeypatch.setattr(sys, "platform", "emscripten")
    assert runtime_step_reader() == "kernel_free"


def _record_from_step(monkeypatch):
    seen = []

    def _from_step(path, *_a, reader=None, **_k):
        seen.append(reader)
        return ada.Assembly()

    monkeypatch.setattr(ada, "from_step", _from_step)
    return seen


@pytest.mark.parametrize(("platform", "expected"), [("linux", None), ("emscripten", "kernel_free")])
def test_source_loader_reads_step_with_the_runtime_reader(monkeypatch, tmp_path, platform, expected):
    from ada.comms.rest.converters.ada_load import _load_with_ada

    monkeypatch.delenv("ADA_ASSEMBLY_CACHE", raising=False)
    monkeypatch.setattr(sys, "platform", platform)
    seen = _record_from_step(monkeypatch)
    src = tmp_path / "m.stp"
    src.write_bytes(AS1.read_bytes())
    _load_with_ada(src, ".stp")
    assert seen == [expected]


def test_source_loader_cache_keys_the_reader(monkeypatch, tmp_path):
    """A parse cached by a server's ``auto`` read is not handed to a Pyodide ``kernel_free`` load."""
    from ada.comms.rest.converters.ada_load import _load_with_ada

    monkeypatch.setenv("ADA_ASSEMBLY_CACHE", "1")
    monkeypatch.setenv("ADA_ASSEMBLY_CACHE_DIR", str(tmp_path / "cache"))
    seen = _record_from_step(monkeypatch)
    src = tmp_path / "m.stp"
    src.write_bytes(AS1.read_bytes())

    monkeypatch.setattr(sys, "platform", "linux")
    _load_with_ada(src, ".stp")
    _load_with_ada(src, ".stp")  # served from the cache
    monkeypatch.setattr(sys, "platform", "emscripten")
    _load_with_ada(src, ".stp")
    assert seen == [None, "kernel_free"]


def test_wasm_dispatcher_reads_step_kernel_free(monkeypatch):
    from ada.cadit import wasm_convert

    seen = _record_from_step(monkeypatch)
    wasm_convert._load_assembly("step", str(AS1))
    wasm_convert._load_assembly("stp", str(AS1))
    assert seen == ["kernel_free", "kernel_free"]
