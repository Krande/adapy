"""``/api/dev/partition-feed/*``: the partition run feed (:mod:`..partition_feed`). DEV ONLY.

Mounted only when ``ADA_PARTITION_FEED_DIR`` names a folder when the app is created:

* ``GET  /dev/partition-feed``                          -- ``{root_set, runs: [...]}``, newest first
* ``GET  /dev/partition-feed/runs/{run_id}/export?format=step|ifc|sat&ignored=include|exclude&geometry=adjusted|raw|partitioned``
  -- the run's input as one named STEP / IFC file, or the partitioned cellular ACIS ``.sat`` model
  (``<run>_partitioned_cells.sat``) importable into CAE with all cells intact
* ``GET  /dev/partition-feed/runs/{run_id}/export/check?ignored=...&geometry=...`` -- the
  exported bodies' health (faceted / invalid / surfaces-only ... by name)
* ``GET  /dev/partition-feed/runs/{run_id}/{name}``     -- one of the run's contract files;
  ``report.json`` with its change records stamped with their algorithm (:mod:`..partition_trace`)
* ``GET  /dev/partition-feed/excludes``                 -- ``excludes.json`` (``ada.hexpipe/excludes@1``)
* ``PUT  /dev/partition-feed/excludes``                 -- ``{upsert, remove}`` merged into the latest
  file on disk (others' entries kept), written atomically; answers the new document
* ``POST /dev/partition-feed/runs/{run_id}/journal``    -- write one save's feedback
  (``journal/<run_id>/<seq>.json``); answers ``{seq, path}``

The feed folder is read on every request, so runs the algorithm adds show up without a restart.
"""

from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.concurrency import run_in_threadpool

from .. import auth as auth_module
from ..auth import User
from ..partition_export import export_check, export_input
from ..partition_feed import (
    FeedError,
    feed_root,
    list_runs,
    read_excludes,
    read_fea_setup,
    read_fea_solve_summary,
    run_file,
    update_excludes,
    write_fea_setup,
    write_fea_solve_summary,
    write_feedback,
)
from ..partition_trace import annotate_report

router = APIRouter()


def _root():
    root = feed_root()
    if root is None:
        raise HTTPException(status_code=404, detail="no partition feed (ADA_PARTITION_FEED_DIR is not set)")
    return root


def _fail(e: FeedError) -> HTTPException:
    return HTTPException(status_code=e.status, detail=str(e))


@router.get("/dev/partition-feed")
async def api_partition_feed() -> JSONResponse:
    root = _root()
    runs = await run_in_threadpool(list_runs, root)
    return JSONResponse({"root_set": True, "runs": runs})


@router.get("/dev/partition-feed/runs/{run_id}/export")
async def api_partition_feed_export(
    run_id: str, format: str = "step", ignored: str = "exclude", geometry: str = "adjusted"
) -> Response:
    """The run's input as one named STEP or IFC file (:mod:`..partition_export`)."""
    try:
        data, name, media = await run_in_threadpool(export_input, _root(), run_id, format, ignored, geometry)
    except FeedError as e:
        raise _fail(e) from None
    return Response(
        data,
        media_type=media,
        headers={"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"},
    )


@router.get("/dev/partition-feed/runs/{run_id}/export/check")
async def api_partition_feed_export_check(
    run_id: str, ignored: str = "exclude", geometry: str = "adjusted"
) -> JSONResponse:
    """The exported bodies' health (:func:`..partition_export.export_check`)."""
    try:
        summary = await run_in_threadpool(export_check, _root(), run_id, ignored, geometry)
    except FeedError as e:
        raise _fail(e) from None
    return JSONResponse(summary, headers={"Cache-Control": "no-store"})


@router.get("/dev/partition-feed/runs/{run_id}/fea-setup")
async def api_partition_feed_fea_setup_get(run_id: str) -> JSONResponse:
    try:
        doc = await run_in_threadpool(read_fea_setup, _root(), run_id)
    except FeedError as e:
        raise _fail(e) from None
    if doc is None:
        raise HTTPException(status_code=404, detail="no saved FEA setup for this run")
    return JSONResponse(doc, headers={"Cache-Control": "no-store"})


@router.put("/dev/partition-feed/runs/{run_id}/fea-setup")
async def api_partition_feed_fea_setup_put(
    request: Request,
    run_id: str,
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    body = await request.json()
    who = getattr(user, "email", None) or getattr(user, "sub", None)
    try:
        out = await run_in_threadpool(write_fea_setup, _root(), run_id, body, who)
    except FeedError as e:
        raise _fail(e) from None
    return JSONResponse(out)


@router.get("/dev/partition-feed/runs/{run_id}/fea-solve-summary")
async def api_partition_feed_fea_solve_summary_get(run_id: str) -> JSONResponse:
    try:
        doc = await run_in_threadpool(read_fea_solve_summary, _root(), run_id)
    except FeedError as e:
        raise _fail(e) from None
    if doc is None:
        raise HTTPException(status_code=404, detail="no FEA solve summary for this run")
    return JSONResponse(doc, headers={"Cache-Control": "no-store"})


@router.put("/dev/partition-feed/runs/{run_id}/fea-solve-summary")
async def api_partition_feed_fea_solve_summary_put(
    request: Request,
    run_id: str,
) -> JSONResponse:
    body = await request.json()
    try:
        out = await run_in_threadpool(write_fea_solve_summary, _root(), run_id, body)
    except FeedError as e:
        raise _fail(e) from None
    return JSONResponse(out)


@router.get("/dev/partition-feed/runs/{run_id}/{name}")
async def api_partition_feed_file(run_id: str, name: str) -> Response:
    try:
        path, media = run_file(_root(), run_id, name)
    except FeedError as e:
        raise _fail(e) from None
    if name == "report.json":
        # Stamped with each change's algorithm and origin; served as it is when it does not parse.
        try:
            report = await run_in_threadpool(lambda: annotate_report(json.loads(path.read_text(encoding="utf-8"))))
        except (OSError, ValueError):
            report = None
        if isinstance(report, dict):
            return JSONResponse(report, headers={"Cache-Control": "no-store"})
    return FileResponse(path, media_type=media, headers={"Cache-Control": "no-store"})


@router.post("/dev/partition-feed/runs/{run_id}/journal")
async def api_partition_feed_journal(
    run_id: str,
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    body = await request.json()
    try:
        out = await run_in_threadpool(
            write_feedback, _root(), run_id, body, getattr(user, "email", None) or getattr(user, "sub", None)
        )
    except FeedError as e:
        raise _fail(e) from None
    return JSONResponse(out)


@router.get("/dev/partition-feed/excludes")
async def api_partition_feed_excludes() -> JSONResponse:
    return JSONResponse(await run_in_threadpool(read_excludes, _root()))


@router.put("/dev/partition-feed/excludes")
async def api_partition_feed_excludes_put(
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    body = await request.json()
    who = getattr(user, "email", None) or getattr(user, "sub", None)
    try:
        out = await run_in_threadpool(update_excludes, _root(), body, who)
    except FeedError as e:
        raise _fail(e) from None
    return JSONResponse(out)
