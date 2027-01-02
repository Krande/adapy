"""FEA artefact + result routes: browser-baked artefact upload
(``POST /scopes/{scope}/fea/artefacts`` and .../fea/artefact``), and the two
cached-or-enqueue readers (``GET /scopes/{scope}/result-meta``,
``GET /scopes/{scope}/fea/manifest``).

Needs the app's storage + job queue (through :class:`~.deps.RestContext`)
and the worker-advertised-extensions snapshot (``routes/deps.py``'s
``worker_advertised_exts``, which reads the cached ``ctx.worker_registry``).

Extracted from ``create_app``; see ``routes/__init__`` for the pattern. Not
contiguous in the old closure (upload/convert routes were interleaved
between them), but none of the four paths here share a literal prefix with
each other or with a parameterised sibling, so registering them together at
one ``include_router`` call is order-safe.
"""

from __future__ import annotations

import dataclasses
import io
import json
import pathlib
import posixpath
import re
import zipfile
import zlib

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse

from ada.config import logger

from .. import auth as auth_module
from .. import local_jobs, pending_uploads
from ..auth import User
from ..converter import (
    FEA_MANIFEST_HEAD_BYTES,
    fea_artefact_manifest_key_for,
    fea_artefact_prefix_for,
    fea_artefact_stamp_key_for,
    fea_bake_version_from_head,
    fea_case_prefix_for,
    fea_case_stale_reason,
    fea_manifest_stale_reason,
    fea_meta_key_for,
    fea_stamp_is_current,
    is_fea_artefact_source,
    is_fea_result_key,
    is_fea_show_source,
)
from ..derived_cache import (
    MadeFrom,
    ResultState,
    SourceReplaced,
    derived_cache_state,
    ensure_current,
    is_usable,
    read_versions,
    result_state,
    store_result,
    uploaded_from,
)
from ..fea_case_upload import (
    CASE_OVERLAY_NAME,
    CaseFile,
    CaseUploadError,
    combination_entry,
    parse_case_file_name,
    validate_case_blob,
    validate_case_overlay,
)
from ..job_transport import JobRequest
from ..replacing import may_write
from ..scope import Scope
from ..storage import StreamResult
from .body_limits import (
    CORRUPT_ZIP_ERRORS,
    ZIP_STREAM_CHUNK_BYTES,
    iter_zip_member,
    read_body_limited,
    read_zip_member_limited,
    validate_zip_limits,
)
from .deps import (
    DIRECT_UPLOAD_THRESHOLD_BYTES,
    RestContext,
    optional_pool,
    pending_upload_detail,
    rest_context,
    scope_from_path,
    scope_of_upload,
    worker_advertised_exts,
)
from .key_access import require_key_access

router = APIRouter()

#: Uncompressed archive limits for ``POST /fea/artefacts`` ZIP uploads.
FEA_ZIP_MAX_FILES: int = 512
FEA_ZIP_MAX_MEMBER_BYTES: int = 64 * 1024 * 1024
FEA_ZIP_MAX_TOTAL_BYTES: int = 200 * 1024 * 1024
#: Members larger than this are streamed directly to storage instead of buffered whole.
_STREAM_MEMBER_THRESHOLD: int = 1024 * 1024


async def _bake_upload_from(request: Request, ctx: RestContext, scope_obj: Scope, source: str) -> MadeFrom:
    """The versions an uploaded bake was made from: the query's ``source_etag`` (409 when that is no
    longer the stored source). Without one it is not known, and the bake is stored but not used -- but
    for a result shown from Python, whose uploader has just stored the source itself."""
    manifest_key = fea_artefact_manifest_key_for(source)
    etag = (request.query_params.get("source_etag") or "").strip() or None
    try:
        made_from = await uploaded_from(ctx.storage, scope_obj, source, manifest_key, etag)
    except SourceReplaced as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    if made_from is not None and etag is None and is_fea_show_source(source):
        made_from = await read_versions(ctx.storage, scope_obj, source, manifest_key)
    if made_from is None:
        raise HTTPException(status_code=404, detail=f"source not found in scope: {source}")
    return made_from


async def _store_bake_file(
    ctx: RestContext, scope_obj: Scope, source: str, made_from: MadeFrom, name: str, data: bytes
):
    """One uploaded ``fea.*`` file, compressed as the worker does: gzip only the JSON; the .bin blobs
    (and the mesh GLB) stay identity so the viewer can HTTP-Range a single field step. The manifest
    and the record index are recorded as made from ``made_from``."""
    key = fea_artefact_prefix_for(source) + name
    encoding = "gzip" if name.lower().endswith(".json") else None

    def put():
        return ctx.storage.put_bytes(scope_obj, key, data, content_encoding=encoding)

    try:
        if name in ("fea.manifest.json", INDEX_NAME):
            return await store_result(ctx.storage, scope_obj, source, key, made_from, put)
        return await put()
    except SourceReplaced as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


async def _store_bake_zip_member(
    ctx: RestContext,
    scope_obj: Scope,
    source: str,
    made_from: MadeFrom,
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    actual_size: int,
    max_bytes: int,
):
    """Store one validated ZIP member, streaming large entries to avoid buffering them whole."""
    name = info.filename
    if actual_size <= _STREAM_MEMBER_THRESHOLD:
        member_data = read_zip_member_limited(zf, info, max_bytes=max_bytes)
        return await _store_bake_file(ctx, scope_obj, source, made_from, name, member_data)

    key = fea_artefact_prefix_for(source) + name
    encoding = "gzip" if name.lower().endswith(".json") else None
    if encoding is None and name not in ("fea.manifest.json", INDEX_NAME):
        await ctx.storage.put_stream(scope_obj, key, iter_zip_member(zf, info, max_bytes=max_bytes))
        return None

    import pathlib
    import tempfile

    with tempfile.TemporaryDirectory(prefix="ada-fea-zip-") as tmp:
        dst = pathlib.Path(tmp) / "member"
        seen = 0
        try:
            with zf.open(info, "r") as src_fh, open(dst, "wb") as dst_fh:
                while True:
                    chunk = src_fh.read(ZIP_STREAM_CHUNK_BYTES)
                    if not chunk:
                        break
                    seen += len(chunk)
                    if seen > max_bytes:
                        raise HTTPException(status_code=413, detail=f"zip entry {name!r} exceeds {max_bytes} bytes")
                    dst_fh.write(chunk)
        except HTTPException:
            raise
        except CORRUPT_ZIP_ERRORS as exc:
            raise HTTPException(status_code=400, detail=f"corrupt zip entry {name!r}: {exc}") from None

        def put():
            return ctx.storage.put_path(scope_obj, key, dst, content_encoding=encoding)

        try:
            if name in ("fea.manifest.json", INDEX_NAME):
                return await store_result(ctx.storage, scope_obj, source, key, made_from, put)
            return await put()
        except SourceReplaced as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc


