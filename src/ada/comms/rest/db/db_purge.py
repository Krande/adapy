"""Purge out-of-date data: what no reader needs any more, in the database and the object store.

The prune (``storage_insight.py``) drops history by AGE. This drops what is out of DATE whatever its
age -- sets nobody can or should read any more -- by KIND:

``unlisted``         attribute-index sets whose collection their provider no longer lists (the
                     sweep's listing step, migration 059), unlisted for at least ``older_than_days``.
``shadowed``         attribute-index sets another provider's readable copy outranks -- resolved by an
                     admin, or losing on a precedence rule with measured coverage
                     (``attr_precedence.covering_provider``).
``asset_revisions``  published asset revisions in the object store that are superseded: older than
                     their subject's newest complete revision and named by no surviving manifest (a
                     ``hierarchy_revision`` or an artefact ``key`` -- the pins a publish leaves).
``staging``          ``assets/_staging/<id>/`` groups untouched for ``older_than_days`` that no live
                     sweep or queued / running job can still own.
``zombie_runs``      sweep runs still ``running`` with no heartbeat for a day: marked ``cancelled``.
``build_tables``     attribute-index tables not attached to the index (a dead ingest's build table, a
                     detached partition), dropped only while no ingest holds their partition's lock.

PREVIEW, THEN EXACTLY THAT. A preview (``dry_run``, the default) computes the plan, stores it with
its spec in ``db_purges`` under a fresh token, and answers counts and bytes per kind and per
collection. The confirm resends the IDENTICAL spec with the token and runs the stored plan --
nothing is recomputed into it. Every item is re-checked just before it goes (still unlisted, still
covered, still superseded, still not in flight); one that changed is skipped and reported, never
replaced by something the admin did not see. A token is good once, for :data:`PREVIEW_TTL`.

THE RULES OF A PRUNE HOLD. One purge or prune at a time (the prune's advisory lock); partitions go
through :func:`.attribute_index.drop_attr_collection` (their histogram rows in batches, under the
partition's lock); ``VACUUM (ANALYZE)`` afterwards on what was touched, never ``VACUUM FULL``;
object deletes after the database work is committed, idempotent (a key already gone is not an
error); and an ``audit_log`` row records who purged what.
"""

from __future__ import annotations

import asyncio
import json
import re
import secrets
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional

import asyncpg

from ada.assets.index import fold_listing
from ada.assets.keys import (
    ASSET_PREFIX,
    STAGING_SEGMENT,
    AssetKeyError,
    asset_key,
    parse_asset_key,
)
from ada.assets.manifest import MANIFEST_FILENAME, ManifestError, parse_manifest
from ada.config import logger

from . import attribute_index as ai
from .audit_log import insert_audit
from .storage_insight import PRUNE_LOCK_ID, PruneBusy

KINDS = ("unlisted", "shadowed", "asset_revisions", "staging", "zombie_runs", "build_tables")
OBJECT_KINDS = ("asset_revisions", "staging")
DEFAULT_OLDER_THAN_DAYS = 7
#: A ``running`` sweep with no heartbeat for this long is a zombie.
ZOMBIE_AFTER = timedelta(days=1)
#: How long a preview's token may be confirmed.
PREVIEW_TTL = timedelta(hours=1)
#: Manifests read at once when checking what a revision is still named by.
MANIFEST_READ_CONCURRENCY = 16
#: A collection with more surviving manifests than this is not purged (too many to verify).
MAX_MANIFESTS_PER_COLLECTION = 50_000
#: Items listed per kind in a preview's answer (the counts and bytes cover all of them).
PREVIEW_LIST_MAX = 500
#: Scopes whose object store the object kinds read when the spec names none.
DEFAULT_OBJECT_SCOPES = (ai.PROVIDER_STORE_SCOPE, ai.SHARED_SCOPE)
#: Live sweeps: running with a heartbeat fresher than this (``asset_sweeps.HEARTBEAT_STALE_S``).
LIVE_HEARTBEAT_S = 300

_BUILD_RE = re.compile(r"^attr_n_([0-9a-f]{16})_[0-9a-f]{8}$")
_PART_RE = re.compile(r"^attr_p_[a-z0-9_]{1,40}_([0-9a-f]{16})$")


