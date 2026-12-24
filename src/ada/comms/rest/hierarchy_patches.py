"""Hierarchy patches: the tree's half of "apply changes" (docs/design/apply-changes.md section 4).

A provider that applies only what changed since its last run cannot republish a whole spine to say
"this element moved" -- a site spine is tens of MB, and rewriting it would undo the whole point of
applying at the lowest level. So it stages ``hierarchy-patch.json`` instead, and core keeps it
BESIDE the published spines, never in them:

* **Stored durably, per collection, in order.** ``assets/<collection>/_patches/hierarchy/<seq>.json``,
  where ``<seq>`` is a microsecond UTC instant plus a short random tail, so LEXICAL order is the
  order the patches were stored in (the same trick the revision segment plays). ``_patches`` sits
  where a subject would, and a leading ``_`` is reserved for core (``ada.assets.keys``): the index
  fold skips it, it can never be a subject, and the collection's own listing still carries it -- so
  everything keyed on that listing (the geometry roll-up's token, a clash check's) moves when a
  patch lands, with no extra invalidation.
* **Overlaid at read time.** The tree route serves a spine with every non-superseded patch applied
  in order: an upsert replaces or inserts a row BY ID (its ``parent`` decides where it hangs, so a
  moved node leaves its old parent), a delete drops the row and its whole subtree, and the
  ``children`` counts of a level follow. The overlay is keyed by PARENT ID, not by spine, so a row
  whose new parent lives in another subject's spine appears when THAT spine is served.
* **Superseded by a newer full publish.** Each patch records the instant it was stored (``at``) and
  the spine revisions it was written over (``applies_over``: the collection index and the spines of
  the subjects it touches, as they stood). Serving spine ``S@R``, a patch whose threshold for ``S``
  (its ``applies_over`` entry, else ``at``) is older than ``R`` is ignored: that spine was published
  after the patch and already says what the patch said -- or something newer. Applying a patch over
  a spine that already reflects it is harmless (every upsert and delete is idempotent), which is why
  the same-second boundary errs on the side of applying.

A spine is never rewritten to apply a patch; compacting patches into a new spine is the next full
export's job, and :func:`prune_superseded_hierarchy_patches` drops the ones it made redundant.

The writer (:func:`store_hierarchy_patch`) is called by the publish job when a staging carries the
role; the readers are the tree route, the geometry roll-up and the build route
(``ada.comms.rest.routes.assets``).
"""

from __future__ import annotations

import datetime as _dt
import json
import os
import threading
import time
import uuid
from array import array
from dataclasses import dataclass, field
from typing import Any, Iterable, Iterator, Mapping, Sequence

from ada.assets.compact import HashIndex
from ada.assets.index import fold_listing
from ada.assets.keys import ASSET_PREFIX, is_valid_segment, revision_from_instant
from ada.assets.manifest import HIERARCHY_FILENAME
from ada.assets.projection import _as_leaf as as_leaf
from ada.config import logger

from .load_budget import ASSET_BUDGET, Reservation, read_decoded

__all__ = [
    "HIERARCHY_PATCH_SCHEMA",
    "PATCHES_SEGMENT",
    "base_descendants",
    "HierarchyOverlay",
    "HierarchyPatch",
    "HierarchyPatchError",
    "OverlaidSpine",
    "clear_hierarchy_patch_caches",
    "hierarchy_patch_prefix",
    "is_patch_key",
    "list_hierarchy_patch_keys",
    "list_hierarchy_patches",
    "parse_hierarchy_patch",
    "patch_keys_in",
    "prune_superseded_hierarchy_patches",
    "read_hierarchy_patches",
    "store_hierarchy_patch",
    "validate_hierarchy_patch",
]

HIERARCHY_PATCH_SCHEMA = "ada.assets/hierarchy-patch@1"

#: The core-reserved segment patches live under, in the SUBJECT position of a collection.
PATCHES_SEGMENT = "_patches"
_HIERARCHY_KIND = "hierarchy"


