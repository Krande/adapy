"""FEM > Partition's server jobs (``formats/fem_partition.py``), through the job transport.

``POST /scopes/{scope}/fem/partition-runs``
    ``{specs_key, mesh?, config?, subset?, excludes?, tag?, force?}``: partition the bodies of the
    specs document at ``specs_key`` (and hex-mesh them with ``mesh: true``) on the server. The
    ``fem_partition`` feature without a mesh, ``fem_mesh`` with one. Returns the job (poll
    ``/convert/{job_id}``), the ``run_prefix`` the run's files are written under and the
    ``derived_key`` of its ``report.json``.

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
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from ..browser_jobs import job_fields
from ..job_transport import JobRequest
from ..scope import Scope
from .deps import RestContext, rest_context, scope_from_path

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


@router.post("/scopes/{scope}/fem/partition-runs")
async def api_fem_partition_run(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be a JSON object")
    specs_key = _key(body, "specs_key", ".json")
    mesh = bool(body.get("mesh"))
    feature = "fem_mesh" if mesh else "fem_partition"
    ctx.jobs.require(feature)
    for name, kind in (("config", dict), ("excludes", dict), ("subset", list)):
        if body.get(name) is not None and not isinstance(body[name], kind):
            raise HTTPException(status_code=400, detail=f"'{name}' must be a JSON {kind.__name__}")
    options = {
        "mesh": mesh,
        "config": body.get("config") or None,
        "subset": [str(s) for s in body.get("subset") or ()] or None,
        "excludes": body.get("excludes") or None,
        "tag": _TAG.sub("-", str(body.get("tag") or "run")).strip("-")[:48] or "run",
        "write_step": bool(body.get("write_step", True)),
        "write_glb": bool(body.get("write_glb", True)),
    }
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


@router.post("/scopes/{scope}/fem/mesh-quality")
async def api_fem_mesh_quality(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    body = await request.json()
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be a JSON object")
    mesh_key = _key(body, "mesh_key", ".vol.bin")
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
