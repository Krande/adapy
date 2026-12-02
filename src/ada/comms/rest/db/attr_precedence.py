"""One copy per collection ACROSS PROVIDERS: overlap detection, provider precedence, resolving.

Two providers may index the same collection -- one exports it from the design system, another
from a viewer's cache of it. The duplicate tools of :mod:`.attribute_index` compare one provider's
copies across scopes; this module compares DIFFERENT providers' copies of one collection, which
share no node ids by design (each provider mints its own), so a node is matched by ``full_name``,
falling back to ``source_ref`` (or the reverse, when a provider's header names ``match_key``).

OVERLAP IS MEASURED, NEVER ASSUMED (:func:`refresh_overlaps`). For each pair of partitions of one
collection held by two providers, a row-level sample of ~5,000 rows of each side (``TABLESAMPLE
BERNOULLI``: rows drawn independently, not whole pages of one subtree) is looked up in the other's
btree on ``full_name``: ``a_in_b`` is the share of A's sampled nodes that B holds too. The result is
cached in ``attr_overlaps`` (migration 059), because measuring reads both partitions. Before a
DROP the sample is not trusted: the loser's coverage in the winner is counted over ALL its rows
(:func:`exact_coverage`, under a statement timeout) and cached per direction with the partitions it
was counted on (migration 061); a loser whose exact count times out is refused for a drop.

PRECEDENCE IS AN ADMIN'S RULE (``attr_provider_precedence``): an ordered provider list per scope
pattern (``*``, ``projects/*``, an exact scope) and optionally per collection; the most specific
rule that matches applies (:func:`rule_for`). A rule alone hides nothing at query time: a
partition is skipped (:func:`apply_precedence`) only when

* it is ``shadowed_by`` a provider whose partition of the same collection is readable in the same
  request (an admin resolved it, :func:`resolve`), or
* a rule ranks another provider above it, that provider's partition is readable in the same
  request, AND the measured coverage of the loser in the winner is at least the rule's
  ``min_coverage``.

So a search never loses rows that only the hidden copy held, and a caller who cannot read the
winner keeps reading the loser.

RESOLVING (:func:`resolve`) is how the admin gets down to one copy: for each collection, every other
provider's partition loses to ``keep_provider``'s -- shadowed (kept on disk, never read) or
dropped. A loser in a scope that cannot read the winner yet is resolved together with the
provider grant that makes the winner readable there (the store's partition through
``provider_grants``), granted FIRST, in the same transaction that shadows it. A loser whose
measured coverage is below ``min_coverage`` is refused. A resolve is previewed first
(:func:`preview_resolve`, its plan stored under a token beside the purge previews in ``db_purges``)
and confirmed with that token and the identical spec (:func:`confirm_resolve`): only the losers the
preview showed, still unchanged, are resolved. Every decision is kept in
``attr_resolutions``, which ingest and sweeps consult (:func:`covering_provider`), so a later ingest
or sweep of the loser does not bring it back.
"""

from __future__ import annotations

import fnmatch
import json
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Iterable, Optional

import asyncpg

from ada.config import logger

from . import attribute_index as ai

MODES = ("shadow", "drop")
DEFAULT_MIN_COVERAGE = 0.95
GLOBAL_PATTERN = "*"
#: Columns a provider may name as its cross-provider ``match_key`` (attribute-index header).
MATCH_KEYS = ("full_name", "source_ref")

#: The rows a row-level sample targets when measuring overlap (a smaller partition is read whole).
SAMPLE_MAX = 5_000
#: Ceiling on one pair's measuring statements: a slow fallback scan reports what it has.
OVERLAP_STATEMENT_TIMEOUT_MS = 60_000
#: Rows a row-level sample may return at most (its percentage targets :data:`SAMPLE_MAX`).
SAMPLE_CAP = 2 * SAMPLE_MAX
#: Ceiling on one exact coverage count (one loser against its winner) before a drop.
EXACT_STATEMENT_TIMEOUT_MS = 60_000


class PrecedenceError(ValueError):
    """A precedence rule or resolve request that cannot be accepted -- a 400, worded for the admin."""


# --- rules ----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rule:
    scope_pattern: str
    collection: Optional[str]
    providers: tuple[str, ...]
    mode: str = "shadow"
    min_coverage: float = DEFAULT_MIN_COVERAGE
    set_by: Optional[str] = None
    set_at: Optional[str] = None

    def rank(self, provider: str) -> Optional[int]:
        """The provider's place in the order (0 wins), or None when the rule does not name it."""
        try:
            return self.providers.index(provider)
        except ValueError:
            return None

    def doc(self) -> dict:
        return {
            "scope_pattern": self.scope_pattern,
            "collection": self.collection,
            "providers": list(self.providers),
            "mode": self.mode,
            "min_coverage": self.min_coverage,
            "set_by": self.set_by,
            "set_at": self.set_at,
        }


def scope_specificity(pattern: str, scope: str) -> Optional[int]:
    """How specifically ``pattern`` matches ``scope``: 2 exactly, 1 by a glob (``projects/*``), 0 for
    the global ``*``; None when it does not match."""
    if pattern == GLOBAL_PATTERN:
        return 0
    if pattern == scope:
        return 2
    if any(ch in pattern for ch in "*?[") and fnmatch.fnmatchcase(scope, pattern):
        return 1
    return None


def rule_for(rules: Iterable[Rule], scope: str, collection: str) -> Optional[Rule]:
    """The most specific rule for (scope, collection): a collection rule over a scope-wide one, then
    an exact scope over a glob over the global default; the newest of equals."""
    best: Optional[tuple[tuple, Rule]] = None
    for r in rules:
        if r.collection is not None and r.collection != collection:
            continue
        s = scope_specificity(r.scope_pattern, scope)
        if s is None:
            continue
        key = (r.collection is not None, s, r.set_at or "")
        if best is None or key > best[0]:
            best = (key, r)
    return best[1] if best else None


