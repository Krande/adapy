"""The OVERVIEW of a published collection, made from its stored files and stored beside them:

* the geometry roll-up (``ada.assets.rollup`` has its rules): which rows hold geometry;
* the verdict of the source list, ``{"listed", "by"}``: whether the collection is a source at all.

Both lie under ``_derived/assets/_geometry/<collection>/<token>...``, where the token hashes the
collection's listing (keys, sizes, times): whatever is published, patched or removed moves it, so a
stored overview is never out of date, only missing.

:class:`CollectionOverview` is the one implementation. The API server uses it for what is missing when
it is asked for, a worker (or a server without a queue) as soon as the files of a publish are written.
It needs a storage and a memory budget, nothing of the server's.

:class:`OverviewMaker` is what a process that publishes makes them with: at most one per collection
and :data:`OverviewMaker.GAP_S`, since each reads all the trees of its collection. What is asked for
sooner is put off and made once, for all who asked.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Awaitable, Callable, Iterable

from ada.assets.build import DERIVED_ASSET_PREFIX
from ada.assets.index import fold_listing
from ada.assets.keys import ASSET_PREFIX, asset_key, is_valid_segment
from ada.assets.manifest import (
    HIERARCHY_FILENAME,
    MANIFEST_FILENAME,
    ManifestError,
    parse_manifest,
)
from ada.assets.projection import (
    HierarchyError,
    HierarchyMemory,
    HierarchyReader,
    head_has_rows,
)
from ada.assets.rollup import (
    ROLLUP_SCHEMA,
    TreeDocument,
    TreePlacement,
    listing_token,
    plan_rollup,
    rollup_body,
    rollup_delivery,
)
from ada.config import logger

from . import hierarchy_patches as hp
from .load_budget import (
    MemoryBudget,
    ProcessGate,
    Reservation,
    TooLarge,
    Underestimated,
    in_thread,
)

if TYPE_CHECKING:
    from .scope import Scope

__all__ = [
    "ROLLUP_PREFIX",
    "CollectionOverview",
    "MadeOverview",
    "OverviewMaker",
    "collections_of_keys",
    "feed",
    "load_cost",
    "most_kept",
    "overview_token",
    "raw_size",
]

#: Where overviews are stored. ``_geometry`` cannot collide with a provider id: a segment never starts
#: with ``_``, the same reservation ``_publish`` relies on.
ROLLUP_PREFIX = f"{DERIVED_ASSET_PREFIX}/_geometry"
#: Bumped when the roll-up's RULES change, so an answer stored under the old ones is not served.
#: 2: hierarchy patches overlay the tree (their keys are in the listing, so they move the token).
#: 3: each section lists its topmost subjects (``top``).
_ROLLUP_VERSION = "3"
VERDICT_SCHEMA = "ada.assets/source-verdict@1"

# -- what reading takes -------------------------------------------------------------------------
#
# Measured (CPython 3.14, rows and nodes of 30 to 1,500 bytes); each estimate is also CHECKED while
# the work goes on, and work that turns out larger starts again with as much as one piece of work may
# take (``load_budget.MemoryBudget.run``).

#: Reading a document: its text, 36 bytes of index a row, and the copy made as the text grows.
LOAD_COST = 2.5
#: Beside that, a reader's window on the document and the piece that came from the store.
READ_WINDOW = 16 * 1024 * 1024
#: What a roll-up keeps of a document, per byte of it, and per row.
EDGES_COST = 5
_EDGE_BYTES = 240
#: A hierarchy is stored gzipped, about a tenth to a twentieth of its size.
ASSUMED_GZIP_RATIO = 16
#: Stored documents up to this size are estimated, not looked at.
PROBE_ABOVE_BYTES = 64 * 1024

#: Hierarchy documents one roll-up reads at once, as long as together they fit what it reserved for
#: reading.
_SPINE_CONCURRENCY = 4
_MANIFEST_READ_CONCURRENCY = 16
#: Manifests looked at before asking whether one of them already says "geometry".
_MANIFEST_BATCH = 32
_HIERARCHY_HEAD_BYTES = 16 * 1024


def load_cost(raw: int) -> int:
    return int(LOAD_COST * raw) + min(READ_WINDOW, 6 * raw + 64 * 1024)


def most_kept(reserved: int) -> int:
    """What a reader may keep of a document read within ``reserved`` bytes."""
    return reserved - min(READ_WINDOW, reserved // 2)


def rollup_base(listed: int) -> int:
    """What a roll-up takes beside the tree: the folded listing, the manifests' answers, its own."""
    return 256 * 1024 + 2048 * listed


