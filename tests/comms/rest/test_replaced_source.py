"""A file replaced under the same name: every route that hands out a stored result converts it again,
and an unchanged one is converted once.

The routes and the worker's pipeline (``_process_one``) are the real ones over a real store; only the
converters are stand-ins whose output names the bytes they read. Each test runs on a filesystem store
and on an S3-like one, whose times have whole seconds only and whose moves are copies."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import pathlib
import re
import tempfile
import threading
from types import SimpleNamespace

import pytest

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-replaced-source-"))

from fastapi.testclient import TestClient  # noqa: E402
from obstore.store import LocalStore, MemoryStore  # noqa: E402

from ada.comms.rest import derived_cache as dc  # noqa: E402
from ada.comms.rest import source_cache, subprocess_convert  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.converter import (  # noqa: E402
    EXPECTED_FEA_BAKE_VERSION,
    fea_artefact_manifest_key_for,
)
from ada.comms.rest.formats import convert as convert_format  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402
from ada.comms.rest.source_cache import SourceBlobCache  # noqa: E402
from ada.comms.rest.storage import Storage  # noqa: E402
from ada.comms.rest.subprocess_convert import IsolatedConvertResult  # noqa: E402
from ada.comms.rest.worker import process as process_module  # noqa: E402

from .test_admin_move_to_folder import _settings  # noqa: E402
from .test_worker_redelivery import _queue  # noqa: E402

SCOPE = Scope.shared()
STEP, SIN, RMED = "models/frame.step", "models/deck.SIN", "models/deck.rmed"


class _WholeSeconds(Storage):
    """An S3-like store: ``last_modified`` in whole seconds."""

    async def head(self, scope, key):
        head = await super().head(scope, key)
        return head and {**head, "last_modified": re.sub(r"\.\d+", "", head["last_modified"])}


class _Jobs:
    """Runs each job at once through the worker's own pipeline."""

    def __init__(self, storage) -> None:
        self.storage, self.requests, self.stages = storage, [], []
        self.queue, _ = _queue()
        self.queue._cfg = dataclasses.replace(self.queue._cfg, url="nats://not-dialled")

    def supports(self, feature: str) -> bool:
        return True

    def require(self, feature: str) -> None:
        return None

    def inprocess(self, job_id: str):
        return None

    async def submit(self, req, *, before_dispatch=None):
        self.requests.append(req)
        job = await self.queue.enqueue(
            req.source_key,
            req.target_format,
            derived_key=req.derived_key,
            force_rebuild=req.force_rebuild,
            step=req.step,
            field=req.field_name,
            publish=False,
        )
        await self.run(job.job_id)
        done = await self.queue.get(job.job_id)
        payload = {"job_id": job.job_id, "derived_key": job.derived_key, "status": done.status, "error": done.error}
        return SimpleNamespace(
            job_id=job.job_id, status=done.status, progress=1.0, stage=done.stage, payload=payload, run_on=None
        )

    async def run(self, job_id: str) -> None:
        await process_module._process_one(job_id, self.queue, self.storage, None, None)
        self.stages.append((await self.queue.get(job_id)).stage)


class _World:
    def __init__(self, client: TestClient, storage: Storage, jobs: _Jobs) -> None:
        self.client, self.storage, self.jobs = client, storage, jobs
        #: What the stand-in converters read, one entry a run; ``during`` runs in the middle of one.
        self.read: list[bytes] = []
        self.during: list = []
        self.fail = False

    def ran(self, source: pathlib.Path) -> bytes:
        from ada.fem.formats.sesam.results.byte_source import progressive_file

        arriving = progressive_file(source)
        if arriving is not None:  # a .sin is decoded while it downloads: until then its bytes are zeros
            arriving.wait(20)
        data = pathlib.Path(source).read_bytes()
        self.read.append(data)
        if self.during:
            # On a thread of its own: the caller's may be running an event loop.
            step = threading.Thread(target=self.during.pop(0))
            step.start()
            step.join(20)
        if self.fail:
            raise RuntimeError("cannot be converted")
        return data

    def put(self, key: str, data: bytes) -> None:
        asyncio.run(self.storage.put_bytes(SCOPE, key, data))

    def get(self, key: str) -> bytes | None:
        try:
            return asyncio.run(self.storage.get_bytes(SCOPE, key))
        except FileNotFoundError:
            return None

    def keys(self) -> set[str]:
        return {e.key for e in asyncio.run(self.storage.list(SCOPE))}

    def api(self, method: str, path: str, expect: int = 200, **kw):
        r = self.client.request(method, f"/api/scopes/shared/{path}", **kw)
        assert r.status_code == expect, (r.status_code, r.text)
        return r

    def convert(self, key: str = STEP, target: str = "glb", expect: int | None = None) -> dict:
        r = self.client.post("/api/scopes/shared/convert", json={"source_key": key, "target_format": target})
        assert r.status_code in ((expect,) if expect else (200, 202)), r.text
        return r.json()

    def shown(self, key: str = STEP) -> bytes | None:
        """What opening ``key`` shows: converted when the server says so, then the stored result."""
        assert self.convert(key)["status"] == "done"
        return self.get(f"_derived/{key}.glb")

    def manifest(self, key: str = SIN) -> dict:
        for _ in range(2):
            r = self.client.get("/api/scopes/shared/fea/manifest", params={"key": key})
            if r.status_code == 200:
                return r.json()
            assert r.status_code == 202, r.text
        raise AssertionError("no manifest after its bake")

    def derived(self, source: str, target: str = "glb") -> dict:
        return self.api("GET", "derived", params={"source": source, "target": target}).json()


