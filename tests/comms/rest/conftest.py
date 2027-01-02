"""Shared fixtures for the REST tests."""

from __future__ import annotations

import os
import tempfile

import pytest

# ada.comms.rest.app opens a store as it is imported.
os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

# A stuck forked child must not hang the run: see fork_guard.
from .fork_guard import install as _install_fork_guard
from .fork_guard import pytest_runtest_protocol  # noqa: F401 -- a hook

_install_fork_guard()


def _own_database() -> None:
    """Under xdist each worker gets a database of its own: the live tests truncate and migrate shared tables."""
    url, worker = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip(), os.environ.get("PYTEST_XDIST_WORKER")
    if not url or not worker:
        return
    import asyncio

    import asyncpg

    base, name = url.rsplit("/", 1)
    own = f"{name}_{worker}"

    async def make():
        con = await asyncpg.connect(url)
        await con.execute(f'DROP DATABASE IF EXISTS "{own}"')
        await con.execute(f'CREATE DATABASE "{own}" TEMPLATE template0')
        await con.close()

    asyncio.run(make())
    os.environ["ADA_TEST_POSTGRES_URL"] = f"{base}/{own}"


_own_database()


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


@pytest.fixture(autouse=True)
def _no_uploads_under_way(monkeypatch):
    """Each test gets its own empty registry of uploads under way (``pending_uploads``).

    The registry is module-level and an entry lasts an hour, so an upload a test leaves unfinished
    would otherwise answer 409 to a later test that converts a file of the same name.
    """
    try:
        from ada.comms.rest import pending_uploads
    except ImportError:  # a test env without the REST stack
        return
    monkeypatch.setattr(pending_uploads, "_REGISTRY", {})


@pytest.fixture
def inline_local_jobs(monkeypatch):
    """Worker jobs of a queue-less server run on a thread of this process (``local_jobs.ENV_INLINE``),
    for a test that registers a provider or patches a reader here, which a job process would not
    see. The job process itself is covered by ``test_local_worker_jobs`` and ``test_local_job_start``."""
    monkeypatch.setenv("ADA_LOCAL_JOBS_INLINE", "1")


@pytest.fixture
def running_client():
    """``running_client(app, **options)``: a ``TestClient`` whose app has started, shut down after the test.

    A client entered by hand and never left keeps its app, its event loop and their threads until the
    test process ends: about 8 MB a test."""
    import contextlib

    from fastapi.testclient import TestClient

    with contextlib.ExitStack() as clients:

        def start(app, **options):
            client = clients.enter_context(TestClient(app, **options))
            clients.callback(setattr, app.state, "db_pool", None)  # a test's stand-in is nothing to close
            return client

        yield start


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


@pytest.fixture
def site(tmp_path, running_client):
    """A running server with a database, to share copies of files on (``report_share_site.Site``)."""
    from .report_share_site import running_site

    yield from running_site(tmp_path, running_client)


@pytest.fixture
def plain(tmp_path, running_client, monkeypatch):
    """A server without a database, for the uploads of several users (``upload_site.Uploads``)."""
    from .upload_site import sign_addresses, started

    sign_addresses(monkeypatch)
    return started(tmp_path, running_client, "").as_("first")


@pytest.fixture(params=["shared", "project"])
def ruled(request, tmp_path, running_client, monkeypatch):
    """The same with a database, in each kind of scope that several people write to."""
    from .upload_site import POSTGRES_URL, ruled_site, sign_addresses

    if not POSTGRES_URL:
        pytest.skip("ADA_TEST_POSTGRES_URL not set")
    sign_addresses(monkeypatch)
    yield from ruled_site(tmp_path, running_client, request.param)
