"""The worker process: boot, register, subscribe to the capability pools and pull jobs until
stopped. ``run()`` is the ``python -m ada.comms.rest.worker`` entrypoint.
"""

from __future__ import annotations

import asyncio
import os
import signal
import time
import uuid
from typing import Awaitable, Callable

import asyncpg

from ada.config import logger

from .. import db as db_module
from ..config import load_settings
from ..plugin_registry import (
    discover_local_plugins,
    locally_preferred_pools,
    locally_requested_capabilities,
)
from ..private_tmp import remove_leftovers
from ..queue import JOB_STATUS_ERROR, JobQueue
from ..storage import Storage
from . import state
from .advertise import _capture_worker_packages
from .audit import _audit_done
from .memory import _trim_parent_memory
from .overviews import log_unmade, overview_maker, start_due_overview
from .pools import (
    BUS_HEARTBEAT_FAILURE_LIMIT,
    BUS_HEARTBEAT_SECONDS,
    FETCH_BATCH,
    FETCH_TIMEOUT,
    IN_PROGRESS_REFRESH_SECONDS,
    LEASE_FRESH_SECONDS,
    MAX_DELIVERIES,
    PENDING_PROBE_RETRY_SECONDS,
    _advance_pool_cursor,
    _bool_env,
    _capabilities_to_add,
    _fetch_plan,
    _JobSlots,
    _max_concurrent_jobs,
    _PendingProbe,
    _per_fetch_timeout,
    _pool_capabilities,
    _preferred_indices,
    _worker_id,
    ack_wait_seconds,
    summarise_names,
)
from .process import DEFER, _process_one, _should_skip_cancelled
from .registration import build_registration
from .routing import misroute_reason
from .source_nodes import _rest_source_nodes_config
from .state import _touch_liveness


def defer_delay_seconds(capability: str) -> float:
    """How long a deferred delivery stays away (its NAK delay): the pool's lease window, and never
    less than the time a dead runner's job lease takes to go stale -- so when it comes back,
    either the job finished (dropped), its runner still beats (deferred again), or the runner is
    gone and this delivery runs it."""
    lease_window = ack_wait_seconds(capability) or float(JobQueue._ACK_WAIT_SECONDS)
    return max(float(LEASE_FRESH_SECONDS), lease_window)


async def _settle_message(msg, outcome, capability: str, job_id: str) -> None:
    """Settle one delivery with JetStream: ACK it (the message is done with), or -- for a delivery
    deferred because another delivery is running its job -- NAK it with a delay, so it is never
    lost while that run might still die without finishing."""
    if outcome == DEFER:
        delay = defer_delay_seconds(capability)
        try:
            await msg.nak(delay=delay)
            logger.info("worker: job %s: delivery deferred, back in %.0fs", job_id, delay)
            return
        except Exception:  # noqa: BLE001 - un-acked, it comes back after ack_wait anyway
            logger.warning("worker: could not defer a delivery of job %s; it returns after ack_wait", job_id)
            return
    await msg.ack()


def _warm_convert_imports() -> None:
    """Pre-import the heavy CAD C-extensions in the worker PARENT so every
    ``os.fork()``ed conversion child (see subprocess_convert) inherits them
    copy-on-write instead of re-importing per job.

    Without this, an IFC child faults in ifcopenshell(.geom) and a SAT child
    faults in OCC.Core — hundreds of MB of ``.so`` pages — on EVERY job; on a
    cold/pressured page cache that measured ~20-40s of near-zero-CPU I/O-wait
    per conversion (STEP's native adacpp reader was unaffected). Pre-importing
    keeps the pages referenced by the long-lived parent and out of every child's
    hot path. Per-module guard: a slim/scoped pool lacking a backend just skips it.

    NOTE: the durable fix is routing IFC/SAT conversions through adacpp + the
    native C++ IFC reader/writer so these deps aren't loaded at all (native STEP
    already is). Until every target format is wired natively, IFC->{stl,obj,xml}
    and SAT still go through ada.from_ifc / ada.from_acis; this removes their
    per-fork re-import tax in the meantime.
    """
    import importlib

    for mod, why in (
        ("ada.cadit.ifc.store", "ifcopenshell + ifcopenshell.geom"),
        ("ada.visit.tessellate", "OCC.Core tessellation + backends"),
    ):
        t0 = time.perf_counter()
        try:
            importlib.import_module(mod)
        except Exception as exc:  # scoped/slim pool without this backend — skip
            logger.info("worker: warm-import skipped %s (%s): %s", mod, why, exc)
            continue
        logger.info("worker: warm-imported %s (%s) in %.2fs", mod, why, time.perf_counter() - t0)