async def raw_size(storage, scope: Scope, key: str, stored: int, largest: int) -> int:
    """The decoded size of the document stored at ``key`` in ``stored`` bytes. A gzip member ends
    with it, so two tiny reads tell; a small document is estimated without them. ``largest``: the
    most one piece of work may take, which a mere guess never exceeds."""
    guess = stored * ASSUMED_GZIP_RATIO
    if stored <= PROBE_ABOVE_BYTES:
        return guess
    try:
        head, tail = await asyncio.gather(
            storage.get_range(scope, key, 0, 2), storage.get_range(scope, key, stored - 4, 4)
        )
    except Exception:  # noqa: BLE001 - an estimate is enough; the read itself reports what is wrong
        return stored if guess > largest else guess  # a guess must not refuse it
    return max(stored, int.from_bytes(tail, "little")) if head == b"\x1f\x8b" else stored


async def feed(storage, scope: Scope, key: str, reader) -> None:
    """All of the object at ``key`` through ``reader``, off the event loop."""
    async for chunk in storage.iter_raw(scope, key):
        await in_thread(reader.feed, chunk)
    await in_thread(reader.finish)


def overview_token(entries) -> str:
    return listing_token(entries, salt=f"{ROLLUP_SCHEMA}|{_ROLLUP_VERSION}")


def rollup_is_listed(data: bytes) -> bool:
    """Whether the roll-up ``data`` shows geometry anywhere, or read a hierarchy row: what makes its
    collection a source. From the text: a quote inside a string is escaped, so none can look so."""
    return re.search(rb'"(?:here|below)":\["|"rows":[1-9]', data) is not None


def collections_of_keys(keys: Iterable[str]) -> set[str]:
    """The collections whose files ``keys`` name (``assets/<collection>/...``; staging is none)."""
    parts = (k.lstrip("/").split("/", 2) for k in keys)
    return {p[1] for p in parts if len(p) == 3 and p[0] == ASSET_PREFIX and is_valid_segment(p[1])}


def _slice_edges(slice_):
    """``(id, parent)`` of every row, equal names being one string within the document."""
    id_at, parent_at = slice_.column("id"), slice_.column("parent")
    once: dict[str, str] = {}
    for row in slice_.rows:
        node, up = str(row[id_at]), row[parent_at]
        yield once.setdefault(node, node), None if up is None else once.setdefault(str(up), str(up))


@dataclass
class MadeOverview:
    token: str
    #: The roll-up as JSON.
    data: bytes
    #: ``{"listed", "by"}``, or None when it could not be told.
    verdict: dict | None


