"""Who may open a simulation run's files is asked by every route that is handed a key of one
(``routes.run_access``): a file of a gated provider's run, and what was made from it, answers 403
``plugin_access_off`` where the plugin is off, before anything is read, started, stored or deleted.

``test_every_route_asks_...`` goes through the app's own routes. A new route that resolves its scope
with ``scope_from_path`` passes as it is; one that does not is added to ``NOT_ASKED`` with the reason,
or asks by ``run_access.require_keys``.
"""

from __future__ import annotations

import asyncio
import dataclasses
import json
import urllib.parse
from unittest.mock import AsyncMock

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.fb_wrap_deserializer import deserialize_root_message  # noqa: E402
from ada.comms.fb_wrap_model_gen import (  # noqa: E402
    CommandTypeDC,
    MessageDC,
    ServerDC,
    TargetTypeDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message  # noqa: E402
from ada.comms.rest import simulation_runs  # noqa: E402
from ada.comms.rest import clash_details, local_jobs, local_queue  # noqa: E402
from ada.comms.rest import plugin_access as pa  # noqa: E402
from ada.comms.rest.auth import User, current_user  # noqa: E402
from ada.comms.rest.job_transport import (  # noqa: E402
    JobRequest,
    LocalJobTransport,
    QueueJobTransport,
)
from ada.comms.rest.routes import run_access, storage  # noqa: E402
from ada.comms.rest.scope import Scope  # noqa: E402

from .test_browser_jobs import _MemQueue  # noqa: E402
from .test_plugin_access import (  # noqa: E402, F401 -- fixtures
    GATE,
    ME,
    SCOPE,
    _refused,
    _row,
    gated,
    stored_run,
)

API = "/api/scopes/user:me"
RUN = "0123456789abcdef0123456789abcdef"

# --- which run a key belongs to, pure ------------------------------------------------------------


@pytest.mark.parametrize(
    "key",
    [
        f"_simulations/{RUN}/run.json",
        f"/_simulations/{RUN}/out/model.ifc",
        f"_derived/_simulations/{RUN}/model.ifc.glb",
        f"_derived/_simulations/{RUN}/model.ifc/fea/manifest.json",
        f"_reconvert/_simulations/{RUN}/model.ifc.glb",
        f"_derived/_derived/_simulations/{RUN}/model.ifc.glb.stp",
        f"_derived/some-plugin/v1/file/_simulations/{RUN}/model.ifc/out.json",
        f"_simulations//{RUN}/model.ifc",
        f"//_simulations/{RUN}//model.ifc",
        f"_derived//_simulations/{RUN}/model.ifc.glb",
        f"_derived/some-plugin//v1/file//_simulations//{RUN}/model.ifc/out.json",
        f"./_simulations/./{RUN}/model.ifc",
        f"models/../_simulations/{RUN}/model.ifc",
        f"_derived/some-plugin/v1/file/_derived/_simulations/{RUN}/model.ifc.glb/out.json",
        f"_derived/some-plugin/v1/file/_derived/_derived/_simulations/{RUN}/model.ifc.glb.stp/out.json",
        f"_derived/some-plugin/v1/file/_reconvert/_simulations/{RUN}/model.ifc.glb/out.json",
        f"_reconvert/_derived/some-plugin/file/_derived/other-plugin/v2/file/_simulations/{RUN}/a.ifc/out.json",
    ],
)
def test_a_key_of_a_run_and_of_what_was_made_from_it_names_the_run(key):
    assert run_access.run_id_of_key(key) == RUN
    assert storage._run_id_of_key(key) == RUN


@pytest.mark.parametrize(
    "key",
    [
        "",
        "models/frame.ifc",
        "_derived/models/frame.ifc.glb",
        "_simulations/",
        f"_simulations/{RUN}",
        "_simulations/_batches/b1.json",
        f"models/_simulations/{RUN}/model.ifc",
        f"models/file/_simulations/{RUN}/model.ifc",
        f"_simulations/{RUN}/../../models/a.ifc",
        "_derived/some-plugin/v1/file/_derived/models/a.ifc.glb/out.json",
        f"_derived/some-plugin/v1/_derived/_simulations/{RUN}/model.ifc/out.json",
        f"_derived/some-plugin/v1/file/models/_derived/_simulations/{RUN}/model.ifc/out.json",
        f"models/file/_derived/_simulations/{RUN}/model.ifc.glb",
        "_derived/some-plugin/v1/file/_derived/_simulations/_batches/b1.json",
    ],
)
def test_any_other_key_names_no_run(key):
    assert run_access.run_id_of_key(key) is None


@pytest.mark.parametrize(
    "value",
    [
        f"_simulations/{RUN}/model.ifc",
        f"  /_simulations/{RUN}/model.ifc ",
        f"_simulations/{RUN}",
        f"models/a.ifc,_derived/_simulations/{RUN}/model.ifc.glb",
        f"file:_simulations/{RUN}/model.ifc#beam-1",
        f"file/_simulations/{RUN}/model.ifc",
        f"_simulations//{RUN}/model.ifc",
        f"file//_simulations//{RUN}/model.ifc",
        f"_derived//_simulations/{RUN}//model.ifc.glb",
        {"options": [{"deep": {"ref": f"_simulations/{RUN}/model.ifc"}}]},
        {f"_simulations/{RUN}/model.ifc": 1},
        json.dumps({"source_key": f"_simulations/{RUN}/model.ifc"}),
        json.dumps({"source_key": f"_simulations/{RUN}/model.ifc"}).replace("_", "\\u005f"),
    ],
)
def test_a_run_is_found_wherever_a_request_names_it(value):
    assert list(run_access.run_keys_in(value)) == [RUN]


def test_a_value_that_names_no_run_finds_none():
    deep: list = []
    for _ in range(5000):
        deep = [deep]
    assert run_access.run_keys_in("models/a.ifc", None, 3, {"a": ["_derived/b.ifc.glb", True]}, deep) == {}


# --- every route of the app ----------------------------------------------------------------------

#: Routes that take no scope in their path, by why the walk below does not ask them for a run's file.
NOT_ASKED = {
    "the app's own pages, its health and settings: no file of a scope": {
        "GET /api/openapi.json",
        "GET /api/docs",
        "GET /docs/oauth2-redirect",
        "GET /redoc",
        "GET /healthz",
        "GET /readyz",
        "GET /api/config",
        "GET /config.js",
        "GET /api/workers/bootstrap",
        "GET /api/settings/{key}",
        "GET /api/plugins",
        "GET /api/advertisements/revision",
        "GET /api/components/profiles",
        "GET /api/components/specs",
        "GET /api/simulation/providers",
        "GET /api/provider-grants/datasets",
        "GET /api/local/jobs",
        "PUT /api/local/jobs/settings",
    },
    "the caller's own account": {
        "GET /api/me",
        "GET /api/projects",
        "GET /api/me/preferences/{key}",
        "PUT /api/me/preferences/{key}",
        "DELETE /api/me/preferences/{key}",
    },
    "a worker's, with the token of its one job: the job was asked for as it was submitted": {
        "GET /api/jobs/{job_id}/storage/object",
        "GET /api/jobs/{job_id}/storage/download-url",
        "GET /api/jobs/{job_id}/storage/blob",
        "GET /api/jobs/{job_id}/storage/list",
        "PUT /api/jobs/{job_id}/storage/object",
        "POST /api/jobs/{job_id}/storage/upload",
        "POST /api/jobs/{job_id}/storage/upload/parts",
        "POST /api/jobs/{job_id}/storage/upload/complete",
        "POST /api/jobs/{job_id}/storage/upload/abort",
        "PUT /api/jobs/{job_id}/storage/upload/single",
        "PUT /api/jobs/{job_id}/storage/upload/part",
        "POST /api/jobs/{job_id}/status",
    },
    "passes a message to a viewer, which fetches each file through the routes that ask": {
        "GET /api/viewer/commands/schema",
        "GET /api/viewer/sessions",
        "GET /api/viewer/sessions/{session_id}",
        "POST /api/viewer/commands",
        "GET /api/viewer/commands/{command_id}",
        "POST /api/viewer/ws-ticket",
        "WS /api/viewer/ws",
        "POST /api/local-bridge/pair/start",
        "POST /api/local-bridge/pair/poll",
        "POST /api/local-bridge/pair/confirm",
        "GET /api/local-bridge/clients",
        "POST /api/local-bridge/requests",
        "GET /api/local-bridge/requests/{request_id}",
        "POST /api/local-bridge/requests/{request_id}/cancel",
        "POST /api/local-bridge/revoke",
        "POST /api/local-bridge/ws-ticket",
        "WS /api/local-bridge/ws",
    },
    "a report's own files: a copy of a scope's file leaves out every hidden key, a run's among them": {
        "POST /api/issue-reports",
        "GET /api/feedback/config",
        "POST /api/feedback",
        "GET /api/feedback/mine",
        "GET /api/feedback/{report_id}/assets/{name}",
        "GET /api/feedback/{report_id}/share",
        "DELETE /api/feedback/{report_id}/share",
        "PUT /api/feedback/{report_id}/share/files/{file_id}",
        "POST /api/feedback/{report_id}/share/files/{file_id}/complete",
        "POST /api/feedback/{report_id}/share/files/{file_id}/open",
    },
    "asked by a test of its own below: the key is in a binary message, or in the stored job": {
        "POST /api/rpc",
        "GET /api/convert/{job_id}",
    },
}

#: Routes whose body is a file's bytes: the path and the query say which file it is.
BODY_IS_A_FILE = {
    "PUT /api/scopes/{scope}/blobs/{key:path}",
    "PUT /api/scopes/{scope}/derived",
    "POST /api/scopes/{scope}/fea/artefacts",
    "POST /api/scopes/{scope}/fea/artefact",
    "PUT /api/scopes/{scope}/browser-jobs/{job_id}/outputs/{name:path}",
    "POST /api/scopes/{scope}/equipment-types/{type_id}/cad",
    "PUT /api/scopes/{scope}/procedural-models/{model_id}/compiled",
    "POST /api/scopes/{scope}/procedural-models/import-xlsx/upload",
    "POST /api/scopes/{scope}/assets/build/result",
}


def _routes(app) -> list[str]:
    """``METHOD path`` of every route, those of included routers too. An administrator's own work
    (``/api/admin``) and the static files (mounts) are not in question."""
    out, todo = [], list(app.routes)
    while todo:
        route = todo.pop()
        if hasattr(route, "endpoint"):
            methods = (getattr(route, "methods", None) or {"WS"}) - {"HEAD"}
            out += [f"{method} {route.path}" for method in methods if not route.path.startswith("/api/admin/")]
        else:
            todo += getattr(route, "routes", None) or []
    return sorted(out)


def _files(c) -> dict[str, bytes]:
    root = c.store_root
    return {str(p.relative_to(root)): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.fixture
def server(gated, stored_run, tmp_path):  # noqa: F811
    """The server with a done run of a provider whose plugin is off for the caller. ``run_key`` is the
    first file it stored."""
    gated.store_root = tmp_path / "store"
    gated.run_id = stored_run["run_id"]
    gated.run_key = stored_run["artefacts"][0]["key"]
    return gated


def _turn_on(c) -> None:
    c.switches.rows.append(_row("user", ME, True))


def _probes(route: str, key: str):
    """``(where, method, url, body)``: a request of ``route`` for each place it can be handed ``key``."""
    method, path = route.split(" ", 1)
    url = path.replace("{scope}", "user:me")
    plain = []
    for part in url.split("/"):
        plain.append("x" if part.startswith("{") else part)
    plain_url = "/".join(plain)
    query = "?" + urllib.parse.urlencode({"some_name": key})
    yield "query", method, plain_url + query, None
    for name in [p for p in url.split("/") if p.endswith(":path}")]:
        filled = "/".join(key if p == name else ("x" if p.startswith("{") else p) for p in url.split("/"))
        yield "path", method, filled, None
    if method != "GET" and route not in BODY_IS_A_FILE:
        yield "body", method, plain_url, {"some": [{"name": key}]}


def test_every_route_asks_who_may_see_the_run_before_it_does_anything(server):
    routes = _routes(server.app)
    assert len(routes) > 200
    excepted = {route for group in NOT_ASKED.values() for route in group}
    assert excepted <= set(routes), "no longer a route: " + ", ".join(sorted(excepted - set(routes)))
    assert BODY_IS_A_FILE <= set(routes)

    before, jobs = _files(server), set(local_jobs.registry._jobs)
    silent = []
    for route in routes:
        if route in excepted:
            continue
        if "{scope}" in route:
            probes = list(_probes(route, server.run_key))
        else:  # the scope is in the query
            method, path = route.split(" ", 1)
            url = path.replace("{plugin_id}", "some-plugin") + "?scope=user:me"
            probes = [
                (
                    "body",
                    method,
                    url,
                    {"spec_name": "s", "inputs": {"some": [server.run_key]}, "options": {"some": [server.run_key]}},
                )
            ]
        for where, method, url, body in probes:
            r = server.request(method, url, json=body)
            if not (r.status_code == 403 and "plugin_access_off" in r.text):
                silent.append(f"{route} ({where}): {r.status_code}")
    assert not silent, f"{len(silent)} did not ask, see run_access:\n" + "\n".join(silent)
    assert _files(server) == before
    assert set(local_jobs.registry._jobs) == jobs


# --- what belongs to a run -----------------------------------------------------------------------


@pytest.mark.parametrize("form", ["_derived/{}.glb", "_reconvert/{}.glb", "_derived/_derived/{}.glb.stp"])
def test_what_was_made_from_a_runs_file_is_handed_out_where_the_run_is_seen(server, form):
    key = form.format(server.run_key)
    path = server.store_root / SCOPE / key
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"made")
    assert _refused(server.get(f"{API}/blobs/{key}"))
    assert _refused(server.post(f"{API}/download-url", json={"key": key}))
    _turn_on(server)
    r = server.get(f"{API}/blobs/{key}")
    assert r.status_code == 200 and r.content == b"made"


def test_a_key_is_found_however_the_body_is_written(server):
    plain = json.dumps({"source_key": server.run_key, "target_format": "glb"})
    escaped = plain.replace("_", "\\u005f")
    for raw in (plain.encode(), escaped.encode(), plain.encode("utf-16"), plain.encode("utf-32-le")):
        for kind in ("application/json", "text/plain"):
            r = server.post(f"{API}/convert", content=raw, headers={"content-type": kind})
            assert _refused(r), (raw[:20], kind, r.text)


def test_the_file_list_leaves_out_what_belongs_to_a_run_the_caller_may_not_see(server):
    made = f"_derived/{server.run_key}.glb"
    for key in (made, "models/a.ifc", "_derived/models/a.ifc.glb"):
        path = server.store_root / SCOPE / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
    hidden = server.get(f"{API}/files", params={"include_derived": True})
    assert hidden.status_code == 200
    assert server.run_id not in hidden.text and "models/a.ifc" in hidden.text
    _turn_on(server)
    assert server.run_id in server.get(f"{API}/files", params={"include_derived": True}).text


@pytest.fixture
def member(server):
    """Turns the caller into one who is no administrator."""
    plain = dataclasses.replace(User.local_dev(), is_admin=False)
    return lambda: server.app.dependency_overrides.update({current_user: lambda: plain})


def _forget() -> None:
    """The records of ended runs are read again."""
    simulation_runs.SETTLED._held.clear()


def _listed(server) -> bool:
    r = server.get(f"{API}/files", params={"include_derived": True})
    assert r.status_code == 200, r.text
    return server.run_id in r.text


def test_files_of_no_record_are_listed_as_the_file_route_hands_them_out(server, member):
    (server.store_root / SCOPE / f"_simulations/{server.run_id}/run.json").unlink()
    _forget()
    member()
    assert server.get(f"{API}/blobs/{server.run_key}").status_code == 200
    assert _listed(server)


def test_a_damaged_record_hides_the_runs_files_from_all_but_an_administrator(server, member):
    (server.store_root / SCOPE / f"_simulations/{server.run_id}/run.json").write_bytes(b"{")
    _forget()
    assert _listed(server)
    member()
    assert not _listed(server)


def test_a_record_the_storage_does_not_hand_over_hides_the_runs_files(server, monkeypatch):
    async def down(*_a):
        raise OSError("no answer")

    _forget()
    monkeypatch.setattr(simulation_runs, "read_run", down)
    assert not _listed(server)


def test_a_file_list_reads_the_switches_once_and_an_ended_runs_record_once(server, monkeypatch):
    _forget()
    counts = _counted(server, monkeypatch)
    _listed(server)
    assert counts == {"switches": 1, "records": 1}
    _listed(server)
    assert counts == {"switches": 2, "records": 1}


# --- keys that are not in the request ------------------------------------------------------------


def _view(key: str) -> bytes:
    return serialize_root_message(
        MessageDC(
            instance_id=5,
            command_type=CommandTypeDC.VIEW_FILE_OBJECT,
            target_group=TargetTypeDC.SERVER,
            client_type=TargetTypeDC.WEB,
            request_id="r-1",
            server=ServerDC(get_file_object_by_name=key),
        )
    )


def test_a_message_for_a_runs_file_is_refused(server):
    key = f"_simulations/{server.run_id}/out.glb"
    (server.store_root / SCOPE / key).write_bytes(b"glb")
    headers = {"X-Scope": "user:me"}
    assert _refused(server.post("/api/rpc", content=_view(key), headers=headers))
    _turn_on(server)
    r = server.post("/api/rpc", content=_view(key), headers=headers)
    assert r.status_code == 200
    assert deserialize_root_message(r.content).command_type == CommandTypeDC.SERVER_REPLY


def test_a_job_kept_on_the_server_is_told_of_where_the_run_is_seen(server):
    job = local_jobs.LocalJob(
        job_id="local-run-file-job",
        plugin_id="core",
        scope_kind="user",
        scope_id=ME,
        derived_key=f"_derived/{server.run_key}.glb",
    )
    job.status = local_jobs.STATUS_DONE
    local_jobs.registry.add(job)
    assert _refused(server.get(f"/api/convert/{job.job_id}"))
    _turn_on(server)
    assert server.get(f"/api/convert/{job.job_id}").status_code == 200


def test_a_job_whose_result_is_kept_under_a_hash_is_told_of_where_the_run_is_seen(server, monkeypatch):
    """The source key or an option names the run: no other key of such a job does."""
    made = []

    def start(**kw):
        job = local_jobs.LocalJob(f"local-hash-{len(made)}", "core", "user", ME, "_derived/core/ab12/out.json")
        made.append(job)
        local_jobs.registry.add(job)
        return job

    for name in ("start_plugin_job", "start_worker_job", "start_fea_job", "start_procedural_build"):
        monkeypatch.setattr(local_jobs, name, start)
    transport = LocalJobTransport(server.app.state.rest.storage)
    monkeypatch.setattr(transport, "_gate", AsyncMock())
    scope = Scope.user(ME)
    large = {"text": "x" * 1000}
    file = server.run_key
    row = {"model_row": {}}
    for request in (
        JobRequest("", "json", scope, "plugin_jobs", plugin_id="core", options={"model": [file], **large}),
        JobRequest(file, "clash_check", scope, "clash_check", conversion_options=large),
        JobRequest("models/a.ifc", "clash_check", scope, "clash_check", conversion_options={"with": file}),
        JobRequest(f"_derived/{file}.glb", "fea_meta", scope, "result_meta"),
        JobRequest(file, "procedural_build", scope, "procedural_build", inprocess_inputs=row),
    ):
        asyncio.run(transport.submit(request))
    lines = [{"job_id": job.job_id, "kind": "core", "threads": 1, "light": False} for job in made]
    monkeypatch.setattr(local_queue.queue, "snapshot", lambda: {"running": lines[:2], "queued": lines[2:]})

    def told() -> list[str]:
        view = server.get("/api/local/jobs").json()
        return [line["job_id"] for line in view["running"] + view["queued"]]

    for job in made:
        assert _refused(server.get(f"/api/convert/{job.job_id}"))
        assert _refused(server.post(f"{API}/my-jobs/{job.job_id}/cancel"))
        assert not job.cancel_event.is_set()
    assert told() == []
    _turn_on(server)
    assert told() == [job.job_id for job in made]
    for job in made:
        answer = server.get(f"/api/convert/{job.job_id}")
        assert answer.status_code == 200 and "run_keys" not in answer.json()
        assert sum(map(len, job.run_keys)) < 200
        assert server.post(f"{API}/my-jobs/{job.job_id}/cancel").json()["cancelled"] is True


@pytest.fixture
def queued(server):
    """``server`` with a job queue, in memory."""
    queue, rest = _MemQueue(), server.app.state.rest
    server.app.state.rest = dataclasses.replace(rest, queue=queue, jobs=QueueJobTransport(queue, {}, pool=None))
    server.queue = queue
    return server


def test_a_queued_job_and_a_browsers_claim_are_told_of_where_the_run_is_seen(queued):
    job = asyncio.run(
        queued.queue.enqueue(
            queued.run_key, "clash_check", scope_kind="user", scope_id=ME, run_on="browser", publish=False
        )
    )
    claim = f"{API}/browser-jobs/{job.job_id}"
    asked = [
        lambda: queued.get(f"/api/convert/{job.job_id}"),
        lambda: queued.post(f"{claim}/start"),
        lambda: queued.put(f"{claim}/outputs/result.json", content=b"{}"),
        lambda: queued.post(f"{claim}/complete", json={"status": "error", "error": "x"}),
        lambda: queued.post(f"{claim}/to-worker"),
    ]
    for ask in asked:
        assert _refused(ask())
    assert job.status == "queued" and queued.queue.published == []
    _turn_on(queued)
    assert queued.get(f"/api/convert/{job.job_id}").status_code == 200
    assert queued.post(f"{claim}/start").status_code == 200


def test_a_conversion_asked_for_again_is_refused_when_it_was_switched_off_since(queued):
    _turn_on(queued)
    key = f"_simulations/{queued.run_id}/model.ifc"
    (queued.store_root / SCOPE / key).write_bytes(b"ISO-10303-21;")
    body = {"source_key": key, "target_format": "glb"}
    first = queued.post(f"{API}/convert", json=body)
    assert first.status_code == 202, first.text
    queued.switches.rows.clear()
    jobs = dict(queued.queue.jobs)
    assert _refused(queued.post(f"{API}/convert", json=body))
    assert _refused(queued.get(f"/api/convert/{first.json()['job_id']}"))
    assert queued.queue.jobs == jobs


def test_an_analysis_object_hands_out_no_runs_file(server):
    mesh = f"_simulations/{server.run_id}/mesh.med"
    (server.store_root / SCOPE / mesh).write_bytes(b"mesh")
    _turn_on(server)
    obj = {"key": "fea/one.adafea", "name": "one", "mesh_key": mesh, "setup": {}}
    saved = server.post(f"{API}/fea/objects", json=obj)
    assert saved.status_code == 200, saved.text
    key = saved.json()["key"]
    assert server.get(f"{API}/fea/objects/download/{key}").status_code == 200
    server.switches.rows.clear()
    before = _files(server)
    assert _refused(server.get(f"{API}/fea/objects/download/{key}"))
    # The mesh is the stored object's: the request does not name it.
    assert _refused(server.post(f"{API}/fea/objects", json={"key": key, "name": "two", "setup": {}}))
    assert _refused(server.post(f"{API}/fea/objects/export", json={"key": key, "format": "calculix"}))
    assert _files(server) == before


def _contacts(target: dict) -> dict:
    return {
        "schema": "ada.clash/contacts@1",
        "run_id": "r1",
        "created_at": "2026-01-01T00:00:00Z",
        "engine": "wasm",
        "checker": "convex-contact",
        "target": target,
        "geometry": {"key": "_derived/x/model.glb", "sha256": "ab" * 32, "up_axis": "z"},
        "options": {"security_margin": 0.01, "min_contact_area": 1e-6, "line_contact_thickness": 1e-3},
        "members": [],
        "contacts": [],
        "provenance": {},
    }


def test_stored_contacts_of_a_runs_file_are_read_where_the_run_is_seen(server):
    _turn_on(server)
    keys = {}
    for name in (server.run_key, "models/a.ifc"):
        doc = _contacts({"kind": "file", "source_key": name})
        r = server.post(f"{API}/clash-contacts/runs", json={"run": doc, "annotate": False})
        assert r.status_code == 200, r.text
        keys[name] = r.json()["run_key"]
    key = keys[server.run_key]
    assert server.get(f"{API}/clash-contacts/run", params={"key": key}).status_code == 200
    assert len(server.get(f"{API}/clash-contacts/recent").json()["runs"]) == 2
    server.switches.rows.clear()
    assert _refused(server.get(f"{API}/clash-contacts/run", params={"key": key}))
    assert _refused(server.get(f"{API}/clash-contacts/joints", params={"key": key}))
    assert _refused(server.post(f"{API}/clash-contacts/annotate", json={"run_key": key}))
    assert [r["key"] for r in server.get(f"{API}/clash-contacts/recent").json()["runs"]] == [keys["models/a.ifc"]]
    assert server.get(f"{API}/clash-contacts/latest").json()["run"]["key"] == keys["models/a.ifc"]


def test_a_detail_model_made_from_a_runs_file_is_read_where_the_run_is_seen(server):
    of_run, other = clash_details.new_detail_id(), clash_details.new_detail_id()
    for detail_id, name in ((of_run, server.run_key), (other, "models/a.ifc")):
        paths = clash_details.DetailPaths(detail_id)
        source = {"kind": "result", "source_key": name, "target": {"kind": "file", "source_key": name}, "label": "x"}
        record = clash_details.make_record(
            paths, spec="s", capability=None, source=source, joint_ids=[], options={}, job_id=None
        )
        path = server.store_root / SCOPE / paths.record
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps({**record, "status": "done"}))
    url = f"{API}/clash-detail/models"
    assert [m["detail_id"] for m in server.get(url).json()["models"]] == [other]
    assert _refused(server.get(f"{url}/{of_run}"))
    before = _files(server)
    assert _refused(server.delete(f"{url}/{of_run}"))
    assert _files(server) == before
    _turn_on(server)
    assert len(server.get(url).json()["models"]) == 2
    assert "plugin_access_off" not in server.get(f"{url}/{of_run}").text
    assert server.delete(f"{url}/{of_run}").status_code == 200


