"""Dropping a collection's partition and its catalogue rows."""

from __future__ import annotations

from typing import Any, Optional

import asyncpg

from ada.config import logger

from .base import _ident, _lock_id, part_key_for, partition_name_for


async def _drop_leftovers(conn, part_key: str) -> None:
    """Build tables a crashed ingest of this partition left behind. Safe under the partition's
    advisory lock: no live ingest of it can own one."""
    names = await conn.fetch(
        "SELECT relname FROM pg_class WHERE relkind = 'r' AND relname LIKE $1",
        f"attr\\_n\\_{part_key}\\_%",
    )
    for r in names:
        await conn.execute(f"DROP TABLE IF EXISTS {_ident(r['relname'])}")


async def _covered_by(pool: asyncpg.Pool, *, scope: str, provider: str, collection: str) -> Optional[dict]:
    """:func:`.attr_precedence.covering_provider` for an ingest, recording the cover on this
    provider's existing copy. None (ingest as usual) when nothing outranks it -- or when the check
    itself fails: an ingest is never lost to a precedence lookup."""
    from .. import attr_precedence

    try:
        async with pool.acquire() as conn:
            covered = await attr_precedence.covering_provider(
                conn, scope=scope, provider=provider, collection=collection
            )
            if covered is not None:
                await attr_precedence.mark_shadowed(
                    conn, scope=scope, provider=provider, collection=collection, by=covered["provider"]
                )
    except Exception:  # noqa: BLE001 - ingest as usual
        logger.exception("attribute index: precedence check of %s/%s failed; ingesting", provider, collection)
        return None
    return covered


async def _detach_and_drop(conn, name: str) -> None:
    exists = await conn.fetchval("SELECT to_regclass($1) IS NOT NULL", name)
    if not exists:
        return
    attached = await conn.fetchval(
        "SELECT EXISTS (SELECT 1 FROM pg_inherits WHERE inhrelid = $1::regclass AND inhparent = 'attr_nodes'::regclass)",
        name,
    )
    if attached:
        await conn.execute(f"ALTER TABLE attr_nodes DETACH PARTITION {_ident(name)}")
    await conn.execute(f"DROP TABLE {_ident(name)}")


#: ``attr_values`` rows deleted per statement before a partition is dropped.
DROP_VALUES_BATCH = 5_000


async def drop_attr_collection(
    pool: asyncpg.Pool,
    *,
    scope: str,
    provider: str,
    collection: str,
    unless_changed_since: Any = None,
    only_if: Optional[str] = None,
) -> bool:
    """Remove one collection's index (partition, histogram, catalogue row -- and with that row,
    by the cascade, every share of it). True when it existed.

    Under the partition's advisory lock, so never beside an ingest of it. The histogram rows go
    first in batches (a big one never holds a long lock on ``attr_values``), then the rest in one
    transaction. ``unless_changed_since`` (an ``ingested_at``): drop only while the catalogue row
    still carries it -- a purge confirmed after a reingest leaves the new copy alone. ``only_if``:
    an SQL condition on the ``attr_collections`` row (a constant this module's callers write, never
    a caller's text) that must still hold, re-read under the lock."""
    collection = collection.lower()
    part_key = part_key_for(scope, provider, collection)
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", _lock_id(part_key))
        try:
            await _drop_leftovers(conn, part_key)
            if unless_changed_since is not None or only_if:
                still = await conn.fetchval(
                    "SELECT EXISTS (SELECT 1 FROM attr_collections WHERE scope = $1 AND provider = $2 AND collection = $3"
                    + (" AND ingested_at = $4" if unless_changed_since is not None else "")
                    + (f" AND ({only_if})" if only_if else "")
                    + ")",
                    scope,
                    provider,
                    collection,
                    *([unless_changed_since] if unless_changed_since is not None else []),
                )
                if not still:
                    return False
            while True:
                status = await conn.execute(
                    "DELETE FROM attr_values WHERE ctid = ANY(ARRAY(SELECT ctid FROM attr_values WHERE part_key = $1 LIMIT $2))",
                    part_key,
                    DROP_VALUES_BATCH,
                )
                if int(status.split()[-1]) < DROP_VALUES_BATCH:
                    break
            async with conn.transaction():
                dropped = await _drop_in_tx(conn, scope=scope, provider=provider, collection=collection)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _lock_id(part_key))
    return dropped


async def _drop_in_tx(conn, *, scope: str, provider: str, collection: str) -> bool:
    """:func:`drop_attr_collection`'s work, inside the caller's transaction and under the caller's
    hold of the partition's advisory lock."""
    part_key = part_key_for(scope, provider, collection)
    await _detach_and_drop(conn, partition_name_for(provider, collection, part_key))
    await conn.execute("DELETE FROM attr_values WHERE part_key = $1", part_key)
    status = await conn.execute(
        "DELETE FROM attr_collections WHERE scope = $1 AND provider = $2 AND collection = $3",
        scope,
        provider,
        collection,
    )
    return status.split()[-1] != "0"
