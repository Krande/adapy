"""A viewer server with Feedback switched on, for the browser tests: `python _feedback_server.py`.

The real app on local storage. Stand-ins are only the database (what the report routes write is kept in
memory, everything else reads as empty), the issue tracker (it numbers issues and forgets them) and the
login: a cookie says who asks, `who=admin` or anyone else."""

from __future__ import annotations

import contextlib
import datetime
import os

import uvicorn
from fastapi import Request

from ada.comms.rest import auth as auth_module
from ada.comms.rest import db as db_module
from ada.comms.rest import feedback as fb
from ada.comms.rest import issue_report as ir
from ada.comms.rest.app import create_app
from ada.comms.rest.auth import User
from ada.comms.rest.issue_client import IssueRef
from ada.comms.rest.routes import admin_audit_perf
from ada.comms.rest.routes import feedback as routes

SETTINGS = {fb.ENABLED_SETTING: "true", ir.PUBLIC_URL_SETTING: "https://viewer.example.com"}
TARGET = {"kind": "github", "repo": "o/r", "base_url": None, "token": "unused", "token_env": "T"}
REPORTS: dict[str, dict] = {}


class _Pool:
    """A database with nothing in it."""

    async def fetch(self, *_a, **_k):
        return []

    async def fetchrow(self, *_a, **_k):
        return None

    async def fetchval(self, *_a, **_k):
        return None

    async def execute(self, *_a, **_k):
        return ""

    @contextlib.asynccontextmanager
    async def acquire(self, *_a, **_k):
        yield self

    @contextlib.asynccontextmanager
    async def transaction(self, *_a, **_k):
        yield self


class _Tracker:
    def __init__(self):
        self.issues: dict[int, IssueRef] = {}

    async def create_issue(self, *, title, body, labels):
        n = len(self.issues) + 1
        url = f"https://tracker.example.com/o/r/issues/{n}"
        self.issues[n] = IssueRef(number=n, title=title, body=body, html_url=url, labels=list(labels), state="open")
        return self.issues[n]

    async def repo_is_private(self):
        return False

    async def get_issue(self, number):
        return self.issues[number]

    async def list_issues_by_label(self, _label, *, state="open"):
        return []


async def _insert(_pool, *, report_id, **kw):
    now = datetime.datetime.now(datetime.timezone.utc).isoformat()
    post = {"post_status": "pending", "post_error": None, "issue_number": None, "issue_url": None}
    REPORTS[report_id] = {"id": report_id, "created_at": now, **post, **kw}
    return dict(REPORTS[report_id])


async def _get(_pool, report_id):
    return dict(REPORTS[report_id]) if report_id in REPORTS else None


async def _list(_pool, *, limit=100, offset=0, user_sub=None):
    mine = [dict(r) for r in reversed(REPORTS.values()) if user_sub in (None, r["user_sub"])]
    return mine[offset : offset + limit]


async def _count(*_a, **_k):
    return 0


async def _set_post(_pool, report_id, *, status, error=None, issue_number=None, issue_url=None):
    REPORTS[report_id].update(post_status=status, post_error=error, issue_number=issue_number, issue_url=issue_url)


async def _setting(_pool, key):
    return SETTINGS.get(key)


async def _target(_pool):
    return TARGET


async def _nobody(*_a, **_k):
    return None


def _who(request: Request) -> User:
    admin = request.cookies.get("who") == "admin"
    sub = "admin-1" if admin else "member-1"
    groups = frozenset({"admins"} if admin else ())
    return User(sub=sub, email=f"{sub}@example.com", display_name=sub, groups=groups, is_admin=admin)


def build():
    db_module.insert_issue_report = _insert
    db_module.get_issue_report = _get
    db_module.list_issue_reports = _list
    db_module.count_issue_reports_since = _count
    db_module.set_issue_report_post = _set_post
    db_module.get_setting = _setting
    db_module.upsert_user = _nobody
    db_module.create_corpus = _nobody
    admin_audit_perf.load_issue_target_config = _target
    tracker = _Tracker()
    routes._client = lambda _cfg: tracker

    app = create_app()
    app.dependency_overrides[auth_module.current_user] = _who
    start = app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def lifespan(a):
        # Once the app is up: the loops that work on a database are not started for this one.
        async with start(a) as state:
            a.state.db_pool = _Pool()
            try:
                yield state
            finally:
                a.state.db_pool = None

    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    uvicorn.run(build(), host="127.0.0.1", port=int(os.environ["ADA_VIEWER_PORT"]), log_level="info")
