"""A SIN is opened once per read: metadata, the case it picks and the record index all come
from the same open file, and a record index, when given, replaces the scan.

Every open of a SIN walks its pointer tables -- each record's NFIELD and first word, which on
a large deck sit on almost every page. Opening it twice (once to pick a step, once to read it;
once to index it, once to bake it) doubled what a read costs; over a range source, twice the
file was fetched.
"""

from __future__ import annotations

import pathlib
import sys

import pytest

from ada.fem.formats.sesam.results import sin_reader
from ada.fem.formats.sesam.results.read_sin import (
    read_sin_file,
    read_sin_metadata,
    sin_metadata,
)
from ada.fem.formats.sesam.results.sin_index import (
    build_index,
    open_sin_once,
    read_index,
)

from ...results.lazy_cases.synthetic_sin import build_synthetic_deck

FIXTURE_SIN = (
    pathlib.Path(__file__).resolve().parents[5]
    / "files/fem_files/cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIN"
)


@pytest.fixture(scope="module")
def deck(tmp_path_factory) -> pathlib.Path:
    return build_synthetic_deck(
        tmp_path_factory.mktemp("open-once") / "deck.SIN", nx=24, ny=16, n_real=6, n_complex=0, n_combinations=4
    ).path


@pytest.fixture
def opens(monkeypatch):
    """How many times a SIN file is opened, and how many superelement decodes (pointer-table
    walks) are done, while the test runs."""
    counts = {"open": 0, "decode": 0}
    real_open = sin_reader._open_sin_file
    real_decode = sin_reader.SinFile._decode_super_element

    def counted_open(*a, **kw):
        counts["open"] += 1
        return real_open(*a, **kw)

    def counted_decode(self, iref):
        counts["decode"] += 1
        return real_decode(self, iref)

    monkeypatch.setattr(sin_reader, "_open_sin_file", counted_open)
    monkeypatch.setattr(sin_reader.SinFile, "_decode_super_element", counted_decode)
    return counts


@pytest.fixture
def ada_warnings():
    """The WARNING lines the ``ada`` logger emits (it does not propagate, so caplog does not
    see them)."""
    import logging

    lines: list[str] = []
    handler = logging.Handler(level=logging.WARNING)
    handler.emit = lambda record: lines.append(record.getMessage())
    log = logging.getLogger("ada")
    log.addHandler(handler)
    yield lines
    log.removeHandler(handler)


def _two_open_glb(path: pathlib.Path, out: pathlib.Path) -> bytes:
    """The GLB of the first case and field as read before: the metadata from one open, the
    case from another."""
    meta = read_sin_metadata(path)
    result = read_sin_file(path, step=int(meta.steps[0]))
    steps = result.get_steps()
    fields = result.get_results_grouped_by_field_value()
    result.to_gltf(out, step=int(steps[0]), field=next(iter(fields)))
    return out.read_bytes()


def test_metadata_of_an_open_file_is_that_of_the_path(deck):
    with sin_reader.open_sin(str(deck)) as sin:
        assert sin_metadata(sin) == read_sin_metadata(deck)
        # Left open and usable: the case is read from the same file after.
        assert read_sin_file(sin, step=sin_metadata(sin).steps[0]).results


def test_open_once_scans_as_open_sin_does(deck, opens):
    sin, from_index = open_sin_once(str(deck), prefetch_case="first")
    with sin:
        assert not from_index
        assert opens["open"] == 1
        with sin_reader.open_sin(str(deck)) as ref:
            assert sin.types == ref.types
            for name, block in ref.type_blocks.items():
                assert (sin.type_blocks[name].pointer_table == block.pointer_table).all()


def test_open_once_from_an_index_walks_no_pointer_table(deck, opens):
    with sin_reader.open_sin(str(deck)) as sin:
        index = read_index(build_index(sin))
    expected = read_sin_metadata(deck)
    opens["decode"] = 0
    sin, from_index = open_sin_once(str(deck), index=index, prefetch_case="first")
    with sin:
        assert from_index
        assert sin_metadata(sin) == expected
        assert read_sin_file(sin, step=expected.steps[0]).results
    assert opens["decode"] == 0


