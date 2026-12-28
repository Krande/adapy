"""One job, end to end: the shared pre/post steps around a format handler — cancel/poison
guards, cached-blob short-circuit, source download, conversion settings, progress plumbing.
"""

from __future__ import annotations

import asyncio
import pathlib
import shutil
import tempfile
import time
from concurrent.futures import (  # noqa: F401 — kept for the legacy _process_one signature
    ThreadPoolExecutor,
)
from typing import Awaitable, Callable

import asyncpg

from ada.config import logger

from .. import db as db_module
from ..derived_cache import (
    MAX_ATTEMPTS,
    SourceReplaced,
    ensure_current,
    is_recorded,
    is_usable,
    read_versions,
    result_state,
)
from ..formats.registry import JobContext, resolve
from ..private_tmp import prefix_for
from ..queue import (
    JOB_STATUS_DONE,
    JOB_STATUS_ERROR,
    JOB_STATUS_RUNNING,
    POISON_ERROR_PREFIX,
    POISON_STAGE,
    JobQueue,
    write_progress,
)
from ..storage import ShareEnded, Storage
from . import state
from .audit import _audit_done, _report_job_status_over_api
from .blobs import fetch_source
from .cancel import is_cancelled
from .pools import LEASE_FRESH_SECONDS, MAX_DELIVERIES
from .settings import read_conversion_settings
from .state import _scope_of, _touch_liveness


async def _should_skip_cancelled(db_pool: "asyncpg.Pool | None", job_id: str, queue: "JobQueue | None" = None) -> bool:
    """True when a job was already cancelled before this worker picked it up.

    Best-effort by design, and the two failure directions are not symmetric:
    answering False for a cancelled job costs one job run that the mid-run
    cancel checks then stop, while refusing to run on a failed query would let
    a database hiccup silently drain the queue. So anything unexpected means
    "run it" (``worker.cancel.is_cancelled``).
    """
    return await is_cancelled(queue, db_pool, job_id)


#: Job statuses after which a job is over: a delivery that finds one of them is a duplicate.
_FINISHED = frozenset({JOB_STATUS_DONE, JOB_STATUS_ERROR, "cancelled"})


async def _update_unless_finished(queue, job_id: str, **fields) -> bool:
    """Write ``fields`` to the job record unless the job has already finished -- as a
    compare-and-set on the record's revision (``JobQueue.update_unless_terminal``), so a stale
    delivery can never land a status over a newer ``done``. Any other queue (a queue-less
    server's job process, the only writer of its job) checks, then writes. True when written."""
    # Asked by type, not by attribute: the job process's stand-in queue (local_runner) raises on
    # any attribute it does not have.
    if isinstance(queue, JobQueue):
        return await queue.update_unless_terminal(job_id, **fields) is not None
    job = await queue.get(job_id)
    if job is None or job.status in _FINISHED:
        return False
    await queue.update(job_id, **fields)
    return True


#: What :func:`_process_one` answers for a delivery that must come back later rather than be
#: acked: the caller NAKs it with a delay (``worker.loop``).
DEFER = "defer"


def _duplicate_delivery(job, lease_owner: str | None) -> tuple[str, str] | None:
    """``(what, why)`` when this delivery of ``job`` must not run it, or None (run it).

    A job's messages carry only its id, and a job id is never enqueued twice, so a delivery
    that finds the job FINISHED is a duplicate: its lease lapsed while the job ran to its end
    (a missed refresh, a dropped connection, a long external job), and JetStream delivered it
    again -- ``("drop", ...)``: acked, gone. One that finds the job RUNNING under another
    delivery that refreshed its lease within ``LEASE_FRESH_SECONDS`` must not start a second
    run either, but must not be acked: that runner may still die without finishing, and then
    this message is the job's only way back -- ``("defer", ...)``: NAKed with a delay, so it
    comes back and is looked at again. A running job whose lease is older has lost its runner,
    and this delivery runs it again (the ordinary redelivery)."""
    if job.status in _FINISHED:
        return "drop", f"duplicate delivery of finished job (status {job.status})"
    owner = getattr(job, "lease_owner", None)
    # By ``lease_at`` alone, never ``updated_at``: a deferral itself stamps ``updated_at``
    # (``_count_deferred``), so a dead runner would look alive for ever to its own redeliveries.
    if (
        job.status == JOB_STATUS_RUNNING
        and owner
        and owner != lease_owner
        and time.time() - float(getattr(job, "lease_at", 0.0) or 0.0) < LEASE_FRESH_SECONDS
    ):
        return DEFER, f"another delivery is running it ({owner})"
    return None


