"""Reading a large SIN over HTTP in ranged pieces: memory and bytes fetched stay bounded.

The pointer tables of a range-streamed SIN are read in one pass over the file for all
tables together, keeping each result record's case word (for the case index). That pass
must cost about the pointer tables themselves, not several arrays per slot held for
every table at once, and must read the file once, not once per table.
"""

from __future__ import annotations

import gc
import http.server
import threading
import tracemalloc

import numpy as np
import pytest

from ada.fem.formats.sesam.results.sin_reader import open_sin

from .large_sin import write_large_deck

# Page cache of the ranged source in the test (open_sin's max_resident_mb).
CACHE_MB = 8


@pytest.fixture(scope="module")
def deck(tmp_path_factory):
    # About 2 M result pointers (and a 0.2 GB file): many cases over a small mesh, the
    # shape of deck whose pointer tables dwarf its mesh.
    return write_large_deck(tmp_path_factory.mktemp("sin") / "plate.sin", nx=40, ny=30, n_cases=800)


@pytest.fixture(scope="module")
def served(deck):
    """``(url, counters)``: the deck over HTTP ``Range`` GETs, bytes served counted."""
    path = deck.path
    size = path.stat().st_size
    counters = {"bytes": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            lo_s, _, hi_s = self.headers["Range"].split("=", 1)[1].partition("-")
            lo, hi = int(lo_s), min(int(hi_s), size - 1)
            with open(path, "rb") as fh:
                fh.seek(lo)
                body = fh.read(hi - lo + 1)
            counters["bytes"] += len(body)
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {lo}-{hi}/{size}")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}/{path.name}", counters
    srv.shutdown()
    srv.server_close()


def _traced(fn):
    """``(result, peak bytes above the start)`` of ``fn()`` under tracemalloc."""
    gc.collect()
    tracemalloc.start()
    try:
        base = tracemalloc.get_traced_memory()[0]
        out = fn()
        return out, tracemalloc.get_traced_memory()[1] - base
    finally:
        tracemalloc.stop()


def test_ranged_open_memory_and_fetch_are_bounded(deck, served):
    url, counters = served
    size = deck.path.stat().st_size
    counters["bytes"] = 0
    sin, peak = _traced(lambda: open_sin(url, max_resident_mb=CACHE_MB))
    try:
        # Every record found (and the zero slot a 1-based table starts with).
        rv_slots = sorted(b.pointer_table.size for n, b in sin.type_blocks.items() if n.startswith("RV"))
        assert rv_slots == sorted([deck.n_nodes * deck.n_cases + 1, deck.n_elements * deck.n_cases + 1])
        # What stays is the pointer tables (int64) and the case index (an int32 pointer and
        # a uint16 width per record): 14 B a slot. The pass itself may add a first word and an
        # NFIELD per slot while it walks, and a few transient arrays per table as it builds
        # each one; the cache adds its pages. It used to peak at several times this.
        per_slot = (peak - (CACHE_MB << 20)) / deck.result_slots
        assert per_slot < 32, f"{per_slot:.1f} B per result pointer (peak {peak / 1e6:.0f} MB)"
        # One pass over the file, not one per table.
        assert counters["bytes"] <= 1.05 * size, f"fetched {counters['bytes'] / size:.2f}x the file"
    finally:
        sin.close()


def test_ranged_step_read_matches_local_file(deck, served):
    from ada.fem.formats.sesam.results.read_sin import read_sin_file

    url, counters = served
    size = deck.path.stat().st_size
    step = deck.n_cases // 2
    counters["bytes"] = 0
    remote = read_sin_file(url, step=step)
    # The pointer pass reads the file once; the step's records are then read again (they
    # left the cache long ago): about one case's share of the file on top.
    assert counters["bytes"] <= 1.05 * size + 4 * size / deck.n_cases
    local = read_sin_file(str(deck.path), step=step)
    by_key = {(f.name, int(f.step)): f for f in local.results}
    assert {(f.name, int(f.step)) for f in remote.results} == set(by_key)
    for field in remote.results:
        np.testing.assert_array_equal(
            np.asarray(field.values), np.asarray(by_key[(field.name, int(field.step))].values)
        )
    assert {int(f.step) for f in remote.results} == {step}