def test_an_index_of_another_file_is_refused_and_the_file_scanned(deck, ada_warnings):
    with sin_reader.open_sin(str(FIXTURE_SIN)) as other:
        index = read_index(build_index(other))
    sin, from_index = open_sin_once(str(deck), index=index)
    with sin:
        assert not from_index
        assert sin_metadata(sin) == read_sin_metadata(deck)
    assert any("SIN record index not used" in line for line in ada_warnings)


def test_the_browser_sin_glb_opens_the_file_once_and_is_the_two_open_glb(opens, tmp_path):
    from ada.cadit.wasm_convert import fea_result_to_glb

    glb = fea_result_to_glb(str(FIXTURE_SIN))
    assert opens["open"] == 1
    assert glb[:4] == b"glTF"
    assert glb == _two_open_glb(FIXTURE_SIN, tmp_path / "two-open.glb")


@pytest.mark.parametrize("streamer", ["0", "1"])
def test_the_bake_indexes_and_reads_one_open_file(deck, opens, tmp_path, monkeypatch, streamer):
    """One open, each superelement decoded once -- the index, the lazy-case plan and the reader
    share the file -- and the index is the one a separate open writes."""
    from ada.fem.results.artefacts import bake_fea_artefacts_from_source, read_manifest

    monkeypatch.setenv("ADA_FEA_SIN_STREAMER", streamer)
    result = bake_fea_artefacts_from_source(deck, tmp_path / "bake")
    assert opens["open"] == 1
    with sin_reader.open_sin(str(deck)) as sin:
        n_superelements = len(sin.super_element_refs)
        ref = build_index(sin)
    assert opens["decode"] - 1 <= n_superelements  # the bake's decodes, plus the reference's one
    written = (tmp_path / "bake" / "fea.sin_index.bin").read_bytes()
    assert written == ref
    assert read_manifest(result.manifest_path)["source_index"]["bytes"] == len(written)


def test_the_bake_without_an_index_is_the_same_bake(deck, tmp_path):
    from ada.fem.results.artefacts import bake_fea_artefacts_from_source

    with_index = bake_fea_artefacts_from_source(deck, tmp_path / "a")
    without = bake_fea_artefacts_from_source(deck, tmp_path / "b", write_source_index=False)
    names = sorted(p.name for p in (tmp_path / "b").iterdir())
    assert sorted(p.name for p in (tmp_path / "a").iterdir() if p.name != "fea.sin_index.bin") == names
    for name in names:
        if name.endswith(".bin") or name.endswith(".glb"):
            assert (tmp_path / "a" / name).read_bytes() == (tmp_path / "b" / name).read_bytes(), name
    assert with_index.manifest_path.name == without.manifest_path.name


def test_a_damaged_index_is_scanned_past(deck, ada_warnings):
    """An index whose header reads but lacks what opening needs is no index: the file is
    scanned, not refused."""
    with sin_reader.open_sin(str(deck)) as sin:
        index = read_index(build_index(sin))
    del index.meta["blocks"]
    sin, from_index = open_sin_once(str(deck), index=index)
    with sin:
        assert not from_index
        assert sin_metadata(sin) == read_sin_metadata(deck)
    assert any("SIN record index not used (KeyError" in line for line in ada_warnings)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc/self/smaps")
def test_an_open_file_keeps_the_systems_read_ahead(deck):
    """Opening reads the head of every record, so nearly every page: without read-ahead
    ("rr" among the mapping's flags) each page is a read of its own."""
    with sin_reader.open_sin(str(deck)):
        smaps = pathlib.Path("/proc/self/smaps").read_text().splitlines()
    start = next(i for i, line in enumerate(smaps) if line.endswith(str(deck)))
    flags = next(line for line in smaps[start:] if line.startswith("VmFlags:"))
    assert "rr" not in flags.split()
