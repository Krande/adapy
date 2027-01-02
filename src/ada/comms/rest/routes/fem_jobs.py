"""FEM > Partition's server jobs (``formats/fem_partition.py``), through the job transport.

``POST /scopes/{scope}/fem/partition-runs``
    ``{specs_key, mesh?, config?, subset?, excludes?, tag?, force?}``: partition the bodies of the
    specs document at ``specs_key`` (and hex-mesh them with ``mesh: true``) on the server. The
    ``fem_partition`` feature without a mesh, ``fem_mesh`` with one. Returns the job (poll
    ``/convert/{job_id}``), the ``run_prefix`` the run's files are written under and the
    ``derived_key`` of its ``report.json``.

``POST /scopes/{scope}/fem/partition-runs/from-selection``
    The same run, its bodies taken from a SELECTION of loaded models -- named as
    ``POST .../export-selection`` names one (a file, a published node, or a ``group`` of several)
    -- plus the run's options. The job (``fem_partition_selection``) reads the selection's exact
    solids, writes them as a specs document (``specs_key``) and partitions it. Returns the job,
    ``run_prefix``, ``derived_key`` and ``specs_key``.

``GET /scopes/{scope}/fem/partition-runs/{run_id}``
    ``{run_id, files}`` of a finished run of either kind (``run_id``: its ``run_prefix``'s last part).

``GET /scopes/{scope}/fem/partition-runs/{run_id}/export?format=step|ifc|sat&ignored=...&geometry=...``
    The run's bodies as one file, or (``geometry=partitioned&format=sat``) its cells as ACIS for a
    CAE; ``.../export/check`` is their health. The dev feed's export (:mod:`..partition_export`),
    over the scope's storage.

``POST /scopes/{scope}/fem/mesh-quality``
    ``{mesh_key, force?}``: every element's quality in a run's ``mesh.vol.bin`` (``fem_quality``).
    Returns the job and the ``derived_key`` of the quality document.

A worker pool runs them behind a queue; a queue-less server runs the same handlers in a job
process. The execution policy's ``core_job`` rows for these families judge an explicit worker
choice, as for every core job.
"""

from __future__ import annotations

import hashlib
import json
import pathlib
import re
from typing import Any, Callable

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import auth as auth_module
from ..auth import User
from ..browser_jobs import job_fields
from ..job_transport import JobRequest
from ..partition_export import export_check, export_input, stored_run, stored_run_files
from ..partition_feed import DONE, RUN_FILES, FeedError
from ..scope import Scope
from .deps import RestContext, rest_context, scope_from_path
from .key_access import require_key_access

router = APIRouter()

_TAG = re.compile(r"[^A-Za-z0-9._-]+")


def _key(body: dict, name: str, suffix: str) -> str:
    key = body.get(name)
    if not isinstance(key, str) or not key.strip():
        raise HTTPException(status_code=400, detail=f"'{name}' (a storage key) is required")
    key = key.strip().lstrip("/")
    if not key.lower().endswith(suffix):
        raise HTTPException(status_code=400, detail=f"'{name}' must name a {suffix} file")
    return key


async def _version(ctx: RestContext, scope: Scope, key: str) -> str:
    """The source's storage version, so an edited source is a new run and a repeat is a cache hit."""
    meta = await ctx.storage.head(scope, key)
    if meta is None:
        raise HTTPException(status_code=404, detail=f"not found in scope: {key}")
    return str(meta.get("e_tag") or f"{meta.get('size')}:{meta.get('last_modified')}")


def _digest(*parts: object) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode("utf-8")).hexdigest()[:16]


