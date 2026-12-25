"""Every path that records a terminal failure must capture its input.

They are genuinely separate: ``_audit`` inserts for in-process work, the worker
patches by job id, in-browser conversions patch through ``audit/local``, browser
load/render failures insert through ``audit/view``, browser claims end through
``browser-jobs/{id}/complete``, a database-less worker reports through
``jobs/{id}/status``, and a queue-less server patches its own local jobs. Each
calls the db layer directly, so a hook that covers only some of them silently
exempts the rest (the local-job one cost every locally run FEA bake its copy).
The local-job funnel is pinned in ``test_local_worker_jobs``.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import db as dbm  # noqa: E402
from ada.comms.rest import failure_capture  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)

JOB_ID = "wasm-abc123"
DERIVED = "_derived/m.ifc.glb"
PRESERVED = "cafebabe.glb"


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


@pytest.fixture
def harness(monkeypatch, tmp_path):
    """Client with the db layer stubbed and capture spied."""
    captured: list[dict] = []
    written: list[dict] = []

    async def fake_owner(pool, job_id):
        from ada.comms.rest.auth import User

        return {"user_sub": User.local_dev().sub}

    async def fake_update(pool, **kw):
        written.append(kw)

    async def fake_insert(pool, **kw):
        written.append(kw)

    async def fake_capture(storage, pool, db_module, *, scope, key, action=None):
        captured.append({"key": key, "action": action})
        return PRESERVED

    async def fake_capture_for_job(storage, pool, db_module, job_id):
        captured.append({"job_id": job_id})
        return PRESERVED

    monkeypatch.setattr(dbm, "get_audit_owner_by_job", fake_owner)
    monkeypatch.setattr(dbm, "update_audit_by_job", fake_update)
    monkeypatch.setattr(dbm, "insert_audit", fake_insert)
    monkeypatch.setattr(failure_capture, "capture", fake_capture)
    monkeypatch.setattr(failure_capture, "capture_for_job", fake_capture_for_job)

    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        app.state.db_pool = object()
        yield client, captured, written
        app.state.db_pool = None  # a stand-in: the shutdown has no pool to close


# ── in-browser conversions (audit/local) ──────────────────────────────────


def test_a_browser_conversion_failure_captures(harness):
    client, captured, written = harness
    r = client.post(f"/api/scopes/user:me/audit/local/{JOB_ID}", json={"status": "error"})
    assert r.status_code == 200, r.text
    assert captured == [{"job_id": JOB_ID}], "the WASM pipeline must not be exempt"
    assert written[0]["failure_key"] == PRESERVED


@pytest.mark.parametrize("status", ["done", "ok", "skipped", "cancelled"])
def test_a_browser_conversion_success_captures_nothing(harness, status):
    client, captured, written = harness
    assert client.post(f"/api/scopes/user:me/audit/local/{JOB_ID}", json={"status": status}).status_code == 200
    assert captured == []
    assert written[0]["failure_key"] is None


# ── browser load / render (audit/view) ────────────────────────────────────


@pytest.mark.parametrize("status", ["error", "failed"])
def test_a_failed_model_load_captures_the_blob_it_read(harness, status):
    client, captured, written = harness
    r = client.post("/api/scopes/user:me/audit/view", json={"key": DERIVED, "status": status})
    assert r.status_code == 201, r.text
    # Derived, and captured anyway: for a render the artifact IS the input.
    assert captured == [{"key": DERIVED, "action": "view"}]
    assert written[0]["failure_key"] == PRESERVED


def test_a_failed_render_window_is_captured_under_the_render_action(harness):
    client, captured, written = harness
    r = client.post(
        "/api/scopes/user:me/audit/view",
        json={"key": DERIVED, "status": "error", "client_metrics": {"kind": "render"}},
    )
    assert r.status_code == 201, r.text
    assert captured == [{"key": DERIVED, "action": "render"}]


def test_a_successful_view_captures_nothing(harness):
    client, captured, written = harness
    assert client.post("/api/scopes/user:me/audit/view", json={"key": DERIVED, "status": "ok"}).status_code == 201
    assert captured == []
    assert written[0]["failure_key"] is None


# ── a database-less worker reporting through jobs/{id}/status ─────────────


@pytest.fixture
def status_harness(harness, monkeypatch):
    from types import SimpleNamespace

    from ada.comms.rest.scope import Scope

    client, captured, written = harness
    jobs = client.app.state.rest.jobs

    async def fake_status(job_id):
        return SimpleNamespace(scope=Scope.shared())

    monkeypatch.setattr(jobs, "require", lambda feature: None, raising=False)
    monkeypatch.setattr(jobs, "status", fake_status, raising=False)
    return client, captured, written


def test_a_job_status_report_of_an_error_captures(status_harness):
    client, captured, written = status_harness
    r = client.post(f"/api/jobs/{JOB_ID}/status", json={"status": "error", "error": "boom"})
    assert r.status_code == 200, r.text
    assert captured == [{"job_id": JOB_ID}]
    assert written[0]["failure_key"] == PRESERVED


def test_a_job_status_report_of_done_captures_nothing(status_harness):
    client, captured, written = status_harness
    assert client.post(f"/api/jobs/{JOB_ID}/status", json={"status": "done"}).status_code == 200
    assert captured == []
    assert written[0]["failure_key"] is None


# ── a browser claim ending (browser-jobs/{id}/complete) ───────────────────


@pytest.mark.parametrize("status,expect", [("error", PRESERVED), ("done", None)])
def test_a_browser_claim_ending_captures_on_failure(harness, status, expect):
    import asyncio
    from types import SimpleNamespace

    from ada.comms.rest.routes import browser_jobs

    client, captured, written = harness
    request = SimpleNamespace(app=client.app)
    job = SimpleNamespace(job_id=JOB_ID, created_at=None)
    asyncio.run(browser_jobs._finish_audit(request, client.app.state.rest, job, status, "boom", None))
    assert captured == ([{"job_id": JOB_ID}] if expect else [])
    assert written[0]["failure_key"] == expect
    assert written[0]["worker_image_tag"] == "browser"


# ── the queue worker ──────────────────────────────────────────────────────


@pytest.mark.parametrize("status,expect", [("error", PRESERVED), ("failed", PRESERVED), ("done", None)])
def test_the_worker_captures_every_failing_status(harness, monkeypatch, status, expect):
    """It used to check ``status == "error"`` only, so a ``failed`` row lost its copy."""
    import asyncio
    import time

    from ada.comms.rest.worker import audit as worker_audit
    from ada.comms.rest.worker import state

    _client, captured, written = harness
    monkeypatch.setattr(state, "_WORKER_STORAGE", object())
    asyncio.run(worker_audit._audit_done(object(), JOB_ID, status, None, time.monotonic()))
    assert captured == ([{"job_id": JOB_ID}] if expect else [])
    assert written[0]["failure_key"] == expect
