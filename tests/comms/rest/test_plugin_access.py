"""Scope-gated plugins (migration 056, ``ada.comms.rest.plugin_access``): a plugin that opts in is off
until an admin turns it on for a scope or for a user, and the server refuses its simulation runs and
its jobs where it is off."""

from __future__ import annotations

import contextlib
import gzip
import json
import os
import pathlib
import re
import tempfile
import time
import uuid
from types import SimpleNamespace

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-plugin-access-"))

import pytest  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada import plugins  # noqa: E402
from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest import db as dbm  # noqa: E402
from ada.comms.rest import plugin_access as pa  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.config import (  # noqa: E402
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
)
from ada.comms.rest.routes import plugin_access as routes  # noqa: E402
from ada.comms.rest.routes.storage import DAMAGED_RUN_HEADER  # noqa: E402
from ada.comms.rest.storage import Storage  # noqa: E402
from ada.simulation import (  # noqa: E402
    declare_access_gate,
    register_simulation_provider,
    simulation_provider_specs,
    unregister_simulation_provider,
)
from ada.simulation.runs import new_run_record  # noqa: E402
from ada.simulation.testing import FakeSimulationProvider  # noqa: E402

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
needs_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")

GATE = "robot-sim"
ME = "local-dev"  # the user a server without sign-in serves
SCOPE = "users/local-dev"


def _row(kind: str, principal: str, enabled: bool, gate: str = GATE) -> dict:
    return {"principal_kind": kind, "principal": principal, "plugin_id": gate, "enabled": enabled}


# --- the rule, pure ------------------------------------------------------------------------------


def test_a_gated_plugin_is_off_with_no_switch():
    assert pa.effective_enabled([], GATE, "shared", ME) is False


def test_a_scope_switch_alone_turns_it_on_in_that_scope_only():
    rows = [_row("scope", "shared", True)]
    assert pa.effective_enabled(rows, GATE, "shared", ME) is True
    assert pa.effective_enabled(rows, GATE, "projects/p1", ME) is False
    # Another plugin's switch says nothing about this one.
    assert pa.effective_enabled(rows, "other", "shared", ME) is False


def test_a_user_switch_alone_turns_it_on_in_every_scope():
    rows = [_row("user", ME, True)]
    for scope in ("shared", "projects/p1", "users/x"):
        assert pa.effective_enabled(rows, GATE, scope, ME) is True
    assert pa.effective_enabled(rows, GATE, "shared", "someone-else") is False
    assert pa.effective_enabled(rows, GATE, "shared", None) is False


def test_a_users_own_off_wins_over_the_scopes_on():
    rows = [_row("scope", "shared", True), _row("user", ME, False)]
    assert pa.effective_enabled(rows, GATE, "shared", ME) is False
    assert pa.effective_enabled(rows, GATE, "shared", "someone-else") is True
    # A scope's "off" row is the same as no row.
    assert pa.effective_enabled([_row("scope", "shared", False)], GATE, "shared", ME) is False


def test_the_view_says_what_decided():
    rows = [_row("scope", "shared", True), _row("user", ME, True, "b"), _row("user", ME, False, "c")]
    assert pa.access_view(rows, "shared", ME) == {
        GATE: {"enabled": True, "via": "scope"},
        "b": {"enabled": True, "via": "user"},
        "c": {"enabled": False, "via": "user"},
    }


def test_bindings_are_checked_and_gates_come_from_every_source():
    assert pa.parse_bindings(None) == {"simulation_providers": {}, "plugin_jobs": {}}
    parsed = pa.parse_bindings('{"simulation_providers": {"robot": "Robot-Sim"}}')
    assert parsed["simulation_providers"] == {"robot": GATE}
    assert pa.normalise_bindings('{"plugin_jobs": {"x": "g"}}') == '{"plugin_jobs": {"x": "g"}}'
    for bad in ("nope", "[]", '{"other": {}}', '{"plugin_jobs": []}', '{"plugin_jobs": {"x": "BAD ID"}}'):
        with pytest.raises(pa.BindingsError):
            pa.parse_bindings(bad)

    assert pa.gates_for({"access_gate": GATE}, "robot", "simulation_providers", parsed) == {GATE}
    assert pa.gates_for({}, "robot", "simulation_providers", parsed) == {GATE}  # the setting alone
    assert pa.gates_for({"access_gate": "a"}, "robot", "simulation_providers", parsed) == {"a", GATE}
    assert pa.gates_for({}, "other", "simulation_providers", parsed) == set()
    assert pa.gates_for(None, "robot", "plugin_jobs", parsed) == set()


def test_a_provider_declares_its_gate_on_its_spec():
    class Gated(FakeSimulationProvider):
        access_gate = "Robot-Sim"

    plugins.reset_registry()
    try:
        register_simulation_provider(Gated("gated-sim"))
        register_simulation_provider(FakeSimulationProvider("plain-sim"))
        specs = {s["id"]: s for s in simulation_provider_specs()}
        assert specs["gated-sim"]["access_gate"] == GATE
        assert "access_gate" not in specs["plain-sim"]
    finally:
        plugins.reset_registry()


def test_the_migration_is_the_next_one_and_keeps_one_row_per_principal_and_plugin():
    mig = pathlib.Path(pa.__file__).parent / "migrations"
    assert [p.name for p in mig.glob("056_*.sql")] == ["056_plugin_access.sql"]
    sql = (mig / "056_plugin_access.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS plugin_access" in sql
    assert re.search(
        r"UNIQUE INDEX IF NOT EXISTS plugin_access_identity\s+ON plugin_access \(principal_kind, principal, plugin_id\)",
        sql,
    )
    assert "principal_kind IN ('scope', 'user')" in sql


# --- the routes ----------------------------------------------------------------------------------


def _settings(tmp_path) -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
    )


