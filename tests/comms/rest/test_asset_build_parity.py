"""One asset build request, on a worker and on a server without a queue: the same files stored, the same
state recorded and the same updates on the way. And what holds for the thread of the server it runs on there."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import os
import subprocess
import sys
import textwrap
import threading
import time

import pytest
from fastapi import HTTPException
from tests.core.assets.test_parts import drawn
from tests.core.assets.test_parts import glb as one_element_glb

from ada.assets.build import (
    BuildProvenance,
    BuildSummary,
    NothingToBuild,
    patch_glb_provenance,
)
from ada.assets.builders import clear_asset_builders, register_asset_builder
from ada.comms.rest import local_jobs, local_queue
from ada.comms.rest.job_transport import JobRequest, LocalJobTransport
from ada.comms.rest.queue import Job
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage
from ada.comms.rest.worker.process import _process_one

CAPABILITY = "asset-build-parity"
PREFIX = "_derived/assets/maker/set-a/part-b/20260101T000000Z/part-b/0123456789abcdef"
KEY = f"{PREFIX}/summary.json"
IDENTITY = {
    "provider": "maker",
    "collection": "set-a",
    "subject": "part-b",
    "revision": "20260101T000000Z",
    "node": "part-b",
    "fingerprint": "0123456789abcdef",
    "hierarchy_source": "20260101T000000Z",
}
OPTIONS = {**IDENTITY, "capability": CAPABILITY, "options": {"n": 3}, "derived_prefix": PREFIX}


def _summary(request, derived_prefix, **changes) -> BuildSummary:
    fields = {f: getattr(request, f) for f in ("provider", "collection", "subject", "revision", "node", "fingerprint")}
    provenance = BuildProvenance(**{**fields, **changes}, built_at="2026-01-01T00:00:00Z")
    return BuildSummary(
        ok=True,
        glb_key=f"{derived_prefix}/model.glb",
        provenance=provenance,
        counts={"drawn": 1, "not_drawn": 1},
        warnings=("1 not drawn",),
    )


class _Builder:
    """Does what ``act`` says, and keeps what it was called with. ``started`` is set once it runs."""

    def __init__(self, act):
        self.act, self.calls, self.started = act, [], threading.Event()

    def build(self, options, *, request, storage, scope, derived_prefix, on_progress, cancel_event, exclude_nodes=()):
        self.calls.append((dict(options), request, scope, derived_prefix, tuple(exclude_nodes)))
        if on_progress is not None:  # not for one node of several
            on_progress("drawing", 0.5)
        self.started.set()
        return self.act(request, storage, derived_prefix, cancel_event)


def _built(request, storage, derived_prefix, cancel_event):
    storage.put_bytes(f"{derived_prefix}/model.glb", b"glTF of the model")
    return _summary(request, derived_prefix)


def _empty(request, storage, derived_prefix, cancel_event):
    raise NothingToBuild("none of the 2 nodes has a body")


def _failing(request, storage, derived_prefix, cancel_event):
    raise ValueError("the source has no bodies")


def _of_another_node(request, storage, derived_prefix, cancel_event):
    return _summary(request, derived_prefix, node="part-c")


def _stops_when_cancelled(request, storage, derived_prefix, cancel_event):
    assert cancel_event.wait(30), "the cancel never arrived"
    raise RuntimeError("stopped")


def _returns_when_cancelled(request, storage, derived_prefix, cancel_event):
    assert cancel_event.wait(30), "the cancel never arrived"
    return _summary(request, derived_prefix)


def _finds_nothing_when_cancelled(request, storage, derived_prefix, cancel_event):
    assert cancel_event.wait(30), "the cancel never arrived"
    raise NothingToBuild("no node was looked at")


class _Queue:
    """The queue's job records, for one job."""

    enabled = True

    def __init__(self, job):
        self.job, self.updates = job, []

    async def get(self, job_id):
        return self.job

    async def update(self, job_id, **fields):
        self.updates.append(fields)
        for name, value in fields.items():
            setattr(self.job, name, value)


@dataclasses.dataclass
class _Outcome:
    status: str
    stage: str
    progress: float
    error: str | None
    updates: list
    files: dict


@pytest.fixture(autouse=True)
def _own_builders():
    clear_asset_builders()
    yield
    clear_asset_builders()


def _storage(tmp_path, name) -> Storage:
    root = tmp_path / name
    root.mkdir()
    return Storage.from_spec({"storage_kind": "local", "s3": None, "local": {"path": str(root), "prefix": ""}})


async def _files(storage) -> dict:
    """What is stored, without the time an empty summary was made."""
    out = {}
    for entry in await storage.list(Scope.shared()):
        data = await storage.get_bytes(Scope.shared(), entry.key)
        if entry.key.endswith(".json"):
            data = json.loads(data)
            data.get("provenance", {}).pop("built_at", None)
        out[entry.key] = data
    return out


