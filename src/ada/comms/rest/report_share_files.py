"""How the files a reporter shares reach their place (:mod:`.report_share` says what that place is).

A stored file is copied inside storage. One from the reporter's disk is sent straight to storage by a
short-lived link that can only write one random key under ``report_copies_incoming/``, which nothing reads;
once it is complete the server copies it in. A store without links takes it as a stream through the server.

:func:`start` never raises and never refuses the report it belongs to: it answers for each file what became of
it. Nothing the browser says is believed: the server asks whether the user may read the file, whether it is
there, and how large the copy in storage is."""

from __future__ import annotations

import asyncio
import contextlib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import AsyncIterator

from fastapi import HTTPException

from ada.config import logger

from . import db as db_module
from . import pending_uploads, report_share
from .converters.keys import is_hidden_key
from .scope import Scope, can_access
from .storage import InvalidKey, ShareEnded, Storage, check_key

#: More entries than this in one ``share`` are not read; far fewer can be shared.
WISHES_MAX = 100
#: How long a file from disk may take to begin, and one sent by a link to be completed.
UPLOAD_TIME = timedelta(hours=2)
#: A copy that isn't there after this long has lost its server.
COPY_TIME = timedelta(hours=1)
#: A file that a server is at work on: its deadline is moved to ALIVE from now, every MOVE_EVERY. A server that
#: dies stops that. MOST after the report no file is waited for any more.
ALIVE = timedelta(minutes=10)
MOVE_EVERY = timedelta(minutes=1)
MOST = timedelta(hours=24)
#: How long storage has to say whether a file is there.
HEAD_TIMEOUT_S = 10.0

_EXT = re.compile(r"[a-z0-9]{1,16}")


def clock() -> datetime:
    return datetime.now(timezone.utc)


class Refused(Exception):
    """A file that isn't shared; ``reason`` is what the answer and the row say."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass
class Started:
    #: Per wanted file: ``{model, id, state, reason, upload}``.
    answers: list[dict] = field(default_factory=list)
    #: ``(file, scope, key)`` of what :func:`copy_stored` is to copy, after the answer is sent.
    copies: list[tuple[dict, Scope, str]] = field(default_factory=list)


def _answer(file: dict, upload: dict | None = None) -> dict:
    keys = ("id", "state", "reason")
    return {"model": file["model_index"], **{k: file.get(k) for k in keys}, "upload": upload}


def wishes(share) -> list[dict]:
    """What a report asks to share: the entries of its ``share``. None for anything but a list, and an entry
    that is no object stays, as one that names no file."""
    return [w if isinstance(w, dict) else {} for w in share[:WISHES_MAX]] if isinstance(share, list) else []


async def start(ctx, pool, user, report_id: str, models: list[dict], share, *, now: datetime | None = None) -> Started:
    """Share what ``share`` names (``[{"model": <index in models>, "size"?}]``) of the report's ``models``
    (``{kind, path, scope?}``, as the browser gave them) with the admins."""
    wanted = wishes(share)
    if not wanted:
        return Started()
    try:
        return await _start(ctx, pool, user, report_id, models, wanted, now or datetime.now(timezone.utc))
    except Exception as exc:  # noqa: BLE001 - the report is stored and stays; its sharing failed
        logger.warning("report share %s: sharing failed (%s)", report_id, type(exc).__name__)
        return Started([_failed(w, "storage_error") for w in wanted])


def _failed(entry: dict, reason: str) -> dict:
    index = entry.get("model")
    return {
        "model": index if type(index) is int else None,
        "id": None,
        "state": "failed",
        "reason": reason,
        "upload": None,
    }


async def _start(ctx, pool, user, report_id, models, wanted, now) -> Started:
    if pool is None or not (settings := await report_share.settings(pool))["enabled"]:
        return Started([_failed(w, "off") for w in wanted])
    refused, rows, sources = [], [], {}
    for entry in wanted:
        index = entry.get("model")
        if type(index) is not int or not 0 <= index < len(models) or any(r["model_index"] == index for r in rows):
            refused.append(_failed(entry, "not_a_file"))
            continue
        if len(rows) >= report_share.MAX_FILES:
            refused.append(_failed(entry, "too_many"))
            continue
        ref = models[index]
        name = re.split(r"[/\\]", ref["path"].rstrip("/\\"))[-1][:255] or "file"
        ext = name.rpartition(".")[2].lower() if "." in name else ""
        row = {"id": str(uuid.uuid4()), "model_index": index, "name": name, "ext": ext, "source": "stored"}
        try:
            if ref["kind"] == "stored":
                row |= {"state": "copying", "deadline": now + COPY_TIME}
                scope, key, head = await _stored_file(ctx, pool, user, ref)
                sources[row["id"]] = (scope, key)
                row |= {"reserved_bytes": head["size"], "source_version": head}
            elif ref["kind"] == "local":
                row |= {"state": "uploading", "source": "upload", "deadline": now + UPLOAD_TIME}
                await _check_type(ctx, name)
                size = entry.get("size")
                if type(size) is not int or not 0 < size < 2**53:
                    raise Refused("not_a_file")
                row |= {"reserved_bytes": size, "incoming_key": uuid.uuid4().hex}
            else:
                raise Refused("not_a_file")
        except Refused as exc:
            row |= {"state": "failed", "reason": exc.reason, "ext": ext if _EXT.fullmatch(ext) else ""}
        rows.append(row)
    out = Started(refused)
    if not rows:
        return out
    await report_share.measure(ctx.storage, pool)
    rows = await db_module.insert_report_share(
        pool,
        report_id,
        expires_at=now + report_share.MAX_AGE,
        files=rows,
        max_bytes=settings["max_bytes"],
        total_bytes=settings["total_bytes"],
    )
    for row in rows:
        upload = None
        if row["state"] == "copying":
            out.copies.append((row, *sources[row["id"]]))
        elif row["state"] == "uploading":
            try:
                upload = await _upload_target(ctx.storage, pool, report_id, row)
            except Exception as exc:  # noqa: BLE001 - this file only
                logger.warning("report share %s: no upload link (%s)", report_id, type(exc).__name__)
                await db_module.fail_report_share_file(pool, row["id"], reason="storage_error")
                row |= {"state": "failed", "reason": "storage_error"}
        out.answers.append(_answer(row, upload))
    out.answers.sort(key=lambda a: -1 if a["model"] is None else a["model"])
    return out


async def _check_type(ctx, key: str) -> None:
    from .routes.deps import is_accepted_source

    ext = key.rpartition(".")[2].lower()
    if not _EXT.fullmatch(ext) or not await is_accepted_source(ctx.queue, ctx.worker_registry, key):
        raise Refused("type")


async def _stored_file(ctx, pool, user, ref: dict) -> tuple[Scope, str, dict]:
    """The file a reference names, if this user may read it now and it is there. No access and no file are
    one answer. The server's own files, some with rules of their own, are no models to share."""
    from .routes.deps import parse_scope, resolve_project_scope

    key = ref["path"].lstrip("/")
    try:
        check_key(key)
        scope = await resolve_project_scope(pool, parse_scope(str(ref.get("scope") or ""), user))
    except (HTTPException, InvalidKey):
        raise Refused("not_found") from None
    if not await can_access(user, scope, pool):
        raise Refused("not_found")
    if is_hidden_key(key):
        raise Refused("type")
    await _check_type(ctx, key)
    if pending_uploads.get(scope, key) is not None:
        raise Refused("not_found")
    try:
        head = await asyncio.wait_for(ctx.storage.head(scope, key), HEAD_TIMEOUT_S)
    except Exception:  # noqa: BLE001 - this file only
        raise Refused("storage_error") from None
    if head is None:
        raise Refused("not_found")
    if head["size"] <= 0:
        raise Refused("not_a_file")
    return scope, key, head


