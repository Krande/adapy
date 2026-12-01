"""A base bake opened from the record index reads a fraction of the file, and the index says which.

``sin_index.prefetch_ranges`` plans, from the index alone, the pages a base bake opened from it
reads (the model tables and the first stored case): the browser downloads those in parallel
before the bake starts, instead of the whole file -- or the bake fetching them one page at a
time. Held here against a synthetic deck: the plan names (nearly) every page the bake reads, not
many it does not, and a small part of the file.
"""

from __future__ import annotations

import json

import pytest

from ada.cadit import wasm_convert
from ada.fem.formats.sesam.results import byte_source
from ada.fem.formats.sesam.results.sin_index import (
    prefetch_ranges,
    read_index,
    stored_cases,
)

#: The page of these tests: small, so a small deck has many.
PAGE_BITS = 14
PAGE = 1 << PAGE_BITS


class _PageFetcher:
    def __init__(self, data: bytes) -> None:
        self._data = data
        self.pages: set[int] = set()
        self.bytes = 0

    def size(self) -> int:
        return len(self._data)

    def fetch(self, offset: int, length: int) -> bytes:
        self.bytes += length
        self.pages.update(range(offset // PAGE, (offset + length - 1) // PAGE + 1))
        return self._data[offset : offset + length]

    def close(self) -> None:
        pass


class _Sink:
    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}

    def __call__(self, name, data):
        self.files[name] = bytes(data)
        return None


@pytest.fixture(scope="module")
def deck(tmp_path_factory):
    from .synthetic_sin import build_synthetic_deck

    d = build_synthetic_deck(
        tmp_path_factory.mktemp("prefetch") / "deck.SIN", nx=40, ny=30, n_real=12, n_complex=0, n_combinations=6
    )
    return d.path.read_bytes()


@pytest.fixture
def small_pages(monkeypatch):
    init = byte_source.PagedByteSource.__init__

    def scaled(self, fetcher, page_bits=20, max_resident_bytes=256 << 20):
        init(self, fetcher, page_bits=PAGE_BITS, max_resident_bytes=max_resident_bytes)

    monkeypatch.setattr(byte_source.PagedByteSource, "__init__", scaled)


def test_the_plan_names_the_pages_a_base_bake_opened_from_the_index_reads(deck, small_pages):
    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _PageFetcher(deck), upload=sink)
    index = sink.files["fea.sin_index.bin"]
    fetcher = _PageFetcher(deck)
    wasm_convert.run_stream("fea", "sin", "glb", fetcher, upload=_Sink(), index=index)
    n_pages = (len(deck) + PAGE - 1) // PAGE
    # The identity check's first and last 64 KiB are read whatever the plan.
    identity = set(range(0, (64 << 10) // PAGE)) | set(range((len(deck) - (64 << 10)) // PAGE, n_pages))
    read = fetcher.pages - identity

    plan = prefetch_ranges(index, page=PAGE)
    planned = {p for a, b in plan for p in range(a // PAGE, (b - 1) // PAGE + 1)}
    assert plan == sorted(plan) and all(a % PAGE == 0 and b > a for a, b in plan)
    assert all(b1 < a2 for (_, b1), (a2, _) in zip(plan, plan[1:])), "runs are merged"
    missed = read - planned
    assert len(missed) <= max(1, len(read) // 20), f"{len(missed)} of {len(read)} pages read are not planned"
    assert len(planned - read) <= len(read) // 2 + 2, "the plan fetches about what the bake reads"
    # A small part of the file: the model and one case of twelve.
    assert sum(b - a for a, b in plan) < 0.35 * len(deck)


def test_the_plan_reads_one_case(deck):
    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _PageFetcher(deck), upload=sink)
    index = sink.files["fea.sin_index.bin"]
    cases = stored_cases(read_index(index))
    assert len(cases) == 12
    first = prefetch_ranges(index, page=PAGE)
    assert first == prefetch_ranges(index, case=cases[0], page=PAGE)
    model_only = prefetch_ranges(index, case=None, page=PAGE)
    last = prefetch_ranges(index, case=cases[-1], page=PAGE)

    def size(plan):
        return sum(b - a for a, b in plan)

    assert size(model_only) < size(first)
    # Another case costs about what the first does.
    assert abs(size(last) - size(first)) < 0.5 * size(first)
    # Nothing is planned of a case the deck does not store.
    assert prefetch_ranges(index, case=99999, page=PAGE) == model_only


def test_a_page_and_a_source_size_bound_the_plan(deck):
    sink = _Sink()
    wasm_convert.run_stream("fea", "sin", "glb", _PageFetcher(deck), upload=sink)
    index = sink.files["fea.sin_index.bin"]
    meta = json.loads(index[12 : 12 + int.from_bytes(index[8:12], "little")])
    for page in (1 << 12, 1 << 20):
        plan = prefetch_ranges(index, page=page)
        assert plan and plan[-1][1] <= meta["identity"]["size"]
