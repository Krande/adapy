"""The admin issue-report log (migration 064): reports users file from the viewer.

Stores and answers only; what a report must carry and what reaches the issue tracker is
:mod:`ada.comms.rest.issue_report`, the routes are :mod:`ada.comms.rest.routes.issue_reports`.
"""

from __future__ import annotations

import json
from typing import Optional

import asyncpg

from ._common import _loads_jsonb

_LIST_COLUMNS = (
    "id, created_at, user_sub, user_name, summary, post_status, post_error, issue_number, issue_url, "
    "jsonb_array_length(trail) AS trail_len, jsonb_array_length(console_errors) AS console_len, assets"
)

_ALL_COLUMNS = (
    "id, created_at, user_sub, user_name, user_email, summary, what_happened, expected, steps, trail, "
    "console_errors, env, model, assets, post_status, post_error, issue_number, issue_url"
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
        "post_status": r["post_status"],
        "post_error": r["post_error"],
        "issue_number": r["issue_number"],
        "issue_url": r["issue_url"],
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
) -> dict:
    """Store one report; the stored row."""
    r = await pool.fetchrow(
        f"""
        INSERT INTO issue_reports
            (id, user_sub, user_name, user_email, summary, what_happened, expected, steps,
             trail, console_errors, env, model, assets)
        VALUES ($1::uuid, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, $11::jsonb, $12::jsonb, $13::jsonb)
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
    )
    return _full_row(r)


async def get_issue_report(pool: asyncpg.Pool, report_id: str) -> Optional[dict]:
    r = await pool.fetchrow(f"SELECT {_ALL_COLUMNS} FROM issue_reports WHERE id = $1::uuid", report_id)
    return _full_row(r) if r is not None else None


async def list_issue_reports(pool: asyncpg.Pool, *, limit: int = 100, offset: int = 0) -> list[dict]:
    rows = await pool.fetch(
        f"SELECT {_LIST_COLUMNS} FROM issue_reports ORDER BY created_at DESC LIMIT $1 OFFSET $2",
        limit,
        offset,
    )
    return [_list_row(r) for r in rows]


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