async def _on_a_worker(storage, builder, options, cancel=False, force=False) -> _Outcome:
    job = Job(
        job_id="job-1",
        source_key="_synthetic/asset_build/x",
        derived_key=KEY,
        status="queued",
        target_format="asset_build",
        scope_kind="shared",
        scope_id=None,
        conversion_options=options,
        force_rebuild=force,
    )
    queue = _Queue(job)
    run = asyncio.create_task(_process_one("job-1", queue, storage, None, None))
    if cancel:
        await asyncio.to_thread(builder.started.wait, 30)
        job.status = "cancelled"
    await run
    return _Outcome(job.status, job.stage, job.progress, job.error, queue.updates, await _files(storage))


async def _submit(storage, options=OPTIONS, force=False) -> local_jobs.LocalJob:
    submitted = await LocalJobTransport(storage).submit(
        JobRequest(
            source_key="_synthetic/asset_build/x",
            target_format="asset_build",
            scope=Scope.shared(),
            feature="asset_build",
            derived_prefix=PREFIX,
            derived_key=KEY,
            conversion_options=options,
            target_capability=CAPABILITY,
            force_rebuild=force,
        )
    )
    return local_jobs.registry.get(submitted.job_id)


async def _ended(job, timeout=30.0) -> None:
    deadline = time.monotonic() + timeout
    while job.status in local_jobs.ACTIVE_STATUSES:
        assert time.monotonic() < deadline, f"the job did not end: {job}"
        await asyncio.sleep(0.02)


async def _without_a_queue(storage, builder, options, monkeypatch, cancel=False, force=False) -> _Outcome:
    updates = []
    apply = local_jobs._apply_update
    monkeypatch.setattr(local_jobs, "_apply_update", lambda job, f: (updates.append(dict(f)), apply(job, f))[1])
    job = await _submit(storage, options, force)
    if cancel:
        await asyncio.to_thread(builder.started.wait, 30)
        assert local_jobs.registry.cancel(job.job_id)
    await _ended(job)
    return _Outcome(job.status, job.stage, job.progress, job.error, updates, await _files(storage))


async def _both(tmp_path, monkeypatch, act, cancel=False, **options) -> tuple[_Outcome, _Outcome]:
    """The outcome on a worker and without a queue. The builder is registered here, as a plugin does at run time,
    and has to be called alike."""
    builder = _Builder(act)
    register_asset_builder(CAPABILITY, lambda: builder)
    worker = await _on_a_worker(_storage(tmp_path, "worker"), builder, {**OPTIONS, **options}, cancel)
    on_worker, builder.calls = builder.calls, []
    builder.started.clear()
    local = await _without_a_queue(_storage(tmp_path, "local"), builder, {**OPTIONS, **options}, monkeypatch, cancel)
    assert builder.calls == on_worker != []
    assert _said(local) == _said(worker)
    return worker, local


def _said(outcome: _Outcome) -> list:
    """The updates of a job without the builder's own progress: that comes from its thread, and may come too late for
    a job that ends in an error."""
    return [update for update in outcome.updates if update.get("stage") != "drawing"]


async def test_a_build_with_a_result(tmp_path, monkeypatch):
    worker, local = await _both(tmp_path, monkeypatch, _built)

    assert set(local.files) == {KEY, f"{PREFIX}/model.glb"} and local.files == worker.files
    assert local.files[KEY]["warnings"] == ["1 not drawn"]
    for outcome in (worker, local):
        assert (outcome.status, outcome.stage, outcome.progress, outcome.error) == ("done", "ready", 1.0, None)
        assert {"stage": "drawing", "progress": 0.5} in outcome.updates


async def test_a_build_that_draws_nothing_is_done_and_not_an_error(tmp_path, monkeypatch):
    worker, local = await _both(tmp_path, monkeypatch, _empty, provider_version="maker 1.2")

    assert set(local.files) == {KEY} and local.files == worker.files
    assert local.files[KEY]["empty"] is True and local.files[KEY]["error"] == "none of the 2 nodes has a body"
    assert local.files[KEY]["provenance"]["provider_version"] == "maker 1.2"
    for outcome in (worker, local):
        assert (outcome.status, outcome.stage, outcome.progress, outcome.error) == ("done", "empty", 1.0, None)


async def test_a_failing_build_stores_nothing_and_says_why(tmp_path, monkeypatch):
    for outcome in await _both(tmp_path, monkeypatch, _failing):
        assert (outcome.status, outcome.stage, outcome.error) == ("error", "build", "the source has no bodies")
        assert outcome.files == {}


async def test_a_summary_of_another_request_is_refused(tmp_path, monkeypatch):
    worker, local = await _both(tmp_path, monkeypatch, _of_another_node)

    assert (local.status, local.stage) == (worker.status, worker.stage) == ("error", "validate")
    assert local.error == worker.error and "part-c" in local.error
    assert local.files == worker.files == {}


