"""The browser's SIN bake: the mesh and the first stored case first, everything else on request.

``ada.cadit.wasm_convert.run_stream("fea", ...)`` is what the Pyodide worker runs for a SIN
streamed from a range URL, each artefact shipped as it lands. These tests drive it the same
way -- a range fetcher over the deck, an ``upload`` sink -- and hold:

* only the first stored case is baked; the other stored cases are listed in
  ``combination_steps`` as ``stored`` entries to be baked on request, and the load
  combinations stay lazy;
* a PRELIMINARY manifest is shipped before any field blob, the final one last;
* a long bake is never silent: every range fetch is a heartbeat;
* the on-request bake of one stored case (``fea_case``) ships exactly that case under
  ``cases/<n>-<recipeHash8>/``, its overlay last, and its blobs hold the values the eager
  bake of every case holds for it -- element for element;
* a case the server already holds (HTTP 409) is not shipped twice.
"""

from __future__ import annotations

import json
import os
import pathlib

import numpy as np
import pytest

from ada.cadit import wasm_convert
from ada.fem.results.artefacts.combine import (
    CASE_OVERLAY_NAME,
    STORED_CASE_REASON,
    _buckets,
    case_dir_name,
    combinations_only,
    local_stride_fetcher,
    materialise_case_from_source,
    recipe_hash,
)


class _FileFetcher:
    """``size()`` / ``fetch(offset, length)`` over a local file, counting the reads."""

    def __init__(self, path: pathlib.Path) -> None:
        self._data = path.read_bytes()
        self.calls = 0

    def size(self) -> int:
        return len(self._data)

    def fetch(self, offset: int, length: int) -> bytes:
        self.calls += 1
        return self._data[offset : offset + length]

    def close(self) -> None:
        pass


class _Sink:
    """The host's ``upload(name, bytes)``: keeps every file in order."""

    def __init__(self, conflict_prefix: str | None = None) -> None:
        self.files: dict[str, bytes] = {}
        self.order: list[str] = []
        self.manifests: list[dict] = []
        self.conflict_prefix = conflict_prefix

    def __call__(self, name: str, data) -> bool | None:
        if self.conflict_prefix and name.startswith(self.conflict_prefix):
            return False
        data = bytes(data)
        self.files[name] = data
        self.order.append(name)
        if name.endswith("fea.manifest.json"):
            self.manifests.append(json.loads(data))
        return None


def _stored(deck) -> list[int]:
    return sorted(deck.basics + deck.complex_basics)


@pytest.fixture(scope="module")
def browser_bake(synthetic_deck):
    sink = _Sink()
    progress: list[tuple[str, float]] = []
    fetcher = _FileFetcher(synthetic_deck.deck.path)
    summary = json.loads(
        wasm_convert.run_stream(
            "fea",
            "sin",
            "glb",
            fetcher,
            upload=sink,
            src_key="results/deck.sin",
            on_progress=lambda s, f: progress.append((s, f)),
        )
    )
    return sink, summary, progress, fetcher


def test_only_the_first_stored_case_is_baked(browser_bake, synthetic_deck):
    sink, summary, _, _ = browser_bake
    final = sink.manifests[-1]
    stored = _stored(synthetic_deck.deck)
    assert final["baked_steps"] == stored[:1]
    assert final["baked_steps_hint"]
    for field in final["fields"]:
        if field.get("category") == "property":
            continue
        assert [s["value"] for s in field["steps"]] == [float(stored[0])], field["name_canonical"]
    assert summary["manifest"] == "fea.manifest.json"
    assert summary["count"] == len(sink.order)


def test_the_other_stored_cases_are_listed_to_bake_on_request(browser_bake, synthetic_deck):
    final = browser_bake[0].manifests[-1]
    stored = _stored(synthetic_deck.deck)
    lazy = [e for e in final["combination_steps"] if e.get("stored")]
    assert [e["n"] for e in lazy] == stored[1:]
    for e in lazy:
        assert e["needs_raw"] is True
        assert e["raw_reason"] == STORED_CASE_REASON
        assert e["terms"] == [[e["n"], 1.0, 0.0]]
        assert e["recipe_hash"] == recipe_hash(e["n"], False, [(e["n"], 1.0, 0.0)])
    # The whole list stays in case-number order, the stored entries among the combinations.
    ns = [e["n"] for e in final["combination_steps"]]
    assert ns == sorted(ns)


