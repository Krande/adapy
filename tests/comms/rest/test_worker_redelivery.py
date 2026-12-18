"""Redeliveries of a job: a lapsed JetStream lease must never undo a finished job, nor start a
second run of one still running; a genuinely poisoned job still ends in an error. And a pool may
lease its jobs for longer (``ack_wait_s``).

The queue here is a real :class:`JobQueue` over an in-memory KV that keeps revisions, so the
compare-and-set writes run as they do against NATS.
"""

from __future__ import annotations

import os
import tempfile
import time
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest
from nats.js.errors import KeyNotFoundError, KeyWrongLastSequenceError, NotFoundError

from ada.comms.rest import queue as queue_module
from ada.comms.rest.config import QueueConfig
from ada.comms.rest.queue import Job, JobQueue
from ada.comms.rest.worker import pools
from ada.comms.rest.worker import process as process_module
from ada.comms.rest.worker.pools import (
    LEASE_FRESH_SECONDS,
    MAX_DELIVERIES,
    ack_wait_seconds,
)


class RevisionedKV:
    """Enough of ``nats.js.kv.KeyValue`` for the job record: ``get`` answers the revision, and
    ``update(last=)`` refuses a write over a newer one, as the server does. ``before_update`` lets a
    test slip another writer in between a read and its compare-and-set."""

    def __init__(self) -> None:
        self.store: dict[str, tuple[bytes, int]] = {}
        self.seq = 0
        self.before_update = None

    async def put(self, key: str, value: bytes) -> int:
        self.seq += 1
        self.store[key] = (value, self.seq)
        return self.seq

    async def get(self, key: str):
        if key not in self.store:
            raise KeyNotFoundError()
        value, rev = self.store[key]
        return SimpleNamespace(key=key, value=value, revision=rev)

    async def update(self, key: str, value: bytes, last: int | None = None) -> int:
        hook, self.before_update = self.before_update, None
        if hook is not None:
            await hook()
        if self.store.get(key, (None, 0))[1] != last:
            raise KeyWrongLastSequenceError()
        return await self.put(key, value)


def _queue() -> tuple[JobQueue, RevisionedKV]:
    q = JobQueue(QueueConfig(url=None, stream="s", subject="subj", kv_bucket="jobs", durable="d"))
    kv = RevisionedKV()
    q._kv = kv
    return q, kv


async def _job(q: JobQueue, **fields) -> Job:
    job = Job(job_id="job-1", source_key="_synthetic/x", derived_key="_derived/x.json", status="queued", **fields)
    await q._put(job)
    return job


@pytest.fixture
def audited(monkeypatch):
    """The audit rows written, and a handler that must not run unless a test says so."""
    rows: list[tuple] = []

    async def audit_done(db_pool, job_id, status, error, started_at):
        rows.append((job_id, status, error))

    def resolve(job):
        raise AssertionError("the job was run again")

    monkeypatch.setattr(process_module, "_audit_done", audit_done)
    monkeypatch.setattr(process_module, "resolve", resolve)
    return rows


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["done", "error", "cancelled"])
async def test_a_redelivery_of_a_finished_job_is_dropped_and_the_record_is_unchanged(audited, status):
    q, kv = _queue()
    await _job(q)
    await q.update("job-1", status=status, stage="done", progress=1.0)
    before = kv.store["job-1"]
    # The fourth delivery of a multi-hour job that ended seconds ago: no poison-pill error.
    await process_module._process_one("job-1", q, None, None, None, delivery_count=MAX_DELIVERIES + 1)
    assert kv.store["job-1"] == before and audited == []


@pytest.mark.asyncio
async def test_a_redelivery_of_a_job_another_delivery_is_running_is_deferred_not_run(audited):
    q, _ = _queue()
    await _job(q)
    await q.update("job-1", status="running", lease_owner="worker-a#1", lease_at=time.time())
    out = await process_module._process_one("job-1", q, None, None, None, delivery_count=2, lease_owner="worker-b#2")
    job = await q.get("job-1")
    # Not run (the handler would raise), not errored, still the first runner's -- and DEFER, so
    # the worker NAKs the message instead of acking it away.
    assert out == process_module.DEFER and audited == []
    assert job.status == "running" and job.lease_owner == "worker-a#1" and job.deferred_deliveries == 1


