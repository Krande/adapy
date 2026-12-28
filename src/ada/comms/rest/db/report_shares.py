"""The copies reporters share with the admins (migration 070): the rows only.

What they mean, and the bytes, are :mod:`ada.comms.rest.report_share`. Every time is an argument or the
database's own clock, so that a test can set it."""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta
from typing import Optional

import asyncpg

from ._common import _loads_jsonb


def _iso(value):
    return value.isoformat() if hasattr(value, "isoformat") else value


async def report_share_instance(pool: asyncpg.Pool) -> str:
    """This database's own id in the storage paths."""
    return str(await pool.fetchval("SELECT id FROM report_share_instance"))


#: Taken by whoever reserves room for shared copies, so that two can't both take the last of it.
_ROOM_LOCK = 7_070_001

#: What the copies of all reports hold: files at their size, or at what is reserved until they are there, and
#: what was made from them. An ended share counts until its bytes are gone.
_USED = """
    SELECT COALESCE((SELECT SUM(derived_bytes) FROM report_shares WHERE purged_at IS NULL), 0)
         + COALESCE((SELECT SUM(COALESCE(f.size, f.reserved_bytes)) FROM report_share_files f
                       JOIN report_shares s ON s.report_id = f.report_id
                      WHERE s.purged_at IS NULL AND f.state <> 'failed'), 0)
"""


async def report_share_bytes(pool: asyncpg.Pool) -> int:
    return int(await pool.fetchval(_USED))


async def insert_report_share(
    pool: asyncpg.Pool,
    report_id: str,
    *,
    expires_at: datetime,
    files: list[dict],
    max_bytes: int | None = None,
    total_bytes: int | None = None,
) -> list[dict]:
    """The share of ``report_id`` with its ``files`` (``id, model_index, name, ext, source, state`` and
    optionally ``reason, reserved_bytes, size, source_version, incoming_key, deadline``), all or nothing.
    The share may be there already, without files (``insert_issue_report``).

    A file whose ``reserved_bytes`` don't fit any more, in the report (``max_bytes``) or in all copies
    together (``total_bytes``), is stored as ``failed`` with the reason ``too_large`` or ``full``. One
    share at a time looks and reserves. Returns the files as stored."""
    out = []
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("SELECT pg_advisory_xact_lock($1)", _ROOM_LOCK)
        used, own = int(await conn.fetchval(_USED)), 0
        await conn.execute(
            "INSERT INTO report_shares (report_id, expires_at) VALUES ($1::uuid, $2) ON CONFLICT DO NOTHING",
            report_id,
            expires_at,
        )
        for f in files:
            f = {"reason": None, "reserved_bytes": 0, "size": None, "source_version": None, **f}
            f = {"incoming_key": None, "deadline": None, **f}
            if f["state"] != "failed":
                need, reason = int(f["size"] or f["reserved_bytes"]), None
                if max_bytes is not None and own + need > max_bytes:
                    reason = "too_large"
                elif total_bytes is not None and used + need > total_bytes:
                    reason = "full"
                if reason is None:
                    own, used = own + need, used + need
                else:
                    f |= {"state": "failed", "reason": reason, "reserved_bytes": 0, "incoming_key": None}
            version = f["source_version"]
            await conn.execute(
                """
                INSERT INTO report_share_files (id, report_id, model_index, name, ext, source, state, reason,
                    reserved_bytes, size, source_version, incoming_key, deadline)
                VALUES ($1::uuid, $2::uuid, $3, $4, $5, $6, $7, $8, $9, $10, $11::jsonb, $12, $13)
                """,
                f["id"],
                report_id,
                f["model_index"],
                f["name"],
                f["ext"],
                f["source"],
                f["state"],
                f["reason"],
                f["reserved_bytes"],
                f["size"],
                json.dumps(version) if version is not None else None,
                f["incoming_key"],
                f["deadline"],
            )
            out.append(f)
    return out


