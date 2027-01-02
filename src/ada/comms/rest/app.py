from __future__ import annotations

import asyncio
import pathlib
import random
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse

from ada.config import logger

from . import auth as auth_module
from . import background_tasks
from . import db as db_module
from . import failures, local_shutdown, server_runs
from .config import Settings, load_settings
from .failure_store import failure_store
from .job_grants import GrantService, KvGrantBindings, MemoryGrantBindings
from .job_transport import build_transport
from .metadata_stores import MetadataStores
from .plugin_registry import load_local_plugins
from .queue import JobQueue
from .routes.admin_audit_perf import router as admin_audit_perf_router
from .routes.admin_audit_runs import router as admin_audit_runs_router
from .routes.admin_audit_schedules import router as admin_audit_schedules_router
from .routes.admin_corpora import router as admin_corpora_router
from .routes.admin_db import retention_loop as db_retention_loop
from .routes.admin_db import router as admin_db_router
from .routes.admin_execution_policy import router as admin_execution_policy_router
from .routes.admin_failures import router as admin_failures_router
from .routes.admin_plugin_jobs import router as admin_plugin_jobs_router
from .routes.admin_projects import router as admin_projects_router
from .routes.admin_provider_grants import router as admin_provider_grants_router
from .routes.admin_settings import router as admin_settings_router
from .routes.admin_storage import router as admin_storage_router
from .routes.admin_storage_compression import router as admin_storage_compression_router
from .routes.admin_users import router as admin_users_router
from .routes.admin_workers import router as admin_workers_router
from .routes.asset_apply_changes import admin_router as admin_asset_apply_changes_router
from .routes.asset_exports import router as asset_exports_router
from .routes.asset_schedules import admin_router as admin_asset_schedules_router
from .routes.asset_schedules import router as asset_schedules_router
from .routes.asset_sweeps import admin_router as admin_asset_sweeps_router
from .routes.assets import router as assets_router
from .routes.attribute_search import router as attribute_search_router
from .routes.audit_local import router as audit_local_router
from .routes.browser_jobs import router as browser_jobs_router
from .routes.clash_check import router as clash_check_router
from .routes.clash_contacts import router as clash_contacts_router
from .routes.components import router as components_router
from .routes.convert import router as convert_router
from .routes.deps import (  # noqa: F401 — _merge_spec re-exported for tests/importers of the old name
    CAPABILITY_REQUIREMENTS_SETTING,
    RestContext,
    _merge_spec,
    publish_capability_requirements,
    refresh_worker_registry,
)
from .routes.element_links import router as element_links_router
from .routes.equipment_types import router as equipment_types_router
from .routes.export_selection import router as export_selection_router
from .routes.fea import router as fea_router
from .routes.fea_objects import router as fea_objects_router
from .routes.fem_jobs import router as fem_jobs_router
from .routes.job_storage import router as job_storage_router
from .routes.local_bridge import public_router as local_bridge_public_router
from .routes.local_bridge import router as local_bridge_router
from .routes.local_jobs import apply_launch_limits
from .routes.local_jobs import router as local_jobs_router
from .routes.model_actions import router as model_actions_router
from .routes.plugin_jobs import router as plugin_jobs_router
from .routes.plugins import router as plugins_router
from .routes.preferences import router as preferences_router
from .routes.procedural_engines import router as procedural_engines_router
from .routes.procedural_models import router as procedural_models_router
from .routes.projects import router as projects_router
from .routes.public_settings import router as public_settings_router
from .routes.rpc import router as rpc_router
from .routes.runtime_config import router as runtime_config_router
from .routes.saved_groups import router as saved_groups_router
from .routes.simulations import router as simulations_router
from .routes.source_nodes import router as source_nodes_router
from .routes.storage import router as storage_router
from .routes.system_templates import router as system_templates_router
from .routes.viewer_control import router as viewer_control_router
from .routes.viewer_control import ws_router as viewer_control_ws_router
from .routes.worker_bootstrap import router as worker_bootstrap_router
from .storage import Storage

#: How long a job -> worker binding is kept. Longer than any job runs; a binding outliving its job
#: holds nothing (a finished job gets no grant), it only keeps the audit trail's answer.
_GRANT_BINDING_TTL_S = 7 * 86400
#: The wait before the second attempt to connect the queue at startup, doubled per failure up to
#: the cap (each wait is then jittered down by up to half).
QUEUE_CONNECT_BACKOFF_START_S = 1.0
QUEUE_CONNECT_BACKOFF_MAX_S = 30.0


class _Mount:
    """Include routers straight into ``app`` under one prefix and one list of dependencies."""

    def __init__(self, app: FastAPI, *, prefix: str, dependencies: list) -> None:
        self._app = app
        self._prefix = prefix
        self._dependencies = dependencies

    def include_router(self, router: APIRouter) -> None:
        self._app.include_router(router, prefix=self._prefix, dependencies=self._dependencies)


