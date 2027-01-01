"""May this user write this key here? The one rule every upload route asks (:func:`check_may_write`).

Whoever can open a scope may add a file to it. Replacing one that is there, in the shared scope or a
project, takes an administrator or the person who uploaded it. Not asked elsewhere: a personal scope is
its user's own, and the other scopes are the administrators' anyway.

* Who uploaded a file is a row of its own (``db/stored_file_uploads.py``), which holds for the one
  version of the object it names. A file stored before there were rows, by a job, or on a server without
  a database has no known uploader: only an administrator replaces it. Where the server itself writes the
  same file again, or renames it, the row goes along (:func:`rewritten`, :func:`renamed`). Who replaces a
  file is its uploader from then on, an administrator too.
* What the viewer writes for everybody in a scope is everybody's to change
  (``converters.keys.VIEWER_SHARED_FILES``).
* A product of a source (a conversion, a bake) is anybody's to make again while it can't be used: it is
  absent, unfinished or of an older source. One that is current is a file like any other. The route says
  which by ``current``.

A route writes inside :func:`may_write`: it asks, writes and records the uploader under one lock per file, so
of two uploads at the same moment the second one sees the first. The lock is this process's; several API
processes on one store don't share it (nor do they share :mod:`.pending_uploads`).

Jobs, workers and the administrators' own routes write through the storage and don't ask.
"""

from __future__ import annotations

import asyncio
import contextlib
import weakref
from collections.abc import AsyncIterator, Awaitable, Callable

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse

from ada.config import logger

from . import db as db_module
from .auth import User
from .converters.keys import is_viewer_shared_file
from .derived_cache import version_of
from .scope import Scope
from .storage import Storage

#: ``code`` in the body of a refusal, which tells it from the other 409s of the same routes.
REFUSAL_CODE = "file_not_yours"

_RULED_SCOPES = ("shared", "project")

Current = Callable[[], Awaitable[bool]]


class ReplaceRefused(HTTPException):
    """409: the file is there and this user may not replace it. It never says whose it is."""

    def __init__(self, key: str, *, uploader_known: bool, product: bool) -> None:
        who = (
            "only an administrator or the person who uploaded it may replace it"
            if uploader_known
            else "it is not known who uploaded it, so only an administrator may replace it"
        )
        instead = "Use the stored one" if product else "Store yours under another name"
        super().__init__(
            status_code=409,
            detail=f"{key} is already stored here, and {who}. {instead}, or ask an administrator.",
        )


async def refusal_response(_request: Request, exc: ReplaceRefused) -> JSONResponse:
    """The app's answer to a :class:`ReplaceRefused`: ``detail`` as always, and the ``code``."""
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail, "code": REFUSAL_CODE})


def _plain(key: str) -> str:
    return key.strip("/")  # as the store itself reads a key


async def _uploader(pool, scope: Scope, key: str, head: dict) -> str | None:
    version = version_of(head)
    if pool is None or version is None:
        return None
    try:
        return await db_module.stored_file_uploader(pool, scope.prefix(), _plain(key), version)
    except Exception as exc:
        logger.exception("could not look up who uploaded a file")
        raise HTTPException(status_code=503, detail="cannot tell now who may replace this file; try again") from exc


async def check_may_write(
    storage: Storage, pool, user: User, scope: Scope, key: str, *, current: Current | None = None
) -> bool:
    """Raises :class:`ReplaceRefused` when ``user`` may not write ``key`` in ``scope``. Returns whether a file
    is there that the write replaces. Whether the user can open the scope was checked before
    (``scope_from_path``).

    ``current``: given for a product of a source; whether the stored one can be used as it is. Only asked
    about one that somebody else stored."""
    head = await storage.head(scope, key)
    if head is None:
        return False
    if scope.kind not in _RULED_SCOPES or user.is_admin or is_viewer_shared_file(_plain(key)):
        return True
    uploader = await _uploader(pool, scope, key, head)
    if uploader is not None and uploader == user.sub:
        return True
    if current is not None and not await current():
        return True
    raise ReplaceRefused(_plain(key), uploader_known=uploader is not None, product=current is not None)


