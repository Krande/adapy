"""Ingest of a staged attribute index into its partition."""

from __future__ import annotations

import asyncio
import json
import secrets
import time
from typing import AsyncIterable

import asyncpg

from ada.config import logger

from . import ndjson
from .base import (
    _NODE_COLUMNS,
    INGEST_BATCH_ROWS,
    PROVIDER_STORE_SCOPE,
    SHARED_SCOPE,
    AttributeIndexError,
    _ident,
    _lock_id,
    _str_or_none,
    dedup_enabled,
    part_key_for,
    partition_name_for,
)
from .dropping import _covered_by, _detach_and_drop, _drop_leftovers
from .fold import _fold_same_revision_into_shared, _share_instead_of_copy
from .ndjson import (
    _exclusion,
    _parse_batch,
    _ValueStats,
    header_hints,
    ndjson_lines,
    parse_header,
)

_BUILD_PREFIX = "attr_n_"


# --- ingest -----------------------------------------------------------------------------------


async def ingest_attribute_index(
    pool: asyncpg.Pool,
    *,
    scope: str,
    provider: str,
    chunks: AsyncIterable[bytes],
    batch_rows: int = INGEST_BATCH_ROWS,
) -> dict:
    """Stream one ``attribute-index.ndjson.gz`` into its collection's partition, replacing it.

    ``provider`` is the publishing job's provider -- the authorised one; a header naming another is
    reported in ``warnings`` and ignored. Returns what was ingested and the phase timings
    (``ingest_ms`` download + parse + COPY, ``index_ms`` indexes + analyse, ``swap_ms``).

    The one-copy rule (module docstring): ``deduplicated_into`` is ``"shared"`` when the shared
    scope already held this revision and nothing was copied (``rows`` 0, ``partition`` the shared
    one); ``folded`` lists the copies other scopes held that an ingest into the shared scope (or
    the scope's own older copy, on a deduplicated ingest) replaced with a share.
    """
    t0 = time.perf_counter()
    lines = ndjson_lines(chunks)
    try:
        first = await lines.__anext__()
    except StopAsyncIteration:
        raise AttributeIndexError("the attribute index is empty") from None
    header = parse_header(first)
    warnings: list[str] = []
    if header.get("provider") and header["provider"] != provider:
        warnings.append(
            f"the attribute index header names provider {header['provider']!r}; indexed under the "
            f"publishing provider {provider!r}"
        )
    collection = str(header["collection"])
    revision = _str_or_none(header.get("revision"))
    match_key, coverage_hint, hint_warnings = header_hints(header)
    warnings.extend(hint_warnings)

    # Another provider's copy of this collection outranks this one where it is read (an admin
    # resolved the collection, or a precedence rule with measured coverage): copying it again only
    # to hide it is pointless. Recorded on this provider's existing copy (``shadowed_by``), skipped.
    covered = await _covered_by(pool, scope=scope, provider=provider, collection=collection)
    if covered is not None:
        await lines.aclose()
        logger.info(
            "attribute index: %s/%s not ingested into %s: covered by %s in %s (%s)",
            provider,
            collection,
            scope,
            covered["provider"],
            covered["scope"],
            covered["reason"],
        )
        return {
            "provider": provider,
            "collection": collection,
            "revision": revision,
            "source_etag": _str_or_none(header.get("source_etag")),
            "rows": 0,
            "skipped": 0,
            "duplicates": 0,
            "keys": 0,
            "partition": None,
            "deduplicated_into": None,
            "shadowed_by": covered["provider"],
            "folded": [],
            "warnings": [
                *warnings,
                f"not ingested: {covered['provider']}'s copy of {collection} in {covered['scope']} takes "
                f"precedence ({covered['reason']})",
            ],
            "timings": {"ingest_ms": round((time.perf_counter() - t0) * 1000), "index_ms": 0, "swap_ms": 0},
        }

    # The provider store keeps its OWN partitions: it is what grants read and what apply-changes
    # patches, so it is never deduplicated into (or folded toward) the shared scope.
    dedup = dedup_enabled() and revision is not None and scope != PROVIDER_STORE_SCOPE

    if dedup and scope != SHARED_SCOPE:
        deduped = await _share_instead_of_copy(
            pool, scope=scope, provider=provider, collection=collection, revision=revision
        )
        if deduped is not None:
            await lines.aclose()
            logger.info(
                "attribute index: %s/%s@%s is already in %s; shared into %s instead of copied%s",
                provider,
                collection,
                revision,
                SHARED_SCOPE,
                scope,
                " (its older copy there folded)" if deduped["folded"] else "",
            )
            return {
                "provider": provider,
                "collection": collection,
                "revision": revision,
                "source_etag": _str_or_none(header.get("source_etag")),
                "rows": 0,
                "skipped": 0,
                "duplicates": 0,
                "keys": deduped["keys"],
                "partition": deduped["partition"],
                "deduplicated_into": SHARED_SCOPE,
                "folded": deduped["folded"],
                "warnings": warnings,
                "timings": {"ingest_ms": round((time.perf_counter() - t0) * 1000), "index_ms": 0, "swap_ms": 0},
            }

    excluded = _exclusion(header.get("index_exclude") or [])
    part_key = part_key_for(scope, provider, collection)
    canonical = partition_name_for(provider, collection, part_key)
    build = f"{_BUILD_PREFIX}{part_key}_{secrets.token_hex(4)}"
    loop = asyncio.get_running_loop()
    stats = _ValueStats()
    rows = skipped = duplicates = 0
    timings: dict[str, int] = {}

    async with pool.acquire() as conn:
        await conn.execute("SELECT pg_advisory_lock($1)", _lock_id(part_key))
        try:
            await _drop_leftovers(conn, part_key)
            # The partition constraint holds by construction (DEFAULT + CHECK), so ATTACH does
            # not scan the table to prove it.
            await conn.execute(
                f"""
                CREATE TABLE {_ident(build)} (
                    part_key    TEXT NOT NULL DEFAULT '{part_key}' CHECK (part_key = '{part_key}'),
                    node_id     TEXT COLLATE "C" NOT NULL,
                    parent_id   TEXT COLLATE "C",
                    full_name   TEXT COLLATE "C",
                    source_ref  TEXT,
                    kind        TEXT,
                    depth       INT,
                    attrs       JSONB NOT NULL DEFAULT '{{}}'::jsonb
                )
                """
            )
            try:

                async def flush(batch: list[bytes]) -> None:
                    nonlocal rows, skipped
                    records, bad = await loop.run_in_executor(None, _parse_batch, batch, excluded, stats)
                    skipped += bad
                    if records:
                        await conn.copy_records_to_table(build, records=records, columns=list(_NODE_COLUMNS))
                        rows += len(records)

                batch: list[bytes] = []
                async for line in lines:
                    batch.append(line)
                    if len(batch) >= batch_rows:
                        await flush(batch)
                        batch = []
                if batch:
                    await flush(batch)
                timings["ingest_ms"] = round((time.perf_counter() - t0) * 1000)

                t1 = time.perf_counter()
                await conn.execute("SET maintenance_work_mem = '256MB'")
                b = _ident(build)
                try:
                    await conn.execute(f"CREATE UNIQUE INDEX ON {b} (node_id)")
                except asyncpg.UniqueViolationError:
                    # A node listed twice: keep its first line, say how many were dropped.
                    status = await conn.execute(
                        f"DELETE FROM {b} a USING {b} d WHERE a.node_id = d.node_id AND a.ctid > d.ctid"
                    )
                    duplicates = int(status.split()[-1])
                    rows -= duplicates
                    warnings.append(f"{duplicates} duplicate node_id line(s) dropped (first one kept)")
                    await conn.execute(f"CREATE UNIQUE INDEX ON {b} (node_id)")
                await conn.execute(f"CREATE INDEX ON {b} USING gin (attrs jsonb_path_ops)")
                await conn.execute(f"CREATE INDEX ON {b} (full_name)")
                # What a patch's subtree deletion (a re-exported unit and its components) walks.
                await conn.execute(f"CREATE INDEX ON {b} (parent_id)")
                await conn.execute(f"CREATE INDEX ON {b} (kind, depth)")
                await conn.execute(f"ANALYZE {b}")
                await conn.execute("RESET maintenance_work_mem")
                timings["index_ms"] = round((time.perf_counter() - t1) * 1000)

                t2 = time.perf_counter()
                stats.finish()
                keys = sorted(stats.keys)
                high = sorted(stats.high)
                truncated = sorted(stats.truncated)
                unique = sorted(stats.near_unique)
                value_records = stats.records(part_key)
                async with conn.transaction():
                    await conn.execute("SET LOCAL lock_timeout = '60s'")
                    await _detach_and_drop(conn, canonical)
                    await conn.execute(f"ALTER TABLE {b} RENAME TO {_ident(canonical)}")
                    await conn.execute(
                        f"ALTER TABLE attr_nodes ATTACH PARTITION {_ident(canonical)} FOR VALUES IN ('{part_key}')"
                    )
                    await conn.execute("DELETE FROM attr_values WHERE part_key = $1", part_key)
                    if value_records:
                        await conn.copy_records_to_table(
                            "attr_values", records=value_records, columns=["part_key", "key", "value", "n"]
                        )
                    await conn.execute(
                        """
                        INSERT INTO attr_collections
                            (scope, provider, collection, revision, rows, source_etag, depth_base, ingested_at,
                             partition_name, part_key, keys, high_card_keys, truncated_keys, match_key,
                             coverage_hint, source_status, source_checked_at, near_unique_keys, value_stats_cap)
                        VALUES ($1, $2, $3, $4, $5, $6, $7, NOW(), $8, $9, $10, $11, $12, $13, $14::jsonb,
                                'listed', NOW(), $15, $16)
                        ON CONFLICT (scope, provider, collection) DO UPDATE SET
                            revision = EXCLUDED.revision, rows = EXCLUDED.rows, source_etag = EXCLUDED.source_etag,
                            depth_base = EXCLUDED.depth_base, ingested_at = EXCLUDED.ingested_at,
                            partition_name = EXCLUDED.partition_name, part_key = EXCLUDED.part_key,
                            keys = EXCLUDED.keys, high_card_keys = EXCLUDED.high_card_keys,
                            truncated_keys = EXCLUDED.truncated_keys, near_unique_keys = EXCLUDED.near_unique_keys,
                            value_stats_cap = EXCLUDED.value_stats_cap, match_key = EXCLUDED.match_key,
                            coverage_hint = EXCLUDED.coverage_hint, source_status = 'listed',
                            source_checked_at = NOW(), shadowed_by = NULL, shadowed_at = NULL
                        """,
                        scope,
                        provider,
                        collection,
                        revision,
                        rows,
                        _str_or_none(header.get("source_etag")),
                        _str_or_none(header.get("depth_base")),
                        canonical,
                        part_key,
                        keys,
                        high,
                        truncated,
                        match_key,
                        json.dumps(coverage_hint) if coverage_hint is not None else None,
                        unique,
                        ndjson.VALUE_STATS_MAX_DISTINCT,
                    )
                timings["swap_ms"] = round((time.perf_counter() - t2) * 1000)
            except BaseException:
                try:
                    await conn.execute(f"DROP TABLE IF EXISTS {_ident(build)}")
                except Exception:  # noqa: BLE001 - the next ingest of this partition clears it
                    pass
                raise
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", _lock_id(part_key))

    folded: list[dict] = []
    if dedup and scope == SHARED_SCOPE:
        folded = await _fold_same_revision_into_shared(
            pool, provider=provider, collection=collection, revision=revision
        )

    return {
        "provider": provider,
        "collection": collection,
        "revision": revision,
        "source_etag": _str_or_none(header.get("source_etag")),
        "rows": rows,
        "skipped": skipped,
        "duplicates": duplicates,
        "keys": len(keys),
        "partition": canonical,
        "deduplicated_into": None,
        "shadowed_by": None,
        "folded": folded,
        "warnings": warnings,
        "timings": timings,
    }