class PurgeError(ValueError):
    """A purge spec that cannot be accepted -- a 400."""


class PurgeConflict(RuntimeError):
    """A confirm that does not match a live preview -- a 409."""


# --- the spec -------------------------------------------------------------------------------------


def parse_spec(body: Any) -> dict:
    """``{kinds, scope?, provider?, collection?, older_than_days?}`` checked and normalised: kinds
    sorted and unique, the collection lower-case, ``older_than_days`` an int >= 1 (default 7)."""
    if not isinstance(body, dict):
        raise PurgeError("the body must be a JSON object")
    kinds = body.get("kinds")
    if not isinstance(kinds, list) or not kinds or not all(isinstance(k, str) for k in kinds):
        raise PurgeError(f"'kinds' names at least one of {', '.join(KINDS)}")
    bad = [k for k in kinds if k not in KINDS]
    if bad:
        raise PurgeError(f"unknown kind(s) {', '.join(bad)} (one of {', '.join(KINDS)})")
    out: dict[str, Any] = {"kinds": sorted(set(kinds))}
    for name in ("scope", "provider", "collection"):
        v = body.get(name)
        if v is not None and (not isinstance(v, str) or not v.strip()):
            raise PurgeError(f"{name!r} must be a non-empty string, or omitted")
        out[name] = v.strip() if v else None
    if out["collection"]:
        out["collection"] = out["collection"].lower()
    if out["scope"]:
        from ..scope import Scope

        try:
            Scope.from_prefix(out["scope"])
        except ValueError as exc:
            raise PurgeError(str(exc)) from exc
    days = body.get("older_than_days", DEFAULT_OLDER_THAN_DAYS)
    try:
        days = int(days)
    except (TypeError, ValueError) as exc:
        raise PurgeError("'older_than_days' is a whole number of days") from exc
    if days < 1 or isinstance(body.get("older_than_days"), bool):
        raise PurgeError("'older_than_days' is at least 1")
    out["older_than_days"] = days
    return out


def canonical(spec: Mapping) -> str:
    return json.dumps(spec, sort_keys=True, separators=(",", ":"))


def _iso(v) -> Optional[str]:
    return v.isoformat() if hasattr(v, "isoformat") else v


def _parse_time(v: Optional[str]) -> Optional[datetime]:
    if not v:
        return None
    try:
        t = datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


# --- superseded asset revisions (pure) ------------------------------------------------------------


def _subjects(collection: str, keys: Iterable[str]):
    return fold_listing(keys).subjects(collection)


def kept_manifest_keys(collection: str, keys: Iterable[str]) -> list[str]:
    """The manifests whose references decide what may go: every complete revision at or after its
    subject's newest complete one. Read them, then call :func:`superseded_plan`."""
    out: list[str] = []
    for s in _subjects(collection, keys):
        newest = s.latest_complete
        if newest is None:
            continue
        for r in s.revisions:
            if r.revision >= newest.revision and r.has_manifest:
                out.append(asset_key(collection, s.subject, r.revision, MANIFEST_FILENAME))
    return out


def _revision_prefix(key: str) -> Optional[str]:
    try:
        return parse_asset_key(key).prefix
    except AssetKeyError:
        return None