@pytest.fixture(params=["local", "s3-like"])
def world(request, tmp_path, monkeypatch):
    import ada.fem.results.artefacts as artefacts
    from ada.comms.rest import converter

    monkeypatch.setenv("ADA_GLB_COMPRESSION", "off")
    # Its own source cache: an in-memory store counts its ETags from 0, in every test again.
    cache = SourceBlobCache(tmp_path / "cache", 1 << 20)
    monkeypatch.setattr(source_cache, "default_cache", lambda: cache)
    # The stand-in bakes run in this process, on the worker's thread.
    monkeypatch.setattr(subprocess_convert, "HAVE_POSIX_FORK", False)
    root = tmp_path / "store"
    root.mkdir()
    storage = Storage(LocalStore(str(root)), "") if request.param == "local" else _WholeSeconds(MemoryStore(), "")
    app = create_app(_settings(root))
    with TestClient(app) as client:
        jobs = _Jobs(storage)
        w = _World(client, storage, jobs)
        app.state.rest = dataclasses.replace(app.state.rest, jobs=jobs, storage=storage, queue=jobs.queue)

        async def isolated(_fn, src_path, source_key, target, **kw):
            out = pathlib.Path(tmp_path / f"out{len(w.read)}.{target}")
            try:
                out.write_bytes(b"glb of " + w.ran(src_path))
            except RuntimeError as exc:
                return IsolatedConvertResult(None, str(exc), None, 1, None, [], {})
            return IsolatedConvertResult(out, None, None, 0, None, [], {})

        def bake(src_path, bake_dir, *, src_key, on_artefact, stamp_extra=None, **kw):
            data = w.ran(src_path)
            out = pathlib.Path(bake_dir) / "out"
            out.mkdir()
            stamp = {"bake_version": EXPECTED_FEA_BAKE_VERSION, "n_fields": 0, **(stamp_extra or {})}
            manifest = {"bake_version": EXPECTED_FEA_BAKE_VERSION, "src": data.decode(), "fields": []}
            for name, body in (
                ("fea.mesh.glb", data),
                ("fea.manifest.json", json.dumps(manifest).encode()),
                ("fea.stamp.json", json.dumps(stamp).encode()),
            ):
                (out / name).write_bytes(body)
                on_artefact(out / name)
            return SimpleNamespace(out_dir=out)

        monkeypatch.setattr(convert_format, "run_isolated_convert", isolated)
        monkeypatch.setattr(artefacts, "bake_fea_artefacts_from_source", bake)
        monkeypatch.setattr(converter, "compute_fea_meta", lambda p: {"steps": [w.ran(p).decode()], "fields": []})
        yield w


# ── the ways a file is replaced ─────────────────────────────────────────────


def _rewrite(w: _World, key: str) -> bytes:
    w.put(key, b"another file, longer")
    return b"another file, longer"


def _same_size(w: _World, key: str) -> bytes:
    w.put(key, b"file two")
    return b"file two"


def _delete_and_upload(w: _World, key: str) -> bytes:
    asyncio.run(_delete(w, key))
    return _same_size(w, key)


async def _delete(w: _World, key: str) -> None:
    from ada.comms.rest.storage_ops import delete_blob_cascade

    await delete_blob_cascade(w.storage, SCOPE, key)


def _rename_onto(w: _World, key: str) -> bytes:
    """The file goes, its result stays (deleted outside the server), and an OLDER file takes the name."""
    asyncio.run(w.storage.delete(SCOPE, key))
    other = "models/other." + key.rsplit(".", 1)[1]
    w.put(other, b"file two")
    if isinstance(w.storage._store, LocalStore):
        path = w.storage.local_path(SCOPE, other)
        os.utime(path, (1, 1))
    _rename(w, other, key)
    return b"file two"


def _rename(w: _World, old: str, new: str) -> dict:
    from ada.comms.rest.storage_ops import rename_key_cascade

    out = asyncio.run(rename_key_cascade(w.storage, SCOPE, old, new, w.keys()))
    assert "reason" not in out and not out["siblings_failed"], out
    return out


REPLACED = [_rewrite, _same_size, _delete_and_upload, _rename_onto]


@pytest.mark.parametrize("replace", REPLACED)
def test_a_conversion_is_made_again_for_a_replaced_file_and_once_for_an_unchanged_one(world, replace):
    world.put(STEP, b"file one")
    assert world.shown() == world.shown() == b"glb of file one"
    assert world.read == [b"file one"] and world.derived(STEP)["valid"]
    new = replace(world, STEP)
    state = world.derived(STEP)
    assert not state["valid"]
    assert world.shown() == world.shown() == b"glb of " + new
    assert world.read == [b"file one", new] and world.derived(STEP)["valid"]


@pytest.mark.parametrize("replace", REPLACED)
def test_an_fea_bake_and_its_inventory_are_made_again_for_a_replaced_file(world, replace):
    world.put(SIN, b"file one")
    assert world.manifest()["src"] == world.manifest()["src"] == "file one"
    assert world.derived(SIN, "fea_artefacts")["valid"]

    def steps():
        world.client.get("/api/scopes/shared/result-meta", params={"key": SIN})
        return world.api("GET", "result-meta", params={"key": SIN}).json()["steps"]

    assert steps() == steps() == ["file one"]
    assert world.read == [b"file one"] * 2  # one bake, one inventory
    new = replace(world, SIN)
    assert not world.derived(SIN, "fea_artefacts")["valid"]
    assert world.manifest()["src"] == world.manifest()["src"] == new.decode()
    assert steps() == steps() == [new.decode()]
    assert world.read[2:] == [new] * 2


@pytest.mark.parametrize("key, target", [(STEP, "glb"), (SIN, "fea")])
def test_a_file_replaced_while_it_is_converted_is_converted_again_in_the_same_job(world, key, target):
    world.put(key, b"file one")
    world.during = [lambda: world.put(key, b"file two")]
    if target == "glb":
        assert world.shown(key) == b"glb of file two"
    else:
        assert world.manifest(key)["src"] == "file two"
    assert world.read == [b"file one", b"file two"] and len(world.jobs.requests) == 1