class HierarchyPatchError(ValueError):
    """A ``hierarchy-patch.json`` core refuses. The message names the field and what it expected,
    because it surfaces to a provider author who cannot see this module."""


def hierarchy_patch_prefix(collection: str) -> str:
    """``assets/<collection>/_patches/hierarchy/`` -- where a collection's hierarchy patches live."""
    return f"{ASSET_PREFIX}/{collection}/{PATCHES_SEGMENT}/{_HIERARCHY_KIND}/"


def is_patch_key(key: str) -> bool:
    """True for any key under a collection's ``_patches/`` (of any kind)."""
    parts = key.split("/", 3)
    return len(parts) >= 3 and parts[0] == ASSET_PREFIX and parts[2] == PATCHES_SEGMENT


def patch_keys_in(keys: Iterable[str], collection: str) -> list[str]:
    """The hierarchy patch keys of ``collection`` among ``keys`` (a listing of the collection),
    oldest first -- lexical order is store order by construction of ``<seq>``."""
    prefix = hierarchy_patch_prefix(collection)
    return sorted(k for k in keys if k.startswith(prefix) and k.endswith(".json"))


# -- the document ------------------------------------------------------------------------------


@dataclass(frozen=True)
class HierarchyPatch:
    """One stored patch, in store order.

    ``upsert`` rows are positional against ``cols`` (as in a spine); ``records()`` gives them by
    name. ``at`` is the compact UTC instant it was stored at -- the same form as a revision, so the
    two compare lexically -- and ``applies_over`` the spine revisions it was written over."""

    key: str
    seq: str
    at: str
    provider: str
    collection: str
    cols: tuple[str, ...]
    upsert: tuple[tuple, ...]
    delete: tuple[str, ...]
    applies_over: Mapping[str, str] = field(default_factory=dict)

    def threshold(self, subject: str) -> str:
        """The newest revision of ``subject``'s spine this patch still applies over."""
        return self.applies_over.get(subject) or self.at

    def superseded_for(self, subject: str, revision: str) -> bool:
        """Whether spine ``subject@revision`` was published after this patch (and so already says
        what it said)."""
        return revision > self.threshold(subject)

    def records(self) -> list[dict]:
        return [dict(zip(self.cols, row)) for row in self.upsert]

    def edges(self) -> list[tuple[str, str | None]]:
        """``(id, parent)`` of every upserted row -- what the geometry roll-up reads."""
        id_at, parent_at = self.cols.index("id"), self.cols.index("parent")
        return [(str(r[id_at]), None if r[parent_at] is None else str(r[parent_at])) for r in self.upsert]