class _Switches:
    """``plugin_access`` and ``app_settings`` in memory, behind the db module's functions."""

    def __init__(self, monkeypatch) -> None:
        self.rows: list[dict] = []
        self.settings: dict[str, str] = {}
        self.audits: list[dict] = []

        async def rows_for(pool, *, scope, user_sub, plugin_ids=None):
            return [
                r
                for r in self.rows
                if (
                    (r["principal_kind"] == "scope" and r["principal"] == scope)
                    or (r["principal_kind"] == "user" and r["principal"] == user_sub)
                )
                and (plugin_ids is None or r["plugin_id"] in plugin_ids)
            ]

        async def set_access(pool, *, principal_kind, principal, plugin_id, enabled, granted_by=None, note=None):
            self.rows = [
                r
                for r in self.rows
                if (r["principal_kind"], r["principal"], r["plugin_id"]) != (principal_kind, principal, plugin_id)
            ]
            row = {**_row(principal_kind, principal, enabled, plugin_id), "granted_by": granted_by, "note": note}
            self.rows.append(row)
            return row

        async def clear(pool, *, principal_kind, principal, plugin_id):
            before = len(self.rows)
            self.rows = [
                r
                for r in self.rows
                if (r["principal_kind"], r["principal"], r["plugin_id"]) != (principal_kind, principal, plugin_id)
            ]
            return len(self.rows) < before

        async def listing(pool, **kw):
            return [r for r in self.rows if all(v is None or r[k] == v for k, v in kw.items())]

        async def get_setting(pool, key):
            return self.settings.get(key)

        async def set_setting(pool, key, value, updated_by=None):
            self.settings[key] = value

        async def insert_audit(pool, **kw):
            self.audits.append(kw)

        async def project_exists(pool, pid):
            return True

        # plugin_gate_advertisements (migration 063): {(kind, ident): row}
        self.advertised: dict[tuple[str, str], dict] = {}
        self.advertised_writes = 0

        async def upsert_advertised(pool, *, kind, ident, gate, advertised_by=None, worker_pool=None):
            self.advertised_writes += 1
            prev = self.advertised.get((kind, ident))
            now = time.time()
            self.advertised[(kind, ident)] = {
                "kind": kind,
                "ident": ident,
                "gate": gate,
                "first_seen": prev["first_seen"] if prev and prev["gate"] == gate else now,
                "last_seen": now,
                "advertised_by": advertised_by,
                "worker_pool": worker_pool,
            }

        async def list_advertised(pool):
            return [self.advertised[k] for k in sorted(self.advertised)]

        async def delete_advertised(pool, *, kind, ident):
            return self.advertised.pop((kind, ident), None) is not None

        monkeypatch.setattr(dbm, "upsert_advertised_gate", upsert_advertised)
        monkeypatch.setattr(dbm, "list_advertised_gates", list_advertised)
        monkeypatch.setattr(dbm, "delete_advertised_gate", delete_advertised)
        monkeypatch.setattr(dbm, "plugin_access_rows_for", rows_for)
        monkeypatch.setattr(dbm, "set_plugin_access", set_access)
        monkeypatch.setattr(dbm, "clear_plugin_access", clear)
        monkeypatch.setattr(dbm, "list_plugin_access", listing)
        monkeypatch.setattr(dbm, "get_setting", get_setting)
        monkeypatch.setattr(dbm, "set_setting", set_setting)
        monkeypatch.setattr(dbm, "insert_audit", insert_audit)
        monkeypatch.setattr(dbm, "project_exists", project_exists)


class _GatedSim(FakeSimulationProvider):
    access_gate = GATE


@pytest.fixture
def gated(tmp_path, monkeypatch):
    plugins.reset_registry()
    pa.RECORDER.clear()
    register_simulation_provider(_GatedSim("gated-sim"))
    register_simulation_provider(FakeSimulationProvider("plain-sim"))
    (tmp_path / "store" / SCOPE).mkdir(parents=True)
    switches = _Switches(monkeypatch)
    with TestClient(create_app(_settings(tmp_path / "store"))) as c:
        c.app.state.db_pool = object()
        c.switches = switches
        yield c
    plugins.reset_registry()


def _start(c, provider: str, scope: str = "user:me"):
    return c.post(f"/api/scopes/{scope}/simulations", json={"provider": provider, "parameters": {"steps": 1}})


def _refused(r) -> bool:
    return r.status_code == 403 and r.json()["detail"]["code"] == pa.ACCESS_OFF_CODE


def test_a_gated_providers_run_is_refused_with_no_switch_and_others_are_not(gated):
    r = _start(gated, "gated-sim")
    assert _refused(r), r.text
    assert r.json()["detail"]["plugin"] == GATE and r.json()["detail"]["scope"] == SCOPE
    assert _start(gated, "plain-sim").status_code == 200
    # The listing says which gate a provider belongs to.
    listed = {p["id"]: p for p in gated.get("/api/simulation/providers").json()["providers"]}
    assert listed["gated-sim"]["access_gate"] == GATE and listed["plain-sim"]["access_gate"] is None


def test_a_scope_switch_alone_lets_the_run_start_in_that_scope(gated):
    gated.switches.rows.append(_row("scope", SCOPE, True))
    assert _start(gated, "gated-sim").status_code == 200
    assert _refused(_start(gated, "gated-sim", scope="shared"))


def test_a_user_switch_alone_lets_the_run_start_in_any_scope(gated):
    gated.switches.rows.append(_row("user", ME, True))
    assert _start(gated, "gated-sim").status_code == 200
    assert _start(gated, "gated-sim", scope="shared").status_code == 200


def test_a_users_off_refuses_where_the_scope_is_on(gated):
    gated.switches.rows += [_row("scope", SCOPE, True), _row("user", ME, False)]
    assert _refused(_start(gated, "gated-sim"))


def test_the_bindings_setting_gates_a_provider_that_declares_nothing(gated):
    gated.switches.settings[pa.BINDINGS_SETTING] = '{"simulation_providers": {"plain-sim": "other-gate"}}'
    r = _start(gated, "plain-sim")
    assert _refused(r) and r.json()["detail"]["plugin"] == "other-gate"


def test_an_unreadable_bindings_setting_leaves_the_declarations_in_force(gated):
    gated.switches.settings[pa.BINDINGS_SETTING] = "not json"
    assert _refused(_start(gated, "gated-sim"))
    assert _start(gated, "plain-sim").status_code == 200


def test_unreadable_switches_refuse_rather_than_allow(gated, monkeypatch):
    async def broken(pool, **kw):
        raise RuntimeError("database down")

    monkeypatch.setattr(dbm, "plugin_access_rows_for", broken)
    r = _start(gated, "gated-sim")
    assert r.status_code == 503 and r.json()["detail"]["code"] == pa.ACCESS_UNAVAILABLE_CODE
    assert _start(gated, "plain-sim").status_code == 200