def test_combinations_stay_lazy(browser_bake, synthetic_deck):
    final = browser_bake[0].manifests[-1]
    combos = combinations_only(final)
    assert sorted(e["n"] for e in combos) == sorted(synthetic_deck.deck.combinations)
    baked = set(final["baked_steps"])
    for e in combos:
        # A combination over a basic case that is not baked can only be made from the records.
        if any(int(t[0]) not in baked for t in e["terms"]):
            assert e["needs_raw"], e
    assert final["lazy_cases"]["cases_prefix"] == "cases/"


def test_a_preliminary_manifest_ships_before_the_fields(browser_bake):
    sink = browser_bake[0]
    order = sink.order
    first_manifest = order.index("fea.manifest.json")
    blobs = [i for i, n in enumerate(order) if n.endswith(".bin") and not n.startswith("fea.mesh.")]
    blobs = [i for i in blobs if not order[i].startswith("fea.beam_solids.") and order[i] != "fea.sin_index.bin"]
    assert blobs, "the bake must ship field blobs"
    assert first_manifest < min(blobs), "the model's manifest must go out before any field"
    assert order.index("fea.mesh.glb") < first_manifest
    assert sink.manifests[0].get("preliminary") is True
    assert sink.manifests[0]["fields"] == []
    assert len(sink.manifests) >= 3, "mesh first, then a manifest per field, then the final one"
    assert "preliminary" not in sink.manifests[-1]
    assert order[-1] == "fea.stamp.json" and order[-2] == "fea.manifest.json"


def test_the_bake_reports_progress_and_heartbeats(browser_bake):
    _, _, progress, fetcher = browser_bake
    assert fetcher.calls > 0
    assert progress[-1] == ("done", 1.0)
    fractions = [f for _, f in progress]
    assert fractions == sorted(fractions)
    stages = [s for s, _ in progress]
    assert any("baking + uploading FEA artefacts" in s for s in stages)


def test_heartbeats_are_throttled_and_keep_the_fraction():
    from ada.cadit.wasm_progress import ConversionProgress

    now = [0.0]
    seen: list[tuple[str, float]] = []
    prog = ConversionProgress(lambda s, f: seen.append((s, f)), clock=lambda: now[0])
    prog("decoding", 0.4)
    prog.heartbeat("1 MB")  # too soon after a real report
    now[0] = 1.5
    prog.heartbeat("2 MB")
    prog.heartbeat("3 MB")  # too soon after the last heartbeat
    now[0] = 3.0
    prog.heartbeat("4 MB")
    assert seen == [("decoding", 0.4), ("decoding (2 MB)", 0.4), ("decoding (4 MB)", 0.4)]


def test_a_heartbeat_or_a_phase_that_knows_how_far_it_has_come_moves_the_bar():
    from ada.cadit.wasm_progress import ConversionProgress

    now = [0.0]
    seen: list[tuple[str, float]] = []
    prog = ConversionProgress(lambda s, f: seen.append((s, f)), clock=lambda: now[0])
    prog("reading", 0.02)
    prog.heartbeat("1 MB", 0.3)  # throttled, but the fraction is kept
    now[0] = 1.5
    prog.heartbeat("2 MB", 0.2)  # lower than before: the bar does not go back
    prog.phase("reading the mesh", 0.7)
    prog.phase("reading the mesh again")  # no fraction: where it is
    assert seen == [
        ("reading", 0.02),
        ("reading (2 MB)", 0.3),
        ("reading the mesh", 0.7),
        ("reading the mesh again", 0.7),
    ]
    assert prog.fraction == 0.7


def test_the_bar_moves_while_the_source_is_read_not_only_while_fields_are_written(browser_bake):
    # Opening a SIN (the walk over its record index), its mesh and its beam solids are nearly
    # all of a large deck's bake; the bar used to sit at 0.02 through all of them.
    progress = browser_bake[2]
    first_field = next(i for i, (s, _) in enumerate(progress) if s.startswith("baking + uploading FEA artefacts"))
    before = progress[:first_field]
    mesh = next(f for s, f in before if s.startswith("reading the mesh"))
    assert mesh == wasm_convert.STREAMED_SIN_MILESTONES["read_mesh_geometry"]
    assert max(f for _, f in before) >= wasm_convert.STREAMED_SIN_MILESTONES["field_specs"]
    assert progress[first_field][1] >= wasm_convert.STREAMED_SIN_FIELDS_FROM


