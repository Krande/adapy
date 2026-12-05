"""What each staged-and-unpublished group (``assets/_staging/<id>/``) IS, for the Sources tab and for
the staging retention.

WHY. Staging is the hand-over between a provider's job (which stages what it fetched and answers
``asset_staging_id``) and core's publish (which consumes the staging it was handed and clears it,
``asset_publish.consumed_staging``). Everything that stops between the two leaves bytes behind that
nothing will ever pick up: a fetch that finished but whose job record a delivery guard had written
off, a sweep that stopped waiting before a long export ended, a cancelled or interrupted run, a
request whose browser went away. Unclassified, the listing is one size and a "Clear all" button --
the admin can only keep everything (a provider store measured at more than 15 GB) or throw away
exports that took hours and were never published. So each group is put in ONE class:

``publishable``  a finished export never published: the provider job's summary that names it is the
                 NEWEST summary for its collection and target. Publishing it is the fix; discarding
                 it throws an export away.
``orphaned``     nothing will publish it: no summary names it any more (its request's summary is gone,
                 or it was an upload nobody finished), or a NEWER export of the same collection and
                 target exists, which is the one to publish. Safe to discard.
``in_use``       a job or a live run may still own it: a queued or running job names it, a sweep
                 that started before its last write is still running, or it was written within
                 :data:`MIN_AGE_S` (a publish may be about to consume it). Never discarded.

Pure: the caller lists the groups and the summaries and says what is in flight.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable, Mapping, Optional

__all__ = [
    "IN_USE",
    "MIN_AGE_S",
    "ORPHANED",
    "PUBLISHABLE",
    "StagedSummary",
    "classify_staging",
    "summary_from_json",
]

PUBLISHABLE = "publishable"
ORPHANED = "orphaned"
IN_USE = "in_use"

#: Staging written this recently is in use whatever else is known: the publish that consumes it may
#: be seconds away, and a job's summary is written only after its staging.
MIN_AGE_S = 3600.0

#: Summary statuses that mean the export finished (its staging is complete).
_FINISHED_OK = frozenset({"ok", "partial", "done", None})


@dataclass(frozen=True)
class StagedSummary:
    """One provider job's summary, as far as staging cares: where it is, what it names, and what it
    is an export OF (collection and target), and when it was produced."""

    key: str
    ids: tuple[str, ...]
    collection: Optional[str]
    target: Optional[str]
    produced_at: Optional[datetime]
    status: Optional[str] = None
    plugin: Optional[str] = None

    @property
    def subject(self) -> tuple[Optional[str], Optional[str], Optional[str]]:
        return (self.plugin, (self.collection or "").lower() or None, self.target)


def _parse_time(v: Any) -> Optional[datetime]:
    """An aware datetime (a naive one is read as UTC), or None."""
    if isinstance(v, str) and v:
        try:
            v = datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(v, datetime):
        return None
    return v if v.tzinfo is not None else v.replace(tzinfo=timezone.utc)


def summary_from_json(key: str, doc: Any, last_modified: Any = None) -> Optional[StagedSummary]:
    """A :class:`StagedSummary` from a provider job's summary document, or None when it names no
    staging. ``asset_staging_ids`` (a collection staged in parts) or the one ``asset_staging_id``."""
    if isinstance(doc, Mapping) and isinstance(doc.get("summary"), Mapping):
        doc = doc["summary"]
    if not isinstance(doc, Mapping):
        return None
    raw = doc.get("asset_staging_ids")
    ids = raw if isinstance(raw, list) else [doc.get("asset_staging_id")]
    clean = tuple(dict.fromkeys(str(i).strip() for i in ids if isinstance(i, str) and i.strip()))
    if not clean:
        return None
    source = doc.get("source") if isinstance(doc.get("source"), Mapping) else {}
    collection = doc.get("collection") or source.get("collection") or doc.get("project")
    target = doc.get("sweep_target") or doc.get("target") or doc.get("action")
    produced = _parse_time(doc.get("produced_at")) or _parse_time(last_modified)
    return StagedSummary(
        key=key,
        ids=clean,
        collection=str(collection) if collection else None,
        target=str(target) if target else None,
        produced_at=produced,
        status=str(doc["status"]) if doc.get("status") is not None else None,
        plugin=str(doc["plugin"]) if doc.get("plugin") else None,
    )


def classify_staging(
    groups: Mapping[str, Mapping[str, Any]],
    summaries: Iterable[StagedSummary],
    *,
    now: datetime,
    in_flight_ids: Iterable[str] = (),
    live_since: Optional[datetime] = None,
    min_age_s: float = MIN_AGE_S,
) -> dict[str, dict]:
    """``staging_id -> {class, reason, collection?, target?, produced_at?, summary_key?}`` for every
    group of ``groups`` (``staging_id -> {bytes, newest}``; ``newest`` a datetime or None).

    The newest summary per (plugin, collection, target) is the export that counts: a group it names
    is ``publishable``, one only an older summary names is ``orphaned`` (superseded). See the module
    docstring for ``in_use``, which wins over both."""
    now = _parse_time(now) or datetime.now(timezone.utc)
    floor = datetime.min.replace(tzinfo=timezone.utc)
    named: dict[str, StagedSummary] = {}
    newest_of: dict[tuple, StagedSummary] = {}
    for s in summaries:
        for sid in s.ids:
            prev = named.get(sid)
            if prev is None or (s.produced_at or floor) > (prev.produced_at or floor):
                named[sid] = s
        cur = newest_of.get(s.subject)
        if cur is None or (s.produced_at or floor) > (cur.produced_at or floor):
            newest_of[s.subject] = s
    live_since = _parse_time(live_since)
    flying = set(in_flight_ids)
    out: dict[str, dict] = {}
    for sid, g in groups.items():
        newest = _parse_time(g.get("newest"))
        s = named.get(sid)
        doc: dict[str, Any] = {}
        if s is not None:
            doc = {
                "collection": s.collection,
                "target": s.target,
                "produced_at": s.produced_at.isoformat() if s.produced_at else None,
                "summary_key": s.key,
            }
        if sid in flying:
            out[sid] = {"class": IN_USE, "reason": "a queued or running job names it", **doc}
            continue
        if newest is None:
            out[sid] = {"class": IN_USE, "reason": "its age is unknown", **doc}
            continue
        if (now - newest) < timedelta(seconds=min_age_s):
            out[sid] = {
                "class": IN_USE,
                "reason": "written within the last hour: a publish may be about to take it",
                **doc,
            }
            continue
        if live_since is not None and live_since <= newest:
            out[sid] = {"class": IN_USE, "reason": "a sweep that started before its last write is still running", **doc}
            continue
        if s is None:
            out[sid] = {"class": ORPHANED, "reason": "no export names it any more", **doc}
            continue
        latest = newest_of.get(s.subject)
        if latest is not None and latest.key != s.key and sid not in latest.ids:
            when = latest.produced_at.isoformat() if latest.produced_at else "later"
            out[sid] = {
                "class": ORPHANED,
                "reason": f"a newer export of {s.collection or '?'} / {s.target or '?'} exists ({when})",
                **doc,
            }
            continue
        if s.status not in _FINISHED_OK:
            out[sid] = {"class": ORPHANED, "reason": f"its export ended {s.status!r}", **doc}
            continue
        out[sid] = {"class": PUBLISHABLE, "reason": "a finished export that was never published", **doc}
    return out