def test_a_file_that_keeps_being_replaced_ends_the_job_with_an_error(world):
    world.put(STEP, b"file 0")
    world.during = [lambda n=n: world.put(STEP, b"file %d" % n) for n in range(1, 9)]
    answer = world.convert()
    assert answer["status"] == "error" and "replaced while it was converted" in answer["error"]
    assert len(world.read) == dc.MAX_ATTEMPTS and not world.derived(STEP)["valid"]


def test_when_the_new_file_cannot_be_converted_the_old_model_is_not_given_out(world):
    world.put(STEP, b"file one")
    world.shown()
    world.put(STEP, b"file two")
    world.fail = True
    answer = world.convert()
    assert answer["status"] == "error" and "cannot be converted" in answer["error"]
    assert not world.derived(STEP)["valid"]
    assert world.convert()["status"] == "error"


def test_a_redelivered_job_converts_nothing_while_the_file_is_the_same(world):
    async def redelivered(force=False):
        job = await world.jobs.queue.enqueue(STEP, "glb", publish=False, force_rebuild=force)
        await world.jobs.run(job.job_id)

    world.put(STEP, b"file one")
    asyncio.run(redelivered())
    asyncio.run(redelivered())
    assert world.read == [b"file one"] and world.jobs.stages[-1] == "cached"
    asyncio.run(redelivered(force=True))  # told to make it again
    assert len(world.read) == 2
    world.put(STEP, b"file two")
    asyncio.run(redelivered())
    assert world.read[2:] == [b"file two"]


# ── results without a record, and records that do not fit ───────────────────


def _times(world, monkeypatch, **times) -> None:
    """Make the store report ``times`` (key -> last_modified)."""
    real = world.storage.head

    async def head(scope, key):
        found = await real(scope, key)
        return found and {**found, "last_modified": times.get(key, found["last_modified"])}

    monkeypatch.setattr(world.storage, "head", head)


@pytest.mark.parametrize(
    "made, used",
    [
        ("2026-01-01T00:00:01+00:00", True),
        ("2026-01-01T00:00:00+00:00", False),  # the same second: which was first?
        ("2025-12-31T23:59:59+00:00", False),
        (None, False),
    ],
)
def test_a_result_stored_before_there_were_records_is_used_only_when_newer(world, monkeypatch, made, used):
    glb = f"_derived/{STEP}.glb"
    world.put(STEP, b"file two")
    world.put(glb, b"stored earlier")
    _times(world, monkeypatch, **{STEP: "2026-01-01T00:00:00+00:00", glb: made})
    assert world.derived(STEP)["valid"] is used
    assert world.shown() == (b"stored earlier" if used else b"glb of file two")
    assert world.shown() == (b"stored earlier" if used else b"glb of file two")
    assert len(world.read) == (0 if used else 1)  # converted again once, then it has a record


@pytest.mark.parametrize("left", [None, b"", b"not json", b"[]", b'{"schema": 1}'])
def test_a_crash_between_the_result_and_its_record_leaves_a_result_that_is_not_used(world, left):
    world.put(STEP, b"file one")
    world.shown()
    glb = f"_derived/{STEP}.glb"
    if left is None:  # another writer's result came between this one and its record
        world.put(glb, b"of who knows what")
    else:
        world.put(dc.record_key(glb), left)
    assert not world.derived(STEP)["valid"]
    assert world.shown() == b"glb of file one" and len(world.read) == 2


def test_storing_dies_after_the_result_and_it_is_not_used(world):
    glb = f"_derived/{STEP}.glb"
    world.put(STEP, b"file one")

    async def crash():
        made_from = await dc.read_versions(world.storage, SCOPE, STEP, glb)

        async def put():
            await world.storage.put_bytes(SCOPE, glb, b"half a story")
            raise KeyboardInterrupt

        with pytest.raises(KeyboardInterrupt):
            await dc.store_result(world.storage, SCOPE, STEP, glb, made_from, put)

    asyncio.run(crash())
    assert world.get(glb) == b"half a story" and not world.derived(STEP)["valid"]


def test_a_result_is_refused_when_its_source_is_replaced_before_and_while_it_is_stored(world):
    glb = f"_derived/{STEP}.glb"
    store, puts = world.storage, []

    async def replaced(before: bool):
        await store.put_bytes(SCOPE, STEP, b"file one")
        await store.delete(SCOPE, dc.record_key(glb))
        made_from = await dc.read_versions(store, SCOPE, STEP, glb)

        async def put():
            puts.append(before)
            if not before:
                await store.put_bytes(SCOPE, STEP, b"file two")
            return await store.put_bytes(SCOPE, glb, b"glb of file one")

        if before:
            await store.put_bytes(SCOPE, STEP, b"file two")
        with pytest.raises(dc.SourceReplaced):
            await dc.store_result(store, SCOPE, STEP, glb, made_from, put)
        assert not await dc.is_usable(store, SCOPE, STEP, glb)

    world.put(dc.record_key(glb), b"{}")
    asyncio.run(replaced(before=False))
    asyncio.run(replaced(before=True))
    assert puts == [False]  # known before: a newer conversion's result is not written over


def test_an_audit_run_converts_a_replaced_file_again_and_skips_an_unchanged_one(world, monkeypatch):
    from ada.comms.rest.routes import admin_audit_runs as runs

    seen = []

    async def audit(*a, status, **kw):
        seen.append(status)

    async def nothing(*a, **kw):
        return None

    monkeypatch.setattr(runs, "audit_cells_for_files", lambda files, validate: [] if validate else [(STEP, "glb")])
    monkeypatch.setattr(runs.db_module, "set_audit_run_total", nothing)

    ctx = SimpleNamespace(storage=world.storage, jobs=world.jobs, audit=audit)

    def run():
        asyncio.run(runs.audit_dispatch(ctx, "1", SCOPE, None, "u", None))
        return seen.pop()

    world.put(STEP, b"file one")
    world.shown()
    assert (run(), len(world.read)) == ("done", 1)
    world.put(STEP, b"file two")
    assert (run(), world.read[1:]) == ("queued", [b"file two"])
    assert (run(), len(world.read)) == ("done", 2)