class _RequestChoices:
    """Gives each request a user (set later) and choices of its own: what its headers ask of workers, browsers and
    the job's execution.

    Plain ASGI, not ``@app.middleware("http")``: that one sends the end of the answer also when the route
    raises on the way, and a download that was broken off reads as a whole, shorter file."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        from starlette.datastructures import Headers

        from .browser_jobs import (
            requests_browser,
            reset_browser_choice,
            set_browser_choice,
        )
        from .execution_policy import (
            requested_operation,
            reset_requested_operation,
            set_requested_operation,
        )
        from .worker_access import (
            requests_worker,
            reset_explicit_worker_choice,
            set_explicit_worker_choice,
        )

        headers = Headers(scope=scope)
        token = auth_module.set_request_user(None)
        choice = set_explicit_worker_choice(requests_worker(headers))
        browser = set_browser_choice(requests_browser(headers))
        operation = set_requested_operation(requested_operation(headers))
        try:
            await self.app(scope, receive, send)
        finally:
            reset_requested_operation(operation)
            reset_browser_choice(browser)
            reset_explicit_worker_choice(choice)
            auth_module.reset_request_user(token)


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or load_settings()
    storage = Storage.from_settings(settings)
    queue = JobQueue(settings.queue)

    async def _bring_queue_up(app: FastAPI) -> None:
        """Connect the queue (retrying with capped exponential backoff and jitter until it
        works or this task is cancelled at shutdown), then do what needs a live bus: the KV
        mirrors, the job grants responder, the capability requirements and the first worker
        registry snapshot. Sets ``app.state.queue_ready`` when done."""
        delay = QUEUE_CONNECT_BACKOFF_START_S
        attempt = 0
        while True:
            attempt += 1
            try:
                # manage=True: the API owns the JetStream topology
                # (stream + KV bucket) and brings it forward on deploy.
                # Workers connect with manage=False so their credentials
                # need no stream-admin rights.
                await queue.connect(manage=True, name="adapy-viewer-api")
                # One long-lived watcher per bucket instead of a scan per
                # question — routing alone used to scan once per enqueued job.
                await queue.start_mirrors()
                break
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                wait = delay * random.uniform(0.5, 1.0)
                logger.warning(
                    "queue connect failed (%s); attempt %d, retrying in %.1fs, convert endpoints return 503",
                    exc,
                    attempt,
                    wait,
                )
                try:
                    # Drop a half-made connection so the next attempt starts clean.
                    await queue.close()
                except Exception:
                    logger.debug("queue close after a failed connect failed", exc_info=True)
                await asyncio.sleep(wait)
                delay = min(delay * 2, QUEUE_CONNECT_BACKOFF_MAX_S)
        logger.info("queue connected to %s", settings.queue.url)
        if settings.worker_grants.enabled:
            # Job grants for remote workers (job_grants.py): the responder joins a queue group on
            # this connection and the bindings get a bucket of their own. Only with a secret AND
            # a queue -- a remote worker reaches the API's grants through the bus or not at all.
            try:
                kv = await queue.ensure_bucket(settings.worker_grants.kv_bucket, ttl_s=_GRANT_BINDING_TTL_S)
                grant_service.bindings = KvGrantBindings(kv)
                await grant_service.start(queue)
                app.state.job_grants = grant_service
            except Exception:
                logger.exception("job grants: could not start the responder; remote workers get no grants")
        db_pool = getattr(app.state, "db_pool", None)
        # Reconcile the capability requirements from the database into KV. The admin write
        # publishes directly, but best-effort; doing it again here means a restart repairs a
        # publish that failed, rather than leaving workers gating against a document older than
        # the one an admin sees.
        if db_pool is not None:
            try:
                await publish_capability_requirements(
                    queue, await db_module.get_setting(db_pool, CAPABILITY_REQUIREMENTS_SETTING)
                )
            except Exception:
                logger.exception("could not reconcile capability requirements at startup")
        # Prime the worker-registry snapshot (a single ~1s NATS scan), and remember the
        # plugin-access gates the workers advertise (migration 063), so they keep applying
        # while no worker of a gated provider is online.
        try:
            await refresh_worker_registry(queue, _worker_registry)
            await background_tasks.remember_advertised_gates(queue, _worker_registry, db_pool)
        except Exception:
            logger.exception("could not take the first worker registry snapshot")
        app.state.queue_ready.set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Plugin backends, the same two ways the worker finds them:
        # ADA_WORKER_PRELOAD (explicit) and the ``ada.plugins`` entry-point group.
        #
        # The API never needed this while every plugin job went to a worker: it
        # only had to ROUTE by capability, which it reads off worker heartbeats.
        # It needs it now because a viewer with no queue runs those jobs itself
        # (see `local_jobs`), and it can only run a plugin it has imported.
        #
        # Both are per-module isolated HERE, which is the opposite of the worker,
        # and deliberately so. A worker exists BECAUSE of its preload, so a failed
        # import there means the pool would sit on the queue answering nothing —
        # better to die loudly. The API exists to serve the viewer; plugin jobs are
        # one endpoint out of dozens. Letting an ImportError out of the lifespan
        # would take the whole viewer down — a crashloop, no storage browser, no
        # scene, no way to even see the error — because one optional plugin backend
        # could not find one of its dependencies. So: log it with the module name
        # and carry on. The failure then degrades to what it actually is, "that
        # capability is missing", and shows up as a 501 from the plugin-job
        # endpoint rather than as an API that will not start.
        load_local_plugins("api")

        # Job grants for remote workers (job_grants.py): the responder joins a queue group on this
        # connection and the bindings get a bucket of their own. Only with a secret AND a queue --
        # a remote worker reaches the API's grants through the bus or not at all.
        app.state.job_grants = None
        if settings.worker_grants.enabled and not queue.enabled:
            logger.warning("job grants: ADA_VIEWER_WORKER_GRANT_SECRET is set but there is no queue; not answering")
        # Postgres pool — ``None`` when DATABASE_URL is empty. We don't
        # let DB connect failures abort startup: the API can still
        # serve the shared bucket, and a failed pool surfaces as 503s
        # on the multi-tenant endpoints rather than a crash loop.
        try:
            app.state.db_pool = await db_module.init_pool(settings.database_url)
        except Exception:
            logger.exception("db: pool init failed; running shared-only")
            app.state.db_pool = None

        # The server's own failures: written by one task (failures.py), to the database or a file.
        app.state.failure_store = failure_store(app.state.db_pool, storage)
        app.state.failures.plugins = failures.plugin_packages()
        app.state.failure_writer_task = asyncio.create_task(
            app.state.failures.write_loop(app.state.failure_store), name="failure-writer"
        )
        # This run's record, and the watch over the other runs: which server died (server_runs.py).
        app.state.server_run = server_runs.ServerRun(
            server_runs.run_store(app.state.db_pool, storage, app.state.failure_store),
            instance=server_runs.instance_name(settings.port),
            recorder=app.state.failures,
            in_flight=app.state.in_flight,
        )
        app.state.server_run.watch_signals()
        app.state.server_run_task = asyncio.create_task(app.state.server_run.loop(), name="server-run")

        # Connect to NATS in the background, retrying until it is up: a bus that is not there
        # yet when the API starts must not leave it without a queue until the next restart. A
        # missing URL just disables the queue. /readyz answers 503 meanwhile.
        app.state.queue_ready = asyncio.Event()
        app.state.queue_connect_task = None
        if queue.enabled:
            app.state.queue_connect_task = asyncio.create_task(_bring_queue_up(app), name="queue-connect")
        else:
            app.state.queue_ready.set()

        # A queue-less server runs its jobs itself, through one local queue: its limits come from
        # the settings store, over the environment (routes/local_jobs.py).
        if not queue.enabled:
            await apply_launch_limits(storage, app.state.db_pool)

        # Grants are the only scope -> provider-collection control: once, the per-scope collection
        # matrix and the attribute shares become grants (`provider_grant_migration`). A failure is
        # logged and retried on the next start; the API serves meanwhile.
        if app.state.db_pool is not None:
            from .provider_grant_migration import migrate_legacy_access

            try:
                await migrate_legacy_access(app.state.db_pool)
            except Exception:
                logger.exception("provider grants: could not migrate the legacy access rules; retried on next start")

        # Built-in audit scheduler (M4). Skip when the DB pool failed
        # or when the queue is disabled — without either we have no
        # way to fire a sweep, so spinning the loop would just log
        # warnings every 30s. The task is cancelled at shutdown.
        app.state.scheduler_task = None
        if app.state.db_pool is not None and queue.enabled:
            app.state.scheduler_task = asyncio.create_task(
                background_tasks.scheduler_loop(rest_ctx, app.state.db_pool),
                name="audit-scheduler",
            )
        # Plugin-job scheduler. Same conditions as the audit scheduler above and
        # for the same reason: without a pool there are no schedules to read, and
        # without a queue there is nothing to enqueue onto.
        app.state.plugin_scheduler_task = None
        if app.state.db_pool is not None and queue.enabled:
            app.state.plugin_scheduler_task = asyncio.create_task(
                background_tasks.plugin_schedule_loop(rest_ctx, app.state.db_pool),
                name="plugin-job-scheduler",
            )
        # Issue-bot poller (M5). Only needs the DB pool — the bot
        # talks to an HTTP forge, not NATS, so a queue-less deploy
        # can still publish failure issues. Skipped without a pool.
        app.state.issue_bot_task = None
        if app.state.db_pool is not None:
            app.state.issue_bot_task = asyncio.create_task(
                background_tasks.issue_bot_loop(rest_ctx, app.state.db_pool),
                name="audit-issue-bot",
            )
        # Profile hotspot parser (M7). Pulls each new ``.prof`` blob
        # produced by the conversion worker, extracts the top-K
        # functions by cumtime, and lands them in
        # ``profile_function_stats`` so the perf dashboard's
        # hotspots view can GROUP BY across runs without round-
        # tripping through pstats at query time. Idle if profiling
        # is disabled — there'll just be no rows to claim.
        app.state.profile_parser_task = None
        if app.state.db_pool is not None:
            app.state.profile_parser_task = asyncio.create_task(
                background_tasks.profile_parser_loop(storage, app.state.db_pool),
                name="audit-profile-parser",
            )
        # Provider sweeps outlive the API process that drives them: a running sweep whose driver is
        # gone (a restart, a rolling redeploy) is adopted and resumed here -- now, and every half
        # minute -- by exactly one instance (routes/asset_sweeps.py, migration 062).
        app.state.sweep_adoption_task = None
        if app.state.db_pool is not None:
            from .routes.asset_sweeps import sweep_adoption_loop

            app.state.sweep_adoption_task = asyncio.create_task(
                sweep_adoption_loop(rest_ctx, app.state.db_pool),
                name="asset-sweep-adoption",
            )
        # Database retention (Admin -> Database): once a day, prune each area an admin gave a
        # retention. Idle -- one settings read an hour -- until one is set.
        app.state.db_retention_task = None
        if app.state.db_pool is not None:
            app.state.db_retention_task = asyncio.create_task(
                db_retention_loop(app.state.db_pool),
                name="db-retention",
            )
        # Staging retention: once a day, the orphaned staging older than its setting -- a dry run
        # that only records what it would delete unless an admin turned that off. Idle until set.
        app.state.staging_retention_task = None
        if app.state.db_pool is not None:
            from .staging_retention import staging_retention_loop

            app.state.staging_retention_task = asyncio.create_task(
                staging_retention_loop(app.state.db_pool, storage),
                name="staging-retention",
            )
        # The files reporters shared with the admins: their end in time, and what is left in storage
        # (report_share_sweep.py). Also while sharing is switched off.
        app.state.report_share_task = None
        app.state.report_post_task = None
        if app.state.db_pool is not None:
            from .private_tmp import remove_leftovers
            from .report_share_post import loop as report_post_loop
            from .report_share_sweep import loop as report_share_loop

            await asyncio.to_thread(remove_leftovers)

            app.state.report_share_task = asyncio.create_task(
                report_share_loop(rest_ctx, app.state.db_pool),
                name="report-share",
            )
            # The issues of reports whose files did not all arrive in time (report_share_post.py).
            app.state.report_post_task = asyncio.create_task(
                report_post_loop(app.state.db_pool, storage),
                name="report-post",
            )
        # Large uploads that were never ended (waiting_uploads.py).
        app.state.waiting_uploads_task = None
        if storage.supports_presigned_uploads:
            from .waiting_uploads import waiting_uploads_loop

            app.state.waiting_uploads_task = asyncio.create_task(waiting_uploads_loop(storage), name="waiting-uploads")
        # Stale-worker GC. A pod that crashes / scales down can leave its registry entry behind
        # (unregister_worker is best-effort); without pruning these accumulate and pollute the
        # capability matrix. Drop entries unseen for WORKER_PRUNE_AFTER_S (2 days), checked hourly.
        app.state.worker_prune_task = None
        if queue.enabled:
            app.state.worker_prune_task = asyncio.create_task(
                background_tasks.worker_prune_loop(queue),
                name="worker-prune",
            )
        # Worker-registry snapshot refresher. The first snapshot is taken once the queue is up
        # (`_bring_queue_up`), so the very first /config.js is warm; this keeps it fresh in the
        # background -- the config endpoints read the cached snapshot instead of hitting NATS on
        # the request path.
        app.state.worker_registry_task = None
        if queue.enabled:
            app.state.worker_registry_task = asyncio.create_task(
                background_tasks.worker_registry_refresh_loop(queue, _worker_registry, app.state.db_pool),
                name="worker-registry-refresh",
            )
        # Completed-job KV cleanup. Keeps the shared bucket lean (the KV is a
        # transient progress cache; durable history lives in Postgres/S3) so
        # keys() scans stay cheap and never storm NATS again.
        app.state.job_cleanup_task = None
        if queue.enabled:
            app.state.job_cleanup_task = asyncio.create_task(
                background_tasks.job_cleanup_loop(queue),
                name="job-kv-cleanup",
            )
        # Element links of simulation runs still queued or running follow their runs (assoc_links):
        # a run nobody looks at still ends in its links. With or without a database.
        from .assoc_links import sweeper_loop

        app.state.assoc_sweeper_task = asyncio.create_task(
            sweeper_loop(storage, rest_ctx.jobs, app.state.db_pool),
            name="assoc-sweeper",
        )
        # `ada dev connections`: the library's host process and file watcher (dev_connections.py).
        if app.state.dev_connections is not None:
            app.state.dev_connections.start()
        yield
        # Hand the sweeps this instance drives to the next one FIRST, while the pool is up: stop
        # adopting (so this instance does not take back what it hands off), stop the drivers --
        # leaving their provider jobs running -- and mark their runs adoptable at once.
        task = app.state.sweep_adoption_task
        if task is not None and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                logger.debug("background task sweep_adoption_task cancelled")
        if app.state.db_pool is not None:
            from .routes.asset_sweeps import hand_off_sweeps

            try:
                await hand_off_sweeps(app.state.db_pool)
            except Exception:
                logger.exception("asset sweeps: the hand-off at shutdown failed; they are adopted once stale")
        if app.state.dev_connections is not None:
            app.state.dev_connections.stop()
        # Cancel scheduler + issue bot first so a tick in flight
        # doesn't try to use a pool / queue that's about to be torn
        # down.
        for attr in (
            "queue_connect_task",
            "scheduler_task",
            "plugin_scheduler_task",
            "issue_bot_task",
            "profile_parser_task",
            "db_retention_task",
            "staging_retention_task",
            "report_share_task",
            "report_post_task",
            "waiting_uploads_task",
            "worker_prune_task",
            "worker_registry_task",
            "job_cleanup_task",
            "assoc_sweeper_task",
            "failure_writer_task",
            "server_run_task",
        ):
            task = getattr(app.state, attr, None)
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except (asyncio.CancelledError, Exception):
                    # CancelledError is the normal shutdown path; any
                    # other exception we want to see in the logs but
                    # not block the rest of teardown.
                    logger.debug("background task %s cancelled", attr)
        try:
            await asyncio.wait_for(app.state.failures.flush(app.state.failure_store), timeout=5)
        except Exception as exc:  # noqa: BLE001 - the store is away; the server stops anyway
            logger.warning("failures: the last ones could not be written (%s)", type(exc).__name__)
        await app.state.server_run.ended()
        if app.state.job_grants is not None:
            await app.state.job_grants.stop()
        if queue.enabled:
            try:
                await queue.close()
            except Exception:
                logger.exception("queue close failed")
        try:
            await db_module.close_pool(app.state.db_pool)
        except Exception:
            logger.exception("db close failed")
        # Release the OIDC JWKS HTTP client (no-op when auth is disabled).
        try:
            await auth_module.aclose(app)
        except Exception:
            logger.exception("auth close failed")

    app = FastAPI(
        title="ada-py viewer API",
        docs_url="/api/docs",
        openapi_url="/api/openapi.json",
        lifespan=lifespan,
    )
    auth_module.install(app, settings.auth)

    from .storage import InvalidKey

    @app.exception_handler(InvalidKey)
    async def _invalid_key(_request, exc: InvalidKey) -> JSONResponse:
        # A key that could leave its scope on a filesystem store (storage.check_key): the caller's mistake.
        return JSONResponse(status_code=400, content={"detail": str(exc)})

    from .replacing import ReplaceRefused, refusal_response

    app.add_exception_handler(ReplaceRefused, refusal_response)

    app.add_middleware(_RequestChoices)

    # A connection library served live (`ada dev connections`), when ADA_DEV_CONNECTIONS names one.
    # Built here, so a bad ada_connections.toml fails the start with its own message.
    from .dev_connections import DevConnections
    from .dev_connections import configured_path as _dev_connections_path

    _dev_path = _dev_connections_path()
    app.state.dev_connections = DevConnections(_dev_path) if _dev_path else None
    # Runs handed off to a remote Ada Studio (simulation_relay.py), when the settings name one.
    from .simulation_relay import SimulationRelay

    app.state.simulation_relay = (
        SimulationRelay(settings.simulation_remote) if settings.simulation_remote is not None else None
    )
    # Cached worker-registry snapshot, refreshed off the request path by
    # ``background_tasks.worker_registry_refresh_loop``. ``queue.list_workers()`` is an
    # N+1 over NATS KV (list keys, then one round-trip per worker key);
    # the SPA fetches ``/config.js`` (and later ``/api/config``) on its
    # critical startup path, and each of those endpoints derived exts /
    # conversions / utilities by calling ``list_workers()`` 2-3 times.
    # That put 2.5-4s of blocking NATS latency on every page load. The
    # helpers below now read this snapshot synchronously so page load
    # never waits on NATS; the background task keeps it fresh (~3s). The
    # snapshot changes on worker-heartbeat timescales, so a few seconds
    # of staleness is immaterial to the picker / capability matrix.
    # Empty until the first refresh tick (same observable state as a
    # queue-disabled deploy — the SPA falls back to its static set).
    _worker_registry: dict = {"workers": [], "image_tag": None, "ts": 0.0}
    # Per-scope compression-sweep state — see routes/admin_storage.py.
    compression_state: dict = {}
    # Explicit per-app services for extracted routers (routes/*.py) — what
    # they may reach instead of this closure. See routes/__init__.py.
    # How this deployment runs jobs. Decided ONCE, here, so no request has to
    # ask `queue.enabled` and then write its own answer for "and if not?" —
    # see ada.comms.rest.job_transport.
    jobs = build_transport(
        queue,
        storage,
        _worker_registry,
        pool=lambda: getattr(app.state, "db_pool", None),
    )
    rest_ctx = RestContext(
        settings=settings,
        storage=storage,
        queue=queue,
        jobs=jobs,
        worker_registry=_worker_registry,
        compression_state=compression_state,
        stores=MetadataStores(storage, local=jobs.kind == "local", pool_of=lambda: getattr(app.state, "db_pool", None)),
    )
    app.state.rest = rest_ctx
    # Built here, started in the lifespan once the queue is up (it needs the bus for its bindings).
    grant_service = GrantService(
        settings.worker_grants,
        storage,
        queue.get,
        MemoryGrantBindings(),
        pool=lambda: getattr(app.state, "db_pool", None),
    )
    app.state.job_grants = None

    @app.get("/healthz")
    async def healthz() -> Response:
        # Public — load balancers + readiness probes hit this.
        return Response(status_code=200)

    @app.get("/readyz")
    async def readyz() -> Response:
        # Public, like /healthz. Readiness, not liveness: a queue that is configured but not
        # connected (yet) is not something a restart fixes, but the pod cannot serve jobs, so it
        # stays out of the service until the connect succeeds. No queue configured is ready.
        ready = getattr(app.state, "queue_ready", None)
        if queue.enabled and (ready is None or not ready.is_set() or not queue.connected):
            return JSONResponse(status_code=503, content={"ready": False, "reason": "queue not connected"})
        return JSONResponse(status_code=200, content={"ready": True})

    # /api/config is *almost* public (the SPA fetches it before it has
    # a token, to learn whether auth is enabled and what the issuer is)
    # — but it never leaks user data, so we serve it unauthenticated.
    # ``POST /api/local/shutdown`` — only on a launcher's local viewer. See
    # local_shutdown.py for why a deployment can never have it.
    local_shutdown.install(app, settings)

    # /api/config and /config.js (routes/runtime_config.py): public, on the app itself.
    app.include_router(runtime_config_router)
    # /api/viewer/ws (routes/viewer_control.py): a viewer tab's websocket. On the app itself, as a
    # websocket handshake carries no bearer header: a ticket from the authenticated
    # POST /api/viewer/ws-ticket is its credential.
    app.include_router(viewer_control_ws_router)
    # The local bridge's pairing (no user yet) and websocket (a ticket is its credential):
    # routes/local_bridge.py, on the app itself.
    app.include_router(local_bridge_public_router)
    # GET /api/workers/bootstrap (routes/worker_bootstrap.py): public, non-secret settings a remote
    # worker joins with.
    app.include_router(worker_bootstrap_router)
    # /api/jobs/{job_id}/storage/... (routes/job_storage.py): a remote worker's job-scoped storage.
    # On the app itself, NOT under the user-auth router: its only credential is a job grant, and
    # a user's token is refused there as firmly as a grant is refused everywhere else.
    app.include_router(job_storage_router)

    # Every /api/* below this line requires a verified user. The dep is
    # attached to the router so individual routes don't have to repeat
    # `Depends(current_user)`. When auth is disabled the dep returns the
    # synthetic local-dev user, so dev / desktop paths see no behavior
    # change beyond an extra (free) function call per request.
    #
    # Each router is included straight into the app with the prefix and the dependency, rather
    # than through an intermediate APIRouter: FastAPI rebuilds every route at each include_router,
    # so the two-step include built all of them twice. The dependencies compose the same way
    # (include-level deps first, then the router's, then the route's own).
    api = _Mount(app, prefix="/api", dependencies=[Depends(auth_module.current_user)])

    # The FlatBuffer RPC envelope (routes/rpc.py).
    api.include_router(rpc_router)

    api.include_router(projects_router)
    api.include_router(preferences_router)
    api.include_router(local_jobs_router)

    api.include_router(storage_router)

    # In-browser (WASM) conversion audit rows and viewer load/render samples (routes/audit_local.py).
    api.include_router(audit_local_router)
    api.include_router(browser_jobs_router)

    api.include_router(fea_router)

    # Conversion / utility jobs and the shared job-status poll (routes/convert.py).
    api.include_router(convert_router)
    # The connection-component panel (routes/components.py).
    api.include_router(components_router)
    # The `public.*` settings any user may read (routes/public_settings.py).
    api.include_router(public_settings_router)

    # Plugin + catalog listing routes live in routes/plugins.py (the pattern
    # for splitting this closure — see routes/__init__.py). Included HERE, not
    # after the closure, because route order matters: the fixed-segment
    # ``procedural-models/<catalog>`` paths must register before the
    # ``procedural-models/{model_id}`` routes (routes/procedural_models.py)
    # that follow.
    api.include_router(plugins_router)

    api.include_router(procedural_models_router)

    # Plugin job enqueue + generic job status/cancel routes
    # (routes/plugin_jobs.py). No fixed/parameterised path collision with any
    # neighbour, so registration order relative to them doesn't matter.
    api.include_router(plugin_jobs_router)
    api.include_router(model_actions_router)

    # External-source change tracking (routes/source_nodes.py). Same note:
    # ``/scopes/{scope}/source-nodes`` has no fixed/parameterised sibling to
    # collide with.
    api.include_router(source_nodes_router)
    # Change checks a provider declares (`asset_schedules`): run now, list runs, read items.
    api.include_router(asset_schedules_router)
    # Attribute search over the index the publish job ingests (routes/attribute_search.py). Fixed
    # `assets/search...` paths, registered before the asset store's routes all the same.
    api.include_router(attribute_search_router)
    # What a collection offers for a new element to point at (routes/reference_data.py). Fixed
    # `assets/reference...` paths, before the asset store's routes for the same reason.
    from .routes.reference_data import router as reference_data_router

    api.include_router(reference_data_router)
    # Search hits exported as IFC into a chosen folder (routes/asset_exports.py), and per-file
    # provenance (`/scopes/{scope}/files/meta`). Fixed paths, no parameterised sibling to collide with.
    api.include_router(asset_exports_router)
    # What a scope may read of the provider store (routes/provider_grants.py): the member-facing
    # `/scopes/{scope}/provider-grants` and the workers' `/provider-grants/datasets`. Fixed paths.
    from .routes.provider_grants import router as provider_grants_router

    api.include_router(provider_grants_router)
    # Which scope-gated plugins are on for the caller in a scope (routes/plugin_access.py). Fixed path.
    from .routes.plugin_access import router as plugin_access_router

    api.include_router(plugin_access_router)

    # Core asset store (routes/assets.py). Every path is
    # ``/scopes/{scope}/assets/...`` with a fixed first segment after
    # ``assets``, so there is no fixed/parameterised sibling to collide with.
    api.include_router(assets_router)

    # Clashes: joint identification + the hand-off to a generator (routes/clash_check.py,
    # Decision 10 / Phase 6). Every path is ``/scopes/{scope}/clash-check...`` or
    # ``/scopes/{scope}/clash-detail``, neither colliding with any fixed/parameterised sibling.
    api.include_router(clash_check_router)
    # Convex-contact clash runs on the viewer GLB: ``/scopes/{scope}/clash-contacts...``.
    api.include_router(clash_contacts_router)
    # Driving the caller's own open viewer (routes/viewer_control.py): fixed ``/viewer/...`` paths.
    api.include_router(viewer_control_router)
    # The caller's own computer through `ada client start` (routes/local_bridge.py): ``/local-bridge/...``.
    api.include_router(local_bridge_router)
    # The scope's saved groups in brief (routes/saved_groups.py): ``/scopes/{scope}/saved-groups``.
    api.include_router(saved_groups_router)

    # Simulation providers and runs (routes/simulations.py): ``/simulation/providers`` and
    # ``/scopes/{scope}/simulations...``, neither colliding with a fixed/parameterised sibling.
    api.include_router(simulations_router)
    # Per-element associations: links under a node, subjects and batches of runs (routes/element_links.py).
    api.include_router(element_links_router)

    # A selection as a STEP/IFC download (routes/export_selection.py). One fixed path,
    # ``/scopes/{scope}/export-selection``, with no parameterised sibling to collide with.
    api.include_router(export_selection_router)

    # `ada dev connections` (routes/dev_connections.py): fixed `/dev/connections...` paths, mounted
    # only while a library is being served.
    if app.state.dev_connections is not None:
        from .routes.dev_connections import router as dev_connections_router

        api.include_router(dev_connections_router)

    # The partition run feed (routes/partition_feed.py): dev only, mounted only when
    # ADA_PARTITION_FEED_DIR names a folder. Fixed `/dev/partition-feed...` paths.
    from .partition_feed import feed_root

    if feed_root() is not None:
        from .routes.partition_feed import router as partition_feed_router

        api.include_router(partition_feed_router)

    # The connection builder on a deployed studio (routes/connections.py): the specs the live
    # workers' code registers, built on their pools. ``/scopes/{scope}/connections...`` has no
    # parameterised sibling to collide with.
    from .routes.connections import router as connections_router

    api.include_router(connections_router)

    # Per-scope catalogs the cellbuilder places by slug, and the procedural-engine registry
    # (routes/equipment_types.py, routes/system_templates.py, routes/procedural_engines.py).
    api.include_router(equipment_types_router)
    api.include_router(fea_objects_router)
    api.include_router(fem_jobs_router)
    api.include_router(system_templates_router)
    api.include_router(procedural_engines_router)
    # Help > Report an issue (routes/issue_reports.py): one fixed path, ``/issue-reports``.
    from .routes.issue_reports import router as issue_reports_router

    api.include_router(issue_reports_router)
    # The Feedback panel (routes/feedback.py): ``/feedback...``, offered when an admin switched it on.
    from .routes.feedback import router as feedback_router

    api.include_router(feedback_router)
    # The files a reporter shared with the admins (routes/report_shares.py): ``/feedback/{id}/share...``.
    from .routes.report_shares import router as report_shares_router

    api.include_router(report_shares_router)

    # ── /api/admin/* ────────────────────────────────────────────────
    #
    # Every endpoint below is admin-gated via require_admin (composes
    # with current_user). Without DB everything 503s — there's no
    # in-memory fallback for project membership, by design.
    admin = _Mount(app, prefix="/api/admin", dependencies=[Depends(auth_module.require_admin)])

    admin.include_router(admin_settings_router)
    admin.include_router(admin_storage_compression_router)
    admin.include_router(admin_db_router)
    admin.include_router(admin_provider_grants_router)
    # Scope-gated plugins turned on per scope or per user (routes/plugin_access.py, Admin > Plugins).
    from .routes.plugin_access import admin_router as admin_plugin_access_router

    admin.include_router(admin_plugin_access_router)
    # The provider store's robot assets as .adabots bundles (routes/admin_robot_assets.py).
    from .routes.admin_robot_assets import router as admin_robot_assets_router

    admin.include_router(admin_robot_assets_router)
    # Material overrides of the reference data (routes/reference_data.py).
    from .routes.reference_data import admin_router as admin_reference_router

    admin.include_router(admin_reference_router)

    admin.include_router(admin_workers_router)

    admin.include_router(admin_plugin_jobs_router)
    admin.include_router(admin_asset_schedules_router)
    admin.include_router(admin_asset_sweeps_router)
    admin.include_router(admin_asset_apply_changes_router)
    # Two providers' tessellations compared: the gallery and its pictures (routes/geometry_compare.py).
    from .routes.geometry_compare import admin_router as admin_geometry_compare_router

    admin.include_router(admin_geometry_compare_router)

    # Audit runs: registered before the parameterised ``/audit/{audit_id}`` routes
    # (routes/admin_audit_perf.py) so the literal ``runs`` segment is not matched
    # against the int route (a 422 if the parameterised route won the match).
    admin.include_router(admin_audit_runs_router)

    admin.include_router(admin_corpora_router)

    admin.include_router(admin_audit_schedules_router)

    admin.include_router(admin_audit_perf_router)
    # The server's own failures (failures.py), Admin > Issues: ``/failures``.
    admin.include_router(admin_failures_router)

    admin.include_router(admin_projects_router)

    admin.include_router(admin_users_router)
    admin.include_router(admin_execution_policy_router)

    admin.include_router(admin_storage_router)
    # The issue-report log (routes/issue_reports.py, Admin > Reports): ``/issue-reports...``.
    from .routes.issue_reports import admin_router as admin_issue_reports_router

    admin.include_router(admin_issue_reports_router)
    from .routes.feedback import admin_router as admin_feedback_router

    admin.include_router(admin_feedback_router)
    from .routes.report_shares import admin_router as admin_report_shares_router

    admin.include_router(admin_report_shares_router)

    if settings.static_path:
        static_dir = pathlib.Path(settings.static_path)
        if not static_dir.is_dir():
            logger.warning("ADA_VIEWER_STATIC_PATH=%s is not a directory; skipping", static_dir)
        else:
            _wire_spa_fallback(app, static_dir)

    # Around everything but the local viewer's guard: requests that end in an error are recorded.
    failures.install(app)
    # Last, so it is the outermost layer: a local viewer refuses foreign hosts, origins and (with
    # an access token) clients before anything else runs (local_access.py).
    install_local_access(app, settings)
    return app


def install_local_access(app: FastAPI, settings: Settings) -> None:
    """Put the local viewer's guard in front of ``app``, and say so when it has none it needs."""
    from .local_access import LocalAccessMiddleware, is_loopback

    if settings.local_access.enabled:
        app.add_middleware(LocalAccessMiddleware, access=settings.local_access, port=settings.port)
        return
    if not settings.auth.enabled and not is_loopback(settings.host):
        logger.warning(
            "auth is off and the server listens on %s: anyone who can reach port %s is an admin here "
            "and can run jobs on this machine. Bind to 127.0.0.1 (ADA_VIEWER_HOST) unless a proxy in "
            "front authenticates every request.",
            settings.host,
            settings.port,
        )