def parse_rule(raw: Any) -> Rule:
    """One rule from a request body, checked. Raises :class:`PrecedenceError`."""
    if not isinstance(raw, dict):
        raise PrecedenceError("a rule is an object: {scope_pattern, collection?, providers, mode?, min_coverage?}")
    pattern = raw.get("scope_pattern", GLOBAL_PATTERN)
    if not isinstance(pattern, str) or not pattern.strip():
        raise PrecedenceError("'scope_pattern' must be '*', a glob such as 'projects/*', or a scope")
    collection = raw.get("collection")
    if collection is not None and (not isinstance(collection, str) or not collection.strip()):
        raise PrecedenceError("'collection' must be a collection name, or omitted for every collection")
    providers = raw.get("providers")
    if (
        not isinstance(providers, list)
        or len(providers) < 2
        or not all(isinstance(p, str) and p.strip() for p in providers)
        or len({p.strip() for p in providers}) != len(providers)
    ):
        raise PrecedenceError("'providers' is the order of at least two distinct providers, the winner first")
    mode = raw.get("mode", "shadow")
    if mode not in MODES:
        raise PrecedenceError(f"'mode' is one of {', '.join(MODES)}")
    try:
        cov = float(raw.get("min_coverage", DEFAULT_MIN_COVERAGE))
    except (TypeError, ValueError) as exc:
        raise PrecedenceError("'min_coverage' is a fraction in (0, 1]") from exc
    if not 0 < cov <= 1:
        raise PrecedenceError("'min_coverage' is a fraction in (0, 1]")
    return Rule(
        scope_pattern=pattern.strip(),
        collection=collection.strip().lower() if collection else None,
        providers=tuple(p.strip() for p in providers),
        mode=mode,
        min_coverage=cov,
    )


def parse_rules(raw: Any) -> list[Rule]:
    if not isinstance(raw, list):
        raise PrecedenceError("body: {rules: [{scope_pattern, collection?, providers, mode?, min_coverage?}]}")
    rules = [parse_rule(r) for r in raw]
    seen: set[tuple[str, Optional[str]]] = set()
    for r in rules:
        ident = (r.scope_pattern, r.collection)
        if ident in seen:
            raise PrecedenceError(f"two rules for scope {r.scope_pattern!r} and collection {r.collection or '*'!r}")
        seen.add(ident)
    return rules


def _rule_of(r) -> Rule:
    at = r["set_at"]
    return Rule(
        scope_pattern=r["scope_pattern"],
        collection=r["collection"],
        providers=tuple(r["providers"] or ()),
        mode=r["mode"],
        min_coverage=float(r["min_coverage"]),
        set_by=r["set_by"],
        set_at=at.isoformat() if isinstance(at, datetime) else at,
    )


_RULE_COLS = "scope_pattern, collection, providers, mode, min_coverage, set_by, set_at"


async def get_rules(conn) -> list[Rule]:
    rows = await conn.fetch(
        f"SELECT {_RULE_COLS} FROM attr_provider_precedence ORDER BY scope_pattern, collection NULLS FIRST"
    )
    return [_rule_of(r) for r in rows]


async def set_rules(pool: asyncpg.Pool, rules: list[Rule], *, set_by: Optional[str]) -> list[Rule]:
    """Replace every rule with ``rules`` in one transaction (what the admin's editor saves)."""
    async with pool.acquire() as conn, conn.transaction():
        await conn.execute("DELETE FROM attr_provider_precedence")
        for r in rules:
            await _insert_rule(conn, r, set_by)
        return await get_rules(conn)


async def upsert_rule(pool: asyncpg.Pool, rule: Rule, *, set_by: Optional[str]) -> Rule:
    """Create or replace the one rule of (scope_pattern, collection)."""
    async with pool.acquire() as conn:
        await _insert_rule(conn, rule, set_by)
        row = await conn.fetchrow(
            f"SELECT {_RULE_COLS} FROM attr_provider_precedence "
            "WHERE scope_pattern = $1 AND collection IS NOT DISTINCT FROM $2",
            rule.scope_pattern,
            rule.collection,
        )
    return _rule_of(row)


async def delete_rule(pool: asyncpg.Pool, *, scope_pattern: str, collection: Optional[str]) -> bool:
    status = await pool.execute(
        "DELETE FROM attr_provider_precedence WHERE scope_pattern = $1 AND collection IS NOT DISTINCT FROM $2",
        scope_pattern,
        collection.lower() if collection else None,
    )
    return status.split()[-1] != "0"


async def _insert_rule(conn, r: Rule, set_by: Optional[str]) -> None:
    await conn.execute(
        """
        INSERT INTO attr_provider_precedence (scope_pattern, collection, providers, mode, min_coverage, set_by)
        VALUES ($1, $2, $3, $4, $5, $6)
        ON CONFLICT (scope_pattern, COALESCE(collection, '')) DO UPDATE SET
            providers = EXCLUDED.providers, mode = EXCLUDED.mode, min_coverage = EXCLUDED.min_coverage,
            set_by = EXCLUDED.set_by, set_at = NOW()
        """,
        r.scope_pattern,
        r.collection,
        list(r.providers),
        r.mode,
        r.min_coverage,
        set_by,
    )


# --- query time -----------------------------------------------------------------------------------


def coverage_index(overlaps: Iterable[dict]) -> dict[tuple[str, str, str], float]:
    """``(collection, loser, winner) -> coverage of the loser's nodes in the winner``, the best
    measurement over every scope pair (``attr_overlaps`` rows)."""
    out: dict[tuple[str, str, str], float] = {}
    for o in overlaps:
        for loser, winner, cov in (
            (o["provider_a"], o["provider_b"], o.get("a_in_b")),
            (o["provider_b"], o["provider_a"], o.get("b_in_a")),
        ):
            if cov is None:
                continue
            key = (o["collection"], loser, winner)
            out[key] = max(out.get(key, 0.0), float(cov))
    return out


def apply_precedence(
    parts: list[dict],
    rules: Iterable[Rule],
    coverage: dict[tuple[str, str, str], float],
    scope: str,
) -> tuple[list[dict], list[dict]]:
    """``(kept, hidden)`` of ``parts`` (one request's readable partitions). Pure, so it is tested
    without a database; see the module docstring for when a partition is hidden. Each hidden part
    carries ``hidden_by`` (the winning provider) and ``hidden_reason`` (``shadowed`` /
    ``precedence``)."""
    rules = list(rules)
    by_collection: dict[str, list[dict]] = {}
    for p in parts:
        by_collection.setdefault(p["collection"], []).append(p)
    hidden_keys: dict[str, tuple[str, str]] = {}
    for collection, group in by_collection.items():
        if len({p["provider"] for p in group}) < 2:
            continue
        rule = rule_for(rules, scope, collection)

        def losers(hidden: dict[str, tuple[str, str]]) -> dict[str, tuple[str, str]]:
            """Who loses, given which partitions are hidden: only a visible winner hides anything."""
            live = [p for p in group if p["part_key"] not in hidden]
            live_providers = {p["provider"] for p in live}
            out: dict[str, tuple[str, str]] = {}
            for p in group:
                by = p.get("shadowed_by")
                if by and by != p["provider"] and by in live_providers:
                    out[p["part_key"]] = (by, "shadowed")
                    continue
                mine = rule.rank(p["provider"]) if rule is not None else None
                if mine is None:
                    continue
                for q in live:
                    theirs = rule.rank(q["provider"])
                    if q["provider"] == p["provider"] or theirs is None or theirs >= mine:
                        continue
                    if coverage.get((collection, p["provider"], q["provider"]), 0.0) >= rule.min_coverage:
                        out[p["part_key"]] = (q["provider"], "precedence")
                        break
            return out

        # Recomputed from scratch until it settles: a winner hidden by a third provider no longer
        # hides anything. A cycle of shadows never settles: then nothing of the collection is hidden
        # (reading two copies beats reading none).
        current: dict[str, tuple[str, str]] = {}
        for _ in range(len(group) + 2):
            nxt = losers(current)
            if nxt == current:
                hidden_keys.update(current)
                break
            current = nxt
    kept, hidden = [], []
    for p in parts:
        if p["part_key"] in hidden_keys:
            by, reason = hidden_keys[p["part_key"]]
            hidden.append({**p, "hidden_by": by, "hidden_reason": reason})
        else:
            kept.append(p)
    return kept, hidden