def test_reading_the_source_fills_its_band_by_bytes_read():
    from ada.cadit.wasm_progress import ConversionProgress

    seen: list[float] = []
    now = [0.0]
    prog = ConversionProgress(lambda s, f: seen.append(f), clock=lambda: now[0])

    class _Bytes:
        def size(self):
            return 100

        def fetch(self, offset, length):
            return b"x" * length

    fetcher = wasm_convert._ActivityFetcher(_Bytes(), prog, band=(0.1, 0.5))
    for _ in range(3):
        now[0] += 2.0
        fetcher.fetch(0, 25)
    assert seen == pytest.approx([0.2, 0.3, 0.4])
    now[0] += 2.0
    fetcher.fetch(0, 200)  # past the size (pages read twice): the top of the band, no further
    assert seen[-1] == pytest.approx(0.5)


@pytest.fixture(scope="module")
def step_bake(browser_bake, synthetic_deck):
    final = browser_bake[0].manifests[-1]
    entry = next(e for e in final["combination_steps"] if e.get("stored"))
    sink = _Sink()
    out = json.loads(
        wasm_convert.run_stream(
            "fea_case",
            "sin",
            "glb",
            _FileFetcher(synthetic_deck.deck.path),
            upload=sink,
            manifest=json.dumps(final),
            case=entry["n"],
        )
    )
    return final, entry, sink, out


def test_an_on_request_step_bake_ships_exactly_that_step(step_bake):
    final, entry, sink, out = step_bake
    prefix = f"cases/{case_dir_name(entry)}/"
    assert out["case_dir"] == case_dir_name(entry)
    assert out["already_cached"] is False
    assert all(n.startswith(prefix) for n in sink.order)
    assert sink.order[-1] == prefix + CASE_OVERLAY_NAME, "the overlay goes up last"
    overlay = json.loads(sink.files[prefix + CASE_OVERLAY_NAME])
    assert overlay == out["overlay"]
    assert overlay["kind"] == "fea_case"
    assert overlay["case"]["n"] == entry["n"]
    assert overlay["case"]["recipe_hash"] == entry["recipe_hash"]
    assert overlay["producer"]["tier"] == "raw"
    base_names = {f["name_canonical"] for f in final["fields"] if f.get("category") != "property"}
    assert {f["name_canonical"] for f in overlay["fields"]} == base_names
    for field in overlay["fields"]:
        assert field["n_steps"] == 1
        assert [s["value"] for s in field["steps"]] == [float(entry["n"])]
    # No mesh, no manifest: a case is its blobs and its overlay.
    assert not any(n.endswith(("fea.mesh.glb", "fea.manifest.json")) for n in sink.order)


def test_the_baked_step_matches_the_eager_bake_element_for_element(step_bake, synthetic_deck):
    _, entry, sink, out = step_bake
    eager = synthetic_deck.eager
    fetch = local_stride_fetcher(synthetic_deck.eager_dir)
    prefix = f"cases/{out['case_dir']}/"
    checked = 0
    for field in out["overlay"]["fields"]:
        name = field["name_canonical"]
        efield = next(f for f in eager["fields"] if f["name_canonical"] == name)
        step = next(s["i"] for s in efield["steps"] if s["value"] == entry["n"])
        for b in field.get("per_type") or [{"elem_type": None, "blob": field["blob"]}]:
            bucket = next(x for x in _buckets(eager, efield) if x.elem_type == b["elem_type"])
            want = np.frombuffer(fetch(bucket.blob, step), dtype="<f4")
            data = sink.files[prefix + b["blob"]["url"]]
            got = np.frombuffer(data[b["blob"]["header_bytes"] :], dtype="<f4")
            assert got.tobytes() == want.tobytes(), f"step {entry['n']} {name} {b['elem_type']}"
            checked += 1
    assert checked


def test_the_browser_step_bake_equals_the_servers(step_bake, synthetic_deck, tmp_path):
    """The worker's ``fea_case`` job bakes the same case from the source path: same files."""
    final, entry, sink, out = step_bake
    server = materialise_case_from_source(synthetic_deck.deck.path, final, entry["n"], tmp_path)
    assert server["fields"] == out["overlay"]["fields"]
    prefix = f"cases/{out['case_dir']}/"
    for name, data in sink.files.items():
        if name.endswith(CASE_OVERLAY_NAME):
            continue
        assert (tmp_path / name[len(prefix) :]).read_bytes() == data, name


def test_a_case_the_server_already_holds_is_not_shipped_twice(step_bake, synthetic_deck):
    final, entry, _, _ = step_bake
    sink = _Sink(conflict_prefix="cases/")
    out = json.loads(
        wasm_convert.run_stream(
            "fea_case",
            "sin",
            "glb",
            _FileFetcher(synthetic_deck.deck.path),
            upload=sink,
            manifest=final,
            case=entry["n"],
        )
    )
    assert out["already_cached"] is True
    assert sink.order == []


