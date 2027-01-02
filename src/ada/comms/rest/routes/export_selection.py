"""``POST /api/scopes/{scope}/export-selection`` -- a selected element of a loaded model, and
everything under it, as a downloadable STEP or IFC file.

THE ROUTE NEVER OPENS THE MODEL. Like the clash check it prices a derived key from a cheap
content token (``head()``'s e_tag) and the selection's identity, answers a repeat from the store,
and otherwise enqueues a job that reads the model where the readers live (a worker, or this
process's local transport). Exports of a large selection are slow -- the whole source is read to
find one deck -- which is why this is a job and not a response body.

TWO WAYS TO NAME THE MODEL, exactly one per request, for the reasons ``routes/clash_check.py``
gives: a FILE core reads (``source_key``), or a PUBLISHED NODE whose provider reads its own
format into ``ada`` objects (``collection`` + ``subject``). What the user selected INSIDE that
model rides separately as ``element`` (the tree row's name; omitted for the model's root row)
and ``path`` (the row names from below the root down to it), because names repeat.

SEVERAL ELEMENTS, from one model or several, are a third form: ``group`` (``_submit_group_export``),
written as one file with one part per member.

A PROVIDER'S OWN FORMAT is a fourth: a node's provider may offer its source format, cut to the
selection (``ada.assets.download_formats``), listed by ``GET .../export-selection/formats`` and
asked for here by its id as ``format`` (``_submit_provider_download``). Same route, same gates,
same download; the provider writes the file on a worker that advertised the format.

A NODE DELIVERED AS A MESH IS REFUSED HERE, not in the job: a mesh-only provider hands over
triangles and no objects, so there is nothing to write a STEP from and an IFC could only be a
tessellated shell of what the user thinks they are downloading. Saying so before anything is
queued is the honest answer.
"""

from __future__ import annotations

import pathlib

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from ada.clash.group import group_token
from ada.clash.options import ClashOptions

from .. import auth as auth_module
from ..auth import User
from ..browser_jobs import job_fields
from ..job_transport import JobRequest
from ..queue import capability_token
from ..scope import Scope
from ..selection_export import (
    SELECTION_EXPORT_FORMATS,
    SELECTION_SOURCE_EXTS,
    SelectionExportError,
    download_filename,
    export_filename,
    group_export_derived_key,
    parse_export_options,
    provider_download_derived_key,
    selection_derived_key,
)
from .clash_check import (
    _asset_source_key,
    _geometry_options_token,
    _group_from_body,
    _licensed_pools,
    _reads,
    _resolve_group,
    _route_with_reader,
    _source_content_token,
)
from .deps import RestContext, rest_context, scope_from_path
from .key_access import require_key_access

router = APIRouter()


def _selection_from_body(body: dict) -> tuple[str | None, list[str]]:
    element = body.get("element")
    if element is not None and not isinstance(element, str):
        raise HTTPException(status_code=400, detail="'element' must be a string or null")
    raw_path = body.get("path") or []
    if not isinstance(raw_path, list) or not all(isinstance(p, str) for p in raw_path):
        raise HTTPException(status_code=400, detail="'path' must be a list of names")
    element = element or None
    if element is None and raw_path:
        raise HTTPException(status_code=400, detail="'path' names a selection, so 'element' is required with it")
    if element is not None and raw_path and raw_path[-1] != element:
        raise HTTPException(status_code=400, detail="'path' must end at 'element' -- it is the way down to it")
    return element, list(raw_path)


async def _relations_token(request: Request, scope_obj: Scope, fmt: str, collections: list[str]) -> str | None:
    """The token over the relation sets a file of ``collections`` is written with -- read as the
    export job reads them (``worker.relation_lookup``) -- or None for a format written without
    them, without a database, or when none exist."""
    from ..selection_export import RELATION_FORMATS

    pool = getattr(request.app.state, "db_pool", None)
    if fmt not in RELATION_FORMATS or pool is None or not collections:
        return None
    from ..db.attribute_index import readable_share_origins
    from ..db.node_relations import readable_scopes, relations_token_for

    scope = scope_obj.prefix()
    try:
        scopes = readable_scopes(scope, await readable_share_origins(pool, scope=scope, user_sub=""))
        return await relations_token_for(pool, scopes=scopes, collections=collections)
    except Exception:  # noqa: BLE001 - no relations table yet: the key is the one it always was
        return None