async def filter_partitions(conn, parts: list[dict], scope: str) -> list[dict]:
    """:func:`apply_precedence` over one request's partitions, reading the rules and the measured
    overlaps only when some collection is held by two providers (the common case costs nothing)."""
    multi = sorted(
        {c for c in {p["collection"] for p in parts} if len({p["provider"] for p in parts if p["collection"] == c}) > 1}
    )
    if not multi:
        return parts
    if not await _tables_exist(conn):
        return parts
    rules = await get_rules(conn)
    overlaps = await conn.fetch(
        "SELECT collection, provider_a, provider_b, a_in_b, b_in_a FROM attr_overlaps WHERE collection = ANY($1::text[])",
        multi,
    )
    kept, _hidden = apply_precedence(parts, rules, coverage_index(dict(o) for o in overlaps), scope)
    return kept


async def _tables_exist(conn) -> bool:
    return bool(await conn.fetchval("SELECT to_regclass('attr_provider_precedence') IS NOT NULL"))


# --- measuring overlap ----------------------------------------------------------------------------


def _sample_sql(table: str, rows: int) -> str:
    """A ROW-level sample of about :data:`SAMPLE_MAX` rows (every row of a small partition).

    ``TABLESAMPLE BERNOULLI`` picks each row independently. ``SYSTEM`` picks whole pages, and a
    page holds one subtree's rows, so its 5,000 rows were really ~100 correlated draws and the
    coverage swung by several percent from one measurement to the next. The percentage is sized
    to the target, with no floor, so the ``LIMIT`` (a cap for a stale row count) rarely cuts in
    physical order."""
    if rows <= SAMPLE_MAX:
        return f"SELECT full_name, source_ref FROM {table}"
    pct = 100.0 * SAMPLE_MAX / rows
    return f"SELECT full_name, source_ref FROM {table} TABLESAMPLE BERNOULLI ({pct:.6f}) LIMIT {SAMPLE_CAP}"


def _exact_sql(loser_table: str, winner_table: str) -> str:
    """Every row of the loser that carries a key, and how many of them the winner holds: by
    ``full_name`` (its btree), else by ``source_ref`` (one hashed pass) -- the sample's matching,
    over all rows."""
    return f"""
        SELECT count(*) AS total,
               count(*) FILTER (WHERE
                   (l.full_name IS NOT NULL
                    AND EXISTS (SELECT 1 FROM {winner_table} w WHERE w.full_name = l.full_name COLLATE "C"))
                   OR (l.source_ref IS NOT NULL
                       AND l.source_ref IN (SELECT source_ref FROM {winner_table} WHERE source_ref IS NOT NULL))
               ) AS matched
        FROM {loser_table} l
        WHERE l.full_name IS NOT NULL OR l.source_ref IS NOT NULL
    """


def exact_key(loser: dict, winner: dict) -> str:
    """The two partitions an exact count was made on: a cached value holds while this matches."""
    return json.dumps(
        [[p.get("partition_name"), p.get("revision"), _iso(p.get("ingested_at"))] for p in (loser, winner)]
    )


async def exact_coverage(conn, loser: dict, winner: dict, *, timeout_ms: Optional[int] = None) -> Optional[float]:
    """The share of ALL the loser's keyed rows the winner holds, counted under a statement timeout
    (raises :class:`asyncpg.QueryCanceledError` when it runs out). None for a loser with no keyed
    rows."""
    timeout = int(timeout_ms if timeout_ms is not None else EXACT_STATEMENT_TIMEOUT_MS)
    sql = _exact_sql(ai._ident(loser["partition_name"]), ai._ident(winner["partition_name"]))
    async with conn.transaction(readonly=True):
        await conn.execute(f"SET LOCAL statement_timeout = {timeout}")
        row = await conn.fetchrow(sql)
    total = int(row["total"] or 0)
    return None if total == 0 else int(row["matched"] or 0) / total


async def _matched(conn, table: str, column: str, values: list[str]) -> set[str]:
    """Which of ``values`` the partition holds in ``column``: a btree probe for ``full_name``, a
    hashed semi-join (one pass) for ``source_ref``, which has no index."""
    if not values:
        return set()
    if column == "full_name":
        sql = f'SELECT s.v FROM unnest($1::text[]) AS s(v) WHERE EXISTS (SELECT 1 FROM {table} t WHERE t.full_name = s.v COLLATE "C")'
    else:
        sql = f"SELECT s.v FROM unnest($1::text[]) AS s(v) WHERE s.v IN (SELECT source_ref FROM {table} WHERE source_ref IS NOT NULL)"
    return {r["v"] for r in await conn.fetch(sql, values)}


async def _side_coverage(
    conn, sample: list[asyncpg.Record], other_table: str, first: str
) -> tuple[Optional[float], str, bool]:
    """The share of ``sample`` rows the other partition holds: by ``first`` (a match key), falling
    back to the other key for rows it left unmatched. ``(coverage, keys used, timed_out)``."""
    second = "source_ref" if first == "full_name" else "full_name"
    rows = [(r["full_name"], r["source_ref"]) for r in sample if r["full_name"] or r["source_ref"]]
    if not rows:
        return None, first, False
    idx = 0 if first == "full_name" else 1
    hit = await _matched(conn, other_table, first, sorted({r[idx] for r in rows if r[idx]}))
    matched = [r for r in rows if r[idx] and r[idx] in hit]
    used, timed_out = first, False
    left = [r for r in rows if not (r[idx] and r[idx] in hit)]
    jdx = 1 - idx
    if left and len(matched) / len(rows) < 1.0 and any(r[jdx] for r in left):
        try:
            async with conn.transaction():
                await conn.execute(f"SET LOCAL statement_timeout = {OVERLAP_STATEMENT_TIMEOUT_MS}")
                hit2 = await _matched(conn, other_table, second, sorted({r[jdx] for r in left if r[jdx]}))
            matched += [r for r in left if r[jdx] and r[jdx] in hit2]
            used = f"{first}+{second}"
        except asyncpg.QueryCanceledError:
            timed_out = True
    return len(matched) / len(rows), used, timed_out


