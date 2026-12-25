"""One copy per (provider, collection, revision): folding duplicates into the shared scope."""

from __future__ import annotations

from typing import Iterable, Optional

import asyncpg

from ada.config import logger

from .base import (
    DEDUP_SHARED_BY,
    PROVIDER_STORE_SCOPE,
    SHARED_SCOPE,
    _iso,
    _lock_id,
    part_key_for,
    partition_name_for,
)
from .dropping import _drop_in_tx, _drop_leftovers

# --- one copy per (provider, collection, revision) ----------------------------------------------


async def _fold_in_tx(
    conn, *, drop_scope: str, provider: str, collection: str, folded_by: Optional[str]
) -> Optional[dict]:
    """Replace ``drop_scope``'s partition of (provider, collection) by a share of the shared one.

    Inside the caller's transaction, under its hold of ``drop_scope``'s partition lock, with the
    shared partition known to exist. Every scope the dropped copy was searchable from keeps
    searching the collection: each target of its own shares and of its group's (040) gets a share
    of the shared copy -- which widens nothing, everyone may read the shared scope -- and so does
    ``drop_scope`` itself. Then the copy is dropped, its shares going with it by the cascade.
    None when ``drop_scope`` holds no such partition."""
    part_key = part_key_for(drop_scope, provider, collection)
    name = partition_name_for(provider, collection, part_key)
    held = await conn.fetchrow(
        "SELECT revision, rows FROM attr_collections WHERE scope = $1 AND provider = $2 AND collection = $3 FOR UPDATE",
        drop_scope,
        provider,
        collection,
    )
    if held is None:
        return None
    size = await conn.fetchval("SELECT COALESCE(pg_total_relation_size(to_regclass($1)), 0)", name)
    targets = await conn.fetch(
        """
        SELECT target_scope FROM attr_shares WHERE scope = $1 AND provider = $2 AND collection = $3
        UNION SELECT target_scope FROM attr_provider_shares WHERE scope = $1 AND provider = $2
        """,
        drop_scope,
        provider,
        collection,
    )
    repointed = sorted({t["target_scope"] for t in targets} - {SHARED_SCOPE, drop_scope})
    for target in [*repointed, drop_scope]:
        await conn.execute(
            """
            INSERT INTO attr_shares (scope, provider, collection, target_scope, shared_by)
            VALUES ($1, $2, $3, $4, $5) ON CONFLICT (scope, provider, collection, target_scope) DO NOTHING
            """,
            SHARED_SCOPE,
            provider,
            collection,
            target,
            folded_by,
        )
    await _drop_in_tx(conn, scope=drop_scope, provider=provider, collection=collection)
    return {
        "scope": drop_scope,
        "provider": provider,
        "collection": collection,
        "revision": held["revision"],
        "rows": int(held["rows"]),
        "bytes_freed": int(size),
        "repointed": repointed,
    }


async def _shared_revision(conn, provider: str, collection: str) -> Optional[asyncpg.Record]:
    """The shared scope's catalogue row of (provider, collection), locked against a concurrent
    reingest changing its revision until the caller's transaction ends."""
    return await conn.fetchrow(
        "SELECT revision, partition_name, keys FROM attr_collections "
        "WHERE scope = $1 AND provider = $2 AND collection = $3 FOR SHARE",
        SHARED_SCOPE,
        provider,
        collection,
    )