class CollectionOverview:
    """The overview of ``collection`` in ``scope`` (the scope that HOLDS its files), read within
    ``budget``."""

    def __init__(self, storage, scope: Scope, collection: str, budget: MemoryBudget) -> None:
        self.storage, self.scope, self.collection, self.budget = storage, scope, collection, budget
        self.prefix = f"{ROLLUP_PREFIX}/{collection}/"
        self.what = f"the geometry overview of {collection!r}"

    def rollup_key(self, token: str) -> str:
        return f"{self.prefix}{token}.json"

    def verdict_key(self, token: str) -> str:
        return f"{self.prefix}{token}.listed.json"

    async def listing(self) -> list:
        return await self.storage.list_prefix(self.scope, f"{ASSET_PREFIX}/{self.collection}/")

    # -- what is stored ---------------------------------------------------------------------------

    async def store(self, made: MadeOverview) -> bool:
        """Keep ``made``, if it still is the overview of the collection as it is listed NOW: one that
        took long must not put an old answer back. False when it is not."""
        token = overview_token(await self.listing())
        if fits := token == made.token:
            if made.verdict is not None:
                doc = {"schema": VERDICT_SCHEMA, "index_token": token, **made.verdict}
                data = json.dumps(doc, separators=(",", ":")).encode("utf-8")
                await self.storage.put_bytes(self.scope, self.verdict_key(token), data)
            await self.storage.put_bytes(self.scope, self.rollup_key(token), made.data, content_encoding="gzip")
        await self.drop_outdated()
        return fits

    async def drop_outdated(self) -> None:
        """Delete the stored overviews of listings that are no more; all of them once the collection
        is gone. The stored ones are listed FIRST: one stored after that is not looked at, and what
        the collection is listed as after that is what the others must fit."""
        stored = await self.storage.list_prefix(self.scope, self.prefix)
        if not stored:
            return
        entries = await self.listing()
        token = overview_token(entries) if entries else None
        for old in stored:
            if old.key[len(self.prefix) :].partition(".")[0] != token:
                try:
                    await self.storage.delete(self.scope, old.key)
                except FileNotFoundError:
                    pass  # another one was here

    async def stored_verdict(self, token: str) -> dict | None:
        try:
            doc = json.loads(await self.storage.get_bytes(self.scope, self.verdict_key(token)))
            if doc["schema"] == VERDICT_SCHEMA and doc["index_token"] == token and isinstance(doc["listed"], bool):
                return {"listed": doc["listed"], "by": str(doc["by"])}
        except (FileNotFoundError, KeyError):
            pass
        except Exception as exc:  # noqa: BLE001 - an unreadable one is told anew, never served
            logger.warning("the stored source verdict of %r is unreadable: %s", self.collection, exc)
        return None

    # -- the verdict ------------------------------------------------------------------------------

    async def verdict(
        self,
        sizes: dict[str, int],
        *,
        loadable: Callable[[], Awaitable[bool]] | None = None,
        deletes: Callable[[], Awaitable[bool]] | None = None,
        listed: Callable[[], Awaitable[bool]],
        held: Reservation | None = None,
    ) -> dict:
        """``{"listed", "by"}`` of the collection listed as ``sizes``, asking no more than it takes:
        whether a tree of its own holds a row, whether any subject is ``loadable``, whether a patch
        ``deletes``, and, only then, whether the roll-up is ``listed``."""
        subjects = fold_listing(sizes).subjects(self.collection)
        for doc in reversed(plan_rollup(self.collection, subjects, {}).index_documents):  # newest first
            key = asset_key(self.collection, doc.subject, doc.revision, HIERARCHY_FILENAME)
            if await self._has_rows(key, sizes[key], held):
                return {"listed": True, "by": "tree"}
        if not await (loadable() if loadable else self._any_loadable(subjects)):
            return {"listed": False, "by": "none"}
        if not await (deletes() if deletes else self._any_deletes(sizes)):
            return {"listed": True, "by": "geometry"}
        return {"listed": await listed(), "by": "rollup"}

    async def _any_deletes(self, sizes: dict[str, int]) -> bool:
        keys = hp.patch_keys_in(sizes, self.collection)
        if not keys:
            return False

        async def read(held: Reservation) -> bool:
            return any(p.delete for p in await hp.read_hierarchy_patches(self.storage, self.scope, keys, held))

        cost = min(self.budget.largest, hp.PATCH_COST * sum(sizes[k] for k in keys))
        return await self.budget.run(cost, read, what=f"the patches of {self.collection!r}")

    async def _any_loadable(self, subjects) -> bool:
        """Whether any subject resolves to loadable geometry: ``plan_rollup``'s rule, a batch of
        subjects at a time, so one that says yes ends the reading."""
        batch: list = []
        revisions = 0
        for i, entry in enumerate(subjects):
            batch.append(entry)
            revisions += sum(r.has_manifest for r in entry.revisions)
            if revisions < _MANIFEST_BATCH and i + 1 < len(subjects):
                continue
            if plan_rollup(self.collection, batch, await self._deliveries(batch)).any_here:
                return True
            batch, revisions = [], 0
        return False

    async def _has_rows(self, key: str, size: int, held: Reservation | None) -> bool:
        """Whether the hierarchy document at ``key`` holds a row: from its first KB, or by reading
        through it, a piece at a time, when they do not say. One that is missing or unreadable holds
        none, as for the roll-up."""
        kept = self.budget.kept(("spine", self.scope.prefix(), key))
        if kept is not None:
            return bool(kept.slice_.rows)
        try:
            head = await self.storage.get_range(self.scope, key, 0, min(size, _HIERARCHY_HEAD_BYTES))
            said = head_has_rows(head)
        except (FileNotFoundError, KeyError):
            return False
        except Exception as exc:  # noqa: BLE001 - a store that cannot serve a range: read it whole
            logger.info("assets: no range read of %s (%s); reading it whole", key, exc)
            said = None
        if said is not None:
            return said
        if held is not None:  # never waiting for room while holding some
            return await self._reads_a_row(key)
        async with self.budget.reserve(min(self.budget.largest, READ_WINDOW)):
            return await self._reads_a_row(key)

    async def _reads_a_row(self, key: str) -> bool:
        reader = HierarchyReader(keep=False)
        try:
            await feed(self.storage, self.scope, key, reader)
            return reader.count > 0
        except (FileNotFoundError, KeyError):
            return False
        except HierarchyError as exc:
            logger.warning("assets: %s unreadable: %s", key, exc)
            return False
        finally:
            reader.close()

    # -- the roll-up ------------------------------------------------------------------------------

    async def _raw_size(self, key: str, stored: int) -> int:
        return await raw_size(self.storage, self.scope, key, stored, self.budget.largest)

    async def _hierarchy_sizes(self, docs: list[tuple[str, int]]) -> tuple[int, int]:
        """``(largest, all together)``: the raw sizes of the hierarchy documents ``(key, stored
        size)``. The largest few are looked up, the rest estimated."""
        docs = sorted(docs, key=lambda d: -d[1])
        sizes = list(await asyncio.gather(*(self._raw_size(*d) for d in docs[:4])))
        sizes += [size * ASSUMED_GZIP_RATIO for _, size in docs[4:]]
        return max(sizes, default=0), sum(sizes)

    async def cost(self, docs: list[tuple[str, int]], patches: int, listed: int) -> int:
        """What :meth:`make` should reserve, for the hierarchy documents ``(key, stored size)``,
        ``patches`` bytes of patches and ``listed`` keys."""
        largest, together = await self._hierarchy_sizes(docs)
        cost = load_cost(largest) + EDGES_COST * together + rollup_base(listed)
        cost += (hp.PATCH_COST + hp.OVERLAY_PATCH_COST) * patches
        return min(cost, self.budget.largest)

    async def _deliveries(self, subjects) -> dict:
        """``(subject, revision) -> (provider, delivery)`` of every complete revision of ``subjects``,
        as ``plan_rollup`` takes it."""
        gate = asyncio.Semaphore(_MANIFEST_READ_CONCURRENCY)

        async def manifest(subject: str, revision: str):
            key = asset_key(self.collection, subject, revision, MANIFEST_FILENAME)
            async with gate:
                try:
                    raw = await self.storage.get_bytes(self.scope, key)
                except (FileNotFoundError, KeyError):
                    return None
            try:
                m = parse_manifest(raw)
            except ManifestError:
                return None  # not content, as in the browser: a mark has to be a fact
            return (m.provider, rollup_delivery(m))

        wanted = [(s.subject, r.revision) for s in subjects for r in s.revisions if r.has_manifest]
        return dict(zip(wanted, await asyncio.gather(*(manifest(s, r) for s, r in wanted))))

    async def make(self, held: Reservation) -> MadeOverview:
        """The overview of the collection as it is listed now, within ``held``. Not stored."""
        placement = TreePlacement(self.collection)
        try:
            return await self._merge_and_encode(held, placement)
        finally:
            # The traceback of an error would keep the tree after its room was given back.
            placement.__dict__.clear()

    async def _merge_and_encode(self, held: Reservation, placement: TreePlacement) -> MadeOverview:
        """What takes the room: the listing and the manifests' answers, the patches, the tree merged so
        far, and the documents being read."""
        storage, scope, collection = self.storage, self.scope, self.collection
        started = time.perf_counter()
        alone = held.cost >= self.budget.largest
        entries = await self.listing()
        token = overview_token(entries)
        sizes = {e.key: e.size for e in entries}
        del entries
        subjects = fold_listing(sizes).subjects(collection)
        plan = plan_rollup(collection, subjects, await self._deliveries(subjects))
        # The collection's hierarchy patches, from the listing already in hand: the same overlay the
        # tree route serves, and their keys are part of the token, so a new patch re-computes this.
        patch_keys = hp.patch_keys_in(sizes, collection)
        patches = await hp.read_hierarchy_patches(storage, scope, patch_keys, held)
        placement.apply_patches(patches)
        any_deletes = any(p.delete for p in patches)
        del patches
        base = rollup_base(len(sizes)) + hp.OVERLAY_PATCH_COST * sum(sizes[k] for k in patch_keys)

        documents = [*plan.index_documents, *plan.spines.values()]
        keys = {doc: asset_key(collection, doc.subject, doc.revision, HIERARCHY_FILENAME) for doc in documents}
        # With all one may take (`alone`: a first try was too little, or it is that large), estimates
        # count for nothing any more: one document at a time, with all there is.
        largest, together = await self._hierarchy_sizes([(k, sizes[k]) for k in keys.values()])
        room = held.cost - base - (0 if alone else int(EDGES_COST * together))
        reading = MemoryBudget(max(room, min(load_cost(largest), held.cost)))
        tree_gate = asyncio.Semaphore(_SPINE_CONCURRENCY)
        targets = [s for s in plan.any_here if s != collection]

        def merged() -> int:
            return base + _EDGE_BYTES * len(placement.parent)

        def done() -> bool:
            return all(placement.placed(s) or placement.removed(s) for s in targets)

        async def read(doc: TreeDocument, *, skip_when_done: bool = False) -> None:
            async with tree_gate:
                if skip_when_done and done():
                    return  # an earlier spine of this wave placed the last one
                raw = await self._raw_size(keys[doc], sizes[keys[doc]])
                if raw > self.budget.largest and sizes[keys[doc]] > PROBE_ABOVE_BYTES:
                    raise TooLarge(raw, self.budget.largest, keys[doc])  # not read up to there to find out
                cost = load_cost(raw)
                async with reading.reserve(reading.total if alone else min(cost, reading.total)) as part:
                    most = max(0, held.cost - merged()) if alone else part.cost
                    reader = HierarchyReader(max_held=most_kept(most))
                    try:
                        await feed(storage, scope, keys[doc], reader)
                        # Off the event loop: a whole-site spine takes a while.
                        async with merging:
                            await in_thread(merge, doc, reader)
                    except (FileNotFoundError, KeyError):
                        return
                    except HierarchyError as exc:
                        logger.warning("geometry roll-up: %s unreadable: %s", keys[doc], exc)
                        return
                    except HierarchyMemory as exc:
                        raise Underestimated(merged() + 2 * exc.args[0]) from None
                    finally:
                        reader.close()

        merging = asyncio.Lock()  # one tree, filled by one document at a time

        def merge(doc: TreeDocument, reader: HierarchyReader) -> None:
            def edges():
                for i, edge in enumerate(_slice_edges(reader.slice_)):
                    if i % 4096 == 0:
                        held.need(merged() + (reader.held_bytes if alone else reading.in_use))
                    yield edge

            placement.add(doc, edges())

        async def read_all(documents, **how) -> None:
            # Every one ends before the first failure is raised: what they hold is `held`'s.
            for result in await asyncio.gather(*(read(d, **how) for d in documents), return_exceptions=True):
                if isinstance(result, BaseException):
                    raise result

        await read_all(plan.index_documents)
        # Spines in WAVES, each one the spines whose subject the tree now reaches -- exactly what the
        # browser could open -- and only while some subject with geometry is still not placed: once
        # every one is, its ancestry is complete and the rest of the spines cannot change the answer.
        while not done():
            wave = placement.spines_to_read(plan)
            if not wave:
                break
            # A spine that cannot be read is never placed: asked for once, not for ever.
            await read_all(wave, skip_when_done=True)
            placement.read.update(d.subject for d in wave)

        def encode() -> bytes:
            body = rollup_body(plan, placement, index_token=token)
            body["stats"]["computed_ms"] = round((time.perf_counter() - started) * 1000, 1)
            return json.dumps(body, separators=(",", ":")).encode("utf-8")

        data = await in_thread(encode)
        try:
            verdict = await self.verdict(
                sizes,
                loadable=lambda: _known(bool(plan.any_here)),
                deletes=lambda: _known(any_deletes),
                listed=lambda: _known(rollup_is_listed(data)),
                held=held,
            )
        except Exception as exc:  # noqa: BLE001 - the roll-up stands without it
            logger.warning("could not tell whether %r is a source: %s", collection, exc)
            verdict = None
        return MadeOverview(token, data, verdict)