def validate_hierarchy_patch(doc: Any, *, collection: str) -> tuple[tuple[str, ...], list[list], list[str]]:
    """``(cols, upsert rows, delete ids)`` of a staged patch, or :class:`HierarchyPatchError`.

    The contract (apply-changes.md section 3): ``schema`` is ``ada.assets/hierarchy-patch@1``,
    ``collection`` is the one being applied, ``cols`` names the spine columns the rows carry and
    holds at least ``id`` and ``parent``, every ``upsert`` row is positional against ``cols`` with a
    non-empty ``id`` and a ``parent`` that is an id or null, and ``delete`` is a list of ids."""
    if not isinstance(doc, Mapping):
        raise HierarchyPatchError(f"a hierarchy patch must be a JSON object, got {type(doc).__name__}")
    if doc.get("schema") != HIERARCHY_PATCH_SCHEMA:
        raise HierarchyPatchError(
            f"unknown hierarchy patch schema {doc.get('schema')!r}: this core reads {HIERARCHY_PATCH_SCHEMA!r} only"
        )
    named = doc.get("collection")
    # Case-blind, as every collection lookup in the provider store is (``lower(collection)``).
    if not isinstance(named, str) or named.strip().lower() != str(collection).strip().lower():
        raise HierarchyPatchError(
            f"hierarchy patch is for collection {doc.get('collection')!r}, not {collection!r} -- a patch applies "
            f"to the collection it was produced for and nothing else"
        )
    cols = doc.get("cols")
    if not isinstance(cols, (list, tuple)) or not all(isinstance(c, str) and c for c in cols):
        raise HierarchyPatchError("'cols' must be a list of column names (the spine's)")
    if len(set(cols)) != len(cols):
        raise HierarchyPatchError(f"'cols' names a column twice: {list(cols)}")
    for required in ("id", "parent"):
        if required not in cols:
            raise HierarchyPatchError(f"'cols' must contain {required!r}: a row is placed by its id and its parent")
    id_at, parent_at = cols.index("id"), cols.index("parent")
    # ``leaf`` as a spine carries it (1/0), whatever the provider wrote: an overlaid row and a
    # spine row of the same level must read the same. Also run on read, so stored patches comply.
    leaf_at = cols.index("leaf") if "leaf" in cols else None
    upsert = doc.get("upsert") or []
    delete = doc.get("delete") or []
    if not isinstance(upsert, (list, tuple)):
        raise HierarchyPatchError("'upsert' must be a list of rows")
    if not isinstance(delete, (list, tuple)):
        raise HierarchyPatchError("'delete' must be a list of node ids")
    rows: list[list] = []
    for i, row in enumerate(upsert):
        if not isinstance(row, (list, tuple)) or len(row) != len(cols):
            raise HierarchyPatchError(
                f"upsert row {i} has {len(row) if isinstance(row, (list, tuple)) else 'no'} values but there are "
                f"{len(cols)} columns -- rows are positional against 'cols'"
            )
        node, up = row[id_at], row[parent_at]
        if not isinstance(node, str) or not node:
            raise HierarchyPatchError(f"upsert row {i}: 'id' must be a non-empty string, got {node!r}")
        if up is not None and (not isinstance(up, str) or not up):
            raise HierarchyPatchError(f"upsert row {i} ({node}): 'parent' must be a node id or null, got {up!r}")
        if up == node:
            raise HierarchyPatchError(f"upsert row {i}: {node!r} cannot be its own parent")
        row = list(row)
        if leaf_at is not None:
            row[leaf_at] = 1 if as_leaf(row[leaf_at]) else 0
        rows.append(row)
    ids: list[str] = []
    for i, node in enumerate(delete):
        if not isinstance(node, str) or not node:
            raise HierarchyPatchError(f"delete entry {i} must be a non-empty node id, got {node!r}")
        ids.append(node)
    return tuple(cols), rows, ids


def _utcnow() -> _dt.datetime:
    """The clock, one place (tests move it)."""
    return _dt.datetime.now(_dt.timezone.utc)


_SEQ_LOCK = threading.Lock()
_LAST_SEQ = ""


def _next_seq(now: _dt.datetime) -> str:
    """A key segment that sorts in store order: microsecond UTC instant + random tail, and never
    below the last one this process minted (two patches in one microsecond still keep order)."""
    global _LAST_SEQ
    with _SEQ_LOCK:
        stamp = now.strftime("%Y%m%dT%H%M%S%fZ")
        seq = f"{stamp}-{uuid.uuid4().hex[:8]}"
        if seq <= _LAST_SEQ:
            seq = f"{_LAST_SEQ.rsplit('-', 1)[0]}-{uuid.uuid4().hex[:8]}"
            if seq <= _LAST_SEQ:
                seq = f"{_LAST_SEQ}0"
        _LAST_SEQ = seq
        return seq