async def measure_pair(conn, a: dict, b: dict) -> dict:
    """The overlap of two partitions of one collection (``attr_collections`` rows plus ``bytes``)."""
    ta, tb = ai._ident(a["partition_name"]), ai._ident(b["partition_name"])
    first = a.get("match_key") or b.get("match_key") or "full_name"
    if first not in MATCH_KEYS:
        first = "full_name"
    sample_a = await conn.fetch(_sample_sql(ta, int(a["rows"])))
    sample_b = await conn.fetch(_sample_sql(tb, int(b["rows"])))
    a_in_b, used_a, slow_a = await _side_coverage(conn, sample_a, tb, first)
    b_in_a, used_b, slow_b = await _side_coverage(conn, sample_b, ta, first)
    notes = []
    if slow_a or slow_b:
        notes.append("the fallback match timed out on a side; its coverage counts the first key only")
    return {
        "collection": a["collection"],
        "scope_a": a["scope"],
        "provider_a": a["provider"],
        "scope_b": b["scope"],
        "provider_b": b["provider"],
        "rows_a": int(a["rows"]),
        "rows_b": int(b["rows"]),
        "bytes_a": int(a.get("bytes") or 0),
        "bytes_b": int(b.get("bytes") or 0),
        "revision_a": a.get("revision"),
        "revision_b": b.get("revision"),
        "ingested_a": a.get("ingested_at"),
        "ingested_b": b.get("ingested_at"),
        "sample_a": len(sample_a),
        "sample_b": len(sample_b),
        "a_in_b": a_in_b,
        "b_in_a": b_in_a,
        "match_key": used_a if len(used_a) >= len(used_b) else used_b,
        "note": "; ".join(notes) or None,
    }


_PART_COLS = """c.scope, c.provider, c.collection, c.revision, c.rows, c.ingested_at, c.partition_name, c.part_key,
       c.match_key, c.coverage_hint, c.shadowed_by,
       COALESCE(pg_total_relation_size(to_regclass(c.partition_name)), 0) AS bytes"""


async def _store_overlap(conn, o: dict) -> None:
    await conn.execute(
        """
        INSERT INTO attr_overlaps (collection, scope_a, provider_a, scope_b, provider_b, rows_a, rows_b, bytes_a, bytes_b,
            revision_a, revision_b, ingested_a, ingested_b, sample_a, sample_b, a_in_b, b_in_a, match_key, note, computed_at)
        VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14, $15, $16, $17, $18, $19, NOW())
        ON CONFLICT (collection, scope_a, provider_a, scope_b, provider_b) DO UPDATE SET
            rows_a = EXCLUDED.rows_a, rows_b = EXCLUDED.rows_b, bytes_a = EXCLUDED.bytes_a, bytes_b = EXCLUDED.bytes_b,
            revision_a = EXCLUDED.revision_a, revision_b = EXCLUDED.revision_b, ingested_a = EXCLUDED.ingested_a,
            ingested_b = EXCLUDED.ingested_b, sample_a = EXCLUDED.sample_a, sample_b = EXCLUDED.sample_b,
            a_in_b = EXCLUDED.a_in_b, b_in_a = EXCLUDED.b_in_a, match_key = EXCLUDED.match_key, note = EXCLUDED.note,
            computed_at = NOW()
        """,
        o["collection"],
        o["scope_a"],
        o["provider_a"],
        o["scope_b"],
        o["provider_b"],
        o["rows_a"],
        o["rows_b"],
        o["bytes_a"],
        o["bytes_b"],
        o["revision_a"],
        o["revision_b"],
        o["ingested_a"],
        o["ingested_b"],
        o["sample_a"],
        o["sample_b"],
        o["a_in_b"],
        o["b_in_a"],
        o["match_key"],
        o["note"],
    )


def _ordered(a: dict, b: dict) -> tuple[dict, dict]:
    """One stored orientation per pair: by (provider, scope)."""
    return (a, b) if (a["provider"], a["scope"]) <= (b["provider"], b["scope"]) else (b, a)


#: Scopes overlap detection looks at: everything an admin administers, not a user's own scope.
_READABLE_SCOPES_SQL = "(c.scope NOT LIKE 'users/%' AND c.scope NOT LIKE 'corpus/%')"


async def refresh_overlaps(pool: asyncpg.Pool, *, collections: Optional[Iterable[str]] = None) -> dict:
    """Measure every cross-provider pair of every collection held by two or more providers (in the
    scopes an admin administers), and cache it. ``collections`` narrows the refresh. Pairs that no
    longer exist are forgotten."""
    t0 = time.perf_counter()
    wanted = sorted({c.lower() for c in collections}) if collections is not None else None
    errors: list[str] = []
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            f"""
            SELECT {_PART_COLS} FROM attr_collections c
            WHERE {_READABLE_SCOPES_SQL} AND ($1::text[] IS NULL OR c.collection = ANY($1))
              AND c.collection IN (
                  SELECT collection FROM attr_collections c WHERE {_READABLE_SCOPES_SQL}
                  GROUP BY collection HAVING count(DISTINCT provider) > 1)
            ORDER BY c.collection, c.provider, c.scope
            """,
            wanted,
        )
        parts = [dict(r) for r in rows if ai._PARTITION_RE.match(r["partition_name"])]
        by_coll: dict[str, list[dict]] = {}
        for p in parts:
            by_coll.setdefault(p["collection"], []).append(p)
        measured: list[dict] = []
        for coll, group in by_coll.items():
            for i, a in enumerate(group):
                for b in group[i + 1 :]:
                    if a["provider"] == b["provider"]:
                        continue
                    x, y = _ordered(a, b)
                    try:
                        async with conn.transaction(readonly=True):
                            o = await measure_pair(conn, x, y)
                    except Exception as exc:  # noqa: BLE001 - one pair's failure is reported, not fatal
                        errors.append(f"{coll}: {x['provider']}@{x['scope']} vs {y['provider']}@{y['scope']}: {exc}")
                        continue
                    await _store_overlap(conn, o)
                    measured.append(o)
        # Forget pairs whose partitions are gone, within what was refreshed.
        await conn.execute(
            """
            DELETE FROM attr_overlaps o
            WHERE ($1::text[] IS NULL OR o.collection = ANY($1))
              AND (NOT EXISTS (SELECT 1 FROM attr_collections c WHERE c.scope = o.scope_a AND c.provider = o.provider_a
                               AND c.collection = o.collection)
                OR NOT EXISTS (SELECT 1 FROM attr_collections c WHERE c.scope = o.scope_b AND c.provider = o.provider_b
                               AND c.collection = o.collection))
              AND NOT EXISTS (SELECT 1 FROM attr_resolutions r WHERE r.collection = o.collection)
            """,
            wanted,
        )
    return {"measured": len(measured), "errors": errors, "took_ms": round((time.perf_counter() - t0) * 1000)}


