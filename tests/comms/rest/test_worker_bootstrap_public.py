"""The worker bootstrap document is public: what it serves of the capability block."""

from __future__ import annotations

import pytest

from ada.comms.rest.config import WorkerGrantsConfig
from ada.comms.rest.routes import worker_bootstrap as wb


class _Settings:
    worker_grants = WorkerGrantsConfig()


@pytest.fixture(autouse=True)
def _fresh_warnings(monkeypatch):
    monkeypatch.setattr(wb, "_WARNED", set())


def test_secret_looking_keys_are_dropped_at_any_depth_and_named_in_a_warning(monkeypatch):
    warnings: list[str] = []
    monkeypatch.setattr(wb.logger, "warning", lambda msg, *a: warnings.append(msg % a))
    block = {
        "sim-x": {
            "limit": 3,
            "api_key": "k1",
            "Password": "p",
            "nested": {"authToken": "t", "keyboard": "us", "items": [{"client-secret": "s", "name": "a"}]},
        },
        "KEY": "top",
    }
    doc = wb.bootstrap_document(_Settings(), block)
    assert doc["capabilities"] == {"sim-x": {"limit": 3, "nested": {"keyboard": "us", "items": [{"name": "a"}]}}}
    text = " ".join(warnings)
    for named in ("sim-x.api_key", "sim-x.Password", "sim-x.nested.authToken", "KEY"):
        assert named in text
    for value in ("k1", "top"):
        assert value not in text  # the value is never logged


@pytest.mark.parametrize(
    ("name", "secret"),
    [
        ("token", True),
        ("api_key", True),
        ("apiKey", True),
        ("SECRET", True),
        ("db-password", True),
        ("keyboard", False),
        ("monkey", False),
        ("tokenizer", True),
        ("apikey", True),
        ("keys_supported", True),
        ("Credentials", True),
        ("db_passwd", True),
        ("limit", False),
    ],
)
def test_which_names_look_secret(name, secret):
    assert wb.looks_secret(name) is secret


def _client(extra: dict, monkeypatch):
    from types import SimpleNamespace

    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    grants = WorkerGrantsConfig(bootstrap_extra=extra)
    app = FastAPI()
    app.state.rest = SimpleNamespace(settings=SimpleNamespace(worker_grants=grants))
    app.include_router(wb.router)
    return TestClient(app)


def test_the_route_serves_exactly_these_top_level_keys(monkeypatch):
    doc = _client({"sim-x": {"limit": 3}}, monkeypatch).get("/api/workers/bootstrap").json()
    assert set(doc) == {"schema", "api_version", "nats", "grants", "worker", "capabilities"}
    assert doc["schema"] == wb.BOOTSTRAP_SCHEMA
    assert set(doc["nats"]) == {"url"}
    assert set(doc["worker"]) == {"min_ada_py"}
    assert set(doc["grants"]) == {
        "enabled",
        "subject_prefix",
        "subject",
        "inbox_prefix",
        "ttl_s",
        "refresh_after_s",
        "probe_job_id",
        "storage_path",
        "small_object_max",
        "multipart",
    }


def test_the_route_drops_secret_looking_keys_and_serves_the_rest(monkeypatch):
    warnings: list[str] = []
    monkeypatch.setattr(wb.logger, "warning", lambda msg, *a: warnings.append(msg % a))
    extra = {
        "sim-x": {"limit": 3, "api_key": "k-123", "nested": {"client_secret": "s-456", "region": "eu"}},
        "authToken": "t-789",
        "label": "public",
    }
    resp = _client(extra, monkeypatch).get("/api/workers/bootstrap")
    assert resp.status_code == 200
    assert resp.json()["capabilities"] == {"sim-x": {"limit": 3, "nested": {"region": "eu"}}, "label": "public"}
    for secret in ("k-123", "s-456", "t-789"):
        assert secret not in resp.text
        assert secret not in " ".join(warnings)
    named = " ".join(warnings)
    for path in ("sim-x.api_key", "sim-x.nested.client_secret", "authToken"):
        assert path in named
