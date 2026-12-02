"""A plugin is online only while a worker actually LISTENS to its pool.

Before this, a worker that imported a plugin (``ADA_WORKER_PRELOAD``) advertised its spec on
every heartbeat regardless of whether ``ADA_WORKER_CAPABILITIES`` named the plugin's pool too --
a deployment that forgot the second half saw the plugin listed online, and every job for it sat
at "queued" forever with nothing anywhere saying why. This pins the fix: the pool has to be among
the worker's own served capabilities, not merely among the specs it registered, and a job for a
pool nobody listens to is refused immediately rather than enqueued to wait it out.

The qualification-withheld case (a capability the worker declared but failed its requirements)
already had this shape -- see ``test_qualification_surfacing.py``. This is the other half: a
capability the worker never even declared.
"""

from __future__ import annotations

import os
import tempfile
import time

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-pool-listener-storage-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.queue import Job, JobQueue  # noqa: E402

PLUGIN = "cad-export"


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url="nats://test-not-dialled",
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="kv",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


def _spec(**over) -> dict:
    base = {"slug": PLUGIN, "id": PLUGIN, "name": "CAD export", "worker_capability": "cad"}
    base.update(over)
    return base


def _worker(worker_id: str, *, capabilities, spec: dict | None = None) -> dict:
    """``capabilities=None`` omits the field entirely (a pre-pool-reporting worker)."""
    row = {
        "worker_id": worker_id,
        "last_heartbeat": time.time(),
        "withheld": [],
        "plugin_specs": [spec or _spec()],
    }
    if capabilities is not None:
        row["capabilities"] = list(capabilities)
    return row


def _build(monkeypatch, tmp_path, workers: list[dict]):
    enqueued: list[Job] = []

    async def fake_connect(self, **kwargs):
        return None

    async def fake_list_workers(self):
        return workers

    async def fake_enqueue(self, source_key, **kw):
        job = Job(
            job_id="job-1",
            source_key=source_key,
            derived_key=kw.get("derived_key") or "",
            status="queued",
            target_format=kw.get("target_format") or "glb",
            target_capability=kw.get("target_capability"),
        )
        enqueued.append(job)
        return job

    async def fake_publish(self, job):
        return None

    monkeypatch.setattr(JobQueue, "publish", fake_publish)
    monkeypatch.setattr(JobQueue, "connect", fake_connect)
    monkeypatch.setattr(JobQueue, "list_workers", fake_list_workers)
    monkeypatch.setattr(JobQueue, "enqueue", fake_enqueue)
    return create_app(_settings(tmp_path)), enqueued


def _plugins(app):
    with TestClient(app) as client:
        return client.get("/api/plugins").json()["plugins"]


def _entry(plugins):
    return next((p for p in plugins if p["slug"] == PLUGIN), None)


def _post(app, **body):
    with TestClient(app) as client:
        return client.post(f"/api/plugins/{PLUGIN}/jobs", json={"options": {}, **body})


# --- the listing -------------------------------------------------------------


def test_a_registered_plugin_with_no_listening_worker_is_not_online(monkeypatch, tmp_path):
    # The worker registered the plugin (it is in `plugin_specs`) but never declared
    # `cad` in ADA_WORKER_CAPABILITIES -- it only serves `base`.
    app, _ = _build(monkeypatch, tmp_path, [_worker("w1", capabilities=["base"])])

    e = _entry(_plugins(app))

    assert e is not None, "a plugin with no listening worker must still be listed, as unavailable"
    assert e["available"] is False
    assert "cad" in e["unavailable_reason"]
    assert e["online"] is False


def test_a_plugin_whose_pool_a_worker_actually_serves_is_online(monkeypatch, tmp_path):
    app, _ = _build(monkeypatch, tmp_path, [_worker("w1", capabilities=["cad"])])

    e = _entry(_plugins(app))

    assert e.get("available") is not False
    assert e["online"] is True


def test_one_listening_worker_makes_the_plugin_online_even_with_a_deaf_one_present(monkeypatch, tmp_path):
    deaf = _worker("w1", capabilities=["base"])
    listening = _worker("w2", capabilities=["cad"])

    e = _entry(_plugins(_build(monkeypatch, tmp_path, [deaf, listening])[0]))

    assert e.get("available") is not False
    assert e["online"] is True


def test_a_worker_reporting_no_capabilities_list_is_treated_as_before(monkeypatch, tmp_path):
    # Backwards compatibility: an older worker build that predates pool reporting sends no
    # `capabilities` field at all. Nothing here can tell "listens" from "doesn't", so the plugin
    # keeps advertising exactly as it did before this check existed.
    app, _ = _build(monkeypatch, tmp_path, [_worker("w1", capabilities=None)])

    e = _entry(_plugins(app))

    assert e.get("available") is not False
    assert e["online"] is True


def test_a_qualification_withheld_plugin_is_also_reported_offline(monkeypatch, tmp_path):
    # The other half of the same signal: a worker that DID declare the pool but failed its
    # capability's requirements must read the same way to the listing's `online` flag.
    worker = _worker("w1", capabilities=["cad"])
    worker["withheld"] = [{"capability": "cad", "reason": "ada-py too old"}]

    e = _entry(_plugins(_build(monkeypatch, tmp_path, [worker])[0]))

    assert e["available"] is False
    assert e["online"] is False


# --- job submission ----------------------------------------------------------


def test_a_job_for_a_pool_nobody_listens_to_is_refused_immediately(monkeypatch, tmp_path):
    app, enqueued = _build(monkeypatch, tmp_path, [_worker("w1", capabilities=["base"])])

    resp = _post(app)

    assert resp.status_code == 503
    assert "cad" in resp.json()["detail"]
    assert enqueued == [], "nothing must be queued for a pool that would never be pulled from"


def test_a_job_for_a_served_pool_still_enqueues(monkeypatch, tmp_path):
    app, enqueued = _build(monkeypatch, tmp_path, [_worker("w1", capabilities=["cad"])])

    resp = _post(app)

    assert resp.status_code == 200
    assert enqueued[0].target_capability == "cad"


def test_an_explicit_capability_override_bypasses_the_gate(monkeypatch, tmp_path):
    # The admin named the pool directly; the spec's own (unserved) `worker_capability` must not
    # refuse a request that never asked to be routed by it.
    app, enqueued = _build(monkeypatch, tmp_path, [_worker("w1", capabilities=["base"])])

    resp = _post(app, capability="base")

    assert resp.status_code == 200
    assert enqueued[0].target_capability == "base"


@pytest.mark.parametrize("withheld", [[], [{"capability": "other", "reason": "x"}]])
def test_a_job_for_an_unrelated_withheld_capability_is_unaffected(monkeypatch, tmp_path, withheld):
    worker = _worker("w1", capabilities=["cad"])
    worker["withheld"] = withheld

    resp = _post(_build(monkeypatch, tmp_path, [worker])[0])

    assert resp.status_code == 200