async def _count_deferred(queue, job_id: str) -> None:
    """One more delivery of the job that was deferred rather than run: the poison-pill guard
    does not count it (``Job.deferred_deliveries``). Compare-and-set; best effort."""
    try:
        if isinstance(queue, JobQueue):
            await queue.update_if(
                job_id,
                lambda j: j.status not in _FINISHED,
                apply=lambda j: setattr(j, "deferred_deliveries", int(j.deferred_deliveries or 0) + 1),
            )
            return
        job = await queue.get(job_id)
        if job is not None:
            await queue.update(job_id, deferred_deliveries=int(getattr(job, "deferred_deliveries", 0) or 0) + 1)
    except Exception:  # noqa: BLE001 - the worst case is a guard that counts one delivery too many
        logger.debug("worker: could not count a deferred delivery of %s", job_id, exc_info=True)


async def _process_one(
    job_id: str,
    queue: JobQueue,
    storage: Storage,
    pool: ThreadPoolExecutor | None,
    db_pool: asyncpg.Pool | None,
    delivery_count: int = 1,
    model_row: dict | None = None,
    lease_owner: str | None = None,
) -> str | None:
    """Run one delivery of a job. Returns :data:`DEFER` when the delivery must come back later
    (the caller NAKs it with a delay) and None when it is done with (the caller acks it)."""
    # ``pool`` is unused since the convert call moved into a forked
    # subprocess (see subprocess_convert.run_isolated_convert). The
    # parameter stays so the caller signature is unchanged for now;
    # remove once we're sure no tests reach in for the executor handle.
    del pool
    started_at = time.monotonic()
    job = await queue.get(job_id)
    if job is None:
        logger.warning("worker: job %s not found in KV; skipping", job_id)
        return

    scope = _scope_of(job)

    # A redelivery of a job that is over: drop it (the caller acks it). One of a job another
    # delivery is still running: defer it (the caller NAKs it with a delay; it comes back and is
    # looked at again). Neither starts a second run or writes an error, and the record and its
    # audit row stay as the run that counts left them. Before the poison-pill guard below, which
    # would otherwise turn a finished multi-hour job into "exceeded N delivery attempts".
    duplicate = _duplicate_delivery(job, lease_owner)
    if duplicate is not None:
        what, why = duplicate
        if what == DEFER:
            logger.info("worker: job %s: %s; deferring delivery %d", job_id, why, delivery_count)
            await _count_deferred(queue, job_id)
            return DEFER
        logger.info("worker: job %s: %s; dropping delivery %d", job_id, why, delivery_count)
        return None

    # Pre-download cancel skip: a cell whose (audit) run was cancelled is acked +
    # skipped here, BEFORE any source download or convert — so a cancelled run's
    # queued backlog costs ~nothing and can't wedge the worker on a doomed job.
    # (A *deleted* run's rows are gone, so audit_is_cancelled can't catch those —
    # the run cancel/delete endpoints purge those messages from the stream up front.)
    if db_pool is not None:
        try:
            if await db_module.audit_is_cancelled(db_pool, job_id):
                logger.info("worker: job %s cancelled; skipping before download", job_id)
                await queue.update(job_id, status="cancelled", stage="cancelled", progress=1.0, error=None)
                return
        except Exception:
            logger.exception("worker: pre-download cancel check failed for job %s", job_id)

    # Poison-pill guard: if NATS has redelivered this message past
    # the cap, the previous attempts crashed the worker before they
    # could ack. Stop trying — record the error, ack the message,
    # and let the queue drain so legitimate jobs aren't blocked.
    # Deliveries that were only deferred (another delivery was running the job) are not
    # attempts: a multi-hour job is never errored by its own duplicates.
    attempts = delivery_count - int(getattr(job, "deferred_deliveries", 0) or 0)
    if attempts > MAX_DELIVERIES:
        msg = (
            f"{POISON_ERROR_PREFIX} {MAX_DELIVERIES} delivery attempts on this job "
            f"(prior runs likely crashed the worker process)."
        )
        # One decision for both records: the error is written only if the job had not finished
        # meanwhile (compare-and-set), and the audit row follows only when it was.
        if await _update_unless_finished(
            queue,
            job_id,
            status=JOB_STATUS_ERROR,
            stage=POISON_STAGE,
            progress=0.0,
            error=msg,
        ):
            logger.warning("worker: job %s gave up after %d attempts", job_id, delivery_count)
            await _audit_done(db_pool, job_id, "error", msg, started_at)
        else:
            logger.info("worker: job %s finished before delivery %d gave up on it; dropping", job_id, delivery_count)
        return

    # Skip if a previous run already produced the derived blob, from the source
    # as it is now (``_already_made``). This is the cheap safety net for
    # redelivered messages.
    #
    # ``force_rebuild`` (set by the admin audit dispatcher when the
    # operator picks the cache-bypass option) makes us re-run even
    # if the blob exists — otherwise an audit measurement run would
    # see every cell short-circuit at ~5 ms each and the
    # ``duration_ms`` numbers would lie about actual conversion
    # cost. Regular convert jobs leave this False so the
    # redelivery safety-net still works.
    # A handler may opt out (``skip_cached_short_circuit``): equipment_bbox's real
    # output is the inferred bbox merged into the equipment doc (a DB side-effect),
    # NOT the derived preview.glb blob. The preview key isn't revision-stamped, so a
    # cached preview would short-circuit every re-infer and the bbox would never be
    # (re)applied — leaving it stuck at the archetype default.
    handler = resolve(job)
    if await _already_made(handler, storage, scope, job):
        await _finish_cached(queue, db_pool, storage, scope, job, started_at)
        return

    # Claimed for THIS delivery (compare-and-set): a job that finished since it was read is not
    # taken back to running, and the delivery is dropped.
    running = {"status": JOB_STATUS_RUNNING, "stage": "loading", "progress": 0.05}
    if lease_owner is not None:
        running.update(lease_owner=lease_owner, lease_at=time.time())
    if not await _update_unless_finished(queue, job_id, **running):
        logger.info("worker: job %s finished before delivery %d could start it; dropping", job_id, delivery_count)
        return
    # Mark the audit_log row matching this job as ``running`` (best-
    # effort). Without this the admin "current cell" toast can't
    # tell which queued row the worker is actually on, and the
    # display sticks to the same cell for the whole sweep.
    if db_pool is not None:
        try:
            await db_module.mark_audit_running(
                db_pool,
                job_id=job_id,
                worker_image_tag=state._WORKER_IMAGE_TAG,
            )
        except Exception:
            logger.exception("worker: audit running-mark failed for job %s", job_id)
    else:
        # No pool: report it over the API instead, so the Audit tab does not show
        # this job as queued for the whole time it is running.
        await _report_job_status_over_api(job_id, {"status": "running", "worker_image_tag": state._WORKER_IMAGE_TAG})

    ctx = JobContext(
        scope=scope,
        storage=storage,
        queue=queue,
        db_pool=db_pool,
        started_at=started_at,
        model_row=model_row,
        delivery=delivery_count,
    )

    recorded = is_recorded(job.source_key, job.derived_key)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        # Before the source is fetched: a version read later could be newer than the bytes.
        ctx.made_from = await read_versions(storage, scope, job.source_key, job.derived_key) if recorded else None
        try:
            await _run_handler(handler, job, ctx)
            return
        except SourceReplaced as exc:
            logger.info("worker: job %s: %s (attempt %d)", job_id, exc, attempt)
            error = str(exc)
        # Another job may have converted the new version meanwhile.
        if await _already_made(handler, storage, scope, job):
            await _finish_cached(queue, db_pool, storage, scope, job, started_at)
            return
    error = f"{error}, {MAX_ATTEMPTS} times in a row; convert it again once it is no longer being written"
    logger.warning("worker: job %s: %s", job_id, error)
    await queue.update(job_id, status=JOB_STATUS_ERROR, stage="convert", error=error)
    await _audit_done(db_pool, job_id, "error", error, started_at)