def test_the_buffered_bake_is_the_streamed_one(browser_bake, synthetic_deck):
    """``run("fea", ...)`` over a staged .sin with ``upload``: the same lazy bake."""
    sink = _Sink()
    json.loads(
        wasm_convert.run("fea", "sin", "glb", str(synthetic_deck.deck.path), src_key="results/deck.sin", upload=sink)
    )
    streamed = browser_bake[0]
    assert sink.order == streamed.order
    assert sink.manifests[0].get("preliminary") is True
    for name, data in streamed.files.items():
        if name == "fea.sin_index.bin":
            continue  # the mmap reader's index and the range reader's are laid out apart
        assert sink.files[name] == data, name


def test_bake_steps_all_bakes_every_stored_case(synthetic_deck):
    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(synthetic_deck.deck.path), upload=sink, bake_steps="all")
    final = sink.manifests[-1]
    assert final["baked_steps"] == _stored(synthetic_deck.deck)
    assert not [e for e in final["combination_steps"] if e.get("stored")]


def test_the_envelope_ignores_stored_entries(browser_bake):
    from ada.fem.results.artefacts.combine import envelope

    sink = browser_bake[0]
    final = sink.manifests[-1]

    def fetch(blob, i):
        start = int(blob["header_bytes"]) + i * int(blob["stride_bytes"])
        return sink.files[blob["url"]][start : start + int(blob["stride_bytes"])]

    field = next(f["name_canonical"] for f in final["fields"] if f.get("category") != "property")
    env = envelope(final, fetch, field)
    stored = {e["n"] for e in final["combination_steps"] if e.get("stored")}
    assert not stored & set(env.cases)


# ── the same bake under real Pyodide (the wasm-parity PR job) ─────────────────────────────────
#
# scripts/testing/pyodide-test/test_pyodide_sin_lazy_bake.js runs both calls under Pyodide on the
# synthetic deck written to ADA_WASM_SIN_LAZY_DECK and leaves every shipped file in
# ADA_WASM_SIN_LAZY_DIR (base/ and case/); this holds them to the native run of the same calls.

_WASM_DIR = os.environ.get("ADA_WASM_SIN_LAZY_DIR")
_WASM_DECK = os.environ.get("ADA_WASM_SIN_LAZY_DECK")


def _blob_values(data: bytes) -> np.ndarray:
    from ada.fem.results.artefacts.formats import (
        BLOB_HEADER_BYTES,
        ELEM_FIELD_HEADER_BYTES,
    )

    header = BLOB_HEADER_BYTES if data[:4] == b"AFBL" else ELEM_FIELD_HEADER_BYTES
    return np.frombuffer(data[header:], dtype="<f4")


@pytest.mark.skipif(not (_WASM_DIR and _WASM_DECK), reason="set ADA_WASM_SIN_LAZY_DIR / ADA_WASM_SIN_LAZY_DECK")
def test_the_pyodide_lazy_bake_matches_the_native_one():
    wasm = pathlib.Path(_WASM_DIR)
    deck = pathlib.Path(_WASM_DECK)
    native = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(deck), upload=native, src_key="results/deck.sin")
    final = native.manifests[-1]
    theirs = json.loads((wasm / "base" / "fea.manifest.json").read_text(encoding="utf-8"))
    assert theirs["baked_steps"] == final["baked_steps"]
    assert theirs["combination_steps"] == final["combination_steps"]
    assert [f["name_canonical"] for f in theirs["fields"]] == [f["name_canonical"] for f in final["fields"]]
    checked = 0
    for name, data in native.files.items():
        if not (name.endswith(".bin") and not name.startswith(("fea.mesh.", "fea.beam_solids."))):
            continue
        if data[:4] not in (b"AFBL", b"AFEL"):
            continue
        got, want = _blob_values((wasm / "base" / name).read_bytes()), _blob_values(data)
        assert np.array_equal(got, want, equal_nan=True), name
        checked += 1
    assert checked

    case = json.loads((wasm / "case.json").read_text())
    sink = _Sink()
    out = json.loads(
        wasm_convert.run_stream(
            "fea_case", "sin", "glb", _FileFetcher(deck), upload=sink, manifest=final, case=int(case["n"])
        )
    )
    assert out["case_dir"] == case["case_dir"]
    prefix = f"cases/{out['case_dir']}/"
    wasm_overlay = json.loads((wasm / "case" / CASE_OVERLAY_NAME).read_text(encoding="utf-8"))
    assert wasm_overlay["fields"] == out["overlay"]["fields"]
    for name, data in sink.files.items():
        if name.endswith(CASE_OVERLAY_NAME):
            continue
        got = _blob_values((wasm / "case" / name[len(prefix) :]).read_bytes())
        assert np.array_equal(got, _blob_values(data), equal_nan=True), name


