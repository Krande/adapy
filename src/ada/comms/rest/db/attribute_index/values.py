"""Value listings of a key, and the backfill of value histograms."""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections import Counter
from typing import Any, Iterable, Optional

import asyncpg

from . import ndjson
from .base import (
    _PARTITION_RE,
    SEARCH_STATEMENT_TIMEOUT,
    SearchQueryError,
    _ident,
    _lock_id,
)
from .ndjson import VALUE_STATS_MAX_LEN, near_unique
from .query import encode_cursor
from .scopes import _partitions


async def list_attr_values(
    pool: asyncpg.Pool,
    *,
    scope: str,
    key: str,
    prefix: Optional[str] = None,
    limit: int = 50,
    provider: Optional[str] = None,
    collection: Optional[str] = None,
    shared_from: Optional[Iterable[str]] = None,
    read_from: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
) -> list[dict]:
    """The first page of the values of ``key`` (as text) across the matching collections, most
    frequent first -- :func:`attr_values`' ``values``."""
    res = await attr_values(
        pool,
        scope=scope,
        key=key,
        prefix=prefix,
        limit=limit,
        provider=provider,
        collection=collection,
        shared_from=shared_from,
        read_from=read_from,
        granted=granted,
    )
    return res["values"]


#: The most time one value listing spends scanning partitions whose key has no full histogram:
#: what is left of the request when it runs out is answered from what was read, flagged ``partial``.
VALUES_SCAN_BUDGET_S = 8.0
#: The most rows one partition's scan reads for a value listing (a sample of a huge partition).
VALUES_SCAN_ROW_CAP = 200_000
#: The most distinct matching values one partition's scan contributes (its commonest).
VALUES_SCAN_MAX_VALUES = 1_000
#: A page of values: by default, and at most.
VALUES_DEFAULT_LIMIT = 50
VALUES_MAX_LIMIT = 200
#: How a typed needle matches a value: at its start (index-backed), or anywhere in it.
VALUES_MATCH = ("prefix", "contains")

_ASCII_LOWER = str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")


def ascii_lower(s: str) -> str:
    """``s`` folded as Postgres' ``lower()`` folds text in the "C" collation: ASCII letters only."""
    return s.translate(_ASCII_LOWER)


def _prefix_upper(p: str) -> Optional[str]:
    """The least string above every string starting with ``p`` (code-point order, which is the "C"
    collation's byte order of UTF-8), or None when there is none to name."""
    for i in range(len(p) - 1, -1, -1):
        n = ord(p[i]) + 1
        if 0xD800 <= n <= 0xDFFF:
            n = 0xE000
        if n <= 0x10FFFF:
            return p[:i] + chr(n)
    return None


def values_fingerprint(
    key: str, needle: Optional[str], match: str, provider: Optional[str], collection: Optional[str]
) -> str:
    """What a values cursor is bound to: the key, the (folded) needle and how it matches, the
    partition filter. A cursor replayed against another listing is refused."""
    raw = json.dumps([key, needle, match, provider, collection.lower() if collection else None])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def _values_check(fp: str, n: int, value: str) -> str:
    return hashlib.sha256(json.dumps([fp, n, value]).encode("utf-8")).hexdigest()[:12]


def encode_values_cursor(n: int, value: str, fp: str) -> str:
    """The position after (``n``, ``value``) in (count desc, value asc) order. Opaque: base64 of the
    position, the listing's fingerprint and a check over both (an edited cursor is refused). It is
    a position, never a grant: what a page reads is decided per request."""
    return encode_cursor({"v": 1, "t": "values", "n": n, "x": value, "f": fp, "h": _values_check(fp, n, value)})


def decode_values_cursor(cursor: str, fp: str) -> tuple[int, str]:
    """``(n, value)`` of a cursor :func:`encode_values_cursor` made for this listing; anything else
    raises :class:`SearchQueryError` (a 400)."""
    bad = SearchQueryError("'cursor' is not one this API issued")
    try:
        doc = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
    except (ValueError, TypeError) as exc:
        raise bad from exc
    if not isinstance(doc, dict) or doc.get("v") != 1 or doc.get("t") != "values":
        raise bad
    n, value = doc.get("n"), doc.get("x")
    if isinstance(n, bool) or not isinstance(n, int) or n < 0 or not isinstance(value, str):
        raise bad
    if doc.get("f") != fp:
        raise SearchQueryError("'cursor' belongs to a different value listing; start again without one")
    if doc.get("h") != _values_check(fp, n, value):
        raise bad
    return n, value