async def claim_report_share_upload(
    pool: asyncpg.Pool, file_id: str, *, now: datetime, until: datetime
) -> Optional[datetime]:
    """Take an upload that waits (``uploading`` -> ``copying``), for one request at a time. ``until``: when
    it counts as abandoned. Returned as stored: who holds that deadline holds the upload, and moves it on
    (:func:`move_report_share_deadline`). None when it is not to be had."""
    return await pool.fetchval(
        """
        UPDATE report_share_files f SET state = 'copying', deadline = $3
          FROM report_shares s
         WHERE f.id = $1::uuid AND s.report_id = f.report_id AND s.ended_at IS NULL AND s.expires_at > $2
           AND f.state = 'uploading' AND f.deadline > $2
        RETURNING f.deadline
        """,
        file_id,
        now,
        until,
    )


async def move_report_share_deadline(
    pool: asyncpg.Pool, file_id: str, *, held: datetime, now: datetime, until: datetime, most: timedelta
) -> Optional[datetime]:
    """Whoever ``held`` the deadline of a file under way is still at it: the new one, ``until``, but no later
    than ``most`` after the sharing began. None when that is over, the sharing has ended, or the file was
    settled or given back meanwhile. The report's uploads that have not begun wait at least as long: a
    browser sends one after another."""
    return await pool.fetchval(
        """
        WITH moved AS (
            UPDATE report_share_files f SET deadline = LEAST($4, s.created_at + $5::interval)
              FROM report_shares s
             WHERE f.id = $1::uuid AND s.report_id = f.report_id AND s.ended_at IS NULL AND s.expires_at > $3
               AND f.state = 'copying' AND f.deadline = $2 AND s.created_at + $5::interval > $3
            RETURNING f.report_id, f.deadline),
        waiting AS (
            UPDATE report_share_files f SET deadline = moved.deadline FROM moved
             WHERE f.report_id = moved.report_id AND f.state = 'uploading' AND f.deadline < moved.deadline)
        SELECT deadline FROM moved
        """,
        file_id,
        held,
        now,
        until,
        most,
    )


async def release_report_share_upload(
    pool: asyncpg.Pool, file_id: str, *, held: datetime, deadline: datetime, most: timedelta
) -> None:
    """Give a claimed upload back: its transfer broke off, and the browser may send it again until
    ``deadline``, but no later than ``most`` after the sharing began."""
    await pool.execute(
        """
        UPDATE report_share_files f SET state = 'uploading', deadline = LEAST($3, s.created_at + $4::interval)
          FROM report_shares s
         WHERE f.id = $1::uuid AND s.report_id = f.report_id AND f.state = 'copying' AND f.deadline = $2
        """,
        file_id,
        held,
        deadline,
        most,
    )


async def finish_report_share_file(
    pool: asyncpg.Pool, file_id: str, *, size: int, held: datetime | None = None
) -> bool:
    """The copy is there, ``size`` bytes as storage says. False when the sharing ended meanwhile (or the
    file is settled already): nobody will read it. ``held``: only while this is still its deadline."""
    done = await pool.fetchval(
        """
        UPDATE report_share_files f SET state = 'shared', reason = NULL, size = $2
          FROM report_shares s
         WHERE f.id = $1::uuid AND s.report_id = f.report_id AND s.ended_at IS NULL
           AND f.state IN ('copying', 'uploading') AND $2 <= f.reserved_bytes
           AND ($3::timestamptz IS NULL OR f.deadline = $3)
        RETURNING f.id
        """,
        file_id,
        size,
        held,
    )
    return done is not None


async def fail_report_share_file(
    pool: asyncpg.Pool, file_id: str, *, reason: str, held: datetime | None = None
) -> bool:
    """The copy did not come about; its room is free again. ``held``: only while this is still its deadline."""
    done = await pool.fetchval(
        "UPDATE report_share_files SET state = 'failed', reason = $2, reserved_bytes = 0 "
        "WHERE id = $1::uuid AND state IN ('copying', 'uploading') "
        "AND ($3::timestamptz IS NULL OR deadline = $3) RETURNING id",
        file_id,
        reason,
        held,
    )
    return done is not None


