"""The background job that ends the sharing of files in time and clears storage after it.

Every server process runs it. Each piece of work is claimed in the database or can be done twice without
harm, and all of it starts from what the database and storage hold, so a process that dies halfway leaves
nothing that the next round does not take up. Whether files can be shared at present plays no part.

* A share ends 180 days after the report was sent, or 30 days after its issue was closed. The issue is read
  once a day and only a fresh answer ends a share: a tracker that can't be read, or that has another issue
  under the number, leaves the 180 days.
* Ended shares whose bytes are not deleted yet, and files that never arrived.
* Folders and uploads nobody answers for. Several servers may share a store, and one may run on a copy of
  another's database, with the same instance id and without the other's newer reports. So a folder is only
  deleted when its report is known here and has ended; or, unknown, when the latest end in its marker has
  passed; or, in this server's own part of the store and without a marker, when everything in it is older
  than a day."""

from __future__ import annotations

import asyncio
import json
import re
from datetime import datetime, timedelta, timezone

from ada.config import logger

from . import db as db_module
from . import report_share, report_share_files
from .scope import Scope
from .storage import SHARE_MARKER, FileEntry, Storage

TICK_S = 60.0
SWEEP_EVERY = timedelta(hours=1)
ISSUE_EVERY = timedelta(days=1)
#: How long a claimed deletion is left to whoever claimed it.
PURGE_CLAIM = timedelta(minutes=10)
#: Unknown and without a word on its end: only when nothing was written there for this long. Longer than an
#: upload can take.
UNKNOWN_AGE = timedelta(days=1)

_UUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")


async def loop(ctx, pool) -> None:
    """The background task (app lifespan). Only ``CancelledError`` ends it."""
    swept: datetime | None = None
    while True:
        await asyncio.sleep(TICK_S)
        now = datetime.now(timezone.utc)
        due = swept is None or now - swept >= SWEEP_EVERY
        await tick(ctx.storage, ctx.jobs, pool, now=now, sweeping=due)
        if due:
            swept = now


async def tick(storage: Storage, jobs, pool, *, now: datetime, sweeping: bool = True, client=None) -> None:
    """One round. A part that fails is logged and leaves the others to their work."""
    parts = [
        ("expired", _end_expired(storage, jobs, pool, now)),
        ("issues", _read_issues(storage, jobs, pool, now, client)),
        ("deletions", _purge_due(storage, jobs, pool, now)),
        ("overdue files", _settle_overdue(storage, pool, now)),
    ]
    if sweeping:
        parts.append(("sweep", sweep(storage, pool, now=now)))
    for name, part in parts:
        try:
            await part
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            logger.warning("report shares: %s failed (%s)", name, type(exc).__name__)


async def _end_expired(storage, jobs, pool, now) -> None:
    for report_id in await db_module.report_shares_expired(pool, now):
        await report_share.end_share(storage, jobs, pool, report_id, by=None, reason="expired")


async def _purge_due(storage, jobs, pool, now) -> None:
    for report_id in await db_module.claim_report_share_purges(pool, now, until=now + PURGE_CLAIM):
        share = await db_module.get_report_share(pool, report_id)
        await report_share.purge(storage, jobs, pool, share, now=now)


async def _settle_overdue(storage, pool, now) -> None:
    for file in await db_module.report_share_files_overdue(pool, now):
        await report_share_files.settle_overdue(storage, pool, file)


# ── The issue ────────────────────────────────────────────────────────────────────────────────────


def _time(text) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return at if at.tzinfo is not None else at.replace(tzinfo=timezone.utc)