def _value_kind(p: dict, key: str) -> str:
    """What a partition kept of ``key``: ``full`` (every value), ``top`` (its commonest), ``none``."""
    if key not in (p.get("high_card_keys") or []):
        return "full"
    return "top" if key in (p.get("truncated_keys") or []) else "none"


def _match_sql(expr: str, needle: Optional[str], match: str, args: list) -> str:
    """`` AND <expr matches needle>`` with its bind parameters appended to ``args``; ``expr`` is
    already folded (``lower(...)`` in "C"). A prefix is a range -- what a btree on the folded value
    answers whatever plan the statement gets."""
    if needle is None or needle == "":
        return ""
    if match == "contains":
        args.append(needle)
        return f" AND strpos({expr}, ${len(args)}::text) > 0"
    args.append(needle)
    sql = f' AND {expr} >= ${len(args)}::text COLLATE "C"'
    upper = _prefix_upper(needle)
    if upper is not None:
        args.append(upper)
        sql += f' AND {expr} < ${len(args)}::text COLLATE "C"'
    return sql


def _rank_key(item: tuple[str, int]) -> tuple[int, str]:
    return (-item[1], item[0])


def _after(item: tuple[str, int], after: Optional[tuple[int, str]]) -> bool:
    """Whether ``(value, n)`` comes after the cursor's ``(n, value)`` in (count desc, value asc)."""
    if after is None:
        return True
    n, value = after
    return item[1] < n or (item[1] == n and item[0] > value)


async def _histogram_page(
    conn,
    part_keys: list[str],
    key: str,
    needle: Optional[str],
    match: str,
    after: Optional[tuple[int, str]],
    limit: int,
) -> list[tuple[str, int]]:
    """One page of the summed histograms of ``part_keys`` -- keyset-paged in SQL, never offset.
    One partition reads its rows in index order (``attr_values_rank_idx``); several are summed per
    value first, each one's rows bounded by the cap."""
    args: list[Any] = [part_keys[0] if len(part_keys) == 1 else part_keys, key]
    where = _match_sql("lower(value)", needle, match, args)
    if len(part_keys) == 1:
        keyset = ""
        if after is not None:
            args += [after[0], after[1]]
            keyset = f' AND (n < ${len(args) - 1}::bigint OR (n = ${len(args) - 1}::bigint AND value > ${len(args)}::text COLLATE "C"))'
        args.append(limit)
        sql = (
            f"SELECT value, n FROM attr_values WHERE part_key = $1 AND key = $2{where}{keyset} "
            f"ORDER BY n DESC, value LIMIT ${len(args)}"
        )
    else:
        having = ""
        if after is not None:
            args += [after[0], after[1]]
            having = (
                f" HAVING (sum(n) < ${len(args) - 1}::bigint OR (sum(n) = ${len(args) - 1}::bigint "
                f'AND value > ${len(args)}::text COLLATE "C"))'
            )
        args.append(limit)
        sql = (
            f"SELECT value, sum(n)::bigint AS n FROM attr_values WHERE part_key = ANY($1::text[]) AND key = $2{where} "
            f"GROUP BY value{having} ORDER BY n DESC, value LIMIT ${len(args)}"
        )
    return [(r["value"], int(r["n"])) for r in await conn.fetch(sql, *args)]


async def _scan_values(
    conn, part: dict, key: str, needle: Optional[str], match: str, budget_s: float
) -> Optional[tuple[Counter, bool]]:
    """One partition's values of ``key`` matching ``needle``, by reading at most
    :data:`VALUES_SCAN_ROW_CAP` matching rows within ``budget_s``, in a savepoint (a timeout must not
    abort the request's transaction). ``(counts of the commonest VALUES_SCAN_MAX_VALUES, capped)``,
    or None when the budget ran out first. ``capped``: rows or values were left unread."""
    args: list[Any] = [key]
    cond = _match_sql('lower((attrs->>$1::text) COLLATE "C")', needle, match, args)
    args += [VALUES_SCAN_ROW_CAP, VALUES_SCAN_MAX_VALUES]
    try:
        async with conn.transaction():
            await conn.execute(f"SET LOCAL statement_timeout = {max(1, int(budget_s * 1000))}")
            rows = await conn.fetch(
                f"""
                SELECT v AS value, count(*) AS n, sum(count(*)) OVER () AS seen, count(*) OVER () AS groups
                FROM (SELECT attrs->>$1::text AS v FROM {_ident(part["partition_name"])}
                      WHERE attrs ? $1::text{cond} LIMIT ${len(args) - 1}) s
                GROUP BY v ORDER BY n DESC, v COLLATE "C" LIMIT ${len(args)}
                """,
                *args,
            )
    except asyncpg.QueryCanceledError:
        return None
    counts: Counter = Counter({r["value"]: int(r["n"]) for r in rows if r["value"] is not None})
    seen = int(rows[0]["seen"]) if rows else 0
    groups = int(rows[0]["groups"]) if rows else 0
    return counts, seen >= VALUES_SCAN_ROW_CAP or groups > VALUES_SCAN_MAX_VALUES