def test_the_batch_start_is_refused_as_a_whole(gated):
    r = gated.post("/api/scopes/user:me/simulations/batch", json={"provider": "gated-sim", "cks": ["a"]})
    assert _refused(r), r.text


def test_without_a_database_nothing_is_gated(tmp_path):
    plugins.reset_registry()
    try:
        register_simulation_provider(_GatedSim("gated-sim"))
        (tmp_path / "store" / SCOPE).mkdir(parents=True)
        with TestClient(create_app(_settings(tmp_path / "store"))) as c:
            assert _start(c, "gated-sim").status_code == 200
            assert c.get("/api/scopes/user:me/plugin-access").json() == {
                "scope": SCOPE,
                "enforced": False,
                "enabled": [],
                "plugins": {},
            }
    finally:
        plugins.reset_registry()


def test_the_read_route_answers_for_the_caller_in_the_scope(gated):
    assert gated.get("/api/scopes/user:me/plugin-access").json() == {
        "scope": SCOPE,
        "enforced": True,
        "enabled": [],
        "plugins": {},
    }
    gated.switches.rows += [_row("scope", "shared", True), _row("user", ME, True, "b")]
    body = gated.get("/api/scopes/shared/plugin-access").json()
    assert body["enabled"] == ["b", GATE]
    assert body["plugins"][GATE] == {"enabled": True, "via": "scope"}
    assert gated.get("/api/scopes/user:me/plugin-access").json()["enabled"] == ["b"]


def test_a_gated_plugins_job_is_refused_where_it_is_off(gated):
    plugins.register_plugin_backend("gated-plug", access_gate=GATE)
    r = gated.post("/api/plugins/gated-plug/jobs?scope=shared", json={"options": {}})
    assert _refused(r), r.text
    gated.switches.rows.append(_row("scope", "shared", True))
    r = gated.post("/api/plugins/gated-plug/jobs?scope=shared", json={"options": {}})
    assert not _refused(r)


def test_the_admin_routes_set_clear_and_list_switches(gated):
    pid = str(uuid.uuid4())
    r = gated.put(
        "/api/admin/plugin-access",
        json={"principal_kind": "scope", "principal": f"projects/{pid}", "plugin_id": "Robot-Sim", "enabled": True},
    )
    assert r.status_code == 200, r.text
    assert r.json()["row"]["plugin_id"] == GATE and r.json()["row"]["granted_by"] == ME
    r = gated.put(
        "/api/admin/plugin-access",
        json={"principal_kind": "user", "principal": "someone", "plugin_id": GATE, "enabled": False, "note": "n"},
    )
    assert r.status_code == 200
    assert [a["action"] for a in gated.switches.audits] == ["plugin_access_set", "plugin_access_set"]
    assert gated.switches.audits[0]["key"] == f"scope:projects/{pid}:{GATE}"
    assert gated.switches.audits[1]["scope_kind"] == "user" and gated.switches.audits[1]["target_format"] == "off"

    body = gated.get("/api/admin/plugin-access").json()
    assert len(body["rows"]) == 2
    gates = {g["id"]: g["sources"] for g in body["gates"]}
    assert "simulation_provider:gated-sim" in gates[GATE] and "switch" in gates[GATE]
    assert len(gated.get("/api/admin/plugin-access?principal_kind=user").json()["rows"]) == 1

    ref = {"principal_kind": "user", "principal": "someone", "plugin_id": GATE}
    assert gated.request("DELETE", "/api/admin/plugin-access", json=ref).json() == {"removed": True}
    assert gated.request("DELETE", "/api/admin/plugin-access", json=ref).json() == {"removed": False}
    assert gated.switches.audits[-1]["action"] == "plugin_access_clear"


@pytest.mark.parametrize(
    "body",
    [
        {"principal_kind": "group", "principal": "x", "plugin_id": GATE, "enabled": True},
        {"principal_kind": "scope", "principal": "providers", "plugin_id": GATE, "enabled": True},
        {"principal_kind": "scope", "principal": "corpus/x", "plugin_id": GATE, "enabled": True},
        {"principal_kind": "scope", "principal": "projects/not-a-uuid", "plugin_id": GATE, "enabled": True},
        {"principal_kind": "scope", "principal": "project:abc", "plugin_id": GATE, "enabled": True},
        {"principal_kind": "user", "principal": " ", "plugin_id": GATE, "enabled": True},
        {"principal_kind": "user", "principal": "u", "plugin_id": "Not An Id", "enabled": True},
        {"principal_kind": "user", "principal": "u", "plugin_id": GATE, "enabled": "yes"},
        {"principal_kind": "user", "principal": "u", "plugin_id": GATE, "enabled": True, "note": 3},
    ],
)
def test_bad_admin_bodies_are_400(gated, body):
    assert gated.put("/api/admin/plugin-access", json=body).status_code == 400


def test_parse_ref_keeps_a_valid_scope_and_user():
    assert routes.parse_ref({"principal_kind": "scope", "principal": " shared ", "plugin_id": "g"}) == {
        "principal_kind": "scope",
        "principal": "shared",
        "plugin_id": "g",
    }
    with pytest.raises(HTTPException):
        routes.parse_ref({"principal_kind": "scope", "principal": "users/", "plugin_id": "g"})


def test_the_bindings_setting_is_checked_when_it_is_written(gated):
    url = f"/api/admin/settings/{pa.BINDINGS_SETTING}"
    assert gated.post(url, json={"value": "nope"}).status_code == 400
    r = gated.post(url, json={"value": '{"simulation_providers": {"robot": "Robot-Sim"}}'})
    assert r.status_code == 200 and r.json()["value"] == '{"simulation_providers": {"robot": "robot-sim"}}'


# --- a gated provider's runs, with no worker of it online -----------------------------------------


def _wait_done(c, run_id: str, scope: str = "user:me", timeout_s: float = 60.0) -> dict:
    deadline = time.monotonic() + timeout_s
    run: dict = {}
    while time.monotonic() < deadline:
        r = c.get(f"/api/scopes/{scope}/simulations/{run_id}")
        assert r.status_code == 200, r.text
        run = r.json()["run"]
        if run["status"] in ("done", "error", "cancelled"):
            return run
        time.sleep(0.02)
    raise AssertionError(f"run {run_id} did not end: {run}")