async def set_report_share_derived_bytes(pool: asyncpg.Pool, sizes: dict[str, int]) -> None:
    """What storage holds beside each report's files; a report that is not named holds nothing."""
    await pool.execute(
        """
        UPDATE report_shares s SET derived_bytes = COALESCE(m.bytes, 0)
          FROM report_shares t LEFT JOIN UNNEST($1::uuid[], $2::bigint[]) AS m (id, bytes) ON m.id = t.report_id
         WHERE s.report_id = t.report_id AND s.purged_at IS NULL AND s.derived_bytes <> COALESCE(m.bytes, 0)
        """,
        list(sizes),
        list(sizes.values()),
    )


# ── What the clearing job finds to do ────────────────────────────────────────────────────────────


async def report_shares_expired(pool: asyncpg.Pool, now: datetime) -> list[str]:
    rows = await pool.fetch("SELECT report_id FROM report_shares WHERE ended_at IS NULL AND expires_at <= $1", now)
    return [str(r["report_id"]) for r in rows]


async def claim_report_share_purges(pool: asyncpg.Pool, now: datetime, *, until: datetime) -> list[str]:
    """The ended shares whose bytes are to be deleted now. Each is this caller's until ``until``: when it
    dies on the way, the next one takes it up then."""
    rows = await pool.fetch(
        """
        UPDATE report_shares SET purge_next_at = $2 WHERE report_id IN (
            SELECT report_id FROM report_shares WHERE ended_at IS NOT NULL AND purge_next_at <= $1
             ORDER BY purge_next_at LIMIT 100 FOR UPDATE SKIP LOCKED)
        RETURNING report_id
        """,
        now,
        until,
    )
    return [str(r["report_id"]) for r in rows]


async def claim_report_share_issue_checks(pool: asyncpg.Pool, now: datetime, *, before: datetime) -> list[dict]:
    """The open shares whose issue was last read ``before`` that time; each is given out once."""
    rows = await pool.fetch(
        """
        WITH due AS (
            SELECT s.report_id, r.issue_number, r.issue_url
              FROM report_shares s JOIN issue_reports r ON r.id = s.report_id
             WHERE s.ended_at IS NULL AND r.issue_number IS NOT NULL AND r.issue_url IS NOT NULL
               AND (s.issue_checked_at IS NULL OR s.issue_checked_at <= $2)
             ORDER BY s.issue_checked_at NULLS FIRST LIMIT 100 FOR UPDATE OF s SKIP LOCKED)
        UPDATE report_shares s SET issue_checked_at = $1 FROM due WHERE s.report_id = due.report_id
        RETURNING s.report_id, due.issue_number, due.issue_url, s.issue_closed_at
        """,
        now,
        before,
    )
    return [{**dict(r), "report_id": str(r["report_id"])} for r in rows]


async def set_report_share_issue_closed(pool: asyncpg.Pool, report_id: str, closed_at: datetime | None) -> None:
    """When the report's issue was closed; None while it is open (again)."""
    await pool.execute(
        "UPDATE report_shares SET issue_closed_at = $2 WHERE report_id = $1::uuid AND ended_at IS NULL",
        report_id,
        closed_at,
    )


async def report_share_files_overdue(pool: asyncpg.Pool, now: datetime) -> list[dict]:
    """Copies and uploads that should have been there by now, in shares that go on."""
    rows = await pool.fetch(
        """
        SELECT f.id, f.report_id, f.ext, f.incoming_key, f.reserved_bytes, f.deadline FROM report_share_files f
          JOIN report_shares s ON s.report_id = f.report_id
         WHERE s.ended_at IS NULL AND f.state IN ('copying', 'uploading') AND f.deadline <= $1
        """,
        now,
    )
    return [{**dict(r), "id": str(r["id"]), "report_id": str(r["report_id"])} for r in rows]


async def report_share_folders(pool: asyncpg.Pool) -> dict[str, dict]:
    """Every share this database knows: ``ended``, and the ``keys`` of its files."""
    rows = await pool.fetch(
        """
        SELECT s.report_id, s.ended_at IS NOT NULL AS ended,
               ARRAY(SELECT CASE WHEN f.ext = '' THEN f.id::text ELSE f.id::text || '.' || f.ext END
                       FROM report_share_files f WHERE f.report_id = s.report_id AND f.state <> 'failed') AS keys
          FROM report_shares s
        """
    )
    return {str(r["report_id"]): {"ended": r["ended"], "keys": set(r["keys"])} for r in rows}