async def store_hierarchy_patch(storage, scope, *, provider: str, collection: str, doc: dict) -> dict:
    """Validate a staged ``hierarchy-patch.json`` and store it as the collection's next patch.

    Answers ``{key, upserted, deleted}``; ``key`` is None for a patch that changes nothing (nothing
    is stored -- an empty patch would only move every listing token). Raises
    :class:`HierarchyPatchError` for a document core refuses; nothing is written then.

    NO BASELINE, NO PATCH (apply-changes.md section 3): a collection with no published spine at
    all has nothing to overlay, so the patch is not stored and the answer carries ``refused: True``
    and a ``warning`` ("run a full export first") -- for that role only; the rest of the publish
    goes on.

    ``applies_over`` is recorded from ONE listing of the collection: the newest complete revision
    carrying a spine of the collection index and of every subject the patch names (upserted ids,
    their parents, deleted ids). That is what lets a reader tell a patch a later full publish
    superseded from one still in force (module docstring).
    """
    if not is_valid_segment(collection):
        raise HierarchyPatchError(f"invalid collection {collection!r}")
    if not isinstance(provider, str) or not provider:
        raise HierarchyPatchError("a hierarchy patch needs the provider that produced it")
    cols, rows, deletes = validate_hierarchy_patch(doc, collection=collection)
    if not rows and not deletes:
        return {"key": None, "upserted": 0, "deleted": 0}

    id_at, parent_at = cols.index("id"), cols.index("parent")
    touched = {collection, *deletes}
    for row in rows:
        touched.add(row[id_at])
        if row[parent_at] is not None:
            touched.add(row[parent_at])
    applies_over: dict[str, str] = {}
    baseline: bool | None = None  # unknown when the listing fails: never refuse on a guess
    try:
        listing = await storage.list_prefix(scope, f"{ASSET_PREFIX}/{collection}/")
        index = fold_listing(e.key for e in listing)
        baseline = False
        for entry in index.subjects(collection):
            spine = next((r for r in entry.revisions if r.has_manifest and HIERARCHY_FILENAME in r.files), None)
            if spine is None:
                continue
            baseline = True
            if entry.subject in touched:
                applies_over[entry.subject] = spine.revision
    except Exception as exc:  # noqa: BLE001 - `at` still orders the patch; the record is a refinement
        logger.warning("hierarchy patch: could not list %s to record the spines it applies over: %s", collection, exc)
    if baseline is False:
        warning = f"no baseline for {provider}/{collection}: no published hierarchy to patch; run a full export first"
        logger.warning("hierarchy patch refused: %s", warning)
        return {"key": None, "upserted": 0, "deleted": 0, "refused": True, "warning": warning}

    now = _utcnow()
    seq = _next_seq(now)
    key = f"{hierarchy_patch_prefix(collection)}{seq}.json"
    stored = {
        "schema": HIERARCHY_PATCH_SCHEMA,
        "collection": collection,
        "provider": provider,
        "seq": seq,
        "at": revision_from_instant(now),
        "stored_at": now.isoformat(),
        "applies_over": applies_over,
        "cols": list(cols),
        "upsert": rows,
        "delete": deletes,
    }
    for passthrough in ("since", "next_cursor"):
        if doc.get(passthrough) is not None:
            stored[passthrough] = doc[passthrough]
    await storage.put_bytes(scope, key, json.dumps(stored, separators=(",", ":")).encode("utf-8"))
    _forget_listing(collection)
    logger.info(
        "hierarchy patch %s stored: %d upserted, %d deleted (provider %s)", key, len(rows), len(deletes), provider
    )
    return {"key": key, "upserted": len(rows), "deleted": len(deletes)}


def parse_hierarchy_patch(raw: bytes | str, key: str) -> HierarchyPatch:
    """Read a STORED patch (what :func:`store_hierarchy_patch` wrote)."""
    try:
        doc = json.loads(raw)
    except (ValueError, TypeError) as exc:
        raise HierarchyPatchError(f"{key}: not valid JSON: {exc}") from exc
    collection = doc.get("collection") if isinstance(doc, dict) else None
    cols, rows, deletes = validate_hierarchy_patch(doc, collection=str(collection or ""))
    at = str(doc.get("at") or "")
    if not at:
        raise HierarchyPatchError(f"{key}: a stored patch carries the instant it was stored at ('at')")
    over = doc.get("applies_over") or {}
    return HierarchyPatch(
        key=key,
        seq=str(doc.get("seq") or key.rsplit("/", 1)[-1].removesuffix(".json")),
        at=at,
        provider=str(doc.get("provider") or ""),
        collection=str(collection),
        cols=cols,
        upsert=tuple(tuple(r) for r in rows),
        delete=tuple(deletes),
        applies_over={str(k): str(v) for k, v in over.items()} if isinstance(over, dict) else {},
    )


