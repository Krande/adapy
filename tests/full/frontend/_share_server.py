"""A viewer server whose users can share a report's models, for the browser tests: `python _share_server.py`.

The real app on local storage and a real, empty database, made beside the one ADA_TEST_POSTGRES_URL names and
dropped at the end. Stand-ins are the issue tracker and the login (`_feedback_server`)."""

from __future__ import annotations

import asyncio
import contextlib
import os
import uuid

import _feedback_server as stand_ins
import asyncpg
import uvicorn

from ada.comms.rest import auth as auth_module
from ada.comms.rest import db as db_module
from ada.comms.rest.app import create_app
from ada.comms.rest.routes import admin_audit_perf
from ada.comms.rest.routes import feedback as routes


async def _run(url: str, query: str) -> None:
    con = await asyncpg.connect(url)
    try:
        await con.execute(query)
    finally:
        await con.close()


def build():
    admin_audit_perf.load_issue_target_config = stand_ins._target
    tracker = stand_ins._Tracker()
    tracker.find_issue_by_title = stand_ins._nobody
    routes._client = lambda _cfg: tracker
    app = create_app()

    async def who(request: stand_ins.Request):
        user = stand_ins._who(request)
        auth_module._set_current_user(request, user)
        return user

    app.dependency_overrides[auth_module.current_user] = who
    start = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        async with start(a) as state:
            pool = a.state.db_pool
            for sub in ("admin-1", "member-1"):
                await pool.execute("INSERT INTO users (sub) VALUES ($1) ON CONFLICT DO NOTHING", sub)
            for key, value in stand_ins.SETTINGS.items():
                await db_module.set_setting(pool, key, value, updated_by="admin-1")
            yield state

    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    base = os.environ["ADA_TEST_POSTGRES_URL"]
    name = f"viewer_{uuid.uuid4().hex}"
    asyncio.run(_run(base, f'CREATE DATABASE "{name}" TEMPLATE template0'))
    try:
        os.environ["DATABASE_URL"] = f"{base.rsplit('/', 1)[0]}/{name}"
        uvicorn.run(build(), host="127.0.0.1", port=int(os.environ["ADA_VIEWER_PORT"]), log_level="info")
    finally:
        asyncio.run(_run(base, f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