def _run_options(body: dict, *, default_tag: str) -> tuple[str, dict]:
    """The job feature (``fem_mesh`` with a mesh, else ``fem_partition``) and the run's options as
    the handler reads them; 400 for an option of the wrong shape."""
    mesh = bool(body.get("mesh"))
    for name, kind in (("config", dict), ("excludes", dict), ("subset", list)):
        if body.get(name) is not None and not isinstance(body[name], kind):
            raise HTTPException(status_code=400, detail=f"'{name}' must be a JSON {kind.__name__}")
    options = {
        "mesh": mesh,
        "config": body.get("config") or None,
        "subset": [str(s) for s in body.get("subset") or ()] or None,
        "excludes": body.get("excludes") or None,
        "tag": _TAG.sub("-", str(body.get("tag") or default_tag)).strip("-")[:48] or default_tag,
        "write_step": bool(body.get("write_step", True)),
        "write_glb": bool(body.get("write_glb", True)),
    }
    return ("fem_mesh" if mesh else "fem_partition"), options


@router.post("/scopes/{scope}/fem/partition-runs")
async def api_fem_partition_run(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be a JSON object")
    specs_key = _key(body, "specs_key", ".json")
    await require_key_access(ctx, request, user, scope_obj, specs_key)
    feature, options = _run_options(body, default_tag="run")
    ctx.jobs.require(feature)
    version = await _version(ctx, scope_obj, specs_key)
    run_id = f"{options['tag']}-{_digest(specs_key, version, options)}"
    run_prefix = f"_derived/fem_partition/{run_id}"
    derived_key = f"{run_prefix}/report.json"
    job = await ctx.jobs.submit(
        JobRequest(
            source_key=specs_key,
            target_format="fem_partition",
            scope=scope_obj,
            feature=feature,
            conversion_options=options,
            derived_key=derived_key,
            force_rebuild=bool(body.get("force")),
        )
    )
    return JSONResponse({**job_fields(job), "derived_key": derived_key, "run_prefix": run_prefix})


#: The job kind a selection's partition runs as (``formats/fem_partition.py``). A literal, as every
#: route names its own: importing it would pull the worker's handler chain into the API process.
FEM_PARTITION_SELECTION_KIND = "fem_partition_selection"


def _selection_group(body: dict) -> dict:
    """The selection as a NORMALISED group: ``group`` as sent, or ONE element named the way the
    export route names it (``source_key``, or ``collection`` + ``subject``) as a group of one."""
    from .clash_check import _group_from_body
    from .export_selection import _selection_from_body

    named = bool(body.get("source_key") or body.get("collection") or body.get("subject"))
    if body.get("group") is not None:
        if named:
            raise HTTPException(
                status_code=400,
                detail="'group' names the models itself: send it without 'source_key' or 'collection'/'subject'",
            )
        return _group_from_body(body.get("group"))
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
        raise HTTPException(
            status_code=400, detail="'group', 'source_key', or 'collection' and 'subject' together, is required"
        )
    element, path = _selection_from_body(body)
    if source_key:
        target: dict = {"kind": "file", "source_key": source_key}
    else:
        target = {
            "kind": "node",
            "provider": str(body.get("provider") or ""),
            "collection": collection,
            "subject": subject,
            "revision": body.get("revision") or None,
            "node": body.get("node") or None,
        }
    label = element or str(body.get("label") or "") or "selection"
    return _group_from_body({"name": label, "members": [{"target": target, "element": element, "path": path}]})


async def _refuse_unreadable_members(
    ctx: RestContext, request: Request, user: User, scope_obj: Scope, reads, group: dict, geometry_provider: str | None
) -> None:
    """Refuse, before anything is queued, a member there is no exact geometry behind: a source
    core cannot re-read into objects (a GLB), a file that is not there, or -- unless another
    provider's geometry is asked for -- a node its provider delivered as a MESH."""
    from ..selection_export import SELECTION_SOURCE_EXTS
    from .clash_check import _asset_manifest

    meshes: list[str] = []
    manifests: dict[tuple, object] = {}
    for member in group["members"]:
        target = member["target"]
        if target["kind"] == "file":
            key = target["source_key"]
            await require_key_access(ctx, request, user, scope_obj, key)
            ext = pathlib.PurePosixPath(key).suffix.lower()
            if ext not in SELECTION_SOURCE_EXTS:
                raise HTTPException(
                    status_code=415,
                    detail=(
                        f"{key}: a {ext or 'extensionless'} source has no model behind its tree to take solids "
                        f"from (supported: {sorted(SELECTION_SOURCE_EXTS)})"
                    ),
                )
            if not await ctx.storage.exists(scope_obj, key):
                raise HTTPException(status_code=404, detail=f"no source at {key!r}")
            continue
        if geometry_provider:
            continue
        asked = (target["collection"], target["subject"], target["revision"])
        if asked not in manifests:
            manifests[asked] = await _asset_manifest(reads, *asked)
        manifest = manifests[asked]
        if getattr(manifest, "build", None) is None:
            meshes.append(
                f"subject {target['subject']!r} claims delivery {manifest.delivery!r} from provider {manifest.provider!r}"
            )
    if meshes:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{'; '.join(sorted(set(meshes)))} and no build: there are no objects behind it to take solid "
                "bodies from. Read the selection from a provider that publishes objects ('geometry_provider')."
            ),
        )


