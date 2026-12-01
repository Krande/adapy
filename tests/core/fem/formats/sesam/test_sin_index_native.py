"""The SIN record index built by adacpp (``adacpp.fea.sin.build_index``) against adapy's own.

``sin_index.build_index`` hands a source it can view whole (a mapped file, bytes in memory) to
adacpp, and builds the index in Python otherwise. Both must write the same ``fea.sin_index.bin``,
byte for byte, whichever way the file was opened -- the browser's range open, the worker's
mapped one -- and whichever superelement the reader has selected. Every deck here is synthetic:
built at test time, or the committed cantilever.
"""

from __future__ import annotations

import pathlib

import pytest

from ada.fem.formats.sesam.results import sin_index
from ada.fem.formats.sesam.results.byte_source import PagedByteSource
from ada.fem.formats.sesam.results.sin_reader import SinFile, open_sin
from ada.fem.results import sin_native

from ...results.lazy_cases.synthetic_sin import build_synthetic_deck
from .sin_assembly import SIN_PATH, write_assembly_sin

pytestmark = pytest.mark.skipif(
    getattr(sin_native.kernels(), "build_index", None) is None, reason="adacpp without fea.sin.build_index"
)


class _Fetcher:
    """A range fetcher over a file's bytes: the browser's open of it."""

    def __init__(self, path: pathlib.Path) -> None:
        self._data = path.read_bytes()

    def size(self) -> int:
        return len(self._data)

    def fetch(self, offset: int, length: int) -> bytes:
        return self._data[offset : offset + length]

    def close(self) -> None:
        pass


@pytest.fixture(scope="module")
def decks(tmp_path_factory) -> dict[str, pathlib.Path]:
    root = tmp_path_factory.mktemp("sin-index-native")
    return {
        "plate": build_synthetic_deck(root / "plate.SIN").path,
        "plate-curved-beams": build_synthetic_deck(root / "curved.SIN", n_curved_beams=4, seed=11).path,
        "larger": build_synthetic_deck(root / "larger.SIN", nx=60, ny=40, n_real=6, n_complex=2).path,
        "cantilever": SIN_PATH,
        "assembly": write_assembly_sin(root / "assembly.SIN"),
    }


DECKS = ["plate", "plate-curved-beams", "larger", "cantilever", "assembly"]


@pytest.mark.parametrize("name", DECKS)
def test_the_native_index_is_the_python_one_byte_for_byte(decks, name):
    path = decks[name]
    with open_sin(str(path)) as mapped:
        native = sin_index._build_native(mapped)
    assert native is not None, "a mapped file is built natively"
    with open_sin(str(path)) as mapped:
        from_mapped = sin_index._build_python(mapped)
    from_range = sin_index._build_python(SinFile(source=PagedByteSource(_Fetcher(path))))
    assert native == from_mapped
    assert native == from_range


def test_the_selected_superelement_is_the_index_default(decks):
    """The native builder opens the file itself; the reader's selection is passed on."""
    path = decks["assembly"]
    with open_sin(str(path)) as sin:
        irefs = [ir for ir, b in sin.super_element_refs if sin._is_ptab(b)]
    assert len(irefs) > 1
    for iref in irefs:
        with open_sin(str(path)) as sin:
            sin.use_super_element(iref)
            native = sin_index._build_native(sin)
        with open_sin(str(path)) as sin:
            sin.use_super_element(iref)
            python = sin_index._build_python(sin)
        assert native == python
        assert sin_index.SinIndex(native).meta["default_iref"] == iref


def test_a_native_index_opens_the_source(decks):
    path = decks["larger"]
    with open_sin(str(path)) as mapped:
        data = sin_index.build_index(mapped)
        names = sorted(mapped.type_blocks)
    indexed = sin_index.open_with_index(PagedByteSource(_Fetcher(path)), sin_index.read_index(data))
    assert sorted(indexed.type_blocks) == names


def _spy(monkeypatch) -> list:
    calls = []
    real = sin_native.kernels()

    class _Kernels:
        def __getattr__(self, name):
            return getattr(real, name)

        def build_index(self, buf, default_iref=...):
            calls.append(default_iref)
            return real.build_index(buf, default_iref)

    monkeypatch.setattr(sin_native, "kernels", lambda: _Kernels())
    return calls


def test_build_index_takes_the_native_path_for_a_mapped_file(decks, monkeypatch):
    calls = _spy(monkeypatch)
    with open_sin(str(decks["plate"])) as mapped:
        sin_index.build_index(mapped)
    assert len(calls) == 1


def test_a_range_source_is_built_in_python_and_never_read_whole(decks, monkeypatch):
    calls = _spy(monkeypatch)
    sin = SinFile(source=PagedByteSource(_Fetcher(decks["plate"])))
    assert sin_native.buffer(sin.source) is None
    data = sin_index.build_index(sin)
    assert calls == [] and data[:4] == sin_index.INDEX_MAGIC


def test_ada_sin_native_0_builds_in_python(decks, monkeypatch):
    monkeypatch.setenv("ADA_SIN_NATIVE", "0")
    with open_sin(str(decks["plate"])) as mapped:
        assert sin_index._build_native(mapped) is None
        assert sin_index.build_index(mapped)[:4] == sin_index.INDEX_MAGIC


@pytest.fixture
def ada_log():
    """The lines the ``ada`` logger emits (it does not propagate, so caplog does not see them)."""
    import logging

    lines: list[str] = []

    class _Keep(logging.Handler):
        def emit(self, record):
            lines.append(record.getMessage())

    log = logging.getLogger("ada")
    handler, level = _Keep(level=logging.INFO), log.level
    log.addHandler(handler)
    log.setLevel(logging.INFO)
    yield lines
    log.removeHandler(handler)
    log.setLevel(level)


def test_one_line_names_the_builder_that_ran(decks, monkeypatch, ada_log):
    with open_sin(str(decks["plate"])) as mapped:
        sin_index.build_index(mapped)
    sin_index.build_index(SinFile(source=PagedByteSource(_Fetcher(decks["plate"]))))
    monkeypatch.setenv("ADA_SIN_NATIVE", "0")
    with open_sin(str(decks["plate"])) as mapped:
        sin_index.build_index(mapped)
    lines = [m for m in ada_log if m.startswith("SIN record index: built")]
    assert len(lines) == 3, ada_log
    assert lines[0].startswith("SIN record index: built natively (adacpp)")
    assert lines[1].startswith("SIN record index: built in Python (a range-streamed source)")
    assert lines[2].startswith("SIN record index: built in Python (ADA_SIN_NATIVE=0)")


def test_a_native_failure_falls_back_to_python(decks, monkeypatch):
    real = sin_native.kernels()

    class _Broken:
        def __getattr__(self, name):
            return getattr(real, name)

        def build_index(self, buf, default_iref=...):
            raise RuntimeError("refused")

    with open_sin(str(decks["plate"])) as mapped:
        want = sin_index._build_python(mapped)
    monkeypatch.setattr(sin_native, "kernels", lambda: _Broken())
    with open_sin(str(decks["plate"])) as mapped:
        assert sin_index.build_index(mapped) == want
