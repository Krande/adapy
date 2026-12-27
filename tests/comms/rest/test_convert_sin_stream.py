"""SIN range-stream conversion — ``convert(..., source_uri=...)``.

The worker skips the full download of a ``.sin`` deck and hands the child a
presigned GET URL instead; the SIN reader (``open_sin``) then range-fetches
pages of the deck straight from object storage. This exercises that plumbing
end-to-end against a local range-capable HTTP server: the streamed conversion
must be byte-identical to the plain local-file conversion, with ``src_path``
reduced to an empty suffix-only stub (exactly what the worker passes).

Fixture is the cantilever shell static analysis SIN (see
``tests/core/fem/formats/sesam/test_read_sin.py``).
"""

from __future__ import annotations

import pathlib
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from ada.core.file_system import new_temp_path

from .stored_results import record_result  # noqa: E402

SIN_PATH = pathlib.Path(__file__).resolve().parents[3] / (
    "files/fem_files/cantilever/sesam/static/shell/STATIC_SHELL_CANTILEVER_SESAMR1.SIN"
)


class _RangeHandler(BaseHTTPRequestHandler):
    """Minimal Range-GET file server (stdlib http.server has no Range support)."""

    def log_message(self, *args):  # noqa: D102 — silence per-request stderr noise
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(SIN_PATH.stat().st_size))
        self.send_header("Accept-Ranges", "bytes")
        self.end_headers()

    def do_GET(self):
        size = SIN_PATH.stat().st_size
        m = re.match(r"bytes=(\d+)-(\d+)?", self.headers.get("Range") or "")
        data = SIN_PATH.read_bytes()
        if m is None:
            self.send_response(200)
            self.send_header("Content-Length", str(size))
            self.end_headers()
            self.wfile.write(data)
            return
        start = int(m.group(1))
        end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
        self.send_response(206)
        self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        self.wfile.write(data[start : end + 1])


@pytest.fixture
def range_server_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/{SIN_PATH.name}"
    server.shutdown()
    thread.join(timeout=5)


def test_sin_source_uri_streams_byte_identical(range_server_url):
    """convert() with source_uri range-fetches the deck; output matches the
    local-file conversion byte-for-byte and src_path stays an empty stub."""
    from ada.comms.rest.converter import convert, result_bytes

    key = f"fem/sin/{SIN_PATH.name}"
    local = result_bytes(convert(SIN_PATH, key, "glb"))

    stub = new_temp_path(suffix=SIN_PATH.suffix)
    try:
        streamed = result_bytes(convert(stub, key, "glb", source_uri=range_server_url))
        assert stub.stat().st_size == 0
    finally:
        stub.unlink()

    assert streamed[:4] == b"glTF"
    assert streamed == local


def test_sin_source_uri_ignored_for_sif(tmp_path):
    """A handler that doesn't honour source_uri must still work when it's
    passed — the kwarg is forwarded to every handler for the (from, to) pair,
    and only the SIN branch consumes it."""
    from ada.comms.rest.converter import UnsupportedFormat, convert

    # .sin -> non-glb has no registration; source_uri must not change that.
    stub = tmp_path / "deck.SIN"
    stub.touch()
    with pytest.raises(UnsupportedFormat):
        convert(stub, "fem/sin/deck.SIN", "ifc", source_uri="http://127.0.0.1:1/never-hit")


# ── A generated deck: one read of the file, and its record index ─────────────
#
# The conversion opens the SIN once -- the step and field are picked from the open file and
# the step read from it -- so over a range source each byte is fetched at most once (it was
# fetched twice: once to pick, once to read). With the source's record index, the pointer
# tables are not read at all; a cold remote read writes the index for the next one.

#: Small pages, so a small deck spans many and a second walk of it shows.
_PAGE_BITS = 14


@pytest.fixture(scope="module")
def generated_sin(tmp_path_factory) -> pathlib.Path:
    from tests.core.fem.results.lazy_cases.synthetic_sin import build_synthetic_deck

    root = tmp_path_factory.mktemp("sin-once")
    return build_synthetic_deck(root / "deck.SIN", nx=40, ny=30, n_real=12, n_complex=0, n_combinations=6).path


