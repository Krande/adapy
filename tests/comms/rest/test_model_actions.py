"""Plugin seams on a model (plugin API 1.46.0): model actions, client uploads, the submitter.

A backend plugin declares them in its spec, every path relative to its own ``_derived/<id>/``; core
evaluates them without knowing what the plugin is. The plugin here is synthetic.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest
from fastapi.testclient import TestClient

from ada.comms.rest.app import create_app
from ada.comms.rest.routes.model_actions import (
    client_upload_allowed,
    plugin_key,
    stamp_submitter,
)
from ada.plugins import register_plugin_backend, reset_registry

from .test_plugin_job_admin_gate import _settings

PLUGIN = "adapy-test-checker"
SEEN: list[dict] = []

SPEC = {
    "stamp_user": True,
    "client_uploads": [{"prefix": "inbox/", "suffixes": [".db", ".txt"], "max_bytes": 1000}],
    "model_actions": [
        {
            "id": "check",
            "label": "Check",
            "options": {"action": "check"},
            "visible_when": {"has_keys": "by-model/{model_ref}/known/"},
            "enabled_when": {"has_keys": "by-model/{model_ref}/ready/", "reason": "nothing uploaded yet"},
            "result": "report",
            "reports": "by-model/{model_ref}/reports/",
        },
        {"id": "broken", "options": {}, "visible_when": {"has_keys": "../escape/{model_ref}/"}},
    ],
}


def _entrypoint(options, *, storage, scope, on_progress, derived_prefix, **_kw):
    SEEN.append(dict(options))
    return {"ok": True}


@pytest.fixture(autouse=True)
def _clean_registry():
    reset_registry()
    SEEN.clear()
    register_plugin_backend(PLUGIN, job_entrypoint=f"{__name__}:_entrypoint", **SPEC)
    yield
    reset_registry()


@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(_settings(tmp_path)), raise_server_exceptions=False) as c:
        yield c


def _put(client, key, data=b"{}"):
    return client.put(f"/api/scopes/shared/blobs/{key}", content=data)


# --- the rules ----------------------------------------------------------------------------------


def test_plugin_keys_stay_in_the_plugins_namespace():
    assert (
        plugin_key(PLUGIN, "by-model/{model_ref}/x/", "procedural/u1") == f"_derived/{PLUGIN}/by-model/procedural/u1/x/"
    )
    for rel in ("../x", "/x", "a//b", "a\\b", ""):
        assert plugin_key(PLUGIN, rel) is None


@pytest.mark.parametrize(
    "key, size, ok",
    [
        (f"_derived/{PLUGIN}/inbox/r1/a.db", 10, True),
        (f"_derived/{PLUGIN}/inbox/r1/a.exe", 10, False),  # not a declared suffix
        (f"_derived/{PLUGIN}/inbox/r1/a.db", 5000, False),  # over max_bytes
        (f"_derived/{PLUGIN}/elsewhere/a.db", 10, False),  # not a declared prefix
        (f"_derived/{PLUGIN}/inbox/../reports/a.db", 10, False),
        ("_derived/other-plugin/inbox/a.db", 10, False),
    ],
)
def test_client_upload_rule(key, size, ok):
    assert (client_upload_allowed(SPEC, PLUGIN, key, size) is None) is ok


def test_a_plugin_without_client_uploads_keeps_derived_closed():
    assert client_upload_allowed({}, PLUGIN, f"_derived/{PLUGIN}/inbox/a.db", 1) == "cannot write to _derived/"


def test_the_submitter_is_stamped_only_when_asked():
    class U:
        sub, display_name, email = "u-1", "Some One", "x@example.com"

    assert stamp_submitter({"a": 1}, SPEC, U())["_submitted_by"] == {"sub": "u-1", "display": "Some One"}
    assert stamp_submitter({"a": 1}, {}, U()) == {"a": 1}


# --- the routes ---------------------------------------------------------------------------------


def test_the_blob_put_takes_a_declared_upload_and_refuses_the_rest(client):
    assert _put(client, f"_derived/{PLUGIN}/inbox/r1/a.db", b"sqlite").status_code == 201
    assert _put(client, f"_derived/{PLUGIN}/reports/a.json").status_code == 403
    assert _put(client, f"_derived/{PLUGIN}/inbox/r1/a.exe").status_code == 403
    assert _put(client, "_derived/models/x.glb").status_code == 403
    r = client.get(f"/api/scopes/shared/blobs/_derived/{PLUGIN}/inbox/r1/a.db")
    assert r.status_code == 200 and r.content == b"sqlite"


def _seed(client, tmp_path, rel):
    """Write a plugin-owned key the way the plugin's job would (straight to storage)."""
    import asyncio

    app = client.app
    from ada.comms.rest.scope import Scope

    asyncio.run(app.state.rest.storage.put_bytes(Scope("shared"), f"_derived/{PLUGIN}/{rel}", b"{}"))


def _actions(client, model="procedural/u1"):
    r = client.get("/api/scopes/shared/model-actions", params={"model": model})
    assert r.status_code == 200, r.text
    return r.json()["actions"]


def test_an_action_is_hidden_then_disabled_with_its_reason_then_enabled(client, tmp_path):
    assert _actions(client) == []  # nothing known about this model: no button
    _seed(client, tmp_path, "by-model/procedural/u1/known/rec1")
    (a,) = _actions(client)
    assert (a["plugin_id"], a["id"], a["label"]) == (PLUGIN, "check", "Check")
    assert a["enabled"] is False and a["reason"] == "nothing uploaded yet"
    assert a["options"] == {"action": "check", "model_ref": "procedural/u1"}
    _seed(client, tmp_path, "by-model/procedural/u1/ready/rec1")
    _seed(client, tmp_path, "by-model/procedural/u1/reports/20261204a.json")
    _seed(client, tmp_path, "by-model/procedural/u1/reports/20261205b.json")
    (a,) = _actions(client)
    assert a["enabled"] is True and a["reason"] is None and a["result"] == "report"
    assert a["reports"] == [
        f"_derived/{PLUGIN}/by-model/procedural/u1/reports/20261205b.json",
        f"_derived/{PLUGIN}/by-model/procedural/u1/reports/20261204a.json",
    ]
    assert _actions(client, "procedural/u2") == []  # another model


def test_a_bad_model_ref_is_refused(client):
    for bad in ("nope", "procedural/../x", "file/a\\b"):
        assert client.get("/api/scopes/shared/model-actions", params={"model": bad}).status_code == 400


def test_a_job_of_a_stamping_plugin_carries_its_submitter(client):
    r = client.post(f"/api/plugins/{PLUGIN}/jobs", json={"options": {"action": "check"}})
    assert r.status_code == 200, r.text
    import time

    for _ in range(100):
        if SEEN:
            break
        time.sleep(0.05)
    assert SEEN and SEEN[0]["_submitted_by"]["sub"] == "local-dev"
