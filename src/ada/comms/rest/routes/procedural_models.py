"""Procedural cell-model routes: ``/api/scopes/{scope}/procedural-models*``
and ``procedural-templates`` — the viewer cellbuilder's document CRUD, the
compile / preview / export / import job enqueues, the compile-log and take-off
readers, and the catalog ``sync``/``resync`` writers that live under the same
path prefix.

One postgres row per model, or - on a server with no database (a local
viewer) - one ``_procedural/<id>/model.json`` in the scope's storage
(:mod:`..procedural_store`); the doc (spaces/equipments/openings as
ada.topology pydantic dumps) is the single source of truth. Commit and
compile are separate: PUT bumps the revision under optimistic
concurrency, POST /compile enqueues a procedural_build worker job whose
GLB overwrites the model's ONE stored compile,
_procedural/{id}/compiled{_detail}{.det}.glb (hidden from file listings),
with a .meta.json sidecar naming the doc hash / revision it was compiled from.
A browser-built compile stores itself there too (PUT .../compiled).

Included by ``create_app`` right after the catalog-listing router
(``routes/plugins.py``): the fixed-segment ``procedural-models/<catalog>``
listings must register before ``procedural-models/{model_id}``. Extracted
from ``create_app``; see ``routes/__init__`` for the pattern.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, PlainTextResponse

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from ..auth import User
from ..catalog_store import CatalogStore, DbCatalogStore
from ..job_transport import JobRequest, JobTransport
from ..procedural import (
    procedural_build_job_key,
    procedural_detail_job_key,
    procedural_export_model_job_key,
    procedural_export_xlsx_job_key,
    procedural_import_job_key,
    procedural_preview_job_key,
    procedural_relocations_job_key,
)
from ..procedural_store import ProceduralStore
from ..queue import JobQueue
from ..scope import Scope
from ..storage import Storage
from .deps import (
    DIRECT_UPLOAD_THRESHOLD_BYTES,
    RestContext,
    advertised_engine_capability,
    live_worker_specs,
    rest_context,
    scope_from_path,
    scope_of_upload,
)

router = APIRouter()


def model_store(request: Request, ctx: RestContext) -> ProceduralStore:
    """Where this server keeps procedural models: postgres, or storage files when it
    has neither a database nor a queue (a local viewer), see :mod:`..procedural_store`.
    A queue but no database is 503, as it was: its workers could not compile a file."""
    store = ctx.stores.procedural()
    if store is None:
        raise HTTPException(status_code=503, detail="procedural models disabled (no database configured)")
    return store


async def get_model_in_scope(store: ProceduralStore, model_id: str, scope_obj: Scope) -> dict:
    row = await store.get(scope_obj, model_id)
    if row is None:
        raise HTTPException(status_code=404, detail="procedural model not found")
    return row


async def catalog_fingerprint_for(pool, scope_obj: Scope, doc: dict, store: CatalogStore | None = None) -> str | None:
    """Fingerprint of the scope's equipment + system catalogs, but ONLY when the
    model actually references catalog items — else ``None``, i.e. the model has no
    catalog dependency and its cache stays purely revision/doc-hash keyed. The
    equipment/system catalogs are live compile inputs the model's revision doesn't
    capture, so folding this (via the ``.catfp`` sidecar) makes a catalog edit force
    a fresh compile. ``store`` (:func:`catalogs_here`) answers for the catalogs the
    build resolves, a local viewer's files included; without it, the ``pool``."""
    if store is None and pool is not None:
        store = DbCatalogStore(pool)
    if store is None or not (doc.get("equipments") or doc.get("systems")):
        # No catalogs: nothing the compile could have resolved from one.
        return None
    return await store.fingerprint(scope_obj)


def catalogs_here(request: Request, ctx: RestContext) -> CatalogStore | None:
    """The catalogs this server's builds resolve: postgres, a local viewer's files
    (no database, no queue: :mod:`..catalog_store`), or None."""
    return ctx.stores.catalog()


def require_catalogs(request: Request, ctx: RestContext) -> CatalogStore:
    """:func:`catalogs_here`, or 503 (a queue but no database)."""
    store = catalogs_here(request, ctx)
    if store is None:
        raise HTTPException(status_code=503, detail="catalogs disabled (no database configured)")
    return store


async def catalog_cache_stale(storage: Storage, scope_obj: Scope, derived_key: str, catalog_fp: str | None) -> bool:
    """True when a cached artifact must be rebuilt because the catalog changed
    since it was built. ``catalog_fp is None`` (no catalog dependency) is never
    stale. Otherwise compare the live fingerprint against the ``.catfp`` sidecar
    written beside the artifact: a mismatch — or a missing sidecar (an artifact
    built before this feature, or one whose sidecar write was lost) — is stale, so
    the cache heals itself on the next compile."""
    if catalog_fp is None:
        return False
    from ..procedural import procedural_catalog_fp_key

    try:
        stored = (await storage.get_bytes(scope_obj, procedural_catalog_fp_key(derived_key))).decode("utf-8").strip()
    except Exception:
        stored = None
    return stored != catalog_fp