def _go_offline(provider_id: str = "gated-sim") -> None:
    """The provider's worker is gone: nothing serves it any more. What is left is what the plugin
    declared where the API imports it (its ``ada.plugins`` entry point)."""
    unregister_simulation_provider(provider_id)
    declare_access_gate(provider_id, GATE)


@pytest.fixture
def stored_run(gated):
    """A done run of the gated provider in the caller's personal scope, its worker since gone."""
    gated.switches.rows.append(_row("scope", SCOPE, True))
    r = _start(gated, "gated-sim")
    assert r.status_code == 200, r.text
    run = _wait_done(gated, r.json()["run"]["run_id"])
    assert run["status"] == "done" and run["artefacts"], run
    # The record keeps the gate the run is under.
    assert run["provider"]["access_gate"] == GATE
    gated.switches.rows.clear()
    _go_offline()
    assert all(p["id"] != "gated-sim" for p in gated.get("/api/simulation/providers").json()["providers"])
    return run


def test_the_gate_is_offered_to_the_admin_with_no_worker_online(gated):
    _go_offline()
    gates = {g["id"]: g["sources"] for g in gated.get("/api/admin/plugin-access").json()["gates"]}
    # No switch names it and no worker advertises it: the declaration alone lists it.
    assert gates[GATE] == ["declared:simulation_provider:gated-sim"]
    # And it can be granted and revoked.
    ref = {"principal_kind": "scope", "principal": SCOPE, "plugin_id": GATE}
    assert gated.put("/api/admin/plugin-access", json={**ref, "enabled": True}).status_code == 200
    assert gated.get("/api/scopes/user:me/plugin-access").json()["enabled"] == [GATE]
    assert gated.request("DELETE", "/api/admin/plugin-access", json=ref).json() == {"removed": True}
    assert gated.get("/api/scopes/user:me/plugin-access").json()["enabled"] == []


def test_a_declared_gate_gates_the_provider_without_its_spec():
    plugins.reset_registry()
    try:
        declare_access_gate("robot", "Robot-Sim")
        assert pa.gates_for({}, "robot", "simulation_providers", pa.parse_bindings(None)) == {GATE}
        assert pa.gates_for({}, "robot", "plugin_jobs", pa.parse_bindings(None)) == set()
        with pytest.raises(ValueError):
            declare_access_gate("Not An Id", GATE)
    finally:
        plugins.reset_registry()


def test_an_ungranted_scope_neither_lists_nor_reads_nor_fetches_the_runs(gated, stored_run):
    run_id = stored_run["run_id"]
    listed = gated.get("/api/scopes/user:me/simulations").json()
    assert listed["runs"] == []
    r = gated.get(f"/api/scopes/user:me/simulations/{run_id}")
    assert _refused(r) and r.json()["detail"]["plugin"] == GATE, r.text
    key = stored_run["artefacts"][0]["key"]
    r = gated.get(f"/api/scopes/user:me/blobs/{key}")
    assert _refused(r), r.text
    # The record itself is a file of the run, and it is not served either.
    assert _refused(gated.get(f"/api/scopes/user:me/blobs/_simulations/{run_id}/run.json"))


def test_a_granted_scope_replays_the_runs_with_no_worker_online(gated, stored_run):
    run_id = stored_run["run_id"]
    gated.switches.rows.append(_row("scope", SCOPE, True))
    listed = gated.get("/api/scopes/user:me/simulations").json()
    assert [r["run_id"] for r in listed["runs"]] == [run_id]
    run = _wait_done(gated, run_id)
    assert run["status"] == "done"
    for artefact in run["artefacts"]:
        r = gated.get(f"/api/scopes/user:me/blobs/{artefact['key']}")
        assert r.status_code == 200, (artefact["key"], r.text)
    # Starting a new one is what needs the worker.
    assert _start(gated, "gated-sim").status_code in (404, 409)


def test_a_user_switch_off_hides_the_runs_where_the_scope_is_on(gated, stored_run):
    gated.switches.rows += [_row("scope", SCOPE, True), _row("user", ME, False)]
    assert gated.get("/api/scopes/user:me/simulations").json()["runs"] == []
    assert _refused(gated.get(f"/api/scopes/user:me/simulations/{stored_run['run_id']}"))


@pytest.fixture
def legacy_run(gated):
    """A done run stored before records kept their gate: provider ``robot``, no ``access_gate`` on the record,
    in a batch. Its worker is since gone; the plugin declares ``robot`` -> the gate where the API imports it."""
    register_simulation_provider(FakeSimulationProvider("robot"))
    r = gated.post(
        "/api/scopes/user:me/simulations",
        json={"provider": "robot", "parameters": {"steps": 1}, "batch": {"id": "legacy-b1", "label": "old press"}},
    )
    assert r.status_code == 200, r.text
    run = _wait_done(gated, r.json()["run"]["run_id"])
    assert run["status"] == "done" and run["artefacts"], run
    assert "access_gate" not in run["provider"], "the shape of a record written before the gate was kept"
    unregister_simulation_provider("robot")
    declare_access_gate("robot", GATE)
    return run


def test_a_legacy_record_is_gated_by_its_provider_id_for_an_ungranted_scope(gated, legacy_run):
    run_id = legacy_run["run_id"]
    assert gated.get("/api/scopes/user:me/simulations").json()["runs"] == []
    assert gated.get("/api/scopes/user:me/simulations?batch=legacy-b1").json()["runs"] == []
    assert gated.get("/api/scopes/user:me/simulations/batches").json()["batches"] == []
    assert gated.get("/api/scopes/user:me/simulations/batches/legacy-b1").status_code == 404
    r = gated.get(f"/api/scopes/user:me/simulations/{run_id}")
    assert _refused(r) and r.json()["detail"]["plugin"] == GATE, r.text
    for artefact in legacy_run["artefacts"]:
        assert _refused(gated.get(f"/api/scopes/user:me/blobs/{artefact['key']}")), artefact["key"]


def test_a_legacy_record_is_seen_by_a_granted_scope_with_no_worker_online(gated, legacy_run):
    run_id = legacy_run["run_id"]
    assert all(p["id"] != "robot" for p in gated.get("/api/simulation/providers").json()["providers"])
    gated.switches.rows.append(_row("scope", SCOPE, True))
    assert [x["run_id"] for x in gated.get("/api/scopes/user:me/simulations").json()["runs"]] == [run_id]
    assert [b["id"] for b in gated.get("/api/scopes/user:me/simulations/batches").json()["batches"]] == ["legacy-b1"]
    assert gated.get(f"/api/scopes/user:me/simulations/{run_id}").status_code == 200
    for artefact in legacy_run["artefacts"]:
        assert gated.get(f"/api/scopes/user:me/blobs/{artefact['key']}").status_code == 200, artefact["key"]


