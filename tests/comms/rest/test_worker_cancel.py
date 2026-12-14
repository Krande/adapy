"""A cancel reaches a worker job with or without a database (``worker.cancel.is_cancelled``), and a
cancelled queue record stays cancelled whatever the worker reports after it (``JobQueue.update``)."""

from __future__ import annotations

import pytest

from ada.comms.rest import db as db_module
from ada.comms.rest.config import QueueConfig
from ada.comms.rest.queue import Job, JobQueue
from ada.comms.rest.worker.cancel import is_cancelled


class _Kv:
    def __init__(self):
        self.store: dict[str, bytes] = {}
        self.rev = 0

    async def get(self, key):
        rev = self.rev

        class _Entry:
            value = self.store[key]
            revision = rev

        return _Entry()

    async def put(self, key, value):
        self.store[key] = value if isinstance(value, bytes) else value.encode()
        self.rev += 1

    async def update(self, key, value, last=None):
        await self.put(key, value)


def _queue_with(job: Job) -> JobQueue:
    q = JobQueue(QueueConfig(url="nats://unused", stream="s", subject="subj", kv_bucket="jobs", durable="d"))
    q._kv = _Kv()
    q._kv.store[job.job_id] = job.to_json().encode() if isinstance(job.to_json(), str) else job.to_json()
    q._wrote = lambda kv: None
    return q


def _job(status="running") -> Job:
    return Job(job_id="j1", source_key="a.ifc", derived_key="d", status=status, target_format="glb")


@pytest.mark.asyncio
async def test_without_a_database_the_queue_record_carries_the_cancel():
    q = _queue_with(_job("running"))
    assert not await is_cancelled(q, None, "j1")
    await q.update("j1", status="cancelled", error="cancelled by user")
    assert await is_cancelled(q, None, "j1")


@pytest.mark.asyncio
async def test_with_a_database_the_audit_row_is_read(monkeypatch):
    async def _cancelled(_pool, _job_id):
        return True

    monkeypatch.setattr(db_module, "audit_is_cancelled", _cancelled)
    assert await is_cancelled(None, object(), "j1")


@pytest.mark.asyncio
async def test_a_failed_lookup_reads_as_not_cancelled(monkeypatch):
    async def _boom(_pool, _job_id):
        raise RuntimeError("db down")

    monkeypatch.setattr(db_module, "audit_is_cancelled", _boom)
    assert not await is_cancelled(None, object(), "j1")


@pytest.mark.asyncio
async def test_a_worker_cannot_report_a_cancelled_job_done():
    q = _queue_with(_job("running"))
    await q.update("j1", status="cancelled", error="cancelled by user")
    job = await q.update("j1", status="done", stage="ready", progress=1.0, error=None)
    assert (job.status, job.error, job.stage, job.progress) == ("cancelled", "cancelled by user", "ready", 1.0)
