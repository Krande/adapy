"""``GET /api/config``'s ``localRuntime``: present only for a request that is ALL of --
a loopback client asking a loopback ``Host`` (the same check ``local_shutdown`` uses, for
the same reason: this route is public/unauthenticated), no database, and a queue-less
(LOCAL) job transport (``ctx.jobs.kind == "local"``) -- the same local-first split
``execution_policy.py``'s defaults use. See ``ada.comms.rest.local_runtime`` for the
python/bundle/plugin facts themselves.

Same fixture shape as ``test_config_js.py`` / ``test_local_shutdown.py``: ``create_app``
with auth disabled and a temp-dir local storage; ``queue.url=None`` disables the queue
(``LocalJobTransport``, ``jobs.kind == "local"``), ``queue.url=""`` leaves it "enabled"
with nothing behind it (``QueueJobTransport``, ``jobs.kind == "queue"`` -- what every
other REST test in this directory uses as its queue-less-but-not-LOCAL fixture; see
``test_execution_policy.py``).
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-api-config-"))

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)

LOCAL = "http://127.0.0.1"


def _settings(tmp_path, *, queue_url) -> Settings:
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
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


def _client(app, *, client_host: str = "127.0.0.1", base_url: str = LOCAL) -> TestClient:
    # Same simulated-address trick as test_local_shutdown.py's `_client`: httpx's TestClient
    # otherwise reports the client as "testclient" (not loopback) and the Host as whatever
    # `base_url` says.
    return TestClient(app, base_url=base_url, client=(client_host, 50000))


def test_local_runtime_is_reported_for_a_local_page_on_a_local_transport(tmp_path):
    app = create_app(_settings(tmp_path, queue_url=None))
    assert app.state.rest.jobs.kind == "local"
    with _client(app) as client:
        body = client.get("/api/config").json()
    assert body["localJobs"] is True
    runtime = body["localRuntime"]
    assert runtime is not None
    assert runtime["python"]["executable"]
    assert runtime["python"]["prefix"]
    assert "bundle" in runtime
    assert isinstance(runtime["plugins"], list)


def test_local_runtime_is_absent_without_a_local_job_transport(tmp_path):
    app = create_app(_settings(tmp_path, queue_url=""))
    assert app.state.rest.jobs.kind == "queue"
    with _client(app) as client:
        body = client.get("/api/config").json()
    assert body["localJobs"] is False
    assert body["localRuntime"] is None


def test_local_runtime_is_absent_even_with_a_database_once_the_transport_is_not_local(tmp_path):
    """Belt and braces: a database-backed (cloud) deployment never reports it, whatever
    job transport it happens to run -- in every real cloud deployment that is always
    "queue", and a database alone (whatever ``jobs.kind`` says) is enough to hide it too.

    ``db_pool`` is set AFTER entering the client context: the lifespan startup (app.py)
    sets it from ``settings.database_url`` (empty here) when the app starts, which would
    overwrite an assignment made before that."""
    app = create_app(_settings(tmp_path, queue_url=""))
    with _client(app) as client:
        app.state.db_pool = object()
        body = client.get("/api/config").json()
    assert body["localRuntime"] is None

    app2 = create_app(_settings(tmp_path, queue_url=None))
    with _client(app2) as client:
        app2.state.db_pool = object()
        assert client.get("/api/config").json()["localRuntime"] is None


def test_local_runtime_is_absent_for_a_non_loopback_client_or_host(tmp_path):
    """This route is public (no auth), so a remote page reverse-proxied to a local viewer
    must not be able to read its python path, bundle folder or installed packages by
    asking /api/config to pretend it is local -- the same loopback-client + loopback-Host
    check local_shutdown.py uses, and for the same reason."""
    app = create_app(_settings(tmp_path, queue_url=None))
    assert app.state.rest.jobs.kind == "local"

    with _client(app, client_host="10.1.2.3") as client:
        assert client.get("/api/config").json()["localRuntime"] is None

    with _client(app, base_url="http://rebound.example:8080") as client:
        assert client.get("/api/config").json()["localRuntime"] is None

    # Loopback both ways: present, as the first test already pins.
    with _client(app) as client:
        assert client.get("/api/config").json()["localRuntime"] is not None