@pytest.mark.asyncio
async def test_a_deferred_delivery_is_nakd_with_a_delay_and_not_acked():
    from ada.comms.rest.worker import loop as loop_module

    class Msg:
        def __init__(self) -> None:
            self.calls: list = []

        async def ack(self):
            self.calls.append("ack")

        async def nak(self, delay=None):
            self.calls.append(("nak", delay))

    deferred, done = Msg(), Msg()
    await loop_module._settle_message(deferred, process_module.DEFER, "vendor", "job-1")
    await loop_module._settle_message(done, None, "vendor", "job-1")
    assert deferred.calls == [("nak", loop_module.defer_delay_seconds("vendor"))] and done.calls == ["ack"]
    # The delay: the pool's own lease window, never shorter than a dead runner's lease takes to go stale.
    assert loop_module.defer_delay_seconds("vendor") >= LEASE_FRESH_SECONDS


def test_the_defer_delay_follows_the_pools_ack_wait(monkeypatch):
    from ada.comms.rest.worker import loop as loop_module

    monkeypatch.setenv("ADA_WORKER_ACK_WAIT_S", "vendor=1800")
    assert loop_module.defer_delay_seconds("vendor") == 1800.0
    assert loop_module.defer_delay_seconds("base") == float(JobQueue._ACK_WAIT_SECONDS)


@pytest.mark.asyncio
async def test_many_deferred_duplicates_over_a_long_run_never_poison_it(audited):
    """A multi-hour job whose lease keeps lapsing: every redelivery finds it still running and is
    deferred. However many there are, the poison-pill guard does not count them."""
    q, _ = _queue()
    await _job(q)
    await q.update("job-1", status="running", lease_owner="worker-a#1", lease_at=time.time())
    for n in range(2, 30):
        out = await process_module._process_one(
            "job-1", q, None, None, None, delivery_count=n, lease_owner=f"worker-b#{n}"
        )
        assert out == process_module.DEFER
    job = await q.get("job-1")
    assert job.status == "running" and job.deferred_deliveries == 28 and audited == []
    # The run ends; the next redelivery is a duplicate of a finished job and is dropped.
    await q.update("job-1", status="done")
    assert await process_module._process_one("job-1", q, None, None, None, delivery_count=30) is None
    assert (await q.get("job-1")).status == "done" and audited == []


@pytest.mark.asyncio
async def test_when_the_runner_dies_a_deferred_delivery_runs_the_job(audited, monkeypatch):
    """Deferred while the first runner lived; the runner then died (its lease went stale): the
    delivery that comes back runs the job -- and its deferrals do not push it over the cap."""
    q, _ = _queue()
    await _job(q)
    await q.update("job-1", status="running", lease_owner="worker-a#1", lease_at=time.time())
    for n in range(2, 8):
        await process_module._process_one("job-1", q, None, None, None, delivery_count=n, lease_owner=f"w#{n}")
    await q.update("job-1", lease_at=time.time() - LEASE_FRESH_SECONDS - 5)  # worker-a is gone
    ran = []

    class Handler:
        skip_cached_short_circuit = True
        needs_source = False

        async def run(self, job, ctx):
            ran.append((await q.get(job.job_id)).lease_owner)
            await q.update(job.job_id, status="done")

    monkeypatch.setattr(process_module, "resolve", lambda job: Handler())
    monkeypatch.setattr(process_module, "_report_job_status_over_api", _noop)
    out = await process_module._process_one("job-1", q, None, None, None, delivery_count=8, lease_owner="w#8")
    assert out is None and ran == ["w#8"] and (await q.get("job-1")).status == "done" and audited == []


@pytest.mark.asyncio
async def test_a_running_job_whose_runner_went_quiet_is_run_by_the_redelivery(audited, monkeypatch):
    q, _ = _queue()
    await _job(q)
    await q.update("job-1", status="running", lease_owner="worker-a#1", lease_at=time.time() - LEASE_FRESH_SECONDS - 5)
    ran = []

    class Handler:
        skip_cached_short_circuit = True
        needs_source = False

        async def run(self, job, ctx):
            ran.append((await q.get(job.job_id)).lease_owner)
            await q.update(job.job_id, status="done")

    monkeypatch.setattr(process_module, "resolve", lambda job: Handler())
    monkeypatch.setattr(process_module, "_report_job_status_over_api", _noop)
    await process_module._process_one("job-1", q, None, None, None, delivery_count=2, lease_owner="worker-b#2")
    # Claimed for this delivery, then run.
    assert ran == ["worker-b#2"] and (await q.get("job-1")).status == "done"


async def _noop(*a, **kw):
    return None