@pytest.mark.parametrize("act", [_stops_when_cancelled, _returns_when_cancelled, _finds_nothing_when_cancelled])
async def test_a_cancelled_build_stores_nothing_however_the_builder_ends(tmp_path, monkeypatch, act):
    for outcome in await _both(tmp_path, monkeypatch, act, cancel=True):
        assert (outcome.status, outcome.stage, outcome.error) == ("cancelled", "cancelled", None)
        assert outcome.files == {}


async def test_the_nodes_to_leave_out_reach_the_builder(tmp_path, monkeypatch):
    worker, local = await _both(tmp_path, monkeypatch, _built, exclude_nodes=["part-z", "part-d"])
    assert local.files == worker.files


def _one_element(x):
    """Builds a node as one triangle at ``x``."""

    def act(request, storage, derived_prefix, cancel_event):
        glb = patch_glb_provenance(
            one_element_glb({"1": [request.node, "*"]}, {"1": x}), _summary(request, derived_prefix).provenance
        )
        storage.put_bytes(f"{derived_prefix}/model.glb", glb)
        return _summary(request, derived_prefix)

    return act


PART_PREFIXES = {node: PREFIX.replace("/part-b/0123", f"/{node}/0123") for node in ("part-c", "part-d")}
PARTS = [{**OPTIONS, "node": node, "derived_prefix": prefix} for node, prefix in PART_PREFIXES.items()]


async def test_several_nodes_are_built_one_by_one_and_merged(tmp_path, monkeypatch):
    worker, local = await _both(tmp_path, monkeypatch, _one_element(0.0), parts=PARTS)
    assert worker.status == local.status == "done", (worker.error, local.error)
    assert set(local.files) == set(worker.files) and len(local.files) == 6  # a GLB and a summary each, and the merge
    assert local.files[KEY]["counts"] == worker.files[KEY]["counts"]


@pytest.fixture(params=["worker", "local"])
def build_group(request, tmp_path, monkeypatch):
    """Builds a group of two nodes, on a worker or without a queue: ``(storage, builder, build)``."""
    builder = _Builder(_one_element(1.0))
    register_asset_builder(CAPABILITY, lambda: builder)
    storage = _storage(tmp_path, request.param)

    async def build(force=False) -> dict:
        """What is stored after it."""
        options = {**OPTIONS, "parts": PARTS}
        if request.param == "worker":
            outcome = await _on_a_worker(storage, builder, options, force=force)
        else:
            outcome = await _without_a_queue(storage, builder, options, monkeypatch, force=force)
        assert (outcome.status, outcome.stage) == ("done", "ready"), outcome.error
        return outcome.files

    return storage, builder, build


def _places(files) -> dict:
    """Where the triangles of each stored model are."""
    return {key: sorted(drawn(data).values()) for key, data in files.items() if key.endswith(".glb")}


async def test_force_builds_every_node_of_a_group_again(build_group):
    _, builder, build = build_group
    nodes = [f"{prefix}/model.glb" for prefix in PART_PREFIXES.values()]
    merged = f"{PREFIX}/model.glb"
    assert _places(await build()) == {merged: [1.0, 1.0], **{key: [1.0] for key in nodes}}

    builder.calls, builder.act = [], _one_element(2.0)
    files = await build(force=True)

    assert [request.node for _, request, *_ in builder.calls] == list(PART_PREFIXES)
    assert _places(files) == {merged: [2.0, 2.0], **{key: [2.0] for key in nodes}}


async def test_a_group_without_force_is_merged_from_its_stored_nodes(build_group):
    storage, builder, build = build_group
    first = await build()
    for key in (KEY, f"{PREFIX}/model.glb"):
        await storage.delete(Scope.shared(), key)

    builder.calls, builder.act = [], _one_element(2.0)
    files = await build()

    assert builder.calls == []
    assert set(files) == set(first) and _places(files) == _places(first)


async def test_a_capability_without_a_builder_is_refused_before_a_job_starts(tmp_path, monkeypatch):
    with pytest.raises(HTTPException) as refused:
        await _without_a_queue(_storage(tmp_path, "local"), None, OPTIONS, monkeypatch)
    assert refused.value.status_code == 501 and CAPABILITY in refused.value.detail


async def test_a_build_that_ends_before_the_worker_looks_for_a_cancel_is_cancelled_too(tmp_path):
    class CancelledAsItBegins(_Queue):
        async def update(self, job_id, **fields):
            await super().update(job_id, **fields)
            if fields.get("stage") == "build":
                self.job.status = "cancelled"  # the worker's first look is two seconds away

    register_asset_builder(CAPABILITY, lambda: _Builder(lambda request, _, prefix, __: _summary(request, prefix)))
    storage = _storage(tmp_path, "worker")
    job = Job("job-1", "_synthetic/x", KEY, "queued", target_format="asset_build", conversion_options=OPTIONS)
    await _process_one("job-1", CancelledAsItBegins(job), storage, None, None)

    assert (job.status, job.stage) == ("cancelled", "cancelled")
    assert await _files(storage) == {}