def test_an_ungated_providers_runs_are_seen_as_before(gated):
    r = _start(gated, "plain-sim")
    assert r.status_code == 200
    run = _wait_done(gated, r.json()["run"]["run_id"])
    assert "access_gate" not in run["provider"]
    assert [x["run_id"] for x in gated.get("/api/scopes/user:me/simulations").json()["runs"]] == [run["run_id"]]
    assert gated.get(f"/api/scopes/user:me/blobs/{run['artefacts'][0]['key']}").status_code == 200


# --- advertised gates, remembered (migration 063) ------------------------------------------------
#
# The deployed API runs without the plugin's code: it declares no gate itself and learns them from
# the workers' advertisements, which it remembers so they hold while no such worker is online.

STALE_AFTER_S = 60.0


def _worker(worker_id: str = "w1", *, provider: str = "robot", gate: str | None = GATE, age_s: float = 0.0) -> dict:
    """A worker-registry row as the snapshot holds it, advertising one simulation provider."""
    spec = {"id": provider, "domain": "robotics", "capability": "robot-pool", "serving": True}
    if gate is not None:
        spec["access_gate"] = gate
    return {"worker_id": worker_id, "last_heartbeat": time.time() - age_s, "simulation_providers": [spec]}


def _advertise(c, *workers: dict) -> int:
    """What the worker-registry refresh does with a snapshot (``background_tasks.remember_advertised_gates``)."""
    import asyncio

    return asyncio.run(
        pa.RECORDER.record(c.app.state.db_pool, list(workers), now=time.time(), stale_after_s=STALE_AFTER_S)
    )


def test_the_live_workers_advertisements_are_what_is_remembered():
    plugin_worker = {
        "worker_id": "w2",
        "last_heartbeat": time.time(),
        "plugin_specs": [{"slug": "gated-plug", "access_gate": "Plug-Gate", "worker_capability": "Plug-Pool"}],
    }
    got = pa.advertised_gate_mappings(
        [
            _worker("w9", provider="b"),
            _worker("w1", provider="b", gate="first"),
            _worker(gate=None),
            _worker("old", provider="gone", age_s=600),
            plugin_worker,
        ],
        now=time.time(),
        stale_after_s=STALE_AFTER_S,
    )
    assert got == {
        # Several workers on one id: the first by worker id names it, whatever the listing order.
        ("simulation_providers", "b"): {"gate": "first", "advertised_by": "w1", "worker_pool": "robot-pool"},
        ("plugin_jobs", "gated-plug"): {"gate": "plug-gate", "advertised_by": "w2", "worker_pool": "plug-pool"},
    }  # no gate, and a stale worker, are not advertisements


def test_the_recorder_writes_only_what_changed_and_touches_last_seen_now_and_then():
    class _Store:
        def __init__(self):
            self.writes = []

    store = _Store()
    clock = [1000.0]
    rec = pa.GateAdvertisementRecorder(touch_after_s=3600.0, clock=lambda: clock[0])

    async def upsert(pool, **kw):
        store.writes.append(kw)

    import asyncio

    orig = dbm.upsert_advertised_gate
    dbm.upsert_advertised_gate = upsert
    try:

        def tick(*workers):
            return asyncio.run(rec.record(object(), list(workers), now=time.time(), stale_after_s=STALE_AFTER_S))

        assert tick(_worker()) == 1
        assert store.writes[0] == {
            "kind": "simulation_providers",
            "ident": "robot",
            "gate": GATE,
            "advertised_by": "w1",
            "worker_pool": "robot-pool",
        }
        # Every heartbeat after that, nothing changed: nothing written.
        for _ in range(5):
            clock[0] += 15.0
            assert tick(_worker()) == 0
        # The gate changed: written at once.
        assert tick(_worker(gate="robot-sim-2")) == 1 and store.writes[-1]["gate"] == "robot-sim-2"
        # Unchanged for an hour: written once more, to move last_seen.
        clock[0] += 3600.0
        assert tick(_worker(gate="robot-sim-2")) == 1
        assert tick(_worker(gate="robot-sim-2")) == 0
        # Forgotten (an admin removed the row): written again on the next advertisement.
        rec.forget("simulation_providers", "robot")
        assert tick(_worker(gate="robot-sim-2")) == 1
        # Without a database there is nowhere to write.
        assert asyncio.run(rec.record(None, [_worker()], now=time.time(), stale_after_s=STALE_AFTER_S)) == 0
    finally:
        dbm.upsert_advertised_gate = orig


def test_a_failed_write_is_retried_on_the_next_refresh():
    import asyncio

    calls = []

    async def flaky(pool, **kw):
        calls.append(kw)
        if len(calls) == 1:
            raise RuntimeError("database blip")

    rec = pa.GateAdvertisementRecorder()
    orig = dbm.upsert_advertised_gate
    dbm.upsert_advertised_gate = flaky
    try:

        def run():
            return asyncio.run(rec.record(object(), [_worker()], now=time.time(), stale_after_s=STALE_AFTER_S))

        assert run() == 0
        assert run() == 1
        assert run() == 0
    finally:
        dbm.upsert_advertised_gate = orig


def test_the_registry_refresh_remembers_and_never_raises(monkeypatch):
    import asyncio

    from ada.comms.rest import background_tasks

    seen = []

    async def record(pool, workers, *, now, stale_after_s):
        seen.append((pool, list(workers), stale_after_s))
        raise RuntimeError("boom")

    monkeypatch.setattr(pa.RECORDER, "record", record)

    class _Queue:
        WORKER_STALE_AFTER_S = 45.0

    pool = object()
    asyncio.run(background_tasks.remember_advertised_gates(_Queue(), {"workers": [_worker()]}, pool))
    assert seen and seen[0][0] is pool and seen[0][2] == 45.0
    asyncio.run(background_tasks.remember_advertised_gates(_Queue(), {"workers": [_worker()]}, None))
    assert len(seen) == 1  # no database: not asked