def _wire_spa_fallback(app: FastAPI, static_dir: pathlib.Path) -> None:
    """Register a catch-all that serves the SPA shell for client-side routes.

    StaticFiles(html=True) only serves index.html for directory roots —
    a deep link like ``/auth/callback`` (which is what OIDC redirects
    to) misses the disk and falls into FastAPI's default 404. We
    instead resolve every non-API request manually:

    1. ``/api/*`` misses → 404 (don't disguise API bugs as SPA pages).
    2. Path matches a file on disk → serve it (assets, favicon, etc.).
    3. A missing static asset (``assets/``, ``wasm/``, a script, style, wasm or
       source map) → 404. Answering it with the SPA shell was how a tab opened
       before a deploy broke: its lazy chunks are gone after the deploy, the
       shell came back as ``text/html``, and the browser refused it as a module
       ("Failed to load module script").
    4. Anything else → return ``index.html`` and let the SPA router
       consume the URL.

    Caching (:func:`_static_cache_control`): ``index.html`` is ``no-cache`` (always revalidated,
    so a deploy is picked up); the content-hashed files under ``assets/`` and the versioned
    wheels under ``wheels/`` are immutable; the rest of ``wheels/`` and ``wasm/`` (fixed names
    whose content changes with a deploy) are ``no-cache``, revalidated by ETag. Scripts, wasm,
    JSON and styles go to a client that accepts it gzip-compressed (:func:`_static_response`).

    Must register *after* every explicit route the API exposes; the
    path-converter pattern matches anything that didn't already match.
    """
    static_root = static_dir.resolve()
    asset_suffixes = {".js", ".mjs", ".css", ".wasm", ".map"}
    gzip_cache = _GzipCache()

    def _index_response() -> FileResponse:
        # Grant the JS Self-Profiling API on the SPA document. This is an
        # inert *permission* — it costs nothing and starts no profiling on
        # its own; the viewer only constructs a Profiler when an admin
        # turns on "Profile calls during load" (Performance options). The
        # policy can't be toggled at runtime (it's fixed for the document
        # at load), but it doesn't need to be: with the toggle off, no
        # profiling happens. Chromium-only; other browsers ignore it.
        # Must be on the HTML *document* response, not the assets.
        return FileResponse(
            static_dir / "index.html",
            headers={"Document-Policy": "js-profiling", "Cache-Control": "no-cache"},
        )

    @app.get("/{full_path:path}", include_in_schema=False)
    async def spa_fallback(full_path: str, request: Request) -> Response:
        # Don't paper over API mistakes by returning the SPA shell.
        if full_path.startswith("api/"):
            raise HTTPException(status_code=404)
        if full_path:
            candidate = (static_dir / full_path).resolve()
            # Reject path traversal — the resolved target must live
            # inside static_dir.
            try:
                candidate.relative_to(static_root)
            except ValueError:
                raise HTTPException(status_code=404)
            if candidate.is_file():
                # A direct hit on index.html is still the document — keep
                # the profiling permission on it too.
                if candidate.name == "index.html":
                    return _index_response()
                return _static_response(request, candidate, _static_cache_control(full_path), gzip_cache)
            if full_path.startswith(("assets/", "wasm/")) or pathlib.PurePosixPath(full_path).suffix in asset_suffixes:
                raise HTTPException(status_code=404)
        return _index_response()