# ── what a streamed bake fetches ───────────────────────────────────────────────────────────────
#
# A large deck is far bigger than the range source's page cache (256 MB against a few GB), so a
# bake that sweeps the file once per question -- the record index at open, the stored cases, the
# case index (record widths, then first words), a block's widths again before its values -- fetches
# the file several times over: 3.8x on this deck before the record words were kept from the one
# pass that reads them. Scaled down here: 16 KB pages and a cache of a tenth of the file.


class _CountingFetcher(_FileFetcher):
    def __init__(self, path: pathlib.Path) -> None:
        super().__init__(path)
        self.bytes = 0
        self.per_offset: dict[int, int] = {}

    def fetch(self, offset: int, length: int) -> bytes:
        data = super().fetch(offset, length)
        self.bytes += len(data)
        self.per_offset[offset] = self.per_offset.get(offset, 0) + 1
        return data


@pytest.fixture(scope="module")
def large_deck(tmp_path_factory):
    from .synthetic_sin import build_synthetic_deck

    return build_synthetic_deck(
        tmp_path_factory.mktemp("lazy-large") / "deck.SIN", nx=60, ny=40, n_real=6, n_complex=2, n_combinations=10
    )


@pytest.fixture
def small_page_cache(monkeypatch, large_deck):
    from ada.fem.formats.sesam.results import byte_source

    init = byte_source.PagedByteSource.__init__
    cache = large_deck.path.stat().st_size // 10

    def scaled(self, fetcher, page_bits=20, max_resident_bytes=256 << 20):
        init(self, fetcher, page_bits=14, max_resident_bytes=cache)

    monkeypatch.setattr(byte_source.PagedByteSource, "__init__", scaled)


#: The most a streamed bake may fetch, as a multiple of the file: ONE pass over the record index
#: (a word of every record: every page) and then the bytes the bake needs -- the mesh tables,
#: one case's records -- once, and those read with the index pass. 1.12x on this deck; was 3.81x.
MAX_FETCHED_PER_FILE = 1.25


def test_a_streamed_bake_fetches_the_file_about_once(large_deck, small_page_cache):
    size = large_deck.path.stat().st_size
    fetcher = _CountingFetcher(large_deck.path)
    sink = _Sink()
    stages: list[str] = []
    wasm_convert.run_stream("fea", "sin", "glb", fetcher, upload=sink, on_progress=lambda s, f: stages.append(s))
    assert fetcher.bytes <= MAX_FETCHED_PER_FILE * size, f"{fetcher.bytes / size:.2f}x the file"
    # No page is read over and over: once by the index pass, once by the read that needs it.
    assert max(fetcher.per_offset.values()) <= 4
    # What is running is said, not only how much has been read.
    for phase in ("indexing the result records", "reading the mesh", "reading case"):
        assert any(s.startswith(phase) for s in stages), phase

    entry = next(e for e in sink.manifests[-1]["combination_steps"] if e.get("stored"))
    case_fetcher = _CountingFetcher(large_deck.path)
    stages.clear()
    wasm_convert.run_stream(
        "fea_case",
        "sin",
        "glb",
        case_fetcher,
        upload=_Sink(),
        manifest=sink.manifests[-1],
        case=entry["n"],
        on_progress=lambda s, f: stages.append(s),
    )
    assert case_fetcher.bytes <= MAX_FETCHED_PER_FILE * size, f"{case_fetcher.bytes / size:.2f}x the file"
    assert any(s.startswith(f"reading case {entry['n']}") for s in stages)


