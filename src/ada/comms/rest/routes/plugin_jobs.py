"""Plugin job + job-status/cancel routes: ``POST /api/plugins/{plugin_id}/jobs``,
``POST /api/jobs/{job_id}/status``, and the per-user in-flight job list/cancel
(``GET``/``POST /api/scopes/{scope}/my-jobs...``).

:func:`enqueue_plugin_job` is the ONE enqueue path shared with the plugin-job
schedules (``routes/admin_plugin_jobs.py``'s run-now route and the scheduler
tick in ``background_tasks.py``). That is why it lives here as a plain function
taking :class:`~.deps.RestContext` explicitly rather than reading it off a
request.

Extracted from ``create_app``; see ``routes/__init__`` for the pattern.
"""

from __future__ import annotations

import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from .. import failure_capture, local_jobs, pending_uploads
from ..auth import User
from ..job_transport import JobRequest, SubmittedJob
from ..plugin_access import gates_for, read_bindings, require_plugin_access
from ..plugin_registry import locally_registered_spec
from ..queue import capability_token
from ..scope import Scope
from ..scope import can_access as scope_can_access
from .deps import (
    RestContext,
    pending_upload_detail,
    require_pool,
    rest_context,
    scope_from_path,
)
from .plugins import plugin_ids_gated_by_config
from .provider_store import (
    PROVIDER_STORE,
    is_asset_provider_spec,
    job_scope,
    require_admin_for_provider_job,
    wire_of,
)
from .run_access import require_local_job

router = APIRouter()

# A terminal (or in-flight) status a worker/local job may self-report via
# ``POST /jobs/{job_id}/status``. Not ``queued`` — that is the state the
# enqueue itself already wrote; a report can only move it forward.
_REPORTABLE_JOB_STATUSES = ("running", "done", "error", "cancelled")


async def plugin_job_requires_admin(plugin_id: str, pool, advertised: dict | None) -> bool:
    """Whether enqueuing ``plugin_id``'s job requires an admin.

    OR across every source — see ``routes.plugins.PLUGIN_JOB_ADMIN_SETTING``.
    Any one of them restricting is enough, so adding a source can only tighten.
    """
    if bool((advertised or {}).get("requires_admin")):
        return True
    if bool((locally_registered_spec(plugin_id) or {}).get("requires_admin")):
        return True
    gated = await plugin_ids_gated_by_config(pool)
    if gated is None:  # unreadable setting -> gate everything
        return True
    return plugin_id in gated


def provider_spec_of(plugin_id: str, advertised: dict | None) -> dict | None:
    """The spec that makes ``plugin_id`` an asset provider, or None: the advertised one when it
    declares ``asset_provider_id``, else the one THIS process registered (a queue-less viewer runs
    plugin jobs in-process, and no worker advertises them). Either is enough -- like the admin
    gate, a source can only send a job to the store, never away from it."""
    if is_asset_provider_spec(advertised):
        return advertised
    local = locally_registered_spec(plugin_id)
    return local if is_asset_provider_spec(local) else None