@pytest.fixture
def slim_legacy_run(gated):
    """A done run of provider ``robot`` whose record has no ``access_gate`` (stored before records kept
    it), on an API that does not import the plugin: nothing is declared in code. A worker advertised
    ``robot`` -> the gate once; it is since gone."""
    register_simulation_provider(FakeSimulationProvider("robot"))
    r = _start(gated, "robot")
    assert r.status_code == 200, r.text
    run = _wait_done(gated, r.json()["run"]["run_id"])
    assert run["status"] == "done" and run["artefacts"] and "access_gate" not in run["provider"], run
    unregister_simulation_provider("robot")
    assert "robot" not in pa.declared_provider_gates()
    # Before the worker advertised, nothing knows the gate: the run is seen, as it was under #640's bug.
    assert [x["run_id"] for x in gated.get("/api/scopes/user:me/simulations").json()["runs"]] == [run["run_id"]]
    assert _advertise(gated, _worker()) == 1
    # ...and the worker goes offline: its heartbeat is stale, and the provider is not listed.
    assert _advertise(gated, _worker(age_s=3600)) == 0
    assert all(p["id"] != "robot" for p in gated.get("/api/simulation/providers").json()["providers"])
    return run


def test_a_remembered_gate_hides_a_legacy_run_from_an_ungranted_scope_with_the_worker_offline(gated, slim_legacy_run):
    run_id = slim_legacy_run["run_id"]
    assert gated.switches.advertised[("simulation_providers", "robot")]["gate"] == GATE
    assert gated.get("/api/scopes/user:me/simulations").json()["runs"] == []
    r = gated.get(f"/api/scopes/user:me/simulations/{run_id}")
    assert _refused(r) and r.json()["detail"]["plugin"] == GATE, r.text
    for artefact in slim_legacy_run["artefacts"]:
        assert _refused(gated.get(f"/api/scopes/user:me/blobs/{artefact['key']}")), artefact["key"]
    # Granted: seen again, with no worker online.
    gated.switches.rows.append(_row("scope", SCOPE, True))
    assert [x["run_id"] for x in gated.get("/api/scopes/user:me/simulations").json()["runs"]] == [run_id]
    assert gated.get(f"/api/scopes/user:me/simulations/{run_id}").status_code == 200


def test_a_remembered_gate_stays_listed_for_the_admin_with_no_worker_online(gated, slim_legacy_run):
    unregister_simulation_provider("gated-sim")  # nothing online names the gate either
    body = gated.get("/api/admin/plugin-access").json()
    gates = {g["id"]: g["sources"] for g in body["gates"]}
    assert gates[GATE] == ["advertised:simulation_providers:robot"]
    [row] = body["advertised"]
    assert {k: row[k] for k in ("kind", "ident", "gate", "advertised_by", "worker_pool")} == {
        "kind": "simulation_providers",
        "ident": "robot",
        "gate": GATE,
        "advertised_by": "w1",
        "worker_pool": "robot-pool",
    }
    assert row["first_seen"] and row["last_seen"]
    # Granted and revoked as any other gate.
    ref = {"principal_kind": "scope", "principal": SCOPE, "plugin_id": GATE}
    assert gated.put("/api/admin/plugin-access", json={**ref, "enabled": True}).status_code == 200
    assert gated.get(f"/api/scopes/user:me/simulations/{slim_legacy_run['run_id']}").status_code == 200
    assert gated.request("DELETE", "/api/admin/plugin-access", json=ref).json() == {"removed": True}
    assert _refused(gated.get(f"/api/scopes/user:me/simulations/{slim_legacy_run['run_id']}"))


def test_precedence_binding_then_code_then_remembered():
    plugins.reset_registry()
    try:
        none = pa.parse_bindings(None)
        remembered = {"simulation_providers": {"robot": GATE}, "plugin_jobs": {}}
        # The remembered gate alone.
        assert pa.gates_for({}, "robot", "simulation_providers", none, remembered) == {GATE}
        assert pa.gates_for({}, "other", "simulation_providers", none, remembered) == set()
        # An explicit binding wins: the remembered row is not consulted.
        bound = pa.parse_bindings('{"simulation_providers": {"robot": "bound-gate"}}')
        assert pa.gates_for({}, "robot", "simulation_providers", bound, remembered) == {"bound-gate"}
        # So does a declaration in code.
        declare_access_gate("robot", "code-gate")
        assert pa.gates_for({}, "robot", "simulation_providers", none, remembered) == {"code-gate"}
        # Binding and code stay OR-ed with each other, as before.
        assert pa.gates_for({}, "robot", "simulation_providers", bound, remembered) == {"bound-gate", "code-gate"}
        # A record (or live spec) that carries its own gate is never given a second, stale one.
        plugins.reset_registry()
        assert pa.gates_for({"access_gate": "own"}, "robot", "simulation_providers", none, remembered) == {"own"}
    finally:
        plugins.reset_registry()


def test_a_binding_beats_the_remembered_gate_for_a_legacy_run(gated, slim_legacy_run):
    run_id = slim_legacy_run["run_id"]
    gated.switches.settings[pa.BINDINGS_SETTING] = '{"simulation_providers": {"robot": "bound-gate"}}'
    r = gated.get(f"/api/scopes/user:me/simulations/{run_id}")
    assert _refused(r) and r.json()["detail"]["plugin"] == "bound-gate"
    # The remembered gate being on does not open it; the bound one does.
    gated.switches.rows.append(_row("scope", SCOPE, True))
    assert _refused(gated.get(f"/api/scopes/user:me/simulations/{run_id}"))
    gated.switches.rows.append(_row("scope", SCOPE, True, "bound-gate"))
    assert gated.get(f"/api/scopes/user:me/simulations/{run_id}").status_code == 200


def test_an_admin_removes_a_stale_remembered_gate(gated, slim_legacy_run):
    run_id = slim_legacy_run["run_id"]
    url = "/api/admin/plugin-access/advertised"
    for bad in ({"kind": "nope", "ident": "robot"}, {"kind": "simulation_providers", "ident": " "}, {}):
        assert gated.request("DELETE", url, json=bad).status_code == 400
    ref = {"kind": "simulation_providers", "ident": "robot"}
    assert gated.request("DELETE", url, json=ref).json() == {"removed": True}
    assert gated.request("DELETE", url, json=ref).json() == {"removed": False}
    assert gated.switches.audits[-1]["action"] == "plugin_access_forget_advertised"
    assert gated.switches.audits[-1]["key"] == "simulation_providers:robot"
    body = gated.get("/api/admin/plugin-access").json()
    assert body["advertised"] == []
    assert all("advertised:simulation_providers:robot" not in g["sources"] for g in body["gates"])
    # Nothing gates the legacy run any more.
    assert gated.get(f"/api/scopes/user:me/simulations/{run_id}").status_code == 200
    # A worker that still advertises it writes it again (this process forgot it had written it).
    assert _advertise(gated, _worker()) == 1
    assert _refused(gated.get(f"/api/scopes/user:me/simulations/{run_id}"))