#: A year: what an immutable static file is cached for.
_IMMUTABLE = "public, max-age=31536000, immutable"

#: Static files worth compressing on the way out: text, and wasm (about a third of its size
#: gzipped). Wheels, images and GLBs are compressed already.
_GZIP_SUFFIXES = frozenset({".js", ".mjs", ".css", ".wasm", ".json", ".map", ".svg", ".txt"})

#: Smaller files are sent as they are: the header costs more than it saves.
_GZIP_MIN_BYTES = 1024


def _static_cache_control(full_path: str) -> str | None:
    """The ``Cache-Control`` of a static file, by where it lives.

    * ``assets/``: Vite names these by content hash -- a name never changes meaning: immutable.
    * ``wheels/*.whl``: a wheel's file name carries its version (PEP 427), and a rebuilt wheel
      is named anew in the manifests: immutable. The baked Pyodide packages are wheels too.
    * the rest of ``wheels/`` (the manifests, a staged Pyodide runtime, its lock file) and
      ``wasm/`` (``adacpp_*.js`` / ``.wasm``, fixed names): ``no-cache`` -- kept, and revalidated
      by ETag on every use, so a deploy is picked up and an unchanged file costs a 304.
    * anything else: no header, as before.
    """
    if full_path.startswith("assets/"):
        return _IMMUTABLE
    if full_path.startswith("wheels/"):
        return _IMMUTABLE if full_path.lower().endswith(".whl") else "no-cache"
    if full_path.startswith("wasm/"):
        return "no-cache"
    return None