# -- reading -----------------------------------------------------------------------------------
#
# A patch is immutable at its key (the seq is in it), so a parsed one is cached by key and needs no
# invalidation. The LISTING of a collection's patches is not: a new patch can land at any time, from
# a worker in another process. The tree route asks per expanded row, so the listing is held for a
# few seconds (``ADA_ASSET_PATCH_LISTING_TTL_S``) -- a patch shows up within that, and a level
# answer costs no listing round trip in between. A patch stored by THIS process drops its
# collection's entry at once.

_LISTING_TTL_S = float(os.environ.get("ADA_ASSET_PATCH_LISTING_TTL_S", "5"))
_LISTINGS: dict[tuple[str, str], tuple[float, list[tuple[str, int]]]] = {}
#: What parsing a patch takes for each byte of its JSON, what the parsed one keeps, and what an
#: overlay made of it adds. Measured on rows of 44 to 1,000 bytes; the short ones cost most.
PATCH_COST = 11
PATCH_KEPT_COST = 6
OVERLAY_PATCH_COST = 14
#: What a patched view of a spine takes per row of the spine, beside the spine: the index of its ids
#: (12) and what is known of a row (1).
OVERLAY_ROW_BYTES = 13


def _scope_key(scope) -> str:
    try:
        return scope.prefix()
    except Exception:  # noqa: BLE001 - a bare test scope
        return repr(scope)


def _forget_listing(collection: str) -> None:
    for k in [k for k in _LISTINGS if k[1] == collection]:
        _LISTINGS.pop(k, None)


def clear_hierarchy_patch_caches() -> None:
    """Test hook: forget every cached listing and parsed patch."""
    _LISTINGS.clear()
    ASSET_BUDGET.forget(lambda key: key[0] == "patch")


async def list_hierarchy_patches(storage, scope, collection: str, *, cached: bool = True) -> list[tuple[str, int]]:
    """The collection's patches as ``(key, stored size)``, oldest first (one bounded listing, held
    briefly)."""
    ck = (_scope_key(scope), collection)
    now = time.monotonic()
    if cached:
        hit = _LISTINGS.get(ck)
        if hit is not None and hit[0] > now:
            return hit[1]
    try:
        entries = await storage.list_prefix(scope, hierarchy_patch_prefix(collection))
    except (FileNotFoundError, KeyError):
        entries = []
    sizes = {e.key: e.size for e in entries}
    listed = [(k, sizes[k]) for k in patch_keys_in(sizes, collection)]
    for old in [k for k, (until, _) in _LISTINGS.items() if until <= now]:
        del _LISTINGS[old]  # else one stays for every collection ever read
    _LISTINGS[ck] = (now + _LISTING_TTL_S, listed)
    return listed


async def list_hierarchy_patch_keys(storage, scope, collection: str, *, cached: bool = True) -> list[str]:
    """The keys of :func:`list_hierarchy_patches`."""
    return [key for key, _ in await list_hierarchy_patches(storage, scope, collection, cached=cached)]


async def read_hierarchy_patches(storage, scope, keys: Sequence[str], held: Reservation) -> list[HierarchyPatch]:
    """The patches at ``keys``, in the order given. One that is gone or unreadable is skipped with a
    log line: a broken patch must not cost the whole tree.

    ``held`` is the caller's reservation of the asset budget: :data:`PATCH_COST` times their size. A
    patch read is kept in the budget, and its bytes move from the reservation to it."""
    sk = _scope_key(scope)
    out: list[HierarchyPatch] = []
    for key in keys:
        kept = ("patch", sk, key)
        hit = held.budget.kept(kept)
        if hit is None:
            try:
                raw = await read_decoded(storage, scope, key, lambda n: held.need(n * PATCH_COST))
                hit = parse_hierarchy_patch(raw, key)
            except (FileNotFoundError, KeyError):
                continue
            except HierarchyPatchError as exc:
                logger.warning("hierarchy patch %s unreadable, ignored: %s", key, exc)
                continue
            held.hand_over(hit, len(raw) * PATCH_KEPT_COST)
            held.budget.keep(kept, hit)
        out.append(hit)
    return out