async def _already_made(handler, storage: Storage, scope, job) -> bool:
    """Is the job's result stored, and made from the source as it is now? Never for a job told to
    make it again (``force_rebuild``)."""
    if getattr(job, "force_rebuild", False) or handler.skip_cached_short_circuit:
        return False
    # A handler whose derived blob can exist without being finished (the FEA bake
    # ships a preliminary manifest at the derived key while it runs) says itself
    # whether it is cached.
    is_cached = getattr(handler, "is_cached", None)
    if is_cached is not None:
        return await is_cached(storage, scope, job)
    if is_recorded(job.source_key, job.derived_key):
        return await is_usable(storage, scope, job.source_key, job.derived_key)
    return await storage.exists(scope, job.derived_key)  # a hash of its inputs is in the key


async def _finish_cached(
    queue: JobQueue, db_pool: asyncpg.Pool | None, storage: Storage, scope, job, started_at: float
) -> None:
    lines = []
    if is_recorded(job.source_key, job.derived_key):
        lines = (await result_state(storage, scope, job.source_key, job.derived_key)).warnings
    told = {"warnings": lines} if lines else {}
    await queue.update(job.job_id, status=JOB_STATUS_DONE, stage="cached", progress=1.0, error=None, **told)
    await _audit_done(db_pool, job.job_id, "done", None, started_at)