def superseded_plan(
    collection: str,
    sizes: Mapping[str, int],
    manifests: Mapping[str, Optional[bytes]],
    *,
    provider: Optional[str] = None,
) -> tuple[list[dict], list[dict]]:
    """``(items, protected)`` of one collection's listing (``sizes``: key -> bytes) given the bytes
    of its surviving manifests (:func:`kept_manifest_keys`; None for one that could not be read).

    An item is one subject-revision older than the subject's newest COMPLETE revision (anything at
    or after it -- the current one, a publish still being written -- is kept) and named by no
    surviving manifest: neither as its ``hierarchy_revision`` nor by an artefact ``key``. A
    manifest that cannot be read protects the whole collection, as an unpublish refuses to guess.
    ``provider``: only subjects whose newest manifest names that provider. Pure."""
    unreadable = [k for k, raw in manifests.items() if raw is None]
    parsed: dict[str, Any] = {}
    for k, raw in manifests.items():
        if raw is None:
            continue
        try:
            parsed[k] = parse_manifest(raw)
        except ManifestError:
            unreadable.append(k)
    if unreadable:
        return [], [
            {
                "collection": collection,
                "reason": f"{len(unreadable)} manifest(s) could not be read (e.g. {sorted(unreadable)[0]}): "
                "nothing in this collection is purged rather than guessing what they name",
            }
        ]
    referenced: set[str] = set()
    for m in parsed.values():
        if m.hierarchy_revision:
            referenced.add(f"{ASSET_PREFIX}/{collection}/{collection}/{m.hierarchy_revision}/")
        for a in m.artefacts:
            if a.key:
                p = _revision_prefix(a.key)
                if p:
                    referenced.add(p)
    items: list[dict] = []
    protected: list[dict] = []
    for s in _subjects(collection, sizes.keys()):
        newest = s.latest_complete
        if newest is None:
            continue
        if provider is not None:
            m = parsed.get(asset_key(collection, s.subject, newest.revision, MANIFEST_FILENAME))
            if m is None or m.provider != provider:
                continue
        for r in s.revisions:
            if r.revision >= newest.revision:
                continue
            prefix = f"{ASSET_PREFIX}/{collection}/{s.subject}/{r.revision}/"
            keys = [prefix + f for f in r.files]
            if prefix in referenced:
                protected.append(
                    {"collection": collection, "subject": s.subject, "revision": r.revision,
                     "reason": "named by a surviving manifest"}  # fmt: skip
                )
                continue
            manifest = prefix + MANIFEST_FILENAME
            # Manifest first, as an unpublish deletes: a half-deleted revision reads unpublished.
            ordered = ([manifest] if manifest in keys else []) + [k for k in keys if k != manifest]
            items.append(
                {
                    "collection": collection,
                    "subject": s.subject,
                    "revision": r.revision,
                    "newest": newest.revision,
                    "keys": ordered,
                    "bytes": sum(int(sizes.get(k, 0) or 0) for k in keys),
                }
            )
    return items, protected


async def _read_manifests(storage, scope_obj, keys: list[str]) -> dict[str, Optional[bytes]]:
    gate = asyncio.Semaphore(MANIFEST_READ_CONCURRENCY)

    async def one(k: str) -> Optional[bytes]:
        async with gate:
            try:
                return await storage.get_bytes(scope_obj, k)
            except Exception:  # noqa: BLE001 - unreadable: protects the collection
                return None

    raws = await asyncio.gather(*(one(k) for k in keys))
    return dict(zip(keys, raws))


async def _plan_asset_revisions(storage, scope: str, spec: dict) -> tuple[list[dict], list[dict]]:
    from ..scope import Scope

    scope_obj = Scope.from_prefix(scope)
    names = await storage.list_child_names(scope_obj, f"{ASSET_PREFIX}/")
    items: list[dict] = []
    protected: list[dict] = []
    for coll in names:
        if coll.startswith("_") or (spec.get("collection") and coll.lower() != spec["collection"]):
            continue
        entries = await storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/{coll}/")
        sizes = {e.key: int(e.size or 0) for e in entries}
        wanted = kept_manifest_keys(coll, sizes.keys())
        if len(wanted) > MAX_MANIFESTS_PER_COLLECTION:
            protected.append(
                {"scope": scope, "collection": coll,
                 "reason": f"{len(wanted)} current manifests: too many to verify in one purge"}  # fmt: skip
            )
            continue
        manifests = await _read_manifests(storage, scope_obj, wanted)
        got, held = superseded_plan(coll, sizes, manifests, provider=spec.get("provider"))
        items += [{"scope": scope, **i} for i in got]
        protected += [{"scope": scope, **h} for h in held]
    return items, protected


# --- staging --------------------------------------------------------------------------------------


def staging_groups(entries: Iterable, prefix: str = f"{ASSET_PREFIX}/{STAGING_SEGMENT}/") -> dict[str, dict]:
    """``staging_id -> {keys, bytes, newest}`` from a listing of ``assets/_staging/``. ``newest`` is
    the latest ``last_modified`` (None when any file has none: its age is unknown). Pure."""
    out: dict[str, dict] = {}
    for e in entries:
        rest = e.key[len(prefix) :] if e.key.startswith(prefix) else None
        if not rest:
            continue
        sid, _, filename = rest.partition("/")
        if not sid or not filename:
            continue
        g = out.setdefault(sid, {"keys": [], "bytes": 0, "newest": None, "unknown_age": False})
        g["keys"].append(e.key)
        g["bytes"] += int(e.size or 0)
        t = _parse_time(e.last_modified)
        if t is None:
            g["unknown_age"] = True
        elif g["newest"] is None or t > g["newest"]:
            g["newest"] = t
    return out