class _GzipCache:
    """Gzipped static files, kept in memory by (path, mtime, size) up to ``max_bytes`` of
    compressed bytes, least recently used dropped first: a file is compressed once per deploy,
    not once per request."""

    def __init__(self, max_bytes: int = 64 << 20) -> None:
        import collections
        import threading

        self._max = max_bytes
        self._held = 0
        self._items: collections.OrderedDict[tuple, bytes] = collections.OrderedDict()
        self._lock = threading.Lock()

    def get(self, path: pathlib.Path, stat) -> bytes:
        import gzip

        key = (str(path), stat.st_mtime_ns, stat.st_size)
        with self._lock:
            data = self._items.get(key)
            if data is not None:
                self._items.move_to_end(key)
                return data
        data = gzip.compress(path.read_bytes(), compresslevel=6, mtime=0)
        with self._lock:
            if key not in self._items and len(data) <= self._max:
                self._items[key] = data
                self._held += len(data)
                while self._held > self._max:
                    _, old = self._items.popitem(last=False)
                    self._held -= len(old)
        return data


def _accepts_gzip(request: Request) -> bool:
    """Whether ``Accept-Encoding`` admits gzip (named, or ``*``, with a non-zero q)."""
    for part in request.headers.get("accept-encoding", "").lower().split(","):
        coding, _, params = part.strip().partition(";")
        if coding.strip() in ("gzip", "*"):
            q = params.strip()
            if q.startswith("q="):
                try:
                    return float(q[2:]) > 0
                except ValueError:
                    return False
            return True
    return False


