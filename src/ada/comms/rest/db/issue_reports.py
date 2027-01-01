"""The admin issue-report log (migration 064): reports users file from the viewer.

Stores and answers only; what a report must carry and what reaches the issue tracker is
:mod:`ada.comms.rest.issue_report`, the routes are :mod:`ada.comms.rest.routes.issue_reports`.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Optional

import asyncpg

from ._common import _loads_jsonb

_LIST_COLUMNS = (
    "id, created_at, user_sub, user_name, summary, category, post_status, post_error, issue_number, issue_url, "
    "jsonb_array_length(trail) AS trail_len, jsonb_array_length(console_errors) AS console_len, assets"
)

_ALL_COLUMNS = (
    "id, created_at, user_sub, user_name, user_email, summary, what_happened, expected, steps, trail, "
    "console_errors, env, model, assets, category, post_status, post_error, issue_number, issue_url, tracker_logs"
)


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


def _list_row(r) -> dict:
    return {
        "id": str(r["id"]),
        "created_at": _iso(r["created_at"]),
        "user_sub": r["user_sub"],
        "user_name": r["user_name"],
        "summary": r["summary"],
        "category": r["category"],
        "post_status": r["post_status"],
        "post_error": r["post_error"],
        "issue_number": r["issue_number"],
        "issue_url": r["issue_url"],
        "trail_len": r["trail_len"],
        "console_len": r["console_len"],
        "assets": _loads_jsonb(r["assets"]) or {},
    }


def _full_row(r) -> dict:
    return {
        "id": str(r["id"]),
        "created_at": _iso(r["created_at"]),
        "user_sub": r["user_sub"],
        "user_name": r["user_name"],
        "user_email": r["user_email"],
        "summary": r["summary"],
        "what_happened": r["what_happened"],
        "expected": r["expected"],
        "steps": r["steps"],
        "trail": _loads_jsonb(r["trail"]) or [],
        "console_errors": _loads_jsonb(r["console_errors"]) or [],
        "env": _loads_jsonb(r["env"]) or {},
        "model": _loads_jsonb(r["model"]),
        "assets": _loads_jsonb(r["assets"]) or {},
        "category": r["category"],
        "post_status": r["post_status"],
        "post_error": r["post_error"],
        "issue_number": r["issue_number"],
        "issue_url": r["issue_url"],
        "tracker_logs": _loads_jsonb(r["tracker_logs"]),
    }


async def insert_issue_report(
    pool: asyncpg.Pool,
    *,
    report_id: str,
    user_sub: str,
    user_name: Optional[str],
    user_email: Optional[str],
    summary: str,
    what_happened: str,
    expected: str,
    steps: str,
    trail: list,
    console_errors: list,
    env: dict,
    model: Optional[dict],
    assets: dict,
    category: str = "bug",
    share: Optional[tuple[datetime, datetime]] = None,
    tracker_logs: Optional[dict] = None,
) -> dict:
    """Store one report; the stored row. ``category``: the Feedback panel's (``feedback.CATEGORIES``).
    ``tracker_logs``: :mod:`ada.comms.rest.feedback_logs`.

    ``share`` (when the sharing of its files ends at the latest, when its issue is due) opens a share
    without files in the same transaction, so that no crash after it loses the issue."""
    statement = (
        f"""
        INSERT INTO issue_reports
            (id, user_sub, user_name, user_email, summary, what_happened, expected, steps,
             trail, console_errors, env, model, assets, category, tracker_logs)
        VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, $11::jsonb, $12::jsonb, $13::jsonb, $14,
                $15::jsonb)
        RETURNING {_ALL_COLUMNS}
        """,
        report_id,
        user_sub,
        user_name,
        user_email,
        summary,
        what_happened,
        expected,
        steps,
        json.dumps(trail),
        json.dumps(console_errors),
        json.dumps(env),
        json.dumps(model) if model is not None else None,
        json.dumps(assets),
        category,
        json.dumps(tracker_logs) if tracker_logs is not None else None,
    )
    if share is None:
        return _full_row(await pool.fetchrow(*statement))
    async with pool.acquire() as conn, conn.transaction():
        r = await conn.fetchrow(*statement)
        await conn.execute(
            "INSERT INTO report_shares (report_id, expires_at, post_due_at) VALUES ($1::uuid, $2, $3)",
            report_id,
            *share,
        )
    return _full_row(r)


async def get_issue_report(pool: asyncpg.Pool, report_id: str) -> Optional[dict]:
    r = await pool.fetchrow(f"SELECT {_ALL_COLUMNS} FROM issue_reports WHERE id = $1::uuid", report_id)
    return _full_row(r) if r is not None else None


async def list_issue_reports(
    pool: asyncpg.Pool, *, limit: int = 100, offset: int = 0, user_sub: Optional[str] = None
) -> list[dict]:
    """The newest reports first; only ``user_sub``'s when given (the Feedback panel's own log)."""
    if user_sub is None:
        rows = await pool.fetch(
            f"SELECT {_LIST_COLUMNS} FROM issue_reports ORDER BY created_at DESC LIMIT $1 OFFSET $2",
            limit,
            offset,
        )
    else:
        rows = await pool.fetch(
            f"SELECT {_LIST_COLUMNS} FROM issue_reports WHERE user_sub = $3 ORDER BY created_at DESC LIMIT $1 OFFSET $2",
            limit,
            offset,
            user_sub,
        )
    return [_list_row(r) for r in rows]


async def count_issue_reports_since(pool: asyncpg.Pool, user_sub: str, seconds: int) -> int:
    """How many reports ``user_sub`` filed in the last ``seconds``: the Feedback panel's rate limit."""
    n = await pool.fetchval(
        "SELECT COUNT(*) FROM issue_reports WHERE user_sub = $1 AND created_at > NOW() - make_interval(secs => $2)",
        user_sub,
        float(seconds),
    )
    return int(n or 0)


