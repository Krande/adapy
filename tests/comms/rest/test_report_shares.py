"""Copies a reporter shares with the admins: who reads them, through which routes, and their end.

The rights and the end are the database's to say, so most of this needs ADA_TEST_POSTGRES_URL."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import os
import re
import uuid
from types import SimpleNamespace

import pytest
from fastapi.responses import StreamingResponse

from ada.comms.rest import db as dbm
from ada.comms.rest import report_share
from ada.comms.rest.app import create_app
from ada.comms.rest.presign import PresignOverridesUnavailable
from ada.comms.rest.routes import report_scope
from ada.comms.rest.scope import Scope, can_access
from ada.comms.rest.storage import SHARE_MARKER, ShareEnded, Storage

from .report_share_site import (
    INSTANCE,
    NAME,
    REPORT,
    S3_URL,
    STL,
    Jobs,
    needs_postgres,
    settings_for,
    user_of,
    with_jobs,
)

# ── The scope ────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "bad", ["", REPORT, f"{INSTANCE}/..", f"{INSTANCE}/{REPORT}/x", f"{INSTANCE}/{REPORT}\n", "a/b"]
)
def test_only_two_plain_ids_name_a_folder_of_copies(bad):
    assert Scope.report(INSTANCE, REPORT).prefix() == f"report_copies/{INSTANCE}/{REPORT}"
    with pytest.raises(ValueError):
        Scope(kind="report", id=bad)


@pytest.mark.parametrize("scope", [Scope.report(INSTANCE, REPORT), Scope.report_incoming(INSTANCE)])
def test_nothing_that_records_scopes_can_name_the_copies(scope):
    with pytest.raises(ValueError):
        scope.wire()
    with pytest.raises(ValueError):
        Scope.from_prefix(scope.prefix())


def test_a_job_on_a_copy_keeps_its_scope_in_the_worker():
    from ada.comms.rest.worker.state import _scope_of

    scope = Scope.report(INSTANCE, REPORT)
    assert _scope_of(SimpleNamespace(scope_kind=scope.kind, scope_id=scope.id)) == scope


@pytest.mark.parametrize(
    "ext, opens",
    [
        ("ifc", "viewer"),
        ("STEP", "viewer"),
        ("glb", "viewer"),
        ("inp", "glb"),
        ("sif", "glb"),
        ("rmed", "download"),
        ("abc", "download"),
    ],
)
def test_a_file_says_how_it_opens(ext, opens):
    assert report_share.how_it_opens(ext) == opens


def test_without_a_database_nobody_reads_a_copy(tmp_path, running_client):
    client = running_client(create_app(settings_for(tmp_path)))
    admin = user_of("a", admin=True)
    assert client.portal.call(can_access, admin, Scope.report(INSTANCE, REPORT), None) is False
    assert client.get(f"/api/scopes/{report_scope.wire(REPORT, REPORT)}/blobs/x").status_code == 404
    assert client.get(f"/api/feedback/{REPORT}/share").status_code == 503


# ── Who reads ────────────────────────────────────────────────────────────────────────────────────


@needs_postgres
def test_the_reporter_and_an_admin_read_a_copy_and_nobody_else(site):
    shared, unknown = site.share(), str(uuid.uuid4())
    for user in (("reporter", False), ("admin", True)):
        opened = site.as_(*user).open(shared)
        assert opened.status_code == 201, opened.text
        answer = opened.json()
        assert (answer["key"], answer["name"], answer["opens"]) == (shared["key"], NAME, "viewer")
        read = site.get(answer)
        assert (read.status_code, read.content) == (200, STL)
        assert read.headers["cache-control"] == "private, no-store"

    site.as_("other")
    file_id = shared["files"][0]["id"]
    for method, path, body in (
        ("GET", "/api/feedback/{}/share", None),
        ("DELETE", "/api/feedback/{}/share", None),
        ("POST", f"/api/feedback/{{}}/share/files/{file_id}/open", {"kind": "view"}),
    ):
        told = [site.client.request(method, path.format(r), json=body) for r in (shared["id"], unknown)]
        assert told[0].status_code == 404
        assert told[0].json() == told[1].json(), "another user can't tell a shared report from none"
    assert site.client.get(f"/api/admin/issue-reports/{shared['id']}/share").status_code == 403
    assert site.as_("reporter").client.get(f"/api/feedback/{shared['id']}/share").json()["shared"] is True


@needs_postgres
def test_an_opening_is_its_users_own_and_needs_the_right_now(site):
    shared = site.share()
    opened = site.as_("admin", True).open(shared).json()
    unknown = {**opened, "scope": report_scope.wire(shared["id"], str(uuid.uuid4()))}
    for user in (("admin-2", True), ("reporter", False), ("other", False), ("admin", False)):
        site.as_(*user)
        got = site.get(opened)
        assert got.status_code == 404, user
        assert got.json() == site.get(unknown).json()
    assert site.as_("admin", True).get(opened).status_code == 200


@needs_postgres
def test_an_opening_ends_after_its_time(site):
    shared = site.share()
    opened = site.open(shared).json()
    site.sql("UPDATE report_share_opens SET expires_at = NOW() - INTERVAL '1 second'")
    assert site.get(opened).status_code == 410
    assert site.get(site.open(shared).json()).status_code == 200


@needs_postgres
def test_an_opening_reads_its_own_file_only(site):
    shared = site.share((NAME, STL), ("second.stl", b"second"))
    first, second = (site.open(shared, i).json() for i in (0, 1))
    for key in (
        second["key"],
        SHARE_MARKER,
        f"_derived/{second['key']}.glb",
        f"_derived/{first['key']}",
        f"_derived/{first['key']}./../../{second['key']}",
        f"_derived/{first['key']}.%2E%2E%2F..%2F{second['key']}",
        f"..%2F{shared['id']}%2F{second['key']}",
        first["key"] + "x",
        NAME,
    ):
        assert site.get(first, key).status_code == 404, key
    assert site.get(second).content == b"second"


@needs_postgres
def test_the_original_stays_closed_to_an_admin_outside_the_project(site):
    project = str(uuid.uuid4())
    site.sql("INSERT INTO projects (id, slug, name) VALUES ($1::uuid, $2, 'p')", project, project)
    site.run(site.ctx.storage.put_bytes, Scope.project(project), NAME, STL)
    shared = site.share()
    opened = site.as_("admin", True).open(shared).json()
    assert site.get(opened).status_code == 200
    assert site.client.get(f"/api/scopes/project:{project}/blobs/{NAME}").status_code == 403


@needs_postgres
def test_another_databases_copies_are_closed(site):
    shared, admin = site.share(), user_of("admin", True)
    assert site.run(can_access, admin, shared["scope"], site.pool) is True
    assert site.run(can_access, admin, Scope.report(INSTANCE, shared["id"]), site.pool) is False
    incoming = Scope.report_incoming(site.run(dbm.report_share_instance, site.pool))
    assert site.run(can_access, admin, incoming, site.pool) is False


#: The routes that take an opening. A new one is a decision, made here too.
ROUTES_WITH_COPIES = {
    ("GET", "/api/scopes/{scope}/blobs/{key:path}"),
    ("GET", "/api/scopes/{scope}/derived"),
    ("POST", "/api/scopes/{scope}/convert"),
    ("POST", "/api/scopes/{scope}/download-url"),
}


def _api_routes(app):
    """Every (method, path) of the app, whatever it is mounted under."""

    def walk(routes, prefix=""):
        for route in routes:
            path = prefix + getattr(route, "path", "")
            if getattr(route, "methods", None):
                yield from ((m, path) for m in sorted(route.methods - {"HEAD", "OPTIONS"}))
            elif getattr(route, "routes", None):
                yield from walk(route.routes, path)

    return set(walk(app.routes))


@needs_postgres
def test_no_other_route_takes_the_scope_of_an_opening(site):
    shared = site.share()
    opened = site.as_("admin", True).open(shared).json()
    before = site.stored(shared["scope"])
    routes = {(m, p) for m, p in _api_routes(site.app) if "{scope}" in p}
    assert ROUTES_WITH_COPIES < routes and len(routes) > 20
    body = {"key": opened["key"], "source_key": opened["key"], "keys": [opened["key"]], "scope": opened["scope"]}
    for method, path in sorted(routes - ROUTES_WITH_COPIES):
        url = path.replace("{scope}", opened["scope"])
        url = re.sub(r"\{[^}]*key[^}]*\}", opened["key"], url)
        url = re.sub(r"\{[^}]*\}", "1", url)
        got = site.client.request(method, url, json=body, params={"key": opened["key"], "source_key": opened["key"]})
        assert 400 <= got.status_code < 500, f"{method} {path}: {got.status_code} {got.text[:200]}"
        assert opened["key"] not in got.text.replace(url, ""), f"{method} {path}: {got.text[:200]}"
    for path in ("/api/files", "/api/scopes/shared/files"):
        got = site.client.get(path, headers={"X-Scope": opened["scope"]})
        assert shared["files"][0]["id"] not in got.text
    assert site.client.put(f"/api/scopes/{opened['scope']}/blobs/{opened['key']}", content=b"x").status_code == 403
    assert site.stored(shared["scope"]) == before


# ── What a copy leaves behind elsewhere ──────────────────────────────────────────────────────────


@needs_postgres
def test_a_copy_converts_and_shows_in_no_log(site, inline_local_jobs):
    import time

    before = site.sql("SELECT COUNT(*) AS n FROM audit_log")
    shared = site.share()
    opened = site.as_("admin", True).open(shared).json()
    base = f"/api/scopes/{opened['scope']}"
    assert site.client.get(f"{base}/derived", params={"source": opened["key"]}).json()["exists"] is False
    body = {"source_key": opened["key"], "target_format": "glb"}
    started = site.client.post(f"{base}/convert", json=body)
    assert started.status_code == 202, started.text
    job = started.json()["job_id"]
    for _ in range(300):
        state = site.client.get(f"/api/convert/{job}").json()
        if state["status"] not in ("queued", "running"):
            break
        time.sleep(0.1)
    assert state["status"] == "done", state
    assert site.as_("other").client.get(f"/api/convert/{job}").status_code == 403
    site.as_("admin", True)
    glb = site.get(opened, f"_derived/{opened['key']}.glb")
    assert (glb.status_code, glb.content[:4]) == (200, b"glTF")
    assert site.client.post(f"{base}/convert", json=body).json()["cached"] is True
    assert site.sql("SELECT COUNT(*) AS n FROM audit_log") == before
    assert site.sql("SELECT job_ids FROM report_shares WHERE report_id = $1::uuid", shared["id"]) == [
        {"job_ids": [job]}
    ]

    assert site.end(shared).json()["deleted"] is True
    assert site.stored(shared["scope"]) == []
    assert site.get(opened, f"_derived/{opened['key']}.glb").status_code == 410
    assert site.client.get(f"/api/convert/{job}").status_code == 403


def _outcome(site, opened) -> dict:
    """Convert an opened copy and wait for the end of the job."""
    import time

    body = {"source_key": opened["key"], "target_format": "glb"}
    job = site.client.post(f"/api/scopes/{opened['scope']}/convert", json=body).json()["job_id"]
    for _ in range(300):
        state = site.client.get(f"/api/convert/{job}").json()
        if state["status"] not in ("queued", "running"):
            return state
        time.sleep(0.1)
    raise AssertionError(state)


@needs_postgres
def test_a_job_keeps_a_copy_in_folders_that_the_next_start_can_tell(site, inline_local_jobs, monkeypatch):
    import tempfile
    import time

    from ada.comms.rest import private_tmp

    real, made = tempfile.mkdtemp, []

    def mkdtemp(suffix=None, prefix=None, dir=None):
        made.append(real(suffix, prefix, dir))
        return made[-1]

    monkeypatch.setattr(tempfile, "mkdtemp", mkdtemp)
    assert _outcome(site, site.open(site.share()).json())["status"] == "done"
    assert len(made) >= 2 and all(f"/{private_tmp.PREFIX}" in name for name in made), made
    # The job reads done a moment before its last folder is removed.
    deadline = time.monotonic() + 10
    while (left := [name for name in made if os.path.exists(name)]) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert left == []


@needs_postgres
def test_a_job_that_finds_the_sharing_ended_is_dropped(site, inline_local_jobs):
    shared = site.share()
    opened = site.open(shared).json()
    site.run(site.ctx.storage.delete_many, shared["scope"], [SHARE_MARKER])  # all a worker without a database sees
    assert _outcome(site, opened)["status"] == "cancelled"
    assert site.stored(shared["scope"]) == [shared["key"]]


@needs_postgres
@pytest.mark.parametrize(
    "extra, status", [({"target_format": "ifc"}, 415), ({"reconvert": True}, 400), ({"step": 1, "field": "U"}, 400)]
)
def test_a_copy_has_one_conversion(site, extra, status):
    jobs = with_jobs(site, Jobs())
    opened = site.open(site.share()).json()
    url = f"/api/scopes/{opened['scope']}/convert"
    body = {"source_key": opened["key"], "conversion_options": {"skip_shapefix": True}}
    assert site.client.post(url, json={**body, **extra}).status_code == status
    assert jobs.requests == []
    look = f"/api/scopes/{opened['scope']}/derived?source={opened['key']}"
    assert site.client.get(look).json()["exists"] is False
    assert site.client.get(look + "&target=fea_artefacts").status_code == 415
    assert site.client.post(url, json=body).status_code == 202
    assert jobs.requests[0].conversion_options is None


@needs_postgres
def test_no_url_is_given_for_a_copy(site, monkeypatch):
    shared = site.share()
    opened = site.open(shared).json()
    site.run(site.ctx.storage.put_bytes, Scope.shared(), "a.stl", STL)
    monkeypatch.setattr(Storage, "supports_presigned_uploads", property(lambda _self: False))
    without = site.client.post("/api/scopes/shared/download-url", json={"key": "a.stl"})
    monkeypatch.setattr(Storage, "supports_presigned_uploads", property(lambda _self: True))
    monkeypatch.setattr(Storage, "can_sign_requests", property(lambda _self: True))
    url = f"/api/scopes/{opened['scope']}/download-url"
    got = site.client.post(url, json={"key": opened["key"]})
    assert (got.status_code, got.json()) == (without.status_code, without.json()) == (503, without.json())
    assert site.as_("other").client.post(url, json={"key": opened["key"]}).status_code == 404

    storage = site.ctx.storage
    for call in (storage.presigned_get_url, storage.presigned_put_url):
        with pytest.raises(NotImplementedError, match="shared copies"):
            site.run(call, shared["scope"], shared["key"])
    with pytest.raises(PresignOverridesUnavailable, match="shared copies"):
        site.run(storage.sign_request, shared["scope"], shared["key"], "PUT", {})
    with pytest.raises(PermissionError):
        site.run(storage.copy, shared["scope"], shared["key"], Scope.shared(), "out.stl")


# ── Openings on record ───────────────────────────────────────────────────────────────────────────


@needs_postgres
def test_each_opening_counts_once_and_only_an_admin_sees_who(site):
    shared = site.share()
    site.as_("reporter").open(shared)
    opened = site.as_("admin", True).open(shared, kind="download").json()
    for start in (0, 4, 8):
        part = site.get(opened, headers={"Range": f"bytes={start}-{start + 3}"})
        assert (part.status_code, part.content) == (206, STL[start : start + 4])
        assert (part.headers["content-length"], part.headers["cache-control"]) == ("4", "private, no-store")
    seen = site.client.get(f"/api/admin/issue-reports/{shared['id']}/share").json()["openings"]
    assert [(o["user_sub"], o["kind"], o["file"]) for o in seen] == [
        ("admin", "download", shared["files"][0]["id"]),
        ("reporter", "view", shared["files"][0]["id"]),
    ]
    told = site.as_("reporter").client.get(f"/api/feedback/{shared['id']}/share")
    assert told.json()["opened"] == {"count": 1, "last_at": seen[0]["at"]}
    assert "admin" not in told.text


@needs_postgres
def test_an_admins_opening_of_their_own_report_is_on_record(site):
    shared = site.share(reporter="admin")
    site.as_("admin", True).open(shared)
    answer = site.client.get(f"/api/admin/issue-reports/{shared['id']}/share").json()
    assert [o["user_sub"] for o in answer["openings"]] == ["admin"]
    assert answer["opened"]["count"] == 0


@needs_postgres
def test_an_opening_names_what_it_is_for_and_a_file_that_is_there(site):
    late = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=2)
    shared = site.share(uploads=[("k", late)])
    assert site.open(shared, kind="look").status_code == 422
    assert site.open(shared, index=1).status_code == 409
    assert site.sql("SELECT * FROM report_share_opens WHERE report_id = $1::uuid", shared["id"]) == []


# ── The end ──────────────────────────────────────────────────────────────────────────────────────


@needs_postgres
@pytest.mark.parametrize("who, by", [(("reporter", False), "reporter"), (("admin", True), "admin")])
def test_a_withdrawal_deletes_the_copy_and_refuses_every_read(site, who, by):
    shared, kept = site.share(), site.share()
    site.run(site.ctx.storage.put_bytes, Scope.shared(), NAME, STL)
    opened = site.as_("admin", True).open(shared).json()
    site.run(site.ctx.storage.put_bytes, shared["scope"], f"_derived/{shared['key']}.glb", b"glTF")

    answer = site.as_(*who).end(shared)
    assert answer.status_code == 200
    told = answer.json()
    assert (told["shared"], told["deleted"], told["end_reason"], told["ended_by"]) == (False, True, "withdrawn", by)
    assert site.stored(shared["scope"]) == []

    site.as_("admin", True)
    assert site.get(opened).status_code == 410
    assert site.open(shared).status_code == 410
    again = site.as_("reporter").end(shared).json()
    assert (again["ended_at"], again["ended_by"]) == (told["ended_at"], by), "the first end is the one that stays"
    assert again["files"][0]["name"] == NAME and again["files"][0]["opens"] is None
    assert site.run(dbm.get_issue_report, site.pool, shared["id"])["summary"] == "s"
    assert site.run(site.ctx.storage.get_bytes, Scope.shared(), NAME) == STL
    assert site.stored(kept["scope"]) == sorted([SHARE_MARKER, kept["key"]])


@needs_postgres
def test_a_withdrawal_breaks_off_a_download_under_way(site, monkeypatch):
    monkeypatch.setattr(report_scope, "RECHECK_S", 0.0)
    shared = site.share()
    opened = site.open(shared).json()
    open_id = opened["scope"].rsplit(".", 1)[1]
    got: list[bytes] = []

    async def read():
        async def chunks():
            yield b"one"
            assert await report_share.end_share(
                site.ctx.storage, site.ctx.jobs, site.pool, shared["id"], by="reporter", reason="withdrawn"
            )
            yield b"two"

        request = SimpleNamespace(
            app=site.app, state=SimpleNamespace(report_opening=(site.user, shared["id"], open_id))
        )
        response = report_scope.watched(StreamingResponse(chunks()), request, shared["scope"])
        async for chunk in response.body_iterator:
            got.append(chunk)

    with pytest.raises(ShareEnded):
        site.run(read)
    assert got == [b"one"]


@needs_postgres
@pytest.mark.parametrize("ranged", [False, True])
def test_a_withdrawal_breaks_off_a_file_that_storage_gives_in_one_chunk(site, monkeypatch, ranged):
    data = os.urandom(3 << 20)
    shared = site.share((NAME, data))
    opened = site.open(shared).json()
    path = f"/api/scopes/{opened['scope']}/blobs/{opened['key']}" + (f"?range_start=0&range_end={len(data)}" * ranged)
    now = [1000.0]
    monkeypatch.setattr(report_scope, "time", SimpleNamespace(monotonic=lambda: now[0]))

    async def chunks():
        return [len(c) async for c in (await site.ctx.storage.open_stream(shared["scope"], opened["key"])).stream]

    assert S3_URL or max(site.run(chunks)) == len(data)
    whole = site.send("GET", path)
    assert (whole.status, whole.ended, b"".join(whole.pieces)) == (206 if ranged else 200, True, data)
    assert max(map(len, whole.pieces)) <= 256 << 10

    async def slow():
        """Takes a piece, and the sharing ends before it asks for the next."""
        if len(got_so_far) == 0:
            await report_share.end_share(
                site.ctx.storage, site.ctx.jobs, site.pool, shared["id"], by="reporter", reason="withdrawn"
            )
        got_so_far.append(1)
        now[0] += 6

    got_so_far: list[int] = []
    got = site.send("GET", path, on_piece=slow)
    assert len(got.pieces) == 1 and not got.ended and isinstance(got.error, ShareEnded)


@needs_postgres
def test_a_download_that_storage_breaks_off_is_no_whole_answer(site, monkeypatch):
    """In any scope, and over a real connection: a client is told that bytes are missing."""
    import socket
    import threading

    import httpx
    import uvicorn

    site.run(site.ctx.storage.put_bytes, Scope.shared(), "a.stl", STL)
    real = Storage.open_stream

    async def cut(self, scope, key):
        result = await real(self, scope, key)

        async def chunks():
            async for chunk in result.stream:
                yield bytes(chunk)[:20]
                raise OSError("disk")

        return dataclasses.replace(result, stream=chunks())

    monkeypatch.setattr(Storage, "open_stream", cut)
    got = site.send("GET", "/api/scopes/shared/blobs/a.stl")
    assert (got.status, got.pieces, got.ended) == (200, [STL[:20]], False)

    async def app(scope, receive, send):
        # The site's database answers on the site's own loop.
        call = asyncio.run_coroutine_threadsafe(bridged(scope, asyncio.get_running_loop(), receive, send), loop)
        await asyncio.wrap_future(call)

    async def bridged(scope, there, receive, send):
        def over(fn):
            return lambda *a: asyncio.wrap_future(asyncio.run_coroutine_threadsafe(fn(*a), there))

        await site.app(scope, over(receive), over(send))

    async def running():
        return asyncio.get_running_loop()

    loop = site.run(running)
    with socket.create_server(("127.0.0.1", 0)) as sock:
        server = uvicorn.Server(uvicorn.Config(app, lifespan="off", log_level="critical"))
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]})
        thread.start()
        try:
            with pytest.raises(httpx.RemoteProtocolError):
                httpx.get(f"http://127.0.0.1:{sock.getsockname()[1]}/api/scopes/shared/blobs/a.stl", timeout=10)
        finally:
            server.should_exit = True
            thread.join(10)


@needs_postgres
@pytest.mark.parametrize("way", ["raises", "hangs"])
def test_a_download_is_broken_off_when_the_database_gives_no_answer(site, monkeypatch, way):
    monkeypatch.setattr(report_scope, "RECHECK_S", 0.0)
    monkeypatch.setattr(report_scope, "RECHECK_TIMEOUT_S", 0.2)
    shared = site.share()
    open_id = site.open(shared).json()["scope"].rsplit(".", 1)[1]
    got: list[bytes] = []

    async def away(*_args):
        if way == "hangs":
            await asyncio.sleep(3600)
        raise ConnectionError("database away")

    monkeypatch.setattr(dbm, "get_report_share_open", away)

    async def read():
        async def chunks():
            yield b"one"
            yield b"two"

        state = SimpleNamespace(report_opening=(site.user, shared["id"], open_id))
        request = SimpleNamespace(app=site.app, state=state)
        response = report_scope.watched(StreamingResponse(chunks()), request, shared["scope"])
        async for chunk in response.body_iterator:
            got.append(chunk)

    with pytest.raises(ShareEnded):
        site.run(read)
    assert got == []


@needs_postgres
def test_a_withdrawal_during_a_conversion_leaves_no_result(site):
    jobs = with_jobs(site, Jobs())
    shared = site.share()
    opened = site.open(shared).json()
    started = site.client.post(f"/api/scopes/{opened['scope']}/convert", json={"source_key": opened["key"]})
    assert started.status_code == 202
    assert site.end(shared).json()["deleted"] is True
    assert jobs.cancelled == ["job-1"]

    # The worker was past its last look at the cancel: it stores what it made with a Storage of its own.
    worker = Storage.from_spec(site.ctx.storage.process_spec())
    with pytest.raises(ShareEnded):
        site.run(worker.put_bytes, shared["scope"], f"_derived/{shared['key']}.glb", b"glTF")
    assert site.stored(shared["scope"]) == []


@needs_postgres
def test_a_conversion_queued_while_the_sharing_ends_is_cancelled(site):
    shared = site.share()

    async def end():
        await report_share.end_share(site.ctx.storage, jobs, site.pool, shared["id"], by="reporter", reason="withdrawn")

    jobs = Jobs(during=end)
    with_jobs(site, jobs)
    opened = site.open(shared).json()
    got = site.client.post(f"/api/scopes/{opened['scope']}/convert", json={"source_key": opened["key"]})
    assert (got.status_code, jobs.cancelled) == (410, ["job-1"])


@needs_postgres
@pytest.mark.parametrize("way", ["bytes", "gzip", "path", "path_gzip", "stream", "copy", "rename"])
def test_no_way_of_writing_brings_a_copy_back(site, tmp_path, way):
    shared = site.share()
    storage, scope, key = site.ctx.storage, shared["scope"], f"_derived/{shared['key']}.glb"
    source = tmp_path / "result.bin"
    source.write_bytes(b"x" * 100)

    async def write():
        async def chunks():
            yield b"x" * 100

        if way in ("bytes", "gzip"):
            await storage.put_bytes(scope, key, b"x", content_encoding="gzip" if way == "gzip" else None)
        elif way in ("path", "path_gzip"):
            await storage.put_path(scope, key, source, content_encoding="gzip" if way == "path_gzip" else None)
        elif way == "stream":
            await storage.put_stream(scope, key, chunks())
        elif way == "copy":
            await storage.put_bytes(Scope.shared(), "from.bin", b"x")
            await storage.copy(Scope.shared(), "from.bin", scope, key, overwrite=True)
        else:
            await storage.rename(scope, "before", key, overwrite=True)

    if way == "rename":
        site.run(storage.put_bytes, scope, "before", b"x")
    site.run(write)
    assert key in site.stored(scope)
    if way == "rename":
        site.run(storage.delete_many, scope, [SHARE_MARKER])  # the end, before it lists the folder
        site.run(storage._store.put_async, storage._full_key(scope, "before"), b"x")
    else:
        assert site.end(shared).json()["deleted"] is True
    with pytest.raises(ShareEnded):
        site.run(write)
    assert key not in site.stored(scope)


@needs_postgres
def test_a_folder_opened_while_the_sharing_ends_is_closed_again(site, monkeypatch):
    shared = site.share()
    real = Storage.put_bytes

    async def put(self, scope, key, data, **kwargs):
        await report_share.end_share(self, site.ctx.jobs, site.pool, shared["id"], by="reporter", reason="withdrawn")
        await real(self, scope, key, data, **kwargs)

    monkeypatch.setattr(Storage, "put_bytes", put)
    assert site.run(report_share.write_marker, site.ctx.storage, site.pool, shared["id"]) is False
    assert site.stored(shared["scope"]) == []


@needs_postgres
def test_what_an_upload_link_brings_after_the_end_is_deleted_when_the_link_is_over(site):
    storage = site.ctx.storage
    now = dt.datetime.now(dt.timezone.utc)
    deadline = now + dt.timedelta(hours=2)
    shared = site.share(uploads=[("random-key", deadline)])
    incoming = Scope.report_incoming(site.run(dbm.report_share_instance, site.pool))
    site.run(storage.put_bytes, incoming, "random-key", b"early")
    told = site.end(shared).json()
    assert told["deleted"] is True and site.stored(incoming) == []

    site.run(storage.put_bytes, incoming, "random-key", b"late")  # the link still worked
    share = site.run(dbm.get_report_share, site.pool, shared["id"])
    assert share["purge_next_at"] == deadline
    assert site.stored(shared["scope"]) == [], "what arrives there is no copy"
    after = deadline + dt.timedelta(seconds=1)
    assert site.run(report_share.purge, storage, site.ctx.jobs, site.pool, share, now=after) is True
    assert site.stored(incoming) == []
    done = site.run(dbm.get_report_share, site.pool, shared["id"])
    assert done["purge_next_at"] is None and done["purged_at"] == share["purged_at"]


@needs_postgres
def test_a_deletion_that_fails_refuses_reads_and_is_repeated(site, monkeypatch):
    shared = site.share()
    opened = site.open(shared).json()

    async def broken(_self, _scope, keys):
        return list(keys)

    with monkeypatch.context() as patched:
        patched.setattr(Storage, "delete_many", broken)
        told = site.end(shared).json()
    assert (told["shared"], told["deleted"]) == (False, False)
    assert shared["key"] in site.stored(shared["scope"])
    assert site.get(opened).status_code == 410
    row = site.run(dbm.get_report_share, site.pool, shared["id"])
    assert row["purge_next_at"] > row["ended_at"] and row["purge_error"] and NAME not in row["purge_error"]
    assert site.end(shared).json()["deleted"] is True
    assert site.stored(shared["scope"]) == []