@pytest.fixture
def small_pages(monkeypatch):
    from ada.fem.formats.sesam.results import byte_source

    init = byte_source.PagedByteSource.__init__

    def scaled(self, fetcher, page_bits=20, max_resident_bytes=256 << 20):
        init(self, fetcher, page_bits=_PAGE_BITS, max_resident_bytes=max_resident_bytes)

    monkeypatch.setattr(byte_source.PagedByteSource, "__init__", scaled)


class _Served:
    """A file behind a Range-GET server that records every range it is asked for."""

    def __init__(self, path: pathlib.Path) -> None:
        self.data = path.read_bytes()
        self.name = path.name
        self.ranges: list[tuple[int, int]] = []

    def fetched(self) -> list[tuple[int, int]]:
        """``[start, end)`` of every read, less the size probe (``bytes=0-0``)."""
        return [r for r in self.ranges if r != (0, 1)]


@pytest.fixture
def served_sin(generated_sin):
    served = _Served(generated_sin)

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            size = len(served.data)
            m = re.match(r"bytes=(\d+)-(\d+)?", self.headers.get("Range") or "")
            start = int(m.group(1))
            end = min(int(m.group(2)) if m.group(2) else size - 1, size - 1)
            served.ranges.append((start, end + 1))
            self.send_response(206)
            self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.send_header("Content-Length", str(end - start + 1))
            self.end_headers()
            self.wfile.write(served.data[start : end + 1])

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    served.url = f"http://127.0.0.1:{server.server_address[1]}/{generated_sin.name}"
    yield served
    server.shutdown()
    thread.join(timeout=5)


def _two_open_glb(path: pathlib.Path, out: pathlib.Path) -> bytes:
    """The GLB the converter wrote when it opened the SIN twice: the metadata from one open
    (its first step and RV* card), the step from another, the card remapped to the first
    field the result has."""
    from ada.fem.formats.sesam.results.read_sin import read_sin_file, read_sin_metadata

    meta = read_sin_metadata(path)
    step, field = meta.steps[0], meta.fields[0]
    result = read_sin_file(path, step=int(step))
    available = result.get_results_grouped_by_field_value()
    if field not in available:
        field = next(iter(available))
    result.to_gltf(out, step=int(step), field=field)
    return out.read_bytes()


def _convert_remote(served, tmp_path, **kw) -> bytes:
    from ada.comms.rest.converter import convert, result_bytes

    stub = tmp_path / f"stub-{len(served.ranges)}.SIN"
    stub.touch()
    return result_bytes(convert(stub, f"fem/sin/{served.name}", "glb", source_uri=served.url, **kw))


def test_a_remote_sin_is_fetched_once(served_sin, small_pages, tmp_path, generated_sin):
    glb = _convert_remote(served_sin, tmp_path)
    ranges = served_sin.fetched()
    assert ranges
    seen = bytearray(len(served_sin.data))
    for start, end in ranges:
        assert max(seen[start:end]) == 0, f"bytes {start}-{end} fetched twice"
        seen[start:end] = b"\x01" * (end - start)
    assert sum(end - start for start, end in ranges) <= len(served_sin.data)
    assert glb == _two_open_glb(generated_sin, tmp_path / "two-open.glb")


def test_a_cold_remote_read_writes_the_index_and_the_next_read_walks_no_pointer_table(
    served_sin, small_pages, tmp_path, monkeypatch, generated_sin
):
    from ada.fem.formats.sesam.results import sin_reader
    from ada.fem.formats.sesam.results.sin_index import read_index

    reference = _two_open_glb(generated_sin, tmp_path / "two-open.glb")
    index = tmp_path / "deck.sin_index.bin"
    cold = _convert_remote(served_sin, tmp_path, sin_index_out=index)
    cold_bytes = sum(end - start for start, end in served_sin.fetched())
    # Writing the index (after the GLB, from what the read kept) fetches nothing again.
    seen = bytearray(len(served_sin.data))
    for start, end in served_sin.fetched():
        assert max(seen[start:end]) == 0, f"bytes {start}-{end} fetched twice"
        seen[start:end] = b"\x01" * (end - start)
    assert read_index(index.read_bytes()).meta["identity"]["size"] == len(served_sin.data)

    def no_walk(*a, **kw):
        raise AssertionError("a pointer table was read although the index was given")

    monkeypatch.setattr(sin_reader, "_read_pointer_tables", no_walk)
    monkeypatch.setattr(sin_reader.SinFile, "_decode_super_element", no_walk)
    served_sin.ranges.clear()
    again = tmp_path / "again.sin_index.bin"
    warm = _convert_remote(served_sin, tmp_path, sin_index_path=index, sin_index_out=again)
    warm_bytes = sum(end - start for start, end in served_sin.fetched())

    assert warm == cold == reference
    assert not again.exists()  # opened from the index: nothing new to write
    assert warm_bytes < cold_bytes / 2