async def report_share_uploads(pool: asyncpg.Pool) -> dict[str, bool]:
    """Every upload key this database gave out, and whether something may still arrive there."""
    rows = await pool.fetch(
        """
        SELECT f.incoming_key, s.ended_at IS NULL AND f.state IN ('copying', 'uploading') AS open
          FROM report_share_files f JOIN report_shares s ON s.report_id = f.report_id
         WHERE f.incoming_key IS NOT NULL
        """
    )
    return {r["incoming_key"]: r["open"] for r in rows}


async def get_report_share(pool: asyncpg.Pool, report_id: str) -> Optional[dict]:
    """The share with its files, and ``user_sub``: the reporter's. Times stay ``datetime``."""
    row = await pool.fetchrow(
        "SELECT s.*, r.user_sub FROM report_shares s JOIN issue_reports r ON r.id = s.report_id "
        "WHERE s.report_id = $1::uuid",
        report_id,
    )
    if row is None:
        return None
    files = await pool.fetch(
        "SELECT * FROM report_share_files WHERE report_id = $1::uuid ORDER BY model_index", report_id
    )
    out = {**dict(row), "report_id": str(row["report_id"])}
    out["files"] = [
        {
            **dict(f),
            "id": str(f["id"]),
            "report_id": out["report_id"],
            "source_version": _loads_jsonb(f["source_version"]),
        }
        for f in files
    ]
    return out


async def report_share_readable(pool: asyncpg.Pool, report_id: str, user_sub: str, is_admin: bool) -> bool:
    """Whether the report's copies are shared now and this user is its reporter or an admin."""
    return bool(
        await pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM report_shares s JOIN issue_reports r ON r.id = s.report_id "
            "WHERE s.report_id = $1::uuid AND s.ended_at IS NULL AND s.expires_at > NOW() "
            "AND (r.user_sub = $2 OR $3))",
            report_id,
            user_sub,
            is_admin,
        )
    )


async def report_share_summaries(pool: asyncpg.Pool, report_ids: list[str]) -> dict[str, dict]:
    """The shares of these reports by report id, in one query: each as :func:`get_report_share` has it, with
    ``states`` (how many files are in each state) for its files, and ``opened`` as
    :func:`report_share_open_counts` says it."""
    rows = await pool.fetch(
        """
        SELECT s.*, r.user_sub, f.states, o.n AS opened_n, o.last AS opened_last
          FROM report_shares s
          JOIN issue_reports r ON r.id = s.report_id
          JOIN LATERAL (SELECT ARRAY_AGG(state) AS states FROM report_share_files
                         WHERE report_id = s.report_id) f ON f.states IS NOT NULL
          CROSS JOIN LATERAL (SELECT COUNT(*) AS n, MAX(opened_at) AS last FROM report_share_opens
                               WHERE report_id = s.report_id AND user_sub <> r.user_sub) o
         WHERE s.report_id = ANY($1::uuid[])
        """,
        report_ids,
    )
    return {
        str(r["report_id"]): {
            **dict(r),
            "report_id": str(r["report_id"]),
            "states": {state: r["states"].count(state) for state in set(r["states"])},
            "opened": {"count": int(r["opened_n"]), "last_at": _iso(r["opened_last"])},
        }
        for r in rows
    }


async def report_has_shared_copy(pool: asyncpg.Pool, report_id: str) -> bool:
    """Whether at least one copy can be read at this moment."""
    return bool(
        await pool.fetchval(
            "SELECT EXISTS (SELECT 1 FROM report_share_files f JOIN report_shares s ON s.report_id = f.report_id "
            "WHERE s.report_id = $1::uuid AND f.state = 'shared' AND s.ended_at IS NULL AND s.expires_at > NOW())",
            report_id,
        )
    )


# ── The issue that waits for the files ───────────────────────────────────────────────────────────


