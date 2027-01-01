"""Admin storage-view routes: ``GET /api/admin/scopes/{scope}/files``
(enriched per-scope listing with format + derived-blob info), ``DELETE
/api/admin/scopes/{scope}/blobs/{key}`` (cascade delete), and the
key-management trio ``keys/move-to-folder``, ``keys/rename`` and
``keys/copy-from``.

Scoped via ``open_scope``, the access check of the user-facing storage
routes (``routes/storage.py``) without their question about a simulation
run's files: an admin manages those whoever may see the run. Admins still need scope access
(member of the project, owner of the user scope, etc.); shared scope is
open to any authed user. ``keys/copy-from`` is what lets an admin populate
a corpus scope from another one.

Extracted from ``create_app``; see ``routes/__init__`` for the pattern.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from ada.config import logger

from .. import auth as auth_module
from ..auth import User
from ..derived_cache import disown_leftovers
from ..overview_requests import ask_for_overviews_of_keys
from ..scope import Scope
from ..scope import can_access as scope_can_access
from ..storage_ops import delete_blob_cascade, derived_source_of, move_keys_to_folder
from .deps import (
    RestContext,
    format_label,
    open_scope,
    optional_pool,
    parse_move_body,
    parse_rename_body,
    parse_scope,
    resolve_project_scope,
    rest_context,
)
from .storage import rename_with_status

router = APIRouter()


@router.get("/scopes/{scope}/files")
async def admin_storage_list(
    request: Request,
    scope_obj: Scope = Depends(open_scope),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ..converter import is_derived_key, supported_targets_for
    from ..converters.keys import is_derived_data_key, is_record_key

    files = await ctx.storage.list(scope_obj)
    sources: dict[str, dict] = {}
    derived_index: dict[str, list[dict]] = {}

    for f in files:
        if is_derived_data_key(f.key) and not is_derived_key(f.key):
            # Derived or system data other than the convert cache (utility overlays, the
            # connection tool's joints, staging, ...): not user files, not a source's products.
            continue
        if is_record_key(f.key):
            continue  # what a result was made from: bookkeeping, not a result
        if is_derived_key(f.key):
            parsed = derived_source_of(f.key)
            if parsed is None:
                continue  # malformed derived key — ignore quietly
            src_key, target = parsed
            derived_index.setdefault(src_key, []).append(
                {
                    "format": target,
                    "key": f.key,
                    "size": f.size,
                    "last_modified": f.last_modified,
                }
            )
        else:
            sources[f.key] = {
                "key": f.key,
                "size": f.size,
                "last_modified": f.last_modified,
                "format": format_label(f.key),
                "available_targets": supported_targets_for(f.key),
                "derived": [],
            }

    for src_key, derived_list in derived_index.items():
        entry = sources.get(src_key)
        if entry is None:
            # Orphan — derived blob without its source. Surface it
            # as a synthetic entry so the admin can clean it up.
            sources[src_key] = {
                "key": src_key,
                "size": 0,
                "last_modified": None,
                "format": format_label(src_key),
                "available_targets": [],
                "orphan": True,
                "derived": derived_list,
            }
        else:
            entry["derived"] = derived_list

    out = sorted(
        sources.values(),
        key=lambda e: e.get("last_modified") or "",
        reverse=True,
    )
    return JSONResponse({"files": out})


@router.delete("/scopes/{scope}/blobs/{key:path}")
async def admin_storage_delete(
    key: str,
    request: Request,
    scope_obj: Scope = Depends(open_scope),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    result = await delete_blob_cascade(ctx.storage, scope_obj, key)
    ask_for_overviews_of_keys(ctx, scope_obj, result["deleted"])
    await ctx.audit(
        request,
        user,
        scope_obj,
        "delete",
        key=key.lstrip("/"),
        status="ok",
        error="; ".join(result["errors"]) or None,
    )
    return JSONResponse(result)


@router.delete("/scopes/{scope}/derived")
async def admin_storage_purge_derived(
    request: Request,
    source: str | None = None,
    scope_obj: Scope = Depends(open_scope),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Delete every derived product in the scope -- or, with ``?source=<key>``, every derived product of
    that one source: one listing of the prefix and batched deletes (S3 multi-object delete).

    What "Clear all derived" in the admin storage tab calls. It used to send one DELETE per derived
    file from the browser -- thousands at once, which the browser itself aborted part way (and each
    FEA one listed the whole scope). Sources are untouched; a Convert regenerates what is needed.
    Returns ``{"deleted": n, "errors": [keys]}``.
    """
    src = source.lstrip("/") if source else None
    # Listings match whole path segments, so a source's derived files are found by listing its
    # directory and keeping the keys that parse back to exactly this source (not "a.step.v2" for
    # "a.step").
    prefix = f"_derived/{src.rsplit('/', 1)[0]}/" if src and "/" in src else "_derived/"
    keys = [entry.key for entry in await ctx.storage.list_prefix(scope_obj, prefix)]
    if src:
        keys = [k for k in keys if (derived_source_of(k) or ("",))[0] == src]
    failed = await ctx.storage.delete_many(scope_obj, keys)
    if not src:
        # "Clear all derived" also clears the procedural compiles of the old
        # per-revision scheme (never the models' current stored compiles).
        from ..procedural_compiled import sweep_legacy_compiles

        keys = keys + await sweep_legacy_compiles(ctx.storage, scope_obj)
    await ctx.audit(
        request,
        user,
        scope_obj,
        "delete",
        key=f"_derived/{src}" if src else prefix,
        status="ok" if not failed else "error",
        error=f"{len(failed)} of {len(keys)} derived blobs not deleted" if failed else None,
    )
    return JSONResponse({"deleted": len(keys) - len(failed), "errors": failed})


