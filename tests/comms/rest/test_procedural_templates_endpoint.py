"""``GET /api/scopes/{scope}/procedural-templates`` resolving ``doc_ref`` advertisements.

A worker's heartbeat advertises a procedural template as ``{slug, name, engine, doc_ref}``
when it is new enough to keep its own row small (the full doc lives once in the registry's
KV doc store -- see ``worker/registration.py`` and ``JobQueue.put_template_doc`` /
``get_template_doc``) or as ``{slug, name, engine, doc}`` when it predates that change. The
endpoint must still hand the SPA the full doc either way, for a mix of both across workers,
and must omit (not 500 on) a ref it cannot resolve. ``test_templates_endpoint_needs_no_db``
in ``test_procedural_models.py`` covers the queue-less (local transport) path, which never
produces a ``doc_ref`` in the first place.
"""

from __future__ import annotations

import os
import tempfile
import time

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-tmpl-endpoint-storage-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.queue import JobQueue  # noqa: E402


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


def _worker(worker_id: str, template_specs: list[dict]) -> dict:
    return {
        "worker_id": worker_id,
        "last_heartbeat": time.time(),
        "started_at": 1000.0,
        "capabilities": ["base"],
        "procedural_template_specs": template_specs,
    }


@pytest.fixture
def queued(monkeypatch, tmp_path):
    """A client on a queue-backed app whose worker registry and template doc store are the
    plain dicts returned alongside it -- no real NATS server."""
    workers: list[dict] = []
    docs: dict[str, dict] = {}

    async def fake_connect(self, **kwargs):
        return None

    async def fake_list_workers(self):
        return [dict(w) for w in workers]

    async def fake_get_template_doc(self, doc_hash: str):
        return docs.get(doc_hash)

    monkeypatch.setattr(JobQueue, "connect", fake_connect)
    monkeypatch.setattr(JobQueue, "list_workers", fake_list_workers)
    monkeypatch.setattr(JobQueue, "get_template_doc", fake_get_template_doc)
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client, workers, docs


def _templates(client: TestClient) -> dict[str, dict]:
    r = client.get("/api/scopes/shared/procedural-templates")
    assert r.status_code == 200, r.text
    return {t["id"]: t for t in r.json()["templates"]}


def test_an_old_workers_inline_doc_is_served_unchanged(queued):
    client, workers, _docs = queued
    workers.append(
        _worker(
            "w1",
            [{"slug": "demo:old", "name": "Old demo", "engine": "adapy-default", "doc": {"spaces": [{"NAME": "C1"}]}}],
        )
    )
    templates = _templates(client)
    assert templates["demo:old"] == {
        "id": "demo:old",
        "name": "Old demo",
        "engine": "adapy-default",
        "doc": {"spaces": [{"NAME": "C1"}]},
    }


def test_a_new_workers_doc_ref_resolves_from_the_doc_store(queued):
    client, workers, docs = queued
    docs["deadbeef"] = {"spaces": [{"NAME": "C2"}]}
    workers.append(
        _worker("w1", [{"slug": "demo:new", "name": "New demo", "engine": "adapy-default", "doc_ref": "deadbeef"}])
    )

    templates = _templates(client)
    assert templates["demo:new"]["doc"] == {"spaces": [{"NAME": "C2"}]}


def test_a_mix_of_old_and_new_workers_both_serve_their_template(queued):
    client, workers, docs = queued
    docs["cafef00d"] = {"spaces": [{"NAME": "C3"}]}
    workers.append(
        _worker(
            "w1", [{"slug": "demo:old", "name": "Old", "engine": "adapy-default", "doc": {"spaces": [{"NAME": "C1"}]}}]
        )
    )
    workers.append(
        _worker("w2", [{"slug": "demo:new", "name": "New", "engine": "adapy-default", "doc_ref": "cafef00d"}])
    )

    templates = _templates(client)
    assert templates["demo:old"]["doc"] == {"spaces": [{"NAME": "C1"}]}
    assert templates["demo:new"]["doc"] == {"spaces": [{"NAME": "C3"}]}


def _captured_ada_log(monkeypatch):
    """Collect records from adapy's own logger: ``caplog`` cannot see them because ``ada``
    does not propagate to the root logger (see ``test_queue_transport_deps.py``'s helper of
    the same shape) -- a warning that plainly reaches stderr never reaches the fixture."""
    import logging

    from ada.config import logger as ada_logger

    records: list[str] = []

    class _Collect(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record.getMessage())

    handler = _Collect()
    ada_logger.addHandler(handler)
    monkeypatch.setattr(ada_logger, "level", logging.WARNING, raising=False)
    return records


def test_an_unresolvable_ref_is_omitted_with_a_warning_not_a_500(queued, monkeypatch):
    records = _captured_ada_log(monkeypatch)
    client, workers, _docs = queued  # the ref is never put into `_docs`
    workers.append(
        _worker(
            "w1", [{"slug": "demo:missing", "name": "Missing", "engine": "adapy-default", "doc_ref": "no-such-ref"}]
        )
    )

    templates = _templates(client)

    assert "demo:missing" not in templates
    assert "demo:missing" in "\n".join(records)


def test_a_row_with_neither_doc_nor_doc_ref_is_omitted_too(queued):
    """An ancient or malformed row -- neither shape -- must not surface as a template with an
    empty doc a client could commit verbatim."""
    client, workers, _docs = queued
    workers.append(_worker("w1", [{"slug": "demo:bare", "name": "Bare", "engine": "adapy-default"}]))

    templates = _templates(client)
    assert "demo:bare" not in templates
