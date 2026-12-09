"""A local job's state changes one way (``local_jobs._apply_update``), whoever reports it: a job
process, a worker handler run in this process (``_LocalJobQueue``) or a plugin job's thread. Once a
job has a verdict, a late update leaves it alone."""

from __future__ import annotations

import asyncio

import pytest

from ada.comms.rest import local_jobs


def _job() -> local_jobs.LocalJob:
    return local_jobs.LocalJob(job_id="local-x", plugin_id="k", scope_kind="shared", scope_id=None, derived_key="d")


def test_a_handler_in_this_process_cannot_turn_a_cancelled_job_back_to_done():
    job = _job()
    queue = local_jobs._LocalJobQueue(job)
    asyncio.run(queue.update(job.job_id, status=local_jobs.STATUS_CANCELLED, stage="cancelled"))
    asyncio.run(queue.update(job.job_id, status=local_jobs.STATUS_DONE, stage="done", progress=1.0))
    assert (job.status, job.stage) == (local_jobs.STATUS_CANCELLED, "cancelled")


def test_a_late_update_after_the_age_sweep_is_dropped():
    job = _job()
    job.status, job.stage, job.error = local_jobs.STATUS_ERROR, "timeout", "too old"
    asyncio.run(local_jobs._LocalJobQueue(job).update(job.job_id, stage="upload", progress=0.9, error=None))
    assert (job.stage, job.error) == ("timeout", "too old")


@pytest.mark.parametrize("status", [local_jobs.STATUS_DONE, local_jobs.STATUS_ERROR, local_jobs.STATUS_CANCELLED])
def test_every_verdict_is_accepted_once(status):
    job = _job()
    local_jobs._apply_update(job, {"status": status, "error": "e" if status == local_jobs.STATUS_ERROR else None})
    assert job.status == status


def test_the_inline_relay_applies_what_the_runner_writes():
    job = _job()
    relay = local_jobs._UpdateRelay(job)
    relay.write('{"update": {"stage": "clash", "progress": 0.5}}\n{"upd')
    assert (job.stage, job.progress) == ("clash", 0.5)
    relay.write('ate": {"status": "done", "stage": "ready", "progress": 1.0}}\n')
    assert job.status == local_jobs.STATUS_DONE
