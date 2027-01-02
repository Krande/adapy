"""User-facing storage/asset routes: the file listing, overlay listing, blob
GET/PUT/DELETE (with byte-range support on GET), key move/rename, the
pyodide-driven derived-blob PUT, and the presigned upload/download flow
(``upload-url``, ``upload-complete``, ``upload-progress``, ``download-url``).

Needs storage + the job queue (through :class:`~.deps.RestContext`).
:func:`rename_with_status` is also called from the admin key-rename route
in :mod:`~.admin_storage` (``POST /api/admin/scopes/{scope}/keys/rename``),
which is why it is a plain function taking ``storage`` explicitly rather
than a route-local closure.

Extracted from ``create_app``; see ``routes/__init__`` for the pattern.
"""

from __future__ import annotations

import io
import posixpath
import zipfile
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from ada.config import logger

from .. import auth as auth_module
from .. import pending_uploads, waiting_uploads
from ..auth import User
from ..converters.keys import is_file_sidecar_key
from ..derived_cache import file_meta_usable, version_of
from ..overview_requests import ask_for_overviews_of_keys
from ..presign import PresignOverridesUnavailable
from ..replacing import (
    ReplaceRefused,
    Write,
    ask,
    check_may_write,
    may_write,
    one_writer,
)
from ..scope import Scope
from ..storage import InvalidKey, Storage
from ..storage_ops import (
    delete_blob_cascade,
    derived_source_of,
    move_keys_to_folder,
    rename_key_cascade,
)
from .body_limits import (
    read_body_limited,
    read_storage_stream_limited,
    validate_zip_limits,
)
from .deps import (
    DIRECT_UPLOAD_THRESHOLD_BYTES,
    UPLOAD_URL_TTL_SECONDS,
    RestContext,
    content_encoding_for,
    format_label,
    is_accepted_source,
    optional_pool,
    parse_move_body,
    parse_rename_body,
    rest_context,
    scope_from_path,
    scope_of_upload,
)
from .key_access import reject_preference_key, require_key_access
from .report_scope import scope_with_reports, watched
from .run_access import hidden_runs, run_id_of_key

router = APIRouter()

#: Maximum piece size fetched per ``storage.get_range`` call when streaming a 206 byte range.
RANGE_CHUNK_BYTES: int = 1024 * 1024

#: Uncompressed archive limits for uploaded ``.adafea`` ZIP bundles.
ADAFEA_ZIP_MAX_FILES: int = 256
ADAFEA_ZIP_MAX_MEMBER_BYTES: int = 64 * 1024 * 1024
ADAFEA_ZIP_MAX_TOTAL_BYTES: int = 200 * 1024 * 1024


