"""Failures of the server (failures.py, failure_store.py): a route that raises and a 5xx answer are
counted in one row per fingerprint, in Postgres or in a file; nothing that says who met one, which
file it was or what the message said is stored or logged; recording never breaks an answer."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import tempfile
import types
from datetime import datetime, timedelta, timezone

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-failures-"))

import pytest  # noqa: E402
from fastapi import HTTPException, Request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest import failures as fl  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.failure_store import (  # noqa: E402
    FILE_ROWS_MAX,
    FileFailureStore,
    PgFailureStore,
)
from ada.comms.rest.routes import storage as storage_routes  # noqa: E402
from ada.comms.rest.routes.admin_failures import no_issue_reason  # noqa: E402
from ada.comms.rest.storage import Storage  # noqa: E402

from .test_worker_access import _settings  # noqa: E402

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
SECRETS = ("secret-file", "sub-of-someone", "someone@example.com", "token=abc", "the message", "in-the-body")
TEMPLATE = "/api/scopes/{scope}/blobs/{key:path}"
PATH = "/api/scopes/shared/blobs/dir/secret-file.ifc?token=abc"


def _user(sub: str) -> auth_module.User:
    return auth_module.User(
        sub=sub, email="someone@example.com", display_name="Some One", groups=frozenset(), is_admin=True
    )


@pytest.fixture
def app(tmp_path):
    app = create_app(_settings(tmp_path))
    app.state.sub = "sub-of-someone"

    async def current_user(request: Request):
        user = _user(app.state.sub)
        auth_module._set_current_user(request, user)
        return user

    app.dependency_overrides[auth_module.current_user] = current_user
    return app


def _no_writer(monkeypatch):
    """Nothing is written in the background: a test reads what waits, or writes it itself.

    With the writer running, it can hold what was counted while ``_stored`` finds nothing left to
    write and lists too early."""

    async def idle(_self, _store):
        await asyncio.Event().wait()

    monkeypatch.setattr(fl.FailureRecorder, "write_loop", idle)


@pytest.fixture
def client(app, monkeypatch):
    _no_writer(monkeypatch)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _break(app, monkeypatch, exc: Exception) -> None:
    async def broken(*_a, **_k):
        raise exc

    monkeypatch.setattr(storage_routes, "_read_scope", broken)


def _waiting(app) -> list[fl.Failure]:
    return list(app.state.failures._waiting.values())


def _stored(client) -> list[dict]:
    """What is stored, once everything counted so far is written."""
    app = client.app

    async def flush_and_list():
        await app.state.failures.flush(app.state.failure_store)
        return await app.state.failure_store.list()

    return client.portal.call(flush_and_list)


def test_a_route_that_raises_is_recorded_with_nothing_personal(app, client, monkeypatch, caplog):
    class HiddenName(LookupError):
        pass

    _break(app, monkeypatch, HiddenName("the message about secret-file.ifc of someone@example.com"))
    monkeypatch.setattr(fl.logger, "propagate", True)
    with caplog.at_level(logging.DEBUG):
        answer = client.get(PATH)
        assert answer.status_code == 500
        assert set(answer.json()) == {"detail", "error_id"}
        client.get(PATH.replace("secret-file", "other"))
        app.state.sub = "another-sub"
        client.get(PATH)
        rows = _stored(client)
    (row,) = rows
    assert (row["kind"], row["route"], row["method"], row["status"]) == ("route_error", TEMPLATE, "GET", 500)
    assert (row["count"], row["users"], row["post"]) == (3, 2, True)
    assert row["exc_type"] == "LookupError", "a type of code that isn't ours is told by its nearest public base"
    assert row["frames"] and all(re.fullmatch(r"ada(\.\w+)+:[\w<>]+", f) for f in row["frames"])
    assert set(row) == set(fl.Failure.__dataclass_fields__), "an allow-list of fields"

    ours = [r.getMessage() for r in caplog.records if "error id" in r.getMessage()]
    assert len(ours) == 3 and answer.json()["error_id"] in ours[0]
    for text in (json.dumps(rows), answer.text, *ours):
        for secret in (*SECRETS, "another-sub", "HiddenName"):
            assert secret not in text


def test_the_writer_loses_nothing(monkeypatch):
    """Not when the store is away, not while it is writing, and not when it is stopped."""
    monkeypatch.setattr(fl, "WRITE_EVERY_S", 0)
    rec, at = fl.FailureRecorder(), datetime.now(timezone.utc)

    class Store:
        def __init__(self):
            self.stored, self.calls = [], 0
            self.writing, self.go_on = asyncio.Event(), asyncio.Event()

        async def add(self, batch):
            self.calls += 1
            if self.calls == 1:
                raise ConnectionError
            self.writing.set()
            await self.go_on.wait()
            self.stored += batch
            self.writing.clear()
            self.go_on.clear()

    async def run():
        store = Store()
        writer = asyncio.create_task(rec.write_loop(store))
        rec.note(_f("a", at))
        await store.writing.wait()
        assert store.calls == 2, "tried again after the store was away"
        rec.note(_f("b", at))
        store.go_on.set()
        while store.calls < 3:
            await asyncio.sleep(0)
        assert [f.fp for f in store.stored] == ["a"]
        writer.cancel()
        with pytest.raises(asyncio.CancelledError):
            await writer
        assert [(f.fp, f.count) for f in rec.take()] == [("b", 1)], "for the last write when the server stops"

    asyncio.run(asyncio.wait_for(run(), 30))


def test_the_ids_of_users_are_kept_for_the_day_only(app):
    rec = fl.FailureRecorder()
    for user in ("a", "b", "a", None):
        rec.note(fl.Failure("f" * 16, fl.ROUTE_ERROR), user)
    (f,) = rec.take()
    assert (f.count, f.users) == (4, 2)
    assert not any(user in repr(f.__dict__.values()) for user in ("'a'", "'b'"))
    rec._users_day -= timedelta(days=1)
    rec.forget_old_users()
    assert rec._users == {}


@pytest.mark.parametrize(
    ("status", "headers", "recorded", "post"),
    [
        (404, None, False, None),
        (500, None, True, True),
        (502, None, True, True),
        (501, None, True, False),
        (503, None, True, False),
        (503, {"Retry-After": "5"}, False, None),
    ],
)
def test_a_5xx_raised_on_purpose_is_recorded(app, client, monkeypatch, status, headers, recorded, post):
    _break(app, monkeypatch, HTTPException(status, detail="the message: secret-file", headers=headers))
    answer = client.get(PATH)
    assert answer.status_code == status and answer.json() == {"detail": "the message: secret-file"}
    waiting = _waiting(app)
    assert len(waiting) == recorded
    if recorded:
        assert (waiting[0].status, waiting[0].post, waiting[0].route) == (status, post, TEMPLATE)
        assert "message" not in repr(waiting)


def test_a_5xx_is_told_by_what_it_was_raised_from(app, client, monkeypatch):
    exc = HTTPException(502, detail="x")
    exc.__cause__ = TimeoutError("the message")
    _break(app, monkeypatch, exc)
    client.get(PATH)
    assert _waiting(app)[0].exc_type == "TimeoutError"


def test_probes_that_say_not_ready_are_not_recorded(app, client):
    scope = {"type": "http", "method": "GET", "path": "/readyz"}
    client.portal.call(_record, app, scope)
    assert _waiting(app) == []
    client.portal.call(_record, app, {**scope, "path": "/x"})
    assert len(_waiting(app)) == 1


async def _record(app, scope) -> None:
    watch = fl.FailureWatch(None, recorder=app.state.failures, in_flight=app.state.in_flight)
    await watch._record(scope, None, 503, True, None)


def test_the_code_of_a_plugin_is_never_named(app, client, monkeypatch):
    @app.get("/api/hidden-product/{thing}")
    async def hidden_function(thing: str):
        raise RuntimeError("the message")

    app.router.routes.insert(0, app.router.routes.pop())
    client.get("/api/hidden-product/x")
    # A plugin's function called by a route of ours.
    module = types.ModuleType("hidden_product.sub")
    exec("def hidden_function(*a, **k):\n    raise type('HiddenError', (OSError,), {})('the message')", module.__dict__)

    async def through_plugin(*_a, **_k):
        module.hidden_function()

    app.state.failures.plugins = frozenset({"hidden_product"})
    monkeypatch.setattr(storage_routes, "_read_scope", through_plugin)
    client.get(PATH)
    first, second = _waiting(app)
    assert (first.route, first.frames) == ("plugin route", [])
    assert second.route == TEMPLATE and second.frames[-1] == "plugin" and second.exc_type == "OSError"
    assert "hidden" not in repr((first, second)).lower()


def _asgi(app, received: list, fail: Exception | None = None):
    """Run one request through the watch alone, with a scripted ``receive``."""
    recorder, in_flight = fl.FailureRecorder(), fl.InFlight()

    async def inner(scope, receive, send):
        if fail is not None:
            raise fail
        await send({"type": "http.response.start", "status": 500, "headers": []})

    async def receive():
        if received:
            return received.pop(0)
        await asyncio.Event().wait()

    async def send(_message):
        pass

    async def run():
        watch = fl.FailureWatch(inner, recorder=recorder, in_flight=in_flight)
        scope = {"type": "http", "method": "GET", "path": "/x", "headers": []}
        try:
            await watch(scope, receive, send)
        except RuntimeError:
            pass

    asyncio.run(run())
    assert in_flight.templates() == {}
    return recorder.take()


@pytest.mark.parametrize("fail", [RuntimeError("x"), None])
def test_a_request_the_caller_cancelled_is_not_recorded(fail):
    assert _asgi(None, [{"type": "http.disconnect"}], fail) == []
    assert len(_asgi(None, [], fail)) == 1


def test_a_full_queue_counts_what_it_drops():
    rec = fl.FailureRecorder()
    for i in range(fl.QUEUE_MAX + 3):
        rec.note(fl.Failure(f"{i:016x}", fl.ROUTE_ERROR))
    rec.note(fl.Failure(f"{0:016x}", fl.ROUTE_ERROR))
    batch = rec.take()
    assert len(batch) == fl.QUEUE_MAX + 1
    assert batch[0].count == 2
    assert (batch[-1].kind, batch[-1].count, batch[-1].post) == (fl.OVER_CAP, 3, False)
    rec.give_back(batch)
    assert rec.take()[-1].count == 3, "kept when the store was away"


def test_a_store_that_is_away_changes_no_answer(app, monkeypatch):
    calls = []

    async def away(batch):
        calls.append(len(batch))
        raise ConnectionError("away")

    _break(app, monkeypatch, KeyError("x"))
    with TestClient(app, raise_server_exceptions=False) as client:
        monkeypatch.setattr(app.state.failure_store, "add", away)
        assert client.get(PATH).status_code == 500
        client.portal.call(asyncio.sleep, 0.05)
        assert calls == [1]
        assert client.get(PATH).status_code == 500
        assert _waiting(app)[0].count == 2, "nothing was lost"


def _f(fp: str, at: datetime, **over) -> fl.Failure:
    return fl.Failure(fp, fl.ROUTE_ERROR, route=TEMPLATE, first_seen=at, last_seen=at, users=1, **over)


def _check_store(run, store):
    at = datetime(2030, 1, 1, tzinfo=timezone.utc)
    run(store.add([_f("a", at, rss_kb=5, in_flight={"GET /x": 1}), _f("b", at + timedelta(minutes=1))]))
    run(store.add([_f("a", at + timedelta(minutes=5), version="2")]))
    first, second = run(store.list())
    assert (first["fp"], second["fp"]) == ("a", "b")
    assert (first["count"], first["users"], first["version"], first["rss_kb"]) == (2, 2, "2", 5)
    assert first["in_flight"] == {"GET /x": 1}
    assert first["first_seen"].startswith("2030-01-01T00:00") and first["last_seen"].startswith("2030-01-01T00:05")
    return at


def test_without_a_database_a_capped_file_outside_every_scope(app, tmp_path):
    storage = Storage.from_settings(_settings(tmp_path))
    store = FileFailureStore(storage)
    at = _check_store(asyncio.run, store)
    asyncio.run(store.add([_f(f"n{i}", at + timedelta(hours=1, seconds=i)) for i in range(FILE_ROWS_MAX)]))
    rows = asyncio.run(store.list())
    assert len(rows) == FILE_ROWS_MAX and "a" not in {r["fp"] for r in rows}, "the oldest leave first"
    assert (tmp_path / "_server" / "failures.json").is_file()
    with TestClient(app) as client:
        assert "failures.json" not in client.get("/api/scopes/shared/files").text
        for key in ("_server/failures.json", "../_server/failures.json", "%2e%2e/_server/failures.json"):
            answer = client.get(f"/api/scopes/shared/blobs/{key}")
            assert answer.status_code >= 400 and "route_error" not in answer.text
    (tmp_path / "_server" / "failures.json").write_text("{broken")
    asyncio.run(store.add([_f("c", at)]))
    assert [r["fp"] for r in asyncio.run(store.list())] == ["c"]


@pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")
def test_the_same_in_postgres():
    loop = asyncio.new_event_loop()
    pool = loop.run_until_complete(db_module.init_pool(POSTGRES_URL))
    try:
        loop.run_until_complete(pool.execute("TRUNCATE failures"))
        _check_store(loop.run_until_complete, PgFailureStore(pool))
    finally:
        loop.run_until_complete(pool.close())
        loop.close()


def _stored_row(**over) -> dict:
    return {**{"post": True, "kind": fl.ROUTE_ERROR, "status": 500, "issue_number": None}, **over}


@pytest.mark.parametrize(
    ("row", "where", "reason"),
    [
        (_stored_row(issue_number=3), {}, None),
        (_stored_row(post=False, status=503), {}, "listed only: a 503"),
        (_stored_row(post=False, kind=fl.SERVER_RESTARTED), {}, "listed only: stopped by SIGTERM"),
        (_stored_row(post=False, kind=fl.OVER_CAP), {}, "listed only: more different"),
        (_stored_row(), {"database": False}, "no database"),
        (_stored_row(), {"tracker": False}, "no tracker"),
        (_stored_row(issue_bot_status=None), {"limit_reached": True}, "waits: 10 new issues"),
        (_stored_row(issue_bot_status=None), {}, "about to be posted"),
        (_stored_row(issue_bot_status="failed", issue_bot_last_error="x", issue_bot_next_at="t"), {}, "to be tried"),
        (_stored_row(issue_bot_status="failed", issue_bot_last_error="x", issue_bot_next_at=None), {}, "not posted: x"),
    ],
)
def test_a_failure_without_an_issue_says_why(row, where, reason):
    said = no_issue_reason(row, **{**{"database": True, "tracker": True, "limit_reached": False}, **where})
    assert (said is None) if reason is None else said.startswith(reason)


def test_the_admin_list_without_a_database_is_for_admins_only(app, client, monkeypatch):
    _break(app, monkeypatch, KeyError("the message"))
    client.get(PATH)
    _stored(client)
    answer = client.get("/api/admin/failures").json()
    (row,) = answer["failures"]
    assert (row["route"], row["count"], row["users"], row["no_issue"]) == (TEMPLATE, 1, 1, "no database, so no tracker")
    assert answer["audit_unposted"] == {"old": 0, "given_up": 0}
    assert "post" not in row and not any(s in json.dumps(answer) for s in SECRETS)
    member = auth_module.User(sub="m", email="", display_name="", groups=frozenset(), is_admin=False)
    app.dependency_overrides[auth_module.current_user] = lambda: member
    assert client.get("/api/admin/failures").status_code == 403


@pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")
def test_the_admin_list_with_a_database(tmp_path, monkeypatch):
    import dataclasses

    _no_writer(monkeypatch)

    app = create_app(dataclasses.replace(_settings(tmp_path), database_url=POSTGRES_URL))
    with TestClient(app) as client:
        client.portal.call(app.state.db_pool.execute, "TRUNCATE failures")
        app.state.failures.note(_f("a", datetime.now(timezone.utc)))
        _stored(client)
        (row,) = client.get("/api/admin/failures").json()["failures"]
    assert (row["fp"], row["no_issue"]) == ("a", "no tracker is set up")