def test_an_unreadable_store_refuses_listings_and_fetches(gated, slim_legacy_run, monkeypatch):
    async def broken(pool):
        raise RuntimeError("database down")

    monkeypatch.setattr(dbm, "list_advertised_gates", broken)
    gated.switches.rows.append(_row("scope", SCOPE, True))  # even where it would be on
    run_id = slim_legacy_run["run_id"]
    for r in (
        gated.get("/api/scopes/user:me/simulations"),
        gated.get(f"/api/scopes/user:me/simulations/{run_id}"),
        gated.get(f"/api/scopes/user:me/blobs/{slim_legacy_run['artefacts'][0]['key']}"),
        _start(gated, "gated-sim"),
    ):
        assert r.status_code == 503 and r.json()["detail"]["code"] == pa.ACCESS_UNAVAILABLE_CODE, r.text
    # The admin page still answers, the switches usable; the remembered rows are null.
    body = gated.get("/api/admin/plugin-access").json()
    assert body["advertised"] is None and body["rows"]


def test_the_advertisements_migration_is_the_next_one():
    mig = pathlib.Path(pa.__file__).parent / "migrations"
    names = sorted(p.name for p in mig.glob("*.sql"))
    # Later migrations may follow it (064_issue_reports.sql); 063 is this one, and only this one.
    assert "063_plugin_gate_advertisements.sql" in names
    assert [p.name for p in mig.glob("063_*.sql")] == ["063_plugin_gate_advertisements.sql"]
    sql = (mig / "063_plugin_gate_advertisements.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS plugin_gate_advertisements" in sql
    assert "PRIMARY KEY (kind, ident)" in sql
    for column in ("first_seen", "last_seen", "advertised_by", "worker_pool"):
        assert column in sql


# --- live Postgres ------------------------------------------------------------------------------


@contextlib.asynccontextmanager
async def _pool():
    pool = await dbm.init_pool(POSTGRES_URL)
    try:
        yield pool
    finally:
        await dbm.close_pool(pool)


@needs_postgres
@pytest.mark.asyncio
async def test_switches_round_trip_and_the_table_refuses_what_it_must():
    from ada.comms.rest.db import plugin_access as store

    gate = f"zz-test-{uuid.uuid4().hex[:8]}"
    sub = f"user-{gate}"
    async with _pool() as pool:
        try:
            on = await store.set_plugin_access(
                pool, principal_kind="scope", principal="shared", plugin_id=gate, enabled=True, granted_by="admin"
            )
            again = await store.set_plugin_access(
                pool, principal_kind="scope", principal="shared", plugin_id=gate, enabled=False
            )
            assert again["id"] == on["id"] and again["enabled"] is False
            await store.set_plugin_access(pool, principal_kind="user", principal=sub, plugin_id=gate, enabled=True)
            rows = await store.plugin_access_rows_for(pool, scope="shared", user_sub=sub, plugin_ids=[gate])
            assert pa.effective_enabled(rows, gate, "shared", sub) is True
            assert pa.effective_enabled(rows, gate, "shared", "nobody") is False
            assert len(await store.list_plugin_access(pool, plugin_id=gate)) == 2
            for bad in (
                {"principal_kind": "scope", "principal": "providers"},
                {"principal_kind": "scope", "principal": "corpus/x"},
            ):
                with pytest.raises(Exception):
                    await store.set_plugin_access(pool, **bad, plugin_id=gate, enabled=True)
            with pytest.raises(Exception):
                await store.set_plugin_access(pool, principal_kind="user", principal=sub, plugin_id="BAD", enabled=True)
            assert await store.clear_plugin_access(pool, principal_kind="user", principal=sub, plugin_id=gate) is True
            assert await store.clear_plugin_access(pool, principal_kind="user", principal=sub, plugin_id=gate) is False
        finally:
            await pool.execute("DELETE FROM plugin_access WHERE plugin_id = $1", gate)


@needs_postgres
@pytest.mark.asyncio
async def test_the_advertisements_migration_applies_and_the_store_round_trips():
    from ada.comms.rest.db import plugin_gates as store

    ident = f"zz-test-{uuid.uuid4().hex[:8]}"
    async with _pool() as pool:  # init_pool applies every pending migration, 063 included
        try:
            applied = await pool.fetchval(
                "SELECT 1 FROM schema_version WHERE version = '063_plugin_gate_advertisements'"
            )
            assert applied == 1
            await store.upsert_advertised_gate(
                pool, kind="simulation_providers", ident=ident, gate=GATE, advertised_by="w1", worker_pool="p"
            )
            [first] = [r for r in await store.list_advertised_gates(pool) if r["ident"] == ident]
            assert first["gate"] == GATE and first["advertised_by"] == "w1" and first["worker_pool"] == "p"
            # The same gate again: last_seen moves, first_seen stays.
            await store.upsert_advertised_gate(pool, kind="simulation_providers", ident=ident, gate=GATE)
            [again] = [r for r in await store.list_advertised_gates(pool) if r["ident"] == ident]
            assert again["first_seen"] == first["first_seen"] and again["last_seen"] >= first["last_seen"]
            assert again["advertised_by"] is None
            # A new gate starts the row over.
            await store.upsert_advertised_gate(pool, kind="simulation_providers", ident=ident, gate="other")
            [moved] = [r for r in await store.list_advertised_gates(pool) if r["ident"] == ident]
            assert moved["gate"] == "other" and moved["first_seen"] >= again["last_seen"]
            assert (await pa.read_advertised_gates(pool))["simulation_providers"][ident] == "other"
            with pytest.raises(Exception):
                await store.upsert_advertised_gate(pool, kind="simulation_providers", ident=ident, gate="BAD ID")
            with pytest.raises(ValueError):
                await store.upsert_advertised_gate(pool, kind="nope", ident=ident, gate=GATE)
            assert await store.delete_advertised_gate(pool, kind="simulation_providers", ident=ident) is True
            assert await store.delete_advertised_gate(pool, kind="simulation_providers", ident=ident) is False
        finally:
            await pool.execute("DELETE FROM plugin_gate_advertisements WHERE ident = $1", ident)


# --- a run whose record can't be read -------------------------------------------------------------


MEMBER = User(sub="member", email="m@test.invalid", display_name="M", groups=frozenset(), is_admin=False)
RID = "0" * 31 + "1"


@pytest.fixture(params=["shared", "user:me", "project:00000000-0000-4000-8000-000000000001"])
def run_files(gated, request, monkeypatch, tmp_path):
    """The files of a run of the ungated provider, in a scope a member can open, and that member."""
    who = {"user": MEMBER}
    gated.app.dependency_overrides[auth_module.current_user] = lambda: who["user"]

    async def is_member(pool, project_id, sub):
        return True

    monkeypatch.setattr(dbm, "is_project_member", is_member)

    def directory() -> pathlib.Path:
        kind, _, ident = request.param.partition(":")
        where = {"shared": "shared", "user": f"users/{who['user'].sub}", "project": f"projects/{ident}"}[kind]
        return tmp_path / "store" / where / "_simulations" / RID

    def put(record: bytes | None) -> None:
        for user in (MEMBER, User.local_dev()):
            who["user"] = user
            run = directory()
            (run / "artefacts").mkdir(parents=True, exist_ok=True)
            (run / "artefacts" / "a.bin").write_bytes(b"0123456789")
            if record is not None:
                (run / "run.json").write_bytes(record)

    def get(user=MEMBER, **kw):
        who["user"] = user
        return gated.get(f"/api/scopes/{request.param}/blobs/_simulations/{RID}/artefacts/a.bin", **kw)

    def url(user=MEMBER):
        who["user"] = user
        return gated.post(
            f"/api/scopes/{request.param}/download-url", json={"key": f"_simulations/{RID}/artefacts/a.bin"}
        )

    return SimpleNamespace(put=put, get=get, url=url, client=gated, directory=directory)


def _record() -> bytes:
    provider = {"id": "plain-sim", "domain": "robotics", "engine": "fake", "version": "1"}
    started_by = {"id": "starter-1", "display": "Starter"}
    return json.dumps(
        new_run_record(run_id=RID, provider=provider, parameters={}, inputs=[], started_by=started_by)
    ).encode()


DAMAGED = {
    "empty": b"",
    "cut short": _record()[:-9],
    "not a record": b"[]",
    "no provider": json.dumps({**json.loads(_record()), "provider": None}).encode(),
    "compressed and cut short": gzip.compress(_record())[:-20],
    "compressed and spoilt": gzip.compress(_record())[:12] + b"\xff" * 40,
}


def _presigning(monkeypatch) -> None:
    async def presigned(self, scope, key, **kw):
        return "https://store.test/" + key

    monkeypatch.setattr(Storage, "supports_presigned_uploads", property(lambda self: True))
    monkeypatch.setattr(Storage, "presigned_get_url", presigned)


def test_a_file_of_a_run_with_a_record_opens(run_files, monkeypatch):
    _presigning(monkeypatch)
    run_files.put(_record())
    for user in (MEMBER, User.local_dev()):
        r = run_files.get(user)
        assert r.status_code == 200 and r.content == b"0123456789"
        assert DAMAGED_RUN_HEADER not in r.headers
        r = run_files.url(user)
        assert r.status_code == 200 and "warning" not in r.json()


@pytest.mark.parametrize("record", DAMAGED.values(), ids=DAMAGED)
def test_a_damaged_record_opens_the_runs_files_to_administrators_only(run_files, monkeypatch, record):
    _presigning(monkeypatch)
    run_files.put(record)
    for r in (run_files.get(), run_files.get(headers={"Range": "bytes=1-2"}), run_files.url()):
        assert r.status_code == 403, r.text
        assert "run is damaged" in r.json()["detail"] and "administrator" in r.json()["detail"]
        assert not any(name in r.text for name in ("starter-1", "Starter", "plain-sim", RID, MEMBER.sub))
    admin = User.local_dev()
    whole, part, url = run_files.get(admin), run_files.get(admin, headers={"Range": "bytes=1-2"}), run_files.url(admin)
    assert (whole.status_code, whole.content) == (200, b"0123456789")
    assert (part.status_code, part.content) == (206, b"12")
    assert "damaged" in whole.headers[DAMAGED_RUN_HEADER] and "damaged" in part.headers[DAMAGED_RUN_HEADER]
    assert url.status_code == 200 and "damaged" in url.json()["warning"]
    # Also where the file itself is not there.
    (run_files.directory() / "artefacts" / "a.bin").unlink()
    gone = run_files.get(admin)
    assert gone.status_code == 404 and "damaged" in gone.headers[DAMAGED_RUN_HEADER]


@pytest.mark.parametrize("user", [MEMBER, User.local_dev()], ids=["member", "administrator"])
def test_a_storage_that_does_not_answer_for_the_record_is_a_server_error(run_files, monkeypatch, user):
    _presigning(monkeypatch)
    run_files.put(_record())
    get_bytes = Storage.get_bytes

    async def silent(self, scope, key):
        if key.endswith("run.json"):
            raise ConnectionError("store.internal:3900 did not answer")
        return await get_bytes(self, scope, key)

    monkeypatch.setattr(Storage, "get_bytes", silent)
    for r in (run_files.get(user), run_files.url(user)):
        assert r.status_code == 503, r.text
        assert "storage" in r.json()["detail"] and "store.internal" not in r.text


def test_a_file_with_no_run_record_is_served_as_any_file_of_the_scope(run_files):
    run_files.put(None)
    r = run_files.get()
    assert r.status_code == 200 and DAMAGED_RUN_HEADER not in r.headers


def test_what_is_left_of_a_deleted_run_is_not_found(run_files):
    run_files.put(None)
    for user in (MEMBER, User.local_dev()):
        run_files.get(user)  # the scope of this user
        marker = run_files.directory().parent / "_deleted" / RID
        marker.parent.mkdir(exist_ok=True)
        marker.write_bytes(b"{}")
        assert run_files.get(user).status_code == 404