def _export_options_from_body(body: dict, user: User) -> dict:
    """``export_options`` (``parse_export_options``), the defaults filled in; 400 when it names
    something the writers do not know. An IFC header's author is the signed-in user, whatever the
    body says."""
    try:
        options = parse_export_options(body.get("export_options"))
    except SelectionExportError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    author = (user.display_name or user.email or user.sub or "").strip()
    if author:
        options["ifc_header"] = {**(options["ifc_header"] or {}), "author": author[:200]}
    return options


@router.post("/scopes/{scope}/export-selection")
async def api_export_selection(
    body: dict,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Start (or answer from the store) an export. Returns ``{job_id, derived_key, cached, filename}``.

    Body: ``{format: "step"|"ifc", element?, path?, label?, force?, export_options?}`` plus ONE of
    ``{source_key}`` or ``{collection, subject, revision?, node?, provider?}``. ``node`` is the
    published node the viewer loaded (a covered row's own id); ``element`` narrows within it by
    name. ``label`` only names the download when no element is selected -- the model as the viewer
    calls it. ``export_options``: how the file is written (``step_schema``: AP214, the default, or
    AP242).

    ``format`` may also be a download format the node's PROVIDER offers (``GET
    .../export-selection/formats``): the node form only, written by the provider
    (:func:`_submit_provider_download`).
    """
    fmt = str(body.get("format") or "").lower()
    if not fmt:
        raise HTTPException(
            status_code=400,
            detail=(
                f"'format' must be one of {sorted(SELECTION_EXPORT_FORMATS)}, or a download format the "
                f"node's provider offers (GET .../export-selection/formats)"
            ),
        )
    if fmt not in SELECTION_EXPORT_FORMATS:
        return await _submit_provider_download(body, request, ctx, scope_obj, user, fmt)
    export_options = _export_options_from_body(body, user)
    if body.get("group") is not None:
        return await _submit_group_export(body, request, ctx, scope_obj, user, fmt, export_options)
    source_key = str(body.get("source_key") or "")
    collection = str(body.get("collection") or "")
    subject = str(body.get("subject") or "")
    if source_key and (collection or subject):
        raise HTTPException(
            status_code=400,
            detail=(
                "name the model ONE way: 'source_key' for a file core reads, or 'collection' + "
                "'subject' for a published node whose provider reads it"
            ),
        )
    if not source_key and not (collection and subject):
        raise HTTPException(status_code=400, detail="'source_key', or 'collection' and 'subject' together, is required")
    element, path = _selection_from_body(body)

    ctx.jobs.require("export_selection")
    reads = _reads(ctx, scope_obj, request)

    if source_key:
        await require_key_access(ctx, request, user, scope_obj, source_key)
        ext = pathlib.PurePosixPath(source_key).suffix.lower()
        if ext not in SELECTION_SOURCE_EXTS:
            raise HTTPException(
                status_code=415,
                detail=(
                    f"a {ext or 'extensionless'} source cannot be exported by selection: there is no "
                    f"model behind its tree to re-read (supported: {sorted(SELECTION_SOURCE_EXTS)})"
                ),
            )
        if not await ctx.storage.exists(scope_obj, source_key):
            raise HTTPException(status_code=404, detail=f"no source at {source_key!r}")
        target = {"source_key": source_key}
        token_key = source_key
        target_format = "export_selection"
        options: dict = {"source_key": source_key}
    else:
        token_key, manifest = await _asset_source_key(reads, collection, subject, body.get("revision") or None)
        asked_provider = str(body.get("provider") or "")
        if asked_provider and asked_provider != manifest.provider:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"subject {subject!r} at {manifest.revision} was produced by provider "
                    f"{manifest.provider!r}, not {asked_provider!r}"
                ),
            )
        if manifest.build is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"subject {subject!r} claims delivery {manifest.delivery!r} from provider "
                    f"{manifest.provider!r} and no build: there are no objects behind it to write a STEP "
                    f"or IFC from"
                ),
            )
        node = str(body.get("node") or subject)
        target = {"collection": collection, "subject": subject, "revision": manifest.revision, "node": node}
        # The kind as a LITERAL, as every route names its own: importing it from `..formats`
        # would pull the worker's handler chain into the slim API process.
        target_format = "export_selection_asset"
        options = dict(target)

    filename = export_filename(element or str(body.get("label") or "") or None, fmt)
    content_token = await _source_content_token(reads, token_key)
    derived_key = selection_derived_key(
        content_token,
        target,
        fmt=fmt,
        element=element,
        path=path,
        filename=filename,
        export_options=export_options,
        relations_token=await _relations_token(request, scope_obj, fmt, [collection] if collection else []),
    )

    if not bool(body.get("force")) and await ctx.storage.exists(scope_obj, derived_key):
        return JSONResponse({"job_id": None, "derived_key": derived_key, "cached": True, "filename": filename})

    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=token_key,
            target_format=target_format,
            scope=scope_obj,
            feature="export_selection",
            derived_prefix=derived_key.rsplit("/", 1)[0],
            derived_key=derived_key,
            conversion_options={
                **options,
                "format": fmt,
                "element": element,
                "path": path,
                "export_options": export_options,
            },
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            scope_obj,
            "export_selection",
            key=derived_key,
            target_format=target_format,
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return JSONResponse({**job_fields(submitted), "derived_key": derived_key, "cached": False, "filename": filename})


#: The job kind a download in a provider's own format runs as (``formats/export_selection.py``).
#: A literal, as the other kinds are here.
ASSET_DOWNLOAD_KIND = "asset_download"


async def _download_format_entries(ctx: RestContext) -> dict[str, dict]:
    """``{"<provider>/<format>": entry}``: every download format a live worker advertises
    (``asset_download_formats`` on its heartbeat), or -- with no queue -- what this process
    registered, since it is the one that would write the file."""
    if ctx.jobs.kind == "local":
        try:
            from ada.assets.download_formats import download_formats
        except ImportError:
            return {}
        return {
            row["slug"]: {**row, "writable_pools": [None] if row.get("available", True) else []}
            for row in download_formats()
        }
    return await ctx.jobs.advertised_specs("asset_download_formats")


def _writable_pools(entry: dict) -> set[str | None]:
    pools = entry.get("writable_pools")
    if isinstance(pools, list):
        return {(capability_token(p) or None) if isinstance(p, str) else None for p in pools}
    return set() if entry.get("available") is False else {None}


def _download_pool(entry: dict) -> str | None:
    """The pool a download in ``entry``'s format is routed to: the default pool when a worker
    there writes it, else one that needs no licence, else any. 409 when none can."""
    pools = _writable_pools(entry)
    if not pools:
        reason = entry.get("error")
        raise HTTPException(
            status_code=409,
            detail=(
                f"download format {entry.get('id')!r} of provider {entry.get('provider')!r} is advertised, "
                f"and no live worker can write it right now{f' ({reason})' if reason else ''}"
            ),
        )
    if None in pools:
        return None
    named = sorted(p for p in pools if p is not None)
    licensed = _licensed_pools(entry)
    return next((p for p in named if p not in licensed), named[0])


def _format_row(entry: dict) -> dict:
    """What the viewer's menu is told about one provider format."""
    row = {
        "provider": entry.get("provider"),
        "id": entry.get("id"),
        "label": entry.get("label") or entry.get("id"),
        "extension": entry.get("extension"),
        "media_type": entry.get("media_type") or "application/octet-stream",
        # What produces the file: a job of this kind, started by POSTing the format's id as
        # `format` to `export-selection` with the node -- the same route, gates and download as
        # core's own formats.
        "job_kind": ASSET_DOWNLOAD_KIND,
        "available": bool(_writable_pools(entry)),
    }
    if entry.get("description"):
        row["description"] = entry["description"]
    return row


@router.get("/scopes/{scope}/export-selection/formats")
async def api_export_selection_formats(
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """The download formats PROVIDERS offer for their own nodes, beside core's STEP and IFC.

    ``{formats: [{provider, id, label, extension, media_type, description?, job_kind, available}]}``.
    The viewer offers a format for a selection in a node that ``provider`` published, and starts it
    by POSTing ``format: id`` to ``export-selection``. Listed while a live worker advertises it;
    ``available`` is false when one advertises it and none can write it right now.
    """
    entries = await _download_format_entries(ctx)
    rows = [_format_row(e) for e in entries.values() if e.get("provider") and e.get("id")]
    return JSONResponse({"formats": sorted(rows, key=lambda r: (str(r["provider"]), str(r["id"])))})


async def _submit_provider_download(
    body: dict,
    request: Request,
    ctx: RestContext,
    scope_obj: Scope,
    user: User,
    fmt: str,
) -> JSONResponse:
    """A published node's selection in its provider's OWN format (``ada.assets.download_formats``).

    The node form only -- ``{format, collection, subject, revision?, node?, provider?, element?,
    path?, label?, force?}`` -- since a provider's format is written by the provider that published
    the node. The same gates as core's formats: the scope (``scope_from_path``), the provider grants
    the manifest is read through (``_reads``), the transport's ``export_selection`` feature (with its
    execution policy and worker access) and the audit row. The job runs on a pool whose worker
    advertised the format.
    """
    if body.get("group") is not None or body.get("source_key"):
        raise HTTPException(
            status_code=400,
            detail=(
                f"'format' must be one of {sorted(SELECTION_EXPORT_FORMATS)} for a file or a group: {fmt!r} "
                f"could only be a provider's own format, which is written for one published node "
                f"('collection' + 'subject')"
            ),
        )
    collection = str(body.get("collection") or "")
    subject = str(body.get("subject") or "")
    if not (collection and subject):
        raise HTTPException(status_code=400, detail="'collection' and 'subject' are required for a provider's format")
    element, path = _selection_from_body(body)

    ctx.jobs.require("export_selection")
    reads = _reads(ctx, scope_obj, request)
    token_key, manifest = await _asset_source_key(reads, collection, subject, body.get("revision") or None)
    asked_provider = str(body.get("provider") or "")
    if asked_provider and asked_provider != manifest.provider:
        raise HTTPException(
            status_code=409,
            detail=(
                f"subject {subject!r} at {manifest.revision} was produced by provider "
                f"{manifest.provider!r}, not {asked_provider!r}"
            ),
        )
    entry = (await _download_format_entries(ctx)).get(f"{manifest.provider}/{fmt}")
    if entry is None:
        raise HTTPException(
            status_code=409,
            detail=(
                f"provider {manifest.provider!r} offers no download format {fmt!r} here (no live worker "
                f"advertises it); core's own are {sorted(SELECTION_EXPORT_FORMATS)}"
            ),
        )
    capability = _download_pool(entry)

    node = str(body.get("node") or subject)
    target = {"collection": collection, "subject": subject, "revision": manifest.revision, "node": node}
    extension = str(entry.get("extension") or ".bin")
    filename = download_filename(element or str(body.get("label") or "") or None, extension)
    content_token = await _source_content_token(reads, token_key)
    derived_key = provider_download_derived_key(
        content_token, target, provider=manifest.provider, fmt=fmt, element=element, path=path, filename=filename
    )
    answer = {"derived_key": derived_key, "filename": filename, "media_type": entry.get("media_type")}

    if not bool(body.get("force")) and await ctx.storage.exists(scope_obj, derived_key):
        return JSONResponse({"job_id": None, "cached": True, **answer})

    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=token_key,
            target_format=ASSET_DOWNLOAD_KIND,
            scope=scope_obj,
            feature="export_selection",
            derived_prefix=derived_key.rsplit("/", 1)[0],
            derived_key=derived_key,
            conversion_options={
                **target,
                "provider": manifest.provider,
                "format": fmt,
                "extension": extension,
                "element": element,
                "path": path,
            },
            target_capability=capability,
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            scope_obj,
            "export_selection",
            key=derived_key,
            target_format=ASSET_DOWNLOAD_KIND,
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return JSONResponse({**job_fields(submitted), "cached": False, **answer})


async def _submit_group_export(
    body: dict,
    request: Request,
    ctx: RestContext,
    scope_obj: Scope,
    user: User,
    fmt: str,
    export_options: dict,
) -> JSONResponse:
    """Several elements as one file: ``{group: {name, members}, format, geometry_provider?, label?,
    force?, export_options?}``, members in the group clash check's form
    (``ada.clash.group.normalise_group``).

    ``geometry_provider`` reads every node member from that provider's publish of the same element
    (``ada.clash.geometry_source``) -- how a selection made in a mesh-only provider's model is
    written from a provider that has objects behind it. Members it cannot match are left out and
    named in the ``.log.json`` beside the file.
    """
    if body.get("source_key") or body.get("collection") or body.get("subject"):
        raise HTTPException(
            status_code=400,
            detail="'group' names the models itself: send it without 'source_key' or 'collection'/'subject'",
        )
    raw_provider = body.get("geometry_provider")
    if raw_provider is not None and not isinstance(raw_provider, str):
        raise HTTPException(status_code=400, detail="'geometry_provider' must be a provider id")
    group = _group_from_body(body.get("group"))
    for member in group["members"]:
        if member["target"]["kind"] == "file":
            await require_key_access(ctx, request, user, scope_obj, member["target"]["source_key"])

    ctx.jobs.require("export_selection")

    reads = _reads(ctx, scope_obj, request)
    resolved, content = await _resolve_group(reads, group)
    provider = (raw_provider or "").strip() or None
    if provider and all(
        m["target"]["kind"] == "file" or m["target"].get("provider") == provider for m in resolved["members"]
    ):
        # Nothing to re-address: the same export as asking for no provider, so the same file.
        provider = None
    capability = await _route_with_reader(ctx, None, provider, needs="the selection export")

    token = group_token(resolved["members"], content)
    collections = [m["target"]["collection"] for m in resolved["members"] if m["target"]["kind"] == "node"]
    geometry_token = await _geometry_options_token(reads, ClashOptions(geometry_provider=provider), collections)
    filename = export_filename(str(body.get("label") or "") or resolved["name"], fmt)
    derived_key = group_export_derived_key(
        token,
        geometry_token,
        filename,
        export_options,
        relations_token=await _relations_token(request, scope_obj, fmt, collections),
    )

    if not bool(body.get("force")) and await ctx.storage.exists(scope_obj, derived_key):
        return JSONResponse({"job_id": None, "derived_key": derived_key, "cached": True, "filename": filename})

    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=f"group:{token}",
            # A literal, as for the other two kinds.
            target_format="export_selection_group",
            scope=scope_obj,
            feature="export_selection",
            derived_prefix=derived_key.rsplit("/", 1)[0],
            derived_key=derived_key,
            conversion_options={
                "group": resolved,
                "format": fmt,
                "geometry_provider": provider,
                "export_options": export_options,
            },
            target_capability=capability,
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            scope_obj,
            "export_selection",
            key=derived_key,
            target_format="export_selection_group",
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return JSONResponse({**job_fields(submitted), "derived_key": derived_key, "cached": False, "filename": filename})