async def prune_superseded_hierarchy_patches(storage, scope, collection: str, *, dry_run: bool = False) -> list[str]:
    """Delete the patches a newer full publish made redundant; answers the keys (that would be)
    deleted.

    A patch is redundant once the collection INDEX has a complete spine revision newer than the
    patch's threshold for it -- a full export of the collection, which re-states every row the patch
    touched -- AND every other spine it recorded in ``applies_over`` has one too. Anything less
    (one site's spine republished) only supersedes it for that spine, which the readers already
    handle; the patch stays for the rest.
    """
    listing = await storage.list_prefix(scope, f"{ASSET_PREFIX}/{collection}/")
    keys = {e.key: e.size for e in listing}
    newest: dict[str, str] = {}
    for entry in fold_listing(keys).subjects(collection):
        spine = next((r for r in entry.revisions if r.has_manifest and HIERARCHY_FILENAME in r.files), None)
        if spine is not None:
            newest[entry.subject] = spine.revision
    patch_keys = patch_keys_in(keys, collection)

    async def superseded(held: Reservation) -> list[str]:
        out: list[str] = []
        for patch in await read_hierarchy_patches(storage, scope, patch_keys, held):
            subjects = {collection, *patch.applies_over}
            if all(s in newest and patch.superseded_for(s, newest[s]) for s in subjects):
                out.append(patch.key)
        return out

    cost = min(ASSET_BUDGET.largest, PATCH_COST * sum(keys[k] for k in patch_keys))
    redundant = await ASSET_BUDGET.run(cost, superseded, what=f"the hierarchy patches of {collection!r}")
    if not dry_run:
        for key in redundant:
            try:
                await storage.delete(scope, key)
            except Exception as exc:  # noqa: BLE001 - one key's failure is not the others'
                logger.warning("hierarchy patch prune: %s not deleted: %s", key, exc)
        _forget_listing(collection)
    return redundant


# -- the overlay -------------------------------------------------------------------------------

_UPSERT, _DELETE = "upsert", "delete"
_MISSING = object()


class HierarchyOverlay:
    """The FINAL state of the patches that apply over one spine (``subject@revision``), in order.

    Per id: the last upserted record and the index of the patch that last upserted it, and the index
    of the last delete. The later of the two decides the state, so "upsert, then delete" is a delete
    and "delete, then upsert" re-inserts. Records are by column name, so a patch carrying fewer
    columns than the spine (or more) is read against the spine's own ``cols`` by the reader.
    """

    __slots__ = ("records", "upsert_seq", "delete_seq", "providers")

    def __init__(self, patches: Iterable[HierarchyPatch], subject: str | None = None, revision: str | None = None):
        self.records: dict[str, dict] = {}
        self.upsert_seq: dict[str, int] = {}
        self.delete_seq: dict[str, int] = {}
        self.providers: dict[str, str] = {}
        i = 0
        for patch in patches:
            if subject is not None and revision is not None and patch.superseded_for(subject, revision):
                continue
            for rec in patch.records():
                node = str(rec["id"])
                self.records[node] = rec
                self.upsert_seq[node] = i
                self.providers[node] = patch.provider
            for node in patch.delete:
                self.delete_seq[node] = i
            i += 1

    def __bool__(self) -> bool:
        return bool(self.upsert_seq or self.delete_seq)

    def state(self, node: str) -> str | None:
        up, down = self.upsert_seq.get(node), self.delete_seq.get(node)
        if up is None and down is None:
            return None
        if down is None or (up is not None and up > down):
            return _UPSERT
        return _DELETE

    def deleted_ids(self) -> set[str]:
        return {n for n in self.delete_seq if self.state(n) == _DELETE}