def test_a_source_replaced_while_it_is_fetched_is_not_converted_under_the_version_before(world, monkeypatch):
    fetch = process_module.fetch_source
    versions = [b"file two"]

    async def replaced_first(storage, scope, job, path):
        if versions:
            await storage.put_bytes(scope, STEP, versions.pop())
        return await fetch(storage, scope, job, path)

    monkeypatch.setattr(process_module, "fetch_source", replaced_first)
    world.put(STEP, b"file one")
    assert world.shown() == b"glb of file two"
    assert world.read == [b"file two"]  # the first attempt ended at the fetch


def test_a_later_request_is_not_answered_by_a_job_begun_on_the_old_file(world):
    """The first job is still converting the old file when the new one is asked for."""
    second = []
    world.put(STEP, b"file one")

    def replaced_and_asked_again():
        world.put(STEP, b"file two")

        async def job():
            j = await world.jobs.queue.enqueue(STEP, "glb", publish=False)
            await world.jobs.run(j.job_id)
            second.append((await world.jobs.queue.get(j.job_id)).status)

        asyncio.run(job())
        second.append(world.get(f"_derived/{STEP}.glb"))

    world.during = [replaced_and_asked_again]
    assert world.shown() == b"glb of file two"
    assert second == ["done", b"glb of file two"]
    # Nor did the first job, ending last, write the old model over it, or convert once more.
    assert world.read == [b"file one", b"file two"]


def test_a_bake_of_the_old_file_does_not_write_over_the_files_of_the_new_ones(world):
    """The manifest has a record; the mesh and the fields it names do not."""
    key = fea_artefact_manifest_key_for(SIN)

    def replaced_and_baked():
        world.put(SIN, b"file two")

        async def job():
            j = await world.jobs.queue.enqueue(SIN, "fea_artefacts", derived_key=key, publish=False)
            await world.jobs.run(j.job_id)

        asyncio.run(job())

    world.put(SIN, b"file one")
    world.during = [replaced_and_baked]
    assert world.manifest()["src"] == "file two"
    assert world.read == [b"file one", b"file two"]
    assert world.get(key.replace("fea.manifest.json", "fea.mesh.glb")) == b"file two"


# ── a worker of an earlier version, beside this server ──────────────────────


class _EarlierWorker:
    """What a worker without records does with a queued job: a stored result is "cached"."""

    def __init__(self, world) -> None:
        self.world = world
        self.stages: list[str] = []

    async def publish(self, job) -> None:
        store = self.world.storage
        if job.force_rebuild or not await store.exists(SCOPE, job.derived_key):
            data = await store.get_bytes(SCOPE, job.source_key)
            await store.put_bytes(SCOPE, job.derived_key, b"glb of " + data)
            self.stages.append("made")
        else:
            self.stages.append("cached")


def test_an_earlier_versions_worker_makes_a_replaced_file_again_and_once(world, monkeypatch):
    """Its result has no record, and the old file's is still there: neither may the old model be its
    answer, nor its own result be refused for good."""
    from ada.comms.rest.job_transport import QueueJobTransport

    if not isinstance(world.storage._store, LocalStore):
        pytest.skip("without a record a result made within the second is made again, by design")
    glb = f"_derived/{STEP}.glb"
    world.put(STEP, b"file one")
    world.shown()  # by this version's worker: with a record

    worker, queue = _EarlierWorker(world), world.jobs.queue
    enqueue = queue.enqueue

    async def run_at_once(*a, publish=True, **kw):
        job = await enqueue(*a, publish=False, **kw)
        await worker.publish(job)
        return job

    monkeypatch.setattr(queue, "enqueue", run_at_once)
    rest = world.client.app.state.rest
    transport = QueueJobTransport(queue, {}, storage=world.storage)
    world.client.app.state.rest = dataclasses.replace(rest, jobs=transport)

    world.put(STEP, b"file two")
    path = world.storage.local_path(SCOPE, STEP)
    os.utime(path, (path.stat().st_mtime - 1,) * 2)  # a conversion takes longer than the clock's step
    world.convert()
    assert world.get(glb) == b"glb of file two"
    assert world.convert()["status"] == "done"
    assert worker.stages == ["made"]


@pytest.mark.parametrize("ends_meanwhile", [False, True])
@pytest.mark.parametrize("key, target", [(STEP, "glb"), (SIN, "fea_artefacts")])
def test_a_request_while_a_job_stores_its_result_does_not_remove_it(world, monkeypatch, key, target, ends_meanwhile):
    """The result is there, its full record is not yet. Also when the job ends between the look at
    its record and the question whether it is still alive."""
    from ada.comms.rest.job_transport import JobRequest, QueueJobTransport

    result = fea_artefact_manifest_key_for(key) if target == "fea_artefacts" else f"_derived/{key}.glb"
    queue, enqueue, write, asked = world.jobs.queue, world.jobs.queue.enqueue, dc.write_record, []

    async def not_run(*a, publish=True, **kw):
        return await enqueue(*a, publish=False, **kw)

    async def request():
        transport = QueueJobTransport(queue, {}, storage=world.storage)
        await transport.submit(JobRequest(key, target, SCOPE, "conversion", derived_key=result))

    async def write_record(storage, scope, result_key, made_from, version, **kw):
        if result_key != result or version is None or asked:
            return await write(storage, scope, result_key, made_from, version, **kw)
        asked.append(await storage.exists(SCOPE, result))
        if ends_meanwhile:
            get = queue.get

            async def ended_since(job_id):
                monkeypatch.setattr(queue, "get", get)
                await write(storage, scope, result_key, made_from, version, **kw)
                return dataclasses.replace(await get(job_id), status="done")

            monkeypatch.setattr(queue, "get", ended_since)
        await request()
        await write(storage, scope, result_key, made_from, version, **kw)

    monkeypatch.setattr(queue, "enqueue", not_run)
    monkeypatch.setattr(dc, "write_record", write_record)

    async def first():
        job = await queue.enqueue(key, target, derived_key=result)
        await world.jobs.run(job.job_id)
        return await queue.get(job.job_id)

    world.put(key, b"file one")
    assert asyncio.run(first()).status == "done"
    assert asked == [True]
    assert world.get(result) and world.derived(key, target)["valid"]