async def claim_report_post(pool: asyncpg.Pool, report_id: str, *, until: datetime) -> bool:
    """Take the first attempt at a report's waiting issue, before it is due: only when no file is on its way
    any more or the sharing has ended. It is this caller's until ``until``."""
    done = await pool.fetchval(
        """
        UPDATE report_shares s SET post_due_at = $2, post_attempts = 1
         WHERE s.report_id = $1::uuid AND s.post_due_at IS NOT NULL AND s.post_attempts = 0
           AND (s.ended_at IS NOT NULL OR NOT EXISTS (
                SELECT 1 FROM report_share_files f
                 WHERE f.report_id = s.report_id AND f.state IN ('copying', 'uploading')))
        RETURNING s.report_id
        """,
        report_id,
        until,
    )
    return done is not None


async def claim_report_post_due(pool: asyncpg.Pool, now: datetime, *, until: datetime) -> Optional[tuple[str, int]]:
    """One report whose issue is due, and which attempt this is. It is this caller's until ``until``: one
    that dies on the way leaves it to the next."""
    row = await pool.fetchrow(
        """
        UPDATE report_shares SET post_due_at = $2, post_attempts = post_attempts + 1 WHERE report_id = (
            SELECT report_id FROM report_shares WHERE post_due_at <= $1
             ORDER BY post_due_at LIMIT 1 FOR UPDATE SKIP LOCKED)
        RETURNING report_id, post_attempts
        """,
        now,
        until,
    )
    return (str(row["report_id"]), row["post_attempts"]) if row is not None else None


async def finish_report_post(pool: asyncpg.Pool, report_id: str) -> None:
    """The issue was posted, or refused: nothing waits any more. A share that never got a file goes once the
    issue is posted; until then it says that an attempt was made, which may have left an issue."""
    await pool.execute("UPDATE report_shares SET post_due_at = NULL WHERE report_id = $1::uuid", report_id)
    await pool.execute(
        "DELETE FROM report_shares s WHERE s.report_id = $1::uuid AND s.post_due_at IS NULL "
        "AND NOT EXISTS (SELECT 1 FROM report_share_files f WHERE f.report_id = s.report_id) "
        "AND EXISTS (SELECT 1 FROM issue_reports r WHERE r.id = s.report_id AND r.post_status = 'posted')",
        report_id,
    )


async def report_post_state(pool: asyncpg.Pool, report_id: str) -> tuple[bool, int]:
    """Whether the report's issue waits to be posted by the server, and how often that was tried."""
    row = await pool.fetchrow(
        "SELECT post_due_at IS NOT NULL AS waits, post_attempts FROM report_shares WHERE report_id = $1::uuid",
        report_id,
    )
    return (row["waits"], row["post_attempts"]) if row is not None else (False, 0)


async def end_report_share(pool: asyncpg.Pool, report_id: str, *, by: str | None, reason: str) -> bool:
    """Mark the share as ended; from this commit on every read is refused. False when it had ended (the
    first end is the one that stays) or there is none."""
    done = await pool.fetchval(
        "UPDATE report_shares SET ended_at = NOW(), ended_by = $2, end_reason = $3, purge_next_at = NOW() "
        "WHERE report_id = $1::uuid AND ended_at IS NULL RETURNING report_id",
        report_id,
        by,
        reason,
    )
    return done is not None


async def add_report_share_job(pool: asyncpg.Pool, report_id: str, job_id: str) -> bool:
    """Note a conversion of a copy, to be cancelled with the share. False when the share has ended: whoever
    ended it did not see this job, so the caller cancels it."""
    done = await pool.fetchval(
        "UPDATE report_shares SET job_ids = array_append(job_ids, $2) "
        "WHERE report_id = $1::uuid AND ended_at IS NULL RETURNING report_id",
        report_id,
        job_id,
    )
    return done is not None


async def set_report_share_purged(
    pool: asyncpg.Pool, report_id: str, *, gone: bool, error: str | None = None, retry_at: datetime | None = None
) -> None:
    """How deleting an ended share went: whether its bytes are ``gone``, what else failed, and when to go
    at it again. A share whose bytes were gone once stays so."""
    await pool.execute(
        """
        UPDATE report_shares
           SET purged_at = CASE WHEN $2 THEN COALESCE(purged_at, NOW()) ELSE purged_at END,
               purge_error = $3, purge_next_at = $4
         WHERE report_id = $1::uuid AND ended_at IS NOT NULL
        """,
        report_id,
        gone,
        error,
        retry_at,
    )


