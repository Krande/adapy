"""A running server with shared copies, for the tests of what reporters share with the admins.

Needs ADA_TEST_POSTGRES_URL. Copies lie in a folder, or, with ADA_TEST_S3_URL (``http://host:port/bucket``, of a
store that takes any credentials), under a prefix of its own in that bucket."""

from __future__ import annotations

import asyncio
import dataclasses
import datetime as dt
import os
import uuid
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")

from fastapi import Request

from ada.comms.rest import auth as auth_module
from ada.comms.rest import db as dbm
from ada.comms.rest import report_share
from ada.comms.rest.app import create_app
from ada.comms.rest.config import (
    AuthConfig,
    LocalConfig,
    QueueConfig,
    S3Config,
    Settings,
)

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
S3_URL = os.environ.get("ADA_TEST_S3_URL", "").strip()
needs_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")

#: One triangle: the smallest file the server converts.
STL = b"""solid t
facet normal 0 0 1
outer loop
vertex 0 0 0
vertex 1 0 0
vertex 0 1 0
endloop
endfacet
endsolid t
"""
NAME = "private-name.stl"

INSTANCE, REPORT = "11111111-1111-4111-8111-111111111111", "22222222-2222-4222-8222-222222222222"


def s3_config() -> S3Config:
    endpoint, _, bucket = S3_URL.rpartition("/")
    return S3Config(
        bucket=bucket,
        endpoint=endpoint,
        endpoint_public=None,
        region="us-east-1",
        access_key_id="test",
        secret_access_key="test",
        prefix=f"t-{uuid.uuid4().hex}",
        virtual_hosted_style=False,
    )


def settings_for(tmp_path, db_url: str = "") -> Settings:
    return Settings(
        storage_kind="s3" if S3_URL else "local",
        s3=s3_config() if S3_URL else None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host="127.0.0.1",
        port=0,
        static_path="",
        queue=QueueConfig(url=None, stream="ada", subject="s", kv_bucket="k", durable="d"),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url=db_url,
    )


def user_of(sub: str, admin: bool = False) -> auth_module.User:
    return auth_module.User(sub=sub, email=None, display_name=sub, groups=frozenset(), is_admin=admin)