@pytest.mark.parametrize("status", ["running", "error", None])
def test_what_a_job_left_behind_unfinished_is_removed_once_the_job_has_ended(world, status):
    glb = f"_derived/{STEP}.glb"
    world.put(STEP, b"file one")
    world.put(glb, b"half a story")

    async def is_alive(job_id):
        assert job_id == "job-1"
        return status == "running"

    async def run():
        made_from = await dc.read_versions(world.storage, SCOPE, STEP, glb)
        await dc.write_record(world.storage, SCOPE, glb, made_from, None, job_id="job-1")
        await dc.make_way(world.storage, SCOPE, STEP, glb, is_alive)

    asyncio.run(run())
    assert {glb, dc.record_key(glb)} & world.keys() == ({glb, dc.record_key(glb)} if status == "running" else set())


# ── what a browser made ─────────────────────────────────────────────────────


def _upload(world, etag: str | None, body=b"by a browser", expect=201):
    params = {"source": STEP, "target": "glb", **({"source_etag": etag} if etag else {})}
    return world.api("PUT", "derived", expect, params=params, content=body)


def test_a_browsers_conversion_is_used_for_the_version_it_names_only(world):
    world.put(STEP, b"file one")
    etag = world.derived(STEP)["source_etag"]
    _upload(world, etag)
    assert world.derived(STEP)["valid"] and world.shown() == b"by a browser"
    world.put(STEP, b"file two")
    _upload(world, etag, expect=409)
    assert world.shown() == b"glb of file two"
    _upload(world, None)  # of which version? Not used.
    assert not world.derived(STEP)["valid"]
    assert world.shown() == b"glb of file two"


def test_a_browsers_copy_takes_the_old_take_off_away(world):
    stats = f"_derived/{STEP}.stats.json"
    world.put(STEP, b"file one")
    world.put(stats, b"{}")
    _upload(world, world.derived(STEP)["source_etag"])
    assert world.get(stats) is None
    world.put(stats, b"{}")
    world.put(STEP, b"file two")
    world.shown()  # and so does a worker's conversion that makes none
    assert world.get(stats) is None


def _bake_files(world, source: str, etag: str | None, src: str, expect=201):
    params = {"source": source, **({"source_etag": etag} if etag else {})}
    manifest = {"bake_version": EXPECTED_FEA_BAKE_VERSION, "src": src, "fields": []}
    r = None
    for name, body in (
        ("fea.manifest.json", manifest),
        ("fea.stamp.json", {"bake_version": EXPECTED_FEA_BAKE_VERSION}),
    ):
        r = world.api("POST", "fea/artefact", expect, params={**params, "name": name}, content=json.dumps(body))
    return r


def test_a_browsers_bake_is_used_for_the_version_it_names_only(world):
    world.put(SIN, b"file one")
    etag = world.derived(SIN, "fea_artefacts")["source_etag"]
    _bake_files(world, SIN, etag, "browser")
    assert world.manifest()["src"] == "browser" and world.read == []
    r = world.api("GET", "fea/manifest", params={"key": SIN})
    assert r.headers["X-Fea-Source-Etag"] == etag
    world.put(SIN, b"file two")
    _bake_files(world, SIN, etag, "browser", expect=409)
    assert world.manifest()["src"] == "file two"
    _bake_files(world, SIN, None, "browser")
    assert not world.derived(SIN, "fea_artefacts")["valid"] and world.manifest()["src"] == "file two"


def test_a_result_shown_from_python_again_is_not_the_one_shown_before(world):
    shown = "result.feashow"
    world.put(shown, b"{1}")
    _bake_files(world, shown, None, "first")
    assert world.manifest(shown)["src"] == "first"
    world.put(shown, b"{2}")
    world.api("GET", "fea/manifest", 409, params={"key": shown})
    _bake_files(world, shown, None, "second")
    assert world.manifest(shown)["src"] == "second"


# ── a running bake, load cases, neighbours ──────────────────────────────────


def test_a_request_while_a_bake_of_the_new_file_runs_waits_for_it(world):
    world.put(SIN, b"file one")
    world.manifest()
    world.put(SIN, b"file two")
    seen = []

    async def run():
        job = await world.jobs.queue.enqueue(
            SIN, "fea_artefacts", derived_key=fea_artefact_manifest_key_for(SIN), publish=False
        )
        world.during = [lambda: seen.append(world.client.get("/api/scopes/shared/fea/manifest", params={"key": SIN}))]
        await world.jobs.run(job.job_id)
        return job.job_id

    before = len(world.jobs.requests)
    job_id = asyncio.run(run())
    assert seen[0].status_code == 202 and seen[0].json()["job_id"] == job_id
    assert len(world.jobs.requests) == before  # not a second bake
    assert world.manifest()["src"] == "file two"


def test_a_stored_load_case_goes_with_the_bake_it_was_combined_from(world):
    case = fea_artefact_manifest_key_for(SIN).replace("fea.manifest.json", "cases/7-abc/fea.case.json")

    async def store():
        made_from = await dc.read_versions(world.storage, SCOPE, SIN, case)
        await dc.store_result(
            world.storage, SCOPE, SIN, case, made_from, lambda: world.storage.put_bytes(SCOPE, case, b"{}")
        )

    def usable():
        return asyncio.run(dc.is_usable(world.storage, SCOPE, SIN, case))

    world.put(SIN, b"file one")
    world.manifest()
    asyncio.run(store())
    assert usable()
    world.put(SIN, b"file two")
    assert not usable()
    world.manifest()
    assert not usable()


