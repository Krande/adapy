"""Staging as the Sources tab and the staging retention see it: every ``assets/_staging/<id>/`` group
of a scope with its size, age and class (``staging_classes``), read from the store and the database.

The classes come from what the provider jobs' summaries name (``_derived/plugin_jobs/<plugin>/``
in the same scope), and from what is still in flight (queued or running jobs, live sweeps) -- the
same in-flight test the Admin -> Database purge has always used for staging.
"""

from __future__ import annotations

import asyncio
import gzip
import json
from datetime import datetime, timezone
from typing import Any, Optional

from ada.assets.keys import ASSET_PREFIX, STAGING_SEGMENT
from ada.config import logger

from .staging_classes import StagedSummary, classify_staging, summary_from_json

__all__ = ["PLUGIN_JOB_SUMMARIES", "read_summaries", "staging_report"]

#: Where provider jobs' summaries are, scope-relative (``asset_schedules.job_keys``).
PLUGIN_JOB_SUMMARIES = "_derived/plugin_jobs/"
#: Summaries read at once.
_READ_CONCURRENCY = 16


def _json(raw: bytes) -> Any:
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    return json.loads(raw)


async def read_summaries(storage, scope_obj) -> list[StagedSummary]:
    """Every provider job summary in the scope that names staging. One that cannot be read is left
    out (it names nothing anyone can publish)."""
    entries = [
        e
        for e in await storage.list_prefix(scope_obj, PLUGIN_JOB_SUMMARIES)
        if e.key.endswith(".json") and e.key[len(PLUGIN_JOB_SUMMARIES) :].count("/") == 1
    ]
    gate = asyncio.Semaphore(_READ_CONCURRENCY)

    async def one(e) -> Optional[StagedSummary]:
        async with gate:
            try:
                return summary_from_json(e.key, _json(await storage.get_bytes(scope_obj, e.key)), e.last_modified)
            except Exception:  # noqa: BLE001 - an unreadable summary names nothing
                logger.debug("staging report: could not read %s", e.key, exc_info=True)
                return None

    return [s for s in await asyncio.gather(*(one(e) for e in entries)) if s is not None]


async def staging_report(pool, storage, scope_obj, *, now: Optional[datetime] = None) -> list[dict]:
    """``[{staging_id, files, bytes, newest, class, reason, collection?, target?, produced_at?}]`` for
    every staged group of the scope, newest first."""
    from .db.db_purge import _in_flight_staging, staging_groups

    now = now or datetime.now(timezone.utc)
    groups = staging_groups(await storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"))
    if not groups:
        return []
    summaries = await read_summaries(storage, scope_obj)
    live_since, running_keys = None, []
    if pool is not None:
        oldest = min((g["newest"] for g in groups.values() if g["newest"] is not None), default=now)
        live_since, running_keys = await _in_flight_staging(pool, oldest)
    flying = {sid for sid in groups if any(sid in k for k in running_keys)}
    classes = classify_staging(groups, summaries, now=now, in_flight_ids=flying, live_since=live_since)
    rows = []
    for sid, g in groups.items():
        rows.append(
            {
                "staging_id": sid,
                "files": len(g["keys"]),
                "bytes": g["bytes"],
                "newest": g["newest"].isoformat() if g["newest"] else None,
                **classes[sid],
            }
        )
    rows.sort(key=lambda r: r["newest"] or "", reverse=True)
    return rows