def test_a_detail_model_with_a_damaged_record_is_deleted_by_an_administrator_only(server, member):
    detail_id = clash_details.new_detail_id()
    path = server.store_root / SCOPE / clash_details.DetailPaths(detail_id).record
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{")
    url = f"{API}/clash-detail/models/{detail_id}"
    administrator = dict(server.app.dependency_overrides)
    member()
    assert server.delete(url).status_code == 403 and path.exists()
    server.app.dependency_overrides = administrator
    assert server.delete(url).status_code == 200 and not path.exists()


def test_a_batch_is_deleted_where_its_runs_are_seen(server):
    _turn_on(server)
    added = server.post(f"{API}/simulations/batches/b1/runs", json={"run_ids": [server.run_id]})
    assert added.status_code == 200, added.text
    server.switches.rows.clear()
    before = _files(server)
    for query in ("?runs=true", "?runs=true&dry=true", ""):
        assert _refused(server.delete(f"{API}/simulations/batches/b1{query}")), query
    assert _files(server) == before
    _turn_on(server)
    assert server.delete(f"{API}/simulations/batches/b1").status_code == 200


def test_a_run_named_by_its_id_is_changed_where_it_is_seen(server):
    ids = {"run_ids": [server.run_id]}
    asked = [
        ("POST", f"simulations/{server.run_id}/cancel", None),
        ("DELETE", f"simulations/{server.run_id}", None),
        ("POST", "simulations/delete", ids),
        ("POST", "simulations/delete", {**ids, "dry": True}),
        ("POST", "simulations/batches/b1/runs", ids),
        ("DELETE", "simulations/batches/b1/runs", ids),
    ]
    before = _files(server)
    for method, path, body in asked:
        assert _refused(server.request(method, f"{API}/{path}", json=body)), (method, path)
    assert _files(server) == before
    _turn_on(server)
    assert server.request("DELETE", f"{API}/simulations/{server.run_id}").status_code == 200


# --- what stays as it was ------------------------------------------------------------------------


def _counted(server, monkeypatch) -> dict:
    """Counts the questions for a plugin's switches and the reads of a run's record."""
    counts = {"switches": 0, "records": 0}
    load, read = pa.RunAccess.load, simulation_runs.read_run

    async def counted_load(*a, **kw):
        counts["switches"] += 1
        return await load(*a, **kw)

    async def counted_read(*a, **kw):
        counts["records"] += 1
        return await read(*a, **kw)

    monkeypatch.setattr(pa.RunAccess, "load", counted_load)
    monkeypatch.setattr(simulation_runs, "read_run", counted_read)
    return counts


def test_a_file_outside_the_runs_asks_nothing(server, monkeypatch):
    path = server.store_root / SCOPE / "models/a.ifc"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"ISO-10303-21;")
    counts = _counted(server, monkeypatch)
    assert server.get(f"{API}/blobs/models/a.ifc").status_code == 200
    assert server.post(f"{API}/download-url", json={"key": "models/a.ifc"}).status_code != 403
    assert server.get(f"{API}/convert/targets", params={"source_key": "models/a.ifc"}).status_code == 200
    server.get(f"{API}/fea/manifest", params={"key": "models/a.ifc"})
    assert counts == {"switches": 0, "records": 0}


