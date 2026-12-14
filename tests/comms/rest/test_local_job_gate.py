"""The local job transport judges a submission with the same gate as the queue transport."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from ada.comms.rest import db as db_module
from ada.comms.rest import worker_access as wa
from ada.comms.rest.job_transport import (
    JobRequest,
    LocalJobTransport,
    QueueJobTransport,
)
from ada.comms.rest.scope import Scope

from . import test_execution_policy as _policy_tests
from .test_execution_policy import _user
from .test_worker_access import _FakeQueue

# The fixtures of the queue-mode tests, so both modes are exercised against the same policy store.
policy_db = _policy_tests.policy_db
chose_worker = _policy_tests.chose_worker


def _conv(key: str, user) -> JobRequest:
    return JobRequest(source_key=key, target_format="glb", scope=Scope.shared(), feature="conversion", user=user)


def _local(monkeypatch, pool) -> tuple[LocalJobTransport, list]:
    transport = LocalJobTransport(None, pool=pool)
    started: list = []
    monkeypatch.setattr(transport, "_submit_worker_job", lambda req: started.append(req) or "started")
    return transport, started


@pytest.mark.asyncio
async def test_a_denying_policy_refuses_local_jobs_like_the_queue(policy_db, chose_worker, monkeypatch):
    policy_db["global"] = {"convert": {".ifc": ["native", "pyodide"]}}
    user = _user(sub="eng-1")
    queue = _FakeQueue(enqueued=[])
    with pytest.raises(HTTPException) as queue_exc:
        await QueueJobTransport(queue, {}, pool=lambda: object()).submit(_conv("m.ifc", user))

    transport, started = _local(monkeypatch, lambda: object())
    with pytest.raises(HTTPException) as exc:
        await transport.submit(_conv("m.ifc", user))
    assert (exc.value.status_code, exc.value.detail) == (queue_exc.value.status_code, queue_exc.value.detail)
    assert exc.value.status_code == 403
    assert started == []

    # An operation the policy still lists the worker for runs.
    assert await transport.submit(_conv("m.obj", user)) == "started"
    assert len(started) == 1


@pytest.mark.asyncio
async def test_a_user_without_worker_access_is_refused_locally(policy_db, chose_worker, monkeypatch):
    async def _no_access(pool, sub):
        return {"enabled": False, "allowed_capabilities": []}

    monkeypatch.setattr(db_module, "get_user_worker_access", _no_access)
    transport, started = _local(monkeypatch, lambda: object())
    with pytest.raises(HTTPException) as exc:
        await transport.submit(_conv("m.obj", _user()))
    assert exc.value.status_code == 403
    assert "worker pool access" in exc.value.detail
    assert started == []
    # An admin is not judged.
    await transport.submit(_conv("m.obj", _user(is_admin=True)))
    assert len(started) == 1


@pytest.mark.asyncio
async def test_without_a_database_local_jobs_are_unchanged(chose_worker, monkeypatch):
    async def _boom(*_a, **_k):
        raise AssertionError("no database, nothing to read")

    monkeypatch.setattr(db_module, "get_user_worker_access", _boom)
    monkeypatch.setattr(db_module, "get_execution_policy", _boom)
    transport, started = _local(monkeypatch, None)
    await transport.submit(_conv("m.ifc", _user()))
    assert len(started) == 1


@pytest.mark.asyncio
async def test_a_browser_choice_still_runs_locally_without_a_claim(policy_db, monkeypatch):
    """A claim lives in the job queue; with none, a claimable job runs here and the policy's
    worker rule (only judged for an explicit worker choice) is not applied."""
    policy_db["global"] = {"clash_check": {"*": ["pyodide"]}}
    transport = LocalJobTransport(None, pool=lambda: object())
    started: list = []
    monkeypatch.setattr(transport, "_submit_clash_check", lambda req: started.append(req) or "started")
    tok = wa.set_explicit_worker_choice(False)
    try:
        req = JobRequest(
            source_key="m.ifc",
            target_format="clash_check",
            scope=Scope.shared(),
            feature="clash_check",
            user=_user(),
        )
        assert await transport.submit(req) == "started"
    finally:
        wa.reset_explicit_worker_choice(tok)
    assert len(started) == 1
