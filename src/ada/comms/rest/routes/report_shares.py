"""The files a reporter shared with the admins (what that means: :mod:`ada.comms.rest.report_share`).

* ``GET    /api/feedback/{id}/share`` -- what is shared, until when, why it ended, and how often others
  opened it and when last. For the reporter and the admins; a 404 for everybody else.
* ``DELETE /api/feedback/{id}/share`` -- end it, at any time, by the reporter or an admin. Can be repeated.
* ``POST   /api/feedback/{id}/share/files/{file}/open`` -- open a copy (``{"kind": "view" | "download"}``):
  recorded, and answered with the scope and key the viewer loads it from (:mod:`.report_scope`).
* ``PUT    /api/feedback/{id}/share/files/{file}`` -- the reporter's file from disk, streamed through the
  server; for a store that gives no upload links, or a browser that can't use one. It may take a day while
  bytes arrive. The answer is the file as it is then: 200 only when it is shared, 410 when the sharing
  ended, 413 too large, 503 storage failed, 409 given up; 400 when it broke off and can be sent again.
* ``POST   /api/feedback/{id}/share/files/{file}/complete`` -- the upload by link is done; the server copies it
  in (``copying``, then ``shared`` or ``failed`` in the first answer above).
* ``GET    /api/admin/issue-reports/{id}/share`` -- the same as the first, and who opened what, when.
* ``GET/PUT /api/admin/feedback/share-settings`` -- the switch and the two limits, and the bytes used.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import auth as auth_module
from .. import db as db_module
from .. import report_share, report_share_files, report_share_post
from ..auth import User
from ..scope import Scope
from .deps import RestContext, require_pool, rest_context
from .report_scope import wire

router = APIRouter()
admin_router = APIRouter()


def _uuid(value: str) -> str:
    try:
        return str(uuid.UUID(value))
    except ValueError:
        raise HTTPException(status_code=404, detail="no such shared file") from None


async def _share_for(pool, report_id: str, user: User) -> dict:
    """The share, for its reporter or an admin. Somebody else gets the answer an unknown report gives."""
    share = await db_module.get_report_share(pool, _uuid(report_id))
    if share is None or not share["files"] or not (user.is_admin or share["user_sub"] == user.sub):
        raise HTTPException(status_code=404, detail="nothing is shared with this report")
    return share


def _iso(value) -> str | None:
    return value.isoformat() if value is not None else None


def _file(f: dict, ended: bool) -> dict:
    return {
        "id": f["id"],
        "model": f["model_index"],
        "name": f["name"],
        "size": f["size"],
        "state": f["state"],
        "reason": f["reason"],
        "opens": None if ended or f["state"] != "shared" else report_share.how_it_opens(f["ext"]),
    }


def _end(share: dict) -> datetime:
    """When the sharing ends by itself, as things are: sooner once the report's issue was closed."""
    closed = share["issue_closed_at"]
    if closed is None:
        return share["expires_at"]
    return min(share["expires_at"], closed + report_share.AFTER_CLOSING)


def _over(share: dict) -> bool:
    """Past its latest end no read is answered, whether or not the job that records it has run."""
    return share["ended_at"] is not None or share["expires_at"] <= datetime.now(timezone.utc)


def summary(share: dict, states: dict[str, int]) -> dict:
    """What both pages say of a share: whether it goes on, how many of its files can be opened and how many
    are still on their way, when it ends by itself, and how it ended. ``states``: how many files are in each."""
    over = _over(share)
    there = 0 if over else states.get("shared", 0)
    waiting = 0 if over else states.get("copying", 0) + states.get("uploading", 0)
    by = None if share["ended_by"] is None else "reporter" if share["ended_by"] == share["user_sub"] else "admin"
    return {
        "shared": there + waiting > 0,
        "files_shared": there,
        "files_waiting": waiting,
        "expires_at": _iso(_end(share)),
        "ended_at": _iso(share["ended_at"]),
        "ended_by": by,
        "end_reason": share["end_reason"],
        "deleted": share["purged_at"] is not None,
    }


async def _payload(pool, share: dict) -> dict:
    states = [f["state"] for f in share["files"]]
    return {
        **summary(share, {state: states.count(state) for state in states}),
        "files": [_file(f, _over(share)) for f in share["files"]],
        "opened": await db_module.report_share_open_counts(pool, share["report_id"]),
    }


