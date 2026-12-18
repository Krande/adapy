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
        ("tokenizer", False),
        ("limit", False),
    ],
)
def test_which_names_look_secret(name, secret):
    assert wb.looks_secret(name) is secret