async def _run_handler(handler, job, ctx: JobContext) -> None:
    """Run the job's handler once, over a source fetched for it when it needs one."""
    storage, scope, queue, db_pool = ctx.storage, ctx.scope, ctx.queue, ctx.db_pool
    started_at, job_id = ctx.started_at, job.job_id
    # Synthetic jobs (no source file): the model doc lives in postgres or the job
    # carries its inputs in ``conversion_options`` — run before any source download.
    if not handler.needs_source:
        await handler.run(job, ctx)
        return

    # Stream source to a worker-local tempfile rather than buffering
    # the whole payload in RAM. Big result decks (Sesam SIF can be
    # 950 MB+) blow up the worker pod otherwise; smaller sources still
    # benefit from skipping the bytes/path round-trip.
    #
    # In a directory of its own, removed whole afterwards: readers write beside the source (an Abaqus
    # ODB leaves its export ``.sqlite`` and the proprietary exporter's ``.upgraded.odb`` copy there, GBs each), and
    # deleting only the source left those in /tmp after every bake.
    src_suffix = pathlib.PurePosixPath(job.source_key).suffix or ""
    src_dir = pathlib.Path(tempfile.mkdtemp(prefix=prefix_for(scope, "ada-src-")))
    src_path = src_dir / f"source{src_suffix}"
    try:
        try:
            ctx.fetch = await fetch_source(storage, scope, job, src_path)
        except FileNotFoundError as exc:
            logger.warning("worker: source %s missing for job %s", job.source_key, job_id)
            await queue.update(job_id, status=JOB_STATUS_ERROR, stage="loading", error=str(exc))
            await _audit_done(db_pool, job_id, "error", str(exc), started_at)
            return
        except ShareEnded:
            logger.info("worker: job %s: the file is no longer shared; dropping it", job_id)
            await queue.update(job_id, status="cancelled", stage="cancelled", progress=1.0, error=None)
            return

        # What was fetched is what ``made_from`` names, not a version that came in between.
        await ensure_current(storage, scope, job.source_key, ctx.made_from)
        ctx.settings = await read_conversion_settings(db_pool, job)
        ctx.on_progress = _progress_callback(queue, job_id)
        ctx.src_path = src_path
        await handler.run(job, ctx)
    finally:
        progressive = getattr(ctx.fetch, "progressive", None)
        if progressive is not None:
            # Stops a download the job no longer needs (a failed or cancelled bake);
            # a completed one has already made its cache entry valid.
            try:
                await asyncio.to_thread(progressive.close)
            except Exception:
                logger.exception("worker: closing the progressive download for job %s failed", job_id)
        shutil.rmtree(src_dir, ignore_errors=True)


def _progress_callback(queue: JobQueue, job_id: str) -> Callable[[str, float], Awaitable[None]]:
    # Forward progress from the converter to the KV-backed queue,
    # throttled so a chatty stage doesn't spam writes.
    last_kv_write = 0.0

    async def _on_progress(stage: str, frac: float) -> None:
        nonlocal last_kv_write
        _touch_liveness()  # a long conversion blocks the pull loop; progress keeps liveness fresh
        now = time.monotonic()
        if now - last_kv_write < 0.25 and frac < 1.0:
            return
        last_kv_write = now
        try:
            await write_progress(queue, job_id, stage, frac)
        except Exception:
            logger.debug("queue.update from progress callback failed", exc_info=True)

    return _on_progress