def _iso(v) -> Optional[str]:
    return v.isoformat() if hasattr(v, "isoformat") else v


def _hint(raw) -> Optional[dict]:
    if raw is None:
        return None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return None
    return raw if isinstance(raw, dict) else None


async def list_overlaps(pool: asyncpg.Pool) -> dict:
    """The cached overlaps grouped per collection, each member a partition with rows, bytes,
    revision, ingest date, its shadow state and the coverage the provider declared (if any) -- what
    the admin's cross-provider duplicates section lists. ``computed_at`` is the oldest measurement."""
    async with pool.acquire() as conn:
        overlaps = [dict(r) for r in await conn.fetch("SELECT * FROM attr_overlaps ORDER BY collection")]
        colls = sorted({o["collection"] for o in overlaps})
        parts = await conn.fetch(
            f"SELECT {_PART_COLS} FROM attr_collections c WHERE c.collection = ANY($1::text[]) ORDER BY c.provider, c.scope",
            colls,
        )
        resolutions = await conn.fetch("SELECT * FROM attr_resolutions WHERE collection = ANY($1::text[])", colls)
    members: dict[str, list[dict]] = {}
    for p in parts:
        members.setdefault(p["collection"], []).append(
            {
                "scope": p["scope"],
                "provider": p["provider"],
                "revision": p["revision"],
                "rows": int(p["rows"]),
                "bytes": int(p["bytes"]),
                "ingested_at": _iso(p["ingested_at"]),
                "shadowed_by": p["shadowed_by"],
                "match_key": p["match_key"],
                "coverage_hint": _hint(p["coverage_hint"]),
            }
        )
    part_of = {(p["collection"], p["scope"], p["provider"]): dict(p) for p in parts}

    def _exact(o: dict, side: str) -> Optional[float]:
        """The cached exact coverage of one direction, while it was counted on these partitions."""
        pa = part_of.get((o["collection"], o["scope_a"], o["provider_a"]))
        pb = part_of.get((o["collection"], o["scope_b"], o["provider_b"]))
        if pa is None or pb is None or o.get(f"exact_{side}_key") is None:
            return None
        loser, winner = (pa, pb) if side == "a_in_b" else (pb, pa)
        return o.get(f"exact_{side}") if o[f"exact_{side}_key"] == exact_key(loser, winner) else None

    res_by: dict[str, list[dict]] = {}
    for r in resolutions:
        res_by.setdefault(r["collection"], []).append(
            {"loser": r["loser"], "winner": r["winner"], "mode": r["mode"], "coverage": r["coverage"],
             "resolved_by": r["resolved_by"], "resolved_at": _iso(r["resolved_at"])}  # fmt: skip
        )
    groups = []
    for coll in colls:
        pairs = [
            {
                "a": {"scope": o["scope_a"], "provider": o["provider_a"]},
                "b": {"scope": o["scope_b"], "provider": o["provider_b"]},
                "a_in_b": o["a_in_b"],
                "b_in_a": o["b_in_a"],
                "exact_a_in_b": _exact(o, "a_in_b"),
                "exact_b_in_a": _exact(o, "b_in_a"),
                "sample_a": o["sample_a"],
                "sample_b": o["sample_b"],
                "match_key": o["match_key"],
                "note": o["note"],
                "computed_at": _iso(o["computed_at"]),
            }
            for o in overlaps
            if o["collection"] == coll
        ]
        ms = members.get(coll, [])
        groups.append(
            {
                "collection": coll,
                "providers": sorted({m["provider"] for m in ms}),
                "members": ms,
                "pairs": pairs,
                "resolutions": res_by.get(coll, []),
                "bytes": sum(m["bytes"] for m in ms),
            }
        )
    groups.sort(key=lambda g: (-g["bytes"], g["collection"]))
    stamps = [o["computed_at"] for o in overlaps if o["computed_at"]]
    return {"groups": groups, "computed_at": _iso(min(stamps)) if stamps else None}


# --- resolving ------------------------------------------------------------------------------------


#: Scope kinds a provider grant may target (migration 045 refuses the store itself and corpora).
def grantable(scope: str) -> bool:
    return scope == ai.SHARED_SCOPE or scope.startswith("projects/") or scope.startswith("users/")


async def _has_attr_grant(conn, target_scope: str, provider: str, collection: str) -> bool:
    return bool(
        await conn.fetchval(
            """
            SELECT EXISTS (SELECT 1 FROM provider_grants WHERE target_scope = $1 AND provider = $2
                           AND (collection IS NULL OR collection = $3) AND attributes)
            """,
            target_scope,
            provider,
            collection,
        )
    )


def winner_for(loser_scope: str, winners: list[dict]) -> Optional[tuple[dict, bool]]:
    """Which of the keep-provider's partitions (``winners``) the loser's scope reads instead, and
    whether that needs a grant: its own scope's first, then the shared scope's (everyone reads it),
    then the provider store's (through a grant, ``has_grant`` on the row says whether one exists).
    Pure. None when nothing the scope can read or be granted holds it."""
    by_scope = {w["scope"]: w for w in winners}
    if loser_scope in by_scope:
        return by_scope[loser_scope], False
    if loser_scope == ai.PROVIDER_STORE_SCOPE:
        return None
    if ai.SHARED_SCOPE in by_scope:
        return by_scope[ai.SHARED_SCOPE], False
    store = by_scope.get(ai.PROVIDER_STORE_SCOPE)
    if store is not None and grantable(loser_scope):
        return store, not store.get("has_grant", False)
    return None


def _pct(v: Optional[float]) -> str:
    """98.5% stays 98.5% (the default minimum is 95%); 95.0% reads 95%."""
    return "unknown" if v is None else f"{v * 100:.1f}".removesuffix(".0") + "%"


_PAIR_WHERE = "collection = $1 AND scope_a = $2 AND provider_a = $3 AND scope_b = $4 AND provider_b = $5"


