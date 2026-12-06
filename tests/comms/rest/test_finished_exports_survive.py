"""A finished provider export is not lost to the queue or to a resume, and a long one is waited for.

* The worker's poison-pill guard ("exceeded N delivery attempts") is a verdict on DELIVERIES: a
  run's wait keeps waiting while the job record still moves, and the work's own ``done`` replaces
  the write-off (``JobQueue.finish``); progress writes are compare-and-set, never a whole-record put
  that loses a lease refresh or a deferred-delivery count.
* A resumed sweep re-attaches to an earlier fetch only while what it staged is still staged.
* How long core waits for a fetch: the run's choice, else the provider's, per target.
* Staging classes and the staging retention's setting.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from ada.comms.rest import run_driver
from ada.comms.rest.queue import (
    JOB_STATUS_DONE,
    JOB_STATUS_ERROR,
    JOB_STATUS_RUNNING,
    POISON_ERROR_PREFIX,
    POISON_STAGE,
    Job,
    is_poison_aborted,
)
from ada.comms.rest.routes import asset_sweeps
from ada.comms.rest.staging_classes import (
    IN_USE,
    ORPHANED,
    PUBLISHABLE,
    StagedSummary,
    classify_staging,
    summary_from_json,
)
from ada.comms.rest.staging_retention import parse_staging_retention

POISON = f"{POISON_ERROR_PREFIX} 3 delivery attempts on this job (prior runs likely crashed the worker process)."


def _poison(updated_at: float) -> dict:
    return {"status": JOB_STATUS_ERROR, "stage": POISON_STAGE, "error": POISON, "updated_at": updated_at}


# --- the poison-pill write-off ------------------------------------------------------------------


def test_only_the_guards_write_off_is_poison_aborted():
    assert is_poison_aborted(_poison(1.0))
    assert is_poison_aborted(Job(job_id="j", source_key="", derived_key="", status=JOB_STATUS_ERROR,
                                 stage=POISON_STAGE, error=POISON))  # fmt: skip
    assert not is_poison_aborted({"status": JOB_STATUS_ERROR, "stage": "plugin", "error": "boom"})
    assert not is_poison_aborted({"status": JOB_STATUS_RUNNING, "stage": POISON_STAGE, "error": POISON})


def _ctx(payloads: list[dict]):
    seen = iter(payloads)
    last = {"p": payloads[0]}

    async def status(job_id):
        last["p"] = next(seen, last["p"])
        return SimpleNamespace(status=last["p"]["status"], payload=last["p"])

    async def cancel(job_id):
        return True

    return SimpleNamespace(jobs=SimpleNamespace(status=status, cancel=cancel))


async def _running():
    return "running"


@pytest.mark.asyncio
async def test_a_run_waits_out_a_write_off_while_the_job_still_moves_and_takes_its_done(monkeypatch):
    clock = iter(range(0, 10**6, 10))
    monkeypatch.setattr(run_driver.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(run_driver, "POISON_ALIVE_S", 100.0)
    # Written off, but its record keeps moving (the first delivery's progress), then done.
    moving = [_poison(float(i)) for i in range(1, 30)]
    ctx = _ctx([{"status": "running"}] + moving + [{"status": JOB_STATUS_DONE}])
    await run_driver.wait_for_job(ctx, "j", timeout_s=10**5, beat=_running, poll_s=0)


@pytest.mark.asyncio
async def test_a_write_off_whose_record_stops_moving_fails_the_wait(monkeypatch):
    clock = iter(range(0, 10**6, 10))
    monkeypatch.setattr(run_driver.time, "monotonic", lambda: float(next(clock)))
    monkeypatch.setattr(run_driver, "POISON_ALIVE_S", 100.0)
    ctx = _ctx([{"status": "running"}, _poison(5.0)])
    with pytest.raises(RuntimeError, match="delivery attempts"):
        await run_driver.wait_for_job(ctx, "j", timeout_s=10**5, beat=_running, poll_s=0)


class _KV:
    """Enough of a NATS KV bucket for ``JobQueue.update_if``: revisions and compare-and-set."""

    def __init__(self):
        self.data: dict[str, tuple[bytes, int]] = {}
        self.rev = 0

    async def get(self, key):
        value, rev = self.data[key]
        return SimpleNamespace(value=value, revision=rev)

    async def update(self, key, value, last):
        from nats.js.errors import KeyWrongLastSequenceError

        if self.data[key][1] != last:
            raise KeyWrongLastSequenceError()
        self.rev += 1
        self.data[key] = (value, self.rev)

    async def put(self, key, value):
        self.rev += 1
        self.data[key] = (value, self.rev)


def _queue_with(job: Job):
    from ada.comms.rest.queue import JobQueue

    q = JobQueue.__new__(JobQueue)
    kv = _KV()
    kv.data[job.job_id] = (job.to_json(), 1)
    q._kv = kv
    q._wrote = lambda _kv: None
    return q, kv


@pytest.mark.asyncio
async def test_progress_never_puts_back_a_count_or_a_lease_and_the_work_replaces_a_write_off():
    job = Job(job_id="j", source_key="", derived_key="", status=JOB_STATUS_RUNNING, deferred_deliveries=2, lease_at=5.0)
    q, kv = _queue_with(job)
    assert await q.update_progress("j", "export", 0.5)
    got = Job.from_json(kv.data["j"][0])
    assert (got.stage, got.progress, got.deferred_deliveries, got.lease_at) == ("export", 0.5, 2, 5.0)

    # Written off by the guard: progress only stamps the record, the work's done replaces it.
    kv.data["j"] = (Job(job_id="j", source_key="", derived_key="", status=JOB_STATUS_ERROR, stage=POISON_STAGE,
                        error=POISON).to_json(), 9)  # fmt: skip
    assert await q.update_progress("j", "export", 0.9)
    assert Job.from_json(kv.data["j"][0]).stage == POISON_STAGE
    assert await q.finish("j", status=JOB_STATUS_DONE, stage="ready", progress=1.0, error=None) is not None
    assert Job.from_json(kv.data["j"][0]).status == JOB_STATUS_DONE

    # Any other ending stays: a cancelled job is not turned into done.
    kv.data["j"] = (Job(job_id="j", source_key="", derived_key="", status="cancelled").to_json(), 11)
    assert await q.finish("j", status=JOB_STATUS_DONE) is None
    assert not await q.update_progress("j", "export", 0.1)


# --- resume re-attaches only to staging that is still there -------------------------------------


def _storage(present: set[str]):
    async def list_prefix(scope, prefix):
        sid = prefix.rstrip("/").rsplit("/", 1)[-1]
        return [SimpleNamespace(key=f"{prefix}x")] if sid in present else []

    return SimpleNamespace(storage=SimpleNamespace(list_prefix=list_prefix))


@pytest.mark.asyncio
async def test_missing_staging_all_gone_some_gone_or_nothing_staged():
    summary = {"asset_staging_ids": ["a", "b", "c"]}
    assert await asset_sweeps._missing_staging(_storage(set()), summary) is None
    assert await asset_sweeps._missing_staging(_storage({"b"}), summary) == ["a", "c"]
    assert await asset_sweeps._missing_staging(_storage({"a", "b", "c"}), summary) == []
    assert await asset_sweeps._missing_staging(_storage(set()), {"asset_nothing": True}) == []


# --- how long core waits for a fetch ------------------------------------------------------------


def test_fetch_timeout_by_run_setting_then_entry_then_default_per_target():
    entry = {"fetch_timeout_s": {"geom": 20 * 3600, "default": 8 * 3600}}
    assert asset_sweeps.fetch_timeout(entry, "geom") == 20 * 3600
    assert asset_sweeps.fetch_timeout(entry, "tree") == 8 * 3600
    assert asset_sweeps.fetch_timeout(entry) == 20 * 3600  # no target: the longest
    assert asset_sweeps.fetch_timeout(entry, "tree", {"fetch_timeout_s": 12 * 3600}) == 12 * 3600
    assert asset_sweeps.fetch_timeout({"fetch_timeout_s": 3600}, "geom") == 3600
    assert asset_sweeps.fetch_timeout({}, "geom") == asset_sweeps.FETCH_TIMEOUT_S
    assert asset_sweeps.fetch_timeout({"fetch_timeout_s": 10**9}) == asset_sweeps.MAX_FETCH_TIMEOUT_S
    assert asset_sweeps.fetch_timeout({"fetch_timeout_s": True}) == asset_sweeps.FETCH_TIMEOUT_S


# --- staging classes ----------------------------------------------------------------------------

NOW = datetime(2026, 1, 10, tzinfo=timezone.utc)


def _g(hours_old: float) -> dict:
    return {"bytes": 1, "newest": NOW - timedelta(hours=hours_old)}


def _s(key, ids, day, collection="ABC", target="tree", status="ok"):
    return StagedSummary(key=key, ids=tuple(ids), collection=collection, target=target,
                         produced_at=datetime(2026, 1, day, tzinfo=timezone.utc), status=status, plugin="p")  # fmt: skip


def test_classes_newest_export_publishable_older_or_unnamed_orphaned_live_in_use():
    groups = {"new": _g(5), "old": _g(5), "lost": _g(5), "fresh": _g(0.1), "busy": _g(5), "failed": _g(5)}
    summaries = [
        _s("k2", ["new"], 2),
        _s("k1", ["old"], 1),
        _s("k3", ["failed"], 3, target="geom", status="error"),
    ]
    got = classify_staging(groups, summaries, now=NOW, in_flight_ids={"busy"})
    assert {k: v["class"] for k, v in got.items()} == {
        "new": PUBLISHABLE,
        "old": ORPHANED,
        "lost": ORPHANED,
        "fresh": IN_USE,
        "busy": IN_USE,
        "failed": ORPHANED,
    }
    assert "newer export" in got["old"]["reason"]
    assert got["new"]["collection"] == "ABC"


def test_a_live_sweep_older_than_the_staging_keeps_it_in_use():
    got = classify_staging({"x": _g(5)}, [], now=NOW, live_since=NOW - timedelta(hours=6))
    assert got["x"]["class"] == IN_USE


def test_summary_from_json_reads_parts_and_the_export_it_belongs_to():
    s = summary_from_json("k", {"summary": {"project": "ABC", "sweep_target": "geom", "asset_staging_ids": ["a", "a", "b"],
                                            "produced_at": "2026-01-02T00:00:00"}})  # fmt: skip
    assert s.ids == ("a", "b") and s.collection == "ABC" and s.target == "geom"
    assert s.produced_at.tzinfo is not None
    assert summary_from_json("k", {"status": "ok"}) is None


def test_staging_retention_setting_is_a_dry_run_unless_asked():
    assert parse_staging_retention({}) == {"older_than_days": None, "dry_run": True}
    assert parse_staging_retention({"older_than_days": 7, "dry_run": False}) == {"older_than_days": 7, "dry_run": False}
    for bad in ({"older_than_days": 0}, {"older_than_days": True}, {"dry_run": "no"}, []):
        with pytest.raises(ValueError):
            parse_staging_retention(bad)
