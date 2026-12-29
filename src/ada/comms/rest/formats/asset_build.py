"""Build one asset node on demand (``asset_build``) -- the worker half of Decision 1's ``build`` kind.

Synthetic: there is no source file to download. The job carries the identity core composed the
derived key from, plus the provider's OPAQUE options, and this handler:

1. resolves the builder registered for the job's CAPABILITY (never for a provider id),
2. runs it in an executor with the scope-bound sync storage facade and the derived prefix core
   composed, so the builder writes under a prefix it could not have chosen,
3. validates the returned summary's provenance against the request -- a build that answers a
   different request is refused HERE, at the writer, rather than at every reader,
4. stores the summary at ``job.derived_key``.

Why validation happens twice (here and in the browser, ``@/assets/delivery.ts``): this side
catches a builder bug at the moment it happens and keeps the bad summary out of the store; the
browser catches a stale or hand-placed blob under a key it did not write. Neither makes the other
redundant, and the message names the disagreeing field either way.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
import traceback as tb_module

import asyncpg

from ada.assets.build import BuildError, BuildSummary, NothingToBuild
from ada.assets.builders import (
    AssetBuilderError,
    BuildRequest,
    asset_builder,
    empty_build_summary,
    finish_build_summary,
    invoke_builder,
)
from ada.assets.parts import PartsBuilder
from ada.config import logger

from ..queue import JOB_STATUS_DONE, JOB_STATUS_ERROR, Job, JobQueue
from ..storage import Storage
from ..worker.audit import _audit_done
from ..worker.cancel import is_cancelled
from ..worker.source_nodes import _SyncStorageFacade
from .registry import JobContext, SyntheticFormatHandler

ASSET_BUILD_KIND = "asset_build"


async def _run_asset_build(
    *,
    job: Job,
    scope,
    storage: "Storage",
    queue: "JobQueue",
    db_pool: "asyncpg.Pool | None",
    started_at: float,
) -> None:
    job_id = job.job_id
    opts = job.conversion_options or {}
    capability = opts.get("capability")
    request_fields = ("provider", "collection", "subject", "revision", "fingerprint", "hierarchy_source")
    missing = [f for f in (*request_fields, "capability") if not opts.get(f)]
    if missing:
        msg = f"conversion_options missing {', '.join(missing)} for an {ASSET_BUILD_KIND} job"
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage="build", error=msg)
        await _audit_done(db_pool, job_id, "error", msg, started_at)
        return

    request = BuildRequest(
        provider=opts["provider"],
        collection=opts["collection"],
        subject=opts["subject"],
        revision=opts["revision"],
        node=opts.get("node"),
        fingerprint=opts["fingerprint"],
        hierarchy_source=opts["hierarchy_source"],
    )
    derived_prefix = opts.get("derived_prefix") or job.derived_key.rsplit("/", 1)[0]

    try:
        builder = asset_builder(capability)
        if opts.get("parts"):
            # Several nodes as one model: this builder once per node, then the merge.
            builder = PartsBuilder(builder, opts["parts"], rebuild=job.force_rebuild)
    except AssetBuilderError as exc:
        # Routing put this job on a pool that cannot serve it. That is a deployment fact, not a
        # provider bug, and the message says which capability went unserved.
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage="build", error=str(exc))
        await _audit_done(db_pool, job_id, "error", str(exc), started_at)
        return

    loop = asyncio.get_running_loop()
    sync_storage = _SyncStorageFacade(storage, scope, loop)

    async def _aprog(stage: str, frac: float) -> None:
        await queue.update(job_id, stage=stage, progress=max(0.1, min(0.95, float(frac))))

    def _sync_on_progress(stage: str, frac: float) -> None:
        try:
            asyncio.run_coroutine_threadsafe(_aprog(stage, frac), loop)
        except Exception:  # noqa: BLE001 - progress must never sink a build
            pass

    # Cooperative cancellation, as the plugin path does it: the builder runs in a thread, so it
    # cannot be reaped by killing a child; a builder that ignores the event simply runs on.
    # A server that runs this in its own process hands over the event its cancel sets, which the
    # builder then sees at once; a worker polls.
    cancel_event = getattr(queue, "cancel_event", None) or threading.Event()

    async def _cancel_poller() -> None:
        while True:
            await asyncio.sleep(2.0)
            if await is_cancelled(queue, db_pool, job_id):
                cancel_event.set()
                return

    poller = asyncio.create_task(_cancel_poller())

    async def _ended_cancelled() -> bool:
        """End the job as cancelled if it was, with nothing stored. Asked again here: a builder may
        end between two polls, and one that stops early may return as if it had finished."""
        if not cancel_event.is_set() and not await is_cancelled(queue, db_pool, job_id):
            return False
        logger.info("worker: asset_build %s cancelled by user mid-run", job_id)
        try:
            await queue.update(job_id, status="cancelled", stage="cancelled", progress=1.0, error=None)
        except Exception:  # noqa: BLE001 - the cancel is on record already; the audit row below still ends
            logger.debug("worker: could not mark job %s cancelled", job_id, exc_info=True)
        await _audit_done(db_pool, job_id, "cancelled", "cancelled by user", started_at)
        return True

    # The descendants core decided this build must skip (apply-changes.md section 4). Handed over
    # only when there are some and only to a builder that declares the parameter, so a provider
    # older than it keeps working (``ada.assets.builders.invoke_builder``).
    exclude_nodes = sorted({str(n) for n in opts.get("exclude_nodes") or ()})

    def _invoke():
        return invoke_builder(
            builder,
            opts.get("options") or {},
            exclude_nodes=exclude_nodes,
            request=request,
            storage=sync_storage,
            scope=scope,
            derived_prefix=derived_prefix,
            on_progress=_sync_on_progress,
            cancel_event=cancel_event,
        )

    try:
        await queue.update(job_id, stage="build", progress=0.10)
        result, honoured = await loop.run_in_executor(None, _invoke)
    except NothingToBuild as exc:
        if await _ended_cancelled():
            return
        # An answer, not a failure: stored where the GLB would have gone, so a repeat reads it
        # instead of building again, and recorded as skipped -- never as an error a bot files.
        await _store_empty(job, request, opts, storage, scope, queue, db_pool, started_at, str(exc))
        return
    except Exception as exc:
        if await _ended_cancelled():
            return
        logger.exception("worker: asset_build failed for job %s", job_id)
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage="build", error=str(exc))
        await _audit_done(db_pool, job_id, "error", str(exc), started_at, traceback=tb_module.format_exc())
        return
    finally:
        if poller is not None:
            poller.cancel()
    if await _ended_cancelled():
        return

    try:
        summary = finish_build_summary(
            result, honoured, request, derived_prefix=derived_prefix, exclude_nodes=exclude_nodes
        )
    except BuildError as exc:
        logger.error("worker: asset_build %s produced a summary core refused: %s", job_id, exc)
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage="validate", error=str(exc))
        await _audit_done(db_pool, job_id, "error", str(exc), started_at)
        return

    try:
        await queue.update(job_id, stage="upload", progress=0.95)
        await storage.put_bytes(
            scope, job.derived_key, json.dumps(summary.to_dict()).encode("utf-8"), content_encoding="gzip"
        )
    except Exception as exc:
        logger.exception("worker: asset_build summary upload failed for job %s", job_id)
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage="upload", error=str(exc))
        await _audit_done(db_pool, job_id, "error", str(exc), started_at)
        return

    await queue.update(job_id, status=JOB_STATUS_DONE, stage="ready", progress=1.0, error=None)
    logger.info(
        "worker: asset_build %s/%s@%s node=%s finished job %s in %.1fs",
        request.collection,
        request.subject,
        request.revision,
        request.node or "all",
        job_id,
        time.monotonic() - started_at,
    )
    await _audit_done(db_pool, job_id, "done", None, started_at, metrics=_build_audit_metrics(summary))


#: Most warnings one audit row carries; the build summary at the derived key keeps them all.
_AUDIT_WARNINGS_CAP = 50


def _build_audit_metrics(summary: BuildSummary) -> dict:
    """A finished build's counts and warnings for its audit row (``convert_meta.build``): what it
    left out -- members it could not tessellate, among them -- is visible where its outcome is."""
    build: dict = {"counts": dict(summary.counts)}
    if summary.warnings:
        build["warnings"] = list(summary.warnings[:_AUDIT_WARNINGS_CAP])
        if len(summary.warnings) > _AUDIT_WARNINGS_CAP:
            build["warnings_total"] = len(summary.warnings)
    return {"convert_meta": {"build": build}}


async def _store_empty(
    job: Job,
    request: BuildRequest,
    opts: dict,
    storage: "Storage",
    scope,
    queue: "JobQueue",
    db_pool: "asyncpg.Pool | None",
    started_at: float,
    reason: str,
) -> None:
    """Finish a build whose builder found nothing to draw: an ``empty`` summary at the derived key,
    the job done, the audit row skipped with the reason."""
    job_id = job.job_id
    summary = empty_build_summary(request, reason, provider_version=opts.get("provider_version"))
    try:
        await storage.put_bytes(
            scope, job.derived_key, json.dumps(summary.to_dict()).encode("utf-8"), content_encoding="gzip"
        )
    except Exception as exc:
        logger.exception("worker: asset_build empty summary upload failed for job %s", job_id)
        await queue.update(job_id, status=JOB_STATUS_ERROR, stage="upload", error=str(exc))
        await _audit_done(db_pool, job_id, "error", str(exc), started_at)
        return
    logger.info("worker: asset_build %s has nothing to draw: %s", job_id, reason)
    await queue.update(job_id, status=JOB_STATUS_DONE, stage="empty", progress=1.0, error=None)
    await _audit_done(db_pool, job_id, "skipped", reason, started_at)


class AssetBuildHandler(SyntheticFormatHandler):
    """On a server without a queue this runs on a thread of the server and not in a job process.

    A job process has only the builders of ``ADA_WORKER_PRELOAD`` and the ``ada.plugins`` entry
    points: one registered while the server runs is not there, nor is what a provider keeps in
    memory. A cancel ends a job process, so its builder could not stop by itself (``cancel_event``).
    And a build is often short, beside which a process takes long to start. The price: a native
    fault in a builder ends the server.
    """

    kind = ASSET_BUILD_KIND
    runs_in_server_process = True

    async def run(self, job: Job, ctx: JobContext) -> None:
        await _run_asset_build(
            job=job,
            scope=ctx.scope,
            storage=ctx.storage,
            queue=ctx.queue,
            db_pool=ctx.db_pool,
            started_at=ctx.started_at,
        )