async def _coverage_of(conn, loser: dict, winner: dict, *, measure: bool, exact: bool = False) -> dict:
    """The coverage of the loser's nodes in the winner: ``sampled`` (cached, measured now when
    there is none and ``measure``) and ``exact`` -- the cached exact count while it was made on
    these very partitions, else counted now when ``exact`` and cached. ``exact_state``: ``cached``,
    ``counted``, ``timeout`` (the count ran out of :data:`EXACT_STATEMENT_TIMEOUT_MS`) or None."""
    a, b = _ordered(loser, winner)
    side = "a_in_b" if a is loser else "b_in_a"
    pair = (loser["collection"], a["scope"], a["provider"], b["scope"], b["provider"])
    row = await conn.fetchrow(f"SELECT * FROM attr_overlaps WHERE {_PAIR_WHERE}", *pair)
    if row is None and measure:
        async with conn.transaction(readonly=True):
            o = await measure_pair(conn, a, b)
        await _store_overlap(conn, o)
        row = await conn.fetchrow(f"SELECT * FROM attr_overlaps WHERE {_PAIR_WHERE}", *pair)
    if row is None:
        return {"sampled": None, "exact": None, "exact_state": None}
    row = dict(row)
    out = {"sampled": row.get(side), "exact": None, "exact_state": None}
    key = exact_key(loser, winner)
    if row.get(f"exact_{side}_key") == key:
        out.update(exact=row.get(f"exact_{side}"), exact_state="cached")
    elif exact:
        try:
            value = await exact_coverage(conn, loser, winner)
        except asyncpg.QueryCanceledError:
            out["exact_state"] = "timeout"
            return out
        await conn.execute(
            f"UPDATE attr_overlaps SET exact_{side} = $6, exact_{side}_key = $7, exact_at = NOW() WHERE {_PAIR_WHERE}",
            *pair,
            value,
            key,
        )
        out.update(exact=value, exact_state="counted")
    return out


async def resolve(
    pool: asyncpg.Pool,
    *,
    keep_provider: str,
    collections: Optional[Iterable[str]] = None,
    mode: str = "shadow",
    min_coverage: Optional[float] = None,
    scope: Optional[str] = None,
    dry_run: bool = True,
    resolved_by: Optional[str] = None,
) -> dict:
    """Every other provider's copy of each collection loses to ``keep_provider``'s (module
    docstring). ``collections`` None: every collection ``keep_provider`` holds that another provider
    holds too; ``scope`` narrows the losers to one scope. ``min_coverage`` None: the matching rule's,
    else :data:`DEFAULT_MIN_COVERAGE`.

    The plan lists per loser the winner it is read through, the coverage, the rows and bytes it
    frees (``drop``) or hides (``shadow``), and ``grant`` -- the provider grant created first when
    the loser's scope cannot read the winner yet. Refused losers (coverage too low, no readable or
    grantable winner) are listed apart. A dry run (the default) changes nothing."""
    if mode not in MODES:
        raise PrecedenceError(f"'mode' is one of {', '.join(MODES)}")
    if not keep_provider:
        raise PrecedenceError("'keep_provider' is required")
    wanted = sorted({c.lower() for c in collections}) if collections is not None else None
    plan: list[dict] = []
    refused: list[dict] = []
    async with pool.acquire() as conn:
        rules = await get_rules(conn)
        rows = await conn.fetch(
            f"""
            SELECT {_PART_COLS} FROM attr_collections c
            WHERE c.scope NOT LIKE 'corpus/%' AND ($1::text[] IS NULL OR c.collection = ANY($1))
              AND c.collection IN (SELECT collection FROM attr_collections WHERE provider = $2)
            ORDER BY c.collection, c.provider, c.scope
            """,
            wanted,
            keep_provider,
        )
        by_coll: dict[str, list[dict]] = {}
        for r in rows:
            if ai._PARTITION_RE.match(r["partition_name"]):
                by_coll.setdefault(r["collection"], []).append(dict(r))
        missing = [c for c in (wanted or []) if c not in by_coll]
        for coll, group in by_coll.items():
            winners = [p for p in group if p["provider"] == keep_provider]
            for w in winners:
                w["has_grant"] = False
            losers = [p for p in group if p["provider"] != keep_provider and (scope is None or p["scope"] == scope)]
            for loser in losers:
                store = next((w for w in winners if w["scope"] == ai.PROVIDER_STORE_SCOPE), None)
                if store is not None and grantable(loser["scope"]):
                    store["has_grant"] = await _has_attr_grant(conn, loser["scope"], keep_provider, coll)
                picked = winner_for(loser["scope"], winners)
                base = {
                    "collection": coll,
                    "scope": loser["scope"],
                    "provider": loser["provider"],
                    "rows": int(loser["rows"]),
                    "bytes": int(loser["bytes"]),
                    "revision": loser["revision"],
                    "ingested_at": _iso(loser["ingested_at"]),
                }
                if picked is None:
                    refused.append(
                        {**base, "reason": f"no copy of {keep_provider} that {loser['scope']} can read or be granted"}
                    )
                    continue
                winner, needs_grant = picked
                rule = rule_for(rules, loser["scope"], coll)
                need = (
                    min_coverage if min_coverage is not None else (rule.min_coverage if rule else DEFAULT_MIN_COVERAGE)
                )
                try:
                    got = await _coverage_of(conn, loser, winner, measure=True, exact=mode == "drop")
                except Exception as exc:  # noqa: BLE001 - one pair's failure refuses that loser only
                    refused.append({**base, "reason": f"coverage could not be measured: {exc}"})
                    continue
                # A drop is checked on the exact count, never on the sample; a shadow on the exact
                # count when one is cached for these partitions, else on the sample.
                if got["exact_state"] in ("cached", "counted"):
                    cov, kind = got["exact"], "exact"
                else:
                    cov, kind = got["sampled"], "sampled"
                entry = {
                    **base,
                    "keep": {
                        "scope": winner["scope"],
                        "provider": keep_provider,
                        "rows": int(winner["rows"]),
                        "revision": winner["revision"],
                        "ingested_at": _iso(winner["ingested_at"]),
                    },
                    "coverage": cov,
                    "coverage_kind": kind,
                    "sampled_coverage": got["sampled"],
                    "min_coverage": need,
                    "action": mode,
                    "grant": (
                        {"target_scope": loser["scope"], "provider": keep_provider, "collection": coll}
                        if needs_grant
                        else None
                    ),
                    "frees_bytes": int(loser["bytes"]) if mode == "drop" else 0,
                }
                if mode == "drop" and kind != "exact":
                    why = (
                        "exact coverage timed out; shadowing is still allowed"
                        if got["exact_state"] == "timeout"
                        else "exact coverage could not be counted"
                    )
                    refused.append({**entry, "coverage": None, "reason": why})
                    continue
                if cov is None or cov < need:
                    refused.append(
                        {
                            **entry,
                            "reason": f"{kind} coverage {_pct(cov)} is below {_pct(need)}",
                        }
                    )
                    continue
                if loser.get("shadowed_by") == keep_provider and mode == "shadow":
                    entry["already"] = True
                plan.append(entry)

    if not dry_run:
        plan, errors = await _apply_plan(pool, plan, keep_provider=keep_provider, mode=mode, resolved_by=resolved_by)
    else:
        errors = []
    return _resolve_result(
        plan, refused, missing, keep_provider=keep_provider, mode=mode, dry_run=dry_run, errors=errors
    )