def _etag_matches(request: Request, etag: str) -> bool:
    inm = request.headers.get("if-none-match")
    if not inm:
        return False
    tags = [t.strip() for t in inm.split(",")]
    return "*" in tags or etag in [t[2:] if t.startswith("W/") else t for t in tags]


def _static_response(
    request: Request, path: pathlib.Path, cache_control: str | None, gzip_cache: _GzipCache
) -> Response:
    """A static file as :class:`FileResponse` serves it (its ETag and Last-Modified, byte
    ranges), or -- to a client that accepts gzip, for a compressible type and a whole-file
    request -- its gzipped bytes under their own ETag (the file's, suffixed ``-gzip``), with
    ``Vary: Accept-Encoding``. A ``Range`` request always gets the file's own bytes: a range of a
    gzip body is not a range of the file. A matching ``If-None-Match`` is answered 304."""
    import hashlib
    from email.utils import formatdate

    headers: dict[str, str] = {}
    if cache_control:
        headers["Cache-Control"] = cache_control
    suffix = path.suffix.lower()
    compressible = suffix in _GZIP_SUFFIXES
    if compressible:
        headers["Vary"] = "Accept-Encoding"
    stat = path.stat()
    # FileResponse's own ETag (md5 of "mtime-size"); the gzip body's is suffixed: the two
    # encodings are different representations and must not validate each other.
    base = hashlib.md5(f"{stat.st_mtime}-{stat.st_size}".encode(), usedforsecurity=False).hexdigest()
    gzipped = (
        compressible and stat.st_size >= _GZIP_MIN_BYTES and "range" not in request.headers and _accepts_gzip(request)
    )
    etag = f'"{base}-gzip"' if gzipped else f'"{base}"'
    if "range" not in request.headers and _etag_matches(request, etag):
        return Response(status_code=304, headers={**headers, "ETag": etag})
    if not gzipped:
        return FileResponse(path, headers=headers, stat_result=stat)
    import mimetypes

    media_type = "application/wasm" if suffix == ".wasm" else mimetypes.guess_type(path.name)[0]
    headers.update(
        {
            "ETag": etag,
            "Last-Modified": formatdate(stat.st_mtime, usegmt=True),
            "Content-Encoding": "gzip",
        }
    )
    return Response(gzip_cache.get(path, stat), media_type=media_type or "application/octet-stream", headers=headers)


app = create_app()
