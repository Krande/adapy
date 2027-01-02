"""Reading a report's shared copies through the ordinary scope routes.

An opening (``POST /feedback/{id}/share/files/{file}/open``) gives its reader a scope name,
``report:<report id>.<opening id>``. The four routes a viewer needs to load a file take it: ``GET blobs``,
``GET derived``, ``POST convert`` and ``POST download-url`` (which has no URL to give). Every other route
refuses it (``deps.parse_scope``). Each request asks the database again: the opening is this user's, not too
old, of a file that is shared now, and the user is the report's reporter or, now, an admin."""

from __future__ import annotations

import asyncio
import re
import time

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from .. import report_share
from ..auth import User
from ..scope import Scope
from ..storage import InvalidKey, ShareEnded, check_key
from .deps import RestContext, optional_pool, scope_from_path

_UUID = "[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
_WIRE = re.compile(f"report:({_UUID})\\.({_UUID})")
#: While a download goes on, the right to it is asked again before the first piece that is due this long after
#: the last time. So after the sharing ended a reader still gets what is sent within that time, and, however
#: slow, what is on its way already: one piece and what the server and the network have taken in.
RECHECK_S = 5.0
#: How long the database has to answer then; without an answer the download is broken off too.
RECHECK_TIMEOUT_S = 10.0
#: Storage gives its bytes in chunks of its own size, many MiB at times: they are sent in pieces of this.
_PIECE = 256 << 10


def wire(report_id: str, open_id: str) -> str:
    return f"report:{report_id}.{open_id}"


def _unknown() -> HTTPException:
    """One answer for everything a stranger may ask, so that it tells nothing."""
    return HTTPException(status_code=404, detail="no such shared file")


async def _allowed(pool, user: User, report_id: str, open_id: str) -> dict:
    """The opening, while it holds for ``user``; a 404 for anybody else's, a 410 once it is over."""
    opening = await db_module.get_report_share_open(pool, report_id, open_id)
    if opening is None or opening["user_sub"] != user.sub:
        raise _unknown()
    if not user.is_admin and opening["reporter"] != user.sub:
        raise _unknown()
    if opening["ended"] or opening["state"] != "shared":
        raise HTTPException(status_code=410, detail="the file is no longer shared")
    if not opening["live"]:
        raise HTTPException(status_code=410, detail="this opening is over; open the file again")
    return opening


async def _key_in(request: Request, where: str, name: str) -> str:
    if where == "path":
        value = request.path_params.get(name)
    elif where == "query":
        value = request.query_params.get(name)
    else:
        try:
            body = await request.json()  # kept by the request, so the route reads it again
        except ValueError:
            raise HTTPException(status_code=400, detail="the body is not JSON") from None
        value = body.get(name) if isinstance(body, dict) else None
    return value if isinstance(value, str) else ""


def scope_with_reports(where: str, name: str):
    """``scope_from_path`` that also takes an opening of a shared copy. ``where`` (``path``, ``query`` or
    ``body``) and ``name`` say where the route has the key, which has to be the opened file's."""

    async def resolve(scope: str, request: Request, user: User = Depends(auth_module.current_user)) -> Scope:
        if not scope.startswith("report:"):
            return await scope_from_path(scope, request, user)
        named, pool = _WIRE.fullmatch(scope), optional_pool(request)
        if named is None or pool is None:
            raise _unknown()
        report_id, open_id = named.groups()
        opening = await _allowed(pool, user, report_id, open_id)
        own = report_share.file_key({"id": opening["file_id"], "ext": opening["ext"]})
        key = await _key_in(request, where, name)
        try:
            check_key(key)
        except InvalidKey:
            raise _unknown() from None
        # What converts or looks up a conversion names the file itself; only a read may name a result.
        if key != own and not (name == "key" and report_share.is_key_of(own, key)):
            raise _unknown()
        if opening["stale"]:
            await db_module.touch_report_share_open(pool, open_id)
        request.state.report_opening = (user, report_id, open_id)
        request.state.report_checked = time.monotonic()
        return await report_share.scope_of(pool, report_id)

    return resolve


def plain_conversion(body: dict, target_format: str) -> dict:
    """The conversion of a shared copy: to GLB, once, with the server's settings. Another target or a
    second result is refused; a viewer's own conversion options are left out."""
    if target_format != "glb":
        raise HTTPException(status_code=415, detail="a shared file is converted to glb only")
    if body.get("reconvert") or body.get("step") is not None or body.get("field") is not None:
        raise HTTPException(status_code=400, detail="a shared file has one conversion, without a selection")
    return {k: v for k, v in body.items() if k != "conversion_options"}


async def keep_job(ctx: RestContext, request: Request, scope: Scope, job_id: str) -> None:
    """Note the conversion with the share, so that it is cancelled with it; at once when that was meanwhile."""
    report_id = (scope.id or "").partition("/")[2]
    if not await db_module.add_report_share_job(optional_pool(request), report_id, job_id):
        await ctx.jobs.cancel(job_id)
        raise HTTPException(status_code=410, detail="the file is no longer shared")


async def refuse_when_full(ctx: RestContext, request: Request) -> None:
    """No new conversion once the shared copies hold all they may. What runs already may finish over it."""
    pool = optional_pool(request)
    if not await report_share.room_left(ctx.storage, pool):
        raise HTTPException(status_code=409, detail="the storage for shared files is full; the file can be downloaded")


def watched(response: Response, request: Request, scope: Scope) -> Response:
    """``response`` for a read of a shared copy: kept in no cache, sent in small pieces, and broken off when
    the sharing ends while it is sent (not ended normally, which would pass a part off as the file). Any
    other scope's response is returned as it is."""
    if scope.kind != "report":
        return response
    response.headers["Cache-Control"] = "private, no-store"
    if isinstance(response, StreamingResponse):
        response.body_iterator = _checked(response.body_iterator, request)
        return response
    if response.status_code != 206:
        return response
    body = response.body if isinstance(response.body, bytes) else bytes(response.body)
    # The headers hold the content-length of the whole range, as the answer had it.
    return StreamingResponse(_checked(_once(body), request), status_code=206, headers=dict(response.headers))


async def _once(body: bytes):
    yield body


async def _pieces(chunks):
    async for chunk in chunks:
        data = chunk if isinstance(chunk, bytes) else bytes(chunk)
        if len(data) <= _PIECE:
            if data:
                yield data
            continue
        for start in range(0, len(data), _PIECE):
            yield data[start : start + _PIECE]


async def _checked(chunks, request: Request):
    user, report_id, open_id = request.state.report_opening
    checked = getattr(request.state, "report_checked", None) or time.monotonic()
    async for piece in _pieces(chunks):
        if time.monotonic() - checked >= RECHECK_S:
            try:
                asked = _allowed(optional_pool(request), user, report_id, open_id)
                await asyncio.wait_for(asked, RECHECK_TIMEOUT_S)
            except HTTPException:
                raise ShareEnded("the file is no longer shared") from None
            except Exception as exc:  # noqa: BLE001 - no answer is no permission: nothing more is sent
                logger.warning(
                    "report share: a download is broken off, the database gave no answer (%s)", type(exc).__name__
                )
                raise ShareEnded("whether the file is still shared can't be told") from None
            checked = time.monotonic()
        yield piece