def _resolve_result(
    plan: list[dict],
    refused: list[dict],
    missing: list[str],
    *,
    keep_provider: str,
    mode: str,
    dry_run: bool,
    errors: list[str],
) -> dict:
    return {
        "dry_run": dry_run,
        "keep_provider": keep_provider,
        "mode": mode,
        "collections": plan,
        "refused": refused,
        "missing": missing,
        "grants": [e["grant"] for e in plan if e.get("grant")],
        "resolved": 0 if dry_run else len(plan),
        "rows": sum(e["rows"] for e in plan),
        "bytes": sum(e["bytes"] for e in plan),
        "frees_bytes": sum(e["frees_bytes"] for e in plan),
        "errors": errors,
    }


async def _apply_plan(
    pool: asyncpg.Pool, plan: list[dict], *, keep_provider: str, mode: str, resolved_by: Optional[str]
) -> tuple[list[dict], list[str]]:
    """Apply each planned loser; ``(done, errors)`` -- one loser's failure is reported, not fatal."""
    errors: list[str] = []
    done: list[dict] = []
    for e in plan:
        try:
            await _apply_one(pool, e, keep_provider=keep_provider, mode=mode, resolved_by=resolved_by)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{e['provider']}/{e['collection']} in {e['scope']}: {exc}")
            continue
        done.append(e)
    return done, errors


# --- preview, then exactly that ---------------------------------------------------------------------

#: Marks a resolve's preview among the purge previews it shares ``db_purges`` with.
RESOLVE_OP = "attr_resolve"


def resolve_spec_doc(
    *,
    keep_provider: str,
    collections: Optional[Iterable[str]],
    mode: str,
    min_coverage: Optional[float],
    scope: Optional[str],
) -> dict:
    """A resolve request as the canonical document its preview is stored and confirmed under:
    collections lower-cased, sorted and de-duplicated (None: every collection)."""
    return {
        "op": RESOLVE_OP,
        "keep_provider": keep_provider,
        "collections": sorted({c.lower() for c in collections}) if collections is not None else None,
        "mode": mode,
        "min_coverage": min_coverage,
        "scope": scope,
    }


def plan_entry_key(e: dict) -> str:
    """What a previewed loser must still be at confirm time to be resolved: the same copy (scope,
    provider, revision, ingest) read through the same winner, with or without the same grant."""
    keep = e.get("keep") or {}
    return json.dumps(
        [
            e["collection"],
            e["scope"],
            e["provider"],
            e.get("revision"),
            e.get("ingested_at"),
            keep.get("scope"),
            keep.get("revision"),
            bool(e.get("grant")),
        ]
    )


def previewed_part(previewed: list[dict], fresh: list[dict]) -> tuple[list[dict], list[dict]]:
    """Of a fresh plan, the losers the preview showed unchanged (``run``); the previewed losers
    that changed or left the plan since (``skipped``, with the reason). Pure. A loser that is new
    in the fresh plan is in neither: nobody saw it."""
    fresh_by_key = {plan_entry_key(e): e for e in fresh}
    run: list[dict] = []
    skipped: list[dict] = []
    for e in previewed:
        hit = fresh_by_key.get(plan_entry_key(e))
        if hit is None:
            skipped.append({**e, "reason": "changed since the preview (reingested, re-measured or regranted)"})
        else:
            run.append(hit)
    return run, skipped


async def preview_resolve(
    pool: asyncpg.Pool,
    *,
    keep_provider: str,
    collections: Optional[Iterable[str]] = None,
    mode: str = "shadow",
    min_coverage: Optional[float] = None,
    scope: Optional[str] = None,
    user: Optional[str] = None,
) -> dict:
    """:func:`resolve` as a dry run, its plan stored under a fresh token (in ``db_purges``, as a
    purge's preview) that :func:`confirm_resolve` takes with the identical spec."""
    from . import db_purge as dp

    doc = resolve_spec_doc(
        keep_provider=keep_provider, collections=collections, mode=mode, min_coverage=min_coverage, scope=scope
    )
    result = await resolve(
        pool,
        keep_provider=keep_provider,
        collections=doc["collections"],
        mode=mode,
        min_coverage=min_coverage,
        scope=scope,
        dry_run=True,
    )
    token = secrets.token_urlsafe(18)
    await pool.execute(
        "INSERT INTO db_purges (token, spec, plan, created_by) VALUES ($1, $2::jsonb, $3::jsonb, $4)",
        token,
        dp.canonical(doc),
        json.dumps({"collections": result["collections"]}, default=str),
        user,
    )
    expires = datetime.now(timezone.utc) + dp.PREVIEW_TTL
    return {**result, "token": token, "expires_at": expires.isoformat()}


async def confirm_resolve(
    pool: asyncpg.Pool,
    *,
    token: str,
    keep_provider: str,
    collections: Optional[Iterable[str]] = None,
    mode: str = "shadow",
    min_coverage: Optional[float] = None,
    scope: Optional[str] = None,
    user: Optional[str] = None,
) -> dict:
    """Resolve exactly the losers previewed under ``token`` for the identical spec. The plan is
    made again (coverage, grants and revisions as they are now) and only the previewed losers that
    are unchanged go; the others are listed as ``skipped``, and a loser new since the preview is
    left alone. Raises :class:`.db_purge.PurgeConflict` (a 409) for an unknown, spent, expired or
    mismatched token."""
    from . import db_purge as dp

    doc = resolve_spec_doc(
        keep_provider=keep_provider, collections=collections, mode=mode, min_coverage=min_coverage, scope=scope
    )
    async with pool.acquire() as conn:
        stored = await dp.claim_preview(conn, token, doc, user)
    fresh = await resolve(
        pool,
        keep_provider=keep_provider,
        collections=doc["collections"],
        mode=mode,
        min_coverage=min_coverage,
        scope=scope,
        dry_run=True,
    )
    run, skipped = previewed_part(list(stored.get("collections") or []), fresh["collections"])
    done, errors = await _apply_plan(pool, run, keep_provider=keep_provider, mode=mode, resolved_by=user)
    result = _resolve_result(
        done, [], fresh["missing"], keep_provider=keep_provider, mode=mode, dry_run=False, errors=errors
    )
    result.update(token=token, skipped=skipped)
    await pool.execute(
        "UPDATE db_purges SET result = $2::jsonb WHERE token = $1",
        token,
        json.dumps({k: result[k] for k in ("resolved", "rows", "bytes", "frees_bytes", "errors")}, default=str),
    )
    return result


