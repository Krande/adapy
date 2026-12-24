"""The ``server_runs`` table (migration 067): heartbeats of the server's runs, and their deaths.
What the operations mean is in :mod:`ada.comms.rest.server_runs`."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import asyncpg

from ._common import _loads_jsonb
from .failures import add_failures, take_back_failure

if TYPE_CHECKING:
    from ..failures import Failure

_COLUMNS = """run_id, instance, version, beat_at, beats, rss_kb, in_flight,
              EXTRACT(EPOCH FROM NOW() - beat_at)::float8 AS silent_s, stopping_at IS NOT NULL AS stopping"""


def _run(r) -> dict:
    return {**dict(r), "run_id": str(r["run_id"]), "in_flight": _loads_jsonb(r["in_flight"]) or {}}


async def beat_server_run(
    pool: asyncpg.Pool, run_id: str, *, instance: str, version: str | None, rss_kb: int | None, in_flight: dict
) -> bool:
    row = await pool.fetchrow(
        """
        INSERT INTO server_runs (run_id, instance, version, beats, rss_kb, in_flight)
        VALUES ($1, $2, $3, 1, $4, $5::jsonb)
        ON CONFLICT (run_id) DO UPDATE SET
            beat_at = NOW(), beats = server_runs.beats + 1,
            rss_kb = EXCLUDED.rss_kb, in_flight = EXCLUDED.in_flight
        RETURNING state
        """,
        run_id,
        instance,
        version,
        rss_kb,
        json.dumps(in_flight),
    )
    if row["state"] == "running":
        return False
    async with pool.acquire() as conn, conn.transaction():
        fp = await conn.fetchval("SELECT failure_fp FROM server_runs WHERE run_id = $1 FOR UPDATE", run_id)
        await conn.execute("UPDATE server_runs SET state = 'running', failure_fp = NULL WHERE run_id = $1", run_id)
        if fp is not None:
            await take_back_failure(conn, fp)
    return fp is not None


async def other_server_runs(pool: asyncpg.Pool, run_id: str) -> list[dict]:
    rows = await pool.fetch(f"SELECT {_COLUMNS} FROM server_runs WHERE state = 'running' AND run_id <> $1", run_id)
    return [_run(r) for r in rows]


async def server_runs_stopped_by_sigterm(pool: asyncpg.Pool, instance: str, within_s: float) -> list[dict]:
    rows = await pool.fetch(
        f"""
        SELECT {_COLUMNS} FROM server_runs
        WHERE instance = $1 AND stop_signal = 'SIGTERM' AND state IN ('running', 'ended')
          AND stopping_at >= NOW() - make_interval(secs => $2)
        """,
        instance,
        within_s,
    )
    return [_run(r) for r in rows]


async def judge_server_run(pool: asyncpg.Pool, run: dict, failure: Failure) -> bool:
    """Change the run's state and count its failure, in one transaction: of several instances that
    judge one run, the first does it, the others find the state changed."""
    async with pool.acquire() as conn, conn.transaction():
        if failure.kind == "server_restarted":
            done = await conn.execute(
                "UPDATE server_runs SET state = 'restarted', failure_fp = $2"
                " WHERE run_id = $1 AND state IN ('running', 'ended')",
                run["run_id"],
                failure.fp,
            )
        else:
            done = await conn.execute(
                "UPDATE server_runs SET state = 'dead', failure_fp = $2"
                " WHERE run_id = $1 AND state = 'running' AND beats = $3 AND stopping_at IS NULL",
                run["run_id"],
                failure.fp,
                run["beats"],
            )
        if not done.endswith(" 1"):
            return False
        await add_failures(conn, [failure])
        return True


async def mark_server_run_stopping(pool: asyncpg.Pool, run_id: str, signal_name: str | None) -> None:
    await pool.execute(
        "UPDATE server_runs SET stopping_at = NOW(), stop_signal = $2 WHERE run_id = $1", run_id, signal_name
    )


async def mark_server_run_ended(pool: asyncpg.Pool, run_id: str) -> None:
    await pool.execute(
        "UPDATE server_runs SET ended_at = NOW(), stopping_at = COALESCE(stopping_at, NOW()), state = 'ended'"
        " WHERE run_id = $1 AND state = 'running'",
        run_id,
    )


async def tidy_server_runs(pool: asyncpg.Pool, *, keep_days: int) -> None:
    """End the runs that were killed while they stopped, and drop the old ones."""
    await pool.execute(
        "UPDATE server_runs SET state = 'ended' WHERE state = 'running' AND stopping_at IS NOT NULL"
        " AND beat_at < NOW() - INTERVAL '20 minutes'"
    )
    await pool.execute(
        "DELETE FROM server_runs WHERE state <> 'running' AND beat_at < NOW() - make_interval(days => $1)", keep_days
    )