@router.delete("/scopes/{scope}/procedural-compiles/legacy")
async def admin_storage_purge_legacy_compiles(
    request: Request,
    scope_obj: Scope = Depends(open_scope),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Delete every procedural compile artifact of the old per-revision / per-preview
    scheme in the scope (``_procedural/{id}/r{rev}…glb`` with its sidecars, and
    ``preview/``), plus structural handoffs a failed detailing stage left behind.

    A model's own old objects already go the next time it is compiled (the lazy sweep
    in ``procedural_compiled.store_compiled``); this is for the models nobody compiles
    again. The stored compiles, model records, run logs and exports are untouched.
    Returns ``{"deleted": n, "errors": [keys]}``."""
    from ..procedural import PROCEDURAL_PREFIX
    from ..procedural_compiled import sweep_legacy_compiles

    deleted = await sweep_legacy_compiles(ctx.storage, scope_obj)
    handoffs = [
        e.key
        for e in await ctx.storage.list_prefix(scope_obj, PROCEDURAL_PREFIX)
        if e.key.count("/") == 3 and e.key.split("/")[2] == "structural"
    ]
    failed = await ctx.storage.delete_many(scope_obj, handoffs) if handoffs else []
    await ctx.audit(request, user, scope_obj, "delete", key=PROCEDURAL_PREFIX, status="ok" if not failed else "error")
    return JSONResponse({"deleted": len(deleted) + len(handoffs) - len(failed), "errors": failed})


@router.post("/scopes/{scope}/keys/move-to-folder")
async def admin_keys_move_to_folder(
    request: Request,
    scope_obj: Scope = Depends(open_scope),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Batch-move source keys to a destination folder prefix.

    Body: ``{"keys": [...], "folder": "..."}``. Each source key
    is renamed to ``<folder>/<basename(src_key)>`` within the
    same scope, with derived siblings cascading (see
    storage_ops.move_keys_to_folder). Per-key failures don't
    abort the batch — the caller gets ``{moved, failed}``.
    """

    keys, folder = await parse_move_body(request)
    result = await move_keys_to_folder(ctx.storage, scope_obj, keys, folder, optional_pool(request))
    ask_for_overviews_of_keys(ctx, scope_obj, (e[k] for e in result["moved"] for k in ("old", "new")))
    for entry in result["moved"]:
        await ctx.audit(
            request,
            user,
            scope_obj,
            "move",
            key=entry["old"],
            status="ok",
            error="; ".join(entry["siblings_failed"]) or None,
        )
    return JSONResponse(result)