async def attr_values(
    pool: asyncpg.Pool,
    *,
    scope: str,
    key: str,
    prefix: Optional[str] = None,
    limit: int = 50,
    provider: Optional[str] = None,
    collection: Optional[str] = None,
    shared_from: Optional[Iterable[str]] = None,
    read_from: Optional[Iterable[str]] = None,
    granted: Optional[Iterable[tuple[str, Optional[str]]]] = None,
    budget_s: Optional[float] = None,
    cursor: Optional[str] = None,
    match: str = "prefix",
) -> dict:
    """One page of the values of ``key`` across the matching collections -- counts summed over
    partitions and scopes, ordered by count desc then value asc -- and how far it can be trusted:
    ``{values, next_cursor, mode, complete, truncated, partial}``.

    ``prefix`` matches case-insensitively (ASCII folding) at the value's start, or anywhere in it
    with ``match="contains"``. ``cursor`` is the previous page's ``next_cursor``: a keyset position,
    so pages never repeat or skip a value while the histograms stand still.

    ``mode`` says what the key is good for. ``browse``: every partition holding it kept its whole
    histogram and it is not near-unique (:func:`near_unique`), so its pages are read from
    ``attr_values`` alone -- exact, ``complete``. ``search``: a truncated key (``truncated_keys``), one
    without a histogram, or a near-unique one; listing it says nothing, so without a ``prefix`` the
    answer is empty. With one, full histograms answer from ``attr_values`` and every other partition
    is scanned for matching rows -- at most :data:`VALUES_SCAN_ROW_CAP` rows and
    :data:`VALUES_SCAN_MAX_VALUES` values of each, all scans within ``budget_s``
    (:data:`VALUES_SCAN_BUDGET_S`) -- and what was not read is reported ``partial`` (a partition
    whose scan ran out of time answers from its top-N histogram, if it has one)."""
    if match not in VALUES_MATCH:
        raise SearchQueryError(f"'match' must be one of {', '.join(VALUES_MATCH)}")
    limit = max(1, min(int(limit), VALUES_MAX_LIMIT))
    needle = ascii_lower(prefix) if prefix else None
    fp = values_fingerprint(key, needle, match if needle else "prefix", provider, collection)
    after = decode_values_cursor(cursor, fp) if cursor else None
    budget = VALUES_SCAN_BUDGET_S if budget_s is None else float(budget_s)
    partial = False
    async with pool.acquire() as conn, conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = '{SEARCH_STATEMENT_TIMEOUT}'")
        parts = await _partitions(
            conn,
            scope,
            [provider] if provider else None,
            [collection] if collection else None,
            shared_from=shared_from,
            read_from=read_from,
            granted=granted,
        )
        holding = [p for p in parts if key in (p["keys"] or [])]
        kinds = {p["part_key"]: _value_kind(p, key) for p in holding}
        hist = sorted(pk for pk, k in kinds.items() if k != "none")
        truncated = any(k == "top" for k in kinds.values())
        mode = "search" if any(k != "full" for k in kinds.values()) else "browse"
        if mode == "browse" and hist:
            spread = await conn.fetchrow(
                "SELECT count(DISTINCT value) AS d, COALESCE(sum(n), 0)::bigint AS r FROM attr_values "
                "WHERE part_key = ANY($1::text[]) AND key = $2",
                hist,
                key,
            )
            if near_unique(int(spread["d"]), int(spread["r"])):
                mode = "search"
        if mode == "search" and not needle:
            # A per-element key, or one too varied to list: typed into, never browsed.
            return {"values": [], "next_cursor": None, "mode": mode, "complete": False, "truncated": truncated,
                    "partial": False}  # fmt: skip
        if all(k == "full" for k in kinds.values()):
            ranked = await _histogram_page(conn, hist, key, needle, match, after, limit + 1) if hist else []
        else:
            per_part: dict[str, Counter] = {}
            if hist:
                args: list[Any] = [hist, key]
                where = _match_sql("lower(value)", needle, match, args)
                for r in await conn.fetch(
                    f"SELECT part_key, value, n FROM attr_values WHERE part_key = ANY($1::text[]) AND key = $2{where}",
                    *args,
                ):
                    per_part.setdefault(r["part_key"], Counter())[r["value"]] += int(r["n"])
            deadline = time.monotonic() + budget
            for p in holding:
                if kinds[p["part_key"]] == "full":
                    continue
                left = deadline - time.monotonic()
                scanned = await _scan_values(conn, p, key, needle, match, left) if left > 0.05 else None
                if scanned is None:
                    partial = True  # out of time: the partition answers from its histogram, if any
                    continue
                counts, capped = scanned
                partial = partial or capped
                per_part[p["part_key"]] = counts
            totals: Counter = Counter()
            for counts in per_part.values():
                totals.update(counts)
            ranked = sorted((kv for kv in totals.items() if _after(kv, after)), key=_rank_key)[: limit + 1]
    page = ranked[:limit]
    more = len(ranked) > limit
    return {
        "values": [{"value": v, "count": n} for v, n in page],
        "next_cursor": encode_values_cursor(page[-1][1], page[-1][0], fp) if more else None,
        "mode": mode,
        # Every matching value was counted exactly (a histogram of every value, or a scan that read
        # every matching row): paging reaches all of them.
        "complete": not partial,
        "truncated": truncated,
        "partial": partial,
    }