def test_the_range_source_decodes_what_the_mmap_does(large_deck, small_page_cache):
    """The merged pointer-table read (runs of every table in file order, the cutoff found
    afterwards) and the words it keeps give what the per-block mmap decode gives."""
    from ada.fem.formats.sesam.results.byte_source import (
        FileRangeSource,
        PagedByteSource,
    )
    from ada.fem.formats.sesam.results.sin_reader import SinFile, open_sin

    paged = SinFile(source=PagedByteSource(FileRangeSource(str(large_deck.path))), prefetch_case="first")
    paged.index_cases = True
    with open_sin(str(large_deck.path)) as mapped:
        assert sorted(paged.type_blocks) == sorted(mapped.type_blocks)
        for name, block in mapped.type_blocks.items():
            mine = paged.type_blocks[name]
            assert np.array_equal(mine.pointer_table, block.pointer_table), name
            assert mine.records_start == block.records_start, name
            if name.startswith("RV"):
                assert paged.first_word_values(name) == mapped.first_word_values(name), name
                for case in sorted(paged.first_word_values(name))[:2]:
                    a, b = paged.gather_records(name, where_first_word=case), mapped.gather_records(
                        name, where_first_word=case
                    )
                    assert (a is None) == (b is None), (name, case)
                    if a is not None:
                        assert np.array_equal(a, b, equal_nan=True), (name, case)
                    ra = paged.gather_ragged_records(name, where_first_word=case)
                    rb = mapped.gather_ragged_records(name, where_first_word=case)
                    assert np.array_equal(ra[0], rb[0]) and np.array_equal(ra[1], rb[1], equal_nan=True), (name, case)
            else:
                a, b = paged.gather_records(name), mapped.gather_records(name)
                assert (a is None) == (b is None), name
                if a is not None:
                    assert np.array_equal(a, b, equal_nan=True), name
                assert list(paged.iter_records(name)) == list(mapped.iter_records(name)), name


# ── the persisted record index ─────────────────────────────────────────────────────────────────


def _index_from_bake(sink: _Sink) -> bytes:
    from ada.fem.formats.sesam.results.sin_index import INDEX_NAME

    assert INDEX_NAME in sink.files, "the base bake ships its source's record index"
    assert sink.manifests[-1]["source_index"]["url"] == INDEX_NAME
    return sink.files[INDEX_NAME]


def test_a_reader_opened_from_the_index_reads_what_a_scan_reads(large_deck, small_page_cache):
    from ada.fem.formats.sesam.results.byte_source import PagedByteSource
    from ada.fem.formats.sesam.results.sin_index import open_with_index, read_index
    from ada.fem.formats.sesam.results.sin_reader import open_sin

    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(large_deck.path), upload=sink)
    data = _index_from_bake(sink)
    fetcher = _CountingFetcher(large_deck.path)
    indexed = open_with_index(PagedByteSource(fetcher), read_index(data))
    indexed.index_cases = True
    # Opening it read the identity (head and tail) and the header area -- no block.
    assert fetcher.bytes <= 0.1 * large_deck.path.stat().st_size
    with open_sin(str(large_deck.path)) as mapped:
        assert sorted(indexed.type_blocks) == sorted(mapped.type_blocks)
        for name, block in mapped.type_blocks.items():
            mine = indexed.type_blocks[name]
            assert np.array_equal(mine.pointer_table, block.pointer_table), name
            assert (mine.nfield, mine.dims, mine.records_start) == (block.nfield, block.dims, block.records_start)
            if name.startswith("RV"):
                assert indexed.first_word_values(name) == mapped.first_word_values(name), name
                for case in sorted(mapped.first_word_values(name)):
                    a = indexed.gather_ragged_records(name, where_first_word=case)
                    b = mapped.gather_ragged_records(name, where_first_word=case)
                    assert np.array_equal(a[0], b[0]) and np.array_equal(a[1], b[1], equal_nan=True), (name, case)
            else:
                assert list(indexed.iter_records(name)) == list(mapped.iter_records(name)), name


def test_a_base_bake_given_the_index_opens_from_it_and_ships_it(large_deck, small_page_cache):
    """The browser's base bake, handed the source's record index (built natively from its OPFS
    copy, or a worker's): the SIN is opened from it -- no walk -- the bake is the one a walk
    gives, and the index shipped is the one given, not rebuilt."""
    from ada.fem.formats.sesam.results.sin_index import INDEX_NAME

    walked = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(large_deck.path), upload=walked)
    data = _index_from_bake(walked)

    sink = _Sink()
    fetcher = _CountingFetcher(large_deck.path)
    stages: list[str] = []
    wasm_convert.run_stream(
        "fea", "sin", "glb", fetcher, upload=sink, index=data, on_progress=lambda s, f: stages.append(s)
    )
    assert sink.files[INDEX_NAME] == data
    assert not any(s.startswith("indexing the result records") for s in stages), "no walk"
    assert not any(s.startswith("writing the record index") for s in stages), "not rebuilt"
    # The same bake: the same manifest, the same blobs.
    a, b = walked.manifests[-1], sink.manifests[-1]
    for key in ("fields", "combination_steps", "baked_steps", "source_index", "mesh"):
        assert a.get(key) == b.get(key), key
    for name, blob in walked.files.items():
        if name.endswith(".bin") and name != INDEX_NAME:
            assert sink.files.get(name) == blob, name
    # Without the walk, the file is not read whole: only what the mesh and the first case need.
    assert fetcher.bytes < large_deck.path.stat().st_size