def test_an_index_of_another_source_is_scanned_past_and_written_again(served_sin, tmp_path):
    from ada.fem.formats.sesam.results.sin_index import build_index, read_index
    from ada.fem.formats.sesam.results.sin_reader import open_sin

    stale = tmp_path / "stale.sin_index.bin"
    with open_sin(str(SIN_PATH)) as other:
        stale.write_bytes(build_index(other))
    fresh = tmp_path / "fresh.sin_index.bin"
    glb = _convert_remote(served_sin, tmp_path, sin_index_path=stale, sin_index_out=fresh)
    assert glb[:4] == b"glTF"
    assert read_index(fresh.read_bytes()).meta["identity"]["size"] == len(served_sin.data)


def test_an_index_that_cannot_be_written_does_not_fail_the_conversion(served_sin, tmp_path, monkeypatch):
    from ada.fem.formats.sesam.results import sin_index

    def broken(sin):
        raise RuntimeError("no index today")

    monkeypatch.setattr(sin_index, "build_index", broken)
    out = tmp_path / "never.sin_index.bin"
    glb = _convert_remote(served_sin, tmp_path, sin_index_out=out)
    assert glb[:4] == b"glTF"
    assert not out.exists()


def test_a_local_sin_is_not_indexed_by_the_conversion(tmp_path, generated_sin):
    """The index is written for a remote read only: a local file is mapped, and scanning it
    again is cheap."""
    from ada.comms.rest.converter import convert, result_bytes

    out = tmp_path / "local.sin_index.bin"
    glb = result_bytes(convert(generated_sin, "fem/sin/deck.SIN", "glb", sin_index_out=out))
    assert glb == _two_open_glb(generated_sin, tmp_path / "two-open.glb")
    assert not out.exists()


# ── The worker: fetch the stored index, store the one a cold read wrote ─────


def _storage(tmp_path):
    from obstore.store import LocalStore

    from ada.comms.rest.scope import Scope
    from ada.comms.rest.storage import Storage

    return Storage(LocalStore(str(tmp_path / "store")), prefix=""), Scope.shared()


def _job(target="glb", key="fem/deck.SIN", job_id="job-sin"):
    from ada.comms.rest.queue import Job

    return Job(job_id=job_id, source_key=key, derived_key=f"_derived/{key}.glb", status="queued", target_format=target)


@pytest.mark.asyncio
async def test_the_worker_hands_the_converter_the_stored_index(tmp_path):
    from ada.comms.rest.worker.blobs import sin_index_files

    (tmp_path / "store").mkdir()
    storage, scope = _storage(tmp_path)
    src = tmp_path / "job" / "source.sin"
    src.parent.mkdir()
    job = _job()

    assert await sin_index_files(storage, scope, job, src, None) == (None, None)
    await storage.put_bytes(scope, "fem/deck.SIN", b"deck")
    index_in, index_out = await sin_index_files(storage, scope, job, src, "http://store/deck.SIN")
    assert index_in is None and index_out is not None and index_out.parent == src.parent

    index_key = "_derived/fem/deck.SIN.fea/fea.sin_index.bin"
    await storage.put_bytes(scope, index_key, b"ASIX-stored")
    await record_result(storage, scope, "fem/deck.SIN", index_key)
    index_in, index_out = await sin_index_files(storage, scope, job, src, None)
    assert index_in.read_bytes() == b"ASIX-stored" and index_out is None
    # Not a SIN -> glb job: nothing.
    assert await sin_index_files(storage, scope, _job(target="fea_artefacts"), src, "u") == (None, None)


@pytest.mark.asyncio
async def test_the_worker_stores_the_index_a_cold_read_wrote(tmp_path):
    from ada.comms.rest.worker.blobs import store_sin_index

    (tmp_path / "store").mkdir()
    storage, scope = _storage(tmp_path)
    written = tmp_path / "scanned.sin_index.bin"
    await store_sin_index(storage, scope, _job(), written)  # nothing written: nothing stored
    assert not await storage.exists(scope, "_derived/fem/deck.SIN.fea/fea.sin_index.bin")
    written.write_bytes(b"ASIX-new")
    await store_sin_index(storage, scope, _job(), written)
    assert await storage.get_bytes(scope, "_derived/fem/deck.SIN.fea/fea.sin_index.bin") == b"ASIX-new"