class Site:
    """A running server, the user who calls it, and a shared report to call it about."""

    def __init__(self, app, client):
        self.app, self.client, self.user = app, client, user_of("reporter")
        self.ctx = app.state.rest

    @property
    def pool(self):
        return self.app.state.db_pool

    def run(self, fn, *args, **kwargs):
        async def call():
            return await fn(*args, **kwargs)

        return self.client.portal.call(call)

    def sql(self, query, *args):
        return [dict(r) for r in self.run(self.pool.fetch, query, *args)]

    def as_(self, sub, admin=False) -> "Site":
        self.user = user_of(sub, admin)
        return self

    def report(self, reporter=None) -> str:
        """A report of the current user's (or ``reporter``'s), with nothing shared."""
        report_id, reporter = str(uuid.uuid4()), reporter or self.user.sub

        async def make():
            for sub in (reporter, "other", "admin", "admin-2"):
                await self.pool.execute("INSERT INTO users (sub) VALUES ($1) ON CONFLICT DO NOTHING", sub)
            await dbm.insert_issue_report(
                self.pool,
                report_id=report_id,
                user_sub=reporter,
                user_name=None,
                user_email=None,
                summary="s",
                what_happened="w",
                expected="e",
                steps="",
                trail=[],
                console_errors=[],
                env={},
                model=None,
                assets={},
            )

        self.run(make)
        return report_id

    def share(self, *files, reporter="reporter", uploads=()) -> dict:
        """A report with shared copies of ``files`` (``(name, bytes)``) and ``uploads`` still to come."""
        report_id = self.report(reporter)
        rows = []
        for i, (name, data) in enumerate(files or ((NAME, STL),)):
            ext = name.rsplit(".", 1)[-1]
            rows.append(dict(id=str(uuid.uuid4()), model_index=i, name=name, ext=ext, size=len(data)))
            rows[-1] |= {"source": "stored", "state": "shared", "data": data}
        for key, deadline in uploads:
            rows.append(dict(id=str(uuid.uuid4()), model_index=len(rows), name="u.stl", ext="stl"))
            rows[-1] |= {"source": "upload", "state": "uploading", "incoming_key": key, "deadline": deadline}

        async def make():
            ends = dt.datetime.now(dt.timezone.utc) + report_share.MAX_AGE
            await dbm.insert_report_share(self.pool, report_id, expires_at=ends, files=rows)
            assert await report_share.write_marker(self.ctx.storage, self.pool, report_id)
            scope = await report_share.scope_of(self.pool, report_id)
            for row in rows:
                if "data" in row:
                    await self.ctx.storage.put_bytes(scope, report_share.file_key(row), row["data"])
            return scope

        scope = self.run(make)
        return {"id": report_id, "scope": scope, "files": rows, "key": report_share.file_key(rows[0])}

    def open(self, shared, index=0, kind="view"):
        file_id = shared["files"][index]["id"]
        return self.client.post(f"/api/feedback/{shared['id']}/share/files/{file_id}/open", json={"kind": kind})

    def get(self, opened: dict, key=None, **kwargs):
        return self.client.get(f"/api/scopes/{opened['scope']}/blobs/{key or opened['key']}", **kwargs)

    def send(self, method, path, chunks=None, on_piece=None):
        """One request to the app itself, whose body comes from the async iterator ``chunks`` and whose answer
        is taken piece by piece: ``on_piece`` is awaited for each. ``status``, ``pieces``, and whether the
        answer ``ended`` as a whole one."""
        got = SimpleNamespace(status=None, pieces=[], ended=False)
        path, _, query = path.partition("?")

        async def call():
            async def receive():
                if chunks is not None:
                    async for chunk in chunks:
                        return {"type": "http.request", "body": chunk, "more_body": True}
                if not got.__dict__.setdefault("sent", False):
                    got.sent = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                await asyncio.Event().wait()

            async def send(message):
                if message["type"] == "http.response.start":
                    got.status = message["status"]
                elif message["type"] == "http.response.body":
                    if message.get("body"):
                        got.pieces.append(bytes(message["body"]))
                        if on_piece is not None:
                            await on_piece()
                    got.ended = not message.get("more_body", False)

            http = {"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "http"}
            http |= {"method": method, "path": path, "raw_path": path.encode(), "query_string": query.encode()}
            http |= {"headers": [], "client": ("127.0.0.1", 1), "server": ("testserver", 80), "root_path": ""}
            try:
                await self.app({**http, "app": self.app, "state": {}}, receive, send)
            except Exception as exc:  # noqa: BLE001 - a server closes the connection then
                got.error = exc

        self.run(call)
        return got

    def end(self, shared):
        return self.client.delete(f"/api/feedback/{shared['id']}/share")

    def stored(self, scope) -> list[str]:
        return sorted(e.key for e in self.run(self.ctx.storage.list, scope))


def _overridden(app, site_of):
    async def current_user(request: Request):
        user = site_of().user
        auth_module._set_current_user(request, user)
        return user

    app.dependency_overrides[auth_module.current_user] = current_user


def running_site(tmp_path, running_client):
    """The ``site`` fixture (conftest)."""
    app = create_app(settings_for(tmp_path, POSTGRES_URL))
    client = running_client(app, raise_server_exceptions=False)
    made = Site(app, client)
    _overridden(app, lambda: made)
    pool = app.state.db_pool
    # What an earlier test shared would count towards the total.
    made.run(pool.execute, "DELETE FROM report_shares")
    made.run(pool.execute, "DELETE FROM app_settings WHERE key LIKE 'feedback.%' OR key LIKE 'audit.issue_target.%'")
    yield made
    app.state.db_pool = pool
    made.run(pool.close)


class Jobs:
    """A transport that takes a conversion and leaves it running."""

    kind = "queue"

    def __init__(self, during=None):
        self.requests, self.cancelled, self.during = [], [], during

    def require(self, _feature):
        pass

    async def submit(self, req, **_kwargs):
        self.requests.append(req)
        if self.during is not None:
            await self.during()
        return SimpleNamespace(job_id=f"job-{len(self.requests)}", payload={"status": "queued"})

    async def cancel(self, job_id):
        self.cancelled.append(job_id)
        return True

    async def status(self, _job_id):
        return None


def with_jobs(site, jobs):
    site.ctx = dataclasses.replace(site.ctx, jobs=jobs)
    site.app.state.rest = site.ctx
    return jobs