@pytest.mark.parametrize("source, beside", [(RMED, "models/deck.adapy_fem.json"), (SIN, "models/SESTRA.LIS")])
def test_a_bake_is_made_again_when_a_file_it_reads_beside_its_source_is(world, source, beside):
    world.put(source, b"file one")
    world.manifest(source)
    for change in (
        lambda: world.put(beside, b"1"),
        lambda: world.put(beside, b"2"),
        lambda: asyncio.run(world.storage.delete(SCOPE, beside)),
    ):
        runs = len(world.read)
        change()
        world.manifest(source)
        world.manifest(source)
        assert len(world.read) == runs + 1


# ── the other readers ───────────────────────────────────────────────────────


def test_the_viewers_command_and_the_clash_check_refuse_the_old_model(world):
    from ada.comms.msg_handling.command_registry import CommandError
    from ada.comms.rest.handlers import _RestCommands

    glb = f"_derived/{STEP}.glb"
    body = {"target": {"kind": "file", "source_key": STEP}, "glb_key": glb}
    world.put(STEP, b"file one")
    world.shown()
    view = _RestCommands(world.storage, SCOPE, None).view_file_object
    assert bytes(asyncio.run(view(STEP)).filedata) == b"glb of file one"
    world.put(STEP, b"file two")
    with pytest.raises(CommandError):
        asyncio.run(view(STEP))
    refused = world.api("POST", "clash-contacts", 409, json=body)
    assert "another version" in refused.json()["detail"]


def test_a_sif_index_of_the_old_deck_is_not_used_to_cut_the_new_one(world, tmp_path, monkeypatch):
    import ada.fem.formats.sesam.results.sif_index as sif_index
    from ada.comms.rest.converter import sif_index_key_for
    from ada.comms.rest.worker import blobs

    deck = "models/deck.sif"
    index = {"version": 1}
    world.put(deck, b"file one")
    key = sif_index_key_for(deck)
    built = []

    def build(path):
        built.append(pathlib.Path(path).read_bytes())
        return SimpleNamespace(to_json=lambda: json.dumps(index).encode(), steps=[])

    async def ensure():
        local = tmp_path / "deck.sif"
        await world.storage.stream_to_path(SCOPE, deck, local)
        made_from = await dc.read_versions(world.storage, SCOPE, deck, key)
        await blobs._ensure_sif_index(world.storage, SCOPE, deck, local, made_from)

    monkeypatch.setattr(sif_index, "build_sif_index", build)
    asyncio.run(ensure())
    asyncio.run(ensure())
    assert built == [b"file one"]

    def cut():
        asyncio.run(blobs._try_reduced_sif_source(world.storage, SCOPE, deck, None, tmp_path / "cut.sif"))

    opened = []
    monkeypatch.setattr(sif_index.SifStepIndex, "from_json", lambda data: opened.append(data) or {}["not an index"])
    cut()
    assert len(opened) == 1
    world.put(deck, b"file two")
    cut()
    assert len(opened) == 1
    asyncio.run(ensure())
    assert built == [b"file one", b"file two"]


def test_a_sin_index_of_the_old_deck_is_not_given_to_the_reader_of_the_new_one(world, tmp_path):
    from ada.comms.rest.worker import blobs

    job = SimpleNamespace(source_key=SIN, target_format="glb")
    out = tmp_path / "written.bin"
    out.write_bytes(b"index")

    def given():
        return asyncio.run(blobs.sin_index_files(world.storage, SCOPE, job, tmp_path / "deck.sin", None))[0]

    async def store():
        made_from = await dc.read_versions(world.storage, SCOPE, SIN, blobs._sin_index_key(SIN))
        await blobs.store_sin_index(world.storage, SCOPE, job, out, made_from)

    world.put(SIN, b"file one")
    asyncio.run(store())
    assert given().read_bytes() == b"index"
    world.put(SIN, b"file two")
    assert given() is None


def test_a_parity_check_does_not_measure_the_products_of_the_old_file(world, monkeypatch):
    from ada.comms.rest.formats import parity

    measured = []

    async def isolated(*a, convert_kwargs, **kw):
        measured.append({k for k, path in convert_kwargs["produced"].items() if path})
        return IsolatedConvertResult(None, "not measured", None, 1, None, [], {})

    monkeypatch.setattr(parity, "run_isolated_convert", isolated)

    async def check():
        job = await world.jobs.queue.enqueue(SIN, "parity", derived_key=f"_derived/{SIN}.parity", publish=False)
        await world.jobs.run(job.job_id)

    world.put(SIN, b"file one")
    world.shown(SIN)
    asyncio.run(check())
    world.put(SIN, b"file two")
    asyncio.run(check())
    assert measured == [{"glb"}, set()]


def test_a_parity_check_of_an_ifc_source_gets_its_step_file(world, monkeypatch):
    from ada.comms.rest.formats import parity

    source, given = "models/part.ifc", []

    async def isolated(*a, convert_kwargs, **kw):
        given.append({k: path and pathlib.Path(path).read_bytes() for k, path in convert_kwargs["produced"].items()})
        return IsolatedConvertResult(None, "not measured", None, 1, None, [], {})

    monkeypatch.setattr(parity, "run_isolated_convert", isolated)

    async def check():
        job = await world.jobs.queue.enqueue(source, "parity", derived_key=f"_derived/{source}.parity", publish=False)
        await world.jobs.run(job.job_id)

    world.put(source, b"file one")
    asyncio.run(check())
    assert world.convert(source, "step")["status"] == "done"
    asyncio.run(check())
    # The stand-in converter says "glb" of every target.
    assert given == [{"step": None}, {"step": b"glb of file one"}]