@pytest.mark.asyncio
async def test_a_genuinely_poisoned_job_still_ends_in_an_error(audited):
    q, _ = _queue()
    await _job(q)  # never finished: every earlier delivery died before it could say anything
    await process_module._process_one("job-1", q, None, None, None, delivery_count=MAX_DELIVERIES + 1)
    job = await q.get("job-1")
    assert job.status == "error" and "delivery attempts" in job.error and job.stage == "aborted"
    assert audited == [("job-1", "error", job.error)]


@pytest.mark.asyncio
async def test_the_give_up_write_never_lands_over_a_job_that_finished_meanwhile(audited):
    """The poison-pill delivery read the job queued; the real run finishes before its write lands.
    The compare-and-set sees the newer revision, decides again, and leaves ``done`` alone -- and
    the audit row is not touched either."""
    q, kv = _queue()
    await _job(q)

    async def finish_first():
        await q.update("job-1", status="done", stage="done", progress=1.0)

    kv.before_update = finish_first
    await process_module._process_one("job-1", q, None, None, None, delivery_count=MAX_DELIVERIES + 1)
    assert (await q.get("job-1")).status == "done" and audited == []


@pytest.mark.asyncio
async def test_compare_and_set_retries_a_lost_race_and_decides_on_the_newer_record():
    q, kv = _queue()
    await _job(q)

    async def progress_meanwhile():
        await q.update("job-1", progress=0.5)

    kv.before_update = progress_meanwhile
    job = await q.update_unless_terminal("job-1", stage="loading")
    # Not terminal: written on the second try, over the newer record (its progress kept).
    assert job is not None and job.stage == "loading" and (await q.get("job-1")).progress == 0.5
    await q.update("job-1", status="done")
    assert await q.update_unless_terminal("job-1", status="error") is None
    assert (await q.get("job-1")).status == "done"
    assert await q.update_unless_terminal("missing", status="error") is None


@pytest.mark.asyncio
async def test_the_lease_is_refreshed_only_for_the_delivery_running_the_job():
    q, _ = _queue()
    await _job(q)
    await q.update("job-1", status="running", lease_owner="w#1", lease_at=1.0)
    assert await q.refresh_lease("job-1", "w#1") and (await q.get("job-1")).lease_at > 1.0
    assert not await q.refresh_lease("job-1", "w#2")
    await q.update("job-1", status="done")
    assert not await q.refresh_lease("job-1", "w#1")  # never a running status over a finished job
    assert (await q.get("job-1")).status == "done"


# --- a pool's own lease window ----------------------------------------------------------------------


def test_ack_wait_is_per_pool_from_the_environment():
    assert ack_wait_seconds("base", {}) is None
    assert ack_wait_seconds("vendor", {"ADA_WORKER_ACK_WAIT_S": "1800"}) == 1800.0
    env = {"ADA_WORKER_ACK_WAIT_S": "vendor=1800, other=900, 300"}
    assert ack_wait_seconds("VENDOR", env) == 1800.0 and ack_wait_seconds("other", env) == 900.0
    assert ack_wait_seconds("base", env) == 300.0  # the bare number: every pool not named
    assert ack_wait_seconds("base", {"ADA_WORKER_ACK_WAIT_S": "vendor=1800"}) is None
    assert ack_wait_seconds("x", {"ADA_WORKER_ACK_WAIT_S": "5"}) == pools.MIN_ACK_WAIT_SECONDS
    assert ack_wait_seconds("x", {"ADA_WORKER_ACK_WAIT_S": "soon"}) is None


class _FakeJs:
    def __init__(self, existing: float | None) -> None:
        self.existing = existing
        self.subscribed: list[dict] = []
        self.updated: list = []

    async def consumer_info(self, stream, durable):
        if self.existing is None:
            raise NotFoundError()
        return SimpleNamespace(config=SimpleNamespace(ack_wait=self.existing, durable_name=durable))

    async def add_consumer(self, stream, config):
        self.updated.append(config.ack_wait)
        self.existing = config.ack_wait

    async def pull_subscribe(self, subject, durable, config):
        self.subscribed.append({"durable": durable, "ack_wait": config.ack_wait})
        return "sub"