def _may_write_bake(request: Request, ctx: RestContext, user: User, scope_obj: Scope, source: str, name: str = ""):
    """:func:`~..replacing.may_write` for the files of a source's bake. A bake is one thing, its manifest: one
    that is served as current is replaced by an administrator or whoever stored it, any other by anybody.
    ``name``: the one file that is written; the stamp follows its manifest, so one that is older, or not
    there, may be written by whoever may write the manifest, also where uploaders are not known."""
    manifest_key = fea_artefact_manifest_key_for(source)

    async def current() -> bool:
        if name == "fea.stamp.json":
            stamp, manifest = [
                await ctx.storage.head(scope_obj, k) for k in (fea_artefact_stamp_key_for(source), manifest_key)
            ]
            if not fea_stamp_is_current(stamp, manifest):
                return False
        return bool((await bake_cache_state(ctx, scope_obj, source))["valid"])

    return may_write(ctx.storage, optional_pool(request), user, scope_obj, manifest_key, current=current)


@router.post("/scopes/{scope}/fea/artefacts")
async def api_scope_fea_artefacts_upload(
    request: Request,
    scope_obj: Scope = Depends(scope_of_upload),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Upload a browser-baked FEA artefact tree (section D).

    The pyodide FEM stack runs ``bake_fea_artefacts_from_source`` in
    the browser and zips the output dir; the body is that raw zip.
    Each entry (``fea.manifest.json``, ``fea.mesh.glb``,
    ``fea.<field>.bin``, ...) is written under the canonical
    ``_derived/<source>.fea/`` prefix with the *same* gzip policy the
    worker uses (``storage.put_bytes`` compresses ``.json``/``.bin``;
    the mesh GLB is stored as-is), so the existing streaming-FEA
    reader consumes it unchanged.

    Query: ``source`` (existing source key in the scope), ``source_etag``
    (the version of it the bake read, see :func:`_bake_upload_from`).
    """
    source = (request.query_params.get("source") or "").strip().lstrip("/")
    if not source:
        raise HTTPException(status_code=400, detail="source query param required")
    await require_key_access(ctx, request, user, scope_obj, source)
    # Gate on the FEA-artefact source set (.rmed/.sif/...), the same
    # predicate the GET /fea/manifest worker route uses — not the
    # general convert-source check, since these sources have no
    # convert-registry target and the browser path runs worker-free.
    if not is_fea_artefact_source(source):
        raise HTTPException(status_code=415, detail=f"not a FEA artefact source: {source}")
    made_from = await _bake_upload_from(request, ctx, scope_obj, source)

    data = await read_body_limited(
        request,
        DIRECT_UPLOAD_THRESHOLD_BYTES,
        detail=f"fea artefact upload exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes",
    )
    if not data:
        raise HTTPException(status_code=400, detail="empty body")
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=400, detail=f"body is not a valid zip: {exc}") from exc

    with zf_ctx as zf:
        # Count every entry (including directory entries) against FEA_ZIP_MAX_FILES up front.
        all_infos = zf.infolist()
        if len(all_infos) > FEA_ZIP_MAX_FILES:
            raise HTTPException(
                status_code=413,
                detail=f"zip contains {len(all_infos)} entries; limit is {FEA_ZIP_MAX_FILES}",
            )
        # Each non-directory entry must be a bare ``fea.*`` filename — no subdirs, no
        # path traversal — so a crafted zip can't escape the per-source
        # prefix and write arbitrary keys.
        entry_infos = [info for info in all_infos if not info.is_dir() and not info.filename.endswith("/")]
        seen_names: set[str] = set()
        for info in entry_infos:
            n = info.filename
            base = posixpath.basename(n)
            if base != n or not base or base.startswith(".") or not base.startswith("fea."):
                raise HTTPException(status_code=400, detail=f"illegal artefact entry: {n!r}")
            if n in seen_names:
                raise HTTPException(status_code=400, detail=f"duplicate artefact entry: {n!r}")
            seen_names.add(n)
        if "fea.manifest.json" not in seen_names:
            raise HTTPException(status_code=400, detail="zip missing fea.manifest.json")

        actual_sizes = validate_zip_limits(
            zf,
            max_files=FEA_ZIP_MAX_FILES,
            max_member_bytes=FEA_ZIP_MAX_MEMBER_BYTES,
            max_total_bytes=FEA_ZIP_MAX_TOTAL_BYTES,
        )

        written = 0
        # The manifest goes up after everything it names, and the stamp after the
        # manifest it vouches for (a stamp older than its manifest is ignored --
        # see fea_stamp_is_current), whatever order the zip lists them in.
        tail = {"fea.manifest.json": 1, "fea.stamp.json": 2}
        entry_infos.sort(key=lambda info: tail.get(posixpath.basename(info.filename), 0))
        try:
            async with _may_write_bake(request, ctx, user, scope_obj, source) as write:
                for info in entry_infos:
                    stored = await _store_bake_zip_member(
                        ctx,
                        scope_obj,
                        source,
                        made_from,
                        zf,
                        info,
                        actual_sizes[info.filename],
                        FEA_ZIP_MAX_MEMBER_BYTES,
                    )
                    if info.filename == "fea.manifest.json":
                        await write.stored(stored)
                    written += 1
        except HTTPException:
            raise
        except Exception as exc:
            logger.exception("fea artefact upload failed for %s", source)
            raise HTTPException(status_code=500, detail=str(exc)) from exc

    return JSONResponse(
        {"manifest_key": fea_artefact_manifest_key_for(source), "count": written},
        status_code=201,
    )


@router.post("/scopes/{scope}/fea/artefact")
async def api_scope_fea_artefact_upload_one(
    request: Request,
    scope_obj: Scope = Depends(scope_of_upload),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Upload a *single* browser-baked FEA artefact file (section D).

    The per-file counterpart of ``POST /fea/artefacts`` (zip): the
    in-browser bake ships each ``fea.*`` file as it lands instead of
    accumulating the whole tree and zipping it, so neither the browser
    (output tree + zip) nor this endpoint (whole zip in memory, capped
    by the direct-upload threshold) has to hold the entire artefact set
    at once. Same prefix, same per-extension gzip policy as the zip
    route, so the streaming-FEA reader consumes the result unchanged.

    Query: ``source`` (existing source key) + ``name`` (the bare
    ``fea.*`` filename) + ``source_etag`` (the version of the source the
    bake read, see :func:`_bake_upload_from`). Body: the raw file bytes.

    ``name`` may also be ``cases/<n>-<recipeHash8>/fea.*``: one file of a
    load combination the browser materialised, validated against the base
    manifest and cached where the server's ``fea_case`` job would write it
    (see :func:`_upload_case_file`).
    """
    source = (request.query_params.get("source") or "").strip().lstrip("/")
    if not source:
        raise HTTPException(status_code=400, detail="source query param required")
    await require_key_access(ctx, request, user, scope_obj, source)
    if not is_fea_artefact_source(source):
        raise HTTPException(status_code=415, detail=f"not a FEA artefact source: {source}")

    name = (request.query_params.get("name") or "").strip()
    case_file = parse_case_file_name(name)
    if case_file is not None:
        # A load combination the browser materialised: validated against the
        # fresh base manifest (see fea_case_upload), then cached exactly where
        # the server's own fea_case job would have put it.
        return await _upload_case_file(request, ctx, scope_obj, source, case_file)
    base = posixpath.basename(name)
    # Same guard as the zip route: a bare ``fea.*`` filename only — no
    # subdirs, no traversal, so a request can't escape the per-source
    # prefix and write an arbitrary key. (The one nested form accepted is
    # ``cases/<n>-<hash8>/fea.*``, above.)
    if base != name or not base or base.startswith(".") or not base.startswith("fea."):
        raise HTTPException(status_code=400, detail=f"illegal artefact name: {name!r}")

    made_from = await _bake_upload_from(request, ctx, scope_obj, source)

    data = await read_body_limited(
        request,
        DIRECT_UPLOAD_THRESHOLD_BYTES,
        detail=f"fea artefact file exceeds {DIRECT_UPLOAD_THRESHOLD_BYTES} bytes",
    )
    if not data:
        raise HTTPException(status_code=400, detail="empty body")

    prefix = fea_artefact_prefix_for(source)
    try:
        async with _may_write_bake(request, ctx, user, scope_obj, source, base) as write:
            stored = await _store_bake_file(ctx, scope_obj, source, made_from, base, data)
            if base == "fea.manifest.json":
                await write.stored(stored)
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("fea artefact file upload failed for %s/%s", source, base)
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    return JSONResponse({"key": prefix + base, "name": base}, status_code=201)


@router.get("/scopes/{scope}/result-meta")
async def api_scope_result_meta(
    request: Request,
    key: str,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Return the (steps, fields) inventory for a FEA result file.

    Cache hit: 200 with the parsed JSON.
    Cache miss: 202 with ``{"job_id": ..., "status": "queued"}``;
    frontend polls ``/api/convert/{job_id}`` until done, then
    re-fetches this endpoint to get the body.

    SIF parsing on multi-hundred-MB decks takes 30 s+ and the
    slim API container doesn't carry ada.fem at all — both
    reasons push the work into the worker queue. Same shape as
    the streaming-viewer manifest endpoint.

    404 if the source is missing; 415 if the source isn't a FEA
    result file.
    """
    storage = ctx.storage

    source_key = (key or "").strip().lstrip("/")
    if not source_key:
        raise HTTPException(status_code=400, detail="key required")
    await require_key_access(ctx, request, user, scope_obj, source_key)
    if not is_fea_result_key(source_key):
        raise HTTPException(
            status_code=415,
            detail=f"result-meta only applies to FEA result files; got {source_key!r}",
        )
    if not await storage.exists(scope_obj, source_key):
        raise HTTPException(status_code=404, detail=f"source not found: {source_key}")

    meta_key = fea_meta_key_for(source_key)
    try:
        usable = await is_usable(storage, scope_obj, source_key, meta_key)
        cached = await storage.get_bytes(scope_obj, meta_key) if usable else None
    except FileNotFoundError:
        cached = None
    except Exception:
        # Treat any cache-read hiccup as a miss; rebuild is the
        # safer path than handing the user a 500 because of a stale
        # half-written meta blob.
        logger.exception("result-meta: cache read failed for %s", meta_key)
        cached = None
    if cached:
        try:
            return JSONResponse(json.loads(cached.decode("utf-8")))
        except Exception:
            logger.exception("result-meta: cache parse failed for %s; rebuilding", meta_key)

    # Cache miss — enqueue a worker job and return 202. Frontend
    # polls /convert/{job_id} until done, then re-fetches this
    # endpoint.
    ctx.jobs.require("result_meta")
    try:
        job = await ctx.jobs.submit(
            JobRequest(
                source_key=source_key,
                target_format="fea_meta",
                scope=scope_obj,
                feature="result_meta",
                derived_key=meta_key,
            )
        )
    except HTTPException:
        # A refusal (403 worker access) is the answer, not an enqueue fault.
        raise
    except Exception as exc:
        logger.exception("result-meta: enqueue failed for %s", source_key)
        await ctx.audit(
            request,
            user,
            scope_obj,
            "fea_meta",
            key=source_key,
            status="error",
            error=str(exc),
        )
        raise HTTPException(status_code=503, detail=f"enqueue failed: {exc}") from exc

    await ctx.audit(
        request,
        user,
        scope_obj,
        "fea_meta",
        key=source_key,
        status="queued",
        job_id=job.job_id,
    )
    return JSONResponse(
        {
            "job_id": job.job_id,
            "source_key": source_key,
            "meta_key": meta_key,
            "status": job.status,
            "progress": job.progress,
            "stage": job.stage,
        },
        status_code=202,
    )


# ── Manifest freshness without reading the manifest ─────────────────────────
#
# A cached manifest is served only if it is current (bake_version + source
# heads, see fea_manifest_stale_reason). Deciding that used to mean get_bytes +
# gunzip + json.loads of the whole manifest, and serving it a re-serialisation
# of the parse: on a large SIN model (148 MB of JSON) that peaked the API at
# ~1.3 GiB and OOM-killed a 1 GiB pod. Now the stored bytes are never parsed:
#
# * a bake_version 6+ bake has ``fea.stamp.json`` (a few dozen bytes) carrying
#   the stamps; the check reads that;
# * an older bake has none, so the check reads the manifest's first
#   FEA_MANIFEST_HEAD_BYTES (decompressed) off the stream it is about to serve,
#   where ``bake_version`` always sits, and serves the same stream on;
# * either way the response is the stored object streamed through as it is --
#   gzip at rest, ``Content-Encoding: gzip`` on the wire, like ``/blobs``.

#: A stamp is a handful of keys; anything bigger under its name is not one.
_STAMP_MAX_BYTES = 64 * 1024

#: Raw (compressed) bytes the head peek may buffer before giving up looking --
#: a bound on the peek's memory whatever the chunking of the backend.
_HEAD_PEEK_MAX_RAW = 1024 * 1024


@dataclasses.dataclass
class _CachedManifest:
    """What the freshness check learned about a stored manifest."""

    manifest_key: str
    #: Why it must be re-baked, or None when it is current.
    stale: str | None
    #: Whether it was made from the source as it is now (``derived_cache``). When not, it is never
    #: served; a bake of the right source that is ``stale`` for another reason may be.
    state: ResultState
    source_head: dict | None
    manifest_head: dict | None
    #: The stored object, opened (and its head buffered) when the check had to
    #: peek it; the route serves it on rather than opening it twice.
    stream: StreamResult | None = None
    #: A running bake's preliminary manifest: that bake's job id (the client keeps
    #: polling it for the fields still to come). None for a finished bake.
    preliminary_job: str | None = None


async def _read_stamp(ctx: RestContext, scope_obj: Scope, source_key: str, manifest_head: dict | None) -> dict | None:
    """The bake's stamp when it is there, small, parsable and no older than the manifest."""
    stamp_key = fea_artefact_stamp_key_for(source_key)
    try:
        stamp_head = await ctx.storage.head(scope_obj, stamp_key)
    except Exception:
        logger.exception("fea-manifest: stamp head failed for %s", stamp_key)
        return None
    if not stamp_head or int(stamp_head.get("size") or 0) > _STAMP_MAX_BYTES:
        return None
    if not fea_stamp_is_current(stamp_head, manifest_head):
        return None
    try:
        stamp = json.loads((await ctx.storage.get_bytes(scope_obj, stamp_key)).decode("utf-8"))
    except Exception:
        logger.exception("fea-manifest: stamp unreadable for %s", stamp_key)
        return None
    return stamp if isinstance(stamp, dict) else None


async def _peek_manifest_head(stream: StreamResult) -> tuple[bytes, StreamResult]:
    """The first FEA_MANIFEST_HEAD_BYTES of a stored manifest, decompressed, and
    a stream that still yields every stored byte (the peeked chunks re-played).

    Reads at most _HEAD_PEEK_MAX_RAW stored bytes; never the whole object."""
    buffered: list[bytes] = []
    raw = 0
    head = b""
    gz = stream.content_encoding == "gzip"
    inflate = zlib.decompressobj(zlib.MAX_WBITS | 16) if gz else None
    it = stream.stream.__aiter__()
    exhausted = False
    while len(head) < FEA_MANIFEST_HEAD_BYTES and raw < _HEAD_PEEK_MAX_RAW:
        try:
            chunk = await it.__anext__()
        except StopAsyncIteration:
            exhausted = True
            break
        buffered.append(chunk)
        raw += len(chunk)
        if inflate is not None:
            head += inflate.decompress(chunk, FEA_MANIFEST_HEAD_BYTES - len(head))
        else:
            head += chunk[: FEA_MANIFEST_HEAD_BYTES - len(head)]

    async def _replay():
        for chunk in buffered:
            yield chunk
        if not exhausted:
            async for chunk in it:
                yield chunk

    return head, StreamResult(stream=_replay(), content_encoding=stream.content_encoding)


async def _check_cached_manifest(
    ctx: RestContext, scope_obj: Scope, source_key: str, *, keep_stream: bool
) -> _CachedManifest | None:
    """Freshness of the stored manifest of ``source_key``; None when there is none.

    Never parses the manifest (see the block comment above). ``keep_stream``:
    the caller will serve the manifest, so a stream opened for the head peek is
    handed back instead of dropped."""
    storage = ctx.storage
    manifest_key = fea_artefact_manifest_key_for(source_key)
    state = await result_state(storage, scope_obj, source_key, manifest_key)
    src_head, man_head = state.source_head, state.result_head
    if not state.usable:
        # Also with no manifest yet, when a running bake has already said it is making one.
        if man_head is None and state.being_made_by() is None:
            return None
        return _CachedManifest(manifest_key, state.reason, state, src_head, man_head)

    stamp = await _read_stamp(ctx, scope_obj, source_key, man_head)
    if stamp is not None:
        stale = fea_manifest_stale_reason(stamp, None, None)
        job_id = None
        if stale is None and stamp.get("preliminary"):
            job_id = str(stamp.get("job_id") or "")
            stale = await _preliminary_stale_reason(ctx, job_id)
        return _CachedManifest(
            manifest_key, stale, state, src_head, man_head, preliminary_job=job_id if not stale else None
        )

    # No stamp: a bake older than bake_version 6 (so stale by version unless the
    # bake queue is off), or a stamp-less writer. Its head says which. (Also the
    # moment between a running bake's manifest landing and its stamp following:
    # a preliminary manifest names itself and its job in its first bytes.)
    try:
        stream = await storage.open_stream(scope_obj, manifest_key)
    except FileNotFoundError:
        return None
    try:
        head, stream = await _peek_manifest_head(stream)
    except Exception:
        logger.exception("fea-manifest: cached manifest unreadable for %s; rebuilding", manifest_key)
        return _CachedManifest(manifest_key, "unreadable manifest", state, src_head, man_head)
    stale = fea_manifest_stale_reason({"bake_version": fea_bake_version_from_head(head)}, None, None)
    job_id = None
    if stale is None and _PRELIMINARY_RE.search(head):
        m = _BAKE_JOB_RE.search(head)
        job_id = m.group(1).decode() if m else ""
        stale = await _preliminary_stale_reason(ctx, job_id)
    return _CachedManifest(
        manifest_key,
        stale,
        state,
        src_head,
        man_head,
        stream if keep_stream else None,
        preliminary_job=job_id if not stale else None,
    )


async def bake_cache_state(ctx: RestContext, scope_obj: Scope, source_key: str) -> dict:
    """``GET /derived`` for a source's bake: ``valid`` when ``/fea/manifest`` would serve it as the
    final one -- made from the source as it is now, finished, and of the current bake version."""
    state = await derived_cache_state(ctx.storage, scope_obj, source_key, fea_artefact_manifest_key_for(source_key))
    if state["valid"]:
        cached = await _check_cached_manifest(ctx, scope_obj, source_key, keep_stream=False)
        reason = "not stored" if cached is None else cached.stale or (cached.preliminary_job and "still being baked")
        state.update(valid=not reason, reason=reason or None)
    return state


_PRELIMINARY_RE = re.compile(rb'"preliminary"\s*:\s*true')
_BAKE_JOB_RE = re.compile(rb'"bake_job_id"\s*:\s*"([^"]*)"')


async def _preliminary_stale_reason(ctx: RestContext, job_id: str) -> str | None:
    """A preliminary manifest -- what a running bake ships before it ends (mesh
    first, fields as they land) -- is current only while that bake runs. Once its
    job is gone or failed it is the leftover of an interrupted bake: stale, so
    the next request re-bakes. A job that ended ``done`` replaced it already;
    finding it still preliminary means the final upload did not land."""
    if not job_id:
        return "preliminary manifest of an unknown bake"
    # A queue-less server bakes in-process (local_jobs.start_fea_job): its job is there.
    local = local_jobs.registry.get(job_id)
    if local is not None:
        if local.status in local_jobs.ACTIVE_STATUSES:
            return None
        return f"preliminary manifest of a bake that is not running ({local.status})"
    try:
        job = await ctx.queue.get(job_id) if ctx.queue.enabled else None
    except Exception:
        logger.exception("fea-manifest: job lookup failed for %s", job_id)
        job = None
    if job is not None and job.status in ("queued", "running"):
        return None
    return f"preliminary manifest of a bake that is not running ({job.status if job else 'gone'})"


async def _manifest_response(ctx: RestContext, scope_obj: Scope, cached: _CachedManifest) -> StreamingResponse:
    """The stored manifest as it is stored: no parse, no re-serialisation."""
    stream = cached.stream
    if stream is None:
        try:
            stream = await ctx.storage.open_stream(scope_obj, cached.manifest_key)
        except FileNotFoundError as exc:
            # Deleted between the check and now (a re-bake replacing it).
            raise HTTPException(status_code=503, detail="manifest is being replaced; retry") from exc
    headers = {"Cache-Control": "no-cache"}
    source_etag = (cached.source_head or {}).get("e_tag")
    if source_etag:
        # The version of the source it was made from: the client tells by it whether what it holds of
        # an earlier opening is still right, and names it with what it uploads for this bake.
        headers["X-Fea-Source-Etag"] = str(source_etag)
    if stream.content_encoding:
        # As /blobs: the browser inflates a gzip-at-rest body itself, and a
        # compressed body has no byte ranges a client could ask for.
        headers["Content-Encoding"] = stream.content_encoding
        headers["Accept-Ranges"] = "none"
    if cached.preliminary_job is not None:
        # Mesh first: what the running bake has shipped so far. The client draws
        # it and polls the job (``artefacts_ready``) for the fields still coming.
        headers["X-Fea-Manifest-State"] = "preliminary"
        headers["X-Fea-Bake-Job"] = cached.preliminary_job
    return StreamingResponse(stream.stream, media_type="application/json", headers=headers)


@router.get("/scopes/{scope}/fea/manifest")
async def api_scope_fea_manifest(
    request: Request,
    key: str,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    """Return the streaming-viewer manifest for a FEA source.

    Cache hit: 200 with the stored manifest JSON, streamed through as stored
    (``Content-Encoding: gzip``) -- the API never parses it.
    Cache miss: 202 with ``{"job_id": ..., "status": "queued"}``;
    frontend polls ``/api/convert/{job_id}`` until done, then
    re-fetches this endpoint.

    The bake itself runs in the worker container (which has the
    full ada.fem stack); the API container is intentionally slim
    and can't import ada.fem at all.
    """
    storage = ctx.storage
    # Still the queue, not the transport: the advertised-extension check below
    # reads the worker registry snapshot, which is not a job.
    queue = ctx.queue

    source_key = (key or "").strip().lstrip("/")
    if not source_key:
        raise HTTPException(status_code=400, detail="key required")
    await require_key_access(ctx, request, user, scope_obj, source_key)
    pending = pending_uploads.get(scope_obj, source_key)
    if pending is not None:
        raise HTTPException(status_code=409, detail=pending_upload_detail(source_key, pending))
    if not is_fea_artefact_source(source_key):
        # adapy ships built-in stream readers for .rmed and .sif;
        # capability workers register additional ones at startup
        # (e.g. abaqus → .odb / .sqlite) and publish the set into
        # the worker registry. Honour those here so a worker plug-in
        # doesn't have to also patch the API gate. The worker-side
        # bake still re-validates via its own ``make_stream_reader``
        # registry, so an extension the API accepted but no worker
        # actually handles surfaces as a clear bake error rather
        # than getting silently dropped.
        ext = pathlib.PurePosixPath(source_key).suffix.lower()
        if ext not in await worker_advertised_exts(queue, ctx.worker_registry):
            raise HTTPException(
                status_code=415,
                detail=(
                    f"streaming FEA viewer only supports .rmed / .sif / .sin "
                    f"or worker-advertised stream readers; got {source_key!r}"
                ),
            )
    if not await storage.exists(scope_obj, source_key):
        raise HTTPException(status_code=404, detail=f"source not found: {source_key}")

    manifest_key = fea_artefact_manifest_key_for(source_key)
    force_rebake = False
    # Freshness, not just existence: a bake made before the current bake
    # output (bake_version) or before the source's last re-upload (a deck is
    # routinely re-solved in place under the same name) must be rebuilt, not
    # served forever. Answered from the stamp (or the manifest's head), never
    # from a parse of the manifest -- see _check_cached_manifest.
    cached = await _check_cached_manifest(ctx, scope_obj, source_key, keep_stream=True)
    if is_fea_show_source(source_key):
        # Shown from Python: its bake was uploaded, and there is nothing here to bake it from again.
        # A bake made by an older version still shows the results it holds; one of the result that
        # was shown under this name before does not.
        if cached is not None and cached.state.usable and cached.stale != "unreadable manifest":
            return await _manifest_response(ctx, scope_obj, cached)
        raise HTTPException(
            status_code=409,
            detail=f"{source_key} is a result shown from Python and its bake is missing; show it again (result.show())",
        )
    if cached is not None:
        stale = cached.stale
        if stale is None:
            return await _manifest_response(ctx, scope_obj, cached)
        baking = cached.state.being_made_by()
        if baking and await _preliminary_stale_reason(ctx, baking) is None:
            # A bake of this version of the source is on its way to its next manifest: wait for it
            # rather than start another.
            return JSONResponse(
                {"job_id": baking, "source_key": source_key, "manifest_key": manifest_key, "status": "running"},
                status_code=202,
            )
        # The right source's bake, stale for another reason, passes the worker's
        # already-cached short-circuit: a plain enqueue would no-op straight back
        # here, so force the rebake through it. One of another version does not
        # pass, and unforced a second request's job ends at the first one's bake.
        force_rebake = cached.state.usable
        if cached.state.usable and not ctx.jobs.supports("bake") and stale != "unreadable manifest":
            # No worker to rebake with. A stale manifest still describes
            # real (older) results; serving it beats a 503 — log so the
            # operator sees why the deck lacks the newer bake output.
            logger.warning(
                "fea-manifest: serving stale bake for %s (%s) — bake queue disabled",
                source_key,
                stale,
            )
            return await _manifest_response(ctx, scope_obj, cached)
        logger.info("fea-manifest: cached bake for %s is stale (%s) — re-baking", source_key, stale)

    # Cache miss (or stale hit) — enqueue a worker bake and return 202.
    # Frontend polls /convert/{job_id} via the existing route and
    # re-fetches this endpoint when the job hits status=done.
    ctx.jobs.require("bake")
    try:
        job = await ctx.jobs.submit(
            JobRequest(
                source_key=source_key,
                target_format="fea_artefacts",
                scope=scope_obj,
                feature="bake",
                # derived_key is the manifest path so the worker's
                # "already cached?" short-circuit lines up with this
                # endpoint's cache check.
                derived_key=manifest_key,
                # A stale/unusable cached manifest EXISTS, so that
                # short-circuit must be bypassed for the rebake to happen.
                force_rebuild=force_rebake,
            )
        )
    except HTTPException:
        # A refusal (403 worker access) is the answer, not an enqueue fault.
        raise
    except Exception as exc:
        logger.exception("fea-manifest: enqueue failed for %s", source_key)
        await ctx.audit(
            request,
            user,
            scope_obj,
            "fea_bake",
            key=source_key,
            status="error",
            error=str(exc),
        )
        raise HTTPException(status_code=503, detail=f"enqueue failed: {exc}") from exc

    await ctx.audit(
        request,
        user,
        scope_obj,
        "fea_bake",
        key=source_key,
        status="queued",
        job_id=job.job_id,
    )
    return JSONResponse(
        {
            "job_id": job.job_id,
            "source_key": source_key,
            "manifest_key": manifest_key,
            "status": job.status,
            "progress": job.progress,
            "stage": job.stage,
        },
        status_code=202,
    )


# ── A SIN's record index, on its own ────────────────────────────────────────
#
# A browser that bakes a large SIN itself must otherwise download the whole file before
# reading a value: opening it walks every record (sin_index). With the index, it opens the
# file from it and fetches only the records the bake reads -- the model tables and one
# case. The index is the one a bake writes first (``fea.sin_index.bin``); this route
# serves it when it is there and is this source's, and otherwise has a worker write it
# (``fea_index``): the worker reads the source over the store's own network, a minute
# for a multi-GB file where a slow client link would take most of an hour.

#: The index's file name beside the bake: ``sin_index.INDEX_NAME``, spelled out here because the
#: slim API image carries no ``ada.fem`` to import it from.
INDEX_NAME = "fea.sin_index.bin"

#: The index's fixed head: magic, format version, length of the JSON header that follows (which
#: holds the identity checked here).
_INDEX_HEAD_BYTES = 12


async def _index_identity(storage, scope_obj: Scope, index_key: str) -> dict | None:
    """The identity a stored record index was made for (``sin_index.source_identity``), or
    None when it cannot be read."""
    import struct

    try:
        head = await storage.get_range(scope_obj, index_key, 0, _INDEX_HEAD_BYTES)
        if len(head) < _INDEX_HEAD_BYTES or head[:4] != b"ASIX":
            return None
        _version, n = struct.unpack_from("<II", head, 4)
        meta = json.loads(await storage.get_range(scope_obj, index_key, _INDEX_HEAD_BYTES, int(n)))
    except Exception:
        return None
    identity = meta.get("identity") if isinstance(meta, dict) else None
    return identity if isinstance(identity, dict) else None


async def _source_identity(storage, scope_obj: Scope, source_key: str, size: int) -> dict:
    """``sin_index.source_identity`` of the stored source: its size and the sha256 of its first
    and last 64 KiB, from two ranged reads."""
    import hashlib

    span = 64 << 10
    head = await storage.get_range(scope_obj, source_key, 0, min(span, size)) if size else b""
    tail_start = max(0, size - span)
    tail = await storage.get_range(scope_obj, source_key, tail_start, size - tail_start) if size else b""
    return {
        "size": int(size),
        "head_sha256": hashlib.sha256(bytes(head)).hexdigest(),
        "tail_sha256": hashlib.sha256(bytes(tail)).hexdigest(),
    }


@router.get("/scopes/{scope}/fea/source-index")
async def api_scope_fea_source_index(
    request: Request,
    key: str,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """The record index of a ``.sin`` source (``fea.sin_index.bin``).

    200 ``{"key", "url", "bytes"}`` when the index is stored and was made from this source
    (its identity -- size, first and last 64 KiB -- checked against the stored source): read it
    from ``url`` (relative to the source's ``_derived/<src>.fea/`` prefix, as the manifest's
    ``source_index`` names it) or ``key``. Otherwise 202 with a worker job writing it
    (``fea_index``): poll ``/api/convert/{job_id}``, then ask again. 503 where nothing can
    write it here, 403 where the caller may not use the worker: the caller then builds the
    index itself.
    """
    storage = ctx.storage
    source_key = (key or "").strip().lstrip("/")
    if not source_key:
        raise HTTPException(status_code=400, detail="key required")
    await require_key_access(ctx, request, user, scope_obj, source_key)
    pending = pending_uploads.get(scope_obj, source_key)
    if pending is not None:
        raise HTTPException(status_code=409, detail=pending_upload_detail(source_key, pending))
    if pathlib.PurePosixPath(source_key).suffix.lower() != ".sin":
        raise HTTPException(status_code=415, detail=f"a record index is kept for a .sin only, not {source_key!r}")
    meta = await storage.head(scope_obj, source_key)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"source not found: {source_key}")
    index_key = fea_artefact_prefix_for(source_key) + INDEX_NAME
    state = await result_state(storage, scope_obj, source_key, index_key)
    index_meta = state.result_head
    force = False
    if state.usable:
        theirs = await _index_identity(storage, scope_obj, index_key)
        if theirs is not None and theirs == await _source_identity(storage, scope_obj, source_key, int(meta["size"])):
            return JSONResponse({"key": index_key, "url": INDEX_NAME, "bytes": int(index_meta["size"])})
        # An unreadable index, or one put there for another file.
        force = True
        logger.info("fea-source-index: the stored index of %s is not this source's; rebuilding", source_key)

    ctx.jobs.require("bake")
    try:
        job = await ctx.jobs.submit(
            JobRequest(
                source_key=source_key,
                target_format="fea_index",
                scope=scope_obj,
                feature="bake",
                derived_key=index_key,
                force_rebuild=force,
            )
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("fea-source-index: enqueue failed for %s", source_key)
        raise HTTPException(status_code=503, detail=f"enqueue failed: {exc}") from exc
    await ctx.audit(request, user, scope_obj, "fea_index", key=source_key, status="queued", job_id=job.job_id)
    return JSONResponse(
        {"job_id": job.job_id, "source_key": source_key, "key": index_key, "status": job.status},
        status_code=202,
    )


# ── Lazy load combinations ──────────────────────────────────────────────────
#
# A base bake (bake_version >= 4) of a deck that leaves its load combinations as
# recipes holds the stored cases only and lists the rest as
# ``combination_steps``. These two routes are how a viewer gets one: the
# materialised case (``fea_case``), or one field's envelope over all of them
# (``fea_envelope``). Same contract as the manifest: 200 with the cached JSON,
# else 202 with a job to poll on /convert/{job_id}, then ask again.


async def _fresh_base_manifest(ctx: RestContext, scope_obj: Scope, source_key: str) -> dict:
    """The base manifest of ``source_key``, or an HTTPException.

    409 when there is no fresh base bake to combine from: the viewer then asks
    for the manifest, which (re)bakes it."""
    storage = ctx.storage
    pending = pending_uploads.get(scope_obj, source_key)
    if pending is not None:
        raise HTTPException(status_code=409, detail=pending_upload_detail(source_key, pending))
    if not is_fea_artefact_source(source_key):
        raise HTTPException(status_code=415, detail=f"not a FEA artefact source: {source_key!r}")
    if not await storage.exists(scope_obj, source_key):
        raise HTTPException(status_code=404, detail=f"source not found: {source_key}")
    # Freshness first, from the stamp (or the manifest's head): a stale base --
    # which every pre-split, possibly huge, manifest is -- is refused without
    # ever being parsed. Only a current bake's manifest is read, and that is the
    # compact index (bake_version 6): the per-element tables that made the old
    # one weigh 148 MB on a large SIN model live in sidecars these routes never
    # need (they read field names, blob layouts and combination_steps).
    cached = await _check_cached_manifest(ctx, scope_obj, source_key, keep_stream=False)
    if cached is None:
        raise HTTPException(status_code=409, detail="no base bake yet; request the manifest first")
    if cached.stale is not None:
        raise HTTPException(status_code=409, detail=f"base bake is stale ({cached.stale}); request the manifest again")
    if cached.preliminary_job is not None:
        # A running bake's preliminary manifest lists only the fields done so far.
        raise HTTPException(status_code=409, detail="base bake still running; request the manifest when it is done")
    manifest_key = cached.manifest_key
    stored = int((cached.manifest_head or {}).get("size") or 0)
    if stored > _BASE_MANIFEST_MAX_STORED:
        # A current bake is an index, so this is not one a viewer produced
        # (an inline manifest uploaded under a current stamp); refuse to parse it.
        raise HTTPException(status_code=413, detail=f"base bake manifest is {stored} bytes stored; too large to read")
    try:
        manifest = json.loads((await storage.get_bytes(scope_obj, manifest_key)).decode("utf-8"))
    except FileNotFoundError:
        raise HTTPException(status_code=409, detail="no base bake yet; request the manifest first") from None
    except Exception as exc:
        logger.exception("fea-case: base manifest unreadable for %s", source_key)
        raise HTTPException(status_code=409, detail="base bake unreadable; request the manifest again") from exc
    return manifest


#: The most stored (gzip) bytes a base manifest may weigh for the combination
#: routes to parse it. The compact index of a large SIN model is well under 1 MB
#: gzipped; this only stops an inline manifest from being parsed whole.
_BASE_MANIFEST_MAX_STORED = 16 * 1024 * 1024


async def _cached_json(ctx: RestContext, scope_obj: Scope, key: str) -> dict | None:
    try:
        raw = await ctx.storage.get_bytes(scope_obj, key)
    except FileNotFoundError:
        return None
    except Exception:
        logger.exception("fea-case: cache read failed for %s", key)
        return None
    try:
        return json.loads(raw.decode("utf-8"))
    except Exception:
        logger.exception("fea-case: cache parse failed for %s; rebuilding", key)
        return None


async def _submit_lazy_job(
    request: Request,
    ctx: RestContext,
    user: User,
    scope_obj: Scope,
    *,
    source_key: str,
    target_format: str,
    derived_key: str,
    force: bool,
    step: int | None = None,
    field_name: str | None = None,
) -> dict:
    ctx.jobs.require("bake")
    try:
        job = await ctx.jobs.submit(
            JobRequest(
                source_key=source_key,
                target_format=target_format,
                scope=scope_obj,
                feature="bake",
                derived_key=derived_key,
                step=step,
                field_name=field_name,
                force_rebuild=force,
            )
        )
    except HTTPException:
        raise
    except Exception as exc:
        logger.exception("%s: enqueue failed for %s", target_format, source_key)
        await ctx.audit(request, user, scope_obj, target_format, key=source_key, status="error", error=str(exc))
        raise HTTPException(status_code=503, detail=f"enqueue failed: {exc}") from exc
    await ctx.audit(request, user, scope_obj, target_format, key=source_key, status="queued", job_id=job.job_id)
    return {"job_id": job.job_id, "status": job.status, "progress": job.progress, "stage": job.stage}


@router.get("/scopes/{scope}/fea/case")
async def api_scope_fea_case(
    request: Request,
    key: str,
    case: int,
    field: str | None = None,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """One lazy load combination of a base bake, materialised.

    200: the case overlay (``fea.case.json``) plus ``prefix``, the storage
    prefix its single-step blobs live under (``_derived/<src>.fea/cases/<n>-<recipeHash8>/``;
    the overlay's blob urls are relative to it). 202: ``{job_id, source_key,
    case, case_key, status, progress, stage}`` -- poll /convert/{job_id}, then ask
    again. 404: ``case`` is not a lazy combination of this bake. 409: there is no
    fresh base bake to combine from (ask for the manifest).

    ``field`` is accepted and checked against the bake, but a job materialises
    every field of the case: one superposition pass costs little more than one
    field's, and the next field asked for is then already there.
    """
    source_key = (key or "").strip().lstrip("/")
    if not source_key:
        raise HTTPException(status_code=400, detail="key required")
    await require_key_access(ctx, request, user, scope_obj, source_key)
    manifest = await _fresh_base_manifest(ctx, scope_obj, source_key)
    entry = next((e for e in manifest.get("combination_steps") or [] if int(e.get("n", -1)) == int(case)), None)
    if entry is None or not entry.get("recipe_hash"):
        raise HTTPException(status_code=404, detail=f"case {case} is not a lazy combination of {source_key}")
    if field is not None and field not in {f.get("name_canonical") for f in manifest.get("fields") or []}:
        raise HTTPException(status_code=404, detail=f"no field {field!r} in {source_key}")

    prefix = fea_case_prefix_for(source_key, f"{int(entry['n'])}-{str(entry['recipe_hash'])[:8]}")
    case_key = prefix + "fea.case.json"
    cached = await _cached_json(ctx, scope_obj, case_key)
    force = False
    if cached is not None:
        state = await result_state(ctx.storage, scope_obj, source_key, case_key)
        stale = state.reason or fea_case_stale_reason(cached, None, None, None)
        if stale is None and (cached.get("case") or {}).get("recipe_hash") == entry["recipe_hash"]:
            return JSONResponse({**cached, "prefix": prefix})
        logger.info("fea-case: cached case %s of %s is stale (%s) -- rebuilding", case, source_key, stale)
        force = state.usable
    job = await _submit_lazy_job(
        request,
        ctx,
        user,
        scope_obj,
        source_key=source_key,
        target_format="fea_case",
        derived_key=case_key,
        force=force,
        step=int(entry["n"]),
    )
    return JSONResponse(
        {**job, "source_key": source_key, "case": int(entry["n"]), "case_key": case_key}, status_code=202
    )


async def _upload_case_file(
    request: Request,
    ctx: RestContext,
    scope_obj: Scope,
    source_key: str,
    cf: CaseFile,
) -> JSONResponse:
    """``POST .../fea/artefact?name=cases/<n>-<hash8>/<file>``: one file of a
    browser-materialised load combination, into the server's case cache.

    Blobs first, the overlay last (it names only blobs already stored, so a
    reader that finds it finds a complete case). A case the cache already
    holds fresh is not replaced (409): the server's copy, or an earlier
    upload, wins. 404/409/422 as for ``GET .../fea/case`` and
    :mod:`~ada.comms.rest.fea_case_upload`.
    """
    manifest = await _fresh_base_manifest(ctx, scope_obj, source_key)
    try:
        entry = combination_entry(manifest, cf)
    except CaseUploadError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc

    prefix = fea_case_prefix_for(source_key, cf.case_dir)
    overlay_key = prefix + CASE_OVERLAY_NAME
    try:
        made_from = await uploaded_from(
            ctx.storage, scope_obj, source_key, overlay_key, request.query_params.get("source_etag")
        )
    except SourceReplaced as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    cached = await _cached_json(ctx, scope_obj, overlay_key)
    if cached is not None and fea_case_stale_reason(cached, None, None, None) is None:
        if (
            await is_usable(ctx.storage, scope_obj, source_key, overlay_key)
            and (cached.get("case") or {}).get("recipe_hash") == entry["recipe_hash"]
        ):
            raise HTTPException(status_code=409, detail=f"case {cf.n} is already cached")

    limit = DIRECT_UPLOAD_THRESHOLD_BYTES
    data = await read_body_limited(request, limit, detail=f"case file exceeds {limit} bytes")
    if not data:
        raise HTTPException(status_code=400, detail="empty body")

    try:
        if cf.is_overlay:
            overlay, names = validate_case_overlay(manifest, cf, entry, data)
            for blob_name in names:
                if not await ctx.storage.exists(scope_obj, prefix + blob_name):
                    raise CaseUploadError(409, f"{blob_name} is not uploaded yet; send the blobs first")
            payload = json.dumps(overlay, separators=(",", ":")).encode("utf-8")
            encoding = "gzip"
        else:
            validate_case_blob(manifest, cf, data)
            payload, encoding = data, None
    except CaseUploadError as exc:
        raise HTTPException(status_code=exc.status, detail=exc.detail) from exc

    key = prefix + cf.file
    try:

        def put():
            return ctx.storage.put_bytes(scope_obj, key, payload, content_encoding=encoding)

        if cf.is_overlay:
            await store_result(ctx.storage, scope_obj, source_key, key, made_from, put)
        else:
            await ensure_current(ctx.storage, scope_obj, source_key, made_from)
            await put()
    except SourceReplaced as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("fea case upload failed for %s/%s", source_key, cf.file)
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return JSONResponse({"key": key, "name": f"cases/{cf.case_dir}/{cf.file}"}, status_code=201)


def _envelope_dir(field: str) -> str:
    return "".join(c if c.isalnum() or c in "-_." else "_" for c in field)


@router.get("/scopes/{scope}/fea/envelope")
async def api_scope_fea_envelope(
    request: Request,
    key: str,
    field: str,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """One field's max / min over the lazy load combinations of a base bake.

    200: ``fea.envelope.json`` (``field``, ``components``, ``cases`` covered,
    ``skipped`` -- the combinations that need the raw records and are not in it
    --, ``scalar_range``, per-blob max/min blob + governing indices) plus
    ``prefix``. 202: a job, as for a case. 404: no such field or no lazy
    combinations. 409: no fresh base bake.
    """
    source_key = (key or "").strip().lstrip("/")
    if not source_key:
        raise HTTPException(status_code=400, detail="key required")
    await require_key_access(ctx, request, user, scope_obj, source_key)
    manifest = await _fresh_base_manifest(ctx, scope_obj, source_key)
    if not manifest.get("combination_steps"):
        raise HTTPException(status_code=404, detail=f"{source_key} has no lazy combinations")
    if field not in {f.get("name_canonical") for f in manifest.get("fields") or []}:
        raise HTTPException(status_code=404, detail=f"no field {field!r} in {source_key}")
    prefix = f"{fea_artefact_prefix_for(source_key)}envelopes/{_envelope_dir(field)}/"
    env_key = prefix + "fea.envelope.json"
    cached = await _cached_json(ctx, scope_obj, env_key)
    force = False
    if cached is not None:
        state = await result_state(ctx.storage, scope_obj, source_key, env_key)
        stale = state.reason or fea_case_stale_reason(cached, None, None, None)
        if stale is None:
            return JSONResponse({**cached, "prefix": prefix})
        force = state.usable
    job = await _submit_lazy_job(
        request,
        ctx,
        user,
        scope_obj,
        source_key=source_key,
        target_format="fea_envelope",
        derived_key=env_key,
        force=force,
        field_name=field,
    )
    return JSONResponse({**job, "source_key": source_key, "field": field, "envelope_key": env_key}, status_code=202)
