"""A worker never advertises (or subscribes to) a plugin's pool when no plugin backend registered
in its process can run that plugin's jobs: the capability is dropped with an ERROR naming it and
reported as withheld. Built-in pools are never touched."""

from __future__ import annotations

import asyncio
import time

import pytest

from ada import plugins
from ada.comms.rest.worker import registration
from ada.comms.rest.worker.registration import (
    build_registration,
    unregistered_plugin_capabilities,
)


@pytest.fixture(autouse=True)
def _clean_registry():
    plugins.reset_registry()
    yield
    plugins.reset_registry()


class _StubQueue:
    WORKER_STALE_AFTER_S = 60.0

    def __init__(self, workers=()):
        self.meta: dict[str, str] = {}
        self.registered: list[dict] = []
        self.template_docs: dict[str, dict] = {}
        self.workers = list(workers)

    async def set_meta(self, key, value):
        self.meta[key] = value

    async def get_meta(self, key):
        return self.meta.get(key)

    async def register_worker(self, worker_id, payload):
        self.registered.append(payload)

    async def put_template_doc(self, doc_hash, doc):
        self.template_docs[doc_hash] = doc
        return True

    async def get_template_doc(self, doc_hash):
        return self.template_docs.get(doc_hash)

    async def list_workers(self):
        return self.workers


def _errors(monkeypatch) -> list[str]:
    out: list[str] = []
    monkeypatch.setattr(registration.logger, "error", lambda msg, *a: out.append(msg % a))
    return out


def test_unregistered_in_tree_plugin_pool_is_dropped_with_an_error(monkeypatch):
    monkeypatch.setenv("ADA_WORKER_CAPABILITIES", "base,external-models")
    errors = _errors(monkeypatch)
    queue = _StubQueue()
    reg = asyncio.run(build_registration(queue))
    assert reg.capabilities == ["base"]
    assert [w["capability"] for w in reg.withheld] == ["external-models"]
    assert len(errors) == 1 and "external-models" in errors[0]
    asyncio.run(reg.publish())
    assert queue.registered[-1]["capabilities"] == ["base"]


def test_registered_plugin_pool_and_built_in_pools_are_kept(monkeypatch):
    from ada.plugins.external_models import register

    register()
    monkeypatch.setenv("ADA_WORKER_CAPABILITIES", "base,external-models,abaqus,fem_solver")
    errors = _errors(monkeypatch)
    reg = asyncio.run(build_registration(_StubQueue()))
    assert reg.capabilities == ["base", "external-models", "abaqus", "fem_solver"]
    assert errors == []


def test_pool_the_fleet_advertises_for_a_plugin_is_checked_with_its_shards(monkeypatch):
    fleet = [
        {
            "worker_id": "other",
            "last_heartbeat": time.time(),
            "plugin_specs": [{"slug": "probe", "worker_capability": "probe"}],
        }
    ]
    monkeypatch.setenv("ADA_WORKER_CAPABILITIES", "base,probe-proj1,unrelated")
    errors = _errors(monkeypatch)
    reg = asyncio.run(build_registration(_StubQueue(fleet)))
    assert reg.capabilities == ["base", "unrelated"]
    assert len(errors) == 1 and "probe-proj1" in errors[0]

    plugins.register_plugin_backend("probe", worker_capability="probe")
    assert unregistered_plugin_capabilities(["probe-proj1"], {"probe"}) == []


def test_simulation_pool_needs_its_provider():
    out = unregistered_plugin_capabilities(["base", "sim-solver-x"])
    assert [u["capability"] for u in out] == ["sim-solver-x"]