async def _known(value: Any) -> Any:
    return value


def _age_s(entries) -> float:
    """Seconds since the newest of ``entries`` was written; infinite when none says."""
    newest = float("inf")
    for e in entries:
        try:
            at = datetime.fromisoformat(e.last_modified.replace("Z", "+00:00"))
            newest = min(newest, max(0.0, (datetime.now(timezone.utc) - at).total_seconds()))
        except (AttributeError, TypeError, ValueError):
            continue
    return newest


class OverviewMaker:
    """Makes the overviews of what this process writes. ``budget()`` is the memory one may use.

    Nothing here raises: a publish that is written stays published, whatever becomes of its overview
    (the server makes what is missing when it is asked for)."""

    #: One collection's trees are read at most once in this time, by all processes together as far as
    #: the stored overview tells, and by this one also when making it failed.
    GAP_S = 60.0
    #: What was put off is made when the process has nothing else to do, or this long after.
    OVERDUE_S = 300.0

    def __init__(self, storage, budget: Callable[[], MemoryBudget], *, by_itself: bool = False) -> None:
        """``by_itself``: what is put off is made when its time has come, by a task on the running
        loop. Otherwise the owner calls :meth:`make_due`."""
        self.storage = storage
        self._budget = budget
        self._by_itself = by_itself
        self._timer: asyncio.Task | None = None
        self._one = ProcessGate(1)
        self._tried: OrderedDict[tuple, float] = OrderedDict()
        self._later: dict[tuple, float] = {}

    @property
    def waiting(self) -> int:
        return len(self._later)

    async def written(self, scope: Scope, collection: str) -> dict:
        """Files of ``collection`` were written or removed, all of them by now. ``{"status": ...}``:
        ``made``, ``stored`` (it was there), ``later``, ``gone`` (no such collection any more: nor is
        its overview), ``overtaken`` (written again meanwhile, by someone who asks as well), or
        ``failed`` with a ``warning``."""
        t0 = time.perf_counter()
        try:
            async with self._one.slot():
                outcome = await self._written(scope, collection)
        except Exception as exc:  # noqa: BLE001 - see the class
            why = str(getattr(exc, "detail", None) or exc or type(exc).__name__)
            logger.warning("the overview of %r was not made: %s", collection, why)
            outcome = {"status": "failed", "warning": f"the overview of {collection!r} was not made: {why}"}
        outcome["ms"] = round((time.perf_counter() - t0) * 1000)
        return outcome

    async def _written(self, scope: Scope, collection: str) -> dict:
        overview = CollectionOverview(self.storage, scope, collection, self._budget())
        key = (scope, collection)
        entries = await overview.listing()  # after the last write: this is what it is made for
        if not entries:
            self._later.pop(key, None)
            await overview.drop_outdated()
            return {"status": "gone"}
        token = overview_token(entries)
        stored = await self.storage.list_prefix(scope, overview.prefix)
        if {overview.rollup_key(token), overview.verdict_key(token)} <= {e.key for e in stored}:
            self._later.pop(key, None)
            return {"status": "stored"}
        wait = self.GAP_S - min(_age_s(stored), time.monotonic() - self._tried.get(key, float("-inf")))
        if wait > 0:
            self._put_off(key, wait)
            return {"status": "later"}

        self._later.pop(key, None)
        docs = [(e.key, e.size) for e in entries if e.key.endswith(f"/{HIERARCHY_FILENAME}")]
        cost = await overview.cost(docs, sum(e.size for e in entries if hp.is_patch_key(e.key)), len(entries))
        del entries, stored

        async def make_and_store(held: Reservation) -> bool:
            return await overview.store(await overview.make(held))

        try:
            fits = await overview.budget.run(cost, make_and_store, what=overview.what)
        finally:
            self._tried[key] = time.monotonic()
            self._tried.move_to_end(key)
            while len(self._tried) > 4096:
                self._tried.popitem(last=False)
        return {"status": "made" if fits else "overtaken"}

    # -- what was put off -------------------------------------------------------------------------

    def _put_off(self, key: tuple, wait: float) -> None:
        self._later.setdefault(key, time.monotonic() + wait)
        if self._by_itself and (self._timer is None or self._timer.done()):
            self._timer = asyncio.ensure_future(self._make_later())

    def due(self, *, idle: bool = True) -> bool:
        """Whether something put off may be made now. Not ``idle``: only what waited too long."""
        now = time.monotonic() - (0 if idle else self.OVERDUE_S)
        return any(at <= now for at in self._later.values())

    async def make_due(self) -> None:
        """Make the one that has waited longest, if its time has come."""
        key = min(self._later, key=self._later.__getitem__, default=None)
        if key is None or self._later[key] > time.monotonic():
            return
        del self._later[key]
        outcome = await self.written(*key)
        logger.info("the overview of %r: %s, %d ms", key[1], outcome["status"], outcome["ms"])

    async def _make_later(self) -> None:
        while self._later:
            await asyncio.sleep(max(0.01, min(self._later.values()) - time.monotonic()))
            await self.make_due()