@router.post("/scopes/{scope}/keys/rename")
async def admin_keys_rename(
    request: Request,
    scope_obj: Scope = Depends(open_scope),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Rename a single source key (derived siblings cascade)."""
    old_key, new_key = await parse_rename_body(request)
    # routes/storage.py's rename_with_status, shared with the user-facing
    # rename route — see that module's docstring.
    result = await rename_with_status(ctx.storage, scope_obj, old_key, new_key, optional_pool(request))
    ask_for_overviews_of_keys(ctx, scope_obj, [old_key, new_key])
    await ctx.audit(request, user, scope_obj, "rename", key=old_key, status="ok")
    return JSONResponse(result)


@router.post("/scopes/{scope}/keys/copy-from")
async def admin_keys_copy_from(
    request: Request,
    scope_obj: Scope = Depends(open_scope),  # destination scope (e.g. a corpus)
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Server-side copy source keys from another scope into this one.

    Body: ``{"src_scope": "user:me", "keys": [...]}``. Each key is copied
    (Garage / S3 CopyObject — no download/reupload) from ``src_scope`` to the
    same key in the path scope. The caller must be able to read ``src_scope``.
    Per-key reporting: ``{copied, skipped, failed}`` — a key that already
    exists in the destination is reported under ``skipped`` (a no-op, not an
    error, so recursive folder copies tolerate partial overlap); a missing
    source, derived-key reject, or backend error lands in ``failed``. Nothing
    aborts the batch.
    """
    from ..converter import is_derived_key

    pool = getattr(request.app.state, "db_pool", None)
    body = await request.json()
    src_raw = body.get("src_scope")
    raw_keys = body.get("keys")
    if not isinstance(src_raw, str) or not src_raw.strip():
        raise HTTPException(status_code=400, detail="src_scope required")
    if not isinstance(raw_keys, list) or not raw_keys:
        raise HTTPException(status_code=400, detail="keys must be a non-empty list")
    if any(not isinstance(k, str) or not k.strip() for k in raw_keys):
        raise HTTPException(status_code=400, detail="every key must be a non-empty string")

    src_scope = await resolve_project_scope(pool, parse_scope(src_raw.strip(), user))
    if not await scope_can_access(user, src_scope, pool):
        raise HTTPException(status_code=403, detail="forbidden: source scope")
    if src_scope.prefix() == scope_obj.prefix():
        raise HTTPException(status_code=400, detail="source and destination scope are the same")

    # Dedup while preserving order.
    seen: set[str] = set()
    keys: list[str] = []
    for raw in raw_keys:
        cleaned = raw.strip().lstrip("/")
        if cleaned and cleaned not in seen:
            seen.add(cleaned)
            keys.append(cleaned)

    # Snapshot destination keys so we can skip collisions without a HEAD per file.
    dst_keys = {f.key for f in await ctx.storage.list(scope_obj)}

    copied: list[dict] = []
    skipped: list[dict] = []
    failed: list[dict] = []
    for key in keys:
        if is_derived_key(key):
            failed.append({"key": key, "reason": "cannot copy derived blobs"})
            continue
        if key in dst_keys:
            skipped.append({"key": key, "reason": "already in corpus"})
            continue
        try:
            # overwrite=True for the same S3 reason as rename above (the safe
            # default raises ``copy-if-not-exists not supported``); the
            # application-layer dst_keys pre-check is the real collision guard.
            await disown_leftovers(ctx.storage, scope_obj, key, dst_keys)
            await ctx.storage.copy(src_scope, key, scope_obj, key, overwrite=True)
        except Exception:
            # Full detail is logged; return a generic reason so backend/stack-trace
            # text isn't exposed in the response (CodeQL py/stack-trace-exposure).
            logger.exception("admin: copy failed for %s (%s -> %s)", key, src_raw, scope_obj.prefix())
            failed.append({"key": key, "reason": "copy failed"})
            continue
        dst_keys.add(key)
        copied.append({"key": key})
        await ctx.audit(request, user, scope_obj, "copy", key=key, status="ok")

    return JSONResponse({"copied": copied, "skipped": skipped, "failed": failed})
