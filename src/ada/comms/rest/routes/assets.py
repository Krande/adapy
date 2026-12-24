"""Asset browser routes: ``/api/scopes/{scope}/assets/...``.

The browser asks four questions here, and none of them requires it to list a scope. That is the
whole reason the index fold lives on the server: a scope holds tens of thousands of derived blobs,
and "which revisions exist" is a few hundred bytes of answer.

Why these routes drive the pure helpers rather than instantiating the built-in provider: core's
storage is async and the provider protocol is sync (a third-party provider may be a live
catalogue client). Rather than split the protocol into sync and async halves, the built-in
``published`` path is assembled here from the same pure functions the provider uses --
``fold_listing`` / ``parse_hierarchy`` / ``parse_manifest`` -- so there is one implementation of
the resolution rules and no event-loop blocking. A registered third-party provider is driven
through ``asyncio.to_thread`` for the same reason.

``_derived/`` is not reachable from here. A build output is keyed by fingerprint and served by the
blob route; exposing it as an asset would make a derived thing look restorable.
"""

from __future__ import annotations

import asyncio
import dataclasses
import functools
import gzip
import json
import os
import re
import sys
import time
import uuid
import zlib
from collections import OrderedDict

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ada.assets.attributes import (
    ATTRIBUTES_ROLE,
    AttributesDocument,
    AttributesError,
    NodeAttributes,
    parse_attributes,
)
from ada.assets.build import (
    DERIVED_ASSET_PREFIX,
    BuildError,
    build_fingerprint,
    derived_asset_key,
    derived_asset_prefix,
)
from ada.assets.build_upload import check_uploaded_build, parse_build_upload
from ada.assets.compact import HashIndex
from ada.assets.index import fold_listing
from ada.assets.keys import (
    ASSET_PREFIX,
    STAGING_SEGMENT,
    AssetKeyError,
    asset_key,
    is_valid_segment,
)
from ada.assets.manifest import (
    HIERARCHY_FILENAME,
    MANIFEST_FILENAME,
    ManifestError,
    manifest_summary,
    parse_manifest,
)
from ada.assets.parts import MAX_PARTS, parts_fingerprint, parts_node
from ada.assets.projection import (
    HierarchyError,
    HierarchyMemory,
    HierarchyReader,
    head_has_rows,
)
from ada.assets.provider import BuildDelivery, MeshDelivery
from ada.assets.provider_labels import (
    PROVIDER_LABELS_SETTING,
    declared_provider_labels,
    parse_provider_aliases,
    resolve_provider_labels,
)
from ada.assets.publish import staged_prefix
from ada.assets.registry import (
    PROVIDER_LOAD_FAILED,
    AssetProviderError,
    asset_provider,
    asset_providers,
    registered_provider_ids,
    registered_provider_labels,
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
from ada.assets.unpublish import plan_unpublish
from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from .. import execution_policy
from .. import hierarchy_patches as hp
from ..auth import User
from ..job_transport import JobRequest
from ..load_budget import (
    ASSET_BUDGET,
    MemoryBudget,
    Overloaded,
    ProcessGate,
    Reservation,
    SharedWork,
    TooLarge,
    Underestimated,
    Work,
    in_thread,
    read_decoded,
    while_connected,
)
from ..scope import Scope
from .deps import RestContext, rest_context, scope_from_path
from .plugins import online_plugin_specs
from .provider_store import (
    PROVIDER_STORE,
    PROVIDER_STORE_WIRE,
    granted_store_collections,
    is_store_provider,
    resolve_collection,
    resolve_dataset,
    wire_of,
)

router = APIRouter()

PUBLISHED_PROVIDER_ID = "published"


# -- reads through grants ---------------------------------------------------------------------
#
# Provider data lives once, in the provider store, and a scope an admin granted a dataset reads it
# THROUGH ITS OWN ROUTES: the URL names the reader's scope, and the route resolves where the bytes
# are (``provider_store``; docs/design/provider-scope-grants.md section 4). Until the store holds a
# dataset the scope keeps reading its own copy, so with an empty store nothing here changes. Every
# cache below is keyed by the RESOLVED scope's prefix, so a store answer is shared by every granted
# scope and never mixed with a scope's legacy copy. An admin browsing ``providers`` directly reads
# it as any other scope (the resolvers short-circuit on it).


def _db_pool(request: Request | None):
    return getattr(request.app.state, "db_pool", None) if request is not None else None


async def _read_scope(ctx: RestContext, pool, scope_obj: Scope, provider: str | None, collection: str | None) -> Scope:
    """Where ``scope_obj`` reads (``provider``, ``collection``)'s published geometry: per provider
    for a named one, per COLLECTION for ``published`` (any provider) or none -- that read takes the
    newest revision of whichever provider wrote it, so it follows the collection as a whole."""
    if not collection or pool is None:
        return scope_obj
    try:
        if not provider or provider == PUBLISHED_PROVIDER_ID:
            return await resolve_collection(ctx, pool, scope_obj, collection, "geometry")
        return await resolve_dataset(ctx, pool, scope_obj, provider, collection, "geometry")
    except Exception as exc:  # noqa: BLE001 - an unanswerable grant reads the scope's own copy, never more
        logger.warning(
            "assets: could not resolve the provider grants of %s for %s: %s", scope_obj.prefix(), collection, exc
        )
        return scope_obj


#: Bodies above this are gzipped for a client that accepts it. A hierarchy slice is row after row of
#: near-identical JSON and compresses about tenfold; a small one is not worth the round of work.
_GZIP_MIN_BYTES = 32 * 1024


class _Charged:
    """Anything kept or passed on that the asset budget counts, for as long as it is referenced."""

    __slots__ = ("value", "until", "__weakref__")

    def __init__(self, value, until: float = 0.0) -> None:
        self.value, self.until = value, until


class _Body:
    """An encoded JSON answer. ``encoded``: it is gzipped. ``listed``: see :func:`_rollup_is_listed`."""

    __slots__ = ("data", "encoded", "listed", "__weakref__")

    def __init__(self, data: bytes, encoded: bool, listed: bool = False) -> None:
        self.data, self.encoded, self.listed = data, encoded, listed


class _BodyResponse(Response):
    """Sends a :class:`_Body` in pieces, each once the client took the last ones: in one piece, the
    server's own copy of it would be in memory beside it, and not counted."""

    PIECE = 256 * 1024

    def __init__(self, body: _Body) -> None:
        self.held = body
        headers = {"Content-Encoding": "gzip", "Vary": "Accept-Encoding"} if body.encoded else {}
        super().__init__(content=body.data, media_type="application/json", headers=headers)

    async def __call__(self, scope, receive, send) -> None:
        await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
        view = memoryview(self.body)
        for at in range(0, len(view), self.PIECE):
            await send({"type": "http.response.body", "body": bytes(view[at : at + self.PIECE]), "more_body": True})
        await send({"type": "http.response.body", "body": b"", "more_body": False})


def _takes_gzip(request: Request) -> bool:
    return "gzip" in request.headers.get("accept-encoding", "").lower()


def _json_response(request: Request, body: object) -> Response:
    """``body`` as JSON, gzipped when it is large and the client says it accepts gzip.

    Per route rather than an app-wide middleware: the blob route forwards objects that are ALREADY
    gzip-at-rest with their own ``Content-Encoding``, and streams GLBs -- neither may be wrapped again.
    """
    data = json.dumps(body, separators=(",", ":")).encode("utf-8")
    if len(data) < _GZIP_MIN_BYTES or "gzip" not in request.headers.get("accept-encoding", "").lower():
        return Response(content=data, media_type="application/json")
    return Response(
        content=gzip.compress(data, compresslevel=5),
        media_type="application/json",
        headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"},
    )


async def _list_asset_keys(ctx: RestContext, scope: Scope, prefix: str) -> list[str]:
    entries = await ctx.storage.list_prefix(scope, prefix)
    return [e.key for e in entries]


def _public_provider(entry: dict) -> dict:
    """One provider as a scope reader sees it, built field by field from an allowlist -- never by
    returning or copying ``entry``, so nothing a registry entry carries beyond these fields (an
    exception's text above all) can reach the response.

    A provider whose factory raised still appears, flagged by ``error``, but that is always the
    fixed :data:`PROVIDER_LOAD_FAILED`: the registry logs the exception, and its text -- built from
    the provider's configuration, it can carry hosts, paths or credentials -- stays in the log.
    """
    out: dict = {
        "id": str(entry["id"]),
        "label": str(entry.get("label") or entry["id"]),
        "delivery": [str(k) for k in entry.get("delivery") or []],
    }
    if "error" in entry:
        out["error"] = PROVIDER_LOAD_FAILED
        return out
    out["live"] = bool(entry.get("live"))
    out["capabilities"] = [str(c) for c in entry.get("capabilities") or []]
    return out


def _is_published(provider: str) -> bool:
    """The built-in path serves any provider that publishes under the key grammar.

    A provider only needs a registration when it answers LIVE; a publish-only provider rides the
    store and needs none, which is exactly what keeps a private-format provider cheap.
    """
    return provider == PUBLISHED_PROVIDER_ID or provider not in registered_provider_ids()


async def _scope_provider_labels(request: Request, ctx: RestContext, scope_obj: Scope) -> dict[str, str]:
    """``provider id -> display name`` for this scope, resolved: the scope's admin alias, else what
    an online plugin spec declares, else the label the provider registered with. Absent when none.

    Every source is best effort -- a display name is never worth failing the route over -- and a
    failure is logged, so a missing alias is explainable.
    """
    try:
        declared = declared_provider_labels((await online_plugin_specs(ctx)).values())
    except Exception as exc:  # noqa: BLE001 - names are a courtesy; the provider list is the answer
        logger.warning("asset providers: could not read plugin specs for display names: %s", exc)
        declared = {}
    aliases: dict[str, dict[str, str]] = {}
    pool = getattr(request.app.state, "db_pool", None)
    if pool is not None:
        try:
            aliases = parse_provider_aliases(await db_module.get_setting(pool, PROVIDER_LABELS_SETTING))
        except Exception as exc:  # noqa: BLE001 - as above
            logger.warning("asset providers: could not read %s: %s", PROVIDER_LABELS_SETTING, exc)
    return resolve_provider_labels(provider_alias_key(scope_obj), aliases, declared, registered_provider_labels())


def provider_alias_key(scope_obj: Scope) -> str | None:
    """The key a scope's entry has in the admin settings keyed by scope (provider display names,
    the per-scope collections): its path form, and for a personal scope ``user:<sub>`` -- the
    OWNER's, which is the only personal scope a caller can reach (``user:me`` resolves to it), so
    nobody reads another user's entry. A stored ``user:me`` key is never read: it would name every
    user's scope at once."""
    if scope_obj.kind == "user":
        return f"user:{scope_obj.id}" if scope_obj.id else None
    try:
        return scope_obj.wire()
    except ValueError:
        return None


@router.get("/scopes/{scope}/assets/providers")
async def api_asset_providers(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Registered providers. The built-in ``published`` one is always offered, because a scope may
    hold published assets from a provider this process has never heard of.

    ``provider_labels`` is the display name of every provider -- registered or only published --
    that has one in this scope (``ada.assets.provider_labels``), already resolved, so a viewer shows
    one answer and never re-derives the order. A provider with none is absent: show its id.
    """
    providers = [
        {
            "id": PUBLISHED_PROVIDER_ID,
            "label": "Published",
            "live": True,
            "delivery": ["mesh", "build"],
            "capabilities": ["tree"],
        }
    ]
    providers.extend(_public_provider(p) for p in asset_providers() if p["id"] != PUBLISHED_PROVIDER_ID)
    labels = await _scope_provider_labels(request, ctx, scope_obj)
    return JSONResponse({"providers": providers, "provider_labels": labels})


@router.get("/scopes/{scope}/assets/index")
async def api_asset_index(
    request: Request,
    collection: str | None = None,
    manifests: bool = False,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    """The folded index: subjects -> revisions -> files, plus ``malformed``.

    One bounded ``list_prefix`` -- scoped to a collection when one is named, so browsing a
    collection costs its own keys rather than a walk of every asset in the scope.

    ``manifests=true`` (collection required) also folds in, per revision, the few manifest fields
    the browser's badges are derived from -- the delivery claim, the producing provider and the
    ``hierarchy_revision`` a leaf was published against. Read here rather than by the browser
    because the alternative is one fetch per subject-revision from the tab, and a manifest is
    immutable at its key (barring ``replace``), so the server read is the cheap one.
    """
    if manifests and not collection:
        raise HTTPException(status_code=400, detail="manifests=true needs a collection")
    # A collection's index follows the collection's grant (the store's when granted and held); the
    # unscoped index is the scope's own walk -- the store is not folded into it.
    scope_obj = await _read_scope(ctx, _db_pool(request), scope_obj, None, collection)
    prefix = f"{ASSET_PREFIX}/{collection}/" if collection else f"{ASSET_PREFIX}/"
    index = fold_listing(await _list_asset_keys(ctx, scope_obj, prefix))
    body = index.to_dict()
    if manifests:
        await _fold_manifest_summaries(ctx, scope_obj, collection, body)
    return _json_response(request, body)


@router.get("/scopes/{scope}/assets/collections")
async def api_asset_collections(
    request: Request,
    sources: bool = False,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """The collection names under ``assets/``, from one delimited listing.

    What picking a collection needs, without the unscoped index's walk of every published key.
    A name is listed when its prefix holds any key, so a collection of only malformed keys is
    listed here and folds to no subjects in its own index.

    Plus the provider store's collections this scope holds a ``geometry`` grant on
    (``provider_store.granted_store_collections``), once each: picking one reads it through this
    scope's routes like any of its own.

    ``sources=true`` adds ``sources``: per name, whether it has provider geometry or a published
    tree (``{"listed": bool, "by": ...}``, see :func:`_source_verdict`) -- the question a source
    picker used to put to every collection's geometry roll-up, answered here for all of them
    without parsing their hierarchies. A client reads its absence as a server that cannot say.
    """
    pool = _db_pool(request)
    names = await ctx.storage.list_child_names(scope_obj, f"{ASSET_PREFIX}/")
    try:
        granted = await granted_store_collections(ctx, pool, scope_obj, "geometry")
    except Exception as exc:  # noqa: BLE001 - the scope's own collections still answer
        logger.warning("assets: could not list the store collections granted to %s: %s", scope_obj.prefix(), exc)
        granted = []
    seen: set[str] = set()
    out: list[str] = []
    for n in [*names, *granted]:
        if is_valid_segment(n) and n not in seen:
            seen.add(n)
            out.append(n)
    if not sources:
        return JSONResponse({"collections": out})
    verdicts = await while_connected(request, _source_verdicts(ctx, pool, scope_obj, out))
    return JSONResponse({"collections": out, "sources": verdicts})


# -- which collections are sources ------------------------------------------------------------
#
# A collection is a source when its geometry roll-up would show geometry anywhere, or would have
# read a hierarchy row. Both follow from the listing and a few small reads:
#
# * a TREE: an index document of a complete revision holds a row. Its first KB say so.
# * GEOMETRY: some subject's newest content is loadable -- its manifests (``plan_rollup``), read a
#   batch at a time until one says yes. Only for a collection without a tree.
#
# One case needs more: a hierarchy patch that deletes nodes, over a collection with geometry and no
# index rows. Whether what it deleted held the geometry is a question about the merged tree, so the
# roll-up itself answers it (within the asset budget, and cached like any other).

#: Collections looked at side by side, in the whole process.
_SOURCES_GATE = ProcessGate(8)
_SOURCES_WORK = SharedWork()
#: ``(resolved scope prefix, collection) -> (listing token, verdict)``. The token moves with every
#: publish, so a kept verdict costs the collection's listing and nothing else.
_SOURCES_CACHE: "OrderedDict[tuple[str, str], tuple[str, dict]]" = OrderedDict()
_SOURCES_CACHE_ENTRIES = 4096
_HIERARCHY_HEAD_BYTES = 16 * 1024
_SOURCES_MANIFEST_BATCH = 32


async def _source_verdicts(ctx: RestContext, pool, scope_obj: Scope, names: list[str]) -> dict[str, dict]:
    async def one(name: str) -> tuple[str, dict]:
        async def compute(work: Work) -> dict:
            async with _SOURCES_GATE.slot():
                work.started = True
                return await _source_verdict(ctx, await _read_scope(ctx, pool, scope_obj, None, name), name)

        try:
            return name, await _SOURCES_WORK.run((scope_obj.prefix(), name), compute)
        except Exception as exc:  # noqa: BLE001 - a collection that cannot be read stays listed
            logger.warning("assets: could not tell whether %s is a source, so it stays listed: %s", name, exc)
            return name, {"listed": True, "by": "unreadable"}

    return dict(await asyncio.gather(*(one(n) for n in names)))


async def _source_verdict(ctx: RestContext, scope_obj: Scope, collection: str) -> dict:
    """``{"listed", "by"}``: ``by`` is ``tree``, ``geometry``, ``rollup`` (it had to be asked),
    ``unreadable`` (listed, because a failed read must not hide a collection) or ``none``."""
    entries = await ctx.storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/{collection}/")
    if not entries:
        return {"listed": True, "by": "unreadable"}  # gone since the names were read
    token = _rollup_token(entries)
    cache_key = (scope_obj.prefix(), collection)
    hit = _SOURCES_CACHE.get(cache_key)
    if hit is not None and hit[0] == token:
        _SOURCES_CACHE.move_to_end(cache_key)
        return hit[1]
    verdict = await _read_source_verdict(ctx, scope_obj, collection, entries)
    _SOURCES_CACHE[cache_key] = (token, verdict)
    _SOURCES_CACHE.move_to_end(cache_key)
    while len(_SOURCES_CACHE) > _SOURCES_CACHE_ENTRIES:
        _SOURCES_CACHE.popitem(last=False)
    return verdict


async def _read_source_verdict(ctx: RestContext, scope_obj: Scope, collection: str, entries) -> dict:
    sizes = {e.key: e.size for e in entries}
    subjects = fold_listing(sizes).subjects(collection)
    for doc in reversed(plan_rollup(collection, subjects, {}).index_documents):  # newest first
        key = asset_key(collection, doc.subject, doc.revision, HIERARCHY_FILENAME)
        if await _hierarchy_has_rows(ctx, scope_obj, key, sizes[key]):
            return {"listed": True, "by": "tree"}

    if not await _any_loadable(ctx, scope_obj, collection, subjects):
        return {"listed": False, "by": "none"}
    patch_keys = hp.patch_keys_in(sizes, collection)

    async def any_deletes(held: Reservation) -> bool:
        return any(p.delete for p in await hp.read_hierarchy_patches(ctx.storage, scope_obj, patch_keys, held))

    cost = min(ASSET_BUDGET.largest, hp.PATCH_COST * sum(sizes[k] for k in patch_keys))
    if not patch_keys or not await ASSET_BUDGET.run(cost, any_deletes, what=f"the patches of {collection!r}"):
        return {"listed": True, "by": "geometry"}
    rollup = await _geometry_rollup(ctx, scope_obj, collection, entries, gzips=True)
    return {"listed": rollup.listed, "by": "rollup"}


async def _any_loadable(ctx: RestContext, scope_obj: Scope, collection: str, subjects) -> bool:
    """Whether any subject resolves to loadable geometry: ``plan_rollup``'s rule, a batch of
    subjects at a time, so one that says yes ends the reading."""
    batch: list = []
    revisions = 0
    for i, entry in enumerate(subjects):
        batch.append(entry)
        revisions += sum(r.has_manifest for r in entry.revisions)
        if revisions < _SOURCES_MANIFEST_BATCH and i + 1 < len(subjects):
            continue
        summaries = await _delivery_summaries(ctx, scope_obj, collection, batch)
        if plan_rollup(collection, batch, summaries).any_here:
            return True
        batch, revisions = [], 0
    return False


async def _hierarchy_has_rows(ctx: RestContext, scope_obj: Scope, key: str, size: int) -> bool:
    """Whether the hierarchy document at ``key`` holds a row: from its first KB, or by reading through
    it, a piece at a time, when they do not say. One that is missing or unreadable holds none, as for
    the roll-up."""
    kept = ASSET_BUDGET.kept(("spine", scope_obj.prefix(), key))
    if kept is not None:
        return bool(kept.slice_.rows)
    try:
        head = await ctx.storage.get_range(scope_obj, key, 0, min(size, _HIERARCHY_HEAD_BYTES))
        said = head_has_rows(head)
    except (FileNotFoundError, KeyError):
        return False
    except Exception as exc:  # noqa: BLE001 - a store that cannot serve a range: read it whole
        logger.info("assets: no range read of %s (%s); reading it whole", key, exc)
        said = None
    if said is not None:
        return said
    async with ASSET_BUDGET.reserve(min(ASSET_BUDGET.largest, _READ_WINDOW)):
        reader = HierarchyReader(keep=False)
        try:
            await _feed(ctx, scope_obj, key, reader)
            return reader.count > 0
        except (FileNotFoundError, KeyError):
            return False
        except HierarchyError as exc:
            logger.warning("assets: %s unreadable: %s", key, exc)
            return False
        finally:
            reader.close()


@router.get("/scopes/{scope}/assets/geometry/{collection}")
async def api_asset_geometry(
    collection: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    """The collection's GEOMETRY ROLL-UP: per provider (and for ``any``), the subjects whose latest
    content carries loadable geometry (``here``), every row with such a subject somewhere below it
    in the merged collection tree (``below``), the ones no tree places (``unplaced``), and the placed
    ones with no such subject above them (``top``).

    What lets the browser mark a row it has never expanded: the tree arrives a level at a time, so
    without this every unopened branch reads "unknown" (see ``ada.assets.rollup`` for the rules).

    Computed from the stored documents only -- manifests and hierarchy slices -- and cached under
    ``_derived/assets/_geometry/<collection>/<token>.json``, where the token hashes the collection's
    listing (keys, sizes, times): any publish or unpublish moves it, so a cached answer is never
    stale and needs no invalidation. The collection's hierarchy patches live under that listing
    (``<collection>/_patches/``), so a new patch moves it too -- and the roll-up reads the tree
    through them, as the tree route does.
    """
    if not is_valid_segment(collection):
        raise HTTPException(status_code=400, detail=f"invalid collection {collection!r}")
    # Collection-addressed: the store's roll-up for a granted collection it holds, computed and
    # cached there once for every granted scope (a core-composed cache, like a build's).
    scope_obj = await _read_scope(ctx, _db_pool(request), scope_obj, None, collection)
    async with _LISTING_GATE.slot():
        entries = await ctx.storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/{collection}/")
    if not entries:
        raise HTTPException(status_code=404, detail=f"no published collection {collection!r}")
    body = await while_connected(
        request, _geometry_rollup(ctx, scope_obj, collection, entries, gzips=_takes_gzip(request))
    )
    return _BodyResponse(body)


async def _geometry_rollup(ctx: RestContext, scope_obj: Scope, collection: str, entries, *, gzips: bool) -> _Body:
    """The roll-up of the collection listed as ``entries``, encoded: the stored one, or computed;
    within the asset budget, and shared by every caller that asks for the same."""
    token = _rollup_token(entries)
    cache_key = f"{_ROLLUP_PREFIX}/{collection}/{token}.json"
    what = f"the geometry overview of {collection!r}"
    docs = [(e.key, e.size) for e in entries if e.key.endswith(f"/{HIERARCHY_FILENAME}")]
    patches = sum(e.size for e in entries if hp.is_patch_key(e.key))
    listed = len(entries)
    del entries  # listed again when its turn comes: a queue of long listings is memory too

    async def compute(work: Work) -> _Body:
        async def stored(held: Reservation) -> _Body | None:
            work.started = True
            try:
                data = await read_decoded(ctx.storage, scope_obj, cache_key, lambda n: held.need(3 * n))
            except (FileNotFoundError, KeyError):
                return None
            except Exception as exc:  # noqa: BLE001 - an unreadable cache entry is recomputed, never served
                if isinstance(exc, Underestimated):
                    raise
                logger.warning("geometry roll-up cache %s unreadable: %s", cache_key, exc)
                return None
            if f'"index_token":"{token}"'.encode() not in data or data[-1:] != b"}":
                return None
            return await in_thread(answer, held, data, b"true")

        async def computed(held: Reservation) -> _Body:
            work.started = True
            data = await _compute_rollup(ctx, scope_obj, collection, held)
            return await in_thread(answer, held, data, b"false")

        def answer(held: Reservation, data: bytes, cached: bytes) -> _Body:
            data = data[:-1] + b',"cached":' + cached + b"}"
            made = _Body(data, False, _rollup_is_listed(data))
            if gzips and len(data) >= _GZIP_MIN_BYTES:
                made.data, made.encoded = gzip.compress(data, compresslevel=5), True
            return made

        head = await ctx.storage.head(scope_obj, cache_key)
        if head is not None:
            raw = await _raw_size(ctx, scope_obj, cache_key, head["size"])
            body = await _budgeted_body(3 * raw + 4096, stored, what)
            if body is not None:
                return body
        largest, together = await _hierarchy_sizes(ctx, scope_obj, docs)
        cost = _load_cost(largest) + _EDGES_COST * together + _rollup_base(listed)
        cost += (hp.PATCH_COST + hp.OVERLAY_PATCH_COST) * patches
        return await _budgeted_body(min(cost, ASSET_BUDGET.largest), computed, what)

    return await _ROLLUP_WORK.run((scope_obj.prefix(), cache_key, gzips), compute)


async def _budgeted_body(cost: int, make, what: str, *, urgent: bool = False) -> "_Body | None":
    """The body ``make(reservation)`` gives, charged to the budget for as long as it is on its way."""

    async def use(held: Reservation):
        body = await make(held)
        if body is not None:
            held.hand_over(body, len(body.data))
        return body

    return await ASSET_BUDGET.run(cost, use, urgent=urgent, what=what)


# -- the asset budget -------------------------------------------------------------------------
#
# Everything large these routes read, make and keep is charged to ONE budget, ``ASSET_BUDGET``
# (``..load_budget``), in bytes of memory: what is being read is reserved first, from its size in
# storage, and what is kept is charged by what it takes. The factors below are measured (CPython
# 3.14, rows and nodes of 30 to 1,500 bytes); each estimate is also CHECKED while the work goes on,
# and work that turns out larger starts again with as much as one piece of work may take.

#: Reading a document: its text, 36 bytes of index a row, and the copy made as the text grows.
_LOAD_COST = 2.5
#: Beside that, a reader's window on the document and the piece that came from the store.
_READ_WINDOW = 16 * 1024 * 1024
#: What a roll-up keeps of a document, per byte of it, and per row.
_EDGES_COST = 5
_EDGE_BYTES = 240
#: A hierarchy is stored gzipped, about a tenth to a twentieth of its size.
_ASSUMED_GZIP_RATIO = 16
#: Stored documents up to this size are estimated, not looked at.
_PROBE_ABOVE_BYTES = 64 * 1024

_ROLLUP_WORK = SharedWork()
#: Whole-collection listings read side by side for roll-ups; one can be thousands of keys.
_LISTING_GATE = ProcessGate(8)


def _load_cost(raw: int) -> int:
    return int(_LOAD_COST * raw) + min(_READ_WINDOW, 6 * raw + 64 * 1024)


def _most_kept(reserved: int) -> int:
    """What a reader may keep of a document read within ``reserved`` bytes."""
    return reserved - min(_READ_WINDOW, reserved // 2)


def _rollup_base(listed: int) -> int:
    """What a roll-up takes beside the tree: the folded listing, the manifests' answers, its own."""
    return 256 * 1024 + 2048 * listed


async def _hierarchy_sizes(ctx: RestContext, scope_obj: Scope, docs: list[tuple[str, int]]) -> tuple[int, int]:
    """``(largest, all together)``: the raw sizes of the hierarchy documents ``(key, stored size)``.
    The largest few are looked up, the rest estimated."""
    docs = sorted(docs, key=lambda d: -d[1])
    sizes = list(await asyncio.gather(*(_raw_size(ctx, scope_obj, *d) for d in docs[:4])))
    sizes += [size * _ASSUMED_GZIP_RATIO for _, size in docs[4:]]
    return max(sizes, default=0), sum(sizes)


async def _raw_size(ctx: RestContext, scope_obj: Scope, key: str, stored: int) -> int:
    """The decoded size of the document stored at ``key`` in ``stored`` bytes. A gzip member ends
    with it, so two tiny reads tell; a small document is estimated without them."""
    guess = stored * _ASSUMED_GZIP_RATIO
    if stored <= _PROBE_ABOVE_BYTES:
        return guess
    try:
        head, tail = await asyncio.gather(
            ctx.storage.get_range(scope_obj, key, 0, 2), ctx.storage.get_range(scope_obj, key, stored - 4, 4)
        )
    except Exception:  # noqa: BLE001 - an estimate is enough; the read itself reports what is wrong
        return stored if guess > ASSET_BUDGET.largest else guess  # a guess must not refuse it
    return max(stored, int.from_bytes(tail, "little")) if head == b"\x1f\x8b" else stored


async def _feed(ctx: RestContext, scope_obj: Scope, key: str, reader) -> None:
    """All of the object at ``key`` through ``reader``, off the event loop."""
    async for chunk in ctx.storage.iter_raw(scope_obj, key):
        await in_thread(reader.feed, chunk)
    await in_thread(reader.finish)


# -- geometry roll-up -------------------------------------------------------------------------

#: Where roll-ups are cached. ``_geometry`` cannot collide with a provider id: a segment never starts
#: with ``_``, the same reservation ``_publish`` relies on.
_ROLLUP_PREFIX = f"{DERIVED_ASSET_PREFIX}/_geometry"
#: Bumped when the roll-up's RULES change, so an answer cached under the old ones is not served.
#: 2: hierarchy patches overlay the tree (their keys are in the listing, so they move the token).
#: 3: each section lists its topmost subjects (``top``).
_ROLLUP_VERSION = "3"
#: Hierarchy documents one roll-up reads at once, as long as together they fit what it reserved for
#: reading.
_ROLLUP_SPINE_CONCURRENCY = 4


def _rollup_token(entries) -> str:
    return listing_token(entries, salt=f"{ROLLUP_SCHEMA}|{_ROLLUP_VERSION}")


def _rollup_is_listed(data: bytes) -> bool:
    """Whether the roll-up ``data`` shows geometry anywhere, or read a hierarchy row: what makes its
    collection a source. From the text: a quote inside a string is escaped, so none can look so."""
    return re.search(rb'"(?:here|below)":\["|"rows":[1-9]', data) is not None


def _slice_edges(slice_):
    """``(id, parent)`` of every row, equal names being one string within the document."""
    id_at, parent_at = slice_.column("id"), slice_.column("parent")
    once: dict[str, str] = {}
    for row in slice_.rows:
        node, up = str(row[id_at]), row[parent_at]
        yield once.setdefault(node, node), None if up is None else once.setdefault(str(up), str(up))


async def _delivery_summaries(ctx: RestContext, scope_obj: Scope, collection: str, subjects) -> dict:
    """``(subject, revision) -> (provider, delivery)`` of every complete revision of ``subjects``,
    as ``plan_rollup`` takes it."""
    gate = asyncio.Semaphore(_MANIFEST_READ_CONCURRENCY)

    async def manifest(subject: str, revision: str):
        key = asset_key(collection, subject, revision, MANIFEST_FILENAME)
        async with gate:
            try:
                raw = await ctx.storage.get_bytes(scope_obj, key)
            except (FileNotFoundError, KeyError):
                return None
        try:
            m = parse_manifest(raw)
        except ManifestError:
            return None  # not content, as in the browser: a mark has to be a fact
        return (m.provider, rollup_delivery(m))

    wanted = [(s.subject, r.revision) for s in subjects for r in s.revisions if r.has_manifest]
    return dict(zip(wanted, await asyncio.gather(*(manifest(s, r) for s, r in wanted))))


async def _compute_rollup(ctx: RestContext, scope_obj: Scope, collection: str, held: Reservation) -> bytes:
    """The roll-up as JSON, stored on the way, within ``held``."""
    placement = TreePlacement(collection)
    try:
        return await _merge_and_encode(ctx, scope_obj, collection, held, placement)
    finally:
        # The traceback of an error would keep the tree after its room was given back.
        placement.__dict__.clear()


async def _merge_and_encode(
    ctx: RestContext, scope_obj: Scope, collection: str, held: Reservation, placement: TreePlacement
) -> bytes:
    """What takes the room: the listing and the manifests' answers, the patches, the tree merged so
    far, and the documents being read."""
    started = time.perf_counter()
    alone = held.cost >= ASSET_BUDGET.largest
    entries = await ctx.storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/{collection}/")
    token = _rollup_token(entries)
    cache_key = f"{_ROLLUP_PREFIX}/{collection}/{token}.json"
    sizes = {e.key: e.size for e in entries}
    del entries
    subjects = fold_listing(sizes).subjects(collection)
    summaries = await _delivery_summaries(ctx, scope_obj, collection, subjects)
    plan = plan_rollup(collection, subjects, summaries)
    # The collection's hierarchy patches, from the listing already in hand: the same overlay the
    # tree route serves, and their keys are part of the token, so a new patch re-computes this.
    patch_keys = hp.patch_keys_in(sizes, collection)
    placement.apply_patches(await hp.read_hierarchy_patches(ctx.storage, scope_obj, patch_keys, held))
    base = _rollup_base(len(sizes)) + hp.OVERLAY_PATCH_COST * sum(sizes[k] for k in patch_keys)

    documents = [*plan.index_documents, *plan.spines.values()]
    keys = {doc: asset_key(collection, doc.subject, doc.revision, HIERARCHY_FILENAME) for doc in documents}
    # With all one may take (`alone`: a first try was too little, or it is that large), estimates
    # count for nothing any more: one document at a time, with all there is.
    largest, together = await _hierarchy_sizes(ctx, scope_obj, [(k, sizes[k]) for k in keys.values()])
    room = held.cost - base - (0 if alone else int(_EDGES_COST * together))
    reading = MemoryBudget(max(room, min(_load_cost(largest), held.cost)))
    tree_gate = asyncio.Semaphore(_ROLLUP_SPINE_CONCURRENCY)
    targets = [s for s in plan.any_here if s != collection]

    def merged() -> int:
        return base + _EDGE_BYTES * len(placement.parent)

    def done() -> bool:
        return all(placement.placed(s) or placement.removed(s) for s in targets)

    async def read(doc: TreeDocument, *, skip_when_done: bool = False) -> None:
        async with tree_gate:
            if skip_when_done and done():
                return  # an earlier spine of this wave placed the last one
            raw = await _raw_size(ctx, scope_obj, keys[doc], sizes[keys[doc]])
            if raw > ASSET_BUDGET.largest and sizes[keys[doc]] > _PROBE_ABOVE_BYTES:
                raise TooLarge(raw, ASSET_BUDGET.largest, keys[doc])  # not read up to there to find out
            cost = _load_cost(raw)
            async with reading.reserve(reading.total if alone else min(cost, reading.total)) as part:
                most = max(0, held.cost - merged()) if alone else part.cost
                reader = HierarchyReader(max_held=_most_kept(most))
                try:
                    await _feed(ctx, scope_obj, keys[doc], reader)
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
        await ctx.storage.put_bytes(scope_obj, cache_key, data, content_encoding="gzip")
        # Older tokens of this collection answer listings that no longer exist.
        for old in await ctx.storage.list_prefix(scope_obj, f"{_ROLLUP_PREFIX}/{collection}/"):
            if old.key != cache_key:
                await ctx.storage.delete(scope_obj, old.key)
    except Exception as exc:  # noqa: BLE001 - the answer stands without its cache
        logger.warning("geometry roll-up cache %s not written: %s", cache_key, exc)
    return data


@router.get("/scopes/{scope}/assets/tree/{provider}/{collection}")
async def api_asset_tree(
    provider: str,
    collection: str,
    request: Request,
    root: str | None = None,
    depth: int = 1,
    revision: str | None = None,
    parent: str | None = None,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    """A hierarchy slice. Published or live -- the browser cannot tell which, by design.

    ``provider`` in the path selects how the slice is OBTAINED, not who produced each node. A
    published collection may be mixed: its rows can carry a per-node ``provider`` column naming a
    different producer per branch, and the delivery claim for each node names the same.

    ``parent`` (published path only) narrows the answer to ONE LEVEL of the stored spine: the rows
    whose parent is ``parent`` -- that node's direct children -- plus a trailing ``children``
    column counting each returned row's own children in the spine, so the browser knows which
    rows can expand without holding the level below. ``parent`` equal to the subject answers the
    subject's first level (the spine's own top row, stored with no parent, is not repeated). A
    node the spine does not hold answers with NO rows and a 200, same as a leaf: the browser asks
    per expanded row, and "nothing under it in this spine" is the answer either way -- a 404 stays
    reserved for a spine that is not there. Why it exists: one site's spine can be tens of MB, and
    shipping it whole to expand one row froze the browser parsing it.

    Read where the scope reads (``provider``, ``collection``) -- the provider store for a granted
    dataset it holds -- and a live provider is handed that scope too.

    A published spine is served THROUGH the collection's hierarchy patches
    (``ada.comms.rest.hierarchy_patches``): every patch not superseded by this spine's revision,
    in order -- upserted rows replace or join by id under the parent they name, deleted ones go
    with their subtree, and ``children`` counts follow. The spine itself is never rewritten.
    """
    scope_obj = await _read_scope(ctx, _db_pool(request), scope_obj, provider, collection)
    if not _is_published(provider):
        slice_ = await _live_hierarchy(provider, scope_obj, collection, root, depth)
        return JSONResponse(_slice_to_dict(slice_))

    subject = root or collection
    revision = revision or await _latest_complete_revision(ctx, scope_obj, collection, subject)
    if revision is None:
        raise HTTPException(
            status_code=404,
            detail=f"no published hierarchy for collection={collection!r} subject={subject!r}",
        )
    try:
        key = asset_key(collection, subject, revision, HIERARCHY_FILENAME)
    except AssetKeyError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    tree = _TreeKey(scope_obj, collection, key, subject, revision)
    return _BodyResponse(await while_connected(request, _tree_body(ctx, tree, parent, _takes_gzip(request))))


# -- spines -----------------------------------------------------------------------------------
#
# The tree route answers one LEVEL at a time out of a spine that can be a whole site (hundreds of
# thousands of rows, tens of MB of JSON), so the spine is read once and the level is what crosses
# the wire. It is kept as the text it is (``HierarchyReader``), with an index of the rows by parent:
# 1.3 to 2.5 times the JSON, where parsed rows take 4 to 6 times. A spine is immutable at its key --
# the revision is IN the key -- so what is kept needs no invalidation. It is kept in the asset
# budget, which gives it up when the room is needed.


class _Spine:
    """One spine and the index of its rows by parent, so answering a level is O(children) rather
    than a scan of every row."""

    __slots__ = ("slice_", "ids", "_ups", "_below", "_own", "_top", "held_bytes", "__weakref__")

    def __init__(self, slice_, ids, ups, tops, subject: str) -> None:
        self.slice_, self.ids, self._ups = slice_, ids, ups
        self._top = hash(subject)
        # A spine names its own top with no parent. Any OTHER parentless row is a top of this
        # document -- a collection index's roots -- and sits under the subject.
        self._own = frozenset(i for i in tops if ids[i] == self._top)
        for i in tops:
            ups[i] = self._top
        self._below = HashIndex(ups, self._own)
        self.held_bytes = 4096 + slice_.rows.held_bytes + sys.getsizeof(ids) + self._below.held_bytes

    @classmethod
    def read(cls, reader: HierarchyReader, subject: str) -> "_Spine":
        return cls(reader.slice_, reader.ids, reader.ups, reader.tops, subject)

    def rows_below(self, parent: int):
        """The rows whose parent's id has the hash ``parent``."""
        return self._below.find(parent)

    def parent_of(self, row: int) -> int | None:
        """The hash of the id of ``row``'s parent; None for the spine's own top."""
        return None if row in self._own else self._ups[row]

    def count_below(self, node: str) -> int:
        """How many rows hang below ``node``, at any depth."""
        seen = bytearray(len(self.ids))
        frontier, n = [hash(node)], 0
        while frontier:
            for i in self.rows_below(frontier.pop()):
                if not seen[i]:
                    seen[i] = 1
                    n += 1
                    frontier.append(self.ids[i])
        return n

    def level(self, parent: str):
        """The rows below ``parent`` as text, each with its own number of children."""
        for i in self.rows_below(hash(parent)):
            yield self.slice_.rows.text(i), sum(1 for _ in self.rows_below(self.ids[i]))


@dataclasses.dataclass(frozen=True)
class _TreeKey:
    """The spine ``subject@revision`` of a collection, stored at ``key``."""

    scope: Scope
    collection: str
    key: str
    subject: str
    revision: str

    @property
    def kept_as(self) -> tuple:
        return ("spine", self.scope.prefix(), self.key)

    @property
    def what(self) -> str:
        return f"the hierarchy of {self.subject!r} at {self.revision}"


#: The spines being read, each by the first that got the room for it: the others wait for that one.
_READING: dict[tuple, asyncio.Future] = {}
#: Equal questions about a tree are answered once.
_TREE_WORK = SharedWork()


async def _document_cost(ctx: RestContext, scope_obj: Scope, key: str, missing: str) -> int:
    """What to reserve for the document at ``key`` (404 when it is not there, 413 when its text alone is
    too large). One whose estimate is over what may be reserved gets that: reading finds out."""
    head = await ctx.storage.head(scope_obj, key)
    if head is None:
        raise HTTPException(status_code=404, detail=missing)
    raw = await _raw_size(ctx, scope_obj, key, head["size"])
    if raw > ASSET_BUDGET.largest and head["size"] > _PROBE_ABOVE_BYTES:
        raise TooLarge(raw, ASSET_BUDGET.largest, key)
    return min(_load_cost(raw), ASSET_BUDGET.largest)


async def _read_spine(ctx: RestContext, tree: _TreeKey, held: Reservation) -> _Spine:
    """The spine, read within ``held`` and kept (404 missing, 502 unreadable)."""
    # Never twice at once: whoever reads it has the room it needs, so waiting for that ends.
    while (reading := _READING.get(tree.kept_as)) is not None:
        await asyncio.wait({reading})
    kept = ASSET_BUDGET.kept(tree.kept_as)
    if kept is not None:
        return kept
    done = _READING[tree.kept_as] = asyncio.get_running_loop().create_future()
    try:
        return await _load_spine(ctx, tree, held)
    finally:
        del _READING[tree.kept_as]
        done.set_result(None)


async def _load_spine(ctx: RestContext, tree: _TreeKey, held: Reservation) -> _Spine:
    reader = HierarchyReader(max_held=_most_kept(held.cost))
    try:
        await _feed(ctx, tree.scope, tree.key, reader)
        spine = await in_thread(_Spine.read, reader, tree.subject)
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=f"no {HIERARCHY_FILENAME} at {tree.key}") from exc
    except HierarchyError as exc:
        # A stored blob core cannot read is a 502, not a 404: the object IS there, and calling
        # it missing would send the caller looking for the wrong problem.
        raise HTTPException(status_code=502, detail=f"{tree.key}: {exc}") from exc
    except HierarchyMemory as exc:
        raise Underestimated(exc.args[0]) from None
    finally:
        reader.close()
    held.hand_over(spine, spine.held_bytes)
    ASSET_BUDGET.keep(tree.kept_as, spine)
    return spine


async def _with_tree(ctx: RestContext, tree: _TreeKey, extra, use):
    """``await use(spine, view, held)`` with the spine, its patched view (None when no patch applies)
    and ``extra(spine)`` bytes for what ``use`` makes of them (404 missing, 502 unreadable, 413 too
    large for the budget, 503 when too much is waiting).

    Nothing is held while it waits for room, so a spine that was kept may be given up meanwhile; then
    it is read, and used, within one reservation."""
    patches = await hp.list_hierarchy_patches(ctx.storage, tree.scope, tree.collection)

    need = 0  # known once the spine was seen

    async def use_now(spine: _Spine, held: Reservation) -> tuple | None:
        nonlocal need
        need = max(need, await needed(spine))
        if spine.held_bytes + need > ASSET_BUDGET.largest:
            raise TooLarge(spine.held_bytes + need, ASSET_BUDGET.largest, tree.what)
        if need > held.cost:
            return None  # again, with what it takes: the spine is kept by now
        view = None if not patches else await _patched_view(ctx, tree, spine, patches, held)
        return (await use(spine, view, held),)

    async def needed(spine: _Spine) -> int:
        return await in_thread(extra, spine) + _view_cost(tree, len(spine.ids), patches)

    async def read_and_use(held: Reservation) -> tuple | None:
        return await use_now(await _read_spine(ctx, tree, held), held)

    for _ in range(4):
        spine = ASSET_BUDGET.kept(tree.kept_as)
        done = None
        if spine is not None:
            need = max(need, await needed(spine))
            del spine  # not held while waiting
            try:
                async with ASSET_BUDGET.reserve(min(need, ASSET_BUDGET.largest), urgent=True, what=tree.what) as held:
                    spine = ASSET_BUDGET.kept(tree.kept_as)
                    if spine is not None:
                        done = await use_now(spine, held)
            except Underestimated as exc:
                need = exc.needed
            spine = None
        else:
            cost = await _document_cost(ctx, tree.scope, tree.key, f"no {HIERARCHY_FILENAME} at {tree.key}")
            done = await ASSET_BUDGET.run(
                min(cost + need, ASSET_BUDGET.largest), read_and_use, urgent=True, what=tree.what
            )
        if done is not None:
            return done[0]
    raise Overloaded(f"{tree.what} did not stay in memory long enough to be used", 5)


#: What one row of an answer takes while it is made, beside its text.
_ROW_OVERHEAD = 100


async def _tree_body(ctx: RestContext, tree: _TreeKey, parent: str | None, gzips: bool) -> _Body:
    """The tree route's answer: the whole document, or the level below ``parent``."""

    def extra(spine: _Spine) -> int:
        rows = spine.slice_.rows
        if parent is None:
            size = len(rows.buf)
        else:
            size = sum(len(rows.text(i)) + _ROW_OVERHEAD for i in spine.rows_below(hash(parent)))
        return 64 * 1024 + (size if gzips else 2 * size)

    async def answer(work: Work, spine: _Spine, view, held: Reservation) -> _Body:
        work.started = True
        body = await in_thread(_encode_tree, spine, view, parent, gzips, held)
        held.hand_over(body, len(body.data))
        return body

    async def compute(work: Work) -> _Body:
        return await _with_tree(ctx, tree, extra, functools.partial(answer, work))

    return await _TREE_WORK.run((tree.kept_as, tree.collection, parent, gzips), compute)


def _encode_tree(spine: _Spine, view, parent: str | None, gzips: bool, held: Reservation | None = None) -> _Body:
    """The rows' own text, put together again: decoded and encoded, a whole site's document would be
    in memory several times over."""
    slice_ = spine.slice_
    head = _slice_to_dict(slice_, rows=())
    del head["rows"]
    tail = {"view": head.pop("view")} if "view" in head else {}
    if parent is not None:
        head["cols"].append("children")
        head["depth"] = 1
        tail["parent"] = parent

    def rows():
        if parent is not None:
            for text, below in (view or spine).level(parent):
                yield text[:-1] + b",%d]," % below
        elif view is not None:
            for text in view.row_texts():
                yield text + b","
        else:
            buf = slice_.rows.buf
            for at in range(0, len(buf), 256 * 1024):
                yield bytes(buf[at : at + 256 * 1024])

    def dumps(value) -> bytes:
        return json.dumps(value, separators=(",", ":")).encode("utf-8")

    out = bytearray(dumps(head)[:-1] + b',"rows":[')
    zipper = None
    pending = bytearray()

    def flush() -> None:
        nonlocal zipper, pending
        if zipper is None and gzips and len(out) + len(pending) >= _GZIP_MIN_BYTES:
            zipper = zlib.compressobj(5, zlib.DEFLATED, zlib.MAX_WBITS | 16)
            start = zipper.compress(bytes(out))
            out[:] = start
        out.extend(pending if zipper is None else zipper.compress(pending))
        pending = bytearray()
        if held is not None:
            held.need(len(out) if gzips else 2 * len(out))

    # One piece behind, so the comma after the last row can go.
    for text in rows():
        if len(pending) >= 256 * 1024:
            flush()
        pending += text
    if pending:
        del pending[-1:]
    pending += b"]" + (b"," + dumps(tail)[1:-1] if tail else b"") + b"}"
    flush()
    if zipper is not None:
        out.extend(zipper.flush())
    return _Body(bytes(out), zipper is not None)


def clear_asset_spine_cache() -> None:
    """Test hook. What is kept is keyed by an immutable revision, so nothing in production needs it.
    Clears everything the asset budget keeps, the patch listings with it."""
    ASSET_BUDGET.forget(lambda key: True)
    _SOURCES_CACHE.clear()
    hp.clear_hierarchy_patch_caches()


# -- hierarchy patches over spines --------------------------------------------------------------
#
# A spine seen through its collection's patches is kept by (resolved scope prefix, spine key, NEWEST
# patch key): a new patch is a new key, so nothing is ever invalidated, and a level answer stays
# O(level). When no patch applies over a spine (none stored, or all superseded by its revision) that
# is what is kept, and the bare spine answers.


def _view_key(tree: _TreeKey, patches) -> tuple:
    return ("view", *tree.kept_as[1:], patches[-1][0])


def _view_cost(tree: _TreeKey, rows: int, patches) -> int:
    if not patches or ASSET_BUDGET.kept(_view_key(tree, patches)) is not None:
        return 0
    return _view_bytes(rows, patches) + hp.PATCH_COST * sum(size for _, size in patches)


def _view_bytes(rows: int, patches) -> int:
    return 4096 + hp.OVERLAY_ROW_BYTES * rows + hp.OVERLAY_PATCH_COST * sum(size for _, size in patches)


async def _patched_view(
    ctx: RestContext, tree: _TreeKey, spine: _Spine, patches, held: Reservation
) -> "hp.OverlaidSpine | None":
    """``spine`` through the collection's patches, or None when none applies over it."""
    view_key = _view_key(tree, patches)
    kept = ASSET_BUDGET.kept(view_key)
    if kept is not None and (kept.value is None or kept.value.spine is spine):
        return kept.value
    read = await hp.read_hierarchy_patches(ctx.storage, tree.scope, [k for k, _ in patches], held)
    overlay = hp.HierarchyOverlay(read, tree.subject, tree.revision)
    view = await in_thread(hp.OverlaidSpine, spine, overlay, tree.subject) if overlay else None
    made = _Charged(view)
    held.hand_over(made, 4096 if view is None else _view_bytes(len(spine.ids), patches))
    # An older patch's view of this spine is never asked for again.
    ASSET_BUDGET.forget(lambda key: key[:-1] == view_key[:-1])
    ASSET_BUDGET.keep(view_key, made)
    return view


# -- attributes -------------------------------------------------------------------------------
#
# One document covers a whole subject, and a selection wants ONE node out of it, so the blob is
# read here and the node is what crosses the wire. That trade only works because the document is
# immutable: it is keyed by a revision, and a revision's bytes never change. So it is cached, and
# the cache needs no invalidation -- a republish is a NEW revision at a new key.
#
# Bounded two ways, because a subject can be a whole storey. Documents larger than the ceiling are
# served without being retained (one pathological subject must not pin the process), and at most
# `_ATTRS_CACHE_ENTRIES` of the rest are held, evicted least-recently-used. The budget counts RAW
# bytes; the parsed objects are larger, so this bounds how many big documents are resident rather
# than resident memory itself.
_ATTRS_CACHE_ENTRIES = int(os.environ.get("ADA_ASSET_ATTRIBUTES_CACHE_ENTRIES", "4"))
_ATTRS_CACHE_MAX_BYTES = int(os.environ.get("ADA_ASSET_ATTRIBUTES_CACHE_MAX_BYTES", str(32 * 1024 * 1024)))
_ATTRS_CACHE: "OrderedDict[tuple[str, str], AttributesDocument]" = OrderedDict()


def _attributes_cached(cache_key: tuple[str, str], raw: bytes) -> AttributesDocument:
    """Parse once per (scope, key), or not at all for a document too big to keep."""
    doc = _ATTRS_CACHE.get(cache_key)
    if doc is not None:
        _ATTRS_CACHE.move_to_end(cache_key)
        return doc
    doc = parse_attributes(raw)
    if len(raw) > _ATTRS_CACHE_MAX_BYTES:
        return doc
    _ATTRS_CACHE[cache_key] = doc
    _ATTRS_CACHE.move_to_end(cache_key)
    while len(_ATTRS_CACHE) > _ATTRS_CACHE_ENTRIES:
        _ATTRS_CACHE.popitem(last=False)
    return doc


def clear_asset_attributes_cache() -> None:
    """Test hook. The cache is keyed by an immutable revision, so nothing in production needs it."""
    _ATTRS_CACHE.clear()


def _attributes_to_dict(node: str, attrs: NodeAttributes, revision: str | None, provider: str) -> dict:
    return {
        "node": node,
        "provider": provider,
        "revision": revision,
        "kind": attrs.kind,
        "own": dict(attrs.own),
        "groups": {name: dict(props) for name, props in attrs.groups.items()},
        "quantities": {name: dict(props) for name, props in attrs.quantities.items()},
    }


@router.get("/scopes/{scope}/assets/attributes/{provider}/{collection}/{node}")
async def api_asset_attributes(
    provider: str,
    collection: str,
    node: str,
    request: Request,
    subject: str | None = None,
    revision: str | None = None,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """What one node IS -- its own attributes, its property groups and its quantities.

    Fetched per selection rather than carried in the spine: most nodes are never selected, and a
    spine that carried every node's properties would pay for all of them to answer for the few.

    ``subject`` names the subject whose publish COVERS this node, exactly as the build request
    does. It defaults to the node itself, which is right when the node was published in its own
    right; a node covered by a publish rooted above it has no manifest of its own, and the caller
    already resolved the covering subject to draw the row's badge.

    404 means "nothing recorded for this node", which is the same answer for a provider that
    publishes no attributes, a document that does not mention the node, and a node that is not
    published at all. A caller asking what something is cannot act differently on those three.

    The attributes DOCUMENT is published geometry-side (an artefact of the subject's publish), so
    it follows the dataset's ``geometry`` grant, as the tree and the delivery do; the attribute
    INDEX (search) follows ``attributes``.
    """
    scope_obj = await _read_scope(ctx, _db_pool(request), scope_obj, provider, collection)
    live = _is_published(provider) is False and hasattr(asset_provider(provider), "attributes")
    if live:
        attrs = await asyncio.to_thread(
            lambda: asset_provider(provider).attributes(scope_obj, collection, node, revision=revision)
        )
        if attrs is None:
            raise HTTPException(status_code=404, detail=f"no attributes recorded for node {node!r}")
        return JSONResponse(_attributes_to_dict(node, attrs, revision, provider))

    if not _is_published(provider):
        # A live provider that does not answer attributes is not an error in the abstraction --
        # the capability is optional -- so it reads as "nothing recorded" like any other absence.
        raise HTTPException(status_code=404, detail=f"provider {provider!r} records no attributes")

    manifest, resolved_revision = await _manifest_for_node(
        ctx, scope_obj, collection, subject or node, revision, provider
    )
    entry = next((a for a in manifest.artefacts if a.role == ATTRIBUTES_ROLE), None)
    if entry is None:
        raise HTTPException(
            status_code=404,
            detail=f"subject {manifest.subject!r} at {resolved_revision} publishes no attributes",
        )
    key = entry.key or asset_key(collection, manifest.subject, manifest.revision, entry.file)
    try:
        raw = await ctx.storage.get_bytes(scope_obj, key)
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=f"no attributes blob at {key}") from exc
    try:
        doc = _attributes_cached((scope_obj.prefix(), key), raw)
    except AttributesError as exc:
        # The blob IS there and core cannot read it: a 502, not a 404, or the caller goes looking
        # for a missing file that is not missing.
        raise HTTPException(status_code=502, detail=f"{key}: {exc}") from exc
    attrs = doc.node(node)
    if attrs is None:
        raise HTTPException(status_code=404, detail=f"no attributes recorded for node {node!r}")
    return JSONResponse(_attributes_to_dict(node, attrs, manifest.revision, manifest.provider))


@router.get("/scopes/{scope}/assets/delivery/{provider}/{collection}/{node}")
async def api_asset_delivery(
    provider: str,
    collection: str,
    node: str,
    request: Request,
    subject: str | None = None,
    revision: str | None = None,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """The delivery claim for one node, or 404 when it has none.

    A ``mesh`` URL is minted per request and never cached -- it may be presigned and expire.

    ``subject`` names the subject whose publish COVERS the node, as the build and attributes
    routes take it; it defaults to the node itself. For a store-backed read, a ``provider`` other
    than ``published`` selects that provider's newest complete revision of the subject (see
    ``_manifest_for_node``); ``published`` takes the newest of any provider.

    A granted dataset's claim is read from the provider store, and a ``mesh`` claim's ``url`` stays
    a KEY: the viewer loads it through this scope's blob route, which resolves it to the store the
    same way (``provider_store.resolve_blob``), so the store is never named to the viewer.
    """
    scope_obj = await _read_scope(ctx, _db_pool(request), scope_obj, provider, collection)
    if not _is_published(provider):
        claim = await asyncio.to_thread(
            lambda: asset_provider(provider).delivery(scope_obj, collection, node, revision=revision)
        )
        if claim is None:
            raise HTTPException(status_code=404, detail=f"node {node!r} has no delivery claim")
        return JSONResponse(_claim_to_dict(claim))

    manifest, revision = await _manifest_for_node(ctx, scope_obj, collection, subject or node, revision, provider)

    if manifest.delivery == "none":
        raise HTTPException(status_code=404, detail=f"node {node!r} has no delivery claim")
    if manifest.delivery == "build":
        spec = manifest.build
        return JSONResponse(
            {
                "kind": "build",
                "capability": spec.capability,
                "options": dict(spec.options),
                "fingerprint_inputs": list(spec.fingerprint_inputs),
                "revision": manifest.revision,
                # The provider that PRODUCED this subject-revision, which is not necessarily the
                # one in the route: a collection may be mixed, with one branch fed by a provider
                # whose source is one format and a sibling branch by another, each with its own
                # build capability. The claim has to say which, or the browser cannot tell the
                # caller who will build it.
                "provider": manifest.provider,
            }
        )
    mesh = next((a for a in manifest.artefacts if a.role == "mesh"), None)
    if mesh is None:
        raise HTTPException(
            status_code=502,
            detail=(
                f"{asset_key(collection, manifest.subject, manifest.revision, MANIFEST_FILENAME)}: "
                f"delivery='mesh' but no artefact with role 'mesh'"
            ),
        )
    mesh_key = mesh.key or asset_key(collection, manifest.subject, manifest.revision, mesh.file)
    return JSONResponse(
        {
            "kind": "mesh",
            "url": mesh_key,
            "headers": {},
            "source_up_axis": "z",
            "revision": manifest.revision,
            "provider": manifest.provider,
        }
    )


@router.post("/scopes/{scope}/assets/build")
async def api_asset_build(
    scope: str,
    body: dict,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Build one node's geometry on demand. Body: ``{provider, collection, node, subject?, revision?}``.

    THE CLAIM IS READ SERVER-SIDE, from the node's own manifest -- the caller names a node, never
    a capability or a set of options. That is what keeps the layering rule true at the route: a
    browser cannot ask for a build of something that was not published as buildable, and it
    cannot influence the key, because core composes it from
    ``(provider, collection, subject, revision, node, fingerprint)`` and from nothing inside the
    provider's options.

    A REPEAT IS NOT A JOB. Identical requests fingerprint identically, so the summary is already
    at the key core just composed; the answer is that key with ``cached: true`` and no job. The
    alternative -- enqueueing and letting the worker's cached-blob short circuit notice -- costs a
    round trip through the queue to learn what the store already knew.

    A cached answer carries the summary itself (``summary``) when the server could read it as
    JSON, so the viewer does not ask for it in a request of its own: a bulk load of built nodes is
    one request less per node. The viewer validates it exactly as one it fetched.

    ``browser: true`` -- the viewer builds it itself (it has a baked wheel registering the
    capability's builder, and the execution policy's ``asset_build`` order puts the browser
    first). Nothing is enqueued: the answer is the same identity with ``job_id: null``,
    ``execution: "browser"`` and the ``build`` block the browser's builder runs from
    (``ada.assets.wasm_build``). The result comes back through ``POST /assets/build/result``,
    which composes this identity again and validates the upload against it.

    ``nodes: [...]`` with ``subject``, instead of ``node`` -- several nodes of ONE published subject
    as ONE model (:func:`submit_group_build`): what a saved group's load asks for.
    """
    asked_provider = str(body.get("provider") or PUBLISHED_PROVIDER_ID)
    collection = str(body.get("collection") or "")
    if body.get("nodes") is not None:
        answer = await submit_group_build(
            ctx,
            scope_obj,
            asked_provider=asked_provider,
            collection=collection,
            nodes=body["nodes"],
            subject=str(body.get("subject") or ""),
            revision=body.get("revision"),
            force=bool(body.get("force")),
            request=request,
            user=user,
        )
        answer.setdefault("scope", scope)
        return JSONResponse(answer)
    node = str(body.get("node") or "")
    # WHICH SUBJECT SPEAKS FOR THE NODE. A node published in its own right is its own subject and
    # this is absent. A node COVERED by a publish rooted above it has no manifest of its own --
    # coverage is the whole point of Decision 3 -- so the caller names the covering subject, which
    # it already resolved to draw the row's badge. The route cannot work it out: it reads one
    # manifest by its exact key and holds no hierarchy to walk.
    #
    # The NODE still rides into the fingerprint and the derived key, so a covered build is scoped
    # to the node asked for rather than to the whole subject. That is Decision 3's "scoping must
    # be a property of every call, not an exception path" -- and without it two rows under one
    # publish would load byte-identical geometry under two names.
    subject = str(body.get("subject") or node)
    revision = body.get("revision")
    if not collection or not node:
        raise HTTPException(status_code=400, detail="'collection' and 'node' are required")

    answer = await submit_node_build(
        ctx,
        scope_obj,
        asked_provider=asked_provider,
        collection=collection,
        node=node,
        subject=subject,
        revision=revision,
        force=bool(body.get("force")),
        request=request,
        user=user,
        browser=bool(body.get("browser")),
        with_summary=True,
    )
    # Where ``derived_key`` lives, for a client that reads it by scope: the store for a granted
    # dataset, else the scope as it was asked for. The scope's own blob route serves either.
    answer.setdefault("scope", scope)
    return JSONResponse(answer)


async def submit_node_build(
    ctx: RestContext,
    scope_obj: Scope,
    *,
    asked_provider: str,
    collection: str,
    node: str,
    subject: str,
    revision: str | None = None,
    force: bool = False,
    request: Request | None = None,
    user: User | None = None,
    pool=None,
    browser: bool = False,
    with_summary: bool = False,
) -> dict:
    """:func:`api_asset_build`'s work, for callers that are not the route (the search export's
    mesh path builds the nodes it writes). Answers ``{derived_key, capability, provider, subject,
    revision, node, fingerprint, exclude_nodes, overrides, job_id, cached}`` -- plus ``scope``
    (``providers``) when the build is a granted dataset's; raises HTTPException as the route would.
    ``exclude_nodes`` / ``overrides`` are :func:`_build_exclusions`'s (both empty for most builds,
    whose key is then exactly what it was before exclusions existed).

    A GRANTED DATASET IS BUILT IN THE PROVIDER STORE: the manifest is read there, the cached check
    asks there and the job runs there, so every granted scope shares one built GLB. A member may
    trigger it -- the key is composed by core from the published claim, never by the caller, so it
    is a derived cache and not a provider job (design section 6). ``pool`` is the database the grant
    is asked in; ``request``'s app's when absent, and without either the scope reads its own.

    ``browser``: plan the build for the viewer to run (see :func:`api_asset_build`) instead of
    enqueueing it. Needs no worker pool; the execution policy must list the browser for the
    capability (the same check the upload makes).

    ``with_summary``: a cached answer also carries the stored summary document as ``summary``
    (absent when it is not readable as JSON -- the caller then reads the key and finds out why)."""
    if not browser:
        ctx.jobs.require("asset_build")
    if pool is None:
        pool = _db_pool(request)
    plan = await plan_node_build(
        ctx,
        scope_obj,
        asked_provider=asked_provider,
        collection=collection,
        node=node,
        subject=subject,
        revision=revision,
        pool=pool,
    )
    answer, scope_obj = plan.answer, plan.scope
    if plan.store_build:
        # The store's build is every granted scope's: only an admin rebuilds over a cached one.
        force = force and bool(getattr(user, "is_admin", False))
    if browser:
        await execution_policy.require_browser_asset_build(pool, user, plan.capability)
    if not force and with_summary:
        # One read answers both "is it built" and "what did it build".
        try:
            raw = await ctx.storage.get_bytes(scope_obj, plan.derived_key)
        except (FileNotFoundError, KeyError):
            raw = None
        if raw is not None:
            try:
                return {**answer, "job_id": None, "cached": True, "summary": json.loads(raw)}
            except ValueError:
                return {**answer, "job_id": None, "cached": True}
    elif not force and await ctx.storage.exists(scope_obj, plan.derived_key):
        return {**answer, "job_id": None, "cached": True}
    if browser:
        return {**answer, "job_id": None, "cached": False, "execution": "browser", "build": plan.build_block()}

    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=f"_synthetic/asset_build/{plan.provider}/{collection}/{plan.subject}/{plan.fingerprint}",
            target_format="asset_build",
            scope=scope_obj,
            feature="asset_build",
            derived_prefix=plan.prefix,
            derived_key=plan.derived_key,
            # The provider's options stay opaque and travel whole; everything core will validate
            # the summary against travels beside them, composed here.
            conversion_options=plan.conversion_options(),
            target_capability=plan.capability,
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            scope_obj,
            "asset_build",
            key=plan.derived_key,
            target_format="asset_build",
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return {**answer, "job_id": submitted.job_id, "cached": False}


#: Nodes of one group build planned at once: each reads the manifest and its exclusions.
_GROUP_PLAN_CONCURRENCY = 8


async def submit_group_build(
    ctx: RestContext,
    scope_obj: Scope,
    *,
    asked_provider: str,
    collection: str,
    nodes: object,
    subject: str,
    revision: str | None = None,
    force: bool = False,
    request: Request | None = None,
    user: User | None = None,
) -> dict:
    """Several nodes of one published subject as ONE model (``ada.assets.parts``).

    Every node is planned as a build of its own, so the claim, the exclusions and the overrides are
    the ones it would have alone, and the job reuses whichever of them are built already. The answer
    is :func:`submit_node_build`'s with ``nodes`` (sorted, each once) and, as ``node``, the token the
    set is stored under. The same set answers from the store the next time, whatever its order."""
    if not isinstance(nodes, list) or not all(isinstance(n, str) and n for n in nodes):
        raise HTTPException(status_code=400, detail="'nodes' must be a list of node ids")
    wanted = sorted(set(nodes))
    if not collection or not subject or not wanted:
        raise HTTPException(status_code=400, detail="'collection', 'subject' and 'nodes' are required")
    if len(wanted) > MAX_PARTS:
        raise HTTPException(status_code=400, detail=f"at most {MAX_PARTS} nodes can be built as one model")
    ctx.jobs.require("asset_build")
    pool = _db_pool(request)
    gate = asyncio.Semaphore(_GROUP_PLAN_CONCURRENCY)

    async def plan_one(node: str, at: str | None) -> NodeBuildPlan:
        async with gate:
            return await plan_node_build(
                ctx,
                scope_obj,
                asked_provider=asked_provider,
                collection=collection,
                node=node,
                subject=subject,
                revision=at,
                pool=pool,
            )

    # The first settles the revision, so a publish landing meanwhile cannot split the group.
    first = await plan_one(wanted[0], revision)
    plans = [first, *await asyncio.gather(*(plan_one(n, first.revision) for n in wanted[1:]))]
    node = parts_node(wanted)
    fingerprint = parts_fingerprint([(p.node, p.fingerprint) for p in plans])
    identity = dict(
        provider=first.provider,
        collection=collection,
        subject=first.subject,
        revision=first.revision,
        node=node,
        fingerprint=fingerprint,
    )
    try:
        prefix, derived_key = derived_asset_prefix(**identity), derived_asset_key(**identity)
    except BuildError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    overrides = {(o["provider"], o["node"], o["revision"]): o for p in plans for o in p.answer["overrides"]}
    answer = {
        **first.answer,
        "derived_key": derived_key,
        "node": node,
        "nodes": wanted,
        "fingerprint": fingerprint,
        "exclude_nodes": sorted({n for p in plans for n in p.exclude_nodes}),
        "overrides": list(overrides.values()),
    }
    if first.store_build:
        force = force and bool(getattr(user, "is_admin", False))
    if not force:
        try:
            raw = await ctx.storage.get_bytes(first.scope, derived_key)
        except (FileNotFoundError, KeyError):
            raw = None
        if raw is not None:
            try:
                return {**answer, "job_id": None, "cached": True, "summary": json.loads(raw)}
            except ValueError:
                return {**answer, "job_id": None, "cached": True}
    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=f"_synthetic/asset_build/{first.provider}/{collection}/{first.subject}/{fingerprint}",
            target_format="asset_build",
            scope=first.scope,
            feature="asset_build",
            derived_prefix=prefix,
            derived_key=derived_key,
            conversion_options={
                **identity,
                "hierarchy_source": first.hierarchy_source,
                "capability": first.capability,
                "options": {},
                "derived_prefix": prefix,
                "parts": [p.conversion_options() for p in plans],
            },
            target_capability=first.capability,
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            first.scope,
            "asset_build",
            key=derived_key,
            target_format="asset_build",
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return {**answer, "job_id": submitted.job_id, "cached": False}


@dataclasses.dataclass(frozen=True)
class NodeBuildPlan:
    """Everything core composes for one node's build, before anything runs it: the identity the
    derived key is made of, the provider's opaque options, and where the build lives."""

    answer: dict
    scope: Scope
    store_build: bool
    provider: str
    collection: str
    subject: str
    revision: str
    node: str
    fingerprint: str
    hierarchy_source: str
    capability: str
    options: dict
    exclude_nodes: list
    prefix: str
    derived_key: str

    def conversion_options(self) -> dict:
        """The worker job's ``conversion_options`` (``formats/asset_build.py`` reads them)."""
        return {
            "provider": self.provider,
            "collection": self.collection,
            "subject": self.subject,
            "revision": self.revision,
            "node": self.node,
            "fingerprint": self.fingerprint,
            "hierarchy_source": self.hierarchy_source,
            "capability": self.capability,
            "options": dict(self.options),
            "derived_prefix": self.prefix,
            # Only when there is something to skip: the worker hands it to the builder then
            # (``ada.assets.builders.invoke_builder``), and an empty build travels as before.
            **({"exclude_nodes": self.exclude_nodes} if self.exclude_nodes else {}),
        }

    def build_block(self) -> dict:
        """What a browser build runs from (``ada.assets.wasm_build.run``): the same fields."""
        return {**self.conversion_options(), "exclude_nodes": list(self.exclude_nodes)}


async def plan_node_build(
    ctx: RestContext,
    scope_obj: Scope,
    *,
    asked_provider: str,
    collection: str,
    node: str,
    subject: str,
    revision: str | None = None,
    pool=None,
) -> NodeBuildPlan:
    """Compose one node's build from its published claim (see :func:`submit_node_build`). Reads the
    manifest and the exclusions; writes and enqueues nothing. Raises HTTPException as the route."""
    requested_scope = scope_obj
    scope_obj = await _read_scope(ctx, pool, scope_obj, asked_provider, collection)

    # WHICH PROVIDER'S PUBLISH. One subject can carry publishes from several providers, so a
    # store-backed provider id SELECTS the newest complete revision that provider wrote (an
    # explicit revision it did not write is a 409). ``published`` takes the newest of any.
    selecting = asked_provider if _is_published(asked_provider) else None
    manifest, revision = await _manifest_for_node(ctx, scope_obj, collection, subject, revision, selecting)
    if manifest.delivery != "build":
        raise HTTPException(
            status_code=409,
            detail=(
                f"subject {manifest.subject!r} at {revision} claims delivery {manifest.delivery!r}, "
                f"not 'build' -- a mesh claim is loaded directly and a subject with no claim "
                f"cannot be built"
            ),
        )
    # A LIVE-registered provider is not a store selector, but a build still reads the store: a
    # manifest another provider wrote is worth refusing rather than quietly building against --
    # the caller is acting on a view that has moved.
    if selecting is None and asked_provider != manifest.provider:
        raise HTTPException(
            status_code=409,
            detail=(
                f"subject {manifest.subject!r} at {revision} was produced by provider {manifest.provider!r}, "
                f"not {asked_provider!r}"
            ),
        )
    spec = manifest.build
    if spec is None:  # parse_manifest already refuses this pairing; belt and braces at the route
        raise HTTPException(status_code=502, detail="manifest claims 'build' but carries no build spec")

    # Which hierarchy placed this node. A leaf published against an older collection index and
    # the same leaf re-published against a newer one are two builds, because the node can sit
    # under a different parent -- so the tree the placement came from is part of the identity.
    hierarchy_source = manifest.hierarchy_revision or manifest.revision
    # What the build must leave out (apply-changes.md section 4): descendants with their own newer
    # publish -- the viewer loads those beside the build (``overrides``) -- and descendants a
    # hierarchy patch removed since this revision.
    try:
        exclude_nodes, overrides = await _build_exclusions(ctx, scope_obj, collection, node, manifest, revision)
    except Exception as exc:  # noqa: BLE001 - the covering publish still builds; say why it is whole
        logger.warning("asset build: exclusions of %s/%s@%s not computed: %s", collection, node, revision, exc)
        exclude_nodes, overrides = [], []
    try:
        fingerprint = build_fingerprint(
            options=dict(spec.options),
            fingerprint_inputs=spec.fingerprint_inputs,
            node=node,
            hierarchy_source=hierarchy_source,
            exclude_nodes=exclude_nodes,
        )
        prefix = derived_asset_prefix(
            provider=manifest.provider,
            collection=collection,
            subject=manifest.subject,
            revision=revision,
            node=node,
            fingerprint=fingerprint,
        )
        derived_key = derived_asset_key(
            provider=manifest.provider,
            collection=collection,
            subject=manifest.subject,
            revision=revision,
            node=node,
            fingerprint=fingerprint,
        )
    except BuildError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    answer = {
        "derived_key": derived_key,
        "capability": spec.capability,
        "provider": manifest.provider,
        "subject": manifest.subject,
        "revision": revision,
        "node": node,
        "fingerprint": fingerprint,
        # The descendants this build skips, and of them the ones with their own newer publish,
        # which the viewer loads beside it: ``{node, subject, revision, provider}`` each.
        "exclude_nodes": exclude_nodes,
        "overrides": overrides,
    }
    if scope_obj != requested_scope:
        # Audited against the plugin_jobs.py scope-wire bug (a user scope's
        # wire() raises, and wire_of()'s fallback to prefix() answers a storage
        # key, not a usable ?scope=): safe here, because ``_read_scope`` (via
        # ``resolve_dataset``/``resolve_collection``) only ever redirects to
        # ``PROVIDER_STORE`` -- never to a user scope -- so scope_obj can only
        # differ from requested_scope by being the (singleton, raise-free)
        # provider store.
        answer["scope"] = wire_of(scope_obj)
    return NodeBuildPlan(
        answer=answer,
        scope=scope_obj,
        store_build=scope_obj != requested_scope,
        provider=manifest.provider,
        collection=collection,
        subject=manifest.subject,
        revision=revision,
        node=node,
        fingerprint=fingerprint,
        hierarchy_source=hierarchy_source,
        capability=spec.capability,
        options=dict(spec.options),
        exclude_nodes=list(exclude_nodes),
        prefix=prefix,
        derived_key=derived_key,
    )


#: Largest browser build upload the server reads into memory (the frame: header and files).
_BROWSER_BUILD_MAX_BYTES = int(os.environ.get("ADA_ASSET_BROWSER_BUILD_MAX_BYTES", str(512 * 1024 * 1024)))


@router.post("/scopes/{scope}/assets/build/result")
async def api_asset_build_result(
    scope: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Store a build the BROWSER made (``POST /assets/build`` with ``browser: true``).

    The body is the frame of :mod:`ada.assets.build_upload`: the request (``{provider, collection,
    node, subject?, revision}``, as the build was asked), the summary, and the files it wrote.

    TRUST. The server takes nothing about WHERE the build belongs from the caller: it composes the
    identity again, from the node's own manifest and the exclusions in force now -- exactly what a
    worker job would have been handed -- and refuses (409) an upload whose summary or GLB names
    anything else, or whose files are not plain ``.glb``/``.json`` names under that prefix
    (``check_uploaded_build`` lists every rule). What it cannot re-derive is the geometry itself;
    that part is governed rather than verified:

    * who: anyone who may read the node may build it, as on the worker path; for a granted
      dataset the build lands in the provider store and serves every granted scope;
    * whether at all: the effective execution policy must list ``pyodide`` for ``asset_build`` and
      the capability (403 otherwise) -- an administrator who will not take browser-built geometry
      sets the capability's row (or ``*``) to the worker;
    * never over another build: the first summary at the key wins. An upload for a key that is
      already built is not written (``stored: false``, ``cached: true``); only a worker build with
      an admin's ``force`` replaces a stored one;
    * on the record: an audit row (``asset_build``, done) names the user, and the stored summary
      says ``execution: "browser"``.

    The files are written first and the summary last: readers look for the summary, so a partly
    stored upload is never read as a build.
    """
    length = int(request.headers.get("content-length") or 0)
    if length > _BROWSER_BUILD_MAX_BYTES:
        raise HTTPException(
            status_code=413, detail=f"a browser build upload is at most {_BROWSER_BUILD_MAX_BYTES} bytes"
        )
    body = await request.body()
    if len(body) > _BROWSER_BUILD_MAX_BYTES:
        raise HTTPException(
            status_code=413, detail=f"a browser build upload is at most {_BROWSER_BUILD_MAX_BYTES} bytes"
        )
    try:
        upload = parse_build_upload(body)
    except BuildError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    req = upload.request
    collection = str(req.get("collection") or "")
    node = str(req.get("node") or "")
    if not collection or not node or not req.get("revision"):
        raise HTTPException(status_code=400, detail="the upload's request needs 'collection', 'node' and 'revision'")
    pool = _db_pool(request)
    plan = await plan_node_build(
        ctx,
        scope_obj,
        asked_provider=str(req.get("provider") or PUBLISHED_PROVIDER_ID),
        collection=collection,
        node=node,
        subject=str(req.get("subject") or node),
        revision=str(req["revision"]),
        pool=pool,
    )
    await execution_policy.require_browser_asset_build(pool, user, plan.capability)
    answer = {**plan.answer, "job_id": None}
    answer.setdefault("scope", scope)
    if await ctx.storage.exists(plan.scope, plan.derived_key):
        return JSONResponse({**answer, "cached": True, "stored": False})
    try:
        summary = check_uploaded_build(
            upload,
            provider=plan.provider,
            collection=plan.collection,
            subject=plan.subject,
            revision=plan.revision,
            node=plan.node,
            fingerprint=plan.fingerprint,
            derived_prefix=plan.prefix,
        )
    except BuildError as exc:
        raise HTTPException(status_code=409, detail=f"browser build refused: {exc}") from exc
    for f in upload.files:
        await ctx.storage.put_bytes(plan.scope, f"{plan.prefix}/{f.name}", f.data, content_encoding=f.content_encoding)
    document = {**summary.to_dict(), "execution": "browser"}
    await ctx.storage.put_bytes(
        plan.scope, plan.derived_key, json.dumps(document).encode("utf-8"), content_encoding="gzip"
    )
    await ctx.audit(
        request,
        user,
        plan.scope,
        "asset_build",
        key=plan.derived_key,
        target_format="asset_build",
        status="skipped" if summary.empty else "done",
        error=summary.error if summary.empty else None,
    )
    return JSONResponse({**answer, "cached": False, "stored": True, "glb_key": summary.glb_key or None})


# -- build exclusions -------------------------------------------------------------------------
#
# An element published as its own subject is newer than the level-wide publish that also covers
# it, and a hierarchy patch can delete or move an element the covering publish still holds. A build
# of an ANCESTOR must then skip those subtrees, or its mesh shows the element's old geometry next to
# its new one, or an element that is gone (apply-changes.md section 4).
#
# Which subjects have a newer revision needs the collection's listing. It is folded once and held
# for a few seconds (``ADA_ASSET_COLLECTION_LISTING_TTL_S``), and it is read ONLY for a node that
# has descendants -- a leaf's build never pays for it.
_COLLECTION_LISTING_TTL_S = float(os.environ.get("ADA_ASSET_COLLECTION_LISTING_TTL_S", "10"))
_COLLECTION_LISTINGS: "dict[tuple[str, str], tuple[float, dict]]" = {}


async def _collection_subjects(ctx: RestContext, scope_obj: Scope, collection: str) -> dict:
    """``subject -> SubjectEntry`` of the collection (revisions newest first), briefly cached."""
    ck = (scope_obj.prefix(), collection)
    hit = _COLLECTION_LISTINGS.get(ck)
    if hit is not None and hit[0] > time.monotonic():
        return hit[1]
    keys = await _list_asset_keys(ctx, scope_obj, f"{ASSET_PREFIX}/{collection}/")
    subjects = {s.subject: s for s in fold_listing(keys).subjects(collection)}
    _COLLECTION_LISTINGS[ck] = (time.monotonic() + _COLLECTION_LISTING_TTL_S, subjects)
    return subjects


def _carries_hierarchy(manifest) -> bool:
    return any(
        a.role == "hierarchy" or (a.file or a.key or "").rsplit("/", 1)[-1] == HIERARCHY_FILENAME
        for a in manifest.artefacts
    )


async def _build_exclusions(
    ctx: RestContext, scope_obj: Scope, collection: str, node: str, manifest, revision: str
) -> tuple[list[str], list[dict]]:
    """``(exclude_nodes, overrides)`` for a build of ``node`` covered by ``manifest.subject@revision``.

    THE TREE is the covering subject's own spine at that revision when it carries one, else the
    collection index's newest -- whichever holds ``node`` with something under it -- seen through
    the hierarchy patches in force over it (the tree route's overlay).

    EXCLUDED, as the topmost of each subtree (the builder skips a subtree whole, so naming its
    descendants again would only re-key the build):

    * a descendant in the patched tree whose own newest complete, content-carrying revision
      (delivery ``mesh`` or ``build``) is NEWER than ``revision`` -- revisions are compact UTC
      instants, so newer is lexically greater. These are the ``overrides``
      (``{node, subject, revision, provider}``), which the viewer loads beside the build;
    * a descendant of the published tree that the patched tree no longer has under ``node`` --
      deleted by a patch, or moved out from under it (it is drawn where it hangs now, by its new
      ancestor's build or its own publish). These are only excluded.

    Both empty is the ordinary case, and then the build's fingerprint is what it always was.
    """

    async def trees():  # in the order they are asked
        # The collection index is looked up only when the subject's own spine did not answer: its
        # newest revision is a storage listing, and a bulk load asks this once per node.
        if _carries_hierarchy(manifest):
            yield manifest.subject, revision
        if manifest.subject != collection:
            index_revision = await _latest_complete_revision(ctx, scope_obj, collection, collection)
            if index_revision is not None:
                yield collection, index_revision

    async def exclude(spine: _Spine, view, held: Reservation) -> tuple[list[str], list[dict]] | None:
        base, now = await in_thread(below, spine, view)
        if not base and not now:
            return None
        return await _exclusions_in(ctx, scope_obj, collection, node, manifest.subject, revision, base, now)

    def below(spine: _Spine, view) -> tuple[dict[str, str], dict[str, str]]:
        base = hp.base_descendants(spine, node)
        return base, base if view is None else view.descendants(node)

    async for doc_subject, doc_revision in trees():
        key = asset_key(collection, doc_subject, doc_revision, HIERARCHY_FILENAME)
        tree = _TreeKey(scope_obj, collection, key, doc_subject, doc_revision)
        try:
            found = await _with_tree(ctx, tree, lambda s: _DESCENDANT_BYTES * (1 + s.count_below(node)), exclude)
        except HTTPException as exc:
            if exc.status_code in (413, 503):
                raise  # there, but not read, which says nothing about what is in it
            continue  # no spine at that revision (or one core cannot read): try the next tree
        if found is not None:
            return found
    return [], []


#: What one descendant takes while a build's exclusions are worked out.
_DESCENDANT_BYTES = 600


async def _exclusions_in(
    ctx: RestContext,
    scope_obj: Scope,
    collection: str,
    node: str,
    covering: str,
    revision: str,
    base: dict[str, str],
    now: dict[str, str],
) -> tuple[list[str], list[dict]]:
    """:func:`_build_exclusions` from ``node``'s descendants (with their parents) in the published
    tree, ``base``, and in the patched one, ``now``."""
    gone = {d for d in base if d not in now}

    overrides: dict[str, dict] = {}
    if now:
        subjects = await _collection_subjects(ctx, scope_obj, collection)
        gate = asyncio.Semaphore(_MANIFEST_READ_CONCURRENCY)

        async def newer_content(d: str) -> dict | None:
            entry = subjects.get(d)
            if entry is None or d == covering:
                return None
            for rev in entry.revisions:  # newest first
                if rev.revision <= revision:
                    return None
                if not rev.has_manifest:
                    continue
                try:
                    async with gate:
                        own = await _read_manifest(ctx, scope_obj, collection, d, rev.revision)
                except HTTPException:
                    continue
                if own.delivery in ("mesh", "build"):
                    return {"node": d, "subject": d, "revision": rev.revision, "provider": own.provider}
            return None

        candidates = [d for d in now if d in subjects and subjects[d].revisions[0].revision > revision]
        for found in await asyncio.gather(*(newer_content(d) for d in candidates)):
            if found is not None:
                overrides[found["node"]] = found

    excluded = gone | set(overrides)
    if not excluded:
        return [], []

    def up(d: str) -> str | None:
        return base.get(d) if d in gone else now.get(d)

    def topmost(d: str) -> bool:
        seen = {d}
        cur = up(d)
        while cur is not None and cur != node and cur not in seen:
            if cur in excluded:
                return False
            seen.add(cur)
            cur = up(cur)
        return True

    roots = sorted(d for d in excluded if topmost(d))
    return roots, [overrides[d] for d in roots if d in overrides]


@router.post("/scopes/{scope}/assets/publish")
async def api_asset_publish(
    body: dict,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Publish staged blobs. Body: ``{provider, staging_id | staged, collection?, options?,
    dry_run?, replace?}``.

    The provider DERIVES and core WRITES (``ada.assets.publish``), which is what makes the owner
    gate and the manifests-last ordering properties of the store rather than habits of each
    provider. Authorship is stamped HERE, from the same authenticated caller the audit row uses:
    a provider that returned ``change.published_by`` is refused by name.

    ``staging_id`` is the ordinary case -- everything under ``assets/_staging/<id>/`` is handed
    to the provider by role (its filename), which is why staging survives a reload: the keys are
    in the store, not in a browser's memory (see ``GET /assets/staging``).

    PROVIDER DATA IS PUBLISHED IN THE PROVIDER STORE, BY AN ADMIN. A ``provider`` a live plugin
    spec advertises as its ``asset_provider_id`` (or listed in ``ADA_STORE_PROVIDERS``) is provider
    data: the publish is refused (403) for anyone but an admin, whatever scope the path names, and
    runs in the store -- staging read there, job there -- and the answer says ``scope:
    "providers"``, where its summary is read. The built-in ``published`` provider (user uploads)
    and any provider nobody advertises publish into the path's scope, as before.
    """
    provider = str(body.get("provider") or "")
    if not provider:
        raise HTTPException(
            status_code=400, detail="'provider' is required: it names whose format the staged bytes are in"
        )
    ctx.jobs.require("asset_publish")

    store = await is_store_provider(ctx, provider)
    if store:
        if not getattr(user, "is_admin", False):
            raise HTTPException(
                status_code=403,
                detail=(
                    f"{provider!r} publishes provider data, which is an admin operation: it lands once in the "
                    "provider store and scopes read it through the grants an admin gives them"
                ),
            )
        scope_obj = PROVIDER_STORE

    staged: dict[str, str] = {}
    staging_id = body.get("staging_id")
    if staging_id:
        staged = await staged_by_role(ctx, scope_obj, str(staging_id))
    else:
        raw = body.get("staged") or {}
        if not isinstance(raw, dict) or not raw:
            raise HTTPException(status_code=400, detail="one of 'staging_id' or a non-empty 'staged' map is required")
        for role, key in raw.items():
            key = str(key)
            # A staged key must BE staged: publishing "from" an arbitrary key in the scope would
            # let a caller re-derive over blobs it never uploaded, and the grammar reserves
            # `_staging/` for exactly this handover.
            if not key.startswith(f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"):
                raise HTTPException(
                    status_code=400,
                    detail=f"staged key {key!r} is outside {ASSET_PREFIX}/{STAGING_SEGMENT}/",
                )
            staged[str(role)] = key

    dry_run = bool(body.get("dry_run"))
    job_id, derived_key = await submit_asset_publish(
        ctx,
        scope_obj,
        provider=provider,
        staged=staged,
        user=user,
        request=request,
        collection=body.get("collection"),
        options=body.get("options") or {},
        dry_run=dry_run,
        replace=bool(body.get("replace")),
    )
    answer = {"job_id": job_id, "derived_key": derived_key, "dry_run": dry_run}
    if store:
        answer["scope"] = PROVIDER_STORE_WIRE
    return JSONResponse(answer)


async def staged_by_role(ctx: RestContext, scope_obj: Scope, staging_id: str) -> dict[str, str]:
    """Everything under ``assets/_staging/<id>/``, by role (its filename). 404 when empty."""
    prefix = staged_prefix(staging_id)
    staged = {e.key[len(prefix) :]: e.key for e in await ctx.storage.list_prefix(scope_obj, prefix)}
    if not staged:
        raise HTTPException(status_code=404, detail=f"nothing staged under {prefix}")
    return staged


async def submit_asset_publish(
    ctx: RestContext,
    scope_obj: Scope,
    *,
    provider: str,
    staged: dict[str, str],
    user,
    request: Request | None = None,
    collection: str | None = None,
    options: dict | None = None,
    dry_run: bool = False,
    replace: bool = False,
) -> tuple[str, str]:
    """Submit one ``asset_publish`` job; ``(job_id, derived_key)``. The route above and a provider
    sweep (``routes/asset_sweeps.py``) both publish through here, so authorship is stamped the
    same way for a click and for a scheduled firing. Authorisation is the caller's, and so is the
    scope: the job runs in ``scope_obj`` and reads ``staged`` there, so a caller publishing provider
    data passes the provider store (``provider_store.PROVIDER_STORE``) -- as the route above and a
    sweep do -- and nothing here redirects behind its back."""
    derived_key = f"_derived/assets/_publish/{provider}/{uuid.uuid4().hex[:16]}/summary.json"
    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=f"_synthetic/asset_publish/{provider}/{sorted(staged.values())[0]}",
            target_format="asset_publish",
            scope=scope_obj,
            feature="asset_publish",
            derived_key=derived_key,
            conversion_options={
                "provider": provider,
                "staged": staged,
                "collection": collection,
                "options": options or {},
                "dry_run": dry_run,
                "replace": replace,
                # Decision 6's three trust levels: this is the CORE-STAMPED one, taken from the
                # authenticated caller and never from the request body.
                "published_by_id": getattr(user, "sub", None) or getattr(user, "id", None) or "unknown",
                "published_by_display": getattr(user, "display_name", None) or getattr(user, "email", None),
                "published_via": _published_via(user),
            },
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            scope_obj,
            "asset_publish",
            key=derived_key,
            target_format="asset_publish",
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return submitted.job_id, derived_key


@router.get("/scopes/{scope}/assets/staging")
async def api_asset_staging(
    request: Request,
    classify: bool = False,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    _admin: User = Depends(auth_module.require_admin),
) -> JSONResponse:
    """What is staged and not yet published, grouped by staging id.

    STAGING RECOVERY IS A LISTING, not a session. An upload that finished and a publish that was
    never started leave bytes in the scope with nobody's browser remembering them; without this
    the only trace is a prefix nothing lists, and the user re-uploads a file that is already
    there. The store is the memory.

    AN ADMIN'S, as are its delete and the raw file listing (``/assets/files``): the Sources tab
    shows staging and files to an admin only (``sourcesTabAccess``), and the API says the same --
    a member reads what is published and granted, not a scope's raw bytes. 403 otherwise.

    ``?classify=1`` adds each group's ``class`` (``publishable`` / ``orphaned`` / ``in_use``), the
    ``reason``, its ``newest`` write and the export it belongs to (``staging_report``), and a
    ``totals`` block of bytes and counts per class -- what the Sources tab's staging view shows.
    """
    prefix = f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"
    entries = await ctx.storage.list_prefix(scope_obj, prefix)
    staged: dict[str, dict] = {}
    for entry in entries:
        rest = entry.key[len(prefix) :]
        staging_id, _, filename = rest.partition("/")
        if not staging_id or not filename:
            continue
        group = staged.setdefault(staging_id, {"staging_id": staging_id, "files": [], "size": 0})
        group["files"].append({"file": filename, "key": entry.key, "size": getattr(entry, "size", None)})
        group["size"] += getattr(entry, "size", 0) or 0
    if not classify:
        return JSONResponse({"staged": [staged[k] for k in sorted(staged)]})
    from ..staging_report import staging_report

    pool = getattr(request.app.state, "db_pool", None)
    report = {r["staging_id"]: r for r in await staging_report(pool, ctx.storage, scope_obj)}
    totals: dict[str, dict] = {}
    rows = []
    for sid in sorted(staged, key=lambda s: (report.get(s) or {}).get("newest") or "", reverse=True):
        r = report.get(sid) or {}
        row = {
            **staged[sid],
            **{k: r.get(k) for k in ("class", "reason", "newest", "collection", "target", "produced_at")},
        }
        rows.append(row)
        t = totals.setdefault(row["class"] or "unknown", {"groups": 0, "bytes": 0})
        t["groups"] += 1
        t["bytes"] += row["size"]
    return JSONResponse({"staged": rows, "totals": totals})


@router.delete("/scopes/{scope}/assets/staging")
async def api_asset_staging_delete(
    request: Request,
    staging_id: str | None = None,
    only: str | None = None,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.require_admin),
) -> JSONResponse:
    """Delete what is staged and not yet published: everything, or one ``staging_id``, or -- with
    ``only=orphaned`` -- every group classified orphaned RIGHT NOW (``staging_report``: no export
    names it, or a newer export exists), never a publishable or in-use one. Nothing references
    staging, so this never touches a published revision. Batched, so clearing thousands of files is
    a few backend calls; ``failed`` lists the keys that remain."""
    if staging_id is not None and (not staging_id or "/" in staging_id or staging_id in (".", "..")):
        raise HTTPException(status_code=400, detail=f"{staging_id!r} is not a staging id")
    if only is not None and only != "orphaned":
        raise HTTPException(status_code=400, detail="'only' is 'orphaned' or absent")
    if only is not None:
        from ..staging_report import staging_report

        pool = getattr(request.app.state, "db_pool", None)
        orphaned = {
            r["staging_id"] for r in await staging_report(pool, ctx.storage, scope_obj) if r["class"] == "orphaned"
        }
        if staging_id is not None:
            orphaned &= {staging_id}
        prefix = f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"
        keys = [
            e.key
            for e in await ctx.storage.list_prefix(scope_obj, prefix)
            if e.key[len(prefix) :].partition("/")[0] in orphaned
        ]
        failed = await ctx.storage.delete_many(scope_obj, keys) if keys else []
        await ctx.audit(
            request,
            user,
            scope_obj,
            "asset_staging_delete",
            key=f"{prefix}?only=orphaned",
            status="error" if failed else "done",
        )
        return JSONResponse(
            {"ok": not failed, "deleted": len(keys) - len(failed), "groups": len(orphaned), "failed": failed}
        )
    prefix = staged_prefix(staging_id) if staging_id else f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"
    keys = [e.key for e in await ctx.storage.list_prefix(scope_obj, prefix)]
    failed = await ctx.storage.delete_many(scope_obj, keys) if keys else []
    await ctx.audit(request, user, scope_obj, "asset_staging_delete", key=prefix, status="error" if failed else "done")
    return JSONResponse({"ok": not failed, "deleted": len(keys) - len(failed), "failed": failed})


def _classify_asset_file(key: str) -> dict | None:
    """What an asset-area key IS: a published file, a staged one, or a cached build.

    Three areas, three different answers to "may this one file go":
      published  ``assets/<collection>/<subject>/<revision>/<file>`` -- NOT on its own: a revision's
                 manifest names its files, and one missing is a publish that lists and badges like
                 a working one and fails at load. It goes with its revision (the unpublish route).
      staged     ``assets/_staging/<id>/<file>`` -- yes: nothing references staging.
      derived    ``_derived/assets/<provider>/<collection>/<subject>/<revision>/<node>/<fp>/<file>``
                 -- yes: a cached build, made again on the next load that asks for it.
      patch      ``assets/<collection>/_patches/<kind>/<seq>.json`` -- NOT on its own: the tree is
                 read through every patch in order, and one missing silently undoes a change. A
                 newer full publish supersedes it, and the prune drops it then.
    """
    if key.startswith(f"{ASSET_PREFIX}/{STAGING_SEGMENT}/"):
        staging_id, _, filename = key[len(f"{ASSET_PREFIX}/{STAGING_SEGMENT}/") :].partition("/")
        if staging_id and filename:
            return {"area": "staged", "staging_id": staging_id, "file": filename}
        return None
    if hp.is_patch_key(key):
        # A collection's hierarchy patch: state the tree is read through, not a file of any one
        # revision. It goes when a newer full publish supersedes it (``prune_superseded_...``).
        collection, _, rest = key[len(ASSET_PREFIX) + 1 :].partition("/")
        kind, _, filename = rest[len(hp.PATCHES_SEGMENT) + 1 :].partition("/")
        if collection and kind and filename:
            return {"area": "patch", "kind": f"{kind}-patch", "collection": collection, "file": filename}
        return None
    if key.startswith(f"{ASSET_PREFIX}/"):
        parts = key[len(ASSET_PREFIX) + 1 :].split("/", 3)
        if len(parts) == 4 and all(parts):
            collection, subject, revision, filename = parts
            return {
                "area": "published",
                "collection": collection,
                "subject": subject,
                "revision": revision,
                "file": filename,
            }
        return None
    if key.startswith(f"{DERIVED_ASSET_PREFIX}/_publish/"):
        # A publish job's outcome summary: what a request reads back once the job is done.
        provider, _, rest = key[len(f"{DERIVED_ASSET_PREFIX}/_publish/") :].partition("/")
        job, _, filename = rest.partition("/")
        if provider and job and filename:
            return {"area": "derived", "kind": "publish-summary", "provider": provider, "job": job, "file": filename}
        return None
    if key.startswith(f"{_ROLLUP_PREFIX}/"):
        # A collection's geometry roll-up: derived from the whole collection rather than one
        # source, so no source owns it; a newer listing replaces it (see api_asset_geometry).
        collection, _, filename = key[len(f"{_ROLLUP_PREFIX}/") :].partition("/")
        if collection and filename:
            return {"area": "derived", "kind": "geometry-rollup", "collection": collection, "file": filename}
        return None
    if key.startswith(f"{DERIVED_ASSET_PREFIX}/"):
        parts = key[len(DERIVED_ASSET_PREFIX) + 1 :].split("/", 6)
        if len(parts) == 7 and all(parts):
            provider, collection, subject, revision, node, fingerprint, filename = parts
            return {
                "area": "derived",
                "kind": "build",
                "provider": provider,
                "collection": collection,
                "subject": subject,
                "revision": revision,
                "node": None if node == "all" else node,
                "fingerprint": fingerprint,
                "file": filename,
            }
    return None


@router.get("/scopes/{scope}/assets/files")
async def api_asset_files(
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    _admin: User = Depends(auth_module.require_admin),
) -> JSONResponse:
    """Every file in this scope's asset areas -- published, staged and cached builds -- with size
    and time, each classified (see :func:`_classify_asset_file`). What a "manage files" view lists;
    a key that fits no area's grammar is reported under ``unrecognised`` rather than dropped."""
    files: list[dict] = []
    unrecognised: list[dict] = []
    for prefix in (f"{ASSET_PREFIX}/", f"{DERIVED_ASSET_PREFIX}/"):
        for entry in await ctx.storage.list_prefix(scope_obj, prefix):
            row = {
                "key": entry.key,
                "size": getattr(entry, "size", 0) or 0,
                "last_modified": getattr(entry, "last_modified", None),
            }
            kind = _classify_asset_file(entry.key)
            if kind is None:
                unrecognised.append(row)
            else:
                files.append({**row, **kind})
    totals: dict[str, dict] = {}
    for f in files:
        t = totals.setdefault(f["area"], {"files": 0, "size": 0})
        t["files"] += 1
        t["size"] += f["size"]
    return JSONResponse({"files": files, "unrecognised": unrecognised, "totals": totals})


@router.delete("/scopes/{scope}/assets/files")
async def api_asset_file_delete(
    key: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.require_admin),
) -> JSONResponse:
    """Delete ONE staged file or cached-build file. A published file is refused with 409 naming the
    revision it belongs to: it goes only with that revision, through the unpublish route, which
    also refuses while another manifest still names it."""
    kind = _classify_asset_file(key)
    if kind is None:
        raise HTTPException(status_code=400, detail=f"{key!r} is not in an asset area")
    if kind["area"] == "published":
        return JSONResponse(
            {
                "ok": False,
                "reason": (
                    f"{key} belongs to the published revision {kind['collection']}/{kind['subject']}@"
                    f"{kind['revision']}; a published file goes with its revision -- unpublish that"
                ),
                **kind,
            },
            status_code=409,
        )
    if kind["area"] == "patch":
        return JSONResponse(
            {
                "ok": False,
                "reason": (
                    f"{key} is a {kind['kind']} of collection {kind['collection']}: the tree is read through every "
                    f"patch in order, so one goes only when a newer full publish supersedes it"
                ),
                **kind,
            },
            status_code=409,
        )
    if not await ctx.storage.exists(scope_obj, key):
        raise HTTPException(status_code=404, detail=f"no file {key!r} in this scope")
    await ctx.storage.delete(scope_obj, key)
    await ctx.audit(request, user, scope_obj, "asset_file_delete", key=key, status="done")
    return JSONResponse({"ok": True, "deleted": [key], **kind})


# --- sources: one publish, and everything derived from it -----------------------------------------
#
# What a person manages is not files but SOURCES: one provider publishing into one collection at one
# revision -- an exported model file, a provider's project tree. Everything else is derived from one of
# them: the per-subject hierarchies, attributes and manifests the publish wrote, the builds made
# from it, the publish job's own summary. A source is listed as one entry and deleted as one, and
# what was derived from it goes with it -- a derived file whose source is gone is only a way to
# show something that is no longer there.


async def _publish_sources(ctx: RestContext, scope_obj: Scope) -> tuple[dict, list]:
    """``{(collection, revision, provider): group}`` over every published revision, and the derived
    files no remaining source claims (``orphans``).

    A group is ``{subjects, published: [FileEntry], derived: [FileEntry], manifests: {subject: m}}``.
    The provider is read off each subject-revision's manifest; a revision folder with no manifest
    (a publish that died partway) is grouped under provider ``"?"``.
    """
    groups: dict[tuple[str, str, str], dict] = {}
    by_revision: dict[tuple[str, str, str], list] = {}
    for entry in await ctx.storage.list_prefix(scope_obj, f"{ASSET_PREFIX}/"):
        kind = _classify_asset_file(entry.key)
        if kind and kind["area"] == "published":
            by_revision.setdefault((kind["collection"], kind["subject"], kind["revision"]), []).append(entry)

    # BOUNDED, like every other manifest fold in this module. Unbounded, this was one concurrent GET
    # per published (collection, subject, revision) -- ~6,900 in a scope a few tree sweeps had filled
    # -- and the storage client opens a NEW connection for every request it cannot serve from an idle
    # one, so a single "Sources" load opened thousands of sockets at once. The object store ran out of
    # file descriptors and stopped serving everyone; the survivors sat idle in the client's pool until
    # its idle timeout closed them, a thousand TIME_WAITs a minute on the API side.
    gate = asyncio.Semaphore(_MANIFEST_READ_CONCURRENCY)

    async def _manifest(coll: str, subject: str, rev: str):
        try:
            async with gate:
                raw = await ctx.storage.get_bytes(scope_obj, asset_key(coll, subject, rev, MANIFEST_FILENAME))
            return parse_manifest(raw)
        except Exception:  # noqa: BLE001 - absent or unreadable: grouped as unknown, not dropped
            return None

    keys = list(by_revision)
    manifests = await asyncio.gather(*(_manifest(*k) for k in keys))
    for (coll, subject, rev), manifest in zip(keys, manifests):
        provider = manifest.provider if manifest is not None else "?"
        g = groups.setdefault(
            (coll, rev, provider), {"subjects": set(), "published": [], "derived": [], "manifests": {}}
        )
        g["subjects"].add(subject)
        g["published"].extend(by_revision[(coll, subject, rev)])
        if manifest is not None:
            g["manifests"][subject] = manifest

    orphans: list = []
    summaries: list = []
    for entry in await ctx.storage.list_prefix(scope_obj, f"{DERIVED_ASSET_PREFIX}/"):
        kind = _classify_asset_file(entry.key)
        if not kind:
            orphans.append(entry)
        elif kind.get("kind") == "publish-summary":
            summaries.append((entry, kind))
        elif kind.get("kind") == "geometry-rollup":
            continue  # a cache over the whole collection, not derived from any one source
        else:
            g = groups.get((kind["collection"], kind["revision"], kind["provider"]))
            if g is not None and kind["subject"] in g["subjects"]:
                g["derived"].append(entry)
            else:
                orphans.append(entry)

    # A publish job's summary says which collection and revision it wrote; read it to link it.
    async def _summary(entry):
        try:
            # Same gate: one summary per publish job ever run, so this grows with every sweep.
            async with gate:
                raw = await ctx.storage.get_bytes(scope_obj, entry.key)
            # Derived JSON is gzip-at-rest.
            doc = json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)
            return doc if isinstance(doc, dict) else None
        except Exception:  # noqa: BLE001
            return None

    docs = await asyncio.gather(*(_summary(e) for e, _ in summaries))
    for (entry, kind), doc in zip(summaries, docs):
        g = groups.get(
            (str((doc or {}).get("collection") or ""), str((doc or {}).get("revision") or ""), kind["provider"])
        )
        (g["derived"] if g is not None else orphans).append(entry)
    return groups, orphans


def _source_label(collection: str, provider: str, group: dict) -> str:
    """What the entry is called: the source file(s) the publish stored, else what it is -- a
    project tree when it wrote the collection's own index (``tree-<provider>``)."""
    stored = sorted(
        {
            (a.key or a.file or "").rsplit("/", 1)[-1]
            for m in group["manifests"].values()
            for a in m.artefacts
            if a.role in ("source", "tree-source") and (a.key or a.file)
        }
    )
    if stored:
        return ", ".join(stored)
    if collection in group["subjects"]:
        return f"tree-{provider}"
    return f"{provider}-publish"


def _source_row(collection: str, revision: str, provider: str, group: dict) -> dict:
    published = group["published"]
    derived = group["derived"]
    return {
        "collection": collection,
        "revision": revision,
        "provider": provider,
        "label": _source_label(collection, provider, group),
        "subjects": len(group["subjects"]),
        "size": sum(getattr(e, "size", 0) or 0 for e in published),
        "derived_files": len(published) + len(derived),
        "derived_size": sum(getattr(e, "size", 0) or 0 for e in published + derived),
        "last_modified": max((getattr(e, "last_modified", None) or "" for e in published), default="") or None,
    }


@router.get("/scopes/{scope}/assets/sources")
async def api_asset_sources(
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Every source in this scope (one per publish), with how much is derived from it, plus the
    derived files whose source is gone (``orphans``) -- which should not exist, and are listed so
    they can be removed."""
    groups, orphans = await _publish_sources(ctx, scope_obj)
    sources = [_source_row(c, r, p, g) for (c, r, p), g in groups.items()]
    sources.sort(key=lambda s: (s["collection"], s["revision"]), reverse=True)
    return JSONResponse(
        {
            "sources": sources,
            "orphans": [{"key": e.key, "size": getattr(e, "size", 0) or 0} for e in orphans],
        }
    )


@router.get("/scopes/{scope}/assets/sources/{collection}/{revision}")
async def api_asset_source_files(
    collection: str,
    revision: str,
    provider: str,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """One source's files: what it published and what was derived from it."""
    groups, _ = await _publish_sources(ctx, scope_obj)
    group = groups.get((collection, revision, provider))
    if group is None:
        raise HTTPException(status_code=404, detail=f"no source {provider} {collection}@{revision} in this scope")

    def rows(entries: list) -> list[dict]:
        return [{"key": e.key, "size": getattr(e, "size", 0) or 0} for e in sorted(entries, key=lambda e: e.key)]

    return JSONResponse(
        {
            **_source_row(collection, revision, provider, group),
            "published": rows(group["published"]),
            "derived": rows(group["derived"]),
        }
    )


@router.delete("/scopes/{scope}/assets/sources/{collection}/{revision}")
async def api_asset_source_delete(
    collection: str,
    revision: str,
    provider: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Delete one source and EVERYTHING derived from it: every subject it published at this revision
    (manifests first, so a part-done delete reads as unpublished rather than broken), then its
    cached builds and job summaries.

    Refused (409, naming them) while a manifest of ANOTHER source still references one of its files:
    deleting it would leave that one listing and badging like a working asset that fails at load.
    """
    groups, _ = await _publish_sources(ctx, scope_obj)
    group = groups.get((collection, revision, provider))
    if group is None:
        raise HTTPException(status_code=404, detail=f"no source {provider} {collection}@{revision} in this scope")
    targets = {e.key for e in group["published"]}

    holders: set[str] = set()
    for (c, r, p), other in groups.items():
        if (c, r, p) == (collection, revision, provider):
            continue
        for subject, manifest in other["manifests"].items():
            if any((a.key or "") in targets for a in manifest.artefacts):
                holders.add(f"{p} {c}/{subject}@{r}")
    if holders:
        return JSONResponse(
            {
                "ok": False,
                "reason": f"{len(holders)} other publish(es) still reference files of this source "
                f"(e.g. {sorted(holders)[0]}); delete those first",
                "held_by": sorted(holders),
            },
            status_code=409,
        )

    manifests_first = sorted(k for k in targets if k.endswith("/" + MANIFEST_FILENAME))
    ordered = manifests_first + sorted(targets - set(manifests_first)) + sorted(e.key for e in group["derived"])
    deleted: list[str] = []
    errors: dict[str, str] = {}
    for key in ordered:
        try:
            await ctx.storage.delete(scope_obj, key)
            deleted.append(key)
        except Exception as exc:  # noqa: BLE001 - one key's failure is not the others'
            errors[key] = str(exc)
    await ctx.audit(
        request,
        user,
        scope_obj,
        "asset_source_delete",
        key=f"{ASSET_PREFIX}/{collection}/*/{revision}/ ({provider})",
        status="error" if errors else "done",
    )
    return JSONResponse({"ok": not errors, "deleted": deleted, "errors": errors})


@router.delete("/scopes/{scope}/assets/{collection}/{subject}/{revision}")
async def api_asset_unpublish(
    collection: str,
    subject: str,
    revision: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Unpublish one subject-revision, refusing while another manifest still names its blobs.

    The refcount check the prior art left as "the publisher's obligation" (Decision 3), moved to
    the route: an obligation every publisher must remember is one that will eventually be
    forgotten, and what it costs is a manifest pointing at a deleted blob -- an asset that lists,
    resolves and badges like a working one and fails only at load.

    Answers ``{deleted, kept, reason}``: a refusal is a 409 whose reason names who is holding it.

    A subject must be a subject: ``_patches`` (core's, in the subject position) is refused, or
    ``DELETE .../_patches/hierarchy`` would wipe the collection's hierarchy patches as a "revision".
    """
    if not is_valid_segment(collection) or not is_valid_segment(subject):
        raise HTTPException(status_code=400, detail=f"invalid collection or subject {collection!r}/{subject!r}")
    try:
        keys = await _list_asset_keys(ctx, scope_obj, f"{ASSET_PREFIX}/{collection}/")
    except (FileNotFoundError, KeyError):
        keys = []
    manifests: dict[str, bytes] = {}
    for key in keys:
        if key.rsplit("/", 1)[-1] != MANIFEST_FILENAME:
            continue
        try:
            manifests[key] = await ctx.storage.get_bytes(scope_obj, key)
        except (FileNotFoundError, KeyError):
            continue

    plan = plan_unpublish(
        collection=collection,
        subject=subject,
        revision=revision,
        collection_keys=keys,
        manifest_bytes=manifests,
    )
    if plan.refused:
        status = 404 if not plan.kept and not plan.held_by else 409
        return JSONResponse({**plan.to_dict(), "ok": False}, status_code=status)

    deleted: list[str] = []
    errors: dict[str, str] = {}
    for key in plan.deleted:
        try:
            await ctx.storage.delete(scope_obj, key)
            deleted.append(key)
        except Exception as exc:  # noqa: BLE001 - one key's failure is not the others'
            errors[key] = str(exc)
    await ctx.audit(
        request,
        user,
        scope_obj,
        "asset_unpublish",
        key=f"{ASSET_PREFIX}/{collection}/{subject}/{revision}/",
        status="error" if errors else "done",
    )
    return JSONResponse({**plan.to_dict(), "deleted": deleted, "errors": errors, "ok": not errors})


def _published_via(user: object) -> str:
    """``user`` or ``service`` -- Decision 6's first two trust levels, told apart by WHO CALLED.

    A scheduled firing, a mirror and a worker with no human in the path all arrive as the
    deployment's own identity (``SystemUser``, ``sub == "system"``), and recording those as a
    user publish would put a person's name on a revision nobody pushed. The distinction is read
    from the authenticated principal rather than from anything in the request body, for the same
    reason ``published_by`` is: a caller that could state it could also misstate it.
    """
    return "service" if getattr(user, "sub", None) == "system" else "user"


# --- helpers -------------------------------------------------------------------------------------

# Bounded fan-out for the manifest fold: enough to hide per-object latency, few enough that one
# index request cannot monopolise the storage client.
_MANIFEST_READ_CONCURRENCY = 16


async def _fold_manifest_summaries(ctx: RestContext, scope: Scope, collection: str, body: dict) -> None:
    """Attach ``manifest`` (or ``manifest_error``) to every revision entry that has one.

    A manifest that cannot be read is reported on its revision, never dropped: the revision is
    still listed, and the tab has to be able to say why it cannot badge it.
    """
    gate = asyncio.Semaphore(_MANIFEST_READ_CONCURRENCY)

    async def one(subject: str, rev: dict) -> None:
        key = asset_key(collection, subject, rev["revision"], MANIFEST_FILENAME)
        async with gate:
            try:
                raw = await ctx.storage.get_bytes(scope, key)
            except (FileNotFoundError, KeyError):
                rev["manifest_error"] = f"listed but not readable: {key}"
                return
        try:
            rev["manifest"] = manifest_summary(parse_manifest(raw))
        except ManifestError as exc:
            rev["manifest_error"] = str(exc)

    await asyncio.gather(
        *(
            one(entry["subject"], rev)
            for entry in body["collections"].get(collection, [])
            for rev in entry["revisions"]
            if MANIFEST_FILENAME in rev["files"]
        )
    )


def _selecting_provider(provider: str | None) -> str | None:
    """The provider a store-backed read must SELECT by, or ``None`` for "any provider".

    ``published`` is the provider-agnostic sentinel: newest complete revision, whoever wrote it.
    Any other id names whose publish the caller wants, because one subject can carry publishes
    from several providers (the key grammar has no provider segment).
    """
    if not provider or provider == PUBLISHED_PROVIDER_ID:
        return None
    return provider


async def _read_manifest(ctx: RestContext, scope: Scope, collection: str, subject: str, revision: str):
    key = asset_key(collection, subject, revision, MANIFEST_FILENAME)
    try:
        raw = await ctx.storage.get_bytes(scope, key)
    except (FileNotFoundError, KeyError) as exc:
        raise HTTPException(status_code=404, detail=f"no {MANIFEST_FILENAME} at {key}") from exc
    try:
        return parse_manifest(raw)
    except ManifestError as exc:
        raise HTTPException(status_code=502, detail=f"{key}: {exc}") from exc


async def _manifest_for_node(
    ctx: RestContext,
    scope: Scope,
    collection: str,
    node: str,
    revision: str | None,
    provider: str | None = None,
):
    """The manifest that speaks for ``node``, and the revision it was read at.

    One reader for the delivery claim, the build request and the attributes, so they cannot
    disagree about which revision a node resolves to -- a build keyed on one revision while the
    claim shown came from another is exactly the inconsistency the single-resolution discipline
    exists to stop.

    ``provider`` (anything but ``published``) SELECTS: the newest complete revision whose manifest
    names that provider. An explicit ``revision`` written by another provider is a 409 -- the
    caller is acting on a view that has moved -- and a subject that provider never published is a
    404 naming it.
    """
    wanted = _selecting_provider(provider)
    if wanted is None:
        revision = revision or await _latest_complete_revision(ctx, scope, collection, node)
        if revision is None:
            raise HTTPException(status_code=404, detail=f"no published revision for node {node!r}")
        return await _read_manifest(ctx, scope, collection, node, revision), revision

    if revision:
        manifest = await _read_manifest(ctx, scope, collection, node, revision)
        if manifest.provider != wanted:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"subject {node!r} at {revision} was produced by provider {manifest.provider!r}, not {wanted!r}"
                ),
            )
        return manifest, revision

    for candidate in await _complete_revisions(ctx, scope, collection, node):
        try:
            manifest = await _read_manifest(ctx, scope, collection, node, candidate)
        except HTTPException:
            # A manifest core cannot read says nothing about who wrote it; an older revision of
            # the wanted provider is still a valid answer.
            continue
        if manifest.provider == wanted:
            return manifest, candidate
    raise HTTPException(
        status_code=404,
        detail=f"no published revision of subject {node!r} in {collection!r} by provider {wanted!r}",
    )


async def _complete_revisions(ctx: RestContext, scope: Scope, collection: str, subject: str) -> list[str]:
    """Every revision of ``subject`` that HAS a manifest, newest first."""
    keys = await _list_asset_keys(ctx, scope, f"{ASSET_PREFIX}/{collection}/{subject}/")
    entry = fold_listing(keys).subject(collection, subject)
    if entry is None:
        return []
    return [r.revision for r in entry.revisions if r.has_manifest]


async def _latest_complete_revision(ctx: RestContext, scope: Scope, collection: str, subject: str) -> str | None:
    """Newest revision that actually HAS a manifest.

    Manifests are written last, so a newer manifest-less revision is a half-written publish and
    must not shadow the last good one.
    """
    keys = await _list_asset_keys(ctx, scope, f"{ASSET_PREFIX}/{collection}/{subject}/")
    entry = fold_listing(keys).subject(collection, subject)
    if entry is None:
        return None
    complete = entry.latest_complete
    return complete.revision if complete is not None else None


async def _live_hierarchy(provider: str, scope: Scope, collection: str, root: str | None, depth: int):
    try:
        return await asyncio.to_thread(
            lambda: asset_provider(provider).hierarchy(scope, collection, root=root, depth=depth)
        )
    except AssetProviderError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


def _slice_to_dict(slice_, rows=None) -> dict:
    """``rows`` narrows the body to a subset of the slice's rows (one level of a cached spine)."""
    return {
        "schema": slice_.schema,
        "provider": slice_.provider,
        "collection": slice_.collection,
        "root": slice_.root,
        "produced_at": slice_.produced_at,
        "depth": slice_.depth,
        "cols": list(slice_.cols),
        "rows": [list(r) for r in (slice_.rows if rows is None else rows)],
        # The provider's drawing suggestion rides through untouched (additive at hierarchy@1).
        **({"view": dict(slice_.view)} if getattr(slice_, "view", None) else {}),
    }


def _claim_to_dict(claim) -> dict:
    if isinstance(claim, MeshDelivery):
        return {
            "kind": "mesh",
            "url": claim.url,
            "headers": dict(claim.headers),
            "source_up_axis": claim.source_up_axis,
            "revision": claim.revision,
        }
    if isinstance(claim, BuildDelivery):
        return {
            "kind": "build",
            "capability": claim.capability,
            "options": dict(claim.options),
            "fingerprint_inputs": list(claim.fingerprint_inputs),
            "revision": claim.revision,
        }
    raise HTTPException(status_code=502, detail=f"provider returned an unknown delivery claim {type(claim).__name__}")
