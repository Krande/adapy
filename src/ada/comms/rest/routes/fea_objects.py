"""ADA Studio FEA objects (``ada.fea/analysis@1``, ``<name>.adafea``): save and export.

``POST /scopes/{scope}/fea/objects``
    ``{key, name?, mesh_key?, setup}``: save the object at ``key``. A new object gets its id here; an
    existing one keeps its id, and its ``revision`` goes up when the settings or the mesh change. The
    mesh's sha256 is taken from the stored mesh, so the object says which mesh it was made on.
    Returns ``{"key", "object", "changed"}``.

``POST /scopes/{scope}/fea/objects/export``
    ``{key, format}``: write the object's decks for ``abaqus`` / ``sesam`` / ``code_aster`` / ``calculix``
    on a worker (``fea_object_export``). Returns the job (poll ``/convert/{job_id}``) and the
    ``derived_key`` of the zip it writes.

A run started from an object is an ordinary simulation run on it as a ``fem-model`` subject, filed in
the run batch ``fea-<object id>`` (``ada.simulation.batches``): ``GET .../simulations?batch=fea-<id>``
lists the object's runs, by its id, so the link survives renames and moves. Nothing of the runs is
copied into the object.
"""

from __future__ import annotations

import hashlib
import pathlib

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import auth as auth_module
from ..auth import User
from ..browser_jobs import job_fields
from ..scope import Scope
from .deps import RestContext, rest_context, scope_from_path

router = APIRouter()

EXPORT_FORMATS = ("abaqus", "sesam", "code_aster", "calculix")


def _check_key(key: object) -> str:
    if not isinstance(key, str) or not key.strip():
        raise HTTPException(status_code=400, detail="'key' (the object's storage key) is required")
    clean = key.strip().lstrip("/")
    if not clean.lower().endswith(".adafea"):
        raise HTTPException(status_code=400, detail="an FEA object's key ends in .adafea")
    if clean.startswith(("_derived/", "_simulations/")):
        raise HTTPException(status_code=403, detail="an FEA object is not kept under _derived/ or _simulations/")
    return clean


async def _read_object(ctx: RestContext, scope: Scope, key: str):
    from ada.simulation.fea_object import FeaAnalysis, FeaAnalysisError

    try:
        data = await ctx.storage.get_bytes(scope, key)
    except Exception:  # noqa: BLE001 - missing is the common case
        return None
    try:
        return FeaAnalysis.loads(data)
    except FeaAnalysisError as exc:
        raise HTTPException(status_code=409, detail=f"{key} is not a readable FEA object: {exc}") from None


@router.post("/scopes/{scope}/fea/objects")
async def api_fea_object_save(
    body: dict,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ada.simulation.fea_object import (
        MESH_FORMATS,
        FeaAnalysis,
        FeaAnalysisError,
        FeaMeshRef,
    )

    key = _check_key(body.get("key"))
    existing = await _read_object(ctx, scope_obj, key)
    mesh_key = (body.get("mesh_key") or (existing.mesh.key if existing else "")).strip().lstrip("/")
    if not mesh_key:
        raise HTTPException(status_code=400, detail="'mesh_key' (the mesh this object analyses) is required")
    if pathlib.PurePosixPath(mesh_key).suffix.lower() not in MESH_FORMATS:
        raise HTTPException(status_code=400, detail=f"{mesh_key}: a mesh is a {', '.join(sorted(MESH_FORMATS))}")
    try:
        mesh_bytes = await ctx.storage.get_bytes(scope_obj, mesh_key)
    except Exception:  # noqa: BLE001
        raise HTTPException(status_code=404, detail=f"no mesh at {mesh_key!r}") from None
    mesh = FeaMeshRef(
        mesh_key,
        hashlib.sha256(mesh_bytes).hexdigest(),
        len(mesh_bytes),
        MESH_FORMATS[pathlib.PurePosixPath(mesh_key).suffix.lower()],
    )
    name = str(body.get("name") or (existing.name if existing else pathlib.PurePosixPath(key).stem)).strip()
    try:
        if existing is None:
            obj = FeaAnalysis(name=name, mesh=mesh, setup={})
            obj = obj.with_setup(body.get("setup") or {})
            obj.revision = 1
            changed = True
        else:
            obj = existing.with_setup(body.get("setup") if "setup" in body else existing.setup)
            mesh_moved = (existing.mesh.key, existing.mesh.sha256) != (mesh.key, mesh.sha256)
            if mesh_moved and obj.revision == existing.revision:
                obj.revision += 1
            obj.mesh = mesh
            obj.name = name or existing.name
            changed = obj.revision != existing.revision or obj.name != existing.name
    except FeaAnalysisError as exc:
        raise HTTPException(status_code=400, detail=f"invalid FEA object: {exc}") from None
    await ctx.storage.put_bytes(scope_obj, key, obj.dumps().encode("utf-8"))
    await ctx.audit(request, user, scope_obj, "fea_object_save", key=key, status="ok")
    return JSONResponse({"key": key, "object": obj.to_dict(), "changed": changed})


@router.post("/scopes/{scope}/fea/objects/export")
async def api_fea_object_export(
    body: dict,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ada.simulation.fea_object import KIND

    from ..job_transport import JobRequest

    key = _check_key(body.get("key"))
    fmt = body.get("format")
    if fmt not in EXPORT_FORMATS:
        raise HTTPException(status_code=400, detail=f"'format': one of {', '.join(EXPORT_FORMATS)}")
    obj = await _read_object(ctx, scope_obj, key)
    if obj is None:
        raise HTTPException(status_code=404, detail=f"no FEA object at {key!r}")
    derived_key = f"_derived/{key}.export/{obj.revision}/{fmt}.zip"
    job = await ctx.jobs.submit(
        JobRequest(
            source_key=f"_synthetic/fea-object/{obj.id}/{fmt}",
            target_format=KIND,
            scope=scope_obj,
            feature="fea_export",
            conversion_options={"key": key, "format": fmt},
            derived_key=derived_key,
        )
    )
    return JSONResponse({**job_fields(job), "derived_key": derived_key, "revision": obj.revision})
