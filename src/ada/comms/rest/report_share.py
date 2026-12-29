"""Copies of models a reporter shares with the server's admins.

A report (``issue_reports``) can carry copies of the files it is about. They are the reporter's to give
and to take back:

* **Who reads them**: the reporter and the admins, while they are shared; nobody else, and no other access
  comes with it. The database is asked for every read (:func:`ada.comms.rest.scope.can_access`,
  :mod:`.routes.report_scope`), and every opening is recorded.
* **Where they lie**: ``report_copies/<instance>/<report id>/<file id>.<ext>``, with everything converted
  from them under ``_derived/`` in the same folder. Uploads arrive under ``report_copies_incoming/``, which
  nothing reads. Neither is a scope a URL, an audit row or a listing can name. The file's own name is kept
  in the database only.
* **The end**: :func:`end_share` first commits ``ended_at``, which refuses every read, then deletes the
  marker, which makes every write still under way remove itself (``Storage._still_shared``), then
  cancels the conversions and deletes the bytes. What fails is tried again (``purge_next_at``); every step
  can be repeated, by several processes at once.

How the files get there is :mod:`.report_share_files`; what ends and clears them in time
:mod:`.report_share_sweep`.
"""

from __future__ import annotations

import asyncio
import json
from datetime import datetime, timedelta, timezone

from ada.config import logger

from . import db as db_module
from .scope import Scope
from .storage import SHARE_MARKER, Storage

#: A copy ends at the latest this long after the report was sent.
MAX_AGE = timedelta(days=180)
#: How long after its report's issue was closed a sharing goes on.
AFTER_CLOSING = timedelta(days=30)
#: How long one opening of a copy lasts. A page left open longer opens it again.
OPEN_SECONDS = 12 * 3600
#: How long an upload link works.
LINK_SECONDS = 15 * 60
#: When a deletion that failed is tried again.
PURGE_RETRY = timedelta(minutes=5)

#: How long a queue has to take a cancel.
CANCEL_TIMEOUT_S = 10.0

#: The admin's settings (``app_settings``), beside the Feedback panel's own.
ENABLED_SETTING = "feedback.share.enabled"
MAX_BYTES_SETTING = "feedback.share.max_bytes"
TOTAL_BYTES_SETTING = "feedback.share.total_bytes"
#: The files of one report together, and all copies with what was converted from them, unless an admin says
#: otherwise.
MAX_BYTES = 2 * 1024**3
TOTAL_BYTES = 50 * 1024**3
#: The most an admin can allow one report: what an S3 store copies and takes in a single request.
MAX_BYTES_LIMIT = 5 * 1024**3
#: Files one report can share.
MAX_FILES = 10

#: How a copy can be looked at: in the viewer, only after a conversion to GLB, or not at all.
OPENS_VIEWER, OPENS_GLB, OPENS_NOT = "viewer", "glb", "download"


def file_key(file: dict) -> str:
    """The storage key of a shared file inside its report's folder: ids only, never its name."""
    return f"{file['id']}.{file['ext']}" if file["ext"] else str(file["id"])


def is_key_of(file_key_: str, key: str) -> bool:
    """Whether ``key`` is the shared file itself or something converted from it."""
    return key == file_key_ or key.startswith(f"_derived/{file_key_}.")


def how_it_opens(ext: str) -> str:
    """What the page can offer for a file of this type, so that it needn't know the formats."""
    from .converter import is_fea_artefact_source, supported_targets_for

    key = f"file.{ext.lower()}"
    if key.endswith(".glb"):
        return OPENS_VIEWER
    if "glb" not in supported_targets_for(key):
        return OPENS_NOT
    # The viewer streams these from routes that take no copy; their default conversion is a plain GLB.
    return OPENS_GLB if is_fea_artefact_source(key) else OPENS_VIEWER


async def scope_of(pool, report_id: str) -> Scope:
    return Scope.report(await db_module.report_share_instance(pool), report_id)


async def write_marker(storage: Storage, pool, report_id: str) -> bool:
    """Open the report's folder for writing. False when the sharing has ended: an end that ran before the
    marker was there had nothing to delete, so it is looked for once more afterwards.

    The marker holds the latest end, for a server that finds the folder and doesn't know the report."""
    share = await db_module.get_report_share(pool, report_id)
    if share is None or share["ended_at"] is not None:
        return False
    scope = await scope_of(pool, report_id)
    await storage.put_bytes(scope, SHARE_MARKER, json.dumps({"ends": share["expires_at"].isoformat()}).encode())
    share = await db_module.get_report_share(pool, report_id)
    if share is None or share["ended_at"] is not None:
        await storage.delete_many(scope, [SHARE_MARKER])
        return False
    return True


async def end_share(storage: Storage, jobs, pool, report_id: str, *, by: str | None, reason: str) -> bool:
    """End the sharing of ``report_id`` and delete its bytes. False when it had ended before; what is left
    of the deletion is then tried again."""
    ended = await db_module.end_report_share(pool, report_id, by=by, reason=reason)
    share = await db_module.get_report_share(pool, report_id)
    if share is not None and share["ended_at"] is not None and share["purge_next_at"] is not None:
        await purge(storage, jobs, pool, share)
    return ended


