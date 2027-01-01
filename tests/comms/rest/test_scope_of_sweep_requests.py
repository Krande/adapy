"""A tree, bounds or attributes request is read back in the scope it was started from: the scope the
server resolves for the caller, whoever's ``user:me`` or whichever spelling of a project it is."""

from __future__ import annotations

import uuid

import pytest
from fastapi.testclient import TestClient

from ada.comms.rest import auth as auth_module
from ada.comms.rest import db as dbm
from ada.comms.rest.app import create_app
from ada.comms.rest.auth import User
from ada.comms.rest.routes.asset_sweeps import COLLECTION_REQUEST
from ada.comms.rest.routes.attribute_search import (
    ATTRIBUTES_TARGET,
    BOUNDS_SETTING,
    BOUNDS_TARGET,
)

from .test_simulation_runs import _settings

PROJECT = str(uuid.uuid4())
OTHER_PROJECT = str(uuid.uuid4())
SLUGS = {"alpha": PROJECT, "beta": OTHER_PROJECT}

#: The three reads, and what makes a stored run one of theirs.
READS = {
    "trees": ("assets/search/export/request-trees", {"job": COLLECTION_REQUEST, "settings": {}}),
    "bounds": ("assets/bounds/request", {"job": "s", "settings": {BOUNDS_SETTING: BOUNDS_TARGET}}),
    "attributes": ("assets/attributes/request", {"job": "s", "settings": {BOUNDS_SETTING: ATTRIBUTES_TARGET}}),
}


def _user(sub: str) -> User:
    return User(sub=sub, email=f"{sub}@test.invalid", display_name=sub, groups=frozenset(), is_admin=False)


@pytest.fixture
def site(tmp_path, monkeypatch):
    """``read(kind, scope, as_user, stored scope, its requester)``: the status of reading that run."""
    run: dict = {}

    async def get_run(pool, run_id):
        return {**run, "id": run_id, "items": []}

    async def is_member(pool, project_id, sub):
        return project_id in SLUGS.values()

    async def from_slug(pool, slug):
        return SLUGS.get(slug)

    monkeypatch.setattr(dbm, "get_asset_sweep_run", get_run)
    monkeypatch.setattr(dbm, "is_project_member", is_member)
    monkeypatch.setattr(dbm, "project_id_from_slug", from_slug)
    who: dict = {}
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        app.state.db_pool = object()

        def read(kind: str, scope: str, user: str | None, stored: str, requester: str | None) -> int:
            path, fields = READS[kind]
            run.clear()
            run.update(scope=stored, requested_by=requester, **fields)
            who["user"] = _user(user) if user else User.local_dev()
            r = client.get(f"/api/scopes/{scope}/{path}/run-1")
            if r.status_code == 200:
                assert r.json()["scope"] == stored
            return r.status_code

        app.dependency_overrides[auth_module.current_user] = lambda: who["user"]
        yield read


@pytest.mark.parametrize("kind", READS)
def test_a_personal_request_is_its_requesters_to_read(site, kind):
    assert site(kind, "user:me", "one", "user:me", "one") == 200
    assert site(kind, "user:me", "two", "user:me", "one") == 404
    # A run that does not say who asked for it is nobody's.
    assert site(kind, "user:me", "one", "user:me", None) == 404


@pytest.mark.parametrize("kind", READS)
def test_a_server_without_sign_in_reads_its_own_request(site, kind):
    assert site(kind, "user:me", None, "user:me", User.local_dev().sub) == 200


@pytest.mark.parametrize("kind", READS)
def test_a_shared_or_project_request_is_read_by_whoever_can_open_the_scope(site, kind):
    assert site(kind, "shared", "two", "shared", "one") == 200
    # One project has two spellings in an address.
    for asked in ("project:alpha", f"project:{PROJECT}"):
        for stored in ("project:alpha", f"project:{PROJECT}"):
            assert site(kind, asked, "two", stored, "one") == 200, (asked, stored)


@pytest.mark.parametrize("kind", READS)
@pytest.mark.parametrize("stored", ["project:beta", "project:gone", "shared", "providers", "user:me", "nonsense", ""])
def test_a_request_of_another_scope_is_not_found(site, kind, stored):
    assert site(kind, "project:alpha", "one", stored, "one") == 404