class OverlaidSpine:
    """A spine (the tree route's ``_Spine``) seen through a :class:`HierarchyOverlay`.

    Answers what the bare spine answers -- one level (``level``) or the whole document
    (``row_texts``) -- with the overlay applied, as the JSON text of each row. Built once per
    (spine, newest patch) and kept by the route, so a level costs O(level) plus the ancestry walks of
    the rows it returns.

    THE RULES. A row's effective parent is its overlay record's ``parent`` when the overlay upserts
    it, else the spine's (a parentless row other than the subject's own top hangs under the subject,
    as in ``_Spine``). A row is HIDDEN when it, or any ancestor on its effective chain, is deleted --
    or when an ancestor was deleted by a patch LATER than the one that placed the row (an ancestor
    deleted and re-inserted does not bring back what hung under it before).

    Nodes are named by the hash of their id in here, as the spine's own index names them: a map of
    the ids themselves would take several times what the whole spine does. Used by several threads.
    """

    def __init__(self, spine, overlay: HierarchyOverlay, subject: str):
        self.spine = spine
        self.overlay = overlay
        self.subject = subject
        slice_ = spine.slice_
        self.cols = tuple(slice_.cols)
        self._id_at = slice_.column("id")
        self._provider_at = self.cols.index("provider") if "provider" in self.cols else None
        self._slice_provider = slice_.provider
        self._by_id = HashIndex(spine.ids)
        self._walked = bytearray(len(spine.ids))  # per row: 1 nothing above it was ever deleted, 2 something was
        self._top = hash(subject)
        self._deleted_at = {hash(n): seq for n, seq in overlay.delete_seq.items()}
        self._gone = {hash(n) for n in overlay.delete_seq if overlay.state(n) == _DELETE}
        self._known = {hash(n) for n in overlay.records}
        self._upserted: dict[int, str] = {}
        self._new_parent: dict[int, int | None] = {}
        self._new_children: dict[int, list[int]] = {}  # by their effective parent, in patch order
        for node in sorted(overlay.records, key=lambda n: overlay.upsert_seq[n]):
            if overlay.state(node) != _UPSERT:
                continue
            up = overlay.records[node].get("parent")
            self._upserted[hash(node)] = node
            self._new_children.setdefault(self._top if up is None else hash(str(up)), []).append(hash(node))
            if up is None:
                up = None if node == subject else subject
            self._new_parent[hash(node)] = None if up is None else hash(str(up))

    # -- one node ----------------------------------------------------------------------------------

    def _row_of(self, node: int, *, last: bool = False) -> int | None:
        """The spine's row of ``node``. Of a repeated id the first row counts, and the last one's parent."""
        found = None
        for found in self._by_id.find(node):
            if not last:
                break
        return found

    def _up(self, node: int):
        """The effective parent: None above the top, ``_MISSING`` for a node nothing holds."""
        if node in self._new_parent:
            return self._new_parent[node]
        row = self._row_of(node, last=True)
        return _MISSING if row is None else self.spine.parent_of(row)

    def _was_deleted(self, node) -> bool:
        """Whether ``node``, or anything above it, was ever deleted."""
        path: list[int] = []
        seen: set[int] = set()
        result = False
        while node is not None and node is not _MISSING and node not in seen:
            seen.add(node)
            if node in self._deleted_at:
                result = True
                break
            if node not in self._new_parent:
                row = self._row_of(node, last=True)
                if row is None:
                    break
                if self._walked[row]:
                    result = self._walked[row] == 2
                    break
                path.append(row)
            node = self._up(node)
        for row in path:
            self._walked[row] = 2 if result else 1
        return result

    def _hidden(self, node: int) -> bool:
        if node in self._gone:
            return True
        up = self._up(node)
        if node not in self._upserted:
            return self._was_deleted(up)
        placed_at = self.overlay.upsert_seq[self._upserted[node]]
        seen = {node}
        while up is not None and up is not _MISSING and up not in seen:
            if up in self._gone or self._deleted_at.get(up, -1) > placed_at:
                return True
            seen.add(up)
            up = self._up(up)
        return False

    def _below(self, parent: int) -> list[int]:
        """The effective children of ``parent`` in this spine, in spine order then patch order."""
        ids = self.spine.ids
        found: dict[int, None] = {}
        for row in self.spine.rows_below(parent):
            node = ids[row]
            if self._new_parent.get(node, parent) == parent:  # else it hangs under its new parent now
                found[node] = None
        found.update(dict.fromkeys(self._new_children.get(parent, ())))
        return [n for n in found if not self._hidden(n)]

    def _name(self, node: int) -> str:
        return self._upserted.get(node) or str(self.spine.slice_.rows[self._row_of(node)][self._id_at])

    def _text(self, node: int) -> bytes:
        """``node``'s row against the SPINE's columns: its overlay record when upserted (a column
        the patch does not carry reads null, ``provider`` the patch's provider), else the spine's."""
        name = self._upserted.get(node)
        if name is None:
            return self.spine.slice_.rows.text(self._row_of(node))
        rec = self.overlay.records[name]
        values = [rec.get(c) for c in self.cols]
        if self._provider_at is not None and not values[self._provider_at]:
            provider = self.overlay.providers.get(name)
            if provider and provider != self._slice_provider:
                values[self._provider_at] = provider
        return json.dumps(values, separators=(",", ":")).encode("utf-8")

    # -- what the routes ask -----------------------------------------------------------------------

    def level(self, parent: str) -> Iterator[tuple[bytes, int]]:
        """The rows below ``parent``, each with its own number of children."""
        node = hash(parent)
        for child in [] if self._hidden(node) else self._below(node):
            yield self._text(child), len(self._below(child))

    def row_texts(self) -> Iterator[bytes]:
        """The whole document with the overlay applied: spine rows in their order (an upserted one
        in place, carrying its new parent), minus the hidden ones and the ones moved to a parent
        this document does not hold; then the inserted rows (and rows moved in) whose parent this
        document holds, in patch order."""
        ids, rows = self.spine.ids, self.spine.slice_.rows
        kept = bytearray(len(ids))
        for row, node in enumerate(ids):
            if self._row_of(node) != row or self._hidden(node):
                continue
            up = self._new_parent.get(node)
            if up is not None and up != self._top and up not in self._known and self._row_of(up) is None:
                continue  # moved under a parent another document holds
            kept[row] = 1
            yield self._text(node) if node in self._upserted else rows.text(row)
        added: set[int] = set()
        frontier = array("q", [self._top])
        frontier.extend(node for row, node in enumerate(ids) if kept[row] and node in self._new_children)
        while frontier:
            following = array("q")
            for parent in frontier:
                for node in self._new_children.get(parent, ()):
                    row = self._row_of(node)
                    if node in added or (row is not None and kept[row]) or self._hidden(node):
                        continue
                    added.add(node)
                    following.append(node)
                    yield self._text(node)
            frontier = following

    def descendants(self, node: str) -> dict[str, str]:
        """Every effective descendant of ``node`` in this spine, breadth first, with its parent."""
        return _breadth_first(node, self._below, self._name)


def base_descendants(spine, node: str) -> dict[str, str]:
    """Every descendant of ``node`` in the bare spine (no overlay), breadth first, with its parent."""
    rows, ids, id_at = spine.slice_.rows, spine.ids, spine.slice_.column("id")
    first: dict[int, int] = {}

    def below(parent: int) -> list[int]:
        found = list(spine.rows_below(parent))
        for row in found:
            first.setdefault(ids[row], row)
        return [ids[row] for row in found]

    return _breadth_first(node, below, lambda n: str(rows[first.pop(n)][id_at]))


def _breadth_first(node: str, below, name) -> dict[str, str]:
    out: dict[str, str] = {}
    seen = {hash(node)}
    frontier = [node]
    while frontier:
        following: list[str] = []
        for parent in frontier:
            for child in below(hash(parent)):
                if child not in seen:
                    seen.add(child)
                    child_name = name(child)
                    out[child_name] = parent
                    following.append(child_name)
        frontier = following
    return out