#: How long one backfill statement (one key of one partition) may run.
BACKFILL_STATEMENT_TIMEOUT_MS = 300_000

_WITH_KEY = "ARRAY(SELECT DISTINCT unnest({col} || ARRAY[$2::text]) ORDER BY 1)"


async def _backfill_key(conn, part_key: str, partition_name: str, key: str) -> dict:
    """One key of one partition, inside the caller's transaction: count its values once (into a
    temp table), then store what the current rules keep. ``{outcome, values}``."""
    await conn.execute(
        'CREATE TEMP TABLE attr_backfill_counts (value TEXT COLLATE "C", n BIGINT NOT NULL) ON COMMIT DROP'
    )
    await conn.execute(
        f"""
        INSERT INTO attr_backfill_counts (value, n)
        SELECT attrs->>$1::text, count(*) FROM {_ident(partition_name)}
        WHERE attrs ? $1::text AND attrs->>$1::text IS NOT NULL GROUP BY 1
        """,
        key,
    )
    spread = await conn.fetchrow(
        "SELECT count(*) AS d, COALESCE(sum(n), 0)::bigint AS r, count(*) FILTER (WHERE length(value) > $1) AS long "
        "FROM attr_backfill_counts",
        VALUE_STATS_MAX_LEN,
    )
    distinct, rows, long = int(spread["d"]), int(spread["r"]), int(spread["long"])
    await conn.execute("DELETE FROM attr_values WHERE part_key = $1 AND key = $2", part_key, key)
    if not long and distinct <= ndjson.VALUE_STATS_MAX_DISTINCT:
        outcome, limit = "complete", None
        flags = (
            "high_card_keys = array_remove(high_card_keys, $2), truncated_keys = array_remove(truncated_keys, $2), "
            "near_unique_keys = array_remove(near_unique_keys, $2)"
        )
    elif near_unique(distinct, rows):
        outcome, limit = "near_unique", 0
        flags = f"truncated_keys = array_remove(truncated_keys, $2), near_unique_keys = {_WITH_KEY.format(col='near_unique_keys')}"
    else:
        outcome, limit = "truncated", ndjson.VALUE_STATS_TOP_N
        flags = f"truncated_keys = {_WITH_KEY.format(col='truncated_keys')}, near_unique_keys = array_remove(near_unique_keys, $2)"
    stored = 0
    if limit != 0:
        status = await conn.execute(
            """
            INSERT INTO attr_values (part_key, key, value, n)
            SELECT $1, $2, value, n FROM attr_backfill_counts WHERE length(value) <= $3
            ORDER BY n DESC, value LIMIT $4
            """,
            part_key,
            key,
            VALUE_STATS_MAX_LEN,
            limit,
        )
        stored = int(status.split()[-1])
    await conn.execute(f"UPDATE attr_collections SET {flags} WHERE part_key = $1", part_key, key)
    return {"outcome": outcome, "values": stored}