@pytest.mark.asyncio
async def test_ack_wait_reaches_a_new_consumer_and_an_existing_one():
    q, _ = _queue()
    q._js = js = _FakeJs(existing=None)
    await q.pull_subscribe("vendor", ack_wait_s=1800)
    assert js.subscribed[-1] == {"durable": "d-vendor", "ack_wait": 1800.0} and js.updated == []
    # A durable consumer that exists keeps its config unless told: an explicit window is applied.
    q._js = js = _FakeJs(existing=180.0)
    await q.pull_subscribe("vendor", ack_wait_s=1800)
    assert js.updated == [1800.0]
    # The default never changes an existing consumer (pods of one pool could disagree).
    q._js = js = _FakeJs(existing=1800.0)
    await q.pull_subscribe("vendor")
    assert js.updated == [] and js.subscribed[-1]["ack_wait"] == float(JobQueue._ACK_WAIT_SECONDS)


# --- the job's identity, for a plugin that recognises its own redeliveries ---------------------------


ENTRY_MODULE = "_test_identity_plugin"


def _install_entrypoint(monkeypatch, fn) -> None:
    import sys
    import types

    import ada.plugins as plugins_mod

    mod = types.ModuleType(ENTRY_MODULE)
    mod.run = fn
    monkeypatch.setitem(sys.modules, ENTRY_MODULE, mod)
    monkeypatch.setattr(plugins_mod, "plugin_backend_spec", lambda pid: {"job_entrypoint": f"{ENTRY_MODULE}:run"})


async def _run_plugin(monkeypatch, delivery: int) -> None:
    from ada.comms.rest.formats import plugin as plugin_mod
    from ada.comms.rest.formats.registry import JobContext

    async def audit_done(*a, **kw):
        return None

    monkeypatch.setattr(plugin_mod, "_audit_done", audit_done)

    class Storage:
        async def put_bytes(self, scope, key, data, **kw):
            return None

    class Queue:
        async def update(self, job_id, **kw):
            return None

    job = Job(
        job_id="job-7",
        source_key="_synthetic/plugin",
        derived_key="_derived/s.json",
        status="running",
        target_format="plugin_job",
        conversion_options={"plugin_id": "demo", "options": {}},
    )
    ctx = JobContext(scope=object(), storage=Storage(), queue=Queue(), db_pool=None, started_at=0.0, delivery=delivery)
    await plugin_mod.PluginJobHandler().run(job, ctx)


@pytest.mark.asyncio
async def test_an_entrypoint_that_asks_gets_the_job_id_and_the_delivery(monkeypatch):
    seen = {}

    def run(options, *, storage, scope, on_progress, derived_prefix, job_id, delivery):
        seen.update(job_id=job_id, delivery=delivery)
        return {"ok": True}

    _install_entrypoint(monkeypatch, run)
    await _run_plugin(monkeypatch, delivery=4)
    assert seen == {"job_id": "job-7", "delivery": 4}


@pytest.mark.asyncio
async def test_an_entrypoint_that_does_not_ask_is_called_as_before(monkeypatch):
    seen = []

    def run(options, *, storage, scope, on_progress, derived_prefix):
        seen.append(True)
        return {"ok": True}

    _install_entrypoint(monkeypatch, run)
    await _run_plugin(monkeypatch, delivery=2)
    assert seen == [True]


@pytest.mark.asyncio
async def test_the_delivery_number_reaches_the_handler_from_the_worker(audited, monkeypatch):
    q, _ = _queue()
    await _job(q)
    got = []

    class Handler:
        skip_cached_short_circuit = True
        needs_source = False

        async def run(self, job, ctx):
            got.append(ctx.delivery)

    monkeypatch.setattr(process_module, "resolve", lambda job: Handler())
    monkeypatch.setattr(process_module, "_report_job_status_over_api", _noop)
    await process_module._process_one("job-1", q, None, None, None, delivery_count=3, lease_owner="w#1")
    assert got == [3]


# --- plain updates are compare-and-set; a queue-mode cancel never rewrites a finished job --------


@pytest.mark.asyncio
async def test_an_update_racing_a_lease_refresh_keeps_the_refreshed_lease():
    q, kv = _queue()
    await _job(q)
    await q.update("job-1", status="running", lease_owner="w#1", lease_at=1.0)

    async def refresh():  # the worker's heartbeat lands between update's read and its write
        assert await q.refresh_lease("job-1", "w#1")

    kv.before_update = refresh
    await q.update("job-1", stage="meshing")
    job = await q.get("job-1")
    assert job.stage == "meshing"
    assert job.lease_at > 1.0


