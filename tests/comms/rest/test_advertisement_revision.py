"""``GET /api/advertisements/revision``: one cheap answer to "have the advertised catalogs moved?".

The catalog listings (engines, blueprints, cell/opening/equipment types, ...) are read off live
workers' advertisements each time they are asked for. A viewer that fetched them while a worker
was still starting holds a list without that worker's entries, and nothing told it to look
again. The revision is what it polls instead: it must move when an advertisement does, and only
then -- not on every heartbeat, or the viewer refetches everything every few seconds.
"""

from __future__ import annotations

import os
import tempfile
import time

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-advrev-storage-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import job_transport  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.queue import JobQueue  # noqa: E402


def _settings(tmp_path, *, queue_url: str | None) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=queue_url,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="kv",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


def _worker(worker_id: str, *blueprints: str, heartbeat: float | None = None) -> dict:
    return {
        "worker_id": worker_id,
        "last_heartbeat": time.time() if heartbeat is None else heartbeat,
        "started_at": 1000.0,
        "capabilities": ["example"],
        "procedural_engine_specs": [{"slug": "example-engine", "name": "Example engine"}],
        "procedural_blueprint_specs": [{"slug": b, "name": b.title(), "engine": "example-engine"} for b in blueprints],
    }


@pytest.fixture
def queued(monkeypatch, tmp_path):
    """A client on a queue-backed app whose registry is the returned list (no NATS)."""
    workers: list[dict] = []

    async def fake_connect(self, **kwargs):
        return None

    async def fake_list_workers(self):
        return [dict(w) for w in workers]

    monkeypatch.setattr(JobQueue, "connect", fake_connect)
    monkeypatch.setattr(JobQueue, "list_workers", fake_list_workers)
    # Every request reads the registry afresh; the memo has its own test below.
    monkeypatch.setattr(job_transport, "ADVERTISEMENT_REVISION_TTL_S", 0.0)
    with TestClient(create_app(_settings(tmp_path, queue_url="nats://test-not-dialled"))) as client:
        yield client, workers


def _revision(client: TestClient) -> str:
    r = client.get("/api/advertisements/revision")
    assert r.status_code == 200, r.text
    assert r.headers.get("cache-control") == "no-store"
    rev = r.json()["revision"]
    assert isinstance(rev, str) and rev
    return rev


def test_a_worker_coming_up_moves_the_revision(queued):
    client, workers = queued
    before = _revision(client)
    workers.append(_worker("w1", "frame"))
    assert _revision(client) != before


def test_a_heartbeat_that_says_nothing_new_does_not(queued):
    client, workers = queued
    workers.append(_worker("w1", "frame", heartbeat=time.time() - 5))
    first = _revision(client)
    workers[0] = _worker("w1", "frame")  # the next heartbeat: same advertisement, new timestamp
    assert _revision(client) == first


def test_a_new_advertisement_moves_it(queued):
    client, workers = queued
    workers.append(_worker("w1", "frame"))
    first = _revision(client)
    workers[0] = _worker("w1", "frame", "plate")
    assert _revision(client) != first


def test_a_worker_going_stale_moves_it(queued):
    # The listings drop a stale worker's specs, so the revision has to say they changed.
    client, workers = queued
    workers.extend([_worker("w1", "frame"), _worker("w2", "plate")])
    both = _revision(client)
    workers[1] = _worker("w2", "plate", heartbeat=time.time() - JobQueue.WORKER_STALE_AFTER_S - 5)
    one = _revision(client)
    assert one != both
    workers.pop()
    assert _revision(client) == one, "a stale row and no row are the same advertisement"


def test_the_listing_order_does_not_matter(queued):
    client, workers = queued
    workers.extend([_worker("w1", "frame"), _worker("w2", "plate")])
    first = _revision(client)
    workers.reverse()
    assert _revision(client) == first


def test_the_queue_transport_reuses_an_answer_briefly(monkeypatch):
    reads = []

    class _Queue:
        enabled = True
        WORKER_STALE_AFTER_S = JobQueue.WORKER_STALE_AFTER_S

        async def list_workers(self):
            reads.append(1)
            return [_worker("w1", "frame")]

    import asyncio

    transport = job_transport.QueueJobTransport(_Queue(), {"workers": [], "image_tag": None})
    monkeypatch.setattr(job_transport, "ADVERTISEMENT_REVISION_TTL_S", 60.0)
    first = asyncio.run(transport.advertisement_revision())
    assert asyncio.run(transport.advertisement_revision()) == first
    assert len(reads) == 1
    monkeypatch.setattr(job_transport, "ADVERTISEMENT_REVISION_TTL_S", 0.0)
    asyncio.run(transport.advertisement_revision())
    assert len(reads) == 2


def test_a_server_without_a_queue_answers_for_its_own_registrations(tmp_path):
    # A queue-less server is the worker its catalogs describe; a tool registering a blueprint
    # after boot moves the revision exactly as a worker re-advertising would.
    from ada.topo_model import register_procedural_blueprint

    with TestClient(create_app(_settings(tmp_path, queue_url=None))) as client:
        before = _revision(client)
        assert _revision(client) == before
        register_procedural_blueprint("revision-test-engine", "late", "Registered late")
        assert _revision(client) != before