async def list_user_failures(
    pool: asyncpg.Pool, *, user_sub: Optional[str], days: int = 90, limit: int = 50
) -> list[dict]:
    """The automatic failure reports a user's own work raised: failed conversions in ``audit_log``
    the issue bot fingerprinted, one row per fingerprint (the latest), newest first. Every user's
    when ``user_sub`` is None (an admin's view)."""
    rows = await pool.fetch(
        """
        SELECT DISTINCT ON (issue_fp) id, ts, user_sub, key, target_format, status, issue_fp,
               COUNT(*) OVER (PARTITION BY issue_fp) AS occurrences
          FROM audit_log
         WHERE issue_fp IS NOT NULL
           AND status IN ('error', 'failed')
           AND ts > NOW() - make_interval(days => $1)
           AND ($2::text IS NULL OR user_sub = $2)
         ORDER BY issue_fp, ts DESC
        """,
        int(days),
        user_sub,
    )
    out = [
        {
            "id": int(r["id"]),
            "ts": _iso(r["ts"]),
            "user_sub": r["user_sub"],
            "key": r["key"],
            "target_format": r["target_format"],
            "status": r["status"],
            "fp": r["issue_fp"],
            "occurrences": int(r["occurrences"]),
        }
        for r in rows
    ]
    out.sort(key=lambda r: r["ts"] or "", reverse=True)
    return out[:limit]


async def set_issue_report_post(
    pool: asyncpg.Pool,
    report_id: str,
    *,
    status: str,
    error: Optional[str] = None,
    issue_number: Optional[int] = None,
    issue_url: Optional[str] = None,
) -> None:
    """Record how posting the report to the issue tracker went."""
    await pool.execute(
        """
        UPDATE issue_reports
           SET post_status = $2, post_error = $3,
               issue_number = COALESCE($4, issue_number), issue_url = COALESCE($5, issue_url)
         WHERE id = $1::uuid
        """,
        report_id,
        status,
        error,
        issue_number,
        issue_url,
    )


async def claim_report_logs(pool: asyncpg.Pool, report_id: str) -> bool:
    """Take the one attempt at attaching the report's logs to its issue. False when its reporter was not told of
    it, or the attempt was taken before, whatever became of it."""
    done = await pool.fetchval(
        """
        UPDATE issue_reports SET tracker_logs = tracker_logs || '{"state": "sending"}'::jsonb
         WHERE id = $1::uuid AND tracker_logs->>'told' = 'true' AND tracker_logs->>'state' IS NULL
        RETURNING id
        """,
        report_id,
    )
    return done is not None


async def set_report_logs(pool: asyncpg.Pool, report_id: str, outcome: dict) -> None:
    """Record whether the report's logs were attached to its issue, or why not."""
    await pool.execute(
        "UPDATE issue_reports SET tracker_logs = COALESCE(tracker_logs, '{}'::jsonb) || $2::jsonb WHERE id = $1::uuid",
        report_id,
        json.dumps(outcome),
    )