@router.get("/feedback/{report_id}/share")
async def get_share(report_id: str, request: Request, user: User = Depends(auth_module.current_user)) -> JSONResponse:
    pool = require_pool(request)
    return JSONResponse(await _payload(pool, await _share_for(pool, report_id, user)))


@router.delete("/feedback/{report_id}/share")
async def end_share(
    report_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    share = await _share_for(pool, report_id, user)
    await report_share.end_share(ctx.storage, ctx.jobs, pool, share["report_id"], by=user.sub, reason="withdrawn")
    background_tasks.add_task(report_share_post.post_when_settled, pool, ctx.storage, share["report_id"])
    return JSONResponse(await _payload(pool, await _share_for(pool, report_id, user)))


# ── From the reporter's disk ─────────────────────────────────────────────────────────────────────


async def _upload_of(pool, report_id: str, file_id: str, user: User) -> dict:
    """The upload, for the reporter alone, while its sharing goes on."""
    share = await _share_for(pool, report_id, user)
    file = next((f for f in share["files"] if f["id"] == _uuid(file_id)), None)
    if share["user_sub"] != user.sub or file is None or file["source"] != "upload":
        raise HTTPException(status_code=404, detail="no such upload")
    if share["ended_at"] is not None:
        raise HTTPException(status_code=410, detail="the file is no longer shared")
    return file


async def _claim(pool, file: dict, time: timedelta) -> dict:
    """The upload as this request's own, for ``time`` unless it says that it goes on."""
    now = report_share_files.clock()
    held = await db_module.claim_report_share_upload(pool, file["id"], now=now, until=now + time)
    if held is None:
        raise HTTPException(status_code=409, detail="the upload is over, or under way already")
    return {**file, "deadline": held}


#: What an upload that is not shared answers, by the file's ``reason``; 409 for any other.
_FAILED_STATUS = {"too_large": 413, "storage_error": 503}


async def _outcome(pool, file: dict, *, under_way: int) -> JSONResponse:
    """The file as it is now. A 200 only when it is shared; ``under_way`` is for one that isn't settled."""
    share = await db_module.get_report_share(pool, file["report_id"])
    now = next(f for f in share["files"] if f["id"] == file["id"])
    if _over(share):
        status = 410
    elif now["state"] == "failed":
        status = _FAILED_STATUS.get(now["reason"], 409)
    else:
        status = 200 if now["state"] == "shared" else under_way
    return JSONResponse(_file(now, _over(share)), status_code=status)


@router.put("/feedback/{report_id}/share/files/{file_id}")
async def upload_file(
    report_id: str,
    file_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    file = await _upload_of(pool, report_id, file_id, user)
    held = await _claim(pool, file, report_share_files.ALIVE)
    announced = request.headers.get("content-length", "")
    if announced.isdecimal() and int(announced) > file["reserved_bytes"]:
        # Before a byte is read: larger than what room was kept for.
        await db_module.fail_report_share_file(pool, file["id"], reason="too_large")
        background_tasks.add_task(report_share_post.post_when_settled, pool, ctx.storage, file["report_id"])
        return await _outcome(pool, file, under_way=503)
    settled = False
    try:
        settled = await report_share_files.take_stream(ctx, pool, file["report_id"], held, request.stream())
    finally:
        if not settled:
            await db_module.release_report_share_upload(
                pool,
                file["id"],
                held=held["deadline"],
                deadline=max(file["deadline"], report_share_files.clock() + report_share_files.ALIVE),
                most=report_share_files.MOST,
            )
    if not settled:
        raise HTTPException(status_code=400, detail="the upload broke off; send it again")
    background_tasks.add_task(report_share_post.post_when_settled, pool, ctx.storage, file["report_id"])
    return await _outcome(pool, file, under_way=503)


@router.post("/feedback/{report_id}/share/files/{file_id}/complete")
async def complete_upload(
    report_id: str,
    file_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    file = await _upload_of(pool, report_id, file_id, user)
    if file["state"] == "uploading":
        incoming = Scope.report_incoming(await db_module.report_share_instance(pool))
        if await ctx.storage.head(incoming, file["incoming_key"]) is None:
            raise HTTPException(status_code=409, detail="the file has not arrived")
        held = await _claim(pool, file, report_share_files.COPY_TIME)
        background_tasks.add_task(report_share_files.take_uploaded, ctx, pool, file["report_id"], held)
        background_tasks.add_task(report_share_post.post_when_settled, pool, ctx.storage, file["report_id"])
    return await _outcome(pool, file, under_way=200)


# ── Opening ──────────────────────────────────────────────────────────────────────────────────────


@router.post("/feedback/{report_id}/share/files/{file_id}/open")
async def open_file(
    report_id: str, file_id: str, request: Request, user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    pool = require_pool(request)
    share = await _share_for(pool, report_id, user)
    try:
        body = await request.json()
    except ValueError:
        body = None
    kind = body.get("kind") if isinstance(body, dict) else None
    if kind not in ("view", "download"):
        raise HTTPException(status_code=422, detail="kind is 'view' or 'download'")
    file = next((f for f in share["files"] if f["id"] == _uuid(file_id)), None)
    if file is None:
        raise HTTPException(status_code=404, detail="no such shared file")
    opening = await db_module.insert_report_share_open(
        pool, share["report_id"], file["id"], user_sub=user.sub, kind=kind, seconds=report_share.OPEN_SECONDS
    )
    if opening is None:
        if share["ended_at"] is None and file["state"] != "shared":
            raise HTTPException(status_code=409, detail="the file is not there yet")
        raise HTTPException(status_code=410, detail="the file is no longer shared")
    return JSONResponse(
        {
            "scope": wire(share["report_id"], opening["id"]),
            "key": report_share.file_key(file),
            "name": file["name"],
            "opens": report_share.how_it_opens(file["ext"]),
            "expires_at": opening["expires_at"],
        },
        status_code=201,
    )


@admin_router.get("/issue-reports/{report_id}/share")
async def admin_get_share(
    report_id: str, request: Request, user: User = Depends(auth_module.require_admin)
) -> JSONResponse:
    pool = require_pool(request)
    share = await _share_for(pool, report_id, user)
    openings = await db_module.list_report_share_opens(pool, share["report_id"])
    return JSONResponse({**await _payload(pool, share), "openings": openings})


# ── The switch and the limits ────────────────────────────────────────────────────────────────────


async def _settings_view(ctx: RestContext, pool) -> dict:
    await report_share.measure(ctx.storage, pool)
    return {
        **await report_share.settings(pool),
        "used_bytes": await db_module.report_share_bytes(pool),
        "max_bytes_limit": report_share.MAX_BYTES_LIMIT,
    }


@admin_router.get("/feedback/share-settings")
async def get_settings(request: Request, ctx: RestContext = Depends(rest_context)) -> JSONResponse:
    return JSONResponse(await _settings_view(ctx, require_pool(request)))


@admin_router.put("/feedback/share-settings")
async def set_settings(
    request: Request, user: User = Depends(auth_module.require_admin), ctx: RestContext = Depends(rest_context)
) -> JSONResponse:
    """Any of ``{enabled, max_bytes, total_bytes}``. A smaller limit deletes nothing that is shared."""
    pool = require_pool(request)
    try:
        body = await request.json()
    except ValueError:
        body = None
    known = {"enabled", "max_bytes", "total_bytes"}
    if not isinstance(body, dict) or not body or not set(body) <= known:
        raise HTTPException(status_code=400, detail=f"body must have some of {sorted(known)}")
    if not isinstance(body.get("enabled", False), bool):
        raise HTTPException(status_code=400, detail="enabled must be true or false")
    for name, most in (("max_bytes", report_share.MAX_BYTES_LIMIT), ("total_bytes", 2**50)):
        if name in body and (type(body[name]) is not int or not 1 <= body[name] <= most):
            raise HTTPException(status_code=400, detail=f"{name} must be a whole number from 1 to {most}")
    keys = {
        "enabled": report_share.ENABLED_SETTING,
        "max_bytes": report_share.MAX_BYTES_SETTING,
        "total_bytes": report_share.TOTAL_BYTES_SETTING,
    }
    for name, value in body.items():
        text = str(value).lower() if isinstance(value, bool) else str(value)
        await db_module.set_setting(pool, keys[name], text, updated_by=user.sub)
    return JSONResponse(await _settings_view(ctx, pool))
