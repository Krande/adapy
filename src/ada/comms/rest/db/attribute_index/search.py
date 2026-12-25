"""Reading the index: search, node attributes, collections and keys."""

from __future__ import annotations

import time
from typing import Iterable, Optional

import asyncpg

from .._common import _loads_jsonb
from .base import PATH_MAX_DEPTH, SEARCH_STATEMENT_TIMEOUT, _ident, _iso
from .query import SearchQuery, build_filters, decode_cursor, encode_cursor
from .scopes import _label, _order, _origin, _partitions

_SELECT_COLUMNS = "node_id, parent_id, full_name, source_ref, kind, depth, attrs"


async def _paths(conn, part: dict, rows: list[dict]) -> None:
    """Ancestors of each row (root first, the row itself excluded), one recursive walk per
    partition for the whole page."""
    starts = [r for r in rows if r["parent_id"]]
    for r in rows:
        r["path"] = []
    if not starts:
        return
    table = _ident(part["partition_name"])
    found = await conn.fetch(
        f"""
        WITH RECURSIVE anc AS (
            SELECT s.start, n.node_id, n.parent_id, n.full_name, n.kind, n.depth, 1 AS lvl
            FROM unnest($1::text[], $2::text[]) AS s(start, pid)
            JOIN {table} n ON n.node_id = s.pid COLLATE "C"
            UNION ALL
            SELECT a.start, n.node_id, n.parent_id, n.full_name, n.kind, n.depth, a.lvl + 1
            FROM anc a JOIN {table} n ON n.node_id = a.parent_id
            WHERE a.lvl < {PATH_MAX_DEPTH}
        )
        SELECT start, node_id, full_name, kind, depth, lvl FROM anc
        """,
        [r["node_id"] for r in starts],
        [r["parent_id"] for r in starts],
    )
    by_start: dict[str, list] = {}
    for f in found:
        by_start.setdefault(f["start"], []).append(f)
    for r in starts:
        chain = sorted(by_start.get(r["node_id"], []), key=lambda f: -f["lvl"])
        r["path"] = [
            {"node_id": f["node_id"], "full_name": f["full_name"], "kind": f["kind"], "depth": f["depth"]}
            for f in chain
        ]