async def enqueue_plugin_job(
    ctx: RestContext,
    *,
    plugin_id: str,
    options: dict,
    scope_obj: Scope,
    capability: str | None = None,
    user,
    pool=None,
    request: Request | None = None,
    derived_prefix: str | None = None,
    derived_key: str | None = None,
    plugin_spec: dict | None = None,
) -> str:
    """Enqueue one plugin job and return its job id.

    ONE ENQUEUE PATH, two callers: ``POST /plugins/{id}/jobs`` and the
    plugin-job scheduler's tick. That is not tidiness -- it is the property
    that makes a scheduled firing indistinguishable from a user-initiated one
    to the worker, so capability routing, audit rows, cancellation and the
    cached-blob short circuit cannot drift between them. A second enqueue for
    the scheduler would be a second set of those behaviours to keep in step.

    AUTHORISATION IS THE CALLER'S. This helper does not check scope access or
    the plugin's admin gate: the route does both before calling, and the tick
    runs as the system identity by construction. Putting the checks here would
    read as safer and would in fact be looser, because the tick would then be
    passing a synthetic admin through a gate built for real users.
    """
    # Synthetic source_key over (plugin_id, options hash) so identical
    # requests cache-hit. A SCHEDULE therefore has to vary its options, which
    # is what SCHEDULE_FIRE_TOKEN is for -- see the note on it.
    opts_hash = hashlib.sha256(json.dumps(options, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    source_key = f"_synthetic/plugin_job/{plugin_id}/{opts_hash}"
    if not isinstance(derived_key, str) or not derived_key.strip():
        derived_key = f"_derived/plugin_jobs/{plugin_id}/{opts_hash}.json"

    if plugin_spec is None:
        for _spec in (await ctx.jobs.advertised_specs("plugin_specs")).values():
            if _spec.get("slug") == plugin_id or _spec.get("id") == plugin_id:
                plugin_spec = _spec
                break

    # DEFENCE IN DEPTH. Every caller already asks ``job_scope`` (and reads the
    # summary back from the same scope); forcing it again here means a caller
    # that forgot cannot land provider data in a user's or project's scope --
    # the job runs in the provider store whatever it was handed.
    forced = job_scope(provider_spec_of(plugin_id, plugin_spec), scope_obj)
    if forced != scope_obj:
        # A log line, not an answer on the wire: the storage prefix (never
        # ``wire_of``'s silent fallback to it -- see the note at the response
        # below) is the right thing for a human reading logs to see.
        logger.warning(
            "plugin job %s: asset-provider job asked for scope %s; running it in the provider store",
            plugin_id,
            scope_obj.prefix(),
        )
        scope_obj = forced

    # Route to the pool advertising this plugin's worker_capability. An
    # explicit override wins; otherwise read it off the live spec.
    target_capability = None
    if isinstance(capability, str) and capability.strip():
        target_capability = capability_token(capability)
    elif plugin_spec is not None:
        cap = plugin_spec.get("worker_capability")
        if isinstance(cap, str) and cap.strip():
            if plugin_spec.get("available") is False:
                # The live spec names this plugin's pool, and the advertising
                # worker itself says nothing listens to it (qualification
                # failed, or it registered the plugin without ever declaring
                # the pool in ADA_WORKER_CAPABILITIES -- see
                # ``routes.deps.live_worker_specs``). Enqueuing anyway would
                # publish to a subject nothing consumes: the job would sit at
                # "queued" forever with no error anywhere. Refused here,
                # before anything durable is written, rather than silently
                # queued -- the one case an EXPLICIT ``capability`` (the first
                # branch above) is trusted to bypass, because there the
                # caller named the pool and not this spec.
                token = capability_token(cap)
                reason = plugin_spec.get("unavailable_reason")
                raise HTTPException(
                    status_code=503,
                    detail=(
                        f"no worker serves {token!r}, so plugin job {plugin_id!r} would queue forever"
                        + (f" ({reason})" if reason else "")
                        + f". Start a worker that lists {token!r} in ADA_WORKER_CAPABILITIES."
                    ),
                )
            target_capability = capability_token(cap)
        # SHARDED POOLS: a plugin may advertise `capability_option` naming one
        # of its own options; supplying it routes to `<capability>-<value>`.
        # See the long note on the route for why subject routing rather than
        # NAKing is how non-interchangeable workers are kept apart.
        opt_name = plugin_spec.get("capability_option")
        if target_capability and isinstance(opt_name, str) and opt_name:
            value = options.get(opt_name)
            # `capability_routes` maps a value onto the shard that serves it (a split collection's
            # copy onto its collection's pool, see ``collection_splits``); unmapped, the value is it.
            routes = plugin_spec.get("capability_routes")
            if isinstance(routes, dict) and isinstance(value, str):
                routed = {str(k).lower(): v for k, v in routes.items() if isinstance(v, str)}.get(value.lower())
                value = routed or value
            shard = capability_token(value)
            if shard:
                target_capability = f"{target_capability}-{shard}"

    # ONE CALL, EITHER DEPLOYMENT. Behind a queue this enqueues onto the
    # capability pool; without one the transport runs the plugin HERE, in a
    # thread (see ``ada.comms.rest.local_jobs``), because a single-node viewer
    # otherwise has no way to run a plugin job at all. The plugin cannot tell
    # the difference -- same entrypoint, same storage facade, same cancel
    # event -- and neither can this route.
    async def _audit_queued(submitted: SubmittedJob) -> None:
        # Runs in the window between the job being durable and any worker
        # seeing it: publishing first is what strands a row at "queued" with
        # no message left to recover it. The in-process transport has no such
        # window and writes no row -- see JobTransport.submit.
        await ctx.audit(
            request,
            user,
            scope_obj,
            "plugin_job",
            key=source_key,
            target_format="plugin_job",
            status="queued",
            job_id=submitted.job_id,
            pool=pool,
        )

    submitted = await ctx.jobs.submit(
        JobRequest(
            source_key=source_key,
            target_format="plugin_job",
            scope=scope_obj,
            feature="plugin_jobs",
            plugin_id=plugin_id,
            options=options,
            derived_prefix=derived_prefix,
            derived_key=derived_key,
            conversion_options={
                "plugin_id": plugin_id,
                "options": options,
                "derived_prefix": derived_prefix,
            },
            target_capability=target_capability,
        ),
        before_dispatch=_audit_queued,
    )
    return submitted.job_id


@router.post("/jobs/{job_id}/status")
async def api_job_status_report(
    job_id: str,
    request: Request,
    ctx: RestContext = Depends(rest_context),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Report a job's progress into the audit log. Body: ``{status, ...}``.

    WHY THIS EXISTS. The audit row is written `queued` by the API at enqueue
    and moved by the WORKER -- through a database pool. A worker without
    ``DATABASE_URL`` is a supported deployment and announces itself as one at
    startup, and on such a worker both status hops are no-ops: the row stays
    `queued` for ever while the job runs, finishes and is swept. The queue
    record is accurate throughout, so the conversion toast follows along
    happily and the Audit tab -- the surface an operator actually audits with
    -- shows every job on that pool as permanently pending.

    That is worse than a cosmetic gap. A permanently-`queued` row is
    indistinguishable from a job nothing will ever run, so an operator cannot
    tell a healthy pool from a broken one, and anything that reasons over
    non-terminal rows (the plugin-job concurrent-fire guard, for one) blocks
    on jobs that finished minutes ago.

    Same argument, and the same answer, as ``POST
    /scopes/{scope}/source-nodes``: a worker that can already reach this API
    should not need a second and far more powerful credential to say what it
    just did.

    AUTHORISATION IS THE JOB'S SCOPE, matching ``GET /convert/{job_id}``:
    the queue record names the scope, and a caller who may read that scope's
    jobs may report on them. The write is deliberately narrow -- a status from
    a closed set plus the outcome fields the in-process path already writes --
    so the route cannot be used to edit an audit row into saying something
    else. A terminal row is never moved again, so a late or duplicated report
    cannot rewrite history.
    """
    # THE REQUEST IS VALIDATED BEFORE THE DEPLOYMENT IS CONSULTED. A malformed
    # status is wrong whether or not this deployment has a database, and
    # answering 200 "recorded: false" to it would tell a caller its typo was
    # merely unused rather than invalid.
    try:
        body = await request.json()
    except Exception:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="body must be a JSON object")
    status = (str(body.get("status") or "")).strip().lower()
    if status not in _REPORTABLE_JOB_STATUSES:
        raise HTTPException(
            status_code=400,
            detail=f"status must be one of {', '.join(_REPORTABLE_JOB_STATUSES)}",
        )

    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        # No audit log to write. Not an error: the deployment has no database,
        # which is exactly the case where nobody is reading audit rows either.
        return JSONResponse({"job_id": job_id, "recorded": False, "reason": "no database configured"})

    ctx.jobs.require("job_status_report")
    snapshot = await ctx.jobs.status(job_id)
    if snapshot is None:
        # The queue entry is swept ~15 minutes after a job goes terminal, so a
        # report that arrives after that cannot be authorised against a scope
        # any more. 404 rather than a guess.
        raise HTTPException(status_code=404, detail=f"job {job_id} not found")
    if not await scope_can_access(user, snapshot.scope, pool):
        raise HTTPException(status_code=403, detail="forbidden")

    def _int(name: str) -> int | None:
        value = body.get(name)
        if value is None:
            return None
        try:
            return int(value)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail=f"{name} must be an integer") from None

    def _text(name: str, limit: int) -> str | None:
        value = body.get(name)
        if value is None:
            return None
        # Truncated rather than refused: a traceback is the most useful thing
        # in a failure report and the least predictable in length, and losing
        # the whole report because the tail was long would be the wrong trade.
        return str(value)[:limit]

    if status == "running":
        await db_module.mark_audit_running(
            pool,
            job_id=job_id,
            worker_image_tag=_text("worker_image_tag", 200),
        )
        return JSONResponse({"job_id": job_id, "recorded": True, "status": status})

    # A worker without a database reports here instead of patching the row itself, so its
    # failures are captured here too -- the same hook as the worker's own path.
    failure_key = await failure_capture.capture_if_failed(ctx.storage, pool, db_module, job_id, status)
    await db_module.update_audit_by_job(
        pool,
        job_id=job_id,
        status=status,
        error=_text("error", 4000),
        traceback=_text("traceback", 20000),
        duration_ms=_int("duration_ms"),
        cpu_user_ms=_int("cpu_user_ms"),
        cpu_sys_ms=_int("cpu_sys_ms"),
        peak_rss_kb=_int("peak_rss_kb"),
        read_bytes=_int("read_bytes"),
        write_bytes=_int("write_bytes"),
        worker_image_tag=_text("worker_image_tag", 200),
        failure_key=failure_key,
    )
    return JSONResponse({"job_id": job_id, "recorded": True, "status": status})


@router.post("/scopes/{scope}/my-jobs/{job_id}/cancel")
async def api_scope_cancel_my_job(
    request: Request,
    job_id: str,
    ctx: RestContext = Depends(rest_context),
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Mark a queued/running conversion as cancelled.

    Who may cancel depends on which branch answers, and the two
    differ deliberately. A QUEUED job is owner-checked: the SQL
    filters on ``audit_log.user_sub``, so only the caller who
    started it can stop it. An IN-PROCESS job is scope-checked
    instead — ``LocalJob`` records no owner, and the path only runs
    when no queue is configured, which is the single-node shape
    where ``current_user`` is the one synthetic ``local-dev``
    principal and the two checks coincide. Note that a ``shared``
    scope grants every authenticated user, so on a no-queue server
    that DOES have auth enabled this is a weaker guarantee than the
    queued branch gives.

    Side effects:
      * audit_log row flipped to ``status='cancelled'`` (only if
        it was still queued or running — terminal rows are left
        alone);
      * the KV bucket entry is updated best-effort so any active
        poll loop sees the new status on its next tick.

    An IN-PROCESS plugin job is cancelled for real: its entry in the
    local registry carries a ``cancel_event``, the job entrypoint is
    already handed that event, and setting it is what lets a
    cooperative plugin stop between units of work. These jobs exist
    whether or not a queue or a database does, so they are handled
    before the pool is required — otherwise the one deployment where
    cancelling CAN work (a local server, no NATS, no DB) is the one
    where the endpoint 500s.

    For a QUEUED job the worker process still is not notified, so a
    bake that was actively mid-run continues to completion. The
    resulting derived blob lands on storage as orphaned data. For the
    toast UX this is enough — the user sees the row disappear and is
    unblocked.
    """
    local = ctx.jobs.inprocess(job_id)
    if local is not None:
        # Same access check the read route makes on the same job:
        # stopping someone else's work must not be easier than looking
        # at it.
        if not await scope_can_access(user, local.scope, getattr(request.app.state, "db_pool", None)):
            raise HTTPException(status_code=403, detail="forbidden")
        job = local_jobs.registry.get(job_id)
        if job is not None:
            await require_local_job(ctx, request, user, local.scope, job)
        return JSONResponse({"job_id": job_id, "cancelled": await ctx.jobs.cancel(job_id)})
    pool = require_pool(request)
    cancelled = await db_module.cancel_audit_by_job(
        pool,
        job_id=job_id,
        user_sub=user.sub,
    )
    if not cancelled:
        return JSONResponse(
            {"job_id": job_id, "cancelled": False, "reason": "not owned, missing, or already terminal"},
            status_code=404,
        )
    # Best-effort: nudge the transport so /api/convert/{job_id} polls
    # immediately reflect the new status. Worker writes will subsequently
    # overwrite this back to 'running' on its next progress tick — that's
    # expected; the audit_log row is the source of truth for the user-visible
    # state, and the transport's cancel swallows its own failures.
    await ctx.jobs.cancel(job_id)
    return JSONResponse({"job_id": job_id, "cancelled": True})


#: Most one extend request may add to a job's time limit.
MAX_EXTEND_STEP_S = 6 * 3600


@router.post("/scopes/{scope}/my-jobs/{job_id}/extend")
async def api_scope_extend_my_job(
    request: Request,
    job_id: str,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Extend a queued or running job's time limit by ``{"seconds": n}``.

    For a job seen nearing its limit with most of its work done: the worker hands the extension
    to the plugin (``job_limits``), and a run waiting on the job (a sweep) waits as much longer.
    A plugin that bounds no step of its own is unaffected. The job's owner may extend it; an
    admin may extend anyone's -- a sweep's jobs belong to whoever started the sweep, or to no one
    for a scheduled one. Answers ``{"job_id", "extra_seconds"}``: the job's total extension."""
    try:
        body = await request.json()
        seconds = int((body or {}).get("seconds"))
    except Exception:  # noqa: BLE001 - any malformed body is the same 400
        raise HTTPException(status_code=400, detail='the body must be {"seconds": <positive integer>}') from None
    if not 0 < seconds <= MAX_EXTEND_STEP_S:
        raise HTTPException(status_code=400, detail=f"seconds must be between 1 and {MAX_EXTEND_STEP_S}")
    pool = require_pool(request)
    total = await db_module.extend_audit_by_job(
        pool,
        job_id=job_id,
        seconds=seconds,
        user_sub=None if getattr(user, "is_admin", False) else user.sub,
    )
    if total is None:
        return JSONResponse(
            {"job_id": job_id, "extended": False, "reason": "not owned, missing, or already terminal"},
            status_code=404,
        )
    return JSONResponse({"job_id": job_id, "extended": True, "extra_seconds": total})


@router.get("/scopes/{scope}/my-jobs")
async def api_scope_my_jobs(
    request: Request,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    limit: int = 200,
) -> JSONResponse:
    """Conversions the calling user kicked off in this scope that
    are still in flight (``queued`` or ``running``).

    Frontend hits this on app load to repopulate the
    bottom-right ConversionProgress toast for jobs that survived
    a page reload. Scoped to (current user, current scope) so a
    user can't see anyone else's jobs and so cross-scope jobs
    don't clutter the toast when the active scope is unrelated.

    ``error`` rows are intentionally excluded — they're terminal
    and the toast's error-row UX expects manual dismissal, not a
    silent restore. Errors that happened while the user was away
    can be discovered via the (admin) audit log or a future
    per-user history view.
    """
    pool = require_pool(request)
    rows = await db_module.list_audit(
        pool,
        user_sub=user.sub,
        scope_kind=scope_obj.kind,
        scope_id=scope_obj.id,
        statuses=["queued", "running"],
        # Cap at 500 (same as the underlying list_audit clamp)
        # so a typo'd limit can't pin the DB. 200 default is
        # plenty of headroom over the typical interactive
        # /convert flow (handfuls of jobs); audit-dispatched
        # cells are filtered out below so the upper bound is
        # almost never hit in practice.
        limit=min(max(int(limit), 1), 500),
        # Audit-dispatched cells are tagged with the admin's
        # user_sub but they belong to a batch sweep, not an
        # interactive /convert click. Filtering them out here
        # keeps the bottom-right toast a reflection of "things
        # I just clicked Convert on" — the Audit Runs admin tab
        # is the right surface for batch progress.
        exclude_audit_dispatched=True,
    )
    return JSONResponse({"jobs": rows})


def plugin_owned_key(plugin_id: str, value, field: str, *, prefix: bool = False) -> str | None:
    """A ``derived_key`` / ``derived_prefix`` sent with a plugin job, or None when none was sent.

    Accepted only inside the plugin's own namespace -- ``_derived/plugin_jobs/<plugin_id>/`` (the
    default key's home) or ``_derived/<plugin_id>/`` -- and only as a plain relative key: no
    ``\\``, no empty, ``.`` or ``..`` segment (a prefix may end in ``/``). Anything else is a 400
    naming the namespace, so a plugin that picks its own cache key keeps working and one outside
    it is refused rather than quietly replaced.
    """
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if not isinstance(value, str):
        raise HTTPException(status_code=400, detail=f"{field} must be a string")
    roots = [f"_derived/plugin_jobs/{plugin_id}/"]
    if plugin_id != "plugin_jobs":
        roots.append(f"_derived/{plugin_id}/")
    segments = value.split("/")
    if prefix and segments[-1] == "":
        segments = segments[:-1]
    under = value if not prefix or value.endswith("/") else f"{value}/"
    if (
        "\\" not in value
        and segments
        and all(s not in ("", ".", "..") for s in segments)
        and any(under.startswith(r) for r in roots)
    ):
        return value
    raise HTTPException(status_code=400, detail=f"{field} must be a key under {' or '.join(roots)}")


@router.post("/plugins/{plugin_id}/jobs")
async def api_plugin_job(
    plugin_id: str,
    request: Request,
    ctx: RestContext = Depends(rest_context),
    scope: str = "shared",
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """Enqueue an on-demand backend job for a plugin — generic; core names no
    plugin.

    Body: ``{"options": dict, "derived_key": str | None, "derived_prefix":
    str | None, "capability": str | None}``. ``options`` is passed opaquely to
    the plugin's ``job_entrypoint``; the returned summary lands as JSON at
    ``derived_key`` and the plugin writes its sidecar bundle under its reserved
    prefix (``derived_prefix``). Both, when sent, must lie in the plugin's own
    namespace (``plugin_owned_key``). Poll via ``GET /api/convert/{job_id}``.

    AN ASSET PROVIDER'S JOB (its spec declares ``asset_provider_id``) is an
    admin operation and runs in the provider store, whatever ``?scope=`` says:
    provider data is kept current by admins and read by members through the
    grants on their scope, so where a job is started from never changes where
    its data lands. A member gets 403 even when the plugin itself does not set
    ``requires_admin``. The response's ``scope`` names the scope the job ran
    in -- the one ``derived_key`` (and the staging it reports) is read from.
    """
    body = await request.json()
    options = body.get("options") or {}
    if not isinstance(options, dict):
        raise HTTPException(status_code=400, detail="options must be a dict")
    # Where the job writes is the plugin's own namespace, whatever the body names.
    requested_key = plugin_owned_key(plugin_id, body.get("derived_key"), "derived_key")
    requested_prefix = plugin_owned_key(plugin_id, body.get("derived_prefix"), "derived_prefix", prefix=True)

    # Read the advertised spec ONCE, before the scope: it decides where the
    # job runs, whether this request needs an admin and which pool it routes to.
    plugin_spec: dict | None = None
    for _spec in (await ctx.jobs.advertised_specs("plugin_specs")).values():
        if _spec.get("slug") == plugin_id or _spec.get("id") == plugin_id:
            plugin_spec = _spec
            break

    provider_spec = provider_spec_of(plugin_id, plugin_spec)
    if provider_spec is not None:
        # Checked before anything about the named scope, so a member learns the
        # rule rather than a scope error, and the store is never "opened" by a
        # scope a member happens to hold.
        require_admin_for_provider_job(user, provider_spec)
        scope_obj = PROVIDER_STORE
    else:
        # With the question about simulation runs' files: the options are the plugin's own, and any
        # of them may name one.
        scope_obj = await scope_from_path(scope, request, user)

    # This route is generic ("core names no plugin"), so there is no single
    # field in ``options`` that reliably names the source file — one plugin
    # might call it ``sin_key``, another might not take a source at all.
    # Scan every string value instead of guessing a field name: any one of
    # them that names a key with an upload still in flight is the same
    # hazard /convert and /fea/manifest gate on, whatever the plugin calls
    # it in its own options shape.
    for opt_value in options.values():
        if not isinstance(opt_value, str) or not opt_value:
            continue
        pending = pending_uploads.get(scope_obj, opt_value)
        if pending is not None:
            raise HTTPException(status_code=409, detail=pending_upload_detail(opt_value, pending))

    # Scope access is not the same question as who may RUN this. A plugin
    # job can drive a licensed workstation for minutes; some are for admins
    # even among users who can read the scope it writes into.
    if await plugin_job_requires_admin(plugin_id, getattr(request.app.state, "db_pool", None), plugin_spec):
        if not getattr(user, "is_admin", False):
            raise HTTPException(
                status_code=403,
                detail=f"plugin job {plugin_id!r} is restricted to administrators",
            )

    # A job of a scope-gated plugin runs only where an admin turned that plugin on, for the scope the
    # job runs in or for this user -- admins included (403 ``plugin_access_off``). The gate is what
    # the advertised spec, this process's own spec or the deployment's bindings say, OR-ed.
    pool = getattr(request.app.state, "db_pool", None)
    if pool is not None:
        bindings = await read_bindings(pool)
        gates = gates_for(plugin_spec, plugin_id, "plugin_jobs", bindings) | gates_for(
            locally_registered_spec(plugin_id), plugin_id, "plugin_jobs", bindings
        )
        await require_plugin_access(pool, user, scope_obj, gates)

    # A plugin that records who ran it (``stamp_user``, routes.model_actions) gets the submitter in
    # its options -- before the hash, so one user's cached summary is never another's.
    from .model_actions import stamp_submitter

    options = stamp_submitter(options, plugin_spec or locally_registered_spec(plugin_id), user)

    # Everything from here is shared with the plugin-job scheduler -- see
    # enqueue_plugin_job. The checks above (scope access, the admin gate) are
    # this route's alone, which is why they are not in the helper.
    opts_hash = hashlib.sha256(json.dumps(options, sort_keys=True).encode("utf-8")).hexdigest()[:16]
    derived_key = requested_key or f"_derived/plugin_jobs/{plugin_id}/{opts_hash}.json"
    job_id = await enqueue_plugin_job(
        ctx,
        plugin_id=plugin_id,
        options=options,
        scope_obj=scope_obj,
        capability=body.get("capability"),
        user=user,
        request=request,
        derived_prefix=requested_prefix,
        derived_key=derived_key,
        plugin_spec=plugin_spec,
    )
    # The scope the job ran in -- the one its ``derived_key`` (and any staging it
    # reports) is read from. Usually the one asked for; an asset-provider job
    # instead runs in the provider store (forced above), whatever ``?scope=``
    # said. Answered as a WIRE string the caller can use back: ``wire_of``
    # works for every kind except the caller's OWN personal scope, which
    # ``Scope.wire()`` deliberately refuses to produce (see its docstring) --
    # so a personal-scope answer is the ``?scope=`` string the caller already
    # sent ("user:me"), never ``wire_of``'s silent fallback to ``prefix()``
    # (a STORAGE key like "users/<sub>", not a scope the API accepts back:
    # a plugin that reads it straight into its next request's ``?scope=`` gets
    # a 404, not its own data).
    answer_scope = scope if scope_obj.kind == "user" else wire_of(scope_obj)
    return JSONResponse({"job_id": job_id, "derived_key": derived_key, "scope": answer_scope})
