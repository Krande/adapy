"""Staging retention: a daily clean-up of ORPHANED staging, DRY RUN unless an admin says otherwise.

WHY. Staged bytes that nothing will publish (``staging_classes.ORPHANED``: no export names them any
more, or a newer export of the same collection and target exists) were only ever removed by hand --
Admin -> Database -> purge, kind ``staging`` -- and nobody did; a provider store grew past 15 GB of
them. This runs the same plan (``db_purge._plan_staging``: orphaned AND untouched for
``older_than_days``; publishable and in-use staging is never taken) once a day.

OFF UNTIL SET, AND A DRY RUN UNTIL TOLD. The setting (``app_settings`` key
:data:`SETTING_KEY`) is ``{"older_than_days": n|null, "dry_run": true|false}``. With no
``older_than_days`` the tick does nothing. With ``dry_run`` (the default) it only records what it
WOULD delete -- groups and bytes per scope -- under :data:`LAST_RUN_KEY`, which the admin reads before
turning ``dry_run`` off. Deleting goes through the purge's own object step (``_run_object_kinds``),
which re-plans and deletes only what is still orphaned.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from ada.config import logger

from . import db as db_module
from .db import db_purge as dp

__all__ = [
    "LAST_RUN_KEY",
    "SETTING_KEY",
    "get_staging_retention",
    "parse_staging_retention",
    "set_staging_retention",
    "staging_retention_loop",
    "staging_retention_tick",
]

SETTING_KEY = "staging_retention"
LAST_RUN_KEY = "staging_retention.last_run"
TICK_S = 3600.0
EVERY = timedelta(hours=24)


def parse_staging_retention(body: Any) -> dict:
    """``{older_than_days: int >= 1 | None, dry_run: bool}`` checked. ``dry_run`` defaults to True:
    deleting has to be asked for by name."""
    if not isinstance(body, dict):
        raise ValueError("body: {older_than_days: days|null, dry_run: true|false}")
    days = body.get("older_than_days")
    if days is not None:
        if isinstance(days, bool):
            raise ValueError("'older_than_days' is a whole number of days")
        try:
            days = int(days)
        except (TypeError, ValueError) as exc:
            raise ValueError("'older_than_days' is a whole number of days") from exc
        if days < 1:
            raise ValueError("'older_than_days' is at least 1")
    dry_run = body.get("dry_run", True)
    if not isinstance(dry_run, bool):
        raise ValueError("'dry_run' is true or false")
    return {"older_than_days": days, "dry_run": dry_run}


def _loads(v: Any) -> Any:
    if isinstance(v, str):
        try:
            return json.loads(v)
        except ValueError:
            return None
    return v


async def get_staging_retention(pool) -> dict:
    raw = _loads(await db_module.get_setting(pool, SETTING_KEY))
    try:
        return parse_staging_retention(raw if isinstance(raw, dict) else {})
    except ValueError:
        return {"older_than_days": None, "dry_run": True}


async def set_staging_retention(pool, body: Any, *, updated_by: Optional[str]) -> dict:
    value = parse_staging_retention(body)
    await db_module.set_setting(pool, SETTING_KEY, json.dumps(value), updated_by=updated_by)
    return value


async def get_last_run(pool) -> Optional[dict]:
    v = _loads(await db_module.get_setting(pool, LAST_RUN_KEY))
    return v if isinstance(v, dict) else None


def _due(last: Optional[dict], now: datetime) -> bool:
    try:
        at = datetime.fromisoformat(str((last or {}).get("at")))
    except ValueError:
        return True
    return now - at >= EVERY


async def staging_retention_tick(
    pool, storage, *, now: Optional[datetime] = None, force: bool = False
) -> Optional[dict]:
    """One tick: plan (and, unless ``dry_run``, delete) the orphaned staging older than the setting.
    Returns what was recorded, or None when off or not due."""
    now = now or datetime.now(timezone.utc)
    setting = await get_staging_retention(pool)
    if not setting["older_than_days"]:
        return None
    if not force and not _due(await get_last_run(pool), now):
        return None
    spec = dp.parse_spec({"kinds": ["staging"], "older_than_days": setting["older_than_days"]})
    plan = await dp.plan_purge(pool, storage, spec, now=now)
    part = plan.get("staging") or {"items": [], "protected": []}
    record: dict[str, Any] = {
        "at": now.isoformat(),
        "dry_run": setting["dry_run"],
        "older_than_days": setting["older_than_days"],
        "orphaned_groups": len(part["items"]),
        "orphaned_bytes": sum(int(i.get("bytes") or 0) for i in part["items"]),
        "kept_groups": len(part["protected"]),
        "kept_bytes": sum(int(i.get("bytes") or 0) for i in part["protected"]),
    }
    if not setting["dry_run"] and part["items"]:
        await dp._run_object_kinds(pool, storage, spec, plan)
        # The object step leaves what it deleted as the part's items, beside what it skipped.
        record["deleted_groups"] = len(part["items"])
        record["deleted_bytes"] = sum(int(i.get("bytes") or 0) for i in part["items"])
        record["skipped_groups"] = len(part.get("skipped") or ())
        record["errors"] = list(part.get("errors") or ())[:20]
    await db_module.set_setting(pool, LAST_RUN_KEY, json.dumps(record), updated_by="staging-retention")
    logger.info(
        "staging retention: %s %d orphaned group(s), %d bytes (%d kept)",
        "would delete" if setting["dry_run"] else "deleted",
        record["orphaned_groups"],
        record["orphaned_bytes"],
        record["kept_groups"],
    )
    return record


async def staging_retention_loop(pool, storage) -> None:
    """Background task (app lifespan): :func:`staging_retention_tick` every hour, acting once a day.
    Idle unless an admin set ``older_than_days``. Only ``CancelledError`` exits."""
    while True:
        try:
            await asyncio.sleep(TICK_S)
            await staging_retention_tick(pool, storage)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.exception("staging retention: tick failed")