@pytest.mark.asyncio
async def test_update_keeps_the_cancel_guard_and_a_missing_job_answers_none():
    q, _ = _queue()
    assert await q.update("nope", stage="x") is None
    await _job(q)
    await q.update("job-1", status="cancelled", error="cancelled by user")
    job = await q.update("job-1", status="done", error=None, progress=0.5)
    assert (job.status, job.error, job.progress) == ("cancelled", "cancelled by user", 0.5)


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["done", "error"])
async def test_queue_cancel_leaves_a_finished_job_alone(status):
    from ada.comms.rest.job_transport import QueueJobTransport

    q, _ = _queue()
    await _job(q)
    await q.update("job-1", status=status, error="boom" if status == "error" else None)
    transport = QueueJobTransport.__new__(QueueJobTransport)
    transport._queue = q
    assert await transport.cancel("job-1") is False
    assert (await q.get("job-1")).status == status


@pytest.mark.asyncio
async def test_queue_cancel_cancels_a_live_job_and_false_for_a_missing_one():
    from ada.comms.rest.job_transport import QueueJobTransport

    q, _ = _queue()
    await _job(q)
    transport = QueueJobTransport.__new__(QueueJobTransport)
    transport._queue = q
    assert await transport.cancel("job-1") is True
    assert (await q.get("job-1")).status == "cancelled"
    assert await transport.cancel("nope") is False


@pytest.mark.asyncio
async def test_an_update_that_keeps_losing_its_race_is_still_written(monkeypatch):
    """A terminal state must never be silently dropped under contention: after the retry budget the
    plain update writes unconditionally, with a warning."""
    q, kv = _queue()
    monkeypatch.setattr(JobQueue, "_UPDATE_BUDGET_S", 0.05)
    monkeypatch.setattr(JobQueue, "_UPDATE_BACKOFF_S", (0.001, 0.002))
    await _job(q)
    await q.update("job-1", status="running", lease_owner="w#1", lease_at=1.0)

    real_update = kv.update

    async def always_raced(key, value, last=None):
        await q._kv.put(key, kv.store[key][0])  # another writer lands first, every time
        return await real_update(key, value, last=last)

    kv.update = always_raced
    warnings: list[str] = []
    monkeypatch.setattr(queue_module.logger, "warning", lambda msg, *a: warnings.append(msg % a))
    job = await q.update("job-1", status="done", stage="done", progress=1.0)
    kv.update = real_update
    assert job is not None and job.status == "done"
    stored = await q.get("job-1")
    assert (stored.status, stored.progress) == ("done", 1.0)
    assert any("unconditionally" in w for w in warnings)


@pytest.mark.asyncio
async def test_a_cancel_landing_during_the_update_fallback_stays_cancelled(monkeypatch):
    """After the retry budget the write is still conditional on the revision, so a cancel written
    between its read and its write is re-read, not overwritten by the stale record."""
    q, kv = _queue()
    monkeypatch.setattr(JobQueue, "_UPDATE_BUDGET_S", 0.0)
    monkeypatch.setattr(JobQueue, "_UPDATE_BACKOFF_S", (0.001, 0.002))
    await _job(q)
    await q.update("job-1", status="running", lease_owner="w#1", lease_at=1.0)

    real_update = kv.update
    calls = {"n": 0}

    async def racing(key, value, last=None):
        calls["n"] += 1
        if calls["n"] <= JobQueue._CAS_ATTEMPTS:
            await q._kv.put(key, kv.store[key][0])  # budget phase: always out-raced
        elif calls["n"] == JobQueue._CAS_ATTEMPTS + 1:
            cancelled = Job.from_json(kv.store[key][0])
            cancelled.status = "cancelled"
            cancelled.error = "cancelled by user"
            await q._kv.put(key, cancelled.to_json())  # the cancel lands before the fallback's write
        return await real_update(key, value, last=last)

    kv.update = racing
    job = await q.update("job-1", status="done", stage="done", progress=1.0)
    kv.update = real_update
    assert job is not None and job.status == "cancelled"
    stored = await q.get("job-1")
    assert (stored.status, stored.error, stored.progress) == ("cancelled", "cancelled by user", 1.0)


@pytest.mark.asyncio
async def test_update_if_still_answers_none_when_it_gives_up():
    q, kv = _queue()
    await _job(q)
    real_update = kv.update

    async def always_raced(key, value, last=None):
        await q._kv.put(key, kv.store[key][0])
        return await real_update(key, value, last=last)

    kv.update = always_raced
    assert await q.update_if("job-1", lambda j: True, status="running") is None
    assert (await q.get("job-1")).status == "queued"