async def _heartbeat_until_stopped(
    *,
    publish: Callable[[], Awaitable[bool]],
    stop: asyncio.Event,
    bus_lost: asyncio.Event,
    interval: float = BUS_HEARTBEAT_SECONDS,
    failure_limit: int = BUS_HEARTBEAT_FAILURE_LIMIT,
) -> None:
    """Re-publish the registration on ``interval``, and watch the bus while doing it.

    Two jobs, because one round-trip answers both. The registration keeps the
    worker visible to the admin view; whether it *arrives* is the only routine
    evidence an idle worker has that the bus is still there. An idle pull fetch
    times out whether the queue is quiet or the connection is dead, so it can
    never be that evidence.

    Returns when ``stop`` is set — either by the caller (a shutdown signal) or
    by this loop after ``failure_limit`` consecutive failures, in which case it
    sets ``bus_lost`` first. The caller is what decides the exit code; see
    BUS_HEARTBEAT_FAILURE_LIMIT for why there is one to decide.

    Consecutive is the point. The counter resets on every success, so a worker
    that heartbeats fine for hours with the occasional blip never trips it; only
    a run of failures with no success between them does.
    """
    failures = 0
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            if await publish():
                failures = 0
                continue
            failures += 1
            if failures < failure_limit:
                continue
            logger.error(
                "worker: %d consecutive heartbeats failed (~%.0fs); the bus is unreachable "
                "and this worker is not serving the pools it advertises. Exiting so it is "
                "restarted rather than left silently idle.",
                failures,
                failures * interval,
            )
            bus_lost.set()
            stop.set()
            return
        else:
            return  # stop set — exit cleanly