async def pending_value_backfill(
    pool: asyncpg.Pool, *, scope: Optional[str] = None, provider: Optional[str] = None, collection: Optional[str] = None
) -> list[dict]:
    """The partitions whose value histograms are older than the current rules:
    ``[{scope, provider, collection, rows, keys}]``, largest first. Pending keys are the
    high-cardinality ones with no histogram (ingested before top-N histograms) and -- in a set
    histogrammed under a smaller cap (``value_stats_cap``) -- the truncated ones too, which the
    current cap may hold whole. Near-unique keys are never pending: they keep no histogram."""
    rows = await pool.fetch(
        """
        SELECT scope, provider, collection, rows, partition_name, part_key,
               ARRAY(SELECT unnest(high_card_keys)
                     EXCEPT SELECT unnest(near_unique_keys)
                     EXCEPT SELECT unnest(CASE WHEN value_stats_cap >= $4 THEN truncated_keys ELSE '{}' END)
                     ORDER BY 1) AS pending
        FROM attr_collections
        WHERE ($1::text IS NULL OR scope = $1) AND ($2::text IS NULL OR provider = $2)
          AND ($3::text IS NULL OR collection = $3)
        ORDER BY rows DESC
        """,
        scope,
        provider,
        collection.lower() if collection else None,
        ndjson.VALUE_STATS_MAX_DISTINCT,
    )
    return [
        {
            "scope": r["scope"],
            "provider": r["provider"],
            "collection": r["collection"],
            "rows": int(r["rows"]),
            "partition_name": r["partition_name"],
            "part_key": r["part_key"],
            "keys": list(r["pending"]),
        }
        for r in rows
        if r["pending"] and _PARTITION_RE.match(r["partition_name"])
    ]


async def backfill_value_histograms(
    pool: asyncpg.Pool,
    *,
    scope: Optional[str] = None,
    provider: Optional[str] = None,
    collection: Optional[str] = None,
    max_seconds: float = 20.0,
    dry_run: bool = False,
) -> dict:
    """Bring partitions histogrammed under older rules (:func:`pending_value_backfill`) to the
    current ones, key by key, as an ingest would have left them:

    * at most :data:`VALUE_STATS_MAX_DISTINCT` distinct values, none too long: the whole histogram,
      and the key leaves ``high_card_keys`` / ``truncated_keys`` (``outcome: "complete"``);
    * near-unique (:func:`near_unique`): no histogram, listed in ``near_unique_keys``;
    * otherwise its top :data:`VALUE_STATS_TOP_N` values, listed in ``truncated_keys``.

    A partition whose every pending key is done records the current cap (``value_stats_cap``).
    Bounded per call -- keys are done until ``max_seconds`` have passed (at least one), each
    committed on its own, so an admin action (or a CLI loop) calls this again until ``remaining``
    is 0 and an ingress timeout never loses work. A partition being ingested (its advisory lock
    held) is skipped this round."""
    pending = await pending_value_backfill(pool, scope=scope, provider=provider, collection=collection)
    if dry_run:
        return {"dry_run": True, "done": [], "remaining": sum(len(p["keys"]) for p in pending), "partitions": pending}
    deadline = time.monotonic() + max_seconds
    done: list[dict] = []
    errors: list[str] = []
    for p in pending:
        if done and time.monotonic() > deadline:
            break
        async with pool.acquire() as conn:
            if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", _lock_id(p["part_key"])):
                continue
            try:
                finished = True
                for k in p["keys"]:
                    if done and time.monotonic() > deadline:
                        finished = False
                        break
                    try:
                        async with conn.transaction():
                            await conn.execute(f"SET LOCAL statement_timeout = {BACKFILL_STATEMENT_TIMEOUT_MS}")
                            entry = await _backfill_key(conn, p["part_key"], p["partition_name"], k)
                        done.append({"provider": p["provider"], "collection": p["collection"], "scope": p["scope"],
                                     "key": k, **entry})  # fmt: skip
                    except Exception as exc:  # noqa: BLE001 - one key's failure is reported, not fatal
                        finished = False
                        errors.append(f"{p['provider']}/{p['collection']} {k}: {exc}")
                if finished:
                    await conn.execute(
                        "UPDATE attr_collections SET value_stats_cap = GREATEST(value_stats_cap, $2) WHERE part_key = $1",
                        p["part_key"],
                        ndjson.VALUE_STATS_MAX_DISTINCT,
                    )
            finally:
                await conn.execute("SELECT pg_advisory_unlock($1)", _lock_id(p["part_key"]))
    left = await pending_value_backfill(pool, scope=scope, provider=provider, collection=collection)
    return {"dry_run": False, "done": done, "remaining": sum(len(p["keys"]) for p in left), "errors": errors}
