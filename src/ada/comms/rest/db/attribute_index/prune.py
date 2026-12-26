"""Keeping only the newest copy of a collection."""

from __future__ import annotations

from typing import Iterable, Optional

import asyncpg

from .base import SHARED_SCOPE, _iso
from .dropping import drop_attr_collection
from .fold import _fold_one

# --- keeping only the newest copy ----------------------------------------------------------------


def _numeric(revision: Optional[str]) -> Optional[float]:
    try:
        return float(revision) if revision is not None else None
    except ValueError:
        return None


def newest_copy(members: list[dict]) -> dict:
    """Which of a collection's copies is the freshest: ``members`` carry ``scope``, ``revision`` and
    ``ingested_at``.

    A revision is the provider's own token and core cannot order two of them in general, so they
    are compared only when every one is a number; otherwise the copy ingested last carries the later
    revision (a sweep ingests what its source has now). Copies at the SAME revision hold the same
    rows, so among them the shared scope's is kept -- the one everyone may read -- and then the
    latest ingest."""
    nums = [_numeric(m["revision"]) for m in members]
    numeric = all(n is not None for n in nums)

    def at(m: dict) -> str:
        v = m["ingested_at"]
        return v.isoformat() if hasattr(v, "isoformat") else str(v or "")

    if numeric:
        top = max(nums)
        best = [m for m, n in zip(members, nums) if n == top]
    else:
        latest = max(at(m) for m in members)
        best = [m for m in members if at(m) == latest]
        # Copies sharing the newest revision are one revision, wherever they were ingested.
        revs = {m["revision"] for m in best if m["revision"] is not None}
        best = [m for m in members if m["revision"] in revs] if revs else best
    return max(best, key=lambda m: (m["scope"] == SHARED_SCOPE, at(m), m["scope"]))


async def prune_attr_revisions(
    pool: asyncpg.Pool,
    *,
    provider: Optional[str] = None,
    scopes: Optional[Iterable[str]] = None,
    collections: Optional[Iterable[str]] = None,
    include_narrowing: bool = False,
    dry_run: bool = True,
    pruned_by: Optional[str] = None,
) -> dict:
    """Keep only the freshest copy (:func:`newest_copy`) of every (provider, collection) held in
    more than one scope -- narrowed to ``provider``, to copies in ``scopes`` (at least two of them)
    and to ``collections``.

    Nothing anyone could search is hidden on the quiet. When the copy kept is the shared scope's,
    each older copy is FOLDED (:func:`_fold_in_tx`): its scope and every scope it was shared into
    search the shared copy instead. When the copy kept lies in a narrower scope -- a project's,
    newer than the shared one -- its rows are never shared on (a project's data does not leave it on
    its own), so dropping an older copy would hide the collection from that copy's readers: those
    copies are SKIPPED with ``reason: "narrowing"`` unless ``include_narrowing``, and then simply
    dropped, nothing shared anywhere. A dry run (the default) answers the plan."""
    wanted_scopes = sorted(set(scopes)) if scopes is not None else None
    wanted = sorted({c.lower() for c in collections}) if collections is not None else None
    rows = await pool.fetch(
        """
        SELECT scope, provider, collection, revision, rows, ingested_at,
               COALESCE(pg_total_relation_size(to_regclass(partition_name)), 0) AS bytes
        FROM attr_collections
        WHERE ($1::text IS NULL OR provider = $1) AND ($2::text[] IS NULL OR scope = ANY($2))
          AND ($3::text[] IS NULL OR collection = ANY($3))
        ORDER BY provider, collection, scope
        """,
        provider,
        wanted_scopes,
        wanted,
    )
    by_key: dict[tuple[str, str], list[dict]] = {}
    for r in rows:
        by_key.setdefault((r["provider"], r["collection"]), []).append(
            {
                "scope": r["scope"],
                "revision": r["revision"],
                "rows": int(r["rows"]),
                "bytes": int(r["bytes"]),
                "ingested_at": r["ingested_at"],
            }
        )

    def doc(m: dict, **extra) -> dict:
        return {**m, "ingested_at": _iso(m["ingested_at"]), **extra}

    plan: list[dict] = []
    for (prov, coll), members in sorted(by_key.items()):
        if len(members) < 2:
            continue
        keep = newest_copy(members)
        entry = {"provider": prov, "collection": coll, "kept": doc(keep), "dropped": [], "skipped": []}
        for m in members:
            if m is keep:
                continue
            if keep["scope"] == SHARED_SCOPE:
                entry["dropped"].append(doc(m, action="fold"))
            elif include_narrowing:
                entry["dropped"].append(doc(m, action="drop"))
            else:
                entry["skipped"].append(
                    doc(
                        m,
                        reason="narrowing",
                        note=f"the newest copy is only in {keep['scope']}: dropping this one would hide the "
                        f"collection from whoever reads {m['scope']} -- re-sweep it there instead",
                    )
                )
        plan.append(entry)

    errors: list[str] = []
    if not dry_run:
        for entry in plan:
            done = []
            for d in entry["dropped"]:
                try:
                    if d["action"] == "fold":
                        fold = await _fold_one(
                            pool, drop_scope=d["scope"], provider=entry["provider"], collection=entry["collection"],
                            folded_by=pruned_by,
                        )  # fmt: skip
                        if fold is None:
                            continue
                        done.append({**d, "bytes": fold["bytes_freed"], "repointed": fold["repointed"]})
                    else:
                        if await drop_attr_collection(
                            pool, scope=d["scope"], provider=entry["provider"], collection=entry["collection"]
                        ):
                            done.append(d)
                except Exception as exc:  # noqa: BLE001 - one copy's failure is reported, not fatal
                    errors.append(f"{entry['provider']}/{entry['collection']} in {d['scope']}: {exc}")
            entry["dropped"] = done
    dropped = [d for e in plan for d in e["dropped"]]
    return {
        "dry_run": dry_run,
        "include_narrowing": include_narrowing,
        "collections": plan,
        "dropped": len(dropped),
        "skipped": sum(len(e["skipped"]) for e in plan),
        "bytes": sum(d["bytes"] for d in dropped),
        "errors": errors,
    }