@router.get("/scopes/{scope}/files")
async def api_scope_files(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    include_derived: bool = False,
    prefix: str | None = None,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ..converter import (
        HIDDEN_PREFIXES,
        is_derived_key,
        is_hidden_key,
        is_image_asset_key,
        supported_targets_for,
    )
    from ..converters.keys import is_derived_data_key, is_record_key

    storage = ctx.storage

    if not include_derived:
        # Default — hide internal namespaces (_derived/ convert cache + _overlays/
        # auto-disposed utility overlays). Those blobs aren't user files. Convert +
        # download surfaces the derived ones explicitly when needed.
        #
        # Skip them in the STORAGE layer rather than filtering here: an audited scope holds
        # far more derived blobs than files (the corpus: ~28k against 141), so filtering after
        # a full listing made this endpoint O(audit history) — ~1.6 s to return 9 KB, against
        # 30 ms for an unaudited scope with the same file count. is_hidden_key still runs; it
        # is now cheap agreement rather than the mechanism.
        if prefix:
            # Bounded listing: the backend enumerates only that sub-prefix. The asset browser
            # asks for one collection at a time (`assets/<collection>/`), and a scope holds far
            # more derived blobs than files, so the unbounded walk is what made this endpoint
            # O(audit history). The hidden-key filter below still applies, so naming a hidden
            # prefix here does NOT reveal it -- include_derived remains the only way in.
            files = await storage.list_prefix(scope_obj, prefix)
        else:
            files = await storage.list(scope_obj, skip_prefixes=HIDDEN_PREFIXES)
        # Per-file siblings (an export's `.meta.json` / `.thumb.png`, a folder's `_export.json`)
        # are metadata ABOUT files; they are read by key, never listed as files of their own.
        rows = {
            f.key: {"key": f.key, "size": f.size}
            for f in files
            if not is_hidden_key(f.key) and not is_file_sidecar_key(f.key)
        }
        # A key with a pending upload gets the "uploading" fields whether or
        # not it already appears above — present-but-pending means the PUT
        # landed and /upload-complete simply hasn't run yet; absent-but-
        # pending means it either has not landed or the store does not hide
        # a partial object from a concurrent listing. Either way the caller
        # should not treat it as ready.
        for key, pending in pending_uploads.list_for_scope(scope_obj).items():
            fields = pending.as_dict()
            if key in rows:
                # Real bytes are already listed with a real size — a
                # missing size_hint must not clobber it back to 0.
                fields.pop("size", None)
                rows[key].update(fields)
            else:
                rows[key] = {"key": key, **fields}
        return JSONResponse({"files": list(rows.values())})

    files = await storage.list(scope_obj)
    # The files of a run the caller may not see are left out, as the run is from the list of runs.
    hidden = await hidden_runs(ctx, request, user, scope_obj, (f.key for f in files))
    if hidden:
        files = [f for f in files if run_id_of_key(f.key) not in hidden]

    # Convert-page mode — group every derived blob under its
    # source so the page can list pre-existing conversions next
    # to fresh upload rows. Same grouping the admin storage list
    # builds; same helpers reused (``derived_source_of`` parses
    # the full derived-key zoo including the streaming-FEA tree
    # and SIF step/field picks). Orphans (derived without a
    # source in this scope) are dropped here — the admin tab is
    # where you go to clean those up.
    sources: dict[str, dict] = {}
    derived_index: dict[str, list[dict]] = {}
    for f in files:
        if is_record_key(f.key):
            continue  # what a result was made from: bookkeeping, not a result
        if is_derived_key(f.key):
            parsed = derived_source_of(f.key)
            if parsed is None:
                continue
            src_key, target = parsed
            derived_index.setdefault(src_key, []).append(
                {
                    "format": target,
                    "key": f.key,
                    "size": f.size,
                    "last_modified": f.last_modified,
                }
            )
        elif is_file_sidecar_key(f.key) or is_image_asset_key(f.key) or is_derived_data_key(f.key):
            # a sibling of a file, an image kept in the scope, or derived / system data other than
            # the convert cache (the connection tool's joints, overlays, staging, ...): nothing to convert
            continue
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
        if entry is not None:
            entry["derived"] = derived_list
    # Same merge as the plain listing above, in this richer shape. A key
    # already in ``sources`` (the object landed; only /upload-complete
    # hasn't run) keeps its real size/format and gains the upload fields;
    # one that isn't there yet is added as a synthetic row so the convert
    # page shows "uploading" instead of the file simply not existing.
    for key, pending in pending_uploads.list_for_scope(scope_obj).items():
        fields = pending.as_dict()
        entry = sources.get(key)
        if entry is None:
            sources[key] = {
                "key": key,
                "last_modified": None,
                "format": format_label(key),
                "available_targets": supported_targets_for(key),
                "derived": [],
                **fields,
            }
        else:
            # Real bytes are already listed with a real size — a missing
            # size_hint must not clobber it back to 0.
            fields.pop("size", None)
            entry.update(fields)
    out = sorted(
        sources.values(),
        key=lambda e: e.get("last_modified") or "",
        reverse=True,
    )
    return JSONResponse({"files": out})


@router.get("/scopes/{scope}/overlays")
async def api_scope_overlays(
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    # Saved utility overlays (_overlays/<model-stem>.<utility>.glb) so the utils menu can
    # offer previously-generated merge/diff overlays for the loaded model. The client
    # filters by model stem — an overlay generated on MyModel only shows when
    # MyModel is loaded. Excluded from the normal file list (is_hidden_key).
    files = await ctx.storage.list(scope_obj)
    overlays = [
        {"key": f.key, "size": f.size, "last_modified": f.last_modified}
        for f in files
        if f.key.lstrip("/").startswith("_overlays/")
    ]
    overlays.sort(key=lambda o: o.get("last_modified") or "", reverse=True)
    return JSONResponse({"overlays": overlays})


async def _read_scope(ctx: RestContext, request: Request, scope_obj: Scope, key: str) -> Scope:
    """Where a READ of ``key`` through ``scope_obj``'s blob routes is served from: the provider
    store for a granted dataset's blob the store holds, else the scope (see
    ``provider_store.resolve_blob``). Writes never resolve: nobody writes provider data through a
    scope."""
    from .provider_store import resolve_blob

    pool = getattr(request.app.state, "db_pool", None)
    if pool is None or scope_obj.kind == "report":
        return scope_obj
    try:
        return await resolve_blob(ctx, pool, scope_obj, key.lstrip("/"))
    except Exception as exc:  # noqa: BLE001 - an unanswerable grant reads the scope's own copy, never more
        logger.warning("blob read %s: could not resolve the provider grants of %s: %s", key, scope_obj.prefix(), exc)
        return scope_obj


def _blob_version(head: dict | None) -> tuple[str | None, str | None, int] | None:
    if head is None:
        return None
    return (version_of(head), head.get("last_modified"), int(head["size"]))


async def _serve_blob_range(
    storage: Storage, request: Request, scope_obj: Scope, key: str, range_header: str
) -> Response | None:
    """Serve a single byte range of an identity-stored object as 206.

    Returns ``None`` (caller serves the whole object) when the range
    can't be honoured: a gzip-at-rest object, a malformed/multi-range
    header, or an unsatisfiable window. Only a single ``bytes=a-b``
    range is supported — that's all the FEA per-step fetch needs."""
    spec = range_header.strip()
    if not spec.lower().startswith("bytes=") or "," in spec:
        return None  # only single-range bytes= supported
    rng = spec[len("bytes=") :].strip()
    if "-" not in rng:
        return None
    start_s, end_s = rng.split("-", 1)
    try:
        # Ranges over a gzipped body would hand back compressed bytes;
        # let the caller serve the whole object instead.
        if await storage.is_gzip_stored(scope_obj, key):
            return None
        meta = await storage.head(scope_obj, key)
    except FileNotFoundError:
        raise HTTPException(status_code=404, detail=f"not found: {key}")
    if meta is None:
        raise HTTPException(status_code=404, detail=f"not found: {key}")
    size = int(meta["size"])
    try:
        if start_s == "":
            # suffix range: bytes=-N → last N bytes
            n = int(end_s)
            start = max(0, size - n)
            end = size - 1
        else:
            start = int(start_s)
            end = int(end_s) if end_s != "" else size - 1
    except ValueError:
        return None
    if start < 0 or start >= size or end < start:
        # 416 Range Not Satisfiable
        return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
    end = min(end, size - 1)
    length = end - start + 1
    chunk_size = max(1, RANGE_CHUNK_BYTES)
    first_len = min(length, chunk_size)
    expected_ver = _blob_version(meta)
    try:
        first_chunk = await storage.get_range(scope_obj, key, start, first_len)
    except Exception as exc:
        logger.warning("blob range fetch failed for %s [%d,%d]: %s", key, start, end, exc)
        return None
    if len(first_chunk) < first_len:
        logger.warning(
            "blob range short read for %s [%d,%d]: got %d of %d", key, start, end, len(first_chunk), first_len
        )
        return None
    if len(first_chunk) > first_len:
        first_chunk = first_chunk[:first_len]
    if length > first_len:
        try:
            cur_meta = await storage.head(scope_obj, key)
        except Exception as exc:
            logger.warning("blob range version check failed for %s: %s", key, exc)
            return None
        if _blob_version(cur_meta) != expected_ver:
            logger.warning("blob changed before range stream started for %s", key)
            return None

    async def _range_chunks() -> AsyncIterator[bytes]:
        yield first_chunk
        offset = start + len(first_chunk)
        remaining = length - len(first_chunk)
        while remaining > 0:
            before = await storage.head(scope_obj, key)
            if _blob_version(before) != expected_ver:
                raise RuntimeError(f"blob changed during range stream: {key}")
            want = min(remaining, chunk_size)
            piece = await storage.get_range(scope_obj, key, offset, want)
            after = await storage.head(scope_obj, key)
            if _blob_version(after) != expected_ver:
                raise RuntimeError(f"blob changed during range stream: {key}")
            if not piece:
                raise RuntimeError(f"short range read for {key} at {offset}")
            if len(piece) > remaining:
                piece = piece[:remaining]
            yield piece
            offset += len(piece)
            remaining -= len(piece)

    return StreamingResponse(
        _range_chunks(),
        status_code=206,
        media_type="application/octet-stream",
        headers={
            "Accept-Ranges": "bytes",
            "Content-Range": f"bytes {start}-{end}/{size}",
            "Content-Length": str(length),
        },
    )


def _run_id_of_key(key: str) -> str | None:
    """The run a key belongs to (:func:`~.run_access.run_id_of_key`), else None."""
    return run_id_of_key(key)


#: Tells an administrator that the record of the run whose file this is can't be read.
DAMAGED_RUN_HEADER = "X-Ada-Warning"
_DAMAGED_RUN = "the record of this simulation run is damaged"


async def _require_run_access(
    ctx: RestContext, request: Request, user: User, scope_obj: Scope, key: str
) -> dict | None:
    """Refuses a file of a run ``user`` may not see here; the run's record when the key is a run's, else None.

    * The record names a scope-gated provider that is not turned on: 403 ``plugin_access_off``
      (``plugin_access.RunAccess``).
    * The record is damaged, so who may see the run can't be told: 403, but for an administrator, who
      gets None and is told (:func:`_run_warning`).
    * The storage did not answer: 503, for everybody.
    * There is no record: None, a file like any other of the scope. A run's record is written before its
      first file and deleted after its last, so this is no run's file -- but for a run that was deleted
      while it was going, whose worker may still write: 404, as the run itself is."""
    from ada.simulation.runs import RunRecordError, deleted_key

    from ..plugin_access import RunAccess
    from ..simulation_runs import read_run

    run_id = _run_id_of_key(key)
    if run_id is None:
        return None
    try:
        marker = deleted_key(run_id)
    except ValueError:
        return None  # not a run's id, so not a run's directory
    try:
        record = await read_run(ctx.storage, scope_obj, run_id)
        deleted = record is None and await ctx.storage.exists(scope_obj, marker)
    except RunRecordError as exc:
        logger.warning("the record of simulation run %s in %s is damaged: %s", run_id, scope_obj.prefix(), exc)
        if not user.is_admin:
            raise HTTPException(
                status_code=403,
                detail=f"{_DAMAGED_RUN}, so its files can't be opened; an administrator can look at it",
            ) from exc
        request.state.run_warning = _DAMAGED_RUN
        return None
    except Exception as exc:  # noqa: BLE001 - no answer is no permission
        logger.warning("the record of simulation run %s in %s was not read: %s", run_id, scope_obj.prefix(), exc)
        raise HTTPException(
            status_code=503, detail="the storage did not answer for this simulation run; try again"
        ) from exc
    if deleted:
        raise HTTPException(status_code=404, detail=f"not found: {key}")
    if record is None:
        return None
    (await RunAccess.load(optional_pool(request), user, scope_obj)).require(record)
    return record


def _run_warning(request: Request) -> dict[str, str]:
    """The header that tells an administrator of a damaged run record; empty for everything else."""
    warning = getattr(request.state, "run_warning", None)
    return {DAMAGED_RUN_HEADER: warning} if warning else {}


@router.get("/scopes/{scope}/blobs/{key:path}")
async def api_scope_blob_get(
    key: str,
    request: Request,
    scope_obj: Scope = Depends(scope_with_reports("path", "key")),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    from ..converter import is_derived_key, is_simulation_key
    from ..simulation_relay import relay_of

    storage = ctx.storage
    record = await require_key_access(ctx, request, user, scope_obj, key)
    # An artefact of a run handed off to a remote Ada Studio is read from the remote, ranges and all.
    relay = relay_of(request)
    if relay is not None and record is not None and record.get("remote") and is_simulation_key(key):
        return await relay.proxy_blob(record, key, request)
    # A granted provider dataset's blob -- a delivery's mesh ``url``, a build's derived key -- is
    # read from the provider store through THIS scope's route, so the viewer never names the store
    # (``provider_store.resolve_blob``: the grant AND the store's copy, else the scope's own). The
    # audit row stays the reader's scope: it records who read, not where the bytes lay.
    read_scope = await _read_scope(ctx, request, scope_obj, key)
    # ``?of=<file>``: a sidecar picture is wanted only while it shows that file as it is now. The
    # files of one stem share it, so its own key does not say which one is meant.
    of = (request.query_params.get("of") or "").strip().lstrip("/")
    if of and is_file_sidecar_key(key) and not await file_meta_usable(storage, read_scope, of):
        raise HTTPException(status_code=404, detail=f"no picture of {of} as it is now")

    # Range support — lets the FEA viewer pull a single step out of a
    # multi-step field blob instead of downloading the whole stack of
    # steps. Only valid for identity-stored objects; gzip-at-rest blobs
    # (manifest JSON, legacy field blobs) are served whole with
    # Content-Encoding so the browser auto-decompresses.
    #
    # The range can arrive two ways: the standard ``Range`` header, or
    # ``?range_start=&range_end=`` query params. The query-param form is
    # proxy-proof — some ingresses/CDNs (notably on the mobile path)
    # strip the Range *header*, which would silently fall back to a
    # whole-blob download; a query string always survives.
    qp = request.query_params
    range_header = request.headers.get("range")
    if "range_start" in qp:
        rs = (qp.get("range_start") or "").strip()
        re_ = (qp.get("range_end") or "").strip()
        if rs:
            range_header = f"bytes={rs}-{re_}"
    if range_header:
        served = await _serve_blob_range(storage, request, read_scope, key, range_header)
        if served is not None:
            if not is_derived_key(key):
                await ctx.audit(request, user, scope_obj, "download", key=key, status="ok")
            served.headers.update(_run_warning(request))
            return watched(served, request, scope_obj)
        # else: fall through to whole-object stream (gzipped/un-rangeable)

    try:
        result = await storage.open_stream(read_scope, key)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc), headers=_run_warning(request)) from exc
    except InvalidKey:
        raise  # a 400 (app.py), not a server fault
    except Exception as exc:
        logger.warning("blob fetch failed for %s: %s", key, exc)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    # Audit user-driven downloads, not derived blob fetches — the
    # latter happen for every /api/rpc VIEW_FILE_OBJECT cycle and
    # would drown the log.
    if not is_derived_key(key):
        await ctx.audit(request, user, scope_obj, "download", key=key, status="ok")
    headers: dict[str, str] = _run_warning(request)
    if result.content_encoding:
        # See storage.py: gzipped sources/derived round-trip via
        # Content-Encoding so the browser auto-decompresses. A gzip-at-rest
        # object CANNOT be byte-ranged (a range would hand back compressed
        # bytes — see _serve_blob_range), so advertise no-range honestly:
        # otherwise a client/CDN trusts ``Accept-Ranges: bytes`` and a Range
        # GET against the presigned S3 object returns corrupt partial gzip.
        headers["Content-Encoding"] = result.content_encoding
        headers["Accept-Ranges"] = "none"
    else:
        headers["Accept-Ranges"] = "bytes"
    response = StreamingResponse(result.stream, media_type="application/octet-stream", headers=headers)
    return watched(response, request, scope_obj)


@router.put("/scopes/{scope}/blobs/{key:path}")
async def api_scope_blob_put(
    key: str,
    request: Request,
    scope_obj: Scope = Depends(scope_of_upload),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ..converter import (
        is_animated_sequence_key,
        is_derived_key,
        is_fea_object_asset_key,
        is_image_asset_key,
        is_published_asset_key,
        is_scope_state_key,
        is_simulation_key,
        is_subject_key,
        is_versions_artefact_key,
    )

    storage = ctx.storage

    clean = key.lstrip("/")
    if not clean:
        raise HTTPException(status_code=400, detail="empty key")
    plugin_upload = False
    plugin_cap: int | None = None
    plugin_id = ""
    if is_derived_key(clean):
        # A plugin may take files a desktop client produces under its own _derived/<plugin>/ prefix
        # (its spec's ``client_uploads``, routes.model_actions); every other _derived/ key is the
        # server's.
        from .model_actions import (
            client_upload_allowed,
            client_upload_max_bytes,
            derived_plugin_id,
            plugin_spec,
        )

        pid = derived_plugin_id(clean)
        plugin_id = pid or ""
        spec = await plugin_spec(ctx, pid) if pid else None
        cl_size = request.headers.get("content-length")
        refusal = client_upload_allowed(
            spec,
            plugin_id,
            clean,
            int(cl_size) if cl_size and cl_size.isdigit() else None,
        )
        if refusal is not None:
            raise HTTPException(status_code=403, detail=refusal)
        plugin_cap = client_upload_max_bytes(spec, plugin_id, clean)
        plugin_upload = True
    if is_simulation_key(clean):
        raise HTTPException(status_code=403, detail="cannot write to _simulations/")
    await require_key_access(ctx, request, user, scope_obj, clean)
    # ``versions/`` (CI-pushed build outputs) and ``assets/`` (published datasets) are stored
    # blobs, not conversion inputs, so the accepted-source extension whitelist does not apply
    # to them. Two predicates rather than one because they part company on deletability — see
    # is_published_asset_key. The is_derived_key guard above applies to both. ``images/`` takes
    # image files only (is_image_asset_key). Viewer-written
    # scope state (``_groups/``) is exempt for the same reason: it is never converted.
    from ada.simulation.fea_object import is_fea_object_key

    if (
        not plugin_upload
        and not is_versions_artefact_key(clean)
        and not is_published_asset_key(clean)
        and not is_image_asset_key(clean)
        and not is_scope_state_key(clean)
        and not is_subject_key(clean)
        and not is_fea_object_asset_key(clean)
        and not is_fea_object_key(clean)
        and not is_animated_sequence_key(clean)
        and not await is_accepted_source(ctx.queue, ctx.worker_registry, clean)
    ):
        raise HTTPException(status_code=415, detail=f"unsupported file type: {clean}")

    if storage.supports_presigned_uploads:
        too_large_detail = (
            f"upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes; "
            "request a presigned URL via POST /api/scopes/{scope}/upload-url "
            "and PUT directly at the object store"
        )
    else:
        too_large_detail = (
            f"upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes and "
            "the local-storage backend cannot accept direct uploads; "
            "deploy with an S3-compatible backend to use larger files"
        )

    if plugin_cap is not None and plugin_cap <= DIRECT_UPLOAD_THRESHOLD_BYTES:
        data = await read_body_limited(
            request,
            plugin_cap,
            detail=f"larger than plugin {plugin_id!r} takes here ({plugin_cap} bytes)",
            status_code=403,
        )
    else:
        data = await read_body_limited(request, DIRECT_UPLOAD_THRESHOLD_BYTES, detail=too_large_detail)
    if not data:
        raise HTTPException(status_code=400, detail="empty body")
    # Asked with the body read: a refusal sent before it reaches a browser as a broken connection.
    async with may_write(storage, optional_pool(request), user, scope_obj, clean) as write:
        if is_fea_object_key(clean) and not is_fea_object_asset_key(clean):
            stored_bytes, unpacked_count = await _import_fea_object_upload(ctx, request, user, scope_obj, clean, data)
            await write.stored()
            await ctx.audit(request, user, scope_obj, "upload", key=clean, status="ok")
            return JSONResponse(
                {
                    "key": clean,
                    "size": stored_bytes,
                    "unpacked_assets": unpacked_count,
                    "replaced": write.replaces,
                },
                status_code=201,
            )
        try:
            written = await storage.put_bytes(
                scope_obj,
                clean,
                data,
                content_encoding=content_encoding_for(clean),
            )
        except InvalidKey:
            raise  # a 400 (app.py), not a server fault
        except Exception as exc:
            logger.exception("blob upload failed for %s", clean)
            await ctx.audit(request, user, scope_obj, "upload", key=clean, status="error", error=str(exc))
            raise HTTPException(status_code=500, detail=str(exc)) from exc
        await write.stored(written)
    await ctx.audit(request, user, scope_obj, "upload", key=clean, status="ok")
    return JSONResponse({"key": clean, "size": len(data), "replaced": write.replaces}, status_code=201)


async def _import_fea_object_upload(
    ctx: RestContext,
    request: Request,
    user: User,
    scope_obj: Scope,
    clean: str,
    data: bytes,
) -> tuple[int, int]:
    """Validate and store an uploaded ``.adafea`` object (plain JSON or self-contained ZIP bundle).

    When ``data`` is a ZIP bundle produced by ``build_adafea_bundle``, its embedded CAD,
    partition, mesh, and solver result assets are unpacked into an isolated ``_fea_objects/``
    prefix and the manifest is rewritten to point at those unpacked keys.
    """
    from ada.simulation.fea_object import (
        FeaAnalysis,
        FeaAnalysisError,
        unpack_adafea_bundle,
    )

    storage = ctx.storage
    if data[:4] == b"PK\x03\x04":
        try:
            with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
                validate_zip_limits(
                    zf,
                    max_files=ADAFEA_ZIP_MAX_FILES,
                    max_member_bytes=ADAFEA_ZIP_MAX_MEMBER_BYTES,
                    max_total_bytes=ADAFEA_ZIP_MAX_TOTAL_BYTES,
                )
        except zipfile.BadZipFile as exc:
            raise HTTPException(status_code=400, detail=f"invalid .adafea bundle: {exc}") from None
        try:
            obj, extra_blobs = unpack_adafea_bundle(data, clean)
        except FeaAnalysisError as exc:
            raise HTTPException(status_code=400, detail=f"invalid .adafea bundle: {exc}") from None
        for blob_key, blob_bytes in extra_blobs.items():
            await storage.put_bytes(
                scope_obj,
                blob_key,
                blob_bytes,
                content_encoding=content_encoding_for(blob_key),
            )
        manifest_bytes = obj.dumps().encode("utf-8")
        await storage.put_bytes(scope_obj, clean, manifest_bytes, content_encoding=None)
        return len(manifest_bytes), len(extra_blobs)

    try:
        obj = FeaAnalysis.loads(data)
    except FeaAnalysisError as exc:
        raise HTTPException(status_code=400, detail=f"invalid .adafea object: {exc}") from None
    referenced = [*obj.files(), *(k for run in obj.runs for k in run.files())]
    for ref_key in referenced:
        await require_key_access(ctx, request, user, scope_obj, ref_key)
    await storage.put_bytes(scope_obj, clean, data, content_encoding=None)
    return len(data), 0


# ── User-level file management (personal scope only) ────────────
# Regular users manage their own files; shared/project scopes stay
# admin-managed (project scopes mix the CI versions/ tree with
# regular files), with one carve-out: a project member may DELETE a
# published dataset blob under ``assets/`` in that project, because
# such a publish targets the project scope and would otherwise be
# irreversible for everyone but an admin. See _member_may_delete.
# CI version blobs and the bake cache are protected even inside the
# personal scope — deleting a source still cascades its derived
# blobs via the shared storage_ops helpers.


def _require_personal(scope_obj: Scope) -> None:
    if scope_obj.kind != "user":
        raise HTTPException(
            status_code=403,
            detail="file management is personal-scope only",
        )


def _reject_preference_key(key: str) -> None:
    """``_prefs/`` holds each user's own preference files (routes/preferences.py); only
    ``/me/preferences`` reaches them, for the caller's own. 404 rather than 403, so the
    blob routes do not even say whether a user has stored something."""
    reject_preference_key(key)


def _reject_protected_key(key: str) -> None:
    # Note the absence of is_published_asset_key here, and keep it absent.
    # ``assets/`` blobs are exempt from the upload extension whitelist the same way
    # ``versions/`` blobs are, but they are user-published rather than CI-pushed, so
    # whoever wrote one has to be able to remove it. Adding the prefix here would make
    # every published dataset a one-way door: writable once, never deletable, not even
    # by its publisher in their own personal scope.
    from ..converter import is_derived_key, is_versions_artefact_key

    if is_derived_key(key) or is_versions_artefact_key(key):
        raise HTTPException(
            status_code=400,
            detail="versions/ and _derived/ keys are admin-managed",
        )


def _member_may_delete(scope_obj: Scope, key: str) -> bool:
    """The one carve-out from "non-personal scopes are admin-managed".

    A published dataset is written into the scope it describes, which is
    usually a shared project scope rather than the publisher's personal one.
    Without this, a project-scoped publish is irreversible for everyone
    except an admin, which is the exact failure mode ``assets/`` exists to
    avoid. Membership is not re-checked here: ``scope_from_path`` has
    already run ``scope.can_access``, which for a project scope is a
    ``project_members`` lookup, so reaching this code at all means the
    caller is a member of this project.

    Delete only — deliberately NOT extended to rename / move-to-folder.
    Those take a *destination* key, so allowing them would let a member move
    bytes out of ``assets/`` and land arbitrary content at an unvalidated
    key in a shared scope, bypassing the upload extension gate that only
    exempts the prefix itself. They also rewrite the key, and the key is the
    published dataset's identity and provenance; the correct fix for a wrong
    key is to delete and publish again, which this allows.
    """
    from ..converter import is_published_asset_key

    return scope_obj.kind == "project" and is_published_asset_key(key)


@router.delete("/scopes/{scope}/blobs/{key:path}")
async def api_scope_blob_delete(
    key: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    clean = key.lstrip("/")
    await require_key_access(ctx, request, user, scope_obj, clean)
    if not _member_may_delete(scope_obj, clean):
        _require_personal(scope_obj)
    if not clean:
        raise HTTPException(status_code=400, detail="empty key")
    _reject_protected_key(clean)
    result = await delete_blob_cascade(ctx.storage, scope_obj, clean)
    ask_for_overviews_of_keys(ctx, scope_obj, result["deleted"])
    await ctx.audit(
        request,
        user,
        scope_obj,
        "delete",
        key=clean,
        status="ok",
        error="; ".join(result["errors"]) or None,
    )
    return JSONResponse(result)


@router.delete("/scopes/{scope}/temp")
async def api_scope_clear_temp(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Delete the scope's temporary files (TEMP_PREFIXES: convert cache, utility overlays, throwaway
    re-conversions) -- everything regenerated on demand; sources and user-made content stay.

    Allowed in your own scope, in a project scope you are a member of (``scope_from_path`` has
    checked access) and, for admins, anywhere. One listing per prefix, batched deletes.
    Returns ``{"deleted": n, "errors": [keys]}``.
    """
    from ..converter import TEMP_PREFIXES

    if scope_obj.kind not in ("user", "project") and not user.is_admin:
        raise HTTPException(status_code=403, detail="only admins clear temp files in this scope")
    keys = [entry.key for prefix in TEMP_PREFIXES for entry in await ctx.storage.list_prefix(scope_obj, prefix)]
    failed = await ctx.storage.delete_many(scope_obj, keys)
    await ctx.audit(
        request,
        user,
        scope_obj,
        "delete",
        key="temp",
        status="ok" if not failed else "error",
        error=f"{len(failed)} of {len(keys)} temp files not deleted" if failed else None,
    )
    return JSONResponse({"deleted": len(keys) - len(failed), "errors": failed})


@router.post("/scopes/{scope}/keys/move-to-folder")
async def api_scope_keys_move_to_folder(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    _require_personal(scope_obj)
    keys, folder = await parse_move_body(request)
    await require_key_access(ctx, request, user, scope_obj, folder + "/")
    _reject_protected_key(folder + "/")
    for k in keys:
        clean_k = k.strip().lstrip("/")
        await require_key_access(ctx, request, user, scope_obj, clean_k)
        _reject_protected_key(clean_k)
    result = await move_keys_to_folder(ctx.storage, scope_obj, keys, folder)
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
async def api_scope_keys_rename(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    _require_personal(scope_obj)
    old_key, new_key = await parse_rename_body(request)
    await require_key_access(ctx, request, user, scope_obj, old_key)
    await require_key_access(ctx, request, user, scope_obj, new_key)
    _reject_protected_key(old_key)
    _reject_protected_key(new_key)
    result = await rename_with_status(ctx.storage, scope_obj, old_key, new_key)
    ask_for_overviews_of_keys(ctx, scope_obj, [old_key, new_key])
    await ctx.audit(request, user, scope_obj, "rename", key=old_key, status="ok")
    return JSONResponse(result)


async def rename_with_status(storage: Storage, scope_obj: Scope, old_key: str, new_key: str, pool=None) -> dict:
    """Run a single cascade rename, mapping helper failures to HTTP errors.

    Shared with the (still-closure) admin rename route — see the module
    docstring.
    """
    live_keys = {f.key for f in await storage.list(scope_obj)}
    result = await rename_key_cascade(storage, scope_obj, old_key, new_key, live_keys, pool)
    if "reason" in result:
        reason = result["reason"]
        if reason == "source not found":
            raise HTTPException(status_code=404, detail=reason)
        if reason.startswith("target already exists"):
            raise HTTPException(status_code=409, detail=reason)
        raise HTTPException(status_code=400, detail=reason)
    return result


@router.put("/scopes/{scope}/derived")
async def api_scope_derived_put(
    request: Request,
    scope_obj: Scope = Depends(scope_of_upload),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Upload a derived blob produced by the in-browser pyodide
    converter.

    Why a dedicated endpoint: the regular ``PUT /scopes/{scope}/blobs/{key}``
    rejects writes to ``_derived/`` because that namespace is the
    server worker's domain. The pyodide pipeline produces the same
    kind of derived GLB though, just in the browser, and needs to
    land at the same key the rest of the viewer reads from
    (``_derived/<source>.<target>``). This route takes the
    (source, target) pair, derives the canonical key via the same
    ``derived_key_for`` helper the worker uses, and writes the body
    bytes there.

    Body: raw bytes of the derived blob.
    Query: ``source`` (existing source key in the scope), ``target``
    (default ``glb``), optional ``source_etag``: the source revision the
    conversion read (``GET /derived`` hands it out). When the source has
    changed since, the copy is of an old source and is refused with 409.
    Without it the version is not known: the copy is stored, and never
    used in place of a conversion. Optional ``warning``, repeated: what the result lacks of its
    source, kept for whoever opens the stored copy.

    A stored copy that is current is replaced by an administrator or whoever stored it (``replacing``);
    one that can't be used, by anybody.

    A STEP file that names a writer known to leave files without readable solids is refused with 415
    (``step_result_check``): a page loaded before its writer was taken out of use can still send one.
    """
    from ..converter import derived_key_for
    from ..derived_cache import (
        SourceReplaced,
        drop_takeoff_sidecar,
        is_usable,
        store_result,
        uploaded_from,
        warnings_entry,
    )
    from ..step_result_check import HEAD_BYTES, step_result_fault

    storage = ctx.storage

    source = (request.query_params.get("source") or "").strip().lstrip("/")
    target = (request.query_params.get("target") or "glb").strip().lstrip(".").lower()
    # When the caller drives its own audit lifecycle via the
    # ``audit/local`` endpoints (the WASM pipeline, which records a
    # metrics-rich two-phase row), suppress the auto-audit here so a
    # single conversion doesn't produce two audit_log rows.
    managed_audit = (request.query_params.get("managed_audit") or "").strip().lower() in ("1", "true", "yes")
    if not source:
        raise HTTPException(status_code=400, detail="source query param required")
    await require_key_access(ctx, request, user, scope_obj, source)
    if not await is_accepted_source(ctx.queue, ctx.worker_registry, source):
        raise HTTPException(status_code=415, detail=f"unsupported source: {source}")
    # Confirm the source exists in this scope before writing the
    # derived — otherwise the SPA could pollute the cache for a
    # source that isn't visible to the user.
    try:
        source_exists = await storage.exists(scope_obj, source)
    except Exception:
        source_exists = False
    if not source_exists:
        raise HTTPException(
            status_code=404,
            detail=f"source not found in scope: {source}",
        )
    source_etag = (request.query_params.get("source_etag") or "").strip() or None
    changed = HTTPException(status_code=409, detail=f"source changed since it was converted: {source}")
    try:
        derived_key = derived_key_for(source, target)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    try:
        made_from = await uploaded_from(storage, scope_obj, source, derived_key, source_etag)
    except SourceReplaced as exc:
        raise changed from exc

    data = await read_body_limited(
        request,
        DIRECT_UPLOAD_THRESHOLD_BYTES,
        detail=f"derived upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes",
    )
    if not data:
        raise HTTPException(status_code=400, detail="empty body")
    if fault := step_result_fault(derived_key, data[:HEAD_BYTES]):
        # 415: a status the page does not try again.
        raise HTTPException(status_code=415, detail=f"not stored: {fault}")

    async def _put():
        # A browser's conversion makes no take-off, and an earlier one's is another model's.
        await drop_takeoff_sidecar(storage, scope_obj, derived_key)
        return await storage.put_bytes(scope_obj, derived_key, data)

    async def _current() -> bool:
        return await is_usable(storage, scope_obj, source, derived_key)

    told = warnings_entry(request.query_params.getlist("warning"))
    try:
        async with may_write(storage, optional_pool(request), user, scope_obj, derived_key, current=_current) as write:
            await write.stored(await store_result(storage, scope_obj, source, derived_key, made_from, _put, extra=told))
    except HTTPException:
        raise
    except SourceReplaced as exc:
        raise changed from exc
    except Exception as exc:
        logger.exception("derived upload failed for %s", derived_key)
        if not managed_audit:
            await ctx.audit(
                request,
                user,
                scope_obj,
                "convert",
                key=source,
                target_format=target,
                status="error",
                error=str(exc),
            )
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if not managed_audit:
        await ctx.audit(
            request,
            user,
            scope_obj,
            "convert",
            key=source,
            target_format=target,
            status="done",
        )
    return JSONResponse({"key": derived_key, "size": len(data)}, status_code=201)


@router.get("/scopes/{scope}/derived")
async def api_scope_derived_status(
    request: Request,
    scope_obj: Scope = Depends(scope_with_reports("query", "source")),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Is there a stored derived product of ``source`` the viewer can load instead of converting?

    The lookup a browser conversion makes first (and before its background upload, to skip a
    copy someone else stored meanwhile). Query: ``source``, ``target`` (default ``glb``;
    ``fea_artefacts``: its streaming-viewer bake, ``valid`` when finished and current).
    Answers ``{key, exists, valid, reason, size, last_modified, source_etag, ...}`` (see
    :func:`~ada.comms.rest.derived_cache.derived_cache_state`); a copy older than its source is
    ``exists`` but not ``valid``. Read access to the scope is all it needs, as reading the blob is.
    """
    from ..converter import UnsupportedFormat, derived_key_for
    from ..derived_cache import derived_cache_state

    source = (request.query_params.get("source") or "").strip().strip("/")
    target = (request.query_params.get("target") or "glb").strip().lstrip(".").lower()
    if not source:
        raise HTTPException(status_code=400, detail="source query param required")
    await require_key_access(ctx, request, user, scope_obj, source)
    if scope_obj.kind == "report" and target != "glb":
        raise HTTPException(status_code=415, detail="a shared file is converted to glb only")
    if target == "fea_artefacts":
        from .fea import bake_cache_state

        return JSONResponse(await bake_cache_state(ctx, scope_obj, source))
    try:
        derived_key = derived_key_for(source, target)
    except UnsupportedFormat as exc:
        raise HTTPException(status_code=415, detail=str(exc)) from exc
    return JSONResponse(await derived_cache_state(ctx.storage, scope_obj, source, derived_key))


@router.post("/scopes/{scope}/upload-url")
async def api_scope_upload_url(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Mint a presigned PUT URL for a too-large-to-buffer upload.

    The browser PUTs the raw file directly to the object store
    and then calls /upload-complete. The URL is for a place where the
    file waits (``waiting_uploads``), not for its key: nothing stored
    is touched until /upload-complete has asked again whether the user
    may write there. Refused here already when they may not. We don't compress on the way
    in (the URL is opaque to us once issued), so the file lands
    uncompressed; the read path still works because get_bytes /
    stream_to_path sniff the gzip magic, not the metadata.

    Returns 503 on local-backed deployments — operator must provide
    an S3-compatible backend with CORS configured for browser PUTs.
    """
    from ..converter import (
        is_derived_key,
        is_fea_object_asset_key,
        is_image_asset_key,
        is_published_asset_key,
        is_simulation_key,
        is_versions_artefact_key,
    )

    storage = ctx.storage

    if not storage.supports_presigned_uploads:
        raise HTTPException(
            status_code=503,
            detail="presigned uploads require an S3-compatible backend",
        )
    body = await request.json()
    key = (body.get("key") or "").strip().lstrip("/")
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    if is_derived_key(key):
        raise HTTPException(status_code=403, detail="cannot write to _derived/")
    if is_simulation_key(key):
        raise HTTPException(status_code=403, detail="cannot write to _simulations/")
    await require_key_access(ctx, request, user, scope_obj, key)
    # ``versions/`` (CI-pushed build outputs) and ``assets/`` (published datasets) are stored
    # blobs, not conversion inputs, so the accepted-source extension whitelist does not apply
    # to them. Two predicates rather than one because they part company on deletability — see
    # is_published_asset_key. The is_derived_key guard above applies to both. ``images/`` takes
    # image files only (is_image_asset_key).
    from ada.simulation.fea_object import is_fea_object_key

    if (
        not is_versions_artefact_key(key)
        and not is_published_asset_key(key)
        and not is_image_asset_key(key)
        and not is_fea_object_asset_key(key)
        and not is_fea_object_key(key)
        and not await is_accepted_source(ctx.queue, ctx.worker_registry, key)
    ):
        raise HTTPException(status_code=415, detail=f"unsupported file type: {key}")
    await check_may_write(storage, optional_pool(request), user, scope_obj, key)
    at = waiting_uploads.waiting_key(scope_obj, user, key)
    try:
        await waiting_uploads.begin(storage, at, key)
        url = await storage.presigned_put_url(Scope.waiting_uploads(), at, expires_in_seconds=UPLOAD_URL_TTL_SECONDS)
    except Exception as exc:
        logger.exception("presign failed for %s", key)
        raise HTTPException(status_code=500, detail=f"presign failed: {exc}") from exc
    # Size is a client-supplied hint, not verified against anything — it only
    # ever reaches a progress bar (as "0 / size_hint" until a heartbeat says
    # otherwise) or a 409 body, never a decision. See pending_uploads.
    raw_size = body.get("size")
    size_hint = raw_size if isinstance(raw_size, int) and raw_size >= 0 else None
    pending_uploads.mark_pending(
        scope_obj, key, user_id=user.sub, size_hint=size_hint, ttl_seconds=UPLOAD_URL_TTL_SECONDS
    )
    # Hint that the client should gzip + send Content-Encoding=gzip
    # when this key's extension is in the compressible list. The
    # encoding header is *not* signed into the presigned URL —
    # SigV4 treats unsigned request headers as opaque metadata, so
    # the browser can attach Content-Encoding without breaking the
    # signature. The object store records the header on the object,
    # the read path's get_bytes/stream_to_path sniffs the gzip
    # magic anyway, and a browser without CompressionStream falls
    # back to raw PUT (the sweep job picks it up later).
    return JSONResponse(
        {
            "url": url,
            "key": key,
            "method": "PUT",
            "expires_in_seconds": UPLOAD_URL_TTL_SECONDS,
            "content_encoding": content_encoding_for(key),
        }
    )


@router.post("/scopes/{scope}/upload-complete")
async def api_scope_upload_complete(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Finalise a presigned-URL upload: move the object that waits to
    its key and write the audit row.

    Body: ``{"key": ..., "uploaded_as"?: ...}``. Asks once more whether
    the user may write the key: a file that came to lie there since the
    URL was handed out stays, and this answers 409. The upload then
    waits on for a day: ``key`` can be another one, and ``uploaded_as``
    the key its URL was asked for. For whoever may replace the file,
    ``replaced`` says that one was there. Asked again after it
    succeeded, it answers the same; after a move that failed, it goes on.

    Mirrors the post-upload behavior of the regular PUT endpoint —
    if you change one, change the other. The browser is responsible
    for calling this once the direct PUT to the object store
    succeeds; if it doesn't, the file never gets to its key and is
    deleted after a day.
    """
    from ..converter import (
        is_derived_key,
        is_fea_object_asset_key,
        is_image_asset_key,
        is_published_asset_key,
        is_simulation_key,
        is_versions_artefact_key,
    )

    body = await request.json()
    key = (body.get("key") or "").strip().lstrip("/")
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    if is_derived_key(key):
        raise HTTPException(status_code=403, detail="cannot write to _derived/")
    if is_simulation_key(key):
        raise HTTPException(status_code=403, detail="cannot write to _simulations/")
    await require_key_access(ctx, request, user, scope_obj, key)
    # ``versions/`` (CI-pushed build outputs) and ``assets/`` (published datasets) are stored
    # blobs, not conversion inputs, so the accepted-source extension whitelist does not apply
    # to them. Two predicates rather than one because they part company on deletability — see
    # is_published_asset_key. The is_derived_key guard above applies to both. ``images/`` takes
    # image files only (is_image_asset_key).
    from ada.simulation.fea_object import is_fea_object_key

    if (
        not is_versions_artefact_key(key)
        and not is_published_asset_key(key)
        and not is_image_asset_key(key)
        and not is_fea_object_asset_key(key)
        and not is_fea_object_key(key)
        and not await is_accepted_source(ctx.queue, ctx.worker_registry, key)
    ):
        raise HTTPException(status_code=415, detail=f"unsupported file type: {key}")
    uploaded_as = (body.get("uploaded_as") or key).strip().lstrip("/")
    storage, pool, waiting = ctx.storage, optional_pool(request), Scope.waiting_uploads()
    at = waiting_uploads.waiting_key(scope_obj, user, uploaded_as)
    try:
        async with one_writer(scope_obj, key):
            waiting_meta = await storage.head(waiting, at)
            if waiting_meta is None:
                answer = await waiting_uploads.earlier_answer(storage, pool, user, at, scope_obj, key)
                if answer is None:
                    raise HTTPException(
                        status_code=404, detail=f"object not found at {uploaded_as}; was the PUT successful?"
                    )
                pending_uploads.mark_complete(scope_obj, uploaded_as)
                return JSONResponse(answer, status_code=201)
            # Only now — head() confirms the object is there, which is the closest
            # this process gets to "the PUT actually finished". Left pending on a
            # 404 above: an upload that failed or is still mid-flight must keep
            # blocking jobs against this key, not clear the gate on the strength of
            # a failed finalise call.
            pending_uploads.mark_complete(scope_obj, uploaded_as)
            replaced = await waiting_uploads.broke_off(storage, pool, at, scope_obj, key)
            if replaced is not None:
                write = Write(storage, pool, user, scope_obj, key, replaced)
                size = await waiting_uploads.moved(storage, scope_obj, key, write)
            else:
                write = await ask(storage, pool, user, scope_obj, key)
                if is_fea_object_key(key) and not is_fea_object_asset_key(key):
                    if int(waiting_meta["size"]) > DIRECT_UPLOAD_THRESHOLD_BYTES:
                        raise HTTPException(
                            status_code=413,
                            detail=f".adafea upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes",
                        )
                    try:
                        stream_res = await storage.open_stream(waiting, at)
                    except FileNotFoundError:
                        raise HTTPException(
                            status_code=404, detail=f"object not found at {uploaded_as}; was the PUT successful?"
                        ) from None
                    raw_bytes = await read_storage_stream_limited(
                        stream_res,
                        DIRECT_UPLOAD_THRESHOLD_BYTES,
                        detail=f".adafea upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes",
                    )
                    size, _ = await _import_fea_object_upload(ctx, request, user, scope_obj, key, raw_bytes)
                    await write.stored()
                else:
                    size = await waiting_uploads.move(storage, at, scope_obj, key, write)
            answer = {"key": key, "size": size, "replaced": write.replaces}
            await waiting_uploads.ended(storage, at, scope_obj, key, answer)
    except (InvalidKey, ReplaceRefused):
        raise  # the file waits on: it can still be stored under another key
    except HTTPException as exc:
        if exc.status_code in (400, 413):  # not a file to keep, under any key
            await waiting_uploads.drop_waiting(storage, at)
        raise
    except Exception as exc:
        logger.exception("upload could not be moved to %s", key)
        await ctx.audit(request, user, scope_obj, "upload", key=key, status="error", error=str(exc))
        raise HTTPException(
            status_code=500, detail=f"{key} could not be stored; the upload is kept, so it can be ended again"
        ) from exc
    await ctx.audit(request, user, scope_obj, "upload", key=key, status="ok")
    return JSONResponse(answer, status_code=201)


@router.post("/scopes/{scope}/upload-progress")
async def api_scope_upload_progress(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> Response:
    """Heartbeat from the browser's own upload-progress events.

    Body: ``{key, loaded, total}``. The API cannot observe a direct
    browser→object-store PUT itself — that is the whole point of a
    presigned URL — so the only source of real progress is the XHR
    ``upload`` progress event already wired in ``putToPresignedUrl``. This
    endpoint exists so that progress reaches somewhere OTHER than the tab
    doing the upload: a second tab, a second viewer, or the same tab after
    a reload, all read it back via ``GET /scopes/{scope}/files``.

    Best-effort like ``ctx.audit``: a call for a key with no pending upload
    (already completed, expired, or never registered — e.g. the browser
    raced its own ``/upload-complete``) is not an error, just nothing to
    update. 204 either way; the body only needs to distinguish "keep
    heartbeating" from "stop", which the caller gets from whether a later
    ``GET /files`` still shows this key as uploading.
    """
    try:
        body = await request.json()
    except Exception:
        body = {}
    key = (str(body.get("key") or "")).strip().lstrip("/")
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    try:
        loaded = int(body.get("loaded"))
        total = int(body.get("total"))
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="loaded and total must be integers") from None
    pending_uploads.heartbeat(scope_obj, key, loaded=loaded, total=total)
    return Response(status_code=204)


#: A presigned GET's lifetime unless the client asks for another.
DOWNLOAD_URL_TTL_S = 15 * 60
#: The longest a client may ask for: a range-streamed read of a multi-GB source over a slow link
#: runs far past the default (a 2.7 GB result file at ~1 MB/s is ~45 min), and every range request
#: after the URL's expiry is refused. Same ceiling as the worker's own source URLs.
DOWNLOAD_URL_MAX_TTL_S = 4 * 3600


def download_url_ttl(requested) -> int:
    """The lifetime of a presigned GET: the default, or what the client asked for
    (``expires_in_seconds``) clamped to [60 s, :data:`DOWNLOAD_URL_MAX_TTL_S`]."""
    if requested is None or isinstance(requested, bool):
        return DOWNLOAD_URL_TTL_S
    try:
        value = int(requested)
    except (TypeError, ValueError):
        raise HTTPException(status_code=400, detail="expires_in_seconds must be an integer") from None
    return max(60, min(DOWNLOAD_URL_MAX_TTL_S, value))


@router.post("/scopes/{scope}/download-url")
async def api_scope_download_url(
    request: Request,
    scope_obj: Scope = Depends(scope_with_reports("body", "key")),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Mint a presigned GET URL for direct download from the object
    store. Mirrors /upload-url — same auth surface, same fallback
    semantics for local-backed deployments.

    Streaming via GET /blobs/{key} still works for clients that
    prefer the API-tunneled path; this endpoint exists so the CLI
    and other automated consumers can avoid pinning a worker
    thread for the entire transfer of large artefacts.

    ``expires_in_seconds`` (optional): the URL's lifetime, for a client that reads a large
    object in ranges over a long time (see :func:`download_url_ttl`); 15 min by default.
    """
    from ..converter import is_derived_key

    storage = ctx.storage

    # A report's shared copy is never handed out as a URL, which nobody could take back: the same answer
    # as a store without them, so a client streams through GET /blobs.
    if scope_obj.kind == "report" or not storage.supports_presigned_uploads:
        raise HTTPException(
            status_code=503,
            detail="presigned downloads require an S3-compatible backend",
        )
    body = await request.json()
    key = (body.get("key") or "").strip().lstrip("/")
    if not key:
        raise HTTPException(status_code=400, detail="key required")
    await require_key_access(ctx, request, user, scope_obj, key)
    # A read like GET /blobs: a granted dataset's blob is presigned where it lies, the store.
    read_scope = await _read_scope(ctx, request, scope_obj, key)
    meta = await storage.head(read_scope, key)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"object not found at {key}")
    warning = _run_warning(request).get(DAMAGED_RUN_HEADER)
    ttl = download_url_ttl(body.get("expires_in_seconds"))
    response_headers: dict[str, str] | None = None
    disposition: str | None = None
    if body.get("attachment") or body.get("filename"):
        response_headers, disposition = await _attachment_overrides(
            storage, read_scope, key, meta, body.get("filename"), attachment=bool(body.get("attachment"))
        )
    try:
        url = await storage.presigned_get_url(
            read_scope, key, expires_in_seconds=ttl, response_headers=response_headers
        )
    except PresignOverridesUnavailable as exc:
        # The browser cannot be given the right name (or encoding) on a direct URL; 503 so it
        # streams through GET /blobs instead, as on a store without presigned URLs.
        raise HTTPException(status_code=503, detail=f"presigned attachment unavailable: {exc}") from exc
    except Exception as exc:
        logger.exception("presign GET failed for %s", key)
        raise HTTPException(status_code=500, detail=f"presign failed: {exc}") from exc
    # Audit the URL minting, not the eventual GET — the object
    # store does the transfer outside our request path, so this is
    # the last hook we have on the event.
    if not is_derived_key(key):
        await ctx.audit(request, user, scope_obj, "download", key=key, status="presigned")
    return JSONResponse(
        {
            "url": url,
            "key": key,
            "method": "GET",
            "expires_in_seconds": ttl,
            "size": meta["size"],
            # The object's version as the store reports it (None where it reports none): a
            # client keeping a copy of the object tells a re-uploaded one from the one it holds.
            "etag": meta.get("e_tag"),
            # The Content-Disposition the store will answer with, or None. A client asking for
            # an attachment checks this before navigating: a server that ignored the request
            # (an older one) returns None, and the page would otherwise open the file in place.
            "content_disposition": disposition,
            # Only for an administrator, and only when the run's record can't be read.
            **({"warning": warning} if warning else {}),
        }
    )


async def _attachment_overrides(
    storage, scope_obj: Scope, key: str, meta: dict, filename, *, attachment: bool
) -> tuple[dict[str, str], str]:
    """Response-header overrides for a presigned GET the browser saves as a file.

    * ``Content-Disposition``: the sanitised ``filename`` (default: the key's basename), as
      ``attachment`` when asked for, ``inline`` otherwise. A cross-origin anchor's ``download``
      attribute is ignored, so this is the only way the saved file gets its name.
    * ``Content-Type: application/octet-stream``: the saved bytes are what matters, not a type
      the browser might act on; and a gzip-like type (``application/gzip``) next to
      ``Content-Encoding: gzip`` is the one case browsers keep the compressed bytes.
    * ``Content-Encoding: gzip`` when the stored bytes are gzip (put with
      ``content_encoding="gzip"``). The store answers with the encoding it recorded, if it
      recorded one; the override makes it unconditional, as ``GET /blobs`` does by sniffing the
      same magic, so the browser decodes and saves the original bytes either way.
    """
    from ..presign import content_disposition, sanitize_download_filename

    name = sanitize_download_filename(filename if isinstance(filename, str) else None, posixpath.basename(key))
    disposition = content_disposition(name, attachment=attachment)
    overrides = {"Content-Disposition": disposition}
    if attachment:
        overrides["Content-Type"] = "application/octet-stream"
    if int(meta.get("size") or 0) >= 2:
        try:
            head2 = await storage.get_range(scope_obj, key, 0, 2)
        except Exception as exc:
            # Unknown encoding: a wrong guess either way corrupts the saved file, so stream
            # this one through the API, which sniffs as it serves.
            raise HTTPException(status_code=503, detail=f"could not read the object's encoding: {exc}") from exc
        if head2[:2] == b"\x1f\x8b":
            overrides["Content-Encoding"] = "gzip"
    return overrides, disposition