def test_a_conversion_that_fails_on_a_file_replaced_under_it_is_tried_on_the_new_one(world):
    def replaced():
        world.put(STEP, b"file two")
        world.fail = True
        world.during = [lambda: setattr(world, "fail", False)]

    world.put(STEP, b"file one")
    world.during = [replaced]
    assert world.shown() == b"glb of file two"
    assert len(world.jobs.requests) == 1


def test_a_file_copied_onto_the_name_of_a_deleted_one_does_not_take_its_result(world):
    """A copy may keep an old time, so the times of a result without a record would not tell."""
    glb = f"_derived/{STEP}.glb"
    world.put(glb, b"left behind")
    other = Scope(kind="user", id="local-dev")

    asyncio.run(world.storage.put_bytes(other, STEP, b"file two"))
    r = world.client.post("/api/admin/scopes/shared/keys/copy-from", json={"src_scope": "user:me", "keys": [STEP]})
    assert r.status_code == 200 and r.json()["copied"] == [{"key": STEP}], r.text
    assert world.derived(STEP)["reason"] == dc.UNKNOWN


def test_a_picture_and_its_provenance_are_of_the_file_that_is_there(world):
    from ada.comms.rest.formats.export_search import _store_meta
    from ada.comms.rest.search_export import META_SCHEMA

    ifc, glb, thumb = "out/A.ifc", "out/A.glb", "out/A.thumb.png"
    for key in (ifc, glb, thumb):
        world.put(key, b"file one")
    meta = {"schema": META_SCHEMA, "derived": {"thumb": thumb}}
    asyncio.run(_store_meta(world.storage, SCOPE, ifc, meta, {"glb": glb, "thumb": thumb}))
    for key in (ifc, glb):
        assert world.api("GET", "files/meta", params={"key": key}).json()["origin"] == "sidecar"
        world.api("GET", f"blobs/{thumb}", params={"of": key})
    world.put(glb, b"glTF of another")
    world.api("GET", "files/meta", 404, params={"key": glb})
    world.api("GET", f"blobs/{thumb}", 404, params={"of": glb})
    # The IFC is as it was, and so is what is said about it.
    assert world.api("GET", "files/meta", params={"key": ifc}).json()["origin"] == "sidecar"


# ── the records themselves ──────────────────────────────────────────────────


def test_records_are_not_listed_and_go_where_their_results_go(world):
    world.put(STEP, b"file one")
    world.shown()
    record = f"_derived/{STEP}.glb.madefrom.json"
    assert record in world.keys()
    for query in ({}, {"include_derived": "true"}):
        assert "madefrom" not in world.api("GET", "files", params=query).text
    listed = world.client.get("/api/admin/scopes/shared/files").text
    assert f"_derived/{STEP}.glb" in listed and "madefrom" not in listed

    _rename(world, STEP, "moved/frame.step")
    assert not [k for k in world.keys() if STEP in k]
    assert world.shown("moved/frame.step") == b"glb of file one" and world.read == [b"file one"]

    asyncio.run(_delete(world, "moved/frame.step"))
    assert world.keys() == set()


def test_a_renamed_file_takes_no_stale_result_along_as_a_current_one(world, monkeypatch):
    """A store that moves by copying gives everything the time of the move."""
    glb = f"_derived/{STEP}.glb"
    world.put(STEP, b"file two")
    world.put(glb, b"of an earlier file")
    _times(world, monkeypatch, **{glb: "2020-01-01T00:00:00+00:00"})
    _rename(world, STEP, "moved.step")
    assert world.shown("moved.step") == b"glb of file two"


def test_a_file_taking_the_name_of_a_deleted_one_does_not_take_its_result(world, monkeypatch):
    glb = f"_derived/{STEP}.glb"
    world.put(glb, b"stored before there were records")
    world.put("models/other.step", b"file two")
    _times(world, monkeypatch, **{STEP: "2020-01-01T00:00:00+00:00"})
    _rename(world, "models/other.step", STEP)
    assert world.shown() == b"glb of file two"


def test_which_keys_have_a_record():
    for key in (
        "glb",
        "ifc",
        "meta.json",
        "sifindex.json",
        "fea/fea.manifest.json",
        "fea/envelopes/u/fea.envelope.json",
    ):
        assert dc.is_recorded("a/b.step", f"_derived/a/b.step.{key}"), key
    assert dc.is_recorded("d.sif", "_derived/d.sif.s3.DISP.glb")
    for key in (
        "a/b.step.fea/fea.mesh.glb",
        "a/b.step.0a1b.log",
        "a/b.step.v2.glb",
        "a/b.step.glb.madefrom.json",
        "a/c.step.glb",
    ):
        assert not dc.is_recorded("a/b.step", f"_derived/{key}"), key


# ── a STEP result of a writer that can leave a file without readable solids ─

IFC = "models/part.ifc"
IFC_STEP = f"_derived/{IFC}.step"
_HEAD = b"ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION(('%s'),'2;1');\nENDSEC;\nDATA;\n"
SUSPECT = _HEAD % b"adacpp native STEP->STEP" + b"#1=X();\n" * 2000
RIGHT = _HEAD % b"another writer" + b"#1=X();\n" * 2000


@pytest.fixture()
def step_world(world, monkeypatch):
    """``world``, whose worker writes ``world.writes`` as every result."""
    world.writes, world.log = RIGHT, None

    async def isolated(_fn, src_path, source_key, target, **kw):
        world.ran(src_path)
        out = pathlib.Path(src_path).parent / f"made.{target}"
        out.write_bytes(world.writes)
        return IsolatedConvertResult(out, None, None, 0, None, [], {}, log_bytes=world.log)

    monkeypatch.setattr(convert_format, "run_isolated_convert", isolated)
    world.put(IFC, b"file one")
    return world