async def _run() -> None:
    # Make the worker's own lifecycle logs visible. The "ada" logger otherwise
    # inherits root's WARNING level, which silently drops every worker: INFO
    # line (booting / connected / registered / subscribing / ready) — leaving a
    # healthy idle worker indistinguishable from a hung one in `kubectl logs`.
    # This is the worker process only; the viewer configures its own logging.
    # ADA_WORKER_LOG_LEVEL overrides (e.g. WARNING to quiet a chatty pool).
    from ada.config import configure_logger

    configure_logger()  # attach the stdout StreamHandler (no-op if already attached)
    logger.setLevel(os.environ.get("ADA_WORKER_LOG_LEVEL", "INFO").upper())

    settings = load_settings(role="worker")
    if settings.queue.url is None:
        raise SystemExit("ADA_VIEWER_NATS_URL not set; nothing for the worker to do")
    if settings.storage_kind == "grants" and not settings.queue.inbox_prefix:
        # A worker without storage keys asks for job grants, and the reply must land on an inbox
        # only its key may read (QueueConfig.inbox_prefix); its nats.conf entry allows this one.
        import dataclasses

        settings = dataclasses.replace(
            settings,
            queue=dataclasses.replace(settings.queue, inbox_prefix=f"_INBOX_{settings.grant_storage.worker_name}"),
        )

    # The capabilities are said in full ONCE, here, and summarised: one pool per
    # collection makes this list long, and the registered/subscribing lines below
    # only give counts. Everything in full is at DEBUG.
    requested = [c.strip() for c in os.environ.get("ADA_WORKER_CAPABILITIES", "base").split(",") if c.strip()]
    logger.info("worker: booting, capabilities %s", summarise_names(requested))
    logger.debug("worker: requested capabilities %s", requested)
    if settings.storage_kind == "grants":
        from ..remote_worker import GrantModeStorage

        storage = GrantModeStorage(settings.grant_storage)
        logger.info(
            "worker: no storage keys; job storage by grant from %s as worker %s (inbox %s)",
            settings.grant_storage.api_url,
            settings.grant_storage.worker_name,
            settings.queue.inbox_prefix,
        )
    else:
        storage = Storage.from_settings(settings)
    state._WORKER_STORAGE = storage
    remove_leftovers()
    queue = JobQueue(settings.queue)
    logger.info("worker: connecting to NATS subject=%s", settings.queue.subject)
    # A worker only ever *uses* the JetStream topology; the API creates
    # it. Not administering it is what lets a worker be issued a
    # credential with no stream-admin rights — the whole point of
    # deploy/worker-trust.md. If the API has not started yet, connect()
    # waits for the KV bucket rather than racing to create it.
    #
    # ADA_WORKER_MANAGE_STREAM=true restores the old self-provisioning
    # behaviour for the one setup that needs it: a worker running against
    # a bare NATS with no API in the picture at all.
    manage = _bool_env("ADA_WORKER_MANAGE_STREAM", default=False)
    await queue.connect(manage=manage, name=f"adapy-worker-{_worker_id()}")
    logger.info("worker: connected to NATS (manage_stream=%s)", manage)

    # Optional importer hook: capability workers built FROM the base
    # image often need to populate the connection-spec registry (or
    # any other adapy import-side-effect registry) with project-
    # specific entries that adapy core doesn't know about. ADA_WORKER_PRELOAD
    # is a comma-separated list of dotted module paths to importlib.import
    # before the worker subscribes to the queue. Errors abort startup
    # — preload failure on a worker that exists *because* of those
    # imports should be loud, not silently degrade to "queued forever".
    preload_env = os.environ.get("ADA_WORKER_PRELOAD", "").strip()
    if preload_env:
        import importlib as _importlib

        for mod_name in (m.strip() for m in preload_env.split(",") if m.strip()):
            logger.info("worker: preloading %s", mod_name)
            _importlib.import_module(mod_name)

    # Entry-point plugin discovery (the ``ada.plugins`` group) — the in-core
    # complement to ADA_WORKER_PRELOAD. Each plugin's register() runs its
    # import-side-effect ``register_plugin_backend`` so the heartbeat below
    # advertises it. Isolated per-plugin (a broken plugin is logged + skipped),
    # unlike the deliberately-fatal preload above.
    discover_local_plugins("worker")

    # Self-identify so the viewer's /api/config + /api/admin/workers
    # can surface this worker. Two artefacts:
    #
    #   - ``worker_image_tag`` meta slot — single-value, last-writer-wins;
    #     /api/config reads it to show "running image: sha-XXXXXXX" in
    #     the viewer header. Pre-dates the per-worker registry.
    #   - ``__meta_worker__<id>`` per-worker entry — one row per running
    #     pod, refreshed on a heartbeat below; /api/admin/workers reads
    #     the whole set.
    #
    # Best-effort: a KV write failure shouldn't keep the worker from
    # accepting jobs.

    reg = await build_registration(queue)
    worker_id = reg.worker_id
    capabilities = reg.capabilities
    ext_allow_set = reg.ext_allow_set
    source_ext_set = reg.source_ext_set
    _publish_registration = reg.publish

    await _publish_registration()
    logger.info("worker: registered id=%s (%d capabilities)", worker_id, len(capabilities))
    logger.debug("worker: registered capabilities %s", capabilities)

    # DB pool. Audit-log updates (queued -> done/error) degrade gracefully
    # without it, but procedural_build / relocations / engine builds REQUIRE it
    # (they load the model row) — so a one-shot connect failure at startup must
    # not silently disable them. A rollout restarts many pods at once and can
    # trip a transient CoreDNS hiccup ("Name or service not known" on the DB
    # host); retry with backoff so that heals itself instead of stranding the
    # pod without a pool until someone restarts it by hand. Migrations are the
    # API's job — the worker builds a plain pool and trusts the schema is applied.
    db_pool: asyncpg.Pool | None = None
    if settings.database_url:
        for attempt in range(1, 7):
            try:
                db_pool = await asyncpg.create_pool(
                    dsn=settings.database_url,
                    min_size=1,
                    max_size=4,
                    max_inactive_connection_lifetime=600.0,
                )
                logger.info("worker: db pool ready (attempt %d)", attempt)
                break
            except Exception:
                logger.warning("worker: db connect attempt %d/6 failed; retrying", attempt)
                await asyncio.sleep(min(2**attempt, 15))
        if db_pool is None:
            logger.error(
                "worker: db connect failed after retries; audit updates + procedural/engine "
                "builds will fail on this pod until it can reach the DB"
            )
        # Capture this worker image's package manifest once at startup so convert
        # audit rows (stamped with worker_image_tag) can link to the exact
        # toolchain that produced their output.
        elif state._WORKER_IMAGE_TAG:
            try:
                await db_module.upsert_worker_packages(
                    db_pool,
                    worker_image_tag=state._WORKER_IMAGE_TAG,
                    packages=_capture_worker_packages(),
                )
            except Exception:
                logger.exception("worker: package manifest capture failed")
    else:
        # No DATABASE_URL at all. This is a SUPPORTED way to run a worker -- the
        # pool belongs to the API service, and everything that genuinely needs
        # one refuses itself with a clear message -- but two consequences are
        # invisible unless stated here, because both look like faults later:
        #
        #   * the audit row the API wrote when the job was enqueued is never
        #     patched with its outcome, so the run appears to stop at "queued"
        #     forever rather than showing as done;
        #   * no package manifest is recorded, so the admin UI has none to show
        #     for this worker, ever.
        #
        # Neither is an error and neither can be retried into working, so this
        # is the one place that can say so.
        logger.info("worker: no DATABASE_URL — no audit-log outcomes or package manifest (expected without a pool)")
        # Source-node change tracking is the third consequence, and unlike the
        # other two it has an alternative -- so say which way this worker is
        # configured. Silence here is what made a pool-less worker look like it
        # was tracking changes when it was discarding them.
        _sn_cfg = _rest_source_nodes_config()
        if _sn_cfg is not None:
            logger.info(
                "worker: source-node changes will be recorded through the API at %s "
                "(ADA_VIEWER_API_URL + ADA_VIEWER_TOKEN)",
                _sn_cfg[0],
            )
        else:
            logger.info(
                "worker: source-node changes NOT recorded — set ADA_VIEWER_API_URL + ADA_VIEWER_TOKEN "
                "to record via the API"
            )

    # Subscribe to every capability this worker advertises, one durable
    # pull-subscriber each. NATS does the routing, so a worker only ever sees
    # jobs tagged for a pool it actually serves.
    #
    # A consumer per pool -- rather than one consumer over a wildcard subject --
    # is deliberate: see JobQueue.pull_subscribe, which documents why the
    # shared-consumer design was abandoned (workers NAK'd other pools' messages,
    # which burned the per-message delivery budget and surfaced as spurious
    # "exceeded N delivery attempts" failures on valid jobs).
    #
    # Order is preserved but no longer meaningful. Previously only
    # capabilities[0] was subscribed, so an image advertising several pools
    # silently served just the first while the rest looked idle rather than
    # broken. Serving them all is what lets one image cover several pools
    # instead of needing a separate deployment per capability.
    #
    # An EMPTY set here means qualification withheld everything (the env default
    # was normalised above). `_pool_capabilities` falls back to `["base"]` for an
    # unset env var, and letting that fallback apply to a verdict would make the
    # worker subscribe to the very pool it just declared itself unfit for --
    # advertising nothing while quietly still pulling base jobs. That is exactly
    # the disagreement between advertisement and subscription this design exists
    # to prevent, so the fallback is bypassed rather than reached.
    if capabilities:
        pool_capabilities = _pool_capabilities(capabilities)
    else:
        pool_capabilities = []
        logger.error(
            "worker: every capability was withheld; subscribing to nothing. "
            "The registry row records why, per capability. Fix the environment "
            "or the requirements and restart."
        )
    logger.info("worker: subscribing to %d capability pools", len(pool_capabilities))
    logger.debug("worker: capability pools %s", pool_capabilities)

    async def _subscribe(cap: str):
        """The pool's consumer, with its own lease window when ``ADA_WORKER_ACK_WAIT_S`` sets one."""
        ack_wait = ack_wait_seconds(cap)
        if ack_wait is None:
            return await queue.pull_subscribe(cap)
        logger.info("worker: pool %s leases its jobs for %.0fs (ADA_WORKER_ACK_WAIT_S)", cap, ack_wait)
        return await queue.pull_subscribe(cap, ack_wait_s=ack_wait)

    subs = [(cap, await _subscribe(cap)) for cap in pool_capabilities]

    # Poll the pools round-robin, one fetch at a time, rather than fetching them
    # all concurrently. The ack keep-alive further down refreshes only the
    # message currently being processed, so holding a second leased message
    # would let its ack_wait lapse while the first job runs, and JetStream would
    # redeliver a job that is not actually stuck. One leased message at a time.
    # (With ADA_WORKER_MAX_CONCURRENT_JOBS above 1, each job in flight runs its own
    # keep-alive, so the worker leases one message per free slot -- see _JobSlots.)
    #
    # The per-fetch timeout is divided across the pools so a full cycle still
    # takes about FETCH_TIMEOUT: pickup latency stays what it was for a
    # single-pool worker instead of growing with the number of capabilities.
    #
    # That reasoning covers an IDLE worker and used to stop there, with "the
    # cost is more idle round-trips, which are cheap". It is not the whole
    # story for a BUSY one: with a single pool saturated, the cursor walked
    # every other (empty) pool between consecutive jobs, so the cost was paid
    # per job rather than per idle cycle — ~2.1s each on a six-capability
    # worker, which cost 20 minutes of a 907-cell sweep. POOL_STREAK_LIMIT is
    # the answer: stay on a pool that is producing, up to a bound that keeps
    # the others from starving.
    #
    # And the per-fetch division stops working with many pools: it is floored at
    # 0.5 s, so 74 pools are a 37 s cycle, which is the pickup latency of an idle
    # worker. So when the stream can say which pools hold messages, an idle round
    # asks it once (`JobQueue.pending_pools`, no lease taken) and fetches only
    # from those, then waits IDLE_WAIT_SECONDS on one pool before asking again
    # (see `_fetch_plan`). Still one fetch at a time and one leased message.
    # Without the permission to ask, the round-robin below is what runs.
    per_fetch_timeout = _per_fetch_timeout(len(subs))

    # Capabilities a plugin asked for after boot (`ada.plugins.request_worker_capabilities`),
    # already looked at -- whether they were subscribed, withheld or disabled -- so each is decided
    # once rather than re-evaluated and re-logged on every poll round.
    considered: set[str] = set()

    async def _serve_requested() -> None:
        """Subscribe to any capability a plugin requested since the last round.

        Between fetches, on this loop, so `subs` is only ever changed where it is read. Advertised
        in the same breath -- a pool served and not advertised routes nothing to it, the
        opposite failure of the one this exists for.
        """
        nonlocal per_fetch_timeout
        fresh = [c for c in locally_requested_capabilities() if c not in considered]
        if not fresh:
            return
        considered.update(fresh)
        to_add = _capabilities_to_add(fresh, [cap for cap, _ in subs])
        kept = reg.add_capabilities(to_add)
        added: list[str] = []
        for cap in _pool_capabilities(kept) if kept else []:
            if any(cap == existing for existing, _ in subs):
                continue
            try:
                subs.append((cap, await _subscribe(cap)))
                added.append(cap)
            except Exception:
                logger.exception("worker: could not subscribe to requested pool %s", cap)
        if added:
            per_fetch_timeout = _per_fetch_timeout(len(subs))
            # Summarised like the boot line: a plugin that discovers its pools adds them in one
            # go, and the full list of ninety names was one unreadable line per worker.
            logger.info("worker: now also serving capability pools %s (requested by a plugin)", summarise_names(added))
            logger.debug("worker: added capability pools %s", added)
            await _publish_registration()

    # Warm the heavy CAD imports in this (parent) process before the per-job fork
    # loop below, so forked children inherit them copy-on-write instead of paying
    # a cold re-import per conversion. Base pool only — capability pools
    # run foreign images with their own deps. Run in a thread so
    # a slow cold import (OCC/ifcopenshell off a cold page cache) doesn't stall the
    # event loop's NATS keepalive while the worker is still starting up.
    if "base" in {c.lower() for c in capabilities}:
        await asyncio.get_running_loop().run_in_executor(None, _warm_convert_imports)

    stop = asyncio.Event()
    # Publish module-level so long in-handler poll loops (chained procedural_detail
    # waiting on the structural build) can wake early on shutdown.
    state._WORKER_STOP = stop

    def _signal_handler() -> None:
        logger.info("worker: shutdown signal received")
        stop.set()

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            # Windows: skip graceful signal wiring.
            pass

    # Set when the heartbeat has failed BUS_HEARTBEAT_FAILURE_LIMIT times running.
    # Distinguishes "we were asked to stop" from "we lost the bus and stopped
    # ourselves", which have to exit with different codes: a supervisor should
    # restart the second and not the first.
    bus_lost = asyncio.Event()

    heartbeat_task = asyncio.create_task(
        _heartbeat_until_stopped(publish=_publish_registration, stop=stop, bus_lost=bus_lost)
    )

    # The previous threadpool ran convert() in-process; that's been
    # replaced by a per-job forked subprocess (see subprocess_convert).
    # Keep the parameter on _process_one for now (callers may still
    # pass it) but no longer create one here.
    logger.info("worker: ready, polling %s", settings.queue.subject)
    _touch_liveness()  # seed the heartbeat before the first fetch so the probe has a fresh mtime
    rr = 0  # round-robin cursor over `subs`
    streak = 0  # consecutive productive fetches on the current pool
    yielded: int | None = None  # the pool that just used up its streak: tried last next round
    # When to ask the stream which pools hold messages (see JobQueue.pending_pools): every round
    # while it answers, and once per PENDING_PROBE_RETRY_SECONDS after it did not.
    probe = _PendingProbe()

    async def _handle(msg, cap: str, via: str) -> None:
        """One leased message, processed to its end and acked: the loop runs as many of these at once
        as it has slots (``_JobSlots``), each with its own lease keep-alive."""
        job_id = msg.data.decode("utf-8")
        # NATS message metadata carries the delivery counter.
        # We only get here if the previous attempt didn't ack
        # (typically: the worker died mid-conversion). Pass
        # the counter into _process_one so it can refuse to
        # retry past MAX_DELIVERIES.
        try:
            delivery_count = int(msg.metadata.num_delivered)
        except Exception:
            delivery_count = 1

        # Misrouted-message safety net. Routing is now done at
        # the NATS subject layer (each pool subscribes to its
        # own capability-suffixed subject), so a message
        # arriving here should always be one this pool can
        # handle. If it isn't — bug in routing or a job
        # enqueued before the upgrade — fail it immediately
        # rather than NAK-looping. NAK would burn through the
        # delivery budget and surface as the misleading
        # "worker exceeded N delivery attempts" error; the
        # explicit failure points at the real problem.
        peeked = await queue.get(job_id)
        if peeked is not None:
            misroute_msg = misroute_reason(
                peeked.target_format,
                peeked.source_key,
                cap=cap,
                source_ext_set=source_ext_set,
                ext_allow_set=ext_allow_set,
                conversion_options=peeked.conversion_options,
            )
            if misroute_msg is not None:
                logger.warning(
                    "worker: %s — job %s",
                    misroute_msg,
                    job_id,
                )
                try:
                    await queue.update(
                        job_id,
                        status=JOB_STATUS_ERROR,
                        stage="misrouted",
                        progress=0.0,
                        error=misroute_msg,
                    )
                    await _audit_done(
                        db_pool,
                        job_id,
                        "error",
                        misroute_msg,
                        time.monotonic(),
                    )
                except Exception:
                    logger.exception(
                        "worker: failed to mark misrouted job %s as error",
                        job_id,
                    )
                await msg.ack()
                return

        # Already cancelled before anyone started it? Ack and drop.
        #
        # Every other cancel check in this file is MID-RUN -- the
        # convert watchdog's `_cancel_check`, the plugin job's 2-second
        # poller. Both assume the job is running, which means a job
        # cancelled while queued was still picked up, started, and only
        # stopped a couple of seconds later. Harmless for a cancel
        # clicked during a normal queue wait; not harmless for a job
        # cancelled precisely BECAUSE nothing was ever going to serve
        # it (see the admin cancel route), where the worker that
        # eventually appears is the one that should not touch it.
        #
        # Best-effort: no pool means no audit row to consult, and a
        # failed query must not stop a worker from doing its job.
        if await _should_skip_cancelled(db_pool, job_id, queue):
            logger.info("worker: job %s was cancelled before it started — dropping", job_id)
            await msg.ack()
            return

        logger.info(
            "worker: picked up job %s from %s%s (delivery %d/%d)",
            job_id,
            cap,
            via,
            delivery_count,
            MAX_DELIVERIES,
        )
        if delivery_count > 1:
            # A lease that lapsed: the runner died, or missed its refreshes (a dropped connection,
            # a stalled loop) while it may still be running. `_process_one` tells the two apart.
            logger.info(
                "worker: job %s is a redelivery (delivery %d): an earlier delivery's lease lapsed",
                job_id,
                delivery_count,
            )
        # This delivery's claim on the job record (`Job.lease_owner`), refreshed beside the lease.
        lease_owner = f"{_worker_id()}#{uuid.uuid4().hex[:8]}"

        # Hold the JetStream lease while the job runs: refresh the ack
        # deadline periodically so a long but healthy job is never
        # redelivered, while a worker that dies mid-job (OOM-killed pod,
        # crash) stops refreshing and the message is redelivered within
        # ~one short ack_wait — not the previous fixed 30 min window.
        # The job record's lease is refreshed with it, so a redelivery
        # that arrives anyway can see the job is still being run.
        ka_stop = asyncio.Event()

        async def _keep_alive(m=msg, jid=job_id) -> None:
            # A failed refresh is a WARNING, not a debug line: enough of them in a row and the queue
            # redelivers a job that is still running, which surfaced as "exceeded N delivery
            # attempts" on exports that had in fact finished -- with nothing in the log saying the
            # lease had been lost. Counted, so a long outage says how long it has lasted.
            misses = 0
            while not ka_stop.is_set():
                try:
                    await asyncio.wait_for(ka_stop.wait(), timeout=IN_PROGRESS_REFRESH_SECONDS)
                except asyncio.TimeoutError:
                    try:
                        await m.in_progress()
                        if misses:
                            logger.warning(
                                "worker: lease of job %s refreshed again after %d failed refresh(es)", jid, misses
                            )
                        misses = 0
                    except Exception as exc:  # noqa: BLE001 - the job runs on; the log says the lease is at risk
                        misses += 1
                        logger.warning(
                            "worker: lease refresh (in_progress) failed for job %s (%d in a row, ~%ds without "
                            "a refresh): %s. Past the pool's ack_wait the queue redelivers it.",
                            jid,
                            misses,
                            misses * IN_PROGRESS_REFRESH_SECONDS,
                            exc,
                        )
                    refresh = getattr(queue, "refresh_lease", None)
                    if refresh is not None:
                        try:
                            await refresh(jid, lease_owner)
                        except Exception as exc:  # noqa: BLE001
                            logger.warning("worker: job record lease refresh failed for %s: %s", jid, exc)
                else:
                    return

        ka_task = asyncio.create_task(_keep_alive())
        job_started_at = time.monotonic()
        outcome = None
        try:
            outcome = await _process_one(
                job_id,
                queue,
                storage,
                None,
                db_pool,
                delivery_count=delivery_count,
                lease_owner=lease_owner,
            )
        except Exception as exc:  # noqa: BLE001 - one job must never kill the consumer
            # Anything _process_one didn't handle itself (e.g. a transient
            # S3 body timeout while streaming the source) used to escape
            # here and CRASH THE WORKER PROCESS: the message was acked in
            # the finally, so the job sat "running" forever in the UI,
            # and every queued job showed "waiting for worker" until the
            # pod restarted. Fail the JOB instead and keep consuming.
            logger.exception("worker: job %s failed outside the handled paths", job_id)
            try:
                await queue.update(job_id, status=JOB_STATUS_ERROR, stage="worker", error=str(exc))
            except Exception:  # noqa: BLE001
                logger.warning("worker: could not record job error for %s", job_id)
            await _audit_done(db_pool, job_id, "error", str(exc), job_started_at)
        finally:
            ka_stop.set()
            try:
                await ka_task
            except Exception:
                pass
            await _settle_message(msg, outcome, cap, job_id)
            # Release the freed-but-retained arena memory this job left in the parent, so it
            # doesn't accumulate across the run and inflate the next conversion's fork baseline.
            _trim_parent_memory()

    # Jobs in flight: one at a time unless ADA_WORKER_MAX_CONCURRENT_JOBS says more (see pools).
    slots = _JobSlots(_max_concurrent_jobs())
    overviews = overview_maker(storage)
    if slots.limit > 1:
        logger.info("worker: up to %d jobs in flight at once (ADA_WORKER_MAX_CONCURRENT_JOBS)", slots.limit)

    try:
        while not stop.is_set():
            _touch_liveness()  # each pull round — a stalled fetch lets this go stale -> livenessProbe restart
            await _serve_requested()
            if not subs:
                # Qualification withheld everything. Stay up and keep
                # heartbeating rather than exiting: the registry row is the only
                # place that says WHY, and a worker that exits is indistinguishable
                # from one that was never started — which is the confusion this
                # whole design is meant to remove. Idle at the same cadence a
                # fetch would have taken, so the liveness file stays fresh.
                await asyncio.sleep(FETCH_TIMEOUT)
                continue
            # A message is leased only for a free slot: never one this worker is not working on.
            if not await slots.wait_for_free(stop, FETCH_TIMEOUT):
                continue
            if start_due_overview(overviews, slots, idle=False):
                continue
            pending = None
            if streak == 0 and probe.due():
                pending = await queue.pending_pools()
                change = probe.record(pending)
                if change == "lost":
                    logger.info(
                        "worker: cannot ask the stream which pools hold jobs; polling the %d pools in turn "
                        "and asking again every %.0f s",
                        len(subs),
                        PENDING_PROBE_RETRY_SECONDS,
                    )
                elif change == "restored":
                    logger.info("worker: the stream answers again; no longer polling the pools in turn")
            pools = [c for c, _ in subs]
            preferred = _preferred_indices(pools, locally_preferred_pools())
            plan = _fetch_plan(
                pools,
                rr,
                streak,
                pending,
                per_fetch_timeout=per_fetch_timeout,
                yielded=yielded,
                preferred=preferred,
            )
            # One fetch at a time, first message wins: never more messages leased than slots free.
            msgs, idx = [], rr % len(subs)
            for idx, timeout in plan:
                try:
                    msgs = await subs[idx][1].fetch(batch=FETCH_BATCH, timeout=timeout)
                except asyncio.TimeoutError:
                    msgs = []
                if msgs or stop.is_set():
                    break
            if msgs and idx != rr % len(subs):
                rr, streak = idx, 0  # a probe found work elsewhere: the streak starts there
            rr, streak = _advance_pool_cursor(rr, streak, bool(msgs))
            yielded = idx if msgs and streak == 0 else None
            if not msgs:
                # No job waits: the turn of an overview that a publish put off.
                start_due_overview(overviews, slots, idle=True)
                continue
            cap = subs[idx][0]
            via = " (preferred)" if idx in preferred else ""
            for msg in msgs:
                slots.start(_handle(msg, cap, via), name=msg.data.decode("utf-8", "replace"))
    finally:
        # A stopped worker finishes the jobs it holds, as it always finished the one.
        await slots.drain()
        log_unmade(overviews)
        heartbeat_task.cancel()
        try:
            await heartbeat_task
        except (asyncio.CancelledError, Exception):
            pass
        try:
            await queue.unregister_worker(worker_id)
        except Exception:
            logger.exception("worker: unregister failed (non-fatal)")
        await queue.close()
        if db_pool is not None:
            try:
                await db_pool.close()
            except Exception:
                logger.exception("worker: db pool close failed")
        logger.info("worker: stopped")

    if bus_lost.is_set():
        # Non-zero so a supervisor restarts us. Deliberately raised out here,
        # after the cleanup above: unregistering and closing are best-effort and
        # each already tolerate a dead connection, and skipping them would leave
        # a stale registry row behind on the one exit path that most needs the
        # row gone.
        raise SystemExit("worker: exiting after losing the connection to the bus")


def run() -> None:
    asyncio.run(_run())