async def _apply_one(pool: asyncpg.Pool, e: dict, *, keep_provider: str, mode: str, resolved_by: Optional[str]) -> None:
    """Grant (when needed), record the resolution and shadow -- one transaction, so the loser is
    never hidden before its scope can read the winner -- then, for ``drop``, drop the loser."""
    from .provider_grants import merge_provider_grant

    coll = e["collection"]
    async with pool.acquire() as conn, conn.transaction():
        if e.get("grant"):
            await merge_provider_grant(
                conn,
                target_scope=e["scope"],
                provider=keep_provider,
                collection=coll,
                attributes=True,
                geometry=True,
                granted_by=resolved_by,
                note=f"attr-resolve: replaces {e['provider']}'s copy",
            )
        await conn.execute(
            """
            INSERT INTO attr_resolutions (collection, loser, winner, mode, coverage, resolved_by)
            VALUES ($1, $2, $3, $4, $5, $6)
            ON CONFLICT (collection, loser) DO UPDATE SET winner = EXCLUDED.winner, mode = EXCLUDED.mode,
                coverage = EXCLUDED.coverage, resolved_by = EXCLUDED.resolved_by, resolved_at = NOW()
            """,
            coll,
            e["provider"],
            keep_provider,
            mode,
            e["coverage"],
            resolved_by,
        )
        await conn.execute(
            "UPDATE attr_collections SET shadowed_by = $4, shadowed_at = NOW() "
            "WHERE scope = $1 AND provider = $2 AND collection = $3",
            e["scope"],
            e["provider"],
            coll,
            keep_provider,
        )
    if mode == "drop":
        await ai.drop_attr_collection(pool, scope=e["scope"], provider=e["provider"], collection=coll)
    logger.info(
        "attr resolve by %s: %s/%s in %s loses to %s (%s%s)",
        resolved_by,
        e["provider"],
        coll,
        e["scope"],
        keep_provider,
        mode,
        ", grant created" if e.get("grant") else "",
    )


# --- ingest and sweeps ----------------------------------------------------------------------------


async def covering_provider(conn, *, scope: str, provider: str, collection: str) -> Optional[dict]:
    """Whether another provider already holds ``collection`` READABLY for ``scope`` and outranks
    ``provider`` there -- what makes an ingest (or a sweep item) of ``provider``'s copy pointless.
    ``{"provider", "scope", "reason"}`` or None.

    Outranks: an admin resolved the collection against ``provider`` (``attr_resolutions``), or the
    rule for (scope, collection) ranks the other provider first AND its measured coverage of
    ``provider``'s copy reaches the rule's ``min_coverage``. Readably: in ``scope`` itself, in the
    shared scope, or in the provider store when ``scope`` is the store or holds an attributes grant
    -- and not itself shadowed."""
    if not await _tables_exist(conn):
        return None
    collection = collection.lower()
    holders = await conn.fetch(
        """
        SELECT c.scope, c.provider FROM attr_collections c
        WHERE c.collection = $1 AND c.provider <> $2 AND c.shadowed_by IS NULL
          AND (c.scope = $3 OR c.scope = 'shared'
               OR (c.scope = 'providers' AND ($3 = 'providers' OR EXISTS (
                   SELECT 1 FROM provider_grants g WHERE g.target_scope = $3 AND g.provider = c.provider
                     AND (g.collection IS NULL OR g.collection = $1) AND g.attributes))))
        ORDER BY (c.scope = $3) DESC, c.scope
        """,
        collection,
        provider,
        scope,
    )
    if not holders:
        return None
    readable = {h["provider"]: h["scope"] for h in reversed(holders)}
    res = await conn.fetchrow(
        "SELECT winner FROM attr_resolutions WHERE collection = $1 AND loser = $2", collection, provider
    )
    if res is not None and res["winner"] in readable:
        return {"provider": res["winner"], "scope": readable[res["winner"]], "reason": "resolved"}
    rule = rule_for(await get_rules(conn), scope, collection)
    if rule is None or rule.rank(provider) is None:
        return None
    overlaps = await conn.fetch(
        "SELECT collection, provider_a, provider_b, a_in_b, b_in_a FROM attr_overlaps WHERE collection = $1", collection
    )
    cov = coverage_index(dict(o) for o in overlaps)
    mine = rule.rank(provider)
    for other in rule.providers[:mine]:
        if other in readable and cov.get((collection, provider, other), 0.0) >= rule.min_coverage:
            return {"provider": other, "scope": readable[other], "reason": "precedence"}
    return None


async def mark_shadowed(conn, *, scope: str, provider: str, collection: str, by: str) -> bool:
    """Record on ``provider``'s existing copy in ``scope`` that ``by`` covers it. True when a row
    was changed."""
    status = await conn.execute(
        "UPDATE attr_collections SET shadowed_by = $4, shadowed_at = NOW() "
        "WHERE scope = $1 AND provider = $2 AND collection = $3 AND shadowed_by IS DISTINCT FROM $4",
        scope,
        provider,
        collection.lower(),
        by,
    )
    return status.split()[-1] != "0"


async def record_source_listing(pool: asyncpg.Pool, *, provider: str, offered: Iterable[str]) -> dict:
    """The provider's own listing, as a sweep read it: each of its indexed sets is ``listed`` or
    ``unlisted`` now. An empty listing records nothing (a provider that lists none, or failed to).

    ``source_checked_at`` of a listed set is this listing; of an unlisted one it is the FIRST
    listing that missed it, and stays so while it stays missing -- so "unlisted for N days" (what a
    purge waits for) survives one worker of a provider being offline for a sweep."""
    names = sorted({str(c).lower() for c in offered if str(c).strip()})
    if not names:
        return {"listed": 0, "unlisted": 0}
    async with pool.acquire() as conn, conn.transaction():
        listed = await conn.execute(
            "UPDATE attr_collections SET source_status = 'listed', source_checked_at = NOW() "
            "WHERE provider = $1 AND collection = ANY($2::text[])",
            provider,
            names,
        )
        unlisted = await conn.execute(
            "UPDATE attr_collections SET source_status = 'unlisted', source_checked_at = CASE "
            "WHEN source_status = 'unlisted' AND source_checked_at IS NOT NULL THEN source_checked_at ELSE NOW() END "
            "WHERE provider = $1 AND NOT (collection = ANY($2::text[]))",
            provider,
            names,
        )
    return {"listed": int(listed.split()[-1]), "unlisted": int(unlisted.split()[-1])}