async def purge(storage: Storage, jobs, pool, share: dict, *, now: datetime | None = None) -> bool:
    """Delete everything an ended share left in storage and cancel its conversions; whether the bytes are
    gone. Storage never raises here: what failed is recorded with the time of the next attempt, and reads
    are refused either way."""
    now = now or datetime.now(timezone.utc)
    report_id = share["report_id"]
    gone, problems = await _delete_bytes(storage, jobs, pool, share)
    if problems:
        error = "; ".join(problems)[:500]
        logger.warning("report share %s: %s; it is tried again", report_id, error)
        await db_module.set_report_share_purged(pool, report_id, gone=gone, error=error, retry_at=now + PURGE_RETRY)
        return gone
    # An upload link can't be taken back: once the last one has run out, its place is emptied again.
    link_end = share["created_at"] + timedelta(seconds=LINK_SECONDS)
    links = [max(f["deadline"] or link_end, link_end) for f in share["files"] if f["incoming_key"]]
    retry_at = max((end for end in links if end > now), default=None)
    await db_module.set_report_share_purged(pool, report_id, gone=True, retry_at=retry_at)
    return True


async def _delete_bytes(storage: Storage, jobs, pool, share: dict) -> tuple[bool, list[str]]:
    """Whether every byte is gone, and what failed. No step waits for another one's success: a queue that
    is away keeps no copy alive, and the marker, gone first, makes a late result remove itself."""
    instance = await db_module.report_share_instance(pool)
    scope = Scope.report(instance, share["report_id"])
    problems: list[str] = []

    async def step(what: str, work) -> bool:
        try:
            left = await work
        except Exception as exc:  # noqa: BLE001 - recorded, and tried again
            left = type(exc).__name__
        if left:
            problems.append(f"{what}: {left}")
        return not left

    async def marker():
        return "not deleted" if await storage.delete_many(scope, [SHARE_MARKER]) else None

    async def incoming():
        keys = [f["incoming_key"] for f in share["files"] if f["incoming_key"]]
        left = await storage.delete_many(Scope.report_incoming(instance), keys) if keys else []
        return f"{len(left)} left" if left else None

    async def conversions():
        # Read again: one noted just before the end is in no older copy of the row.
        current = await db_module.get_report_share(pool, share["report_id"])
        done = await asyncio.gather(*(_cancelled(jobs, j) for j in (current["job_ids"] if current else ())))
        return f"{done.count(False)} not cancelled" if False in done else None

    await step("marker", marker())
    _, *bytes_gone = await asyncio.gather(
        step("conversions", conversions()), step("uploads", incoming()), step("files", empty_folder(storage, scope))
    )
    return all(bytes_gone), problems


async def empty_folder(storage: Storage, scope: Scope) -> str | None:
    """Delete the folder's marker and then everything in it, listed again until nothing is left; what is
    left after three rounds, in words."""
    await storage.delete_many(scope, [SHARE_MARKER])
    for _ in range(3):
        keys = [entry.key for entry in await storage.list(scope)]
        if not keys:
            return None
        await storage.delete_many(scope, keys)
    left = await storage.list(scope)
    return f"{len(left)} left" if left else None


async def _cancelled(jobs, job_id: str) -> bool:
    """Whether the conversion is over or told to stop. A transport answers False both for a job that had
    ended and for a queue that is away, so its state is asked for then."""
    from .local_jobs import ACTIVE_STATUSES

    async def ask() -> bool:
        if await jobs.cancel(job_id):
            return True
        state = await jobs.status(job_id)
        return state is None or state.status not in ACTIVE_STATUSES

    try:
        return await asyncio.wait_for(ask(), CANCEL_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - tried again with the deletion
        return False


# ── The switch and the limits ────────────────────────────────────────────────────────────────────


async def settings(pool) -> dict:
    """The admin's settings: ``{enabled, max_bytes, total_bytes}``. Off until switched on."""
    out: dict = {"enabled": (await db_module.get_setting(pool, ENABLED_SETTING) or "") == "true"}
    for name, key, default in (
        ("max_bytes", MAX_BYTES_SETTING, MAX_BYTES),
        ("total_bytes", TOTAL_BYTES_SETTING, TOTAL_BYTES),
    ):
        raw = await db_module.get_setting(pool, key)
        out[name] = int(raw) if raw and raw.isdecimal() else default
    return out


async def public_config(pool, storage: Storage) -> dict:
    """What the form is told: whether files can be shared, else why not (``no_database``, ``off``,
    ``full``), how large they may be together, how one from disk is sent (``direct`` to storage, or as
    a ``stream`` through the server), and how many days a copy is kept: ``after_closing`` of the report's
    issue, and ``at_most`` after the report was sent."""
    if pool is None:
        return {"enabled": False, "reason": "no_database"}
    have = await settings(pool)
    if not have["enabled"]:
        return {"enabled": False, "reason": "off"}
    full = await db_module.report_share_bytes(pool) >= have["total_bytes"]
    return {
        "enabled": not full,
        "reason": "full" if full else None,
        "max_bytes": have["max_bytes"],
        "max_files": MAX_FILES,
        "upload": "direct" if storage.supports_presigned_uploads else "stream",
        "kept_days": {"after_closing": AFTER_CLOSING.days, "at_most": MAX_AGE.days},
    }


async def measure(storage: Storage, pool, entries=None) -> None:
    """Record what storage holds beside the files themselves (conversions, their logs), report by report."""
    instance = await db_module.report_share_instance(pool)
    folders = await db_module.report_share_folders(pool)
    sizes: dict[str, int] = {}
    for entry in await storage.list_report_copies() if entries is None else entries:
        owner, _, rest = entry.key.partition("/")
        report_id, _, key = rest.partition("/")
        if owner == instance and report_id in folders and key not in folders[report_id]["keys"] | {SHARE_MARKER}:
            sizes[report_id] = sizes.get(report_id, 0) + entry.size
    await db_module.set_report_share_derived_bytes(pool, sizes)


async def room_left(storage: Storage, pool) -> bool:
    """Whether the copies of all reports, with everything converted from them, are under the total."""
    await measure(storage, pool)
    return await db_module.report_share_bytes(pool) < (await settings(pool))["total_bytes"]