def test_one_request_asks_about_a_run_once(server, monkeypatch):
    _turn_on(server)
    counts = _counted(server, monkeypatch)
    body = {"key": server.run_key, "also": [f"_derived/{server.run_key}.glb", server.run_key]}
    server.post(f"{API}/download-url", json=body)
    assert counts == {"switches": 1, "records": 1}


def test_who_may_see_the_run_is_answered_by_the_route_itself(server):
    _turn_on(server)
    # This server's database answers the switches alone: a route that needs more of it fails later.
    client = TestClient(server.app, raise_server_exceptions=False)
    for route in _routes(server.app):
        if not route.startswith("GET ") or "{scope}" not in route:
            continue
        for _, method, url, body in _probes(route, server.run_key):
            assert "plugin_access_off" not in client.request(method, url, json=body).text, route


def test_without_a_database_nothing_is_gated(server):
    server.app.state.db_pool = None
    assert server.get(f"{API}/blobs/{server.run_key}").status_code == 200
    assert server.get(f"{API}/convert/targets", params={"source_key": server.run_key}).status_code == 200


def test_an_administrators_storage_page_is_not_asked(server):
    r = server.get("/api/admin/scopes/user:me/files")
    assert r.status_code == 200 and server.run_id in r.text
    r = server.request("DELETE", f"/api/admin/scopes/user:me/blobs/{server.run_key}")
    assert r.status_code != 403, r.text


def test_the_gate_of_the_refusal_is_the_plugins(server):
    detail = server.post(f"{API}/convert", json={"source_key": server.run_key, "target_format": "glb"}).json()["detail"]
    assert detail["plugin"] == GATE and detail["scope"] == SCOPE and detail["code"] == pa.ACCESS_OFF_CODE