async def _in_flight_staging(pool: asyncpg.Pool, since: datetime) -> tuple[Optional[datetime], list[str]]:
    """``(oldest live sweep's start, keys of queued / running audit rows since ``since``)``: what can
    still own a staging prefix."""
    live = await pool.fetchval(
        f"SELECT min(created_at) FROM asset_sweep_runs WHERE status = 'running' "
        f"AND heartbeat_at >= NOW() - INTERVAL '{LIVE_HEARTBEAT_S} seconds'"
    )
    keys = await pool.fetch(
        "SELECT key FROM audit_log WHERE ts >= $1 AND status IN ('queued', 'running') AND key IS NOT NULL", since
    )
    return live, [r["key"] for r in keys]


async def _plan_staging(pool, storage, scope: str, spec: dict, now: datetime) -> tuple[list[dict], list[dict]]:
    from ..scope import Scope

    scope_obj = Scope.from_prefix(scope)
    groups = staging_groups(await storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"))
    cutoff = now - timedelta(days=int(spec["older_than_days"]))
    old = {sid: g for sid, g in groups.items() if not g["unknown_age"] and g["newest"] and g["newest"] < cutoff}
    if not old:
        return [], []
    since = min(g["newest"] for g in old.values()) - timedelta(days=1)
    live_since, running_keys = await _in_flight_staging(pool, since)
    # ONLY ORPHANED STAGING GOES (``staging_classes``). Age alone once took everything old -- a
    # finished export a sweep had stopped waiting for went with the leftovers. Now a group that is
    # the newest export of its collection and target (``publishable``) is kept and listed with the
    # reason, as is one a job or live run may still own (``in_use``); publishing or discarding a
    # publishable one is the admin's call, in the Sources tab.
    from ..staging_classes import IN_USE, ORPHANED, classify_staging
    from ..staging_report import read_summaries

    summaries = await read_summaries(storage, scope_obj)
    flying = {sid for sid in old if any(sid in k for k in running_keys)}
    classes = classify_staging(old, summaries, now=now, in_flight_ids=flying, live_since=live_since)
    items, protected = [], []
    for sid, g in sorted(old.items()):
        c = classes[sid]
        doc = {"scope": scope, "staging_id": sid, "files": len(g["keys"]), "bytes": g["bytes"],
               "newest": g["newest"].isoformat(), "class": c["class"]}  # fmt: skip
        if c["class"] == ORPHANED:
            items.append({**doc, "keys": g["keys"], "reason": c["reason"]})
        else:
            why = c["reason"] if c["class"] == IN_USE else f"{c['reason']}: publish or discard it in the Sources tab"
            protected.append({**doc, "reason": why})
    return items, protected


# --- database kinds -------------------------------------------------------------------------------


async def _attr_rows(conn, spec: dict, where: str, *args) -> list[asyncpg.Record]:
    return await conn.fetch(
        f"""
        SELECT c.scope, c.provider, c.collection, c.rows, c.ingested_at, c.partition_name, c.source_status,
               c.source_checked_at, c.shadowed_by,
               COALESCE(pg_total_relation_size(to_regclass(c.partition_name)), 0) AS bytes
        FROM attr_collections c
        WHERE c.scope NOT LIKE 'corpus/%' AND ($1::text IS NULL OR c.scope = $1) AND ($2::text IS NULL OR c.provider = $2)
          AND ($3::text IS NULL OR c.collection = $3) AND ({where})
        ORDER BY c.collection, c.provider, c.scope
        """,
        spec.get("scope"),
        spec.get("provider"),
        spec.get("collection"),
        *args,
    )


def _attr_item(r, **extra) -> dict:
    return {
        "scope": r["scope"],
        "provider": r["provider"],
        "collection": r["collection"],
        "rows": int(r["rows"]),
        "bytes": int(r["bytes"]),
        "ingested_at": _iso(r["ingested_at"]),
        **extra,
    }


async def _plan_unlisted(conn, spec: dict, now: datetime) -> list[dict]:
    cutoff = now - timedelta(days=int(spec["older_than_days"]))
    rows = await _attr_rows(conn, spec, "c.source_status = 'unlisted' AND c.source_checked_at < $4", cutoff)
    return [_attr_item(r, unlisted_since=_iso(r["source_checked_at"])) for r in rows]


async def _plan_shadowed(conn, spec: dict) -> list[dict]:
    from .attr_precedence import covering_provider

    rows = await _attr_rows(
        conn,
        spec,
        "c.collection IN (SELECT collection FROM attr_collections GROUP BY collection HAVING count(DISTINCT provider) > 1)",
    )
    out = []
    for r in rows:
        covered = await covering_provider(conn, scope=r["scope"], provider=r["provider"], collection=r["collection"])
        if covered is not None:
            out.append(
                _attr_item(r, covered_by=covered["provider"], covered_in=covered["scope"], reason=covered["reason"])
            )
    return out


async def _plan_zombies(conn, spec: dict) -> list[dict]:
    rows = await conn.fetch(
        """
        SELECT id, provider, job, scope, created_at, heartbeat_at FROM asset_sweep_runs
        WHERE status = 'running' AND heartbeat_at < NOW() - $1::interval AND ($2::text IS NULL OR provider = $2)
        ORDER BY created_at
        """,
        ZOMBIE_AFTER,
        spec.get("provider"),
    )
    return [
        {
            "id": str(r["id"]),
            "provider": r["provider"],
            "job": r["job"],
            "scope": r["scope"],
            "created_at": _iso(r["created_at"]),
            "heartbeat_at": _iso(r["heartbeat_at"]),
        }  # fmt: skip
        for r in rows
    ]


def part_key_of_table(name: str) -> Optional[str]:
    """The partition a build table or a (detached) partition table belongs to."""
    m = _BUILD_RE.match(name) or _PART_RE.match(name)
    return m.group(1) if m else None


async def _plan_build_tables(conn) -> list[dict]:
    rows = await conn.fetch(
        """
        SELECT c.relname, pg_total_relation_size(c.oid) AS bytes FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace AND n.nspname = current_schema()
        WHERE c.relkind = 'r' AND (c.relname LIKE 'attr\\_n\\_%' OR c.relname LIKE 'attr\\_p\\_%')
          AND NOT EXISTS (SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.oid)
        ORDER BY c.relname
        """
    )
    return [
        {"table": r["relname"], "bytes": int(r["bytes"]), "part_key": part_key_of_table(r["relname"])}
        for r in rows
        if part_key_of_table(r["relname"])
    ]


# --- plan, preview, confirm -----------------------------------------------------------------------


def _object_scopes(spec: dict) -> list[str]:
    return [spec["scope"]] if spec.get("scope") else list(DEFAULT_OBJECT_SCOPES)


async def plan_purge(pool: asyncpg.Pool, storage, spec: dict, *, now: Optional[datetime] = None) -> dict:
    """What a purge of ``spec`` would do: ``{kind: {"items": [...], "protected": [...]}}``."""
    now = now or datetime.now(timezone.utc)
    plan: dict[str, dict] = {}
    kinds = spec["kinds"]
    async with pool.acquire() as conn:
        if "unlisted" in kinds:
            plan["unlisted"] = {"items": await _plan_unlisted(conn, spec, now), "protected": []}
        if "shadowed" in kinds:
            plan["shadowed"] = {"items": await _plan_shadowed(conn, spec), "protected": []}
        if "zombie_runs" in kinds:
            plan["zombie_runs"] = {"items": await _plan_zombies(conn, spec), "protected": []}
        if "build_tables" in kinds:
            plan["build_tables"] = {"items": await _plan_build_tables(conn), "protected": []}
    # A set listed under two kinds is dropped once, by the first.
    if "unlisted" in plan and "shadowed" in plan:
        seen = {(i["scope"], i["provider"], i["collection"]) for i in plan["unlisted"]["items"]}
        plan["shadowed"]["items"] = [
            i for i in plan["shadowed"]["items"] if (i["scope"], i["provider"], i["collection"]) not in seen
        ]
    for kind in OBJECT_KINDS:
        if kind not in kinds:
            continue
        items: list[dict] = []
        protected: list[dict] = []
        for scope in _object_scopes(spec):
            try:
                if kind == "asset_revisions":
                    got, held = await _plan_asset_revisions(storage, scope, spec)
                else:
                    got, held = await _plan_staging(pool, storage, scope, spec, now)
            except Exception as exc:  # noqa: BLE001 - one scope's store failing is reported
                held, got = [{"scope": scope, "reason": f"could not be listed: {exc}"}], []
            items += got
            protected += held
        plan[kind] = {"items": items, "protected": protected}
    return plan


def _item_bytes(kind: str, item: dict) -> int:
    return int(item.get("bytes") or 0)


def summarize(plan: dict) -> dict:
    """What a preview (or a confirm) answers: per kind counts, bytes and the first items; per
    collection the rows and bytes each kind removes. Key lists never leave the server."""
    kinds: dict[str, dict] = {}
    per_coll: dict[tuple, dict] = {}
    for kind, part in plan.items():
        items = part.get("items", [])
        listed = []
        for i in items[:PREVIEW_LIST_MAX]:
            listed.append({k: v for k, v in i.items() if k != "keys"})
        kinds[kind] = {
            "count": len(items),
            "bytes": sum(_item_bytes(kind, i) for i in items),
            "rows": sum(int(i.get("rows") or 0) for i in items),
            "protected": len(part.get("protected", [])),
            "items": listed,
            "protected_items": part.get("protected", [])[:PREVIEW_LIST_MAX],
            "skipped": part.get("skipped", [])[:PREVIEW_LIST_MAX],
            "errors": part.get("errors", []),
        }
        for i in items:
            if "collection" not in i:
                continue
            key = (kind, i.get("scope"), i.get("provider"), i["collection"])
            c = per_coll.setdefault(
                key,
                {"kind": kind, "scope": i.get("scope"), "provider": i.get("provider"), "collection": i["collection"],
                 "rows": 0, "bytes": 0, "items": 0},  # fmt: skip
            )
            c["rows"] += int(i.get("rows") or 0)
            c["bytes"] += _item_bytes(kind, i)
            c["items"] += 1
    collections = sorted(per_coll.values(), key=lambda c: (-c["bytes"], c["collection"], c["kind"]))
    return {
        "kinds": kinds,
        "collections": collections,
        "bytes": sum(k["bytes"] for k in kinds.values()),
        "rows": sum(k["rows"] for k in kinds.values()),
    }


async def preview(pool: asyncpg.Pool, storage, spec: dict, *, user: Optional[str]) -> dict:
    """Plan ``spec``, store the plan under a new token, answer the summary and the token."""
    t0 = time.perf_counter()
    plan = await plan_purge(pool, storage, spec)
    token = secrets.token_urlsafe(18)
    await pool.execute(
        "INSERT INTO db_purges (token, spec, plan, created_by) VALUES ($1, $2::jsonb, $3::jsonb, $4)",
        token,
        canonical(spec),
        json.dumps(plan, default=str),
        user,
    )
    expires = datetime.now(timezone.utc) + PREVIEW_TTL
    return {
        "dry_run": True,
        "token": token,
        "expires_at": expires.isoformat(),
        "spec": spec,
        **summarize(plan),
        "took_ms": round((time.perf_counter() - t0) * 1000),
    }


def _loads(v) -> Any:
    return json.loads(v) if isinstance(v, str) else v


async def claim_preview(conn, token: str, spec: dict, user: Optional[str]) -> dict:
    """The plan stored under ``token`` for the identical ``spec``, marked confirmed (good once,
    for :data:`PREVIEW_TTL`). Also claims an attribute resolve's preview
    (``attr_precedence.confirm_resolve``), whose spec carries ``"op": "attr_resolve"``."""
    row = await conn.fetchrow("SELECT spec, plan, created_at, confirmed_at FROM db_purges WHERE token = $1", token)
    if row is None:
        raise PurgeConflict("no such preview: preview again")
    if row["confirmed_at"] is not None:
        raise PurgeConflict("this preview was already confirmed: preview again")
    if row["created_at"] < datetime.now(timezone.utc) - PREVIEW_TTL:
        raise PurgeConflict("this preview has expired: preview again")
    if canonical(_loads(row["spec"])) != canonical(spec):
        raise PurgeConflict("the confirm names a different spec than the preview: preview again")
    claimed = await conn.fetchval(
        "UPDATE db_purges SET confirmed_by = $2, confirmed_at = NOW() WHERE token = $1 AND confirmed_at IS NULL "
        "RETURNING token",
        token,
        user,
    )
    if claimed is None:
        raise PurgeConflict("this preview was already confirmed: preview again")
    return _loads(row["plan"])


async def _run_db_kinds(pool, conn, plan: dict) -> set[str]:
    """Each DB item, re-checked just before it goes. Mutates ``plan``: done items stay in
    ``items``, changed ones move to ``skipped``, failures to ``errors``."""
    from .attr_precedence import covering_provider

    touched: set[str] = set()
    for kind in ("unlisted", "shadowed"):
        part = plan.get(kind)
        if not part:
            continue
        done, skipped, errors = [], [], []
        for i in part["items"]:
            try:
                if kind == "shadowed":
                    async with pool.acquire() as c2:
                        still = await covering_provider(
                            c2, scope=i["scope"], provider=i["provider"], collection=i["collection"]
                        )
                    if still is None:
                        skipped.append({**i, "reason": "no longer covered by another provider"})
                        continue
                dropped = await ai.drop_attr_collection(
                    pool,
                    scope=i["scope"],
                    provider=i["provider"],
                    collection=i["collection"],
                    unless_changed_since=_parse_time(i.get("ingested_at")),
                    only_if="source_status = 'unlisted'" if kind == "unlisted" else None,
                )
            except Exception as exc:  # noqa: BLE001 - one set's failure is reported, not fatal
                errors.append(f"{i['provider']}/{i['collection']} in {i['scope']}: {exc}")
                continue
            if dropped:
                done.append(i)
                touched.update({"attr_values", "attr_collections"})
            else:
                skipped.append({**i, "reason": "reingested or changed since the preview"})
        part.update(items=done, skipped=skipped, errors=errors)
    part = plan.get("zombie_runs")
    if part:
        ids = [i["id"] for i in part["items"]]
        rows = await conn.fetch(
            """
            UPDATE asset_sweep_runs SET status = 'cancelled', finished_at = NOW(),
                error = COALESCE(error, 'cancelled by a purge: no heartbeat since ' || heartbeat_at::text)
            WHERE id = ANY($1::uuid[]) AND status = 'running' AND heartbeat_at < NOW() - $2::interval
            RETURNING id
            """,
            ids,
            ZOMBIE_AFTER,
        )
        cancelled = {str(r["id"]) for r in rows}
        if cancelled:
            await conn.execute(
                "UPDATE asset_sweep_items SET status = 'skipped', message = 'the sweep was cancelled by a purge', "
                "worker_slot = FALSE WHERE run_id = ANY($1::uuid[]) "
                "AND status IN ('pending', 'waiting', 'fetching', 'publishing')",
                list(cancelled),
            )
            touched.update({"asset_sweep_runs", "asset_sweep_items"})
        part.update(
            items=[i for i in part["items"] if i["id"] in cancelled],
            skipped=[
                {**i, "reason": "heartbeat again, or finished"} for i in part["items"] if i["id"] not in cancelled
            ],
        )
    part = plan.get("build_tables")
    if part:
        done, skipped, errors = [], [], []
        for i in part["items"]:
            lock = ai._lock_id(i["part_key"])
            if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", lock):
                skipped.append({**i, "reason": "an ingest of its partition is running"})
                continue
            try:
                detached = await conn.fetchval(
                    "SELECT to_regclass($1) IS NOT NULL AND NOT EXISTS "
                    "(SELECT 1 FROM pg_inherits WHERE inhrelid = to_regclass($1))",
                    i["table"],
                )
                if not detached:
                    skipped.append({**i, "reason": "attached or gone since the preview"})
                    continue
                await conn.execute(f"DROP TABLE IF EXISTS {ai._ident(i['table'])}")
                done.append(i)
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{i['table']}: {exc}")
            finally:
                await conn.execute("SELECT pg_advisory_unlock($1)", lock)
        part.update(items=done, skipped=skipped, errors=errors)
    return touched


async def _run_object_kinds(pool, storage, spec: dict, plan: dict) -> None:
    """After the database work: delete what is STILL purgeable of what was previewed (the plan is
    recomputed for the same spec and intersected -- a newer manifest naming an old revision, or a
    job that took up a staging id, keeps it). Idempotent: a key already gone is not an error."""
    from ..scope import Scope

    now = datetime.now(timezone.utc)
    for kind in OBJECT_KINDS:
        part = plan.get(kind)
        if not part or not part["items"]:
            continue
        fresh: list[dict] = []
        for scope in sorted({i["scope"] for i in part["items"]}):
            if kind == "asset_revisions":
                got, _ = await _plan_asset_revisions(storage, scope, spec)
            else:
                got, _ = await _plan_staging(pool, storage, scope, spec, now)
            fresh += got

        def ident(i: dict) -> tuple:
            return (i["scope"], i.get("collection"), i.get("subject"), i.get("revision"), i.get("staging_id"))

        still = {ident(i) for i in fresh}
        done, skipped, errors = [], [], []
        for i in part["items"]:
            if ident(i) not in still:
                skipped.append({**{k: v for k, v in i.items() if k != "keys"}, "reason": "changed since the preview"})
                continue
            try:
                failed = await storage.delete_many(Scope.from_prefix(i["scope"]), i["keys"])
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{i['scope']} {i.get('collection') or i.get('staging_id')}: {exc}")
                continue
            if failed:
                errors.append(f"{i['scope']}: {len(failed)} key(s) could not be deleted (e.g. {failed[0]})")
            done.append(i)
        part.update(items=done, skipped=skipped, errors=errors)


async def confirm(
    pool: asyncpg.Pool, storage, spec: dict, token: str, *, user: Optional[str], vacuum: bool = True
) -> dict:
    """Run the plan previewed under ``token`` for the identical ``spec`` (module docstring). Raises
    :class:`PurgeConflict` (409) for a stale or mismatched token, :class:`.storage_insight.PruneBusy`
    (409) while a prune or another purge runs."""
    t0 = time.perf_counter()
    vacuumed: list[str] = []
    vacuum_errors: list[str] = []
    async with pool.acquire() as conn:
        if not await conn.fetchval("SELECT pg_try_advisory_lock($1)", PRUNE_LOCK_ID):
            raise PruneBusy("a database prune or purge is running")
        try:
            plan = await claim_preview(conn, token, spec, user)
            touched = await _run_db_kinds(pool, conn, plan)
            if vacuum:
                for table in sorted(touched):
                    try:
                        await conn.execute(f'VACUUM (ANALYZE) "{table}"')
                        vacuumed.append(table)
                    except Exception as exc:  # noqa: BLE001 - autovacuum will get there
                        vacuum_errors.append(f"{table}: {exc}")
            await _run_object_kinds(pool, storage, spec, plan)
        finally:
            await conn.execute("SELECT pg_advisory_unlock($1)", PRUNE_LOCK_ID)
    summary = summarize(plan)
    errors = [e for k in summary["kinds"].values() for e in k["errors"]]
    result = {
        "dry_run": False,
        "token": token,
        "spec": spec,
        **summary,
        "vacuum": {"ran": vacuumed, "errors": vacuum_errors},
        "took_ms": round((time.perf_counter() - t0) * 1000),
    }
    await pool.execute(
        "UPDATE db_purges SET result = $2::jsonb WHERE token = $1",
        token,
        json.dumps({k: v for k, v in result.items() if k != "spec"}, default=str),
    )
    try:
        await insert_audit(
            pool,
            user_sub=user,
            scope_kind="shared",
            scope_id=spec.get("scope"),
            action="db_purge",
            key=f"db_purge/{token}:{','.join(spec['kinds'])}",
            status="error" if errors else "done",
            error="; ".join(errors)[:2000] if errors else None,
            duration_ms=result["took_ms"],
        )
    except Exception:  # noqa: BLE001 - the purge is done; its db_purges row records it
        logger.exception("db purge %s: the audit row could not be written", token)
    logger.info(
        "db purge by %s: %s, %d byte(s)%s",
        user,
        ", ".join(f"{k} {v['count']}" for k, v in summary["kinds"].items()),
        summary["bytes"],
        f", {len(errors)} error(s)" if errors else "",
    )
    return result