async def _share_instead_of_copy(
    pool: asyncpg.Pool, *, scope: str, provider: str, collection: str, revision: str
) -> Optional[dict]:
    """An ingest into ``scope`` (not the shared one) of what the shared scope already holds at
    ``revision``: share that partition into ``scope`` and fold away an older copy ``scope`` held.
    None -- ingest as usual -- when the shared scope holds no such revision."""
    async with pool.acquire() as conn:
        quick = await conn.fetchval(
            "SELECT revision FROM attr_collections WHERE scope = $1 AND provider = $2 AND collection = $3",
            SHARED_SCOPE,
            provider,
            collection,
        )
        if quick != revision:
            return None
        part_key = part_key_for(scope, provider, collection)
        await conn.execute("SELECT pg_advisory_lock($1)", _lock_id(part_key))
        try:
            await _drop_leftovers(conn, part_key)
            async with conn.transaction():
                shared = await _shared_revision(conn, provider, collection)
                if shared is None or shared["revision"] != revision:
                    return None  # reingested or dropped meanwhile
                fold = await _fold_in_tx(
                    conn, drop_scope=scope, provider=provider, collection=collection, folded_by=DEDUP_SHARED_BY
                )
                if fold is None:
                    await conn.execute(
                        """
                        INSERT INTO attr_shares (scope, provider, collection, target_scope, shared_by)
                        VALUES ($1, $2, $3, $4, $5) ON CONFLICT (scope, provider, collection, target_scope) DO NOTHING
                        """,
                        SHARED_SCOPE,
                        provider,
                        collection,
                        scope,
                        DEDUP_SHARED_BY,
                    )
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _lock_id(part_key))
    return {"partition": shared["partition_name"], "keys": len(shared["keys"] or []), "folded": [fold] if fold else []}


async def _fold_same_revision_into_shared(
    pool: asyncpg.Pool, *, provider: str, collection: str, revision: str
) -> list[dict]:
    """After an ingest into the shared scope: every other scope's copy of (provider, collection)
    at the same ``revision`` becomes a share of the shared one (:func:`_fold_in_tx`). A copy at
    another revision is left alone. One failure is logged and skipped: the ingest itself landed."""
    others = await pool.fetch(
        "SELECT scope FROM attr_collections WHERE provider = $1 AND collection = $2 AND scope <> $3 AND revision = $4 "
        "AND scope <> $5 ORDER BY scope",
        provider,
        collection,
        SHARED_SCOPE,
        revision,
        PROVIDER_STORE_SCOPE,
    )
    folded: list[dict] = []
    for r in others:
        try:
            fold = await _fold_one(pool, drop_scope=r["scope"], provider=provider, collection=collection,
                                   revision=revision, folded_by=DEDUP_SHARED_BY)  # fmt: skip
        except Exception:  # noqa: BLE001 - the shared ingest stands; the copy stays a copy
            logger.exception("attribute index: could not fold %s's copy of %s/%s", r["scope"], provider, collection)
            continue
        if fold is not None:
            folded.append(fold)
            logger.info(
                "attribute index: %s/%s@%s ingested into %s; %s's copy folded into a share (%d bytes freed)",
                provider,
                collection,
                revision,
                SHARED_SCOPE,
                r["scope"],
                fold["bytes_freed"],
            )
    return folded


async def _fold_one(
    pool: asyncpg.Pool,
    *,
    drop_scope: str,
    provider: str,
    collection: str,
    revision: Optional[str] = None,
    folded_by: Optional[str],
) -> Optional[dict]:
    """One :func:`_fold_in_tx` in its own transaction under ``drop_scope``'s partition lock. With
    ``revision``, only while both copies are still at it. None when there was nothing to fold."""
    part_key = part_key_for(drop_scope, provider, collection)
    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", _lock_id(part_key))
        try:
            await _drop_leftovers(conn, part_key)
            async with conn.transaction():
                shared = await _shared_revision(conn, provider, collection)
                if shared is None or (revision is not None and shared["revision"] != revision):
                    return None
                if revision is not None:
                    mine = await conn.fetchval(
                        "SELECT revision FROM attr_collections WHERE scope = $1 AND provider = $2 AND collection = $3",
                        drop_scope,
                        provider,
                        collection,
                    )
                    if mine != revision:
                        return None
                return await _fold_in_tx(
                    conn, drop_scope=drop_scope, provider=provider, collection=collection, folded_by=folded_by
                )
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _lock_id(part_key))