async def _upload_target(storage: Storage, pool, report_id: str, row: dict) -> dict:
    own = f"/api/feedback/{report_id}/share/files/{row['id']}"
    if not storage.supports_presigned_uploads:
        return {"via": "stream", "method": "PUT", "url": own, "expires_in": int(UPLOAD_TIME.total_seconds())}
    scope = Scope.report_incoming(await db_module.report_share_instance(pool))
    url = await storage.presigned_put_url(scope, row["incoming_key"], expires_in_seconds=report_share.LINK_SECONDS)
    return {
        "via": "direct",
        "method": "PUT",
        "url": url,
        "expires_in": report_share.LINK_SECONDS,
        "complete": f"{own}/complete",
    }


# ── Into the report's folder ─────────────────────────────────────────────────────────────────────


async def _move_deadline(pool, file: dict) -> bool:
    """Say that ``file``, whose ``deadline`` this server holds, is still worked on. False when it isn't this
    server's any more, or its time is over."""
    now = clock()
    moved = await db_module.move_report_share_deadline(
        pool, file["id"], held=file["deadline"], now=now, until=now + ALIVE, most=MOST
    )
    if moved is not None:
        file["deadline"] = moved
    return moved is not None


@contextlib.asynccontextmanager
async def _kept_alive(pool, files: list[dict]):
    """Move the deadlines of ``files`` on while storage copies them, those that wait for their turn too."""

    async def beat() -> None:
        while True:
            await asyncio.sleep(MOVE_EVERY.total_seconds())
            for file in files:
                try:
                    await _move_deadline(pool, file)
                except Exception as exc:  # noqa: BLE001 - the next one is long before the deadline
                    logger.warning("report share: a deadline is not moved (%s)", type(exc).__name__)

    task = asyncio.create_task(beat())
    try:
        yield
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def copy_stored(ctx, pool, report_id: str, copies: list[tuple[dict, Scope, str]]) -> None:
    """Copy the stored files of a new share, one after another. Runs after the answer; never raises."""
    async with _kept_alive(pool, [file for file, _, _ in copies]):
        for file, scope, key in copies:
            await _bring_in(
                ctx.storage,
                pool,
                report_id,
                file,
                lambda to, k, s=scope, n=key: ctx.storage.copy(s, n, to, k, overwrite=True),
            )