async def search_attributes(
    pool: asyncpg.Pool,
    *,
    scope: str,
    query: SearchQuery,
    shared_from: Optional[Iterable[str]] = None,
    viewer: Optional[str] = None,
    read_from: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
) -> dict:
    """One page of the contract's search response for ``scope``, plus the partitions shared into it
    from ``shared_from``, every partition of ``read_from`` and the provider store's partitions of
    the ``granted`` datasets (see :func:`_partitions`). ``viewer`` (the caller's sub) is only for
    the rows' ``scope_wire`` (:func:`scope_wire`)."""
    t0 = time.perf_counter()
    fp = query.fingerprint()
    cur = decode_cursor(query.cursor, fp) if query.cursor else None
    where_sql, args = build_filters(query)
    after_arg = len(args) + 1
    limit_arg = len(args) + 2

    out_rows: list[dict] = []
    next_cursor = None
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = '{SEARCH_STATEMENT_TIMEOUT}'")
        parts = await _partitions(
            conn,
            scope,
            query.providers,
            query.collections,
            exclude_providers=query.exclude_providers,
            exclude_collections=query.exclude_collections,
            shared_from=shared_from,
            read_from=read_from,
            partitions=query.partitions,
            exclude_partitions=query.exclude_partitions,
            granted=granted,
        )

        counts: dict[str, int]
        if cur and isinstance(cur.get("counts"), dict):
            counts = {str(k): int(v) for k, v in cur["counts"].items()}
        else:
            counts = {}
            for part in parts:
                label = _label(part)
                if not query.filtered:
                    counts[label] = int(part["rows"])
                    continue
                counts[label] = int(
                    await conn.fetchval(
                        f"SELECT COUNT(*) FROM {_ident(part['partition_name'])} WHERE {where_sql}", *args
                    )
                )

        # A cursor issued before shares existed carries no origin: it stood in an own partition.
        if cur:
            origin = cur.get("s", scope)
            position = _order(
                {"provider": cur["p"], "collection": cur["c"], "shared": origin != scope, "scope": origin}
            )
        else:
            position = None
        page: list[tuple[dict, dict]] = []
        for part in parts:
            pos = _order(part)
            if position is not None and pos < position:
                continue
            label = _label(part)
            if counts.get(label) == 0:
                continue
            need = query.limit + 1 - len(page)
            after = cur["n"] if position is not None and pos == position else None
            sql = (
                f"SELECT {_SELECT_COLUMNS} FROM {_ident(part['partition_name'])} WHERE {where_sql}"
                + (f" AND node_id > ${after_arg}::text" if after is not None else "")
                + f" ORDER BY node_id LIMIT ${limit_arg if after is not None else after_arg}::int"
            )
            params = [*args, after, need] if after is not None else [*args, need]
            for r in await conn.fetch(sql, *params):
                page.append((part, dict(r)))
            if len(page) > query.limit:
                break

        if len(page) > query.limit:
            page = page[: query.limit]
            last_part, last_row = page[-1]
            next_cursor = encode_cursor(
                {
                    "v": 1,
                    "f": fp,
                    "p": last_part["provider"],
                    "c": last_part["collection"],
                    "s": last_part["scope"],
                    "n": last_row["node_id"],
                    "counts": counts,
                }
            )

        by_part: dict[str, tuple[dict, list[dict]]] = {}
        for part, r in page:
            by_part.setdefault(part["part_key"], (part, []))[1].append(r)
        for part, rows in by_part.values():
            await _paths(conn, part, rows)

    select = set(query.select) if query.select else None
    for part, r in page:
        attrs = _loads_jsonb(r["attrs"]) or {}
        if select is not None:
            attrs = {k: v for k, v in attrs.items() if k in select}
        out_rows.append(
            {
                "provider": part["provider"],
                "collection": part["collection"],
                **_origin(part, viewer),
                "node_id": r["node_id"],
                "parent_id": r["parent_id"],
                "full_name": r["full_name"],
                "source_ref": r["source_ref"],
                "kind": r["kind"],
                "depth": r["depth"],
                "attrs": attrs,
                "path": r.get("path", []),
            }
        )
    return {
        "rows": out_rows,
        "next_cursor": next_cursor,
        "counts": counts,
        # `counts` spelled out, so no client has to split its keys.
        "partitions": [
            {
                "key": _label(part),
                "provider": part["provider"],
                "collection": part["collection"],
                **_origin(part, viewer),
                "count": counts.get(_label(part), 0),
            }
            for part in parts
            if _label(part) in counts
        ],
        "took_ms": round((time.perf_counter() - t0) * 1000),
    }


async def node_attributes(
    pool: asyncpg.Pool,
    *,
    scope: str,
    provider: str,
    collection: str,
    node_id: Optional[str] = None,
    full_name: Optional[str] = None,
    shared_from: Optional[Iterable[str]] = None,
    viewer: Optional[str] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
) -> dict:
    """One node's row, by ``node_id`` or by ``full_name`` (exactly one), from the partitions of
    (provider, collection) readable in ``scope`` (:func:`_partitions`), the scope's own first.

    ``{indexed, node, ambiguous}``: ``indexed`` says whether any such partition exists, ``node`` is
    the row (the search hit's fields, without ``path``) or None. A name that names several nodes of
    one partition answers no node and ``ambiguous``. Both lookups are unique / btree probes."""
    if (node_id is None) == (full_name is None):
        raise ValueError("exactly one of node_id and full_name")
    column, value = ("node_id", node_id) if node_id is not None else ("full_name", full_name)
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = '{SEARCH_STATEMENT_TIMEOUT}'")
        parts = await _partitions(
            conn, scope, [provider], [collection], shared_from=shared_from, granted=granted, precedence=False
        )
        for part in parts:
            rows = await conn.fetch(
                f"SELECT {_SELECT_COLUMNS} FROM {_ident(part['partition_name'])} "
                f'WHERE {column} = $1::text COLLATE "C" LIMIT 2',
                value,
            )
            if len(rows) > 1:
                return {"indexed": True, "node": None, "ambiguous": True}
            if rows:
                r = rows[0]
                return {
                    "indexed": True,
                    "ambiguous": False,
                    "node": {
                        "provider": part["provider"],
                        "collection": part["collection"],
                        **_origin(part, viewer),
                        "revision": part["revision"],
                        "node_id": r["node_id"],
                        "parent_id": r["parent_id"],
                        "full_name": r["full_name"],
                        "source_ref": r["source_ref"],
                        "kind": r["kind"],
                        "depth": r["depth"],
                        "attrs": _loads_jsonb(r["attrs"]) or {},
                    },
                }
    return {"indexed": bool(parts), "node": None, "ambiguous": False}