# ── Openings ─────────────────────────────────────────────────────────────────────────────────────


async def insert_report_share_open(
    pool: asyncpg.Pool, report_id: str, file_id: str, *, user_sub: str, kind: str, seconds: int
) -> Optional[dict]:
    """Record that ``user_sub`` opens a copy; its ``id`` and ``expires_at``. None when the sharing has ended
    or the file is not there (any more): asked in the statement itself, so an end cannot slip in between."""
    row = await pool.fetchrow(
        """
        INSERT INTO report_share_opens (id, report_id, file_id, user_sub, kind, expires_at)
        SELECT $1::uuid, f.report_id, f.id, $4, $5, NOW() + make_interval(secs => $6)
          FROM report_share_files f JOIN report_shares s ON s.report_id = f.report_id
         WHERE f.report_id = $2::uuid AND f.id = $3::uuid AND f.state = 'shared'
           AND s.ended_at IS NULL AND s.expires_at > NOW()
        RETURNING id, expires_at
        """,
        str(uuid.uuid4()),
        report_id,
        file_id,
        user_sub,
        kind,
        float(seconds),
    )
    return {"id": str(row["id"]), "expires_at": _iso(row["expires_at"])} if row is not None else None


async def get_report_share_open(pool: asyncpg.Pool, report_id: str, open_id: str) -> Optional[dict]:
    """An opening, with what decides whether it still holds: ``live`` (not too old), ``ended``, the file's
    ``state`` and ``ext``, and the ``reporter``."""
    row = await pool.fetchrow(
        """
        SELECT o.id, o.user_sub, o.file_id, f.ext, f.state, r.user_sub AS reporter,
               o.expires_at > NOW() AS live, (s.ended_at IS NOT NULL OR s.expires_at <= NOW()) AS ended,
               o.last_at < NOW() - INTERVAL '1 minute' AS stale
          FROM report_share_opens o
          JOIN report_share_files f ON f.id = o.file_id
          JOIN report_shares s ON s.report_id = o.report_id
          JOIN issue_reports r ON r.id = o.report_id
         WHERE o.id = $2::uuid AND o.report_id = $1::uuid
        """,
        report_id,
        open_id,
    )
    if row is None:
        return None
    return {**dict(row), "id": str(row["id"]), "file_id": str(row["file_id"])}


async def touch_report_share_open(pool: asyncpg.Pool, open_id: str) -> None:
    await pool.execute("UPDATE report_share_opens SET last_at = NOW() WHERE id = $1::uuid", open_id)


async def report_share_open_counts(pool: asyncpg.Pool, report_id: str) -> dict:
    """What the reporter is told: how often others opened the copies, and when last. Not who."""
    row = await pool.fetchrow(
        "SELECT COUNT(*) AS n, MAX(o.opened_at) AS last FROM report_share_opens o "
        "JOIN issue_reports r ON r.id = o.report_id WHERE o.report_id = $1::uuid AND o.user_sub <> r.user_sub",
        report_id,
    )
    return {"count": int(row["n"]), "last_at": _iso(row["last"])}


async def list_report_share_opens(pool: asyncpg.Pool, report_id: str, *, limit: int = 500) -> list[dict]:
    """Every opening, newest first, for an admin: who, when, which file; the reporter's own too."""
    rows = await pool.fetch(
        "SELECT o.id, o.file_id, o.user_sub, u.display_name, o.kind, o.opened_at, o.last_at FROM report_share_opens o "
        "LEFT JOIN users u ON u.sub = o.user_sub WHERE o.report_id = $1::uuid ORDER BY o.opened_at DESC LIMIT $2",
        report_id,
        limit,
    )
    return [
        {
            "id": str(r["id"]),
            "file": str(r["file_id"]),
            "user_sub": r["user_sub"],
            "user_name": r["display_name"],
            "kind": r["kind"],
            "at": _iso(r["opened_at"]),
            "last_at": _iso(r["last_at"]),
        }
        for r in rows
    ]