async def take_uploaded(ctx, pool, report_id: str, file: dict) -> None:
    """Copy a claimed upload from where its link put it, and empty that place. Never raises."""
    incoming = Scope.report_incoming(await db_module.report_share_instance(pool))
    key = file["incoming_key"]
    async with _kept_alive(pool, [file]):
        await _bring_in(
            ctx.storage, pool, report_id, file, lambda to, k: ctx.storage.copy(incoming, key, to, k, overwrite=True)
        )
    await ctx.storage.delete_many(incoming, [key])


async def take_stream(ctx, pool, report_id: str, file: dict, chunks: AsyncIterator[bytes]) -> bool:
    """Store a claimed upload as it comes in, up to the size that was announced. False when it broke off
    on the way and can be sent again. ``file["deadline"]`` is the claim's, and moves on while bytes arrive;
    where that fails, because the sharing ended or the file was given up, the upload stops."""
    broken: list[BaseException] = []

    async def go_on() -> None:
        try:
            if await _move_deadline(pool, file):
                return
            share = await db_module.get_report_share(pool, report_id)
        except Exception as exc:  # noqa: BLE001 - the next try is long before the deadline
            logger.warning("report share %s: a deadline is not moved (%s)", report_id, type(exc).__name__)
            return
        if share is None or share["ended_at"] is not None or share["expires_at"] <= clock():
            raise ShareEnded("the file is no longer shared")
        raise Refused("timed_out")

    async def bounded():
        seen, moved = 0, clock()
        try:
            async for chunk in chunks:
                seen += len(chunk)
                if seen > file["reserved_bytes"]:
                    raise Refused("too_large")
                if clock() - moved >= MOVE_EVERY:
                    await go_on()
                    moved = clock()
                yield chunk
        except (Refused, ShareEnded):
            raise
        except BaseException as exc:
            broken.append(exc)
            raise

    async def write(to: Scope, key: str) -> None:
        await ctx.storage.put_stream(to, key, bounded())

    def given_back(_exc) -> bool:
        return bool(broken)

    return await _bring_in(ctx.storage, pool, report_id, file, write, given_back=given_back)


async def _bring_in(
    storage: Storage, pool, report_id: str, file: dict, write, *, given_back=lambda _exc: False
) -> bool:
    """Write one file into the report's folder and settle its row by what storage then holds. The size is
    read from the copy, which no upload link can change any more. False only for ``given_back``."""
    key, reason, scope = report_share.file_key(file), None, None
    try:
        if not await report_share.write_marker(storage, pool, report_id):
            return True  # ended meanwhile
        scope = await report_share.scope_of(pool, report_id)
        await write(scope, key)
        held = await storage.head(scope, key)
        if held is None:
            reason = "storage_error"
        elif held["size"] <= 0:
            reason = "not_a_file"
        elif held["size"] > file["reserved_bytes"]:
            reason = "too_large"
        elif await db_module.finish_report_share_file(pool, file["id"], size=held["size"]):
            return True
        else:
            # The sharing ended, or the file was settled meanwhile: as shared, and then the copy stays.
            share = await db_module.get_report_share(pool, report_id)
            if share is not None and share["ended_at"] is None:
                if any(f["id"] == file["id"] and f["state"] == "shared" for f in share["files"]):
                    return True
    except ShareEnded:
        return True
    except Exception as exc:  # noqa: BLE001 - this file only
        if given_back(exc):
            return False
        reason = (
            exc.reason
            if isinstance(exc, Refused)
            else "not_found" if isinstance(exc, FileNotFoundError) else "storage_error"
        )
        logger.warning("report share %s: a file was not stored (%s)", report_id, type(exc).__name__)
    try:
        if scope is not None:
            await storage.delete_many(scope, [key])
        if reason is not None:
            await db_module.fail_report_share_file(pool, file["id"], reason=reason)
    except Exception as exc:  # noqa: BLE001 - it is overdue later, and settled then
        logger.warning("report share %s: a file is not settled (%s)", report_id, type(exc).__name__)
    return True


async def settle_overdue(storage: Storage, pool, file: dict) -> None:
    """Decide on an overdue ``file``, unless whoever works on it has moved its deadline on meanwhile: shared when the whole copy is there after all (its server ended
    between storing it and saying so), else failed. The copy itself is never deleted here: where a second
    server runs on a copy of this database, it may be one the other server has finished."""
    scope = await report_share.scope_of(pool, file["report_id"])
    held = await storage.head(scope, report_share.file_key(file))
    if held is not None and 0 < held["size"] <= file["reserved_bytes"]:
        await db_module.finish_report_share_file(pool, file["id"], size=held["size"], held=file["deadline"])
    else:
        await db_module.fail_report_share_file(pool, file["id"], reason="timed_out", held=file["deadline"])
