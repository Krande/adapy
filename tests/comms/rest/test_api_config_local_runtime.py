"""``GET /api/config``'s ``localRuntime``: present only for a queue-less (LOCAL) job
transport (``ctx.jobs.kind == "local"``), never for a queue-backed one -- the same split
``execution_policy.py``'s local-first defaults use. See ``ada.comms.rest.local_runtime``
for the python/bundle/plugin facts themselves.

Same fixture shape as ``test_config_js.py``: ``create_app`` with auth disabled and a
temp-dir local storage; ``queue.url=None`` disables the queue (``LocalJobTransport``,
``jobs.kind == "local"``), ``queue.url=""`` leaves it "enabled" with nothing behind it
(``QueueJobTransport``, ``jobs.kind == "queue"`` -- what every other REST test in this
directory uses as its queue-less-but-not-LOCAL fixture; see ``test_execution_policy.py``).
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


def test_local_runtime_is_reported_when_the_job_transport_is_local(tmp_path):
    app = create_app(_settings(tmp_path, queue_url=None))
    assert app.state.rest.jobs.kind == "local"
    with TestClient(app) as client:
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
    with TestClient(app) as client:
        body = client.get("/api/config").json()
    assert body["localJobs"] is False
    assert body["localRuntime"] is None


def test_local_runtime_is_absent_even_with_a_database_once_the_transport_is_not_local(tmp_path):
    """Belt and braces: a database-backed (cloud) deployment never reports it, whatever
    job transport it happens to run -- the field is gated on ``jobs.kind`` alone, and in
    every real cloud deployment that is always "queue"."""
    app = create_app(_settings(tmp_path, queue_url=""))
    app.state.db_pool = object()
    with TestClient(app) as client:
        body = client.get("/api/config").json()
    assert body["localRuntime"] is None
