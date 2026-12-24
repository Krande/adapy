"""Admin > Issues: the server's own failures (:mod:`ada.comms.rest.failures`), from the database or,
without one, from the file. Mounted under ``/api/admin``."""

from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from .. import db as db_module
from ..failures import OVER_CAP, SERVER_RESTARTED
from .admin_audit_perf import load_issue_target_config
from .deps import optional_pool

router = APIRouter()

_LISTED = ("fp", "kind", "route", "method", "status", "exc_type", "frames", "version", "count", "users")
_LISTED += ("first_seen", "last_seen", "instance", "rss_kb", "in_flight")


def no_issue_reason(row: dict, *, database: bool, tracker: bool, limit_reached: bool) -> str | None:
    """Why a failure has no issue in the tracker; ``None`` when it has one."""
    if row.get("issue_number") is not None:
        return None
    if not row["post"]:
        if row["kind"] == SERVER_RESTARTED:
            return "listed only: stopped by SIGTERM and started again at once, as after a failed liveness check"
        if row["kind"] == OVER_CAP:
            return "listed only: more different failures at once than are told apart"
        return f"listed only: a {row['status']} mostly means that something is not set up here"
    if not database:
        return "no database, so no tracker"
    if not tracker:
        return "no tracker is set up"
    if row["issue_bot_status"] == "failed":
        error = row["issue_bot_last_error"] or "unknown error"
        return f"to be tried again: {error}" if row["issue_bot_next_at"] else f"not posted: {error}"
    if row["issue_bot_status"] is None and limit_reached:
        return f"waits: {db_module.NEW_ISSUES_PER_DAY} new issues in 24 hours is the limit"
    return "about to be posted"


@router.get("/failures")
async def admin_failures(request: Request) -> JSONResponse:
    """The server's failures, last seen first, each with its issue or why it has none.
    ``audit_unposted`` counts the audit failures whose issue could not be posted and that the bot
    does not try again (``old``: from before it tried again at all; ``given_up``)."""
    pool = optional_pool(request)
    tracker = limit_reached = False
    unposted = {"old": 0, "given_up": 0}
    if pool is not None:
        tracker = await load_issue_target_config(pool) is not None
        limit_reached = await db_module.failure_issues_opened_today(pool) >= db_module.NEW_ISSUES_PER_DAY
        unposted = await db_module.count_unposted_audit_failures(pool)
    rows = await request.app.state.failure_store.list()
    return JSONResponse(
        {
            "failures": [
                {name: row.get(name) for name in _LISTED}
                | {
                    "issue_number": row.get("issue_number"),
                    "issue_url": row.get("issue_url"),
                    "no_issue": no_issue_reason(
                        row, database=pool is not None, tracker=tracker, limit_reached=limit_reached
                    ),
                }
                for row in rows
            ],
            "audit_unposted": unposted,
        }
    )
