"""ADA Studio FEA objects (``ada.fea/analysis@1``, ``<name>.adafea``): list, read, save, and export.

``GET /scopes/{scope}/fea/objects``
    List all ``.adafea`` objects in the scope with provenance, mesh, and solver run summaries.

``GET /scopes/{scope}/fea/objects/{key}``
    Read a single ``.adafea`` object by storage key.

``POST /scopes/{scope}/fea/objects``
    ``{key, name?, mesh_key?, setup?, fea_setup?, source_cad?, runs?, append_run?}``: save the object
    at ``key``. A new object gets its id here; an existing one keeps its id, and its ``revision``
    goes up when the settings, interactive ``fea_setup``, or mesh change. ``append_run`` records one
    or more solver executions (with result file keys such as ``.odb`` / ``.rmed`` / ``.sin``) on the
    object without bumping ``revision``. Saving over an object asks as an upload does (``replacing``).
    Returns ``{"key", "object", "changed"}``.

``POST /scopes/{scope}/fea/objects/export``
    ``{key, format}``: write the object's decks for ``abaqus`` / ``sesam`` / ``code_aster`` / ``calculix``
    on a worker (``fea_object_export``). Returns the job (poll ``/convert/{job_id}``) and the
    ``derived_key`` of the zip it writes.
"""

from __future__ import annotations

import hashlib
import pathlib
from dataclasses import replace

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from .. import auth as auth_module
from ..auth import User
from ..browser_jobs import job_fields
from ..converters.keys import is_preference_key
from ..replacing import ask, one_writer, rewritten
from ..scope import Scope
from ..storage import InvalidKey, check_key
from .deps import RestContext, optional_pool, rest_context, scope_from_path
from .key_access import reject_preference_key, require_key_access
from .run_access import hidden_runs, require_runs, run_id_of_key, run_keys_in

router = APIRouter()

EXPORT_FORMATS = ("abaqus", "sesam", "code_aster", "calculix")


def _check_key(key: object) -> str:
    if not isinstance(key, str) or not key.strip():
        raise HTTPException(status_code=400, detail="'key' (the object's storage key) is required")
    clean = key.strip().lstrip("/")
    reject_preference_key(clean)
    check_key(clean)
    if not clean.lower().endswith(".adafea"):
        raise HTTPException(status_code=400, detail="an FEA object's key ends in .adafea")
    if clean.startswith(("_derived/", "_simulations/", "_fea_objects/")):
        raise HTTPException(
            status_code=403, detail="an FEA object is not kept under _derived/, _simulations/, or _fea_objects/"
        )
    return clean


async def _read_object(ctx: RestContext, scope: Scope, key: str):
    from ada.simulation.fea_object import FeaAnalysis, FeaAnalysisError

    try:
        data = await ctx.storage.get_bytes(scope, key)
    except FileNotFoundError:  # the common case; a store that is down must not read as "none yet"
        return None
    try:
        return FeaAnalysis.loads(data)
    except FeaAnalysisError as exc:
        raise HTTPException(status_code=409, detail=f"{key} is not a readable FEA object: {exc}") from None


def _without(obj, hidden: set[str]):
    """``obj`` without the solver runs that name a hidden run."""
    return replace(obj, runs=[run for run in obj.runs if not hidden.intersection(run_keys_in(run.to_dict()))])


async def _seen_object(ctx: RestContext, request: Request, user: User, scope: Scope, obj):
    """``obj`` as the caller may see it: refused when a file it is made of is a simulation run's that the
    caller may not see, and without the solver runs that name one. So a run that is added shuts nobody
    out of the object. A file of a run that was deleted refuses nothing."""
    await require_runs(ctx, request, user, scope, run_keys_in(obj.files()))
    return _without(obj, await hidden_runs(ctx, request, user, scope, _named_by_runs(obj)))


def _named_by_runs(obj) -> list[str]:
    """The files of simulation runs the object's solver runs name."""
    return list(run_keys_in(*(run.to_dict() for run in obj.runs)).values())