class Write:
    """A write that may go ahead."""

    def __init__(self, storage: Storage, pool, user: User, scope: Scope, key: str, replaces: bool) -> None:
        self._storage, self._pool, self._user, self._scope, self._key = storage, pool, user, scope, key
        #: Whether a file was there.
        self.replaces = replaces

    async def stored(self, written: dict | None = None) -> None:
        """The file is stored: remember who uploaded it. ``written``: what the storage answered (``e_tag``), or
        None to look. A failure is logged and leaves the uploader unknown; the file is stored all the same."""
        if self._pool is None or self._scope.kind not in _RULED_SCOPES or is_viewer_shared_file(_plain(self._key)):
            return
        try:
            version = version_of(written) or version_of(await self._storage.head(self._scope, self._key))
            if version is not None:
                await db_module.record_stored_file_upload(
                    self._pool, self._scope.prefix(), _plain(self._key), version, self._user.sub
                )
        except Exception:  # noqa: BLE001
            logger.warning("could not record who uploaded a file; only an administrator replaces it", exc_info=True)


_LOCKS: weakref.WeakValueDictionary[tuple[str, str], asyncio.Lock] = weakref.WeakValueDictionary()


@contextlib.asynccontextmanager
async def one_writer(scope: Scope, key: str) -> AsyncIterator[None]:
    """One upload at a time writes ``key``."""
    at = (scope.prefix(), _plain(key))
    lock = _LOCKS.get(at)
    if lock is None:
        lock = _LOCKS[at] = asyncio.Lock()
    async with lock:
        yield


async def ask(storage: Storage, pool, user: User, scope: Scope, key: str, *, current: Current | None = None) -> Write:
    """:func:`check_may_write`, for a write inside :func:`one_writer`: call :meth:`Write.stored` after it."""
    replaces = await check_may_write(storage, pool, user, scope, key, current=current)
    return Write(storage, pool, user, scope, key, replaces)


@contextlib.asynccontextmanager
async def may_write(
    storage: Storage, pool, user: User, scope: Scope, key: str, *, current: Current | None = None
) -> AsyncIterator[Write]:
    """Write ``key`` inside this, and call :meth:`Write.stored` after it. Asks :func:`check_may_write` first."""
    async with one_writer(scope, key):
        yield await ask(storage, pool, user, scope, key, current=current)


async def is_own(pool, user: User, scope: Scope, key: str, head: dict) -> bool:
    """Did ``user`` upload the file, or does it lie where nobody else writes?"""
    if scope.kind not in _RULED_SCOPES or user.is_admin:
        return True
    return await _uploader(pool, scope, key, head) == user.sub


async def uploader_known(pool, scope: Scope, key: str, head: dict) -> bool:
    return await _uploader(pool, scope, key, head) is not None


# The server's own rewrites and moves. The file stays its uploader's; one without a known uploader stays so.


async def rewritten(pool, scope: Scope, key: str, before: dict | None, after: dict | None) -> None:
    """The server wrote the file again, inside :func:`one_writer`, for somebody who doesn't replace it.
    ``before``: its head as it was read, ``after``: what the storage answered to the write."""
    old, new = version_of(before), version_of(after)
    if pool is None or scope.kind not in _RULED_SCOPES or not old or not new or old == new:
        return
    try:
        await db_module.stored_file_rewritten(pool, scope.prefix(), _plain(key), old, new)
    except Exception:  # noqa: BLE001 - the file is stored; without the record it is an administrator's
        logger.warning("could not keep who uploaded a rewritten file", exc_info=True)


async def recorded(storage: Storage, pool, scope: Scope, keys: list[str]) -> dict[str, str]:
    """Before files are renamed: the version of each of ``keys`` whose uploader is known."""
    if pool is None or scope.kind not in _RULED_SCOPES:
        return {}
    try:
        rows = await db_module.stored_files_recorded(pool, scope.prefix(), [_plain(k) for k in keys])
        return {k: v for k, v in rows.items() if version_of(await storage.head(scope, k)) == v}
    except Exception:  # noqa: BLE001
        logger.warning("could not look up who uploaded the files to rename", exc_info=True)
        return {}


async def renamed(storage: Storage, pool, scope: Scope, before: dict[str, str], old_key: str, new_key: str) -> None:
    """``old_key`` lies at ``new_key`` now. ``before``: what :func:`recorded` answered."""
    old = before.get(_plain(old_key))
    if old is None:
        return
    try:
        new = version_of(await storage.head(scope, new_key))
        if new is not None:
            await db_module.stored_file_renamed(pool, scope.prefix(), _plain(old_key), old, _plain(new_key), new)
    except Exception:  # noqa: BLE001
        logger.warning("could not keep who uploaded a renamed file", exc_info=True)
