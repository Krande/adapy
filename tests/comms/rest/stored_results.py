"""For tests that put a source and its result into a store themselves.

A result without a record is used only when it is strictly newer than its source, and two files
written one after the other can have the same time: the clock moves in steps of some milliseconds."""

from __future__ import annotations

import asyncio
import pathlib

from obstore.store import LocalStore

from ada.comms.rest import derived_cache
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import Storage


async def record_result(storage: Storage, scope: Scope, source: str, result_key: str) -> None:
    """Record that the result stored at ``result_key`` was made from ``source``, and what lies
    beside it, as they are stored now: what whoever makes a result does."""
    made_from = await derived_cache.read_versions(storage, scope, source, result_key)
    result = derived_cache.version_of(await storage.head(scope, result_key))
    assert made_from is not None and result, (source, result_key)
    await derived_cache.write_record(storage, scope, result_key, made_from, result)


def record_local_result(store_root: pathlib.Path, source: str, result_key: str, scope: Scope = Scope.shared()) -> None:
    """:func:`record_result` for a server whose files are in ``store_root``."""
    asyncio.run(record_result(Storage(LocalStore(str(store_root)), ""), scope, source, result_key))
