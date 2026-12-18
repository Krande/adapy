"""Cancelling a job a queue-less server runs on its own loop (the procedural handlers)."""

from __future__ import annotations

import asyncio

import pytest

from ada.comms.rest import local_jobs
from ada.comms.rest.worker.cancel import is_cancelled


def _start(handler):
    return local_jobs._start_procedural_handler(
        target_format="procedural_export_xlsx",
        source_key="s",
        derived_key="d",
        conversion_options={},
        force_rebuild=False,
        scope=None,
        handler=handler,
        handler_kwargs={},
    )


@pytest.mark.asyncio
async def test_cancelling_a_running_in_loop_job_ends_it_cancelled_not_done():
    started = asyncio.Event()
    finished = []

    async def handler(*, job, queue, **_):
        await queue.update(job.job_id, stage="working")
        started.set()
        await asyncio.sleep(30)
        finished.append(True)
        await queue.update(job.job_id, status="done", stage="done", progress=1.0)

    job = _start(handler)
    await asyncio.wait_for(started.wait(), 5)
    assert job.status == local_jobs.STATUS_RUNNING

    assert local_jobs.registry.cancel(job.job_id) is True
    await asyncio.wait_for(asyncio.gather(job.task, return_exceptions=True), 5)

    assert job.status == local_jobs.STATUS_CANCELLED
    assert not finished, "the handler ran on after the cancel"
    assert local_jobs.local_queue.queue.snapshot()["running"] == []  # the slot is free


@pytest.mark.asyncio
async def test_a_handler_that_ignores_the_cancel_cannot_turn_it_into_done():
    release = asyncio.Event()
    started = asyncio.Event()

    async def handler(*, job, queue, **_):
        started.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            pass  # swallows the cancellation and reports done anyway
        await queue.update(job.job_id, status="done", stage="done")

    job = _start(handler)
    await asyncio.wait_for(started.wait(), 5)
    local_jobs.registry.cancel(job.job_id)
    await asyncio.wait_for(asyncio.gather(job.task, return_exceptions=True), 5)
    assert job.status == local_jobs.STATUS_CANCELLED


@pytest.mark.asyncio
async def test_the_handlers_cancel_check_sees_a_local_jobs_cancel():
    queue = local_jobs._LocalJobQueue(local_jobs.LocalJob("j", "p", "shared", None, "d"))
    assert await is_cancelled(queue, None, "j") is False
    queue.job.cancel_event.set()
    assert await is_cancelled(queue, None, "j") is True


@pytest.mark.asyncio
async def test_a_job_process_queue_answers_the_cancel_check_without_raising():
    import io
    from types import SimpleNamespace

    from ada.comms.rest.local_runner import PipeQueue

    queue = PipeQueue(SimpleNamespace(job_id="j"), io.StringIO())
    assert queue.is_job_cancelled("j") is False
    assert await is_cancelled(queue, None, "j") is False
    with pytest.raises(RuntimeError, match="needs a worker pool"):
        queue.some_other_verb  # every other unknown name still says so