class _Queue:
    def __init__(self, *jobs) -> None:
        self.jobs = {j.job_id: j for j in jobs}
        self.updates: list[dict] = []

    async def get(self, job_id):
        return self.jobs.get(job_id)

    async def update(self, job_id, **kw):
        self.updates.append(kw)


@pytest.mark.asyncio
async def test_a_worker_job_indexes_a_remote_sin_once_and_reads_it_from_the_index_after(
    tmp_path, served_sin, monkeypatch
):
    """A SIN -> glb job over a range source: the first writes the record index where the bake's
    goes, the second opens the source from it and fetches a fraction of the bytes."""
    from ada.comms.rest.worker import _process_one, blobs
    from ada.fem.formats.sesam.results.sin_index import read_index

    (tmp_path / "store").mkdir()
    storage, scope = _storage(tmp_path)
    key = "fem/deck.SIN"
    await storage.put_bytes(scope, key, served_sin.data)

    async def presigned(storage_, scope_, source_key):
        return served_sin.url

    monkeypatch.setattr(blobs, "_try_sin_stream_uri", presigned)
    index_key = "_derived/fem/deck.SIN.fea/fea.sin_index.bin"

    first = _job(key=key, job_id="job-1")
    queue = _Queue(first)
    await _process_one(first.job_id, queue, storage, None, None)
    assert queue.updates[-1]["status"] == "done", queue.updates
    cold = sum(end - start for start, end in served_sin.fetched())
    assert read_index(await storage.get_bytes(scope, index_key)).meta["identity"]["size"] == len(served_sin.data)
    glb_cold = await storage.get_bytes(scope, first.derived_key)

    served_sin.ranges.clear()
    second = _job(key=key, job_id="job-2")
    queue = _Queue(second)
    await _process_one(second.job_id, queue, storage, None, None)
    assert queue.updates[-1]["status"] == "done", queue.updates
    warm = sum(end - start for start, end in served_sin.fetched())
    assert warm < cold / 2
    assert await storage.get_bytes(scope, second.derived_key) == glb_cold


def test_the_index_is_built_after_the_glb_with_the_result_freed(served_sin, tmp_path, monkeypatch, generated_sin):
    """Peak = the larger of the read and the index, not their sum: no result is alive when the
    index is built."""
    import gc

    from ada.fem.formats.sesam.results import sin_index
    from ada.fem.results.common import FEAResult

    real_index, real_glb = sin_index.build_index, FEAResult.to_gltf
    events: list[str] = []
    alive: list[int] = []

    def watched_index(sin, **kw):
        events.append("index")
        gc.collect()
        alive.append(sum(isinstance(o, FEAResult) for o in gc.get_objects()))
        return real_index(sin, **kw)

    def watched_glb(self, *a, **kw):
        events.append("glb")
        return real_glb(self, *a, **kw)

    monkeypatch.setattr(sin_index, "build_index", watched_index)
    monkeypatch.setattr(FEAResult, "to_gltf", watched_glb)
    out = tmp_path / "after.sin_index.bin"
    glb = _convert_remote(served_sin, tmp_path, sin_index_out=out)
    assert events == ["glb", "index"]
    assert alive == [0]
    assert out.is_file() and glb == _two_open_glb(generated_sin, tmp_path / "two-open.glb")


def test_no_index_is_written_for_superelements_the_read_did_not_decode(tmp_path):
    """Indexing would decode them for the index alone (over a range source, another pass): the
    conversion leaves the index to a bake."""
    from tests.core.fem.formats.sesam.sin_assembly import write_assembly_sin

    from ada.comms.rest.converters.fea import _write_sin_index
    from ada.fem.formats.sesam.results.sin_reader import open_sin

    assembly = write_assembly_sin(tmp_path / "assembly.SIN")
    out = tmp_path / "assembly.sin_index.bin"
    with open_sin(str(assembly), super_element="SEL10.IND1") as sin:
        decoded = set(sin.super_elements)
        _write_sin_index(sin, out)
        assert set(sin.super_elements) == decoded
    assert not out.exists()
