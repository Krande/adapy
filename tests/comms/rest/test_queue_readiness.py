"""The API connects its queue in the background, and /readyz says whether it has."""

from __future__ import annotations

import dataclasses
import os
import tempfile
import time

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-queue-readiness-"))

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from ada.comms.rest import app as app_module
from ada.comms.rest.app import create_app
from ada.comms.rest.queue import JobQueue

from .test_worker_access import _settings


@pytest.fixture
def fast_backoff(monkeypatch):
    monkeypatch.setattr(app_module, "QUEUE_CONNECT_BACKOFF_START_S", 0.05)
    monkeypatch.setattr(app_module, "QUEUE_CONNECT_BACKOFF_MAX_S", 0.1)


def _queue_settings(tmp_path):
    s = _settings(tmp_path)
    return dataclasses.replace(s, queue=dataclasses.replace(s.queue, url="nats://nowhere.invalid:4222"))


def _fake_bus(monkeypatch, *, failures: int) -> dict:
    """A bus that refuses ``failures`` connects, then lets them through."""
    state = {"attempts": 0}

    async def connect(self, manage=True, name=None):
        state["attempts"] += 1
        if state["attempts"] <= failures:
            raise ConnectionError("no servers available")
        self._up = True

    async def noop(self, *a, **k):
        self._up = False

    async def get(self, job_id):
        if not self._up:
            raise HTTPException(status_code=503, detail="queue not connected")

    monkeypatch.setattr(JobQueue, "connect", connect)
    monkeypatch.setattr(JobQueue, "start_mirrors", lambda self: _async_none())
    monkeypatch.setattr(JobQueue, "close", noop)
    monkeypatch.setattr(JobQueue, "get", get)
    return state


async def _async_none():
    return None


def _wait_for(predicate, timeout=10.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def test_ready_once_a_late_queue_connects(tmp_path, monkeypatch, fast_backoff):
    state = _fake_bus(monkeypatch, failures=2)
    gate = {"open": False}
    real_connect = JobQueue.connect

    async def held(self, manage=True, name=None):
        # Keep the first attempts failing until the test has looked at the 503.
        if not gate["open"]:
            state["attempts"] += 1
            raise ConnectionError("no servers available")
        await real_connect(self, manage=manage, name=name)

    monkeypatch.setattr(JobQueue, "connect", held)
    with TestClient(create_app(_queue_settings(tmp_path))) as c:
        r = c.get("/readyz")
        assert r.status_code == 503
        assert r.json() == {"ready": False, "reason": "queue not connected"}
        assert c.get("/healthz").status_code == 200  # liveness is unchanged
        assert c.get("/api/convert/nope").status_code == 503
        # Two more failures, then the bus comes up.
        _wait_for(lambda: state["attempts"] >= 3)
        gate["open"] = True
        assert _wait_for(lambda: c.get("/readyz").status_code == 200)
        assert c.get("/readyz").json() == {"ready": True}
        assert c.get("/api/convert/nope").status_code == 404


def test_a_connect_that_fails_twice_is_retried(tmp_path, monkeypatch, fast_backoff):
    state = _fake_bus(monkeypatch, failures=2)
    with TestClient(create_app(_queue_settings(tmp_path))) as c:
        assert _wait_for(lambda: c.get("/readyz").status_code == 200)
        assert state["attempts"] == 3
        assert c.app.state.queue_connect_task.done()


def test_no_queue_is_ready(tmp_path):
    s = _settings(tmp_path)
    no_queue = dataclasses.replace(s, queue=dataclasses.replace(s.queue, url=None))
    with TestClient(create_app(no_queue)) as c:
        assert c.get("/readyz").status_code == 200
        assert c.get("/healthz").status_code == 200


def test_shutdown_cancels_a_connect_that_is_still_retrying(tmp_path, monkeypatch, fast_backoff):
    state = _fake_bus(monkeypatch, failures=10**9)
    with TestClient(create_app(_queue_settings(tmp_path))) as c:
        assert _wait_for(lambda: state["attempts"] >= 2)
        assert c.get("/readyz").status_code == 503
        task = c.app.state.queue_connect_task
        assert not task.done()
    assert task.done() and task.cancelled()
    attempts = state["attempts"]
    time.sleep(0.3)
    assert state["attempts"] == attempts  # nothing keeps retrying after shutdown