@router.get("/scopes/{scope}/procedural-models")
async def api_procedural_list(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    from ..procedural import (
        compiled_current_for_revision,
        procedural_compiled_glb_key,
        procedural_glb_key,
    )
    from ..procedural_compiled import read_compiled_meta

    models = await model_store(request, ctx).list(scope_obj)
    out = []
    for m in models:
        m = dict(m)
        # The model's stored (simulation) compile, offered only while it is a compile of
        # the current revision: a stale one is not "the result", the model needs a recompile.
        glb_key = procedural_compiled_glb_key(m["id"])
        meta = await read_compiled_meta(ctx.storage, scope_obj, glb_key)
        if meta is not None:
            current = compiled_current_for_revision(meta, m["revision"])
            m["latest_glb_key"] = glb_key if current else None
            m["latest_glb_stale"] = not current
        else:
            # A model last compiled before the one-object-per-model scheme: its
            # revision-stamped GLB still shows until the next compile replaces it.
            legacy = procedural_glb_key(m["id"], m["revision"])
            m["latest_glb_key"] = legacy if await ctx.storage.exists(scope_obj, legacy) else None
        out.append(m)
    return JSONResponse({"models": out})


async def _resolve_template_doc(ctx: RestContext, slug: str, spec: dict) -> dict | None:
    """The full doc for one advertised template spec: inline (an OLD worker, or the local
    transport, which always carries it) when it has one, else resolved from the registry's
    doc store by its ``doc_ref`` (a NEW worker's heartbeat -- see ``worker/registration.py``
    and ``JobQueue.put_template_doc``/``get_template_doc``). ``None`` when neither is usable
    -- a ref this process cannot resolve, or a row with no doc at all -- which the caller
    reads as "omit this template", never as a 500."""
    doc = spec.get("doc")
    if isinstance(doc, dict):
        return doc
    doc_ref = spec.get("doc_ref")
    if not isinstance(doc_ref, str) or not doc_ref:
        return None
    try:
        doc = await ctx.queue.get_template_doc(doc_ref)
    except Exception:
        logger.exception("procedural templates: failed reading doc_ref %r for %r", doc_ref, slug)
        return None
    return doc if isinstance(doc, dict) else None


@router.get("/scopes/{scope}/procedural-templates")
async def api_procedural_templates(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """Start-from templates for the ``New model from template`` menu.

    The list is the union of the demo templates advertised by every
    currently-live worker: the base worker announces the ``adapy-default``
    templates, and a capability worker announces its own —
    so a template appears exactly while a worker that can build it is up, and
    vanishes when that pool goes offline. Each carries the ``doc`` committed
    verbatim on instantiate (for a non-default engine, a thin routing
    document the engine expands at compile time). No DB rows are involved.

    A worker's heartbeat row carries either the doc inline (an older worker, or the local
    transport) or a ``doc_ref`` into the registry's doc store (a worker new enough to keep
    its heartbeat row small -- see ``worker/registration.py``); :func:`_resolve_template_doc`
    reads either shape. A ref this process cannot resolve drops that one template, logged,
    rather than failing the whole listing."""
    # Union across live workers, keyed by slug (last writer wins). Scope is
    # only an access gate here — the templates themselves are worker-global.
    specs = await ctx.jobs.advertised_specs("procedural_template_specs")
    templates = []
    for slug, s in specs.items():
        doc = await _resolve_template_doc(ctx, slug, s)
        if doc is None:
            logger.warning(
                "procedural templates: could not resolve a doc for %r (doc_ref=%r); omitting it",
                slug,
                s.get("doc_ref"),
            )
            continue
        templates.append(
            {
                "id": slug,
                "name": s.get("name") or slug,
                "engine": s.get("engine") or "adapy-default",
                "doc": doc,
            }
        )
    return JSONResponse({"templates": templates})


async def new_model_engine(request: Request, scope_obj: Scope, ctx: RestContext, named: object) -> str | None:
    """The engine a NEW model is recorded with: the one the caller named, else the deployment's
    default (``ADA_DEFAULT_PROCEDURAL_ENGINE`` / the ``procedural_default_engine`` setting,
    resolved against what this scope offers, the built-in when that is not offered).

    ``None`` means "the built-in, nobody named it": the model is created exactly as before (the
    column default, a doc with no ``engine``), so a shell's own Builder default still applies to
    it. Anything else is stamped onto the row AND the doc, so every client opens it on that
    engine."""
    from ..procedural_default_engine import is_builtin_default
    from .procedural_engines import default_engine_for_scope

    if named is not None and not isinstance(named, str):
        raise HTTPException(status_code=400, detail="engine must be a string (an engine slug)")
    named = (named or "").strip()
    if named:
        return named
    slug = (await default_engine_for_scope(request, scope_obj, ctx))["slug"]
    return None if is_builtin_default(slug) else slug


@router.post("/scopes/{scope}/procedural-models", status_code=201)
async def api_procedural_create(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    from ..procedural import normalize_model_name

    body = await request.json()
    raw_name = body.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise HTTPException(status_code=400, detail="name (str) is required")
    # The name may carry a folder path — models are filed alongside real
    # files in the storage browser and a UUID is what actually addresses
    # them, so "decks/level-3/module-a" is a name, not a route.
    try:
        name = normalize_model_name(raw_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    store = model_store(request, ctx)
    engine = await new_model_engine(request, scope_obj, ctx, body.get("engine"))
    row = await store.create(scope_obj, name=name, created_by=user.sub, engine=engine)
    if row is None:
        raise HTTPException(status_code=409, detail=f"a procedural model named {name!r} already exists")
    return JSONResponse(row, status_code=201)


@router.patch("/scopes/{scope}/procedural-models/{model_id}/name")
async def api_procedural_rename(
    model_id: str,
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Rename a model — which is also how it is MOVED between folders.

    One operation, because the name IS the path: a separate move would be a
    second way to say where a model lives, and two of those eventually
    disagree.
    """
    from ..procedural import normalize_model_name

    store = model_store(request, ctx)
    body = await request.json()
    raw_name = body.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        raise HTTPException(status_code=400, detail="name (str) is required")
    try:
        name = normalize_model_name(raw_name)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    await get_model_in_scope(store, model_id, scope_obj)
    row = await store.rename(scope_obj, model_id, name)
    if row is False:
        raise HTTPException(status_code=409, detail=f"a procedural model named {name!r} already exists")
    if row is None:
        raise HTTPException(status_code=404, detail="procedural model not found")
    return JSONResponse(row)


@router.post("/scopes/{scope}/procedural-models/equipment-types/sync", status_code=201)
async def api_procedural_equipment_sync(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Persist a code-defined equipment archetype into the per-scope DB
    catalog so it becomes an editable catalog entry. Body: ``{slug}``. Its
    full spec comes from the live workers' advertisement, so the slim API
    never imports ``ada``."""
    from ..catalog import validate_equipment_doc

    store = require_catalogs(request, ctx)
    body = await request.json()
    slug = body.get("slug")
    if not isinstance(slug, str) or not slug:
        raise HTTPException(status_code=400, detail="slug (str) is required")
    spec = (await ctx.jobs.advertised_specs("procedural_equipment_specs")).get(slug)
    if spec is None or not isinstance(spec.get("doc"), dict):
        raise HTTPException(status_code=404, detail=f"no code equipment archetype {slug!r} advertised by a live worker")
    try:
        doc = validate_equipment_doc(spec["doc"])
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"invalid archetype doc: {e}")
    name = spec.get("name") or slug
    desc = "Synced from built-in archetype"
    created = await store.create_equipment(scope_obj, slug=slug, name=name, description=desc, created_by=user.sub)
    if created is None:
        raise HTTPException(status_code=409, detail=f"equipment type {slug!r} already exists in this scope")
    new_rev = await store.update_equipment(
        scope_obj,
        created["id"],
        slug=slug,
        name=name,
        description=desc,
        doc=doc,
        base_revision=created["revision"],
    )
    return JSONResponse(
        {"id": created["id"], "slug": slug, "revision": new_rev if new_rev is not None else created["revision"]},
        status_code=201,
    )


@router.post("/scopes/{scope}/procedural-models/equipment-types/resync")
async def api_procedural_equipment_resync(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Upsert EVERY code-defined equipment archetype into the scope catalog,
    UPDATING an existing entry whose slug matches (unlike ``/sync``, which only
    creates and 409s on an existing one). This is the "Resync equipments"
    action: code changes — a new port like ``feeder2``, a corrected nozzle
    height — flow into the catalog docs that placed equipment resolve against,
    so a recompile picks them up. Idempotent: a slug whose catalog doc already
    equals the code doc is left untouched. Returns per-slug outcomes."""
    from ..catalog import (
        resync_target_doc,
        summarize_equipment_doc_changes,
        validate_equipment_doc,
    )

    store = require_catalogs(request, ctx)
    specs = await ctx.jobs.advertised_specs("procedural_equipment_specs")
    if not specs:
        raise HTTPException(status_code=503, detail="no live worker advertising equipment archetypes")
    existing = {t["slug"]: t for t in await store.list_equipment(scope_obj)}
    created: list[str] = []
    updated: list[str] = []
    unchanged: list[str] = []
    skipped: list[str] = []
    # Per-slug human-readable "what changed" so the client can show a summary
    # (which equipment changed and how), not just counts. Created entries list
    # a single "new equipment" line.
    changes: dict[str, list[str]] = {}
    for slug, spec in specs.items():
        if not isinstance(spec.get("doc"), dict):
            skipped.append(slug)
            continue
        try:
            doc = validate_equipment_doc(spec["doc"])
        except ValueError:
            skipped.append(slug)
            continue
        name = spec.get("name") or slug
        cur = existing.get(slug)
        if cur is not None:
            full = await store.get_equipment(scope_obj, cur["id"])
            stored_doc = (full or {}).get("doc") or {}
            # A CAD-backed type's inferred geometry + aligned ports must survive
            # the resync (which runs on every model open); see resync_target_doc.
            target_doc = resync_target_doc(doc, stored_doc, bool(cur.get("cad_key")))
            if full is not None and stored_doc == target_doc and full.get("name") == name:
                unchanged.append(slug)
                continue
            changes[slug] = summarize_equipment_doc_changes(
                stored_doc, (full or {}).get("name") or slug, target_doc, name
            )
            await store.update_equipment(
                scope_obj,
                cur["id"],
                slug=slug,
                name=name,
                description=(full or {}).get("description") or "Synced from built-in archetype",
                doc=target_doc,
                base_revision=cur["revision"],
            )
            updated.append(slug)
        else:
            row = await store.create_equipment(
                scope_obj,
                slug=slug,
                name=name,
                description="Synced from built-in archetype",
                created_by=user.sub,
            )
            if row is None:
                skipped.append(slug)
                continue
            await store.update_equipment(
                scope_obj,
                row["id"],
                slug=slug,
                name=name,
                description="Synced from built-in archetype",
                doc=doc,
                base_revision=row["revision"],
            )
            created.append(slug)
            changes[slug] = ["new equipment"]
    return JSONResponse(
        {"created": created, "updated": updated, "unchanged": unchanged, "skipped": skipped, "changes": changes}
    )


@router.post("/scopes/{scope}/procedural-models/system-types/sync", status_code=201)
async def api_procedural_system_sync(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Persist a code-defined system kind into the per-scope DB
    system-template catalog. Body: ``{slug}``. The built-in kinds are static,
    so this works without a live worker."""
    from ..catalog import builtin_system_specs, validate_system_doc

    store = require_catalogs(request, ctx)
    body = await request.json()
    slug = body.get("slug")
    if not isinstance(slug, str) or not slug:
        raise HTTPException(status_code=400, detail="slug (str) is required")
    specs = {s["slug"]: s for s in builtin_system_specs()}
    specs.update(await ctx.jobs.advertised_specs("procedural_system_specs"))
    spec = specs.get(slug)
    if spec is None or not isinstance(spec.get("doc"), dict):
        raise HTTPException(status_code=404, detail=f"no code system kind {slug!r}")
    try:
        doc = validate_system_doc(spec["doc"])
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"invalid system-kind doc: {e}")
    name = spec.get("name") or slug
    desc = "Synced from built-in system kind"
    created = await store.create_system(scope_obj, slug=slug, name=name, description=desc, created_by=user.sub)
    if created is None:
        raise HTTPException(status_code=409, detail=f"system template {slug!r} already exists in this scope")
    new_rev = await store.update_system(
        scope_obj,
        created["id"],
        slug=slug,
        name=name,
        description=desc,
        doc=doc,
        base_revision=created["revision"],
    )
    return JSONResponse(
        {"id": created["id"], "slug": slug, "revision": new_rev if new_rev is not None else created["revision"]},
        status_code=201,
    )


@router.get("/scopes/{scope}/procedural-models/{model_id}")
async def api_procedural_get(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    return JSONResponse(
        {k: row[k] for k in ("id", "name", "doc", "revision", "created_by", "created_at", "updated_at")}
    )


@router.put("/scopes/{scope}/procedural-models/{model_id}")
async def api_procedural_commit(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    from ..procedural import validate_doc

    store = model_store(request, ctx)
    row = await get_model_in_scope(store, model_id, scope_obj)
    body = await request.json()
    doc = body.get("doc")
    base_revision = body.get("base_revision")
    if not isinstance(doc, dict):
        raise HTTPException(status_code=400, detail="doc (object) is required")
    if not isinstance(base_revision, int):
        raise HTTPException(status_code=400, detail="base_revision (int) is required")
    if not doc.get("engine") and row.get("engine"):
        # A doc that names no engine keeps the one the model is recorded with, rather than
        # the doc schema's default re-stamping it: a model is never moved to another engine
        # by a client that just does not write the key.
        doc = {**doc, "engine": row["engine"]}
    try:
        normalized = validate_doc(doc)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"invalid procedural doc: {e}")
    new_revision = await store.update_doc(scope_obj, model_id, normalized, base_revision)
    if new_revision is None:
        current = await store.get(scope_obj, model_id)
        raise HTTPException(
            status_code=409,
            detail={
                "message": "revision conflict",
                "current_revision": current["revision"] if current else None,
            },
        )
    # Promote-on-commit: a stored compile of exactly this doc (a preview of it, in the
    # browser or on a worker) IS the new revision's compile -- what the user saw is
    # what got committed. Its sidecar is re-stamped with the new revision, so the
    # model listing offers it and the next compile is a cache hit; no bytes move.
    # Best effort: a miss just means the normal (auto-)compile builds it.
    try:
        await promote_stored_compiles(ctx.storage, scope_obj, model_id, normalized, new_revision)
    except Exception:
        logger.warning("procedural: promote-on-commit failed for %s (non-fatal)", model_id, exc_info=True)
    return JSONResponse({"id": row["id"], "revision": new_revision})


@router.delete("/scopes/{scope}/procedural-models/{model_id}")
async def api_procedural_delete(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    store = model_store(request, ctx)
    await get_model_in_scope(store, model_id, scope_obj)
    ok = await store.archive(scope_obj, model_id)
    if not ok:
        raise HTTPException(status_code=404, detail="procedural model not found")
    return JSONResponse({"status": "archived"})


async def resolve_detailing_engine(jobs: JobTransport, detailing: str | None) -> dict | None:
    """Resolve a selected detailing slug to the spec a live capability worker
    advertises (or ``None`` for ``none``/absent). External engines are
    discovered only from live heartbeats, so an external engine is routable
    while its pool is online. An in-process built-in (``adapy-default``) has no
    external spec and returns ``None`` — its detailing runs as stage 2 of the
    structural build (Phase 1)."""
    if not detailing or detailing == "none":
        return None
    spec = (await jobs.advertised_specs("procedural_detailing_engine_specs")).get(detailing)
    # Only EXTERNAL (out-of-process) engines are routed as a chained job; an
    # in-process one falls through to the unchanged Phase-1 in-process path.
    if spec is None or spec.get("inprocess", False):
        return None
    return spec


async def audit_compile_run(
    ctx: RestContext,
    request: Request,
    user: User,
    scope: Scope,
    *,
    job_id: str | None,
    derived_key: str,
    target_format: str = "procedural_build",
) -> None:
    """Open the audit row for one compile RUN, at enqueue time.

    Deliberately the same idiom as a conversion: ``job_id`` is the run id, so
    the worker's existing terminal-status patch (``_audit_done`` →
    ``update_audit_by_job``) fills in duration, error, traceback and the run's
    ``log_key`` on the very same row. That makes a compile visible in the admin
    audit log — with its log readable through the row's existing "Log" tab —
    without a second audit surface for procedural runs."""
    if not job_id:
        return
    await ctx.audit(
        request,
        user,
        scope,
        "compile",
        key=derived_key,
        target_format=target_format,
        status="queued",
        job_id=job_id,
    )


def parse_detailing_options(raw: str | None) -> dict:
    """Parse the ``?detailing_options=<json>`` query param — the per-joint-type
    option map ``{slug: {enabled, <field>: value}}`` the Detailing tab produced.
    Malformed / non-object JSON is treated as no options (empty dict), so a bad
    value degrades to the default detailing rather than failing the compile."""
    if not raw:
        return {}
    import json

    try:
        parsed = json.loads(raw)
    except (ValueError, TypeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def promote_stored_compiles(storage: Storage, scope_obj: Scope, model_id: str, doc: dict, revision: int) -> int:
    """Re-stamp every stored compile variant of ``doc`` as a compile of ``revision``
    (the commit of that very doc). Returns how many were promoted."""
    from ..procedural import doc_content_hash, procedural_compiled_variant_keys
    from ..procedural_compiled import read_compiled_meta, write_compiled_meta

    doc_hash = doc_content_hash(doc)
    promoted = 0
    for key in procedural_compiled_variant_keys(model_id):
        meta = await read_compiled_meta(storage, scope_obj, key)
        if not meta or meta.get("doc_hash") != doc_hash:
            continue
        rev = meta.get("revision")
        if isinstance(rev, int) and rev > revision:
            continue
        await write_compiled_meta(storage, scope_obj, key, {**meta, "revision": revision, "preview": False})
        promoted += 1
    return promoted


def canonical_doc_hash(row: dict, doc: dict) -> str:
    """The content hash a stored compile of ``doc`` is recorded under.

    Normalised the way a commit normalises it (the model's engine stamped on a doc
    that names none, then :func:`validate_doc`), and -- when that is the very doc the
    model's current revision holds -- spelled exactly as the stored revision hashes,
    so a compile of an unchanged doc (a preview, a browser build) reads as the
    revision's own compile to every consumer that hashes the stored doc."""
    from ..procedural import doc_content_hash, validate_doc

    if not doc.get("engine") and row.get("engine"):
        doc = {**doc, "engine": row["engine"]}
    try:
        normalized = validate_doc(doc)
    except ValueError:
        normalized = doc
    doc_hash = doc_content_hash(normalized)
    stored = row.get("doc") or {}
    stored_hash = doc_content_hash(stored)
    if doc_hash == stored_hash:
        return doc_hash
    try:
        if doc_hash == doc_content_hash(validate_doc(stored)):
            return stored_hash
    except ValueError:
        pass
    return doc_hash


def compile_stamp(
    row: dict,
    doc_hash: str,
    *,
    engine: str | None,
    lod: str,
    detailing: str | None,
    detailing_options: dict | None,
) -> dict:
    """The conversion options every compile job carries for its stored compile: what it
    is of (``doc_hash``, ``fingerprint``), whether that is the committed revision's own
    doc (``committed``) and when it was asked for (``issued_at``, this server's clock --
    the order in which late finishers may or may not overwrite each other)."""
    import time

    from ..procedural import compile_fingerprint, doc_content_hash

    return {
        "doc_hash": doc_hash,
        "committed": doc_hash == doc_content_hash(row.get("doc") or {}),
        "issued_at": time.time(),
        "fingerprint": compile_fingerprint(
            doc_hash, engine=engine, lod=lod, detailing=detailing, detailing_options=detailing_options
        ),
    }


@router.post("/scopes/{scope}/procedural-models/{model_id}/compile")
async def api_procedural_compile(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    import uuid

    from ..procedural import (
        doc_content_hash,
        procedural_compiled_glb_key,
        procedural_structural_handoff_keys,
    )
    from ..procedural_compiled import stored_compile_matches

    # ``?force=true`` recompiles even when the stored compile already is this
    # compile (same doc + settings fingerprint). The fingerprint does not cover
    # the compiler version — so when the routing/topology engine changes but the
    # document doesn't, a plain recompile would hand back the pre-change blob.
    # Force skips the endpoint short-circuit AND sets ``force_rebuild`` so the
    # worker's own redelivery short-circuit is bypassed too; the worker then
    # overwrites the model's one stored compile in place.
    force = (request.query_params.get("force") or "").strip().lower() in ("1", "true", "yes")
    # ``?lod=detail`` compiles the richer detail model into a separate,
    # revision-stamped derived key so it caches independently of the simulation
    # GLB. Any other value is the default simulation model.
    lod = "detail" if (request.query_params.get("lod") or "").strip().lower() == "detail" else "sim"
    # ``?engine=<slug>`` selects the procedural engine (default = adapy-default).
    # A non-default engine's output caches under its own key so it never serves
    # the default's bytes; the slug travels to the worker in conversion_options.
    engine = (request.query_params.get("engine") or "").strip() or None
    # ``?detailing=<slug>`` selects the detailing engine (fabrication-detail
    # stage). A COMPILE-time choice, not on the document. None/"none" adds NO
    # key suffix -> byte-identical to the plain structural key (backward-compat).
    detailing = (request.query_params.get("detailing") or "").strip() or None
    # ``?detailing_options=<json>`` carries the per-joint-type option map the
    # Detailing tab produced. Folded into the derived key (a knob change is a
    # distinct cache entry) and passed to the worker's in-process detail().
    # Ignored (no key effect) when no detailing engine is selected.
    detailing_options = parse_detailing_options(request.query_params.get("detailing_options")) if detailing else {}

    pool = getattr(request.app.state, "db_pool", None)
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    # Absent an explicit query override, honour the engine the model declares
    # (its stored routing header, imported from the workbook's Model sheet), so
    # a file authored for a specific engine auto-routes there. "adapy-default"
    # collapses to None — the built-in path with the bare (backward-compat) key.
    if engine is None:
        declared = (row.get("engine") or "").strip()
        engine = declared or None
        if engine == "adapy-default":
            engine = None
    # The model's ONE stored compile of this variant (lod x detailed), overwritten by
    # every compile of it; what it was compiled from is in its sidecar.
    has_detailing = bool(detailing and detailing != "none")
    derived_key = procedural_compiled_glb_key(row["id"], lod, detailed=has_detailing)
    doc_hash = doc_content_hash(row.get("doc") or {})
    stamp = compile_stamp(
        row, doc_hash, engine=engine, lod=lod, detailing=detailing, detailing_options=detailing_options
    )

    # The equipment/system catalogs are LIVE compile inputs the model revision
    # doesn't capture — a catalog edit must yield a fresh compile even though the
    # derived key is unchanged. Fingerprint them (only when the model places
    # catalog items) and, on a hit, rebuild if the cached artifact predates the
    # current catalog state (sidecar mismatch).
    catalog_fp = await catalog_fingerprint_for(pool, scope_obj, row.get("doc") or {}, catalogs_here(request, ctx))

    # Resolve the selected detailing engine. An EXTERNAL (Tier-B) engine
    # (inprocess=False) runs as a chained ``procedural_detail``
    # job on its own capability pool consuming a neutral structural artifact;
    # an in-process one (none/adapy-default) is unchanged from Phase 1.
    det_spec = await resolve_detailing_engine(ctx.jobs, detailing)
    is_external_detailing = det_spec is not None

    if not force and await stored_compile_matches(ctx.storage, scope_obj, derived_key, stamp["fingerprint"]):
        if not await catalog_cache_stale(ctx.storage, scope_obj, derived_key, catalog_fp):
            return JSONResponse({"job_id": None, "derived_key": derived_key, "cached": True})
        # Cached artifact is stale w.r.t. the catalog — rebuild it in place
        # (force past the worker's own redelivery short-circuit).
        force = True

    ctx.jobs.require("procedural_build")

    # A registered (DB) engine may name a worker_capability — the tag of the
    # worker pool that has that engine + its deps pre-installed. Route the
    # compile there. The built-in engine (adapy-default, in the base image) has
    # no DB row and runs on the default pool.
    target_capability = None
    if engine and engine != "adapy-default":
        eng = (
            await db_module.get_procedural_engine_by_slug(
                pool, scope_kind=scope_obj.kind, scope_id=scope_obj.id, slug=engine
            )
            if pool is not None
            else None
        )
        if eng is not None:
            target_capability = (eng.get("doc") or {}).get("worker_capability")
        else:
            target_capability = await advertised_engine_capability(ctx.queue, engine)

    if is_external_detailing:
        # Two-stage pipeline. Stage 1: the structural build on the default (or
        # the procedural engine's) pool writes the PLAIN structural GLB and,
        # because ``detailing_external`` is set, ALSO the neutral structural IFC
        # artifact + section sidecar the external engine reads. Stage 2: the
        # chained ``procedural_detail`` job on the detailing engine's capability
        # pool consumes those and writes the detailing-layer GLB to ``derived_key``.
        structural_key = procedural_compiled_glb_key(row["id"], lod, detailed=False)
        # This compile's own handoff (a fresh token): the detailing stage waits for the
        # IFC to appear, so a key an earlier compile also wrote would hand it stale input.
        structural_ifc_key, sections_key = procedural_structural_handoff_keys(row["id"], uuid.uuid4().hex)
        # The structural stage stores the structural product (no detailing): its own
        # fingerprint, but the same order stamp as the compile it belongs to.
        structural_stamp = {
            **compile_stamp(row, doc_hash, engine=engine, lod=lod, detailing=None, detailing_options=None),
            "issued_at": stamp["issued_at"],
        }

        structural_job = await ctx.jobs.submit(
            JobRequest(
                source_key=procedural_build_job_key(row["id"], row["revision"], lod),
                target_format="procedural_build",
                scope=scope_obj,
                feature="procedural_build",
                conversion_options={
                    "model_id": row["id"],
                    "revision": row["revision"],
                    "lod": lod,
                    "engine": engine,
                    # The structural stage runs NO in-process detailing (the external
                    # pool does it); this flag just makes it emit the neutral artifact.
                    "detailing": None,
                    "detailing_external": True,
                    "structural_ifc_key": structural_ifc_key,
                    "structural_sections_key": sections_key,
                    "catalog_fingerprint": catalog_fp,
                    **structural_stamp,
                },
                derived_key=structural_key,
                force_rebuild=force,
                target_capability=target_capability,
            )
        )
        detail_job = await ctx.jobs.submit(
            JobRequest(
                source_key=procedural_detail_job_key(row["id"], row["revision"], lod, detailing),
                target_format="procedural_detail",
                scope=scope_obj,
                feature="procedural_build",
                conversion_options={
                    "model_id": row["id"],
                    "revision": row["revision"],
                    "lod": lod,
                    "engine": engine,
                    "detailing": detailing,
                    "detailing_entrypoint": det_spec.get("entrypoint"),
                    "detailing_options": detailing_options,
                    "structural_ifc_key": structural_ifc_key,
                    "structural_sections_key": sections_key,
                    "catalog_fingerprint": catalog_fp,
                    **stamp,
                },
                derived_key=derived_key,
                force_rebuild=force,
                target_capability=det_spec.get("worker_capability"),
            )
        )
        # Both stages are compile runs of their own (each writes its own log
        # under its own job id), so both get an audit row.
        await audit_compile_run(ctx, request, user, scope_obj, job_id=structural_job.job_id, derived_key=structural_key)
        await audit_compile_run(
            ctx,
            request,
            user,
            scope_obj,
            job_id=detail_job.job_id,
            derived_key=derived_key,
            target_format="procedural_detail",
        )
        return JSONResponse(
            {
                "job_id": detail_job.job_id,
                "derived_key": derived_key,
                "cached": False,
                "structural_job_id": structural_job.job_id,
                "structural_key": structural_key,
            }
        )

    job = await ctx.jobs.submit(
        JobRequest(
            source_key=procedural_build_job_key(row["id"], row["revision"], lod),
            target_format="procedural_build",
            scope=scope_obj,
            feature="procedural_build",
            conversion_options={
                "model_id": row["id"],
                "revision": row["revision"],
                "lod": lod,
                "engine": engine,
                "detailing": detailing,
                "detailing_options": detailing_options,
                "catalog_fingerprint": catalog_fp,
                **stamp,
            },
            derived_key=derived_key,
            force_rebuild=force,
            target_capability=target_capability,
            # A queue-less server compiles in-process from the row this route just read,
            # with the pool (if any) the catalog fingerprint above was taken from.
            inprocess_inputs={"model_row": row, "db_pool": pool},
        )
    )
    await audit_compile_run(ctx, request, user, scope_obj, job_id=job.job_id, derived_key=derived_key)
    return JSONResponse({"job_id": job.job_id, "derived_key": derived_key, "cached": False})


@router.post("/scopes/{scope}/procedural-models/{model_id}/compile-preview")
async def api_procedural_compile_preview(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Compile the CURRENT (uncommitted) document — a *preview* — without
    minting a revision. The body carries ``{doc, engine?, lod?}``; the doc is
    validated + normalized, hashed, and built to the model's one stored compile
    of the variant (overwriting it; re-previewing an unchanged doc is a cache hit
    on the sidecar's fingerprint). No DB write, no revision bump — the user
    commits only when happy, and the commit re-stamps this compile (same doc
    hash) as the new revision's, so committed == previewed with no recompile.

    Mirrors :func:`api_procedural_compile` for engine routing / cache / enqueue,
    but the worker gets the doc inline (``conversion_options.preview_doc``)."""
    from ..procedural import procedural_compiled_glb_key, validate_doc
    from ..procedural_compiled import stored_compile_matches

    body = await request.json()
    doc = body.get("doc")
    if not isinstance(doc, dict):
        raise HTTPException(status_code=400, detail="doc (object) is required")
    try:
        normalized = validate_doc(doc)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"invalid procedural doc: {e}")

    force = (request.query_params.get("force") or "").strip().lower() in ("1", "true", "yes")
    lod = "detail" if (request.query_params.get("lod") or "").strip().lower() == "detail" else "sim"
    engine = (request.query_params.get("engine") or "").strip() or None
    detailing = (request.query_params.get("detailing") or "").strip() or None
    detailing_options = parse_detailing_options(request.query_params.get("detailing_options")) if detailing else {}

    pool = getattr(request.app.state, "db_pool", None)
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    # Same engine resolution as /compile, but a preview may also carry the
    # engine on the doc itself (the doc is the source of truth here). Query
    # override > doc header > model's declared engine; "adapy-default" == None.
    if engine is None:
        declared = (normalized.get("engine") or row.get("engine") or "").strip()
        engine = declared or None
        if engine == "adapy-default":
            engine = None

    doc_hash = canonical_doc_hash(row, doc)
    has_detailing = bool(detailing and detailing != "none")
    derived_key = procedural_compiled_glb_key(row["id"], lod, detailed=has_detailing)
    stamp = compile_stamp(
        row, doc_hash, engine=engine, lod=lod, detailing=detailing, detailing_options=detailing_options
    )

    # The cache hit is on the DOC, but catalog equipment/systems
    # are resolved live at compile — so a catalog edit must invalidate a cached
    # preview too (same reasoning as /compile). Fingerprint the referenced catalogs.
    catalog_fp = await catalog_fingerprint_for(pool, scope_obj, normalized, catalogs_here(request, ctx))

    if not force and await stored_compile_matches(ctx.storage, scope_obj, derived_key, stamp["fingerprint"]):
        if not await catalog_cache_stale(ctx.storage, scope_obj, derived_key, catalog_fp):
            return JSONResponse({"job_id": None, "derived_key": derived_key, "cached": True, "doc_hash": doc_hash})
        force = True

    ctx.jobs.require("procedural_build")

    target_capability = None
    if engine and engine != "adapy-default":
        eng = (
            await db_module.get_procedural_engine_by_slug(
                pool, scope_kind=scope_obj.kind, scope_id=scope_obj.id, slug=engine
            )
            if pool is not None
            else None
        )
        if eng is not None:
            target_capability = (eng.get("doc") or {}).get("worker_capability")
        else:
            target_capability = await advertised_engine_capability(ctx.queue, engine)

    job = await ctx.jobs.submit(
        JobRequest(
            source_key=procedural_preview_job_key(row["id"], doc_hash, lod),
            target_format="procedural_build",
            scope=scope_obj,
            feature="procedural_build",
            conversion_options={
                "model_id": row["id"],
                "revision": row["revision"],
                "lod": lod,
                "engine": engine,
                "detailing": detailing,
                "detailing_options": detailing_options,
                "preview_doc": normalized,
                "catalog_fingerprint": catalog_fp,
                **stamp,
            },
            derived_key=derived_key,
            force_rebuild=force,
            target_capability=target_capability,
            # A queue-less server compiles in-process from the row this route just read,
            # with the pool (if any) the catalog fingerprint above was taken from.
            inprocess_inputs={"model_row": row, "db_pool": pool},
        )
    )
    await audit_compile_run(ctx, request, user, scope_obj, job_id=job.job_id, derived_key=derived_key)
    return JSONResponse({"job_id": job.job_id, "derived_key": derived_key, "cached": False, "doc_hash": doc_hash})


# ── The stored compile: status, and a browser compile storing itself ──
#
# A compile built in the browser (the in-browser procedural engine) used to stay in
# that browser: nothing a later server step looks for -- the stored compile -- was
# there. It now stores itself in the background the way a browser file conversion
# does (``PUT /scopes/{scope}/derived``): it asks for a TICKET when it starts (the doc
# hash, base revision and the server-clock order stamp a worker compile gets at
# enqueue), then PUTs the GLB with it. The server writes it through the same
# ordered :func:`~ada.comms.rest.procedural_compiled.store_compiled` the worker uses,
# into the same one key per variant, so every consumer finds it.


def _variant_from_query(request: Request) -> tuple[str, bool]:
    lod = "detail" if (request.query_params.get("lod") or "").strip().lower() == "detail" else "sim"
    detailed = (request.query_params.get("detailed") or "").strip().lower() in ("1", "true", "yes")
    return lod, detailed


@router.get("/scopes/{scope}/procedural-models/{model_id}/compiled")
async def api_procedural_compiled_status(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """What the model's stored compile is (``?lod=sim|detail``, ``?detailed=1``).

    Answers ``{key, exists, current, revision, doc_hash, model_revision,
    model_doc_hash, source, issued_at, fingerprint, engine, detailing, preview,
    compiled_at}``. ``current`` is the consumer's check: the stored GLB is a compile
    of the model's current document. A stored compile that is not current is stale --
    the caller asks for a recompile rather than use it."""
    from ..procedural import (
        compiled_is_current,
        doc_content_hash,
        procedural_compiled_glb_key,
    )
    from ..procedural_compiled import read_compiled_meta

    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    lod, detailed = _variant_from_query(request)
    key = procedural_compiled_glb_key(row["id"], lod, detailed=detailed)
    meta = await read_compiled_meta(ctx.storage, scope_obj, key)
    exists = meta is not None and await ctx.storage.exists(scope_obj, key)
    model_doc_hash = doc_content_hash(row.get("doc") or {})
    meta = meta or {}
    return JSONResponse(
        {
            "key": key,
            "exists": exists,
            "current": exists and compiled_is_current(meta, model_doc_hash),
            "revision": meta.get("revision"),
            "doc_hash": meta.get("doc_hash"),
            "model_revision": row["revision"],
            "model_doc_hash": model_doc_hash,
            "source": meta.get("source"),
            "issued_at": meta.get("issued_at"),
            "fingerprint": meta.get("fingerprint"),
            "engine": meta.get("engine"),
            "detailing": meta.get("detailing"),
            "preview": meta.get("preview"),
            "compiled_at": meta.get("compiled_at"),
        }
    )


@router.post("/scopes/{scope}/procedural-models/{model_id}/compiled/ticket")
async def api_procedural_compiled_ticket(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """The stamp a browser compile of ``{doc}`` stores itself with (``?lod=``,
    ``?engine=``): ``{key, lod, engine, revision, doc_hash, committed, issued_at,
    fingerprint}``. Asked for when the compile STARTS, so ``issued_at`` orders it
    against every other compile of the model by when it was asked for. Writes nothing."""
    from ..procedural import procedural_compiled_glb_key, validate_doc

    body = await request.json()
    doc = body.get("doc") if isinstance(body, dict) else None
    if not isinstance(doc, dict):
        raise HTTPException(status_code=400, detail="doc (object) is required")
    try:
        validate_doc(doc)
    except ValueError as e:
        raise HTTPException(status_code=422, detail=f"invalid procedural doc: {e}")
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    lod, _ = _variant_from_query(request)
    engine = (request.query_params.get("engine") or "").strip() or None
    if engine is None:
        engine = (doc.get("engine") or row.get("engine") or "").strip() or None
    if engine == "adapy-default":
        engine = None
    doc_hash = canonical_doc_hash(row, doc)
    stamp = compile_stamp(row, doc_hash, engine=engine, lod=lod, detailing=None, detailing_options=None)
    return JSONResponse(
        {
            "key": procedural_compiled_glb_key(row["id"], lod),
            "lod": lod,
            "engine": engine,
            "revision": row["revision"],
            **stamp,
        }
    )


# A browser's order stamp may not claim to be from the future: it would pin itself
# ahead of every later compile. A little slack for the round trip.
_TICKET_CLOCK_SLACK_S = 60.0


@router.put("/scopes/{scope}/procedural-models/{model_id}/compiled")
async def api_procedural_compiled_put(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_of_upload),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Store a browser-built compile as the model's stored compile of its variant.

    Body: the GLB. Query, from the ticket: ``lod``, ``revision``, ``doc_hash``,
    ``issued_at``, ``engine``. Overwrites the one key every compile of the variant
    uses -- never a new object. Refused with 409 when the model has moved past
    ``revision`` or a newer compile is already stored (an older compile finishing
    late), so the caller gives up quietly, as it does on 401/403."""
    import re
    import time

    from ..procedural import (
        compiled_meta,
        doc_content_hash,
        procedural_compiled_glb_key,
    )
    from ..procedural_compiled import SUPERSEDED, store_compiled

    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    lod, _ = _variant_from_query(request)
    q = request.query_params
    doc_hash = (q.get("doc_hash") or "").strip()
    if not re.fullmatch(r"[0-9a-f]{8,64}", doc_hash):
        raise HTTPException(status_code=400, detail="doc_hash (hex) is required")
    try:
        revision = int(q.get("revision") or "")
        issued_at = float(q.get("issued_at") or "")
    except ValueError:
        raise HTTPException(status_code=400, detail="revision (int) and issued_at (float) are required")
    if issued_at > time.time() + _TICKET_CLOCK_SLACK_S:
        raise HTTPException(status_code=400, detail="issued_at is in the future")
    if revision < row["revision"]:
        raise HTTPException(status_code=409, detail="the model has moved on since this compile was asked for")
    if revision > row["revision"]:
        raise HTTPException(status_code=400, detail="revision is ahead of the model")
    engine = (q.get("engine") or "").strip() or None

    cl = request.headers.get("content-length")
    if cl is not None:
        try:
            announced = int(cl)
        except ValueError:
            announced = -1
        if announced > DIRECT_UPLOAD_THRESHOLD_BYTES:
            raise HTTPException(status_code=413, detail=f"compile upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes")
    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty body")
    if data[:4] != b"glTF":
        raise HTTPException(status_code=415, detail="body is not a binary glTF (GLB)")

    key = procedural_compiled_glb_key(row["id"], lod)
    meta = compiled_meta(
        doc_hash=doc_hash,
        revision=revision,
        issued_at=issued_at,
        engine=engine,
        lod=lod,
        source="browser",
        # The current revision's own doc, or an edit of it not committed yet.
        preview=doc_hash != doc_content_hash(row.get("doc") or {}),
    )
    # No catalog-fingerprint sidecar: the browser resolves no catalogs, so for a model
    # that places catalog items the server's compile cache treats this as stale and
    # rebuilds it with the real catalog (catalog_cache_stale), while a catalog-free
    # model's browser compile is the same product a worker would store.
    outcome = await store_compiled(ctx.storage, scope_obj, key, data, meta, model_id=row["id"], clear_run_pointer=True)
    if outcome == SUPERSEDED:
        raise HTTPException(status_code=409, detail="a newer compile of this model is already stored")
    await ctx.audit(request, user, scope_obj, "compile", key=key, target_format="procedural_build", status="done")
    return JSONResponse(
        {"key": key, "size": len(data), "current": not meta["preview"], "revision": revision}, status_code=201
    )


@router.get("/scopes/{scope}/procedural-models/{model_id}/compile-log")
async def api_procedural_compile_log(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> PlainTextResponse:
    """Return the engine log captured during one compile RUN as ``text/plain``.

    A log belongs to a RUN, not to a document. Pass ``?run=<job_id>`` — the id
    the compile/preview response returned — and you get exactly that run's log
    (:func:`procedural_run_log_key`) or an empty body; a second compile of the
    very same document can therefore never hand back the first one's output.

    ``?key=<derived GLB key>`` remains for the two lookups that have no run id
    of their own: a result the endpoint served straight from cache (no run
    happened just now), and an artifact built before runs existed. It resolves
    through the key's ``.run`` pointer sidecar to the run that most recently
    targeted that artifact, falling back to the legacy ``.log`` sibling.

    The response carries ``X-Compile-Run`` naming the run actually served (empty
    when it came from the legacy sibling), so a caller can tell whether the log
    it is showing belongs to the run it just triggered. An empty body means that
    run produced no log. 404 when the model is not in this scope."""
    from ..procedural import (
        PROCEDURAL_PREFIX,
        is_valid_run_id,
        procedural_log_key,
        procedural_run_log_key,
        procedural_run_pointer_key,
    )

    # Scope + existence check (raises 404 when the model isn't in this scope).
    await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    run = (request.query_params.get("run") or "").strip()
    key = (request.query_params.get("key") or "").strip()
    if not run and not key:
        raise HTTPException(status_code=400, detail="run (compile run id) or key (derived GLB key) is required")

    async def _read(blob_key: str) -> str | None:
        try:
            data = await ctx.storage.get_bytes(scope_obj, blob_key)
        except Exception:
            return None
        return data.decode("utf-8", errors="replace")

    if run:
        # The run id lands inside a blob key, so it is validated (not merely
        # escaped) before use — the same confinement `key` gets below.
        if not is_valid_run_id(run):
            raise HTTPException(status_code=400, detail="run is not a valid compile run id")
        text = await _read(procedural_run_log_key(model_id, run))
        return PlainTextResponse(text or "", headers={"X-Compile-Run": run})

    # Confine reads to this model's hidden prefix so the endpoint can't be used
    # to fetch arbitrary blobs by handing it any key.
    if not key.startswith(f"{PROCEDURAL_PREFIX}{model_id}/"):
        raise HTTPException(status_code=400, detail="key is not a derived artifact of this model")
    pointed = (await _read(procedural_run_pointer_key(key)) or "").strip()
    if pointed and is_valid_run_id(pointed):
        text = await _read(procedural_run_log_key(model_id, pointed))
        return PlainTextResponse(text or "", headers={"X-Compile-Run": pointed})
    # Legacy: an artifact whose compile predates run-keyed logs.
    return PlainTextResponse(await _read(procedural_log_key(key)) or "", headers={"X-Compile-Run": ""})


@router.get("/scopes/{scope}/procedural-models/{model_id}/stats")
async def api_procedural_stats(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """Return the quantity take-off computed alongside a compiled GLB.

    The frontend passes the GLB ``derived_key`` (from the compile/preview
    response) as ``?key=``; the stats are that key's ``.stats.json`` sibling
    (:func:`procedural_stats_key`). A model with no such sibling (a capability engine /
    STEP-IFC imports) returns ``{"available": false}`` (HTTP 200) so the panel
    can degrade gracefully to a muted "take-off not available" state rather
    than erroring."""
    import json as _json

    from ..procedural import PROCEDURAL_PREFIX, procedural_stats_key

    await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    key = (request.query_params.get("key") or "").strip()
    if not key:
        raise HTTPException(status_code=400, detail="key (derived GLB key) query param is required")
    if not key.startswith(f"{PROCEDURAL_PREFIX}{model_id}/"):
        raise HTTPException(status_code=400, detail="key is not a derived artifact of this model")
    try:
        data = await ctx.storage.get_bytes(scope_obj, procedural_stats_key(key))
    except Exception:
        return JSONResponse({"available": False})
    try:
        stats = _json.loads(data.decode("utf-8"))
    except Exception:
        return JSONResponse({"available": False})
    return JSONResponse({"available": True, "stats": stats})


@router.get("/scopes/{scope}/procedural-models/{model_id}/stats/export")
async def api_procedural_stats_export(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> Response:
    """Export the take-off as a whole-model Excel workbook (``fmt=xlsx``, one
    sheet per discipline + COGs + Overview) or the active tab as ``fmt=csv``.

    Built on the fly from the stored ``.stats.json`` sibling (cheap; no worker
    job) via :func:`ada.topo_model.takeoff.takeoff_to_xlsx_bytes` /
    ``takeoff_to_csv``. 404 when no stats sidecar exists for the given GLB
    ``?key=``."""
    import json as _json

    # ada.core.takeoff_tables, not ada.topo_model.takeoff: the slim image ships the former only.
    from ada.core.takeoff_tables import takeoff_to_csv, takeoff_to_xlsx_bytes

    from ..procedural import PROCEDURAL_PREFIX, procedural_stats_key

    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    key = (request.query_params.get("key") or "").strip()
    fmt = (request.query_params.get("fmt") or "xlsx").strip().lower()
    tab = (request.query_params.get("tab") or "overview").strip().lower()
    if not key:
        raise HTTPException(status_code=400, detail="key (derived GLB key) query param is required")
    if not key.startswith(f"{PROCEDURAL_PREFIX}{model_id}/"):
        raise HTTPException(status_code=400, detail="key is not a derived artifact of this model")
    if fmt not in ("xlsx", "csv"):
        raise HTTPException(status_code=400, detail="fmt must be 'xlsx' or 'csv'")
    try:
        data = await ctx.storage.get_bytes(scope_obj, procedural_stats_key(key))
        stats = _json.loads(data.decode("utf-8"))
    except Exception:
        raise HTTPException(status_code=404, detail="no take-off stats available for this model")
    base = str(row.get("name") or model_id)
    safe = "".join(c if (c.isalnum() or c in "-_") else "_" for c in base) or "model"
    if fmt == "csv":
        body = takeoff_to_csv(stats, tab)
        filename = f"{safe}_stats_{tab}.csv"
        return Response(
            content=body,
            media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )
    xlsx = takeoff_to_xlsx_bytes(stats)
    filename = f"{safe}_stats.xlsx"
    return Response(
        content=xlsx,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/scopes/{scope}/procedural-models/{model_id}/propose-relocations")
async def api_procedural_propose_relocations(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """Enqueue a search for the minimum set of equipment relocations that make
    the model's runs route cleanly. Mirrors :func:`api_procedural_compile`, but
    the worker produces a JSON proposal document (not a GLB) at ``derived_key``.

    No cache short-circuit: the search always re-runs (it's cheap-ish and the
    layout may have changed since the last run), overwriting the previous
    proposals in place. The frontend polls ``convertStatus(job_id)`` then GETs
    the relocations blob via ``GET /api/scopes/{scope}/blobs/{derived_key}`` —
    a JSON ``{proposals, unresolved, baseline_problems}`` document. Relocations
    are proposals only; applying them is a separate, explicit user action."""
    from ..procedural import procedural_relocations_key

    pool = getattr(request.app.state, "db_pool", None)
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    derived_key = procedural_relocations_key(row["id"])

    ctx.jobs.require("procedural_relocations")

    job = await ctx.jobs.submit(
        JobRequest(
            source_key=procedural_relocations_job_key(row["id"], row["revision"]),
            target_format="procedural_relocations",
            scope=scope_obj,
            feature="procedural_relocations",
            conversion_options={"model_id": row["id"], "revision": row["revision"]},
            derived_key=derived_key,
            force_rebuild=True,
            inprocess_inputs={"model_row": row, "db_pool": pool},
        )
    )
    return JSONResponse({"job_id": job.job_id, "derived_key": derived_key})


# ── Excel export / import ─────────────────────────────────────────
#
# Round-trip a procedural model through the OWNING engine's Excel workbook,
# delegated to the worker (the engine's capability pool does the read/write).
# Export mirrors /compile (revision-keyed cache + capability routing); import
# is a two-step: upload+detect (dependency-free _ADA_META peek), then enqueue.

# Whether an engine HAS an Excel format is the engine's own say, read off its
# manifest (``supports_excel``): a built-in's static doc, a scope's
# database row, or the spec its registration advertises
# (``register_procedural_engine_capabilities(supports_excel=...)``). Core keeps no
# list of slugs. Kept ada-free (slim API).


async def procedural_engine_manifest(queue: JobQueue, pool, scope_obj: Scope, engine: str | None) -> dict | None:
    """The manifest doc of ``engine`` as this server can see it: a built-in's static
    doc, the scope's database row (which wins, as everywhere), else the spec a live
    worker advertises -- or, on a queue-less server, the one this process registered.
    None for an engine nobody describes."""
    from ada.core.engine_specs import is_offerable, manifest_from_spec

    from .procedural_engines import builtin_engine_doc, local_engine_specs

    slug = engine or "adapy-default"
    builtin = builtin_engine_doc(slug)
    if builtin is not None:
        return builtin
    if pool is not None:
        eng = await db_module.get_procedural_engine_by_slug(
            pool, scope_kind=scope_obj.kind, scope_id=scope_obj.id, slug=slug
        )
        if eng is not None:
            return eng.get("doc") or {}
    if queue.enabled:
        spec = (await live_worker_specs(queue, "procedural_engine_specs")).get(slug)
    else:
        spec = local_engine_specs(queue).get(slug)
    return manifest_from_spec(spec) if spec is not None and is_offerable(spec) else None


def require_excel_format(engine: str | None, manifest: dict | None) -> None:
    """400 when the engine's manifest says it has no Excel format (``supports_excel:
    false``). An engine that says nothing keeps the Excel format it always had."""
    from ada.core.engine_specs import has_excel_format

    if not has_excel_format(manifest):
        raise HTTPException(status_code=400, detail=f"engine {engine!r} has no Excel format")


async def procedural_engine_capability(
    queue: JobQueue, pool, scope_obj: Scope, engine: str | None, *, manifest: dict | None = None
) -> str | None:
    """The worker capability that owns a non-default engine's Excel format
    (its ``worker_capability``), so export/import routes to that pool. None for
    the default / built-in engines (base pool). ``manifest`` is the engine's
    :func:`procedural_engine_manifest` when the caller already has it."""
    if not engine or engine == "adapy-default":
        return None
    if not queue.enabled:
        # No queue: the job runs in this server's process, where a capability names
        # no pool.
        return None
    if manifest is None:
        manifest = await procedural_engine_manifest(queue, pool, scope_obj, engine)
    if manifest is None or manifest.get("kind") == "builtin":
        return None
    return manifest.get("worker_capability")


@router.post("/scopes/{scope}/procedural-models/{model_id}/export-xlsx")
async def api_procedural_export_xlsx(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """Enqueue an export of the model's committed revision to its engine's
    Excel workbook. Mirrors :func:`api_procedural_compile`: revision-keyed
    cache short-circuit, ``?force=true`` to rebuild, engine → capability
    routing. The worker writes the ``.xlsx`` to ``derived_key``; the frontend
    polls ``convertStatus`` then downloads the blob as an attachment."""
    from ..procedural import procedural_xlsx_export_key

    force = (request.query_params.get("force") or "").strip().lower() in ("1", "true", "yes")
    engine = (request.query_params.get("engine") or "").strip() or None

    pool = getattr(request.app.state, "db_pool", None)
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    # Honour the model's declared engine unless overridden (as /compile does);
    # "adapy-default" collapses to the bare (built-in) key.
    if engine is None:
        declared = (row.get("engine") or "").strip()
        engine = declared or None
        if engine == "adapy-default":
            engine = None
    manifest = await procedural_engine_manifest(ctx.queue, pool, scope_obj, engine)
    require_excel_format(engine, manifest)

    derived_key = procedural_xlsx_export_key(row["id"], row["revision"], engine)
    if not force and await ctx.storage.exists(scope_obj, derived_key):
        return JSONResponse({"job_id": None, "derived_key": derived_key, "cached": True})
    ctx.jobs.require("procedural_export")

    target_capability = await procedural_engine_capability(ctx.queue, pool, scope_obj, engine, manifest=manifest)
    job = await ctx.jobs.submit(
        JobRequest(
            source_key=procedural_export_xlsx_job_key(row["id"], row["revision"]),
            target_format="procedural_export_xlsx",
            scope=scope_obj,
            feature="procedural_export",
            conversion_options={"model_id": row["id"], "revision": row["revision"], "engine": engine},
            derived_key=derived_key,
            force_rebuild=force,
            target_capability=target_capability,
            # A queue-less server exports in-process from the row this route just read.
            inprocess_inputs={"model_row": row, "db_pool": pool},
        )
    )
    return JSONResponse({"job_id": job.job_id, "derived_key": derived_key, "cached": False})


@router.post("/scopes/{scope}/procedural-models/{model_id}/export-model")
async def api_procedural_export_model(
    request: Request,
    model_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
) -> JSONResponse:
    """Enqueue an export of the model's committed revision to a downloadable CAD
    / analysis file. ``?format=ifc`` serializes the DETAIL model (beams, plates,
    joints — the clash cuts ride along as IfcRelVoidsElement voids, equipment as
    IfcPump/IfcTank/…); ``?format=gxml`` serializes the SIMULATION model as a
    Genie concept XML, and ``?format=gnx`` as a Genie workspace (the same XML,
    zipped the way Genie saves one). Mirrors :func:`api_procedural_export_xlsx` (revision-keyed
    cache, ``?force=true`` to rebuild). Built-in engine only — a non-default
    engine emits GLB, not an in-process ada assembly the writers need. The
    worker writes ``derived_key``; the frontend polls then downloads the blob."""
    from ..procedural import procedural_model_export_key

    fmt = (request.query_params.get("format") or "").strip().lower()
    if fmt not in ("ifc", "gxml", "gnx"):
        raise HTTPException(status_code=400, detail="format must be 'ifc', 'gxml' or 'gnx'")
    force = (request.query_params.get("force") or "").strip().lower() in ("1", "true", "yes")
    # IFC only: splice real catalog CAD geometry for equipment (default on). A
    # falsy value renders equipment as placeholder boxes; gxml ignores it (it
    # always exports equipment as its Genie concept type).
    cad_raw = (request.query_params.get("cad") or "").strip().lower()
    cad_equipment = fmt == "ifc" and cad_raw not in ("0", "false", "no")

    pool = getattr(request.app.state, "db_pool", None)
    row = await get_model_in_scope(model_store(request, ctx), model_id, scope_obj)
    engine = (row.get("engine") or "").strip()
    if engine and engine != "adapy-default":
        raise HTTPException(
            status_code=400,
            detail=f"IFC/Genie export is only available for the built-in engine, not {engine!r}",
        )

    # IFC = the detail model (with its fabrication detailing); Genie (XML or
    # workspace) = the sim model.
    lod = "detail" if fmt == "ifc" else "sim"
    detailing = (row.get("doc") or {}).get("detailing") if fmt == "ifc" else None

    derived_key = procedural_model_export_key(row["id"], row["revision"], fmt, cad_equipment=cad_equipment)
    # Equipment (and, for gxml, systems) are resolved live from the catalog at
    # export — so a catalog edit must invalidate a cached export too.
    catalog_fp = await catalog_fingerprint_for(pool, scope_obj, row.get("doc") or {}, catalogs_here(request, ctx))
    if not force and await ctx.storage.exists(scope_obj, derived_key):
        if not await catalog_cache_stale(ctx.storage, scope_obj, derived_key, catalog_fp):
            return JSONResponse({"job_id": None, "derived_key": derived_key, "cached": True})
        force = True
    ctx.jobs.require("procedural_export")

    job = await ctx.jobs.submit(
        JobRequest(
            source_key=procedural_export_model_job_key(row["id"], row["revision"], fmt),
            target_format="procedural_export_model",
            scope=scope_obj,
            feature="procedural_export",
            conversion_options={
                "model_id": row["id"],
                "revision": row["revision"],
                "export_format": fmt,
                "lod": lod,
                "detailing": detailing,
                "cad_equipment": cad_equipment,
                "catalog_fingerprint": catalog_fp,
            },
            derived_key=derived_key,
            force_rebuild=force,
            target_capability=None,
            inprocess_inputs={"model_row": row, "db_pool": pool},
        )
    )
    return JSONResponse({"job_id": job.job_id, "derived_key": derived_key, "cached": False})


@router.post("/scopes/{scope}/procedural-models/import-xlsx/upload")
async def api_procedural_import_xlsx_upload(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_of_upload),
) -> JSONResponse:
    """Stage an uploaded ``.xlsx`` for import and auto-detect its owning engine.

    The workbook (octet-stream body) is stored under a hidden per-upload token;
    its ``_ADA_META`` sheet is read dependency-free (stdlib zip/xml) to detect
    which engine authored it. Returns ``{source_key, engine, package,
    package_version, schema_version}``; ``engine`` is ``null`` for a hand-made /
    legacy workbook (no ``_ADA_META``), which is the frontend's cue to PROMPT
    the user to choose an engine before calling ``/import-xlsx``."""
    import uuid

    from ..procedural import (
        ADA_META_KEY_ENGINE,
        ADA_META_KEY_PACKAGE,
        ADA_META_KEY_PACKAGE_VERSION,
        ADA_META_KEY_SCHEMA_VERSION,
        procedural_import_source_key,
        read_ada_meta_from_xlsx_bytes,
    )

    data = await request.body()
    if not data:
        raise HTTPException(status_code=400, detail="empty body")
    if len(data) > DIRECT_UPLOAD_THRESHOLD_BYTES:
        raise HTTPException(status_code=413, detail="workbook too large to import")

    source_key = procedural_import_source_key(uuid.uuid4().hex)
    await ctx.storage.put_bytes(scope_obj, source_key, data)

    meta = read_ada_meta_from_xlsx_bytes(data) or {}
    engine = (meta.get(ADA_META_KEY_ENGINE) or "").strip() or None
    return JSONResponse(
        {
            "source_key": source_key,
            "engine": engine,
            "package": meta.get(ADA_META_KEY_PACKAGE),
            "package_version": meta.get(ADA_META_KEY_PACKAGE_VERSION),
            "schema_version": meta.get(ADA_META_KEY_SCHEMA_VERSION),
        }
    )


@router.post("/scopes/{scope}/procedural-models/import-xlsx", status_code=201)
async def api_procedural_import_xlsx(
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Enqueue an import of a previously-uploaded workbook into a NEW model.

    Body: ``{source_key, engine, name}`` — ``source_key`` from
    ``/import-xlsx/upload``; ``engine`` the detected or user-chosen slug;
    ``name`` the new model's name. The engine's capability pool parses the
    workbook into a procedural doc and creates the model; the frontend polls
    ``convertStatus`` then GETs the JSON result blob to learn the new
    ``model_id``."""
    from ..procedural import PROCEDURAL_PREFIX, procedural_import_result_key

    # The store the new model lands in: postgres, or (no database, no queue) the file store.
    model_store(request, ctx)
    pool = getattr(request.app.state, "db_pool", None)
    body = await request.json()
    source_key = (body.get("source_key") or "").strip()
    name = (body.get("name") or "").strip()
    if not source_key or not source_key.startswith(f"{PROCEDURAL_PREFIX}_import/"):
        raise HTTPException(status_code=400, detail="source_key (from /import-xlsx/upload) is required")
    if not name:
        raise HTTPException(status_code=400, detail="name (str) is required")
    # Named (detected from the workbook, or the user's pick), else the deployment's default.
    engine = await new_model_engine(request, scope_obj, ctx, body.get("engine"))
    if engine == "adapy-default":
        engine = None
    manifest = await procedural_engine_manifest(ctx.queue, pool, scope_obj, engine)
    require_excel_format(engine, manifest)
    ctx.jobs.require("procedural_import")

    target_capability = await procedural_engine_capability(ctx.queue, pool, scope_obj, engine, manifest=manifest)
    derived_key = procedural_import_result_key(source_key)
    job = await ctx.jobs.submit(
        JobRequest(
            source_key=procedural_import_job_key(source_key),
            target_format="procedural_import_xlsx",
            scope=scope_obj,
            feature="procedural_import",
            conversion_options={
                "source_key": source_key,
                "engine": engine,
                "name": name,
                "created_by": user.sub,
            },
            derived_key=derived_key,
            force_rebuild=True,
            target_capability=target_capability,
            inprocess_inputs={"db_pool": pool},
        )
    )
    return JSONResponse({"job_id": job.job_id, "derived_key": derived_key}, status_code=201)
