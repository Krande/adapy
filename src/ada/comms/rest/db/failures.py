"""The ``failures`` table (migration 066): one row per fingerprint."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import asyncpg

from ._common import _loads_jsonb
from .issue_bot import _DUE_AGAIN_SQL, _NEXT_TRY_SQL, ISSUE_CLAIM_S, ISSUE_RETRY_S

if TYPE_CHECKING:
    from ..failures import Failure

#: How often the issue of a failure that keeps happening is brought up to date.
ISSUE_UPDATE_S = 6 * 3600
#: New issues in 24 hours; further failures wait, and are listed meanwhile.
NEW_ISSUES_PER_DAY = 10
#: A failure not seen for so long is not posted any more (a tracker set up later).
POST_WITHIN_DAYS = 7
_FAILURE_CLAIM_LOCK = 0x0ADA0003_ADA00001


async def add_failures(conn: asyncpg.Pool | asyncpg.Connection, batch: list[Failure]) -> None:
    """Count ``batch`` into its rows. ``conn``: a connection in a transaction of the caller's, or
    the pool. In one order, so two instances writing the same rows can't block each other."""
    await conn.executemany(
        """
        INSERT INTO failures (fp, kind, route, method, status, exc_type, frames, version, post,
                              count, users, first_seen, last_seen, instance, rss_kb, in_flight, settle_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7::jsonb, $8, $9, $10, $11, $12, $13, $14, $15, $16::jsonb, $17)
        ON CONFLICT (fp) DO UPDATE SET
            count = failures.count + EXCLUDED.count,
            users = failures.users + EXCLUDED.users,
            first_seen = LEAST(failures.first_seen, EXCLUDED.first_seen),
            last_seen = GREATEST(failures.last_seen, EXCLUDED.last_seen),
            frames = EXCLUDED.frames,
            version = EXCLUDED.version,
            instance = COALESCE(EXCLUDED.instance, failures.instance),
            rss_kb = COALESCE(EXCLUDED.rss_kb, failures.rss_kb),
            in_flight = COALESCE(EXCLUDED.in_flight, failures.in_flight),
            settle_at = COALESCE(EXCLUDED.settle_at, failures.settle_at)
        """,
        [
            (
                f.fp,
                f.kind,
                f.route,
                f.method,
                f.status,
                f.exc_type,
                json.dumps(f.frames),
                f.version,
                f.post,
                f.count,
                f.users,
                f.first_seen,
                f.last_seen,
                f.instance,
                f.rss_kb,
                json.dumps(f.in_flight) if f.in_flight is not None else None,
                f.settle_at,
            )
            for f in sorted(batch, key=lambda f: f.fp)
        ],
    )


def _failure_row(r) -> dict:
    row = {**dict(r), **{name: _loads_jsonb(r[name]) for name in ("frames", "in_flight")}}
    return {k: v.isoformat() if hasattr(v, "isoformat") else v for k, v in row.items()}


async def list_failures(pool: asyncpg.Pool, *, limit: int = 200) -> list[dict]:
    """The failures, last seen first."""
    rows = await pool.fetch("SELECT * FROM failures WHERE count > 0 ORDER BY last_seen DESC, fp LIMIT $1", limit)
    return [_failure_row(r) for r in rows]


_OPENED_TODAY_SQL = """SELECT COUNT(*) FROM failures WHERE issue_opened_at > NOW() - INTERVAL '24 hours'
    OR (issue_bot_status = 'syncing' AND issue_number IS NULL AND issue_bot_next_at > NOW())"""


async def failure_issues_opened_today(pool: asyncpg.Pool) -> int:
    return int(await pool.fetchval(_OPENED_TODAY_SQL))


async def claim_failure_for_issue_bot(pool: asyncpg.Pool) -> dict | None:
    """Claim one failure for the issue bot: a new one, one to try again (as the audit rows are),
    or one that happened again since its issue was last brought up to date."""
    async with pool.acquire() as conn, conn.transaction():
        # One claim at a time over all instances, so the day's limit holds.
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _FAILURE_CLAIM_LOCK)
        may_open = await conn.fetchval(_OPENED_TODAY_SQL) < NEW_ISSUES_PER_DAY
        row = await conn.fetchrow(
            f"""
            UPDATE failures SET
                issue_bot_status = 'syncing',
                issue_bot_attempts = CASE WHEN issue_bot_next_at IS NULL THEN 1 ELSE issue_bot_attempts + 1 END,
                issue_bot_next_at = NOW() + INTERVAL '{ISSUE_CLAIM_S} seconds'
            WHERE fp = (
                SELECT fp FROM failures
                WHERE post AND count > 0
                  AND (settle_at IS NULL OR settle_at <= NOW())
                  AND last_seen > NOW() - make_interval(days => $1)
                  AND ($2 OR issue_number IS NOT NULL)
                  AND (issue_bot_status IS NULL
                       OR ({_DUE_AGAIN_SQL})
                       OR (issue_bot_status IN ('done', 'failed') AND issue_bot_next_at IS NULL
                           AND count > issue_count
                           AND issue_bot_synced_at < NOW() - make_interval(secs => $3)))
                ORDER BY first_seen
                LIMIT 1
            )
            RETURNING *
            """,
            POST_WITHIN_DAYS,
            may_open,
            float(ISSUE_UPDATE_S),
        )
    return _failure_row(row) if row else None


async def mark_failure_issue_bot(
    pool: asyncpg.Pool,
    row: dict,
    *,
    status: str,
    error: str | None = None,
    retry: bool = False,
    issue_number: int | None = None,
    issue_url: str | None = None,
) -> None:
    """How the sync of a claimed failure ended: ``done``, or ``failed`` with another try when
    ``retry``. ``row`` as it was claimed: what was counted since is still to be told."""
    await pool.execute(
        f"""
        UPDATE failures SET
            issue_bot_status = $2, issue_bot_last_error = $3, issue_bot_synced_at = NOW(),
            {_NEXT_TRY_SQL.format(n=4)},
            issue_count = $5,
            issue_opened_at = CASE WHEN issue_number IS NULL AND $6::int IS NOT NULL THEN NOW() ELSE issue_opened_at END,
            issue_number = COALESCE($6, issue_number),
            issue_url = COALESCE($7, issue_url)
        WHERE fp = $1
        """,
        row["fp"],
        status,
        error,
        list(ISSUE_RETRY_S) if retry else [],
        row["count"],
        issue_number,
        issue_url,
    )


async def take_back_failure(conn: asyncpg.Connection, fp: str) -> None:
    """Count one less: a death that was none."""
    await conn.execute(
        "UPDATE failures SET count = count - 1, issue_count = LEAST(issue_count, count - 1) WHERE fp = $1", fp
    )
    await conn.execute("DELETE FROM failures WHERE fp = $1 AND count <= 0 AND issue_number IS NULL", fp)