async def _read_issues(storage, jobs, pool, now, client=None) -> None:
    from .routes.admin_audit_perf import load_issue_target_config

    if client is None:
        cfg = await load_issue_target_config(pool)
        if cfg is None:
            return
        from . import issue_client

        client = issue_client.build_client(cfg["kind"], repo=cfg["repo"], token=cfg["token"], base_url=cfg["base_url"])
    for share in await db_module.claim_report_share_issue_checks(pool, now, before=now - ISSUE_EVERY):
        report_id = share["report_id"]
        try:
            issue = await client.get_issue(share["issue_number"])
        except Exception as exc:  # noqa: BLE001 - unreadable: the 180 days remain
            logger.info("report share %s: its issue can't be read (%s)", report_id, type(exc).__name__)
            continue
        if issue.html_url != share["issue_url"]:
            logger.info("report share %s: the tracker has another issue under its number", report_id)
            continue
        if issue.state != "closed":
            await db_module.set_report_share_issue_closed(pool, report_id, None)
            continue
        # A forge that doesn't say when: from the first time it was seen closed.
        closed = min(_time(issue.closed_at) or share["issue_closed_at"] or now, now)
        await db_module.set_report_share_issue_closed(pool, report_id, closed)
        if closed + report_share.AFTER_CLOSING <= now:
            await report_share.end_share(storage, jobs, pool, report_id, by=None, reason="issue_closed")


# ── Storage ──────────────────────────────────────────────────────────────────────────────────────


def _older(entries: list[FileEntry], now: datetime) -> bool:
    """Whether everything was written more than a day ago. A time storage doesn't tell is no proof."""
    written = [_time(e.last_modified) for e in entries]
    return all(at is not None and at <= now - UNKNOWN_AGE for at in written)


async def _marker_end(storage: Storage, scope: Scope) -> datetime | None:
    """The latest end the folder's marker names; None for one that names none."""
    try:
        return _time(json.loads(await storage.get_bytes(scope, SHARE_MARKER))["ends"])
    except (ValueError, KeyError, TypeError):
        return None


async def sweep(storage: Storage, pool, *, now: datetime) -> dict:
    """Delete the folders and uploads nobody answers for; ``{objects, bytes}`` of what was deleted."""
    instance = await db_module.report_share_instance(pool)
    # Listed before the database is asked: a report that is new since is then known, not a leftover.
    entries = await storage.list_report_copies()
    arrived = await storage.list_report_copies(incoming=True)
    known = await db_module.report_share_folders(pool)
    uploads = await db_module.report_share_uploads(pool)
    found = {"objects": 0, "bytes": 0}

    folders: dict[tuple[str, str], list[FileEntry]] = {}
    for entry in entries:
        owner, report_id, key = (*entry.key.split("/", 2), "", "")[:3]
        if key and _UUID.fullmatch(owner) and _UUID.fullmatch(report_id):
            folders.setdefault((owner, report_id), []).append(FileEntry(key, entry.size, entry.last_modified))
    for (owner, report_id), held in folders.items():
        scope = Scope.report(owner, report_id)
        try:
            if owner == instance and report_id in known:
                over = known[report_id]["ended"]
            elif any(e.key == SHARE_MARKER for e in held):
                end = await _marker_end(storage, scope)
                over = end is not None and end <= now
            else:
                over = owner == instance and _older(held, now)
            if over:
                _count(found, held)
                await report_share.empty_folder(storage, scope)
        except Exception as exc:  # noqa: BLE001 - one folder; the next round tries again
            logger.warning("report shares: a folder can't be cleared (%s)", type(exc).__name__)

    for entry in arrived:
        owner, _, key = entry.key.partition("/")
        if not key or not _UUID.fullmatch(owner):
            continue
        waiting = uploads.get(key) if owner == instance else None
        # An upload has no marker, but its link ends within hours: a day old, it is nobody's.
        if waiting is False or (waiting is None and _older([entry], now)):
            _count(found, [entry])
            await storage.delete_many(Scope.report_incoming(owner), [key])

    if found["objects"]:
        logger.info("report shares: %d objects without a sharing deleted, %d bytes", found["objects"], found["bytes"])
    await report_share.measure(storage, pool)
    return found


def _count(found: dict, entries: list[FileEntry]) -> None:
    found["objects"] += len(entries)
    found["bytes"] += sum(e.size for e in entries)