async def test_force_builds_a_stored_one_again_without_a_queue(tmp_path):
    builder = _Builder(_built)
    register_asset_builder(CAPABILITY, lambda: builder)
    storage = _storage(tmp_path, "local")
    for force, built in ((False, 1), (False, 1), (True, 2)):
        job = await _submit(storage, force=force)
        await _ended(job)
        assert job.status == "done" and len(builder.calls) == built


async def test_the_build_uses_nothing_of_the_servers_loop(tmp_path):
    """The server's storage client belongs to its event loop: the build is given how to open its own."""

    class Described:
        """Only says how to open the store. Any other use is an AttributeError."""

        def process_spec(self):
            return real.process_spec()

    loops = []

    def stores_from_its_loop(request, storage, derived_prefix, cancel_event):
        loops.append(storage._loop)
        return _built(request, storage, derived_prefix, cancel_event)

    real = _storage(tmp_path, "local")
    register_asset_builder(CAPABILITY, lambda: _Builder(stores_from_its_loop))
    job = await _submit(Described())
    await _ended(job)

    assert job.status == "done", job.error
    assert loops[0] is not asyncio.get_running_loop()
    assert set(await _files(real)) == {KEY, f"{PREFIX}/model.glb"}


@pytest.fixture
def two_slots():
    """At least two local jobs at once: the default is one on a machine of fewer than four cores."""
    queue = local_queue.queue
    earlier = queue.limits
    queue.configure(dataclasses.replace(earlier, max_parallel=max(2, earlier.max_parallel)))
    yield
    queue.configure(earlier)


async def test_a_builder_that_blocks_holds_up_neither_the_server_nor_another_job(tmp_path, two_slots):
    release = threading.Event()

    def blocks(request, storage, derived_prefix, cancel_event):
        assert release.wait(30)
        return _built(request, storage, derived_prefix, cancel_event)

    builder = _Builder(blocks)
    register_asset_builder(CAPABILITY, lambda: builder)
    blocked = await _submit(_storage(tmp_path, "blocked"))
    try:
        while not builder.started.is_set():  # this loop, the server's, goes on
            await asyncio.sleep(0.01)
        register_asset_builder(f"{CAPABILITY}-other", lambda: _Builder(_built))
        other = await _submit(_storage(tmp_path, "other"), {**OPTIONS, "capability": f"{CAPABILITY}-other"})
        await _ended(other, timeout=10)
        assert other.status == "done" and blocked.status == "running"
    finally:
        release.set()
    await _ended(blocked)
    assert blocked.status == "done"


async def test_the_server_tells_no_other_server_of_its_own_job(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setenv("ADA_VIEWER_API_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("ADA_VIEWER_TOKEN", "t")
    monkeypatch.setattr("urllib.request.urlopen", lambda request, **_: sent.append(request.full_url))
    register_asset_builder(CAPABILITY, lambda: _Builder(_failing))
    job = await _submit(_storage(tmp_path, "local"))
    await _ended(job)
    assert job.status == "error" and sent == []


def test_a_server_that_stops_does_not_wait_for_a_builder(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(
        textwrap.dedent(
            """
            import asyncio, sys, threading
            from ada.assets.builders import register_asset_builder
            from ada.comms.rest import local_jobs
            from ada.comms.rest.scope import Scope
            from ada.comms.rest.storage import Storage

            started = threading.Event()

            class Blocks:
                def build(self, options, **_):
                    started.set()
                    threading.Event().wait(300)

            register_asset_builder("asset-build-parity", Blocks)
            local = {"path": sys.argv[1], "prefix": ""}
            local_jobs.start_worker_job(
                target_format="asset_build",
                source_key="_synthetic/x",
                derived_key=sys.argv[2],
                storage=Storage.from_spec({"storage_kind": "local", "s3": None, "local": local}),
                scope=Scope.shared(),
                conversion_options=dict(arg.split("=") for arg in sys.argv[3:]),
            )
            assert started.wait(60)
            print("stopping", flush=True)
            """
        ),
        encoding="utf-8",
    )
    options = [f"{k}={v}" for k, v in {**IDENTITY, "capability": CAPABILITY}.items()]
    env = {**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}
    done = subprocess.run(
        [sys.executable, str(script), str(tmp_path), KEY, *options], env=env, capture_output=True, text=True, timeout=90
    )
    assert done.returncode == 0 and "stopping" in done.stdout, done.stderr