def test_a_base_bake_given_another_sources_index_walks_the_file(large_deck, synthetic_deck):
    from ada.fem.formats.sesam.results.sin_index import INDEX_NAME

    other = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(synthetic_deck.deck.path), upload=other)
    wrong = _index_from_bake(other)
    sink = _Sink()
    stages: list[str] = []
    wasm_convert.run_stream(
        "fea",
        "sin",
        "glb",
        _FileFetcher(large_deck.path),
        upload=sink,
        index=wrong,
        on_progress=lambda s, f: stages.append(s),
    )
    assert any(s.startswith("indexing the result records") for s in stages), "refused: the file is walked"
    assert sink.files[INDEX_NAME] != wrong, "the index shipped is the one the walk built"
    assert sink.manifests[-1]["fields"]


def test_the_worker_bake_writes_the_same_index(large_deck, tmp_path):
    """The worker's bake (from a path, mmap) lists an index a range reader can open."""
    from ada.fem.formats.sesam.results.byte_source import (
        FileRangeSource,
        PagedByteSource,
    )
    from ada.fem.formats.sesam.results.sin_index import (
        INDEX_NAME,
        open_with_index,
        read_index,
    )
    from ada.fem.results.artefacts import bake_fea_artefacts_from_source, read_manifest

    bake = bake_fea_artefacts_from_source(large_deck.path, tmp_path, steps=[large_deck.basics[0]])
    assert read_manifest(bake.manifest_path)["source_index"]["url"] == INDEX_NAME
    sin = open_with_index(
        PagedByteSource(FileRangeSource(str(large_deck.path))), read_index((tmp_path / INDEX_NAME).read_bytes())
    )
    assert sin.type_blocks


def test_an_index_of_another_source_is_refused_and_the_file_scanned(large_deck, synthetic_deck, caplog):
    from ada.fem.formats.sesam.results.byte_source import PagedByteSource
    from ada.fem.formats.sesam.results.read_sin import SinStreamReader
    from ada.fem.formats.sesam.results.sin_index import (
        INDEX_VERSION,
        IndexMismatch,
        open_with_index,
        read_index,
    )

    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(large_deck.path), upload=sink)
    data = _index_from_bake(sink)
    other = PagedByteSource(_FileFetcher(synthetic_deck.deck.path))
    with pytest.raises(IndexMismatch):
        open_with_index(other, read_index(data))
    # A changed source of the same size: its head digest differs.
    changed = bytearray(large_deck.path.read_bytes())
    changed[100] ^= 0xFF

    class _Bytes:
        def size(self):
            return len(changed)

        def fetch(self, o, n):
            return bytes(changed[o : o + n])

    with pytest.raises(IndexMismatch):
        open_with_index(PagedByteSource(_Bytes()), read_index(data))
    # Another format version is not read.
    bumped = data[:4] + (INDEX_VERSION + 1).to_bytes(4, "little") + data[8:]
    with pytest.raises(IndexMismatch):
        read_index(bumped)
    # The reader logs it and scans instead.
    with SinStreamReader(other, index=read_index(data)) as reader:
        assert reader.stored_steps() == sorted(synthetic_deck.deck.basics + synthetic_deck.deck.complex_basics)


#: The most a lazy case bake may fetch with the index, as a multiple of the file: the case's
#: own records (an eighth of this deck's result records) and the identity and header pages.
MAX_INDEXED_CASE_PER_FILE = 0.35


def test_a_lazy_case_with_the_index_reads_only_that_case(large_deck, small_page_cache):
    size = large_deck.path.stat().st_size
    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _FileFetcher(large_deck.path), upload=sink)
    data = _index_from_bake(sink)
    final = sink.manifests[-1]
    entry = next(e for e in final["combination_steps"] if e.get("stored"))
    with_index = _CountingFetcher(large_deck.path)
    case_sink = _Sink()
    out = json.loads(
        wasm_convert.run_stream(
            "fea_case", "sin", "glb", with_index, upload=case_sink, manifest=final, case=entry["n"], index=data
        )
    )
    assert with_index.bytes <= MAX_INDEXED_CASE_PER_FILE * size, f"{with_index.bytes / size:.2f}x the file"
    # The same files as without the index.
    plain_sink = _Sink()
    wasm_convert.run_stream(
        "fea_case", "sin", "glb", _FileFetcher(large_deck.path), upload=plain_sink, manifest=final, case=entry["n"]
    )
    assert case_sink.order == plain_sink.order
    for name, blob in plain_sink.files.items():
        assert case_sink.files[name] == blob, name
    assert out["overlay"]["case"]["n"] == entry["n"]