def _store(world, data: bytes, *, encoding: str | None, record: bool) -> None:
    from ada.comms.rest import derived_cache

    async def run():
        made_from = await derived_cache.read_versions(world.storage, SCOPE, IFC, IFC_STEP)
        put = lambda: world.storage.put_bytes(SCOPE, IFC_STEP, data, content_encoding=encoding)  # noqa: E731
        await derived_cache.store_result(world.storage, SCOPE, IFC, IFC_STEP, made_from if record else None, put)

    asyncio.run(run())


@pytest.mark.parametrize("encoding", [None, "gzip"])
@pytest.mark.parametrize("record", [True, False], ids=["with a record", "without one"])
def test_a_stored_step_result_of_a_suspect_writer_is_made_again_once(step_world, monkeypatch, record, encoding):
    w = step_world
    _store(w, SUSPECT, encoding=encoding, record=record)
    if not record:
        _times(w, monkeypatch, **{IFC: "2020-01-01T00:00:00+00:00"})
    state = w.derived(IFC, "step")
    assert state["exists"] and not state["valid"] and "readable solids" in state["reason"]
    assert w.convert(IFC, "step")["status"] == "done"
    assert w.get(IFC_STEP) == RIGHT and len(w.read) == 1
    assert w.convert(IFC, "step")["status"] == "done" and len(w.read) == 1


@pytest.mark.parametrize("record", [True, False], ids=["with a record", "without one"])
def test_a_stored_step_result_of_another_writer_is_used(step_world, monkeypatch, record):
    w = step_world
    _store(w, RIGHT + b"#2=Y();\n", encoding="gzip", record=record)
    if not record:
        _times(w, monkeypatch, **{IFC: "2020-01-01T00:00:00+00:00"})
    assert w.derived(IFC, "step")["valid"]
    assert w.convert(IFC, "step")["status"] == "done" and not w.read


def test_a_worker_vouches_for_the_writer_it_checked_also_after_a_rename(step_world):
    w = step_world
    w.writes = SUSPECT
    for _ in range(2):
        assert w.convert(IFC, "step")["status"] == "done"
    assert len(w.read) == 1 and w.derived(IFC, "step")["valid"]
    _rename(w, IFC, "models/moved.ifc")
    assert w.derived("models/moved.ifc", "step")["valid"]
    assert w.convert("models/moved.ifc", "step")["status"] == "done" and len(w.read) == 1


def test_a_suspect_step_result_does_not_become_a_good_one_by_a_rename(step_world):
    w = step_world
    _store(w, SUSPECT, encoding=None, record=True)
    _rename(w, IFC, "models/moved.ifc")
    assert not w.derived("models/moved.ifc", "step")["valid"]


def test_a_browsers_step_file_of_a_suspect_writer_is_refused(step_world):
    w = step_world
    params = {"source": IFC, "target": "step", "source_etag": w.derived(IFC, "step")["source_etag"]}
    r = w.api("PUT", "derived", 415, params=params, content=SUSPECT)
    assert "readable solids" in r.json()["detail"]
    assert not {k for k in w.keys() if k.startswith("_derived/")}
    w.api("PUT", "derived", 201, params=params, content=RIGHT)
    assert w.derived(IFC, "step")["valid"]


LACKS = ["2 shapes: left out: cover", "1 colours: gone"]


def _told(w, key: str) -> tuple:
    """What an open of ``key`` is told: by a conversion, and by the look before one in the browser."""
    return w.convert(key, "step").get("warnings"), w.derived(key, "step")["warnings"]


def test_whoever_opens_a_stored_result_is_told_what_it_lacks(step_world, capsys):
    from ada.comms.rest.converters import engine_record

    w = step_world
    for line in LACKS:
        engine_record.warn(line)
    w.log = capsys.readouterr().err.encode()
    assert w.convert(IFC, "step")["status"] == "done"
    assert _told(w, IFC) == (LACKS, LACKS) and len(w.read) == 1

    async def queued_twice():
        job = await w.jobs.queue.enqueue(IFC, "step", derived_key=IFC_STEP, publish=False)
        await w.jobs.run(job.job_id)
        return await w.jobs.queue.get(job.job_id)

    job = asyncio.run(queued_twice())
    assert (job.stage, job.warnings) == ("cached", LACKS)

    _rename(w, IFC, "models/moved.ifc")
    assert _told(w, "models/moved.ifc") == (LACKS, LACKS) and len(w.read) == 1

    w.put("models/moved.ifc", b"file two")  # says nothing of the new file
    assert w.derived("models/moved.ifc", "step")["warnings"] == []
    w.log = None
    assert w.convert("models/moved.ifc", "step")["status"] == "done" and len(w.read) == 2
    assert _told(w, "models/moved.ifc") == (None, [])


def test_a_browsers_result_is_stored_with_what_it_lacks(step_world):
    w = step_world
    etag = w.derived(IFC, "step")["source_etag"]
    params = {"source": IFC, "target": "step", "source_etag": etag}
    w.api("PUT", "derived", 201, params={**params, "warning": LACKS}, content=RIGHT)
    assert _told(w, IFC) == (LACKS, LACKS) and not w.read
    w.api("PUT", "derived", 201, params={**params, "warning": ["x" * 700] * 25}, content=RIGHT)
    lines = w.derived(IFC, "step")["warnings"]
    assert len(lines) == 20 and {len(line) for line in lines} == {500}


@pytest.mark.parametrize("kept", ["text", 7, {"a": 1}, [None, 3, ""]])
def test_a_record_with_something_else_for_its_warnings_tells_nothing(step_world, kept):
    from ada.comms.rest import derived_cache

    w = step_world
    _store(w, RIGHT, encoding=None, record=True)
    key = derived_cache.record_key(IFC_STEP)
    w.put(key, json.dumps({**json.loads(w.get(key)), "warnings": kept}).encode())
    assert _told(w, IFC) == (None, []) and not w.read