@router.post("/scopes/{scope}/fem/partition-runs/from-selection")
async def api_fem_partition_from_selection(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Partition a SELECTION of loaded models: its solid bodies, named as the scene names them.

    Body: the selection as ``POST .../export-selection`` takes it -- ``{source_key}`` or
    ``{collection, subject, revision?, node?, provider?}`` with ``element?``, ``path?``, ``label?``;
    or ``{group: {name, members}, geometry_provider?}`` for several elements from one or several
    models -- plus the partition run's options (``mesh?, config?, subset?, excludes?, tag?``) and
    ``force?``. A source with no objects behind it, or a node delivered as a mesh, is refused here.

    Returns ``{job_id, status, derived_key, run_prefix, specs_key, cached}``: poll
    ``/convert/{job_id}``; the run's files (``partition_feed.RUN_FILES``) are under ``run_prefix``,
    ``derived_key`` is its ``report.json``. A repeat of a finished run answers ``cached: true`` and
    no job.
    """
    from ada.clash.group import group_token
    from ada.clash.options import ClashOptions

    from ..selection_partition import specs_key_for
    from .clash_check import (
        _geometry_options_token,
        _reads,
        _resolve_group,
        _route_with_reader,
    )

    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be a JSON object")
    feature, options = _run_options(body, default_tag="selection")
    raw_provider = body.get("geometry_provider")
    if raw_provider is not None and not isinstance(raw_provider, str):
        raise HTTPException(status_code=400, detail="'geometry_provider' must be a provider id")
    group = _selection_group(body)
    ctx.jobs.require(feature)

    reads = _reads(ctx, scope_obj, request)
    provider = (raw_provider or "").strip() or None
    await _refuse_unreadable_members(ctx, request, user, scope_obj, reads, group, provider)
    resolved, content = await _resolve_group(reads, group)
    if provider and all(
        m["target"]["kind"] == "file" or m["target"].get("provider") == provider for m in resolved["members"]
    ):
        # Nothing to re-address: the same run as asking for no provider.
        provider = None
    capability = await _route_with_reader(ctx, None, provider, needs="the partition of a selection")

    token = group_token(resolved["members"], content)
    collections = [m["target"]["collection"] for m in resolved["members"] if m["target"]["kind"] == "node"]
    geometry_token = await _geometry_options_token(reads, ClashOptions(geometry_provider=provider), collections)
    run_id = f"{options['tag']}-{_digest('selection', token, geometry_token, options)}"
    run_prefix = f"_derived/fem_partition/{run_id}"
    derived_key = f"{run_prefix}/report.json"
    specs_key = specs_key_for(run_id)
    answer = {"derived_key": derived_key, "run_prefix": run_prefix, "specs_key": specs_key}

    force = bool(body.get("force"))
    if not force and await ctx.storage.exists(scope_obj, f"{run_prefix}/{DONE}"):
        return JSONResponse({"job_id": None, "status": "done", "cached": True, **answer})

    job = await ctx.jobs.submit(
        JobRequest(
            source_key=f"group:{token}",
            target_format=FEM_PARTITION_SELECTION_KIND,
            scope=scope_obj,
            feature=feature,
            derived_prefix=run_prefix,
            derived_key=derived_key,
            conversion_options={**options, "group": resolved, "geometry_provider": provider, "specs_key": specs_key},
            force_rebuild=force,
            target_capability=capability,
        ),
        before_dispatch=lambda submitted: ctx.audit(
            request,
            user,
            scope_obj,
            FEM_PARTITION_SELECTION_KIND,
            key=derived_key,
            target_format=FEM_PARTITION_SELECTION_KIND,
            status="queued",
            job_id=submitted.job_id,
        ),
    )
    return JSONResponse({**job_fields(job), "cached": False, **answer})


_RUN_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")


async def _finished_run(ctx: RestContext, scope: Scope, run_id: str) -> list[str]:
    """The files of the finished run ``run_id`` in the scope's storage; 404 when there is none."""
    names: list[str] = []
    if _RUN_ID.match(run_id):
        entries = await ctx.storage.list_prefix(scope, f"_derived/fem_partition/{run_id}/")
        names = [e.key.rsplit("/", 1)[-1] for e in entries]
    if DONE not in names:
        raise HTTPException(status_code=404, detail=f"no finished partition run {run_id!r}")
    return sorted(n for n in names if n in RUN_FILES)


async def _export_stored(ctx: RestContext, scope: Scope, run_id: str, geometry: str, export: Callable[..., Any]) -> Any:
    """``export(root)`` over the run's own files, read from the scope's storage."""
    names = stored_run_files(await _finished_run(ctx, scope, run_id), geometry)
    files = {n: await ctx.storage.get_bytes(scope, f"_derived/fem_partition/{run_id}/{n}") for n in names}

    def work() -> Any:
        with stored_run(run_id, files) as root:
            return export(root)

    try:
        return await run_in_threadpool(work)
    except FeedError as e:
        raise HTTPException(status_code=e.status, detail=str(e)) from None


@router.get("/scopes/{scope}/fem/partition-runs/{run_id}")
async def api_fem_partition_run_files(
    run_id: str, scope_obj: Scope = Depends(scope_from_path), ctx: RestContext = Depends(rest_context)
) -> JSONResponse:
    return JSONResponse({"run_id": run_id, "files": await _finished_run(ctx, scope_obj, run_id)})


@router.get("/scopes/{scope}/fem/partition-runs/{run_id}/export")
async def api_fem_partition_run_export(
    run_id: str,
    format: str = "step",
    ignored: str = "exclude",
    geometry: str = "adjusted",
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    data, name, media = await _export_stored(
        ctx, scope_obj, run_id, geometry, lambda root: export_input(root, run_id, format, ignored, geometry)
    )
    return Response(
        data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.get("/scopes/{scope}/fem/partition-runs/{run_id}/export/check")
async def api_fem_partition_run_export_check(
    run_id: str,
    ignored: str = "exclude",
    geometry: str = "adjusted",
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    summary = await _export_stored(
        ctx, scope_obj, run_id, geometry, lambda root: export_check(root, run_id, ignored, geometry)
    )
    return JSONResponse(summary, headers={"Cache-Control": "no-store"})


@router.post("/scopes/{scope}/fem/mesh-quality")
async def api_fem_mesh_quality(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be a JSON object")
    mesh_key = _key(body, "mesh_key", ".vol.bin")
    await require_key_access(ctx, request, user, scope_obj, mesh_key)
    ctx.jobs.require("fem_quality")
    version = await _version(ctx, scope_obj, mesh_key)
    derived_key = f"_derived/fem_quality/{_digest(mesh_key, version)}.quality.json"
    job = await ctx.jobs.submit(
        JobRequest(
            source_key=mesh_key,
            target_format="fem_quality",
            scope=scope_obj,
            feature="fem_quality",
            derived_key=derived_key,
            force_rebuild=bool(body.get("force")),
        )
    )
    return JSONResponse({**job_fields(job), "derived_key": derived_key})
