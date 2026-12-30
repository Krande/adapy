"""``POST /assets/build`` with ``force`` on a server with a queue: the worker makes a stored build again."""

from __future__ import annotations

import asyncio
import dataclasses

import pytest
from tests.comms.rest.test_asset_build_routes import (  # noqa: F401 -- fixtures
    COLLECTION,
    _build_url,
    _fixture_builder_registered,
    client_and_revision,
)
from tests.comms.rest.test_browser_jobs import _MemQueue

from ada.comms.rest.job_transport import QueueJobTransport
from ada.comms.rest.worker.process import _process_one

OLD = b'{"schema":"ada.assets/build@1","ok":true}'


class _Queue(_MemQueue):
    """Keeps ``force_rebuild`` on the job, as the real queue does."""

    async def enqueue(self, *args, force_rebuild=False, **kwargs):
        job = await super().enqueue(*args, **kwargs)
        job.force_rebuild = force_rebuild
        return job


@pytest.fixture
def server(client_and_revision):  # noqa: F811
    client, _, root = client_and_revision
    queue = _Queue()
    rest = client.app.state.rest
    client.app.state.rest = dataclasses.replace(rest, queue=queue, jobs=QueueJobTransport(queue, {}, pool=None))

    def work(job_id: str) -> str:
        """The queued job, as a worker runs it; the stage it ended in."""
        asyncio.run(_process_one(job_id, queue, rest.storage, None, None))
        assert queue.jobs[job_id].status == "done", queue.jobs[job_id].error
        return queue.jobs[job_id].stage

    return client, root, queue, work


@pytest.mark.parametrize(
    "asked", [{"node": "pump-b"}, {"nodes": ["pump-b"], "subject": "pump-b"}], ids=["one", "group"]
)
def test_force_reaches_the_worker(server, asked):
    client, root, queue, _ = server
    body = {"provider": "published", "collection": COLLECTION, **asked}

    plain = client.post(_build_url(), json=body).json()
    stored = root / plain["derived_key"]
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(OLD)
    forced = client.post(_build_url(), json={**body, "force": True}).json()

    assert forced["derived_key"] == plain["derived_key"]
    assert [queue.jobs[a["job_id"]].force_rebuild for a in (plain, forced)] == [False, True]


def test_a_stored_build_is_made_again_with_force_and_not_without(server):
    client, root, _, work = server
    body = {"provider": "published", "collection": COLLECTION, "node": "pump-b"}
    queued = client.post(_build_url(), json=body).json()
    stored = root / queued["derived_key"]
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_bytes(OLD)

    assert client.post(_build_url(), json=body).json()["job_id"] is None  # answered from the store
    assert work(queued["job_id"]) == "cached"  # stored since it was queued
    assert stored.read_bytes() == OLD

    forced = client.post(_build_url(), json={**body, "force": True}).json()
    assert work(forced["job_id"]) == "ready"
    assert stored.read_bytes() != OLD