class FoldRefused(ValueError):
    """A fold the one-copy rule does not allow -- a 400, worded for the admin."""


async def fold_attr_duplicates(
    pool: asyncpg.Pool,
    *,
    provider: str,
    keep_scope: str,
    drop_scope: str,
    collections: Optional[Iterable[str]] = None,
    dry_run: bool = True,
    folded_by: Optional[str] = None,
) -> dict:
    """The admin's fold of copies at any revision: for each collection ``provider`` holds in both
    scopes (``collections`` narrows it), keep ``keep_scope``'s copy and replace ``drop_scope``'s
    with a share of it (:func:`_fold_in_tx`). ``keep_scope`` must be the shared scope: the copy
    kept must be at least as widely readable as the one dropped, or the fold would hide rows from
    someone. A dry run (the default) changes nothing and answers the plan."""
    if keep_scope != SHARED_SCOPE:
        raise FoldRefused(f"only the {SHARED_SCOPE!r} copy can be kept: it is the one every caller may read")
    if drop_scope == keep_scope:
        raise FoldRefused("the scope to drop must not be the one kept")
    wanted = sorted({c.lower() for c in collections}) if collections is not None else None
    rows = await pool.fetch(
        """
        SELECT d.collection, d.revision AS drop_revision, k.revision AS keep_revision, d.rows,
               d.ingested_at AS drop_ingested_at, k.ingested_at AS keep_ingested_at,
               COALESCE(pg_total_relation_size(to_regclass(d.partition_name)), 0) AS bytes,
               ARRAY(SELECT target_scope FROM attr_shares s
                     WHERE s.scope = d.scope AND s.provider = d.provider AND s.collection = d.collection
                     UNION SELECT target_scope FROM attr_provider_shares g
                     WHERE g.scope = d.scope AND g.provider = d.provider) AS targets
        FROM attr_collections d
        JOIN attr_collections k ON k.scope = $2 AND k.provider = d.provider AND k.collection = d.collection
        WHERE d.scope = $1 AND d.provider = $3 AND ($4::text[] IS NULL OR d.collection = ANY($4))
        ORDER BY d.collection
        """,
        drop_scope,
        keep_scope,
        provider,
        wanted,
    )
    plan = [
        {
            "collection": r["collection"],
            "keep_revision": r["keep_revision"],
            "drop_revision": r["drop_revision"],
            "same_revision": r["keep_revision"] == r["drop_revision"],
            "rows": int(r["rows"]),
            "bytes": int(r["bytes"]),
            "keep_ingested_at": _iso(r["keep_ingested_at"]),
            "drop_ingested_at": _iso(r["drop_ingested_at"]),
            "repointed": sorted(set(r["targets"] or []) - {SHARED_SCOPE, drop_scope}),
        }
        for r in rows
    ]
    held = {p["collection"] for p in plan}
    missing = [c for c in (wanted or []) if c not in held]
    errors: list[str] = []
    if not dry_run:
        done = []
        for p in plan:
            try:
                fold = await _fold_one(
                    pool, drop_scope=drop_scope, provider=provider, collection=p["collection"], folded_by=folded_by
                )
            except Exception as exc:  # noqa: BLE001 - one collection's failure is reported, not fatal
                errors.append(f"{provider}/{p['collection']}: {exc}")
                continue
            if fold is None:
                missing.append(p["collection"])  # dropped meanwhile
                continue
            done.append({**p, "bytes": fold["bytes_freed"], "repointed": fold["repointed"]})
        plan = done
    return {
        "dry_run": dry_run,
        "provider": provider,
        "keep_scope": keep_scope,
        "drop_scope": drop_scope,
        "collections": plan,
        "folded": 0 if dry_run else len(plan),
        "bytes": sum(p["bytes"] for p in plan),
        "missing": missing,
        "errors": errors,
    }