#: Node ids plus full names one API lookup (``.../assets/search/nodes``) may name.
NODES_LOOKUP_MAX = 5000


async def nodes_attributes(
    pool: asyncpg.Pool,
    *,
    scope: str,
    collection: str,
    node_ids: Iterable[str] = (),
    full_names: Iterable[str] = (),
    keys: Optional[Iterable[str]] = None,
    ancestors: int = 0,
    providers: Optional[Iterable[str]] = None,
    shared_from: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
) -> dict:
    """Many nodes of ``collection`` at once, by ``node_ids`` and/or ``full_names``, from every
    partition of it readable in ``scope`` (``providers`` narrows them). One query per partition.

    ``{indexed, nodes, ancestors}``: ``nodes`` are the matched rows (``node_id, parent_id,
    full_name, kind, attrs, provider, providers``); ``ancestors`` the distinct rows up to
    ``ancestors`` levels above them, keyed by node id, so a caller rebuilds each chain through
    ``parent_id``. ``keys`` restricts ``attrs`` to those keys.

    ONE ROW PER NODE. Of one provider's partitions the scope's own answers before a shared one,
    whole. Rows of the same node from different providers are merged
    (:func:`ada.assets.attribute_lookup.merge_provider_rows`): the row with the most attributes
    (counted before ``keys`` applies, so the leader does not depend on the keys asked for) leads
    and wins every key both have; the others add the keys it lacks. ``provider`` names the leader,
    ``providers`` every provider that answered."""
    from ada.assets.attribute_lookup import merge_provider_rows

    ids = sorted({str(n) for n in node_ids if n})
    names = sorted({str(n) for n in full_names if n})
    want = sorted({str(k) for k in keys}) if keys is not None else None
    depth = max(0, min(int(ancestors), PATH_MAX_DEPTH))
    attrs_sql = (
        "attrs"
        if want is None
        else "COALESCE((SELECT jsonb_object_agg(e.key, e.value) FROM jsonb_each(t.attrs) e "
        "WHERE e.key = ANY($4::text[])), '{}'::jsonb)"
    )
    # node id -> provider -> (row, attribute count); dicts keep first-seen order.
    hit_rows: dict[str, dict[str, tuple[dict, int]]] = {}
    above_rows: dict[str, dict[str, tuple[dict, int]]] = {}

    def _one(by_provider: dict[str, tuple[dict, int]]) -> dict:
        if len(by_provider) == 1:
            row, _ = next(iter(by_provider.values()))
            return {**row, "providers": [row["provider"]]}
        rows, sizes = zip(*by_provider.values())
        return merge_provider_rows(list(rows), list(sizes))

    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = '{SEARCH_STATEMENT_TIMEOUT}'")
        parts = await _partitions(
            conn,
            scope,
            list(providers) if providers else None,
            [collection],
            shared_from=shared_from,
            granted=granted,
            # Merges every provider's row of a node on purpose: precedence would drop the keys
            # only the lower-ranked provider carries.
            precedence=False,
        )
        if not (ids or names):
            return {"indexed": bool(parts), "nodes": [], "ancestors": {}}
        for part in parts:
            table = _ident(part["partition_name"])
            rows = await conn.fetch(
                f"""
                WITH RECURSIVE hit AS MATERIALIZED (
                    SELECT node_id, parent_id FROM {table} WHERE node_id = ANY($1::text[] COLLATE "C")
                    UNION
                    SELECT node_id, parent_id FROM {table} WHERE full_name = ANY($2::text[] COLLATE "C")
                ), anc(node_id, parent_id, lvl) AS (
                    SELECT p.node_id, p.parent_id, 1
                    FROM {table} p WHERE p.node_id = ANY(ARRAY(SELECT DISTINCT parent_id FROM hit))
                        AND $3::int > 0
                    UNION
                    SELECT p.node_id, p.parent_id, a.lvl + 1
                    FROM anc a JOIN {table} p ON p.node_id = a.parent_id WHERE a.lvl < $3::int
                ), wanted AS (
                    SELECT node_id, 0 AS lvl FROM hit
                    UNION ALL
                    SELECT node_id, min(lvl) FROM anc WHERE node_id NOT IN (SELECT node_id FROM hit) GROUP BY node_id
                )
                SELECT w.lvl, t.node_id, t.parent_id, t.full_name, t.kind, {attrs_sql} AS attrs,
                       (SELECT count(*) FROM jsonb_object_keys(t.attrs))::int AS n_attrs
                FROM {table} t JOIN wanted w ON t.node_id = w.node_id
                WHERE t.node_id = ANY(ARRAY(SELECT node_id FROM wanted))
                """,
                ids,
                names,
                depth,
                *([want] if want is not None else []),
            )
            for r in rows:
                row = {
                    "node_id": r["node_id"],
                    "parent_id": r["parent_id"],
                    "full_name": r["full_name"],
                    "kind": r["kind"],
                    "attrs": _loads_jsonb(r["attrs"]) or {},
                    "provider": part["provider"],
                }
                into = hit_rows if r["lvl"] == 0 else above_rows
                # Partitions come own before shared per provider: the first answer of a provider stands.
                into.setdefault(r["node_id"], {}).setdefault(part["provider"], (row, r["n_attrs"] or 0))
    return {
        "indexed": bool(parts),
        "nodes": [_one(by_provider) for by_provider in hit_rows.values()],
        "ancestors": {node_id: _one(by_provider) for node_id, by_provider in above_rows.items()},
    }


