"""Shared fixtures for the REST tests."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def _a_fresh_local_job_queue(monkeypatch):
    """Each test gets its own local job queue (``local_queue``), roomy enough not to queue.

    The queue is module-level, like the job registry, so a job an earlier test left running (a
    plugin job that is meant never to finish, a cancelled sleeper) would otherwise hold a slot into
    every later test -- on a two-core runner the default cap is one, and the whole suite would wait
    behind it. Tests of the queue itself configure the limits they mean.
    """
    try:
        from ada.comms.rest import local_queue
    except ImportError:  # a test env without the REST stack
        yield
        return
    monkeypatch.setattr(local_queue, "queue", local_queue.LocalJobQueue(local_queue.limits_from(64)))
    yield


@pytest.fixture
def inline_local_jobs(monkeypatch):
    """Worker jobs of a queue-less server run on a thread of this process (``local_jobs.ENV_INLINE``),
    for a test that registers a provider or patches a reader here, which a job process would not
    see. The job process itself is covered by ``test_local_worker_jobs`` and ``test_local_job_start``."""
    monkeypatch.setenv("ADA_LOCAL_JOBS_INLINE", "1")


@pytest.fixture
def queued_stores(monkeypatch):
    """``queued_stores(app)``: give a running app the metadata stores a server WITH a queue is built
    with. The app picks them once, from its job transport, so flipping ``JobQueue.enabled`` after
    start-up no longer changes them."""
    import dataclasses

    def apply(app) -> None:
        ctx = app.state.rest
        monkeypatch.setattr(
            app.state, "rest", dataclasses.replace(ctx, stores=dataclasses.replace(ctx.stores, local=False))
        )

    return apply
