"""Where a large upload waits between the signed address and ``/upload-complete``.

A signed address lets the browser write straight into the store, which asks nobody: signed for the file's
own key, it would overwrite whatever came to lie there in the hour it holds. So it is signed for a place of
its own, in a scope no URL names (``Scope.waiting_uploads``): no listing, size, job or audit reaches it. The
end of the upload moves the file to its key once it may be written there (:mod:`.replacing`).

Nothing of this is kept in memory. The place follows from the scope, the user and the key, so the end of the
upload finds it after a restart and in another API process, and nobody can end or replace another user's
upload.

A note beside the file (``<place>.note.json``) tells what became of it: it was begun, is being copied, or was
stored, with the answer its user got. So an end asked for again answers as the first time, and a move that broke
off is taken up where it stopped, also when the copy itself was done.

A file stays until it is moved: one that was refused can still be stored under another key. The API process
deletes, once an hour, what is older than ``KEPT_FOR``.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone

from ada.config import logger

from .auth import User
from .derived_cache import version_of
from .replacing import Write, is_own, uploader_known
from .scope import Scope
from .storage import Storage

#: Counted from when the whole file lay there: a store shows no object that is still being written. The
#: address to write it by holds an hour (``UPLOAD_URL_TTL_SECONDS``).
KEPT_FOR = timedelta(days=1)
SWEEP_EVERY_S = 3600.0

_PLACE = Scope.waiting_uploads()


def waiting_key(scope: Scope, user: User, key: str) -> str:
    return hashlib.sha256("\0".join((scope.prefix(), user.sub, key.strip("/"))).encode()).hexdigest()


def _note_key(at: str) -> str:
    return f"{at}.note.json"


async def _note(storage: Storage, at: str, key: str) -> dict:
    """What became of the upload at ``at`` that was to go to ``key``; empty when nothing did."""
    if await storage.head(_PLACE, _note_key(at)) is None:
        return {}
    note = json.loads(await storage.get_bytes(_PLACE, _note_key(at)))
    return note if note.get("key") == key else {}


async def _write_note(storage: Storage, at: str, **note) -> None:
    await storage.put_bytes(_PLACE, _note_key(at), json.dumps(note).encode())


async def drop_waiting(storage: Storage, at: str) -> None:
    """Delete an upload that is not needed any more. What stays behind goes with the next sweep."""
    try:
        await storage.delete(_PLACE, at)
    except Exception:  # noqa: BLE001
        logger.warning("a finished upload's waiting copy could not be deleted; the sweep does it", exc_info=True)


async def begin(storage: Storage, at: str, key: str) -> None:
    """An address for ``at`` is handed out. The answer to an upload before this one is not its own."""
    await _write_note(storage, at, key=key)


async def earlier_answer(storage: Storage, pool, user: User, at: str, scope: Scope, key: str) -> dict | None:
    """Nothing waits at ``at``. The answer the end of this upload got, as long as its file is the one at ``key``.
    Where no upload was begun, the file at ``key`` if it is the user's own: it was stored another way, or by an
    address signed for the key itself, as they were before."""
    note = await _note(storage, at, key)
    head = await storage.head(scope, key)
    if head is None:
        return None
    if not note:
        return {"key": key, "size": head["size"]} if await is_own(pool, user, scope, key, head) else None
    return note["answer"] if "answer" in note and version_of(head) == note["version"] else None


async def broke_off(storage: Storage, pool, at: str, scope: Scope, key: str) -> bool | None:
    """Did an earlier move get as far as the copy, but not to who uploaded it? Then whether it replaced a
    file, else None. Such a file has no known uploader, so its own user would be refused."""
    note = await _note(storage, at, key)
    if "replaced" not in note:
        return None
    there, here = await storage.head(scope, key), await storage.head(_PLACE, at)
    if version_of(there) is None or version_of(there) != version_of(here) or version_of(there) == note["before"]:
        return None
    return None if await uploader_known(pool, scope, key, there) else note["replaced"]


async def move(storage: Storage, at: str, scope: Scope, key: str, write: Write) -> int:
    """Copy the waiting file to ``key``, inside the store; its size. The file stays where it waits."""
    before = version_of(await storage.head(scope, key))
    await _write_note(storage, at, key=key, replaced=write.replaces, before=before)
    # Whether a file is there was asked under the lock: S3 has no copy that fails on one that is.
    await storage.copy(_PLACE, at, scope, key, overwrite=True)
    return await moved(storage, scope, key, write)


async def moved(storage: Storage, scope: Scope, key: str, write: Write) -> int:
    there = await storage.head(scope, key)
    await write.stored(there)
    return (there or {}).get("size", 0)


async def ended(storage: Storage, at: str, scope: Scope, key: str, answer: dict) -> None:
    """The upload is where it belongs, and its user was told ``answer``."""
    try:
        version = version_of(await storage.head(scope, key))
        await _write_note(storage, at, key=key, version=version, answer=answer)
    except Exception:  # noqa: BLE001 - only an end asked for twice needs it
        logger.warning("could not note the end of an upload", exc_info=True)
    await drop_waiting(storage, at)


async def sweep_waiting(storage: Storage, now: datetime) -> int:
    """Delete what waits longer than ``KEPT_FOR``: uploads never ended or refused, and notes. How many."""

    def is_old(last_modified: str | None) -> bool:
        return bool(last_modified) and now - datetime.fromisoformat(last_modified) > KEPT_FOR

    gone = 0
    for entry in await storage.list(_PLACE):
        # Looked at again right before: the same user may have uploaded the file anew since the listing.
        if is_old(entry.last_modified) and is_old((await storage.head(_PLACE, entry.key) or {}).get("last_modified")):
            await storage.delete(_PLACE, entry.key)
            gone += 1
    return gone


async def waiting_uploads_loop(storage: Storage) -> None:
    """The background task (app lifespan). Only ``CancelledError`` ends it."""
    while True:
        await asyncio.sleep(SWEEP_EVERY_S)
        try:
            if n := await sweep_waiting(storage, datetime.now(timezone.utc)):
                logger.info("deleted %d object(s) of large uploads that were never ended", n)
        except Exception:
            logger.exception("waiting uploads: the sweep failed")