def test_a_path_upload_ships_a_large_file_without_reading_it(tmp_path, monkeypatch):
    """The browser's upload takes the artefact's path (it reads MEMFS on the JS side):
    a blob of hundreds of MB is never read into Python, let alone converted."""
    import builtins

    big = tmp_path / "fea.big.bin"
    with open(big, "wb") as fh:
        fh.truncate(400 << 20)
    seen: list[tuple[str, int]] = []

    def upload(name, path):
        seen.append((name, pathlib.Path(path).stat().st_size))
        return True

    upload.takes_path = True
    real_open = builtins.open

    def guarded(file, *a, **k):
        if pathlib.Path(str(file)) == big:
            raise AssertionError("the blob was read in Python")
        return real_open(file, *a, **k)

    monkeypatch.setattr(builtins, "open", guarded)
    shipper = wasm_convert._Shipper(upload)
    shipper.ship(big)
    assert seen == [("fea.big.bin", 400 << 20)]
    assert shipper.bytes == 400 << 20 and not big.exists()


def test_a_kept_session_bakes_cases_without_opening_the_source_again(large_deck, small_page_cache):
    """The browser keeps the base bake's reader open (``session``); each case baked from it
    then reads only its own records, and is the same case a fresh open bakes."""
    try:
        sink = _Sink()
        wasm_convert.run_stream(
            "fea", "sin", "glb", _FileFetcher(large_deck.path), upload=sink, src_key="d", session=True
        )
        final = sink.manifests[-1]
        stored = [e for e in final["combination_steps"] if e.get("stored")]
        assert wasm_convert._SESSION.get("reader") is not None
        for entry in stored[:3]:
            kept_fetch = _CountingFetcher(large_deck.path)
            kept = _Sink()
            wasm_convert.run_stream(
                "fea_case",
                "sin",
                "glb",
                kept_fetch,
                upload=kept,
                manifest=final,
                case=entry["n"],
                src_key="d",
                session=True,
            )
            fresh = _Sink()
            wasm_convert.run_stream(
                "fea_case", "sin", "glb", _FileFetcher(large_deck.path), upload=fresh, manifest=final, case=entry["n"]
            )
            assert kept.order == fresh.order
            for name, blob in fresh.files.items():
                assert kept.files[name] == blob, name
            # Not the record index again, nor the mesh: the case's records.
            assert kept_fetch.bytes <= MAX_INDEXED_CASE_PER_FILE * large_deck.path.stat().st_size
    finally:
        wasm_convert.close_session()
    assert not wasm_convert._SESSION


def test_a_kept_session_is_not_used_for_a_source_replaced_by_one_of_the_same_size(large_deck, small_page_cache):
    """The version (``session``: the source's ETag) tells the two apart; the size does not."""
    prog = wasm_convert.ConversionProgress(lambda *_: None)
    same_size = _FileFetcher(large_deck.path)
    try:
        wasm_convert.run_stream("fea", "sin", "glb", same_size, upload=_Sink(), src_key="d", session="v1")
        assert wasm_convert._session_reader("d", same_size, prog, "v1") is not None
        assert wasm_convert._session_reader("d", same_size, prog, "v2") is None
    finally:
        wasm_convert.close_session()


def test_the_background_pass_holds_one_case_at_a_time_in_a_bounded_heap(large_deck):
    """The background pass bakes every remaining stored case from one kept reader, one case
    per job (k = 1): its page cache never holds more than the browser's cap, and no case's
    records outlive its job -- so the heap a long pass needs is the base bake's, not that
    plus one case per case baked."""
    try:
        sink = _Sink()
        wasm_convert.run_stream(
            "fea", "sin", "glb", _FileFetcher(large_deck.path), upload=sink, src_key="d", session=True
        )
        final = sink.manifests[-1]
        reader = wasm_convert._SESSION["reader"]
        source = reader.sin.source
        assert source._max_pages * source.page_size <= wasm_convert.BROWSER_PAGE_CACHE_BYTES
        for entry in [e for e in final["combination_steps"] if e.get("stored")]:
            wasm_convert.run_stream(
                "fea_case",
                "sin",
                "glb",
                _FileFetcher(large_deck.path),
                upload=_Sink(),
                manifest=final,
                case=entry["n"],
                src_key="d",
                session=True,
            )
            assert wasm_convert._SESSION["reader"] is reader
            assert len(source._cache) <= source._max_pages
            # What the case decoded is dropped with its job.
            assert reader._rep is None and reader._step_cache is None
            assert not getattr(reader.sin, "_case_cache", None)
    finally:
        wasm_convert.close_session()