@router.get("/scopes/{scope}/fea/objects")
async def api_fea_object_list(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ada.simulation.fea_object import (
        FeaAnalysis,
        FeaAnalysisError,
        is_fea_object_key,
        mesh_bound_conditions,
    )

    entries = await ctx.storage.list(scope_obj)
    found: list[tuple[str, FeaAnalysis]] = []
    for entry in entries:
        key = entry.key
        if (
            key.startswith(("_derived/", "_simulations/", "_fea_objects/"))
            or is_preference_key(key)
            or not is_fea_object_key(key)
        ):
            continue
        try:
            data = await ctx.storage.get_bytes(scope_obj, key)
            found.append((key, FeaAnalysis.loads(data)))
        except (Exception, FeaAnalysisError):  # noqa: BLE001
            continue
    named = [key for _, obj in found for key in (*obj.files(), *_named_by_runs(obj))]
    hidden = await hidden_runs(ctx, request, user, scope_obj, named)
    items: list[dict] = []
    for key, obj in found:
        if hidden.intersection(map(run_id_of_key, obj.files())):
            continue
        obj = _without(obj, hidden)
        solvers = sorted({r.solver for r in obj.runs})
        latest_by_solver: dict[str, dict] = {}
        for r in obj.runs:
            prev = latest_by_solver.get(r.solver)
            if prev is None or (r.created_at >= prev.get("created_at", "")):
                latest_by_solver[r.solver] = r.to_dict()
        items.append(
            {
                "key": key,
                "id": obj.id,
                "name": obj.name,
                "revision": obj.revision,
                "created_at": obj.created_at,
                "updated_at": obj.updated_at,
                "mesh": obj.mesh.to_dict(),
                "source_cad": obj.source_cad.to_dict() if obj.source_cad else None,
                "partition": obj.partition.to_dict() if obj.partition else None,
                "has_fea_setup": obj.fea_setup is not None,
                "mesh_bound_conditions": mesh_bound_conditions(obj),
                "run_count": len(obj.runs),
                "solvers": solvers,
                "latest_runs": latest_by_solver,
            }
        )
    items.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
    return JSONResponse({"objects": items})


@router.get("/scopes/{scope}/fea/objects/download/{key:path}")
async def api_fea_object_download(
    key: str,
    request: Request,
    include_mesh: bool = Query(default=True),
    include_results: bool = Query(default=True),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    """Download a self-contained ``.adafea`` ZIP bundle containing manifest + FEA setup/loads/BCs,
    original & adjusted CAD, partition settings/topology/excludes, and (optionally) the volume mesh
    and solver run results."""
    from ada.simulation.fea_object import build_adafea_bundle, mesh_bound_conditions

    clean = _check_key(key)
    obj = await _read_object(ctx, scope_obj, clean)
    if obj is None:
        raise HTTPException(status_code=404, detail=f"no FEA object at {clean!r}")

    # Before any of its files is read.
    obj = await _seen_object(ctx, request, user, scope_obj, obj)
    keys_to_fetch = set(obj.files(mesh=include_mesh))
    if include_results:
        keys_to_fetch.update(key for run in obj.runs for key in run.files())

    blobs: dict[str, bytes] = {}
    for blob_key in sorted(keys_to_fetch):
        try:
            await require_key_access(ctx, request, user, scope_obj, blob_key)
            blobs[blob_key] = await ctx.storage.get_bytes(scope_obj, blob_key)
        except HTTPException as exc:
            if exc.status_code == 404:
                continue  # refused preference key or deleted run: omitted and named in manifest
            raise
        except (FileNotFoundError, InvalidKey):
            continue
        except Exception:  # noqa: BLE001 - missing optional asset is recorded in bundle manifest
            continue

    bundle_bytes = build_adafea_bundle(
        obj,
        lambda k, _scope=None: blobs.get(k.lstrip("/")),
        include_mesh=include_mesh,
        include_results=include_results,
    )
    filename = pathlib.PurePosixPath(clean).name
    if not filename.lower().endswith(".adafea"):
        filename = f"{filename}.adafea"
    bound = mesh_bound_conditions(obj)
    headers = {
        "Content-Disposition": f'attachment; filename="{filename}"',
        "X-AdaFea-Include-Mesh": "true" if include_mesh else "false",
        "X-AdaFea-Include-Results": "true" if include_results else "false",
        "X-AdaFea-Mesh-Bound-Count": str(len(bound)),
    }
    await ctx.audit(request, user, scope_obj, "fea_object_download", key=clean, status="ok")
    return Response(content=bundle_bytes, media_type="application/zip", headers=headers)


@router.get("/scopes/{scope}/fea/objects/{key:path}")
async def api_fea_object_get(
    key: str,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    from ada.simulation.fea_object import mesh_bound_conditions

    clean = _check_key(key)
    obj = await _read_object(ctx, scope_obj, clean)
    if obj is None:
        raise HTTPException(status_code=404, detail=f"no FEA object at {clean!r}")
    obj = await _seen_object(ctx, request, user, scope_obj, obj)
    return JSONResponse({"key": clean, "object": obj.to_dict(), "mesh_bound_conditions": mesh_bound_conditions(obj)})


@router.post("/scopes/{scope}/fea/objects")
async def api_fea_object_save(
    body: dict,
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """Make an object or change one. Who may: :mod:`..replacing`. A solver run that is not in the object yet is
    anybody's to add (``append_run`` and nothing else): it replaces nothing, and the object stays its
    uploader's.

    Who may see the simulation runs the object names is asked first, of the object as it is stored and as
    it will be. Solver runs the caller may not see stay in it and are not in the answer; a save that would
    replace one (``runs``, or ``append_run`` with its id) is refused."""
    key = _check_key(body.get("key"))
    async with one_writer(scope_obj, key):  # from the read on: of two runs added at once, both are kept
        obj, changed = await _save_object(body, key, request, scope_obj, user, ctx)
    obj = _without(obj, await hidden_runs(ctx, request, user, scope_obj, _named_by_runs(obj)))
    await ctx.audit(request, user, scope_obj, "fea_object_save", key=key, status="ok")
    return JSONResponse({"key": key, "object": obj.to_dict(), "changed": changed})


async def _save_object(body: dict, key: str, request: Request, scope_obj: Scope, user: User, ctx: RestContext):
    from ada.simulation.fea_object import (
        MESH_FORMATS,
        FeaAnalysis,
        FeaAnalysisError,
        FeaMeshRef,
        FeaPartitionRef,
        FeaSolverRunRecord,
        FeaSourceCadRef,
        _keys_of,
    )

    before = await ctx.storage.head(scope_obj, key)
    existing = await _read_object(ctx, scope_obj, key)

    append_raw = body.get("append_run")
    only_append_run = (
        existing is not None
        and append_raw is not None
        and not any(k in body for k in ("mesh_key", "setup", "fea_setup", "source_cad", "partition", "runs", "name"))
    )

    mesh_key = (body.get("mesh_key") or (existing.mesh.key if existing else "")).strip().lstrip("/")
    # What the request names was asked about with the request; what the object names already is not in it.
    # Asked before who may replace the object.
    if existing is not None:
        added_raw = append_raw if isinstance(append_raw, list) else [append_raw]
        added_ids = {str(r["id"]) for r in added_raw if isinstance(r, dict) and r.get("id")}
        replaced = [r for r in existing.runs if body.get("runs") is not None or r.id in added_ids]
        named = run_keys_in(existing.files(), *(run.to_dict() for run in replaced))
        await require_runs(ctx, request, user, scope_obj, named)

    # Parse every structured reference before touching storage, then enforce key access on every
    # referenced key so forbidden preference or simulation-run files never leak existence, size,
    # or SHA-256 and are never saved into an FEA object.
    source_cad = existing.source_cad if existing else None
    if "source_cad" in body:
        if body["source_cad"] is None:
            source_cad = None
        else:
            try:
                source_cad = FeaSourceCadRef.from_dict(body["source_cad"])
            except FeaAnalysisError as exc:
                raise HTTPException(status_code=400, detail=f"invalid source_cad: {exc}") from None

    partition = existing.partition if existing else None
    if "partition" in body:
        if body["partition"] is None:
            partition = None
        else:
            try:
                partition = FeaPartitionRef.from_dict(body["partition"])
            except FeaAnalysisError as exc:
                raise HTTPException(status_code=400, detail=f"invalid partition: {exc}") from None

    parsed_runs: list[FeaSolverRunRecord] | None = None
    if "runs" in body and body["runs"] is not None:
        if not isinstance(body["runs"], list):
            raise HTTPException(status_code=400, detail="invalid FEA object: runs: must be a list")
        try:
            parsed_runs = [FeaSolverRunRecord.from_dict(r) for r in body["runs"]]
        except FeaAnalysisError as exc:
            raise HTTPException(status_code=400, detail=f"invalid FEA object: {exc}") from None

    added: list[FeaSolverRunRecord] | None = None
    if append_raw is not None:
        try:
            added = [
                FeaSolverRunRecord.from_dict(r) for r in (append_raw if isinstance(append_raw, list) else [append_raw])
            ]
        except FeaAnalysisError as exc:
            raise HTTPException(status_code=400, detail=f"invalid FEA object: {exc}") from None

    body_keys: list[str] = []
    for raw_k in (body.get("mesh_key"), body.get("mesh_glb_key"), body.get("mesh_npz_key")):
        if isinstance(raw_k, str) and raw_k.strip():
            body_keys.append(raw_k.strip())
    if "source_cad" in body and source_cad is not None:
        body_keys.extend(_keys_of(source_cad.to_dict()))
    if "partition" in body and partition is not None:
        body_keys.extend(_keys_of(partition.to_dict()))
    if parsed_runs is not None:
        body_keys.extend(k for r in parsed_runs for k in r.files())
    if added is not None:
        body_keys.extend(k for r in added for k in r.files())
    existing_keys = (
        {k.lstrip("/") for k in (*existing.files(), *(k for r in existing.runs for k in r.files()))}
        if existing is not None
        else set()
    )
    for ref_key in body_keys:
        await require_key_access(
            ctx, request, user, scope_obj, ref_key, allow_deleted_run=(ref_key.lstrip("/") in existing_keys)
        )

    if existing is not None:
        kept_keys: list[str] = []
        if not body.get("mesh_key") and existing.mesh.key:
            kept_keys.append(existing.mesh.key)
        if not body.get("mesh_glb_key") and existing.mesh.glb_key:
            kept_keys.append(existing.mesh.glb_key)
        if not body.get("mesh_npz_key") and existing.mesh.npz_key:
            kept_keys.append(existing.mesh.npz_key)
        if "source_cad" not in body and existing.source_cad is not None:
            kept_keys.extend(_keys_of(existing.source_cad.to_dict()))
        if "partition" not in body and existing.partition is not None:
            kept_keys.extend(_keys_of(existing.partition.to_dict()))
        for ref_key in kept_keys:
            await require_key_access(ctx, request, user, scope_obj, ref_key, allow_deleted_run=True)

    if only_append_run:
        mesh = existing.mesh
    else:
        if not mesh_key:
            raise HTTPException(status_code=400, detail="'mesh_key' (the mesh this object analyses) is required")
        if pathlib.PurePosixPath(mesh_key).suffix.lower() not in MESH_FORMATS:
            raise HTTPException(status_code=400, detail=f"{mesh_key}: a mesh is a {', '.join(sorted(MESH_FORMATS))}")
        try:
            mesh_bytes = await ctx.storage.get_bytes(scope_obj, mesh_key)
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail=f"no mesh at {mesh_key!r}") from None
        mesh = FeaMeshRef(
            mesh_key,
            hashlib.sha256(mesh_bytes).hexdigest(),
            len(mesh_bytes),
            MESH_FORMATS[pathlib.PurePosixPath(mesh_key).suffix.lower()],
            glb_key=body.get("mesh_glb_key") or (existing.mesh.glb_key if existing else None),
            npz_key=body.get("mesh_npz_key") or (existing.mesh.npz_key if existing else None),
        )

    if "source_cad" in body and source_cad is not None and source_cad.key and not source_cad.sha256:
        try:
            cad_bytes = await ctx.storage.get_bytes(scope_obj, source_cad.key.lstrip("/"))
            source_cad.sha256 = hashlib.sha256(cad_bytes).hexdigest()
            source_cad.size = len(cad_bytes)
            if not source_cad.format:
                source_cad.format = pathlib.PurePosixPath(source_cad.key).suffix.lstrip(".").lower() or None
        except Exception:  # noqa: BLE001
            pass

    if "partition" in body and partition is not None and partition.partition_doc_key and not partition.sha256:
        try:
            p_bytes = await ctx.storage.get_bytes(scope_obj, partition.partition_doc_key.lstrip("/"))
            partition.sha256 = hashlib.sha256(p_bytes).hexdigest()
        except Exception:  # noqa: BLE001
            pass

    name = str(body.get("name") or (existing.name if existing else pathlib.PurePosixPath(key).stem)).strip()
    try:
        if existing is None:
            obj = FeaAnalysis(name=name, mesh=mesh, setup={}, source_cad=source_cad, partition=partition)
            obj = obj.with_setup(body.get("setup") or {})
            if "fea_setup" in body and body["fea_setup"] is not None:
                obj = obj.with_fea_setup(body["fea_setup"])
            obj.revision = 1
            changed = True
        else:
            obj = existing.with_setup(body.get("setup") if "setup" in body else existing.setup)
            if "fea_setup" in body:
                obj = obj.with_fea_setup(body["fea_setup"])
            mesh_moved = (existing.mesh.key, existing.mesh.sha256) != (mesh.key, mesh.sha256)
            if mesh_moved and obj.revision == existing.revision:
                obj.revision += 1
            obj.mesh = mesh
            obj.name = name or existing.name
            cad_changed = (source_cad.to_dict() if source_cad else None) != (
                existing.source_cad.to_dict() if existing.source_cad else None
            )
            part_changed = (partition.to_dict() if partition else None) != (
                existing.partition.to_dict() if existing.partition else None
            )
            obj.source_cad = source_cad
            obj.partition = partition
            changed = obj.revision != existing.revision or obj.name != existing.name or cad_changed or part_changed

        if parsed_runs is not None:
            obj.runs = parsed_runs
            changed = True

        if added is not None:
            for run in added:
                obj = obj.with_run(run)
            changed = True
    except FeaAnalysisError as exc:
        raise HTTPException(status_code=400, detail=f"invalid FEA object: {exc}") from None
    data, pool = obj.dumps().encode("utf-8"), optional_pool(request)
    if only_append_run and _new_runs(existing, added):
        await rewritten(pool, scope_obj, key, before, await ctx.storage.put_bytes(scope_obj, key, data))
    else:
        write = await ask(ctx.storage, pool, user, scope_obj, key)
        await write.stored(await ctx.storage.put_bytes(scope_obj, key, data))
    return obj, changed


def _new_runs(existing, added) -> bool:
    """None of ``added`` would replace a run of the object: a run is told by its id. One that is there with all
    it says, but for the time, is the same request again."""

    def said(run) -> dict:
        return run.to_dict() | {"created_at": None}

    there = {r.id: said(r) for r in existing.runs}
    return all(there.get(r.id, said(r)) == said(r) for r in added)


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
    obj = await _seen_object(ctx, request, user, scope_obj, obj)
    for ref_key in obj.files():
        await require_key_access(ctx, request, user, scope_obj, ref_key, allow_deleted_run=True)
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