async def list_attr_collections(
    pool: asyncpg.Pool,
    *,
    scope: str,
    shared_from: Optional[Iterable[str]] = None,
    viewer: Optional[str] = None,
    read_from: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
) -> list[dict]:
    """One entry per partition searchable in ``scope``: its own, then (per collection) the ones
    shared into it from ``shared_from`` (and every one of ``read_from``, and the provider store's
    of the ``granted`` datasets), each saying its origin and its ``key`` -- the name a search's
    ``partitions`` / ``exclude_partitions`` and ``counts`` use."""
    async with pool.acquire() as conn:
        parts = await _partitions(conn, scope, shared_from=shared_from, read_from=read_from, granted=granted)
    return [
        {
            "key": _label(p),
            "provider": p["provider"],
            "collection": p["collection"],
            **_origin(p, viewer),
            "revision": p["revision"],
            "rows": int(p["rows"]),
            "source_etag": p["source_etag"],
            "ingested_at": _iso(p["ingested_at"]),
        }
        for p in parts
    ]


async def list_attr_keys(
    pool: asyncpg.Pool,
    *,
    scope: str,
    provider: Optional[str] = None,
    collection: Optional[str] = None,
    shared_from: Optional[Iterable[str]] = None,
    read_from: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
) -> list[str]:
    """Every attribute key of the matching collections, sorted (byte order: keys are case-sensitive)."""
    async with pool.acquire() as conn:
        parts = await _partitions(
            conn,
            scope,
            [provider] if provider else None,
            [collection] if collection else None,
            shared_from=shared_from,
            read_from=read_from,
            granted=granted,
        )
    keys: set[str] = set()
    for p in parts:
        keys.update(p["keys"] or [])
    return sorted(keys)
