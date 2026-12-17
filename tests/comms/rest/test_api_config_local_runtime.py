"""``GET /api/config``'s ``localRuntime``: present only on an own worker
(``ADA_VIEWER_WORKER_SCOPE=own``, ``Settings.worker_scope``) and only for a local page -- a
loopback client asking a loopback ``Host`` (the same check ``local_shutdown`` uses, for the same
reason: this route is unauthenticated). Never for a shared pool, whatever its job transport or
database. See ``ada.comms.rest.local_runtime`` for the python/bundle/plugin facts themselves.

Same fixture shape as ``test_config_js.py`` / ``test_local_shutdown.py``: ``create_app`` with auth
disabled and a temp-dir local storage; ``queue.url=None`` disables the queue (``jobs.kind ==
"local"``), ``queue.url=""`` leaves it "enabled" with nothing behind it (``jobs.kind == "queue"``).
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-api-config-"))

import sys  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)

LOCAL = "http://127.0.0.1"


def _settings(tmp_path, *, worker_scope: str, queue_url=None) -> Settings:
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
        worker_scope=worker_scope,
    )


def _client(app, *, client_host: str = "127.0.0.1", base_url: str = LOCAL) -> TestClient:
    # Same simulated-address trick as test_local_shutdown.py's `_client`: httpx's TestClient
    # otherwise reports the client as "testclient" (not loopback) and the Host as whatever
    # `base_url` says.
    return TestClient(app, base_url=base_url, client=(client_host, 50000))


def test_local_runtime_is_reported_on_an_own_worker_to_a_local_page(tmp_path):
    app = create_app(_settings(tmp_path, worker_scope="own"))
    with _client(app) as client:
        body = client.get("/api/config").json()
    assert body["workerScope"] == "own"
    runtime = body["localRuntime"]
    assert runtime is not None
    assert runtime["python"] == {"executable": sys.executable, "prefix": sys.prefix}
    assert set(runtime["bundle"]) == {"name", "folder"}
    assert isinstance(runtime["plugins"], list)


def test_local_runtime_is_reported_on_an_own_worker_behind_a_queue(tmp_path):
    """The declared scope decides, not the job transport: ``ada serve api`` is an own worker
    whether or not it runs its jobs through a queue."""
    app = create_app(_settings(tmp_path, worker_scope="own", queue_url=""))
    assert app.state.rest.jobs.kind == "queue"
    with _client(app) as client:
        assert client.get("/api/config").json()["localRuntime"] is not None


@pytest.mark.parametrize("queue_url", [None, ""], ids=["no-queue", "queue"])
def test_local_runtime_is_never_reported_for_a_shared_pool(tmp_path, queue_url):
    """A shared pool (the default scope) never reports it, even on a queue-less server asked by
    a local page."""
    app = create_app(_settings(tmp_path, worker_scope="shared", queue_url=queue_url))
    with _client(app) as client:
        body = client.get("/api/config").json()
    assert body["workerScope"] == "shared"
    assert body["localRuntime"] is None


def test_local_runtime_is_absent_for_a_non_loopback_client_or_host(tmp_path):
    """This route is public (no auth), so a remote page reverse-proxied to a local viewer must not
    read its python path, bundle folder or installed packages -- the same loopback-client +
    loopback-Host check local_shutdown.py uses, and for the same reason."""
    app = create_app(_settings(tmp_path, worker_scope="own"))

    with _client(app, client_host="10.1.2.3") as client:
        assert client.get("/api/config").json()["localRuntime"] is None

    with _client(app, base_url="http://rebound.example:8080") as client:
        assert client.get("/api/config").json()["localRuntime"] is None

    with _client(app) as client:
        assert client.get("/api/config").json()["localRuntime"] is not None


def test_a_failing_plugin_scan_never_fails_the_config_endpoint(tmp_path, monkeypatch):
    """Display-only: a broken metadata backend reads as no plugin packages, not a 500."""
    from ada.comms.rest import local_runtime

    def _boom():
        raise RuntimeError("metadata backend is unavailable")

    local_runtime.installed_plugin_packages.cache_clear()
    monkeypatch.setattr(local_runtime, "distributions", _boom)
    try:
        app = create_app(_settings(tmp_path, worker_scope="own"))
        with _client(app) as client:
            resp = client.get("/api/config")
        assert resp.status_code == 200
        assert resp.json()["localRuntime"]["plugins"] == []
    finally:
        local_runtime.installed_plugin_packages.cache_clear()
