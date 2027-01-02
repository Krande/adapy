"""Dependencies shared by the extracted route groups (see ``routes/__init__``):
the per-app service context, the scope-path resolvers, and the live-worker
catalog reader. Everything here is module-level so a router can ``Depends`` on
it at import time; what a helper used to capture from the ``create_app``
closure (the queue) is an explicit parameter instead.
"""

from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import pathlib
import time
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from .. import failure_capture, pending_uploads
from ..auth import User
from ..config import Settings
from ..converter import is_supported_source, merge_option_into
from ..job_transport import JobTransport, local_advertisement
from ..metadata_stores import MetadataStores
from ..qualification import CAPABILITY_REQUIREMENTS_KEY
from ..queue import JobQueue, capability_token
from ..scope import Scope
from ..scope import can_access as scope_can_access
from ..storage import Storage


@dataclass(frozen=True)
class RestContext:
    """The per-app services ``create_app`` builds once and stores on
    ``app.state.rest``; extracted routers read them through
    :func:`rest_context` instead of the closure."""

    settings: Settings
    storage: Storage
    queue: JobQueue
    #: How this deployment runs jobs — over the queue, or in-process. Built
    #: once from ``queue.enabled`` (:func:`..job_transport.build_transport`)
    #: so no route has to ask which shape it is in; see
    #: :mod:`ada.comms.rest.job_transport` for the contract and for which
    #: features a queue-less deployment does not have.
    jobs: JobTransport
    worker_registry: dict
    #: In-process cache of the storage-compression sweep state, keyed by
    #: scope label — see routes/admin_storage.py. The durable copy lives in
    #: NATS KV (queue.set/get_compress_sweep_state); this dict just saves a
    #: BackgroundTask from re-reading KV between its own mutations.
    compression_state: dict
    #: Where the procedural models, catalogs, preferences and local job limits are kept
    #: (postgres or storage files), decided once with ``jobs``: :mod:`..metadata_stores`.
    stores: MetadataStores

    async def audit(
        self,
        request: Request | None,
        user: User,
        scope: Scope,
        action: str,
        *,
        key: str | None = None,
        target_format: str | None = None,
        status: str | None = None,
        error: str | None = None,
        duration_ms: int | None = None,
        job_id: str | None = None,
        audit_run_id: str | None = None,
        pool=None,
    ) -> None:
        """:func:`audit_event` against this app's storage (the closure's old ``_audit``)."""
        await audit_event(
            self.storage,
            request,
            user,
            scope,
            action,
            key=key,
            target_format=target_format,
            status=status,
            error=error,
            duration_ms=duration_ms,
            job_id=job_id,
            audit_run_id=audit_run_id,
            pool=pool,
        )


def rest_context(request: Request) -> RestContext:
    """FastAPI dependency: the app's :class:`RestContext`."""
    return request.app.state.rest


#: The app_settings row that mirrors into the NATS KV key of the same
#: name (``CAPABILITY_REQUIREMENTS_KEY``) via ``publish_capability_requirements``
#: — Postgres is the admin-editable source, KV is what a worker without a
#: database connection actually reads.
CAPABILITY_REQUIREMENTS_SETTING = "capability_requirements"

# Hard cap on the regular API-buffered upload path. Above this we make
# the client request a presigned URL and PUT directly at the object
# store, so the API process never sees the bytes. 200 MB is high enough
# for typical IFC/Genie XML/STEP work and low enough that buffering it
# in Python doesn't blow the worker's RAM budget.
DIRECT_UPLOAD_THRESHOLD_BYTES: int = 200 * 1024 * 1024

#: How long a presigned upload URL is valid, and — via pending_uploads — how
#: long an unfinished upload blocks a job against its key before the entry is
#: reaped. One literal rather than two so the two can't drift apart: a mint
#: that outlives the block on it would let a job dispatch against a key the
#: browser is still (validly) PUTting to.
UPLOAD_URL_TTL_SECONDS = 3600

# Text-heavy CAD/FEM formats compress 5–10× with gzip; binary mesh
# formats already pack their geometry tightly so we skip them. The
# storage layer transparently decompresses on read; the download
# endpoint forwards Content-Encoding: gzip so browsers handle it on
# the user's machine. ada.from_<format> in the worker sees the original
# bytes via Storage.get_bytes.
GZIP_UPLOAD_EXTS: frozenset[str] = frozenset(
    {".ifc", ".step", ".stp", ".xml", ".inp", ".fem", ".sat", ".acis", ".sif"}
    # .sin is already binary (Norsam direct-access) so gzip rarely
    # helps and the slim API container's allowlist gates uploads
    # separately via FEA_ARTEFACT_SOURCE_EXTS — see converter.py.
)


def content_encoding_for(key: str) -> str | None:
    return "gzip" if pathlib.PurePosixPath(key).suffix.lower() in GZIP_UPLOAD_EXTS else None


async def parse_move_body(request: Request) -> tuple[list[str], str]:
    """Validate the ``{"keys": [...], "folder": "..."}`` move payload."""
    body = await request.json()
    raw_keys = body.get("keys")
    folder_raw = body.get("folder")

    if not isinstance(raw_keys, list) or not raw_keys:
        raise HTTPException(status_code=400, detail="keys must be a non-empty list")
    if any(not isinstance(k, str) or not k.strip() for k in raw_keys):
        raise HTTPException(status_code=400, detail="every key must be a non-empty string")
    if not isinstance(folder_raw, str) or not folder_raw.strip():
        raise HTTPException(status_code=400, detail="folder required")
    folder = folder_raw.strip().strip("/")
    if not folder:
        raise HTTPException(status_code=400, detail="folder required")
    return raw_keys, folder


async def parse_rename_body(request: Request) -> tuple[str, str]:
    """Validate the ``{"old_key": str, "new_key": str}`` rename payload."""
    body = await request.json()
    old_raw = body.get("old_key")
    new_raw = body.get("new_key")

    if not isinstance(old_raw, str) or not old_raw.strip():
        raise HTTPException(status_code=400, detail="old_key required")
    if not isinstance(new_raw, str) or not new_raw.strip():
        raise HTTPException(status_code=400, detail="new_key required")
    old_key = old_raw.strip().lstrip("/")
    new_key = new_raw.strip().lstrip("/")
    if not old_key or not new_key:
        raise HTTPException(status_code=400, detail="old_key and new_key required")
    if new_key.endswith("/"):
        raise HTTPException(status_code=400, detail="new_key must not end with /")
    if new_key == old_key:
        raise HTTPException(status_code=400, detail="new_key matches old_key")
    return old_key, new_key


async def audit_event(
    storage: Storage,
    request: Request | None,
    user: User,
    scope: Scope,
    action: str,
    *,
    key: str | None = None,
    target_format: str | None = None,
    status: str | None = None,
    error: str | None = None,
    duration_ms: int | None = None,
    job_id: str | None = None,
    audit_run_id: str | None = None,
    pool=None,
) -> None:
    """Best-effort audit row insert. No-ops without DB; never raises.

    Audit failures must not break user requests — a missing log line
    is preferable to a 500 on a successful upload.

    ``audit_run_id`` links the row to an admin-triggered audit
    sweep so the dispatcher can show per-cell pass/fail in the
    admin panel. NULL on every user-driven action.

    ``request`` is the FastAPI request when called from a route
    handler; the dispatcher / scheduler tick / issue-bot pass
    ``None`` instead and provide ``pool`` directly, since they
    run outside a request lifecycle. Either path is acceptable —
    we pick whichever pool source is available.
    """
    if pool is None and request is not None:
        pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        return
    # A report's shared copies have their own record (``report_share_opens``) and appear in no log or
    # statistic besides it; the issue bot, which reads this table, never sees their failures.
    if scope.kind == "report":
        return
    # A failed row is only reproducible while its source still exists, and a
    # user-scope source can be deleted at any time — so preserve it now, not
    # when someone eventually opens the row. Content-addressed and
    # deduplicated, so a systematic failure copies each distinct input once;
    # returns None (and never raises) when disabled or ineligible.
    failure_key = None
    if failure_capture.is_failure(status):
        failure_key = await failure_capture.capture(storage, pool, db_module, scope=scope, key=key, action=action)
    try:
        await db_module.insert_audit(
            pool,
            user_sub=user.sub,
            scope_kind=scope.kind,
            scope_id=scope.id,
            action=action,
            key=key,
            target_format=target_format,
            status=status,
            error=error,
            duration_ms=duration_ms,
            job_id=job_id,
            audit_run_id=audit_run_id,
            failure_key=failure_key,
        )
    except Exception:
        logger.exception("audit insert failed (action=%s)", action)


#: How often the watcher below looks at a local job it is waiting on.
LOCAL_AUDIT_POLL_S = 1.0

#: The watchers in flight, held so the loop does not drop them.
_LOCAL_AUDIT_TASKS: set[asyncio.Task] = set()


def audit_local_job_outcome(
    request: Request | None, jobs: JobTransport, job_id: str, *, pool=None, storage: Storage | None = None
) -> None:
    """Move a local job's audit row off ``queued`` when the job ends, on a server with a database.

    Behind a queue the worker writes the outcome (``worker/audit.py``). A queue-less server runs
    the job in a process of its own that has no database, and the status-report route needs a
    queue, so without this the row a route wrote at submit stays ``queued`` for ever and reads as
    a job nothing will run. The server holds the verdict, so the server writes it: the status,
    the error, and the run time from when the job left the local queue. No-op without a database
    or behind a queue.

    A failed job's source is preserved in the failure corpus on the way (``failure_capture``),
    as on every other failure funnel; ``storage`` defaults to the app's.
    """
    if pool is None and request is not None:
        pool = getattr(request.app.state, "db_pool", None)
    if pool is None or jobs.kind != "local":
        return
    if storage is None and request is not None:
        rest = getattr(request.app.state, "rest", None)
        storage = getattr(rest, "storage", None)
    task = asyncio.get_running_loop().create_task(_finish_local_audit(pool, job_id, storage))
    _LOCAL_AUDIT_TASKS.add(task)
    task.add_done_callback(_LOCAL_AUDIT_TASKS.discard)


async def _finish_local_audit(pool, job_id: str, storage: Storage | None = None) -> None:
    from .. import local_jobs

    job = local_jobs.registry.get(job_id)
    if job is None:
        return
    # registry.get also runs the registry's age sweep, so a job abandoned there ends here too.
    while local_jobs.registry.get(job_id) is not None and job.status in local_jobs.ACTIVE_STATUSES:
        await asyncio.sleep(LOCAL_AUDIT_POLL_S)
    if job.status in local_jobs.ACTIVE_STATUSES:
        return  # evicted while running: the registry has no verdict to give
    started = job.run_started_at if job.run_started_at is not None else job.started_at
    duration_ms = int(max(0.0, time.time() - started) * 1000)
    failure_key = await failure_capture.capture_if_failed(storage, pool, db_module, job_id, job.status)
    try:
        await db_module.update_audit_by_job(
            pool,
            job_id=job_id,
            status=job.status,
            error=job.error,
            duration_ms=duration_ms,
            failure_key=failure_key,
        )
    except Exception:  # noqa: BLE001 -- best effort, as every audit write: the job itself is done
        logger.exception("audit: could not record the outcome of local job %s", job_id)


def require_catalog_pool(request: Request):
    """The DB pool, or 503 — the equipment/system/engine catalogs need Postgres."""
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="catalogs disabled (no database configured)")
    return pool


def require_catalog_store(ctx: RestContext):
    """Where this server keeps the equipment/system catalogs: postgres, or storage files
    when it has neither a database nor a queue (a local viewer, :mod:`..catalog_store`).
    A queue but no database is 503, as it was."""
    store = ctx.stores.catalog()
    if store is None:
        raise HTTPException(status_code=503, detail="catalogs disabled (no database configured)")
    return store


def optional_pool(request: Request | None):
    """The DB pool, or None in a deployment without Postgres (shared-only, the local viewer)."""
    return getattr(getattr(getattr(request, "app", None), "state", None), "db_pool", None)


def require_pool(request: Request):
    """The DB pool, or 503 — the generic gate most ``/api/*`` routes need."""
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        raise HTTPException(status_code=503, detail="this endpoint requires a Postgres-backed deployment")
    return pool


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"  # pragma: no cover — no upload gets here


def pending_upload_detail(key: str, pending: pending_uploads.PendingUpload) -> str:
    """409 message for a job that would dispatch against a still-uploading key.

    A plain string, matching every other ``HTTPException`` in this module —
    most error-to-message paths on the frontend surface ``detail`` verbatim
    (``ApiError`` / ``readDetail`` in viewerApi.ts read the response body as
    text, not parsed JSON), so the useful part has to be IN the sentence
    rather than a sibling field nothing downstream of a generic catch reads.
    The structured form (``upload_progress`` alongside ``status``) is what
    ``GET /files`` returns instead — real JSON, read by dedicated code.
    """
    if pending.loaded is not None and pending.total is not None and pending.total > 0:
        pct = round(100 * pending.loaded / pending.total)
        return f"{key} is still uploading ({pct}% — {human_bytes(pending.loaded)} / {human_bytes(pending.total)})"
    if pending.size_hint:
        return f"{key} is still uploading (0 / {human_bytes(pending.size_hint)})"
    return f"{key} is still uploading"


# ── Scope helpers ────────────────────────────────────────────────
#
# Scope wire format: a single path segment / header value, one of
#   shared          — the shared bucket (any auth user)
#   user:me         — the caller's personal scope (resolved server-
#                     side to user.sub so URLs are user-agnostic)
#   project:<id>    — a project the caller is a member of
#
# Membership and project existence are checked against the DB; with
# no DB, project scopes are categorically inaccessible.


def parse_scope(s: str, user: User) -> Scope:
    if s == "shared":
        return Scope.shared()
    if s == "providers":
        # Admin-only; the gate is scope_can_access, as for a corpus.
        return Scope.providers()
    if s == "user:me":
        return Scope.user(user.sub)
    if s.startswith("user:"):
        # Naming another user explicitly is intentionally not
        # allowed; admins use phase-3 admin endpoints instead.
        raise HTTPException(
            status_code=400,
            detail="use 'user:me' for personal scope",
        )
    if s.startswith("report:"):
        # Read through an opening, by the few routes that take one (report_scope.py). A 403, so that a
        # client that tries to store something here gives up at once.
        raise HTTPException(status_code=403, detail="a report's shared files can't be used here")
    if s.startswith("project:"):
        pid = s[len("project:") :].strip()
        if not pid:
            raise HTTPException(status_code=400, detail="missing project id")
        return Scope.project(pid)
    if s.startswith("corpus:"):
        slug = s[len("corpus:") :].strip()
        if not slug:
            raise HTTPException(status_code=400, detail="missing corpus slug")
        # Admin-only gate fires in scope_can_access; here we just
        # parse. Non-admin requests hit a 403 at the access check.
        return Scope.corpus(slug)
    raise HTTPException(status_code=400, detail=f"invalid scope {s!r}")


async def resolve_project_scope(pool, scope: Scope) -> Scope:
    """Resolve ``project:<slug>`` to ``project:<uuid>`` against the DB.

    ``parse_scope`` doesn't know whether the id segment is a UUID or
    a slug — it just hands the raw string through. UUID-shaped ids
    pass through unchanged; non-UUID strings get looked up against
    ``projects.slug`` so callers can use the friendlier form in
    URLs and config files. Without a DB, slug lookup is impossible
    and ``can_access`` will reject regardless, so we leave the scope
    as-is.
    """
    if scope.kind != "project" or scope.id is None or pool is None:
        return scope
    import uuid as _uuid

    try:
        _uuid.UUID(scope.id)
        return scope
    except (ValueError, AttributeError, TypeError):
        pass
    resolved = await db_module.project_id_from_slug(pool, scope.id)
    if resolved is None:
        # Don't leak existence: same status as the membership check
        # below would have produced for a non-member of an unknown
        # project.
        raise HTTPException(status_code=403, detail="forbidden")
    return Scope.project(resolved)


async def open_scope(
    scope: str,
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> Scope:
    """The scope a route is called in, when ``user`` may open it. Says nothing about the files in it:
    a route for users takes :func:`scope_from_path`."""
    s = parse_scope(scope, user)
    pool = getattr(request.app.state, "db_pool", None)
    s = await resolve_project_scope(pool, s)
    if not await scope_can_access(user, s, pool):
        raise HTTPException(status_code=403, detail="forbidden")
    return s


async def scope_from_path(
    scope: str,
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> Scope:
    """:func:`open_scope`, and the caller may see every simulation run whose files the request names in
    its path, query or JSON body (:mod:`.run_access`). Asked before the handler runs."""
    from .run_access import require_request

    s = await open_scope(scope, request, user)
    await require_request(request, user, s)
    return s


async def scope_of_upload(
    scope: str,
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> Scope:
    """:func:`scope_from_path` for a route whose body is a file's bytes, which are not read here: the
    path and the query say which file it is."""
    from .run_access import require_request

    s = await open_scope(scope, request, user)
    await require_request(request, user, s, body=False)
    return s


async def scope_from_header(
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> Scope:
    s = parse_scope(request.headers.get("X-Scope", "shared"), user)
    pool = getattr(request.app.state, "db_pool", None)
    s = await resolve_project_scope(pool, s)
    if not await scope_can_access(user, s, pool):
        raise HTTPException(status_code=403, detail="forbidden")
    return s


def _choice_marker(v) -> str:
    """What makes two list entries the same: a ``{"value": ...}`` choice is its value (one worker's
    label of it -- a release, a last-written date -- must not list the same choice twice)."""
    if isinstance(v, dict) and "value" in v:
        return "value:" + json.dumps(v["value"], sort_keys=True)
    return json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else f"scalar:{v!r}"


def _merge_keyed(have: dict, add: dict) -> dict:
    """Merge a second worker's dict-valued union field into the first's, key by key: a key only one
    of them has is taken as it is; for a key both have, list members union (choices by ``value``,
    the first worker's entry kept) and every other member keeps the first worker's value unless it
    had none -- so ``{"ABC": {"default", "choices": [...]}}`` gets every choice any worker found and
    the first worker's default."""
    for key, theirs in add.items():
        mine = have.get(key)
        if mine is None:
            have[key] = theirs
            continue
        if not (isinstance(mine, dict) and isinstance(theirs, dict)):
            continue  # the first worker's scalar wins
        merged = dict(mine)
        for sub, value in theirs.items():
            current = merged.get(sub)
            if isinstance(current, list) and isinstance(value, list):
                seen = {_choice_marker(v) for v in current}
                out = list(current)
                for v in value:
                    if _choice_marker(v) not in seen:
                        seen.add(_choice_marker(v))
                        out.append(v)
                merged[sub] = out
            elif current is None:
                merged[sub] = value
        have[key] = merged
    return have


def _merge_spec(base: dict, other: dict) -> None:
    """Fold a second worker's advertisement of the same slug into ``base``.

    Only the keys named in ``union_fields`` are combined, and only where both
    sides hold lists; everything else keeps the value the first worker supplied
    (see :func:`_live_worker_specs` for why "first" is well-defined). Order is
    preserved and duplicates dropped, so the result reads like one list somebody
    wrote rather than a concatenation.

    ``union_fields`` is itself unioned. That is what makes a rolling upgrade
    work: while half the pool runs a build that declares the key and half does
    not, the half that does still gets its fields merged instead of the
    behaviour flipping on whichever worker sorted first.
    """

    def _union(dst: list, src: list) -> list:
        seen = {json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v for v in dst}
        for v in src:
            marker = json.dumps(v, sort_keys=True) if isinstance(v, (dict, list)) else v
            if marker not in seen:
                seen.add(marker)
                dst.append(v)
        return dst

    fields = base.get("union_fields")
    fields = list(fields) if isinstance(fields, list) else []
    incoming = other.get("union_fields")
    if isinstance(incoming, list):
        fields = _union(fields, [f for f in incoming if isinstance(f, str)])
        base["union_fields"] = fields

    for key in fields:
        if not isinstance(key, str) or key == "union_fields":
            continue
        add = other.get(key)
        if isinstance(add, dict):
            # A DICT-valued field (keyed by collection, say) merges per key: see _merge_keyed.
            have = base.get(key)
            base[key] = _merge_keyed(dict(have) if isinstance(have, dict) else {}, add)
            continue
        if not isinstance(add, list):
            continue
        have = base.get(key)
        if not isinstance(have, list):
            # The first worker did not carry the key at all (older build, or it
            # genuinely has nothing to contribute). Start from what this one
            # has rather than dropping it.
            base[key] = list(add)
        else:
            _union(have, add)


# Worker ids this process has already warned about once (see `live_worker_specs`): a worker
# whose heartbeat carries no `capabilities` list predates pool reporting, and a request-scoped
# function would otherwise log that on every single `/api/plugins` poll.
_WARNED_NO_CAPABILITY_LIST: set[str] = set()


async def live_worker_specs(queue: JobQueue, field: str, fallback_field: str | None = None) -> dict[str, dict]:
    """Catalog-shaped specs advertised by non-stale workers of ``queue``, keyed by slug.
    Falls back to a bare slug-list field for older workers that advertise
    only names, synthesizing a minimal spec.

    WHEN SEVERAL WORKERS ADVERTISE ONE SLUG, two rules apply:

    * **Deterministic, not last-writer-wins.** Workers are visited in
      worker-id order and the first spec for a slug supplies the scalars.
      Previously this followed KV listing order, so with two workers on one
      plugin the advertised version and capability could differ between two
      consecutive requests for no visible reason.
    * **Declared list fields are unioned.** A spec may name keys in
      ``union_fields``; those are combined across every worker advertising
      the slug instead of one worker's copy winning. That is what lets a
      sharded pool say what it collectively covers — several workers on the
      same plugin, each serving a different project, produce one spec
      listing every project that is online.

    Only the named keys are unioned. A blanket "merge every list" would
    quietly combine things that are per-worker facts rather than collective
    ones (a worker's own conversions, its own extension allowlist), and
    produce a spec describing a worker that does not exist.

    A SPEC NAMING A ``worker_capability`` nobody actually LISTENS to is also
    carried through as unavailable, the same way a qualification-withheld one
    is. Registering a plugin (``ADA_WORKER_PRELOAD`` importing it) only puts it
    in this process's registry; whether a job for it ever runs depends on
    ``ADA_WORKER_CAPABILITIES`` naming its pool too, and a deployment that
    forgets the second half had its plugin's jobs queue forever with nothing
    anywhere saying why (see worker/pools.py's ``_declared_capabilities``
    docstring for the same drift on the conversion side). A worker that
    reports no ``capabilities`` list at all predates this check and is read as
    before -- it cannot be told apart from one that lists its pools, so
    nothing here can tell "listens" from "doesn't"; logged once per worker id
    rather than failing closed, since the alternative is every plugin from an
    un-upgraded fleet going dark.
    """
    import time as _time

    out: dict[str, dict] = {}
    # NOT a JobTransport gate: this is what QueueJobTransport.advertised_specs
    # delegates to, so the check has to live below the transport rather than
    # in front of it. A route asks ctx.jobs, never this.
    if not queue.enabled:
        return out
    now = _time.time()
    # Sorted so the winner is stable across requests. `worker_id` is always
    # present — list_workers derives it from the KV key.
    workers = sorted(await queue.list_workers(), key=lambda w: str(w.get("worker_id") or ""))
    for w in workers:
        hb = w.get("last_heartbeat")
        if not (isinstance(hb, (int, float)) and (now - hb) <= queue.WORKER_STALE_AFTER_S):
            continue
        # What this worker declined to serve, and why. A spec whose
        # capability is withheld is carried through as UNAVAILABLE rather
        # than dropped: a withheld capability and an absent one look
        # identical to every consumer otherwise, and the consumer then
        # tells the operator to start a worker that is already running.
        # See deploy/worker-trust.md §4.
        withheld = {
            str(x.get("capability", "")).strip().lower(): str(x.get("reason") or "")
            for x in (w.get("withheld") or [])
            if isinstance(x, dict) and x.get("capability")
        }
        # The pools this worker actually FETCHES FROM, post-qualification --
        # ``None`` only when the field is missing outright (a worker that
        # predates pool reporting); an empty list is a real, if unusual,
        # verdict ("every capability was disabled") and still gates below.
        raw_served = w.get("capabilities")
        if isinstance(raw_served, list):
            served: set[str] | None = {t for c in raw_served if isinstance(c, str) and (t := capability_token(c))}
        else:
            served = None
            worker_id = str(w.get("worker_id") or "")
            if worker_id not in _WARNED_NO_CAPABILITY_LIST:
                _WARNED_NO_CAPABILITY_LIST.add(worker_id)
                logger.warning(
                    "api: worker %s reports no 'capabilities' list; cannot verify it actually "
                    "listens to the pools its specs name, so treating them as before",
                    worker_id or "<unknown>",
                )
        specs = w.get(field)
        if isinstance(specs, list):
            for s in specs:
                if isinstance(s, dict) and isinstance(s.get("slug"), str) and s["slug"]:
                    slug = s["slug"]
                    cap = str(s.get("worker_capability") or "").strip().lower()
                    reason = withheld.get(cap) if cap else None
                    if reason is None and cap and served is not None and cap not in served:
                        # Registered (this worker advertised the spec) but not
                        # SERVED (its own pool list never names the capability)
                        # -- a job for it would be published to a subject
                        # nothing here consumes and sit, silently, forever.
                        reason = f"no worker listens to pool {cap!r}"
                    entry = dict(s)
                    if reason:
                        entry["available"] = False
                        entry["unavailable_reason"] = reason
                    if slug not in out:
                        out[slug] = entry
                    elif reason is None and out[slug].get("available") is False:
                        # A FIT worker overrides an unfit one's verdict: the
                        # capability is available from somewhere, which is
                        # what the caller actually needs to know. Order of
                        # workers must not decide this.
                        merged = dict(out[slug])
                        merged.pop("available", None)
                        merged.pop("unavailable_reason", None)
                        out[slug] = merged
                        _merge_spec(out[slug], entry)
                    else:
                        _merge_spec(out[slug], entry)
        elif fallback_field:
            bare = w.get(fallback_field)
            if isinstance(bare, list):
                for slug in bare:
                    if isinstance(slug, str) and slug and slug not in out:
                        out[slug] = {"slug": slug, "name": slug.replace("_", " ").title()}
    return out


#: Registry-row keys that change on every heartbeat while what the worker advertises does not.
#: Left out of the advertisement revision, which would otherwise move every heartbeat.
_PER_HEARTBEAT_KEYS = frozenset({"last_heartbeat"})


def advertisement_fingerprint(advertisements: object) -> str:
    """A short, stable hash of ``advertisements`` (any JSON-able value): equal input, equal
    answer, in every process. What :meth:`JobTransport.advertisement_revision` reports."""
    payload = json.dumps(advertisements, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


async def live_advertisement_revision(queue: JobQueue) -> str:
    """The advertisement revision behind a queue: a fingerprint of every LIVE worker's
    registry row, the same set :func:`live_worker_specs` reads, less what changes on every
    heartbeat. A worker coming up, re-registering a spec or going stale moves it; a heartbeat
    that says nothing new does not."""
    if not queue.enabled:
        return advertisement_fingerprint([])
    now = time.time()
    rows = []
    for w in sorted(await queue.list_workers(), key=lambda w: str(w.get("worker_id") or "")):
        hb = w.get("last_heartbeat")
        if not (isinstance(hb, (int, float)) and (now - hb) <= queue.WORKER_STALE_AFTER_S):
            continue
        rows.append({k: v for k, v in w.items() if k not in _PER_HEARTBEAT_KEYS})
    return advertisement_fingerprint(rows)


async def worker_advertised_exts(queue: JobQueue, worker_registry: dict) -> list[str]:
    """Union of source-file extensions advertised by every
    currently-registered worker via its registry entry's
    ``source_exts`` field.

    adapy itself doesn't know what extensions any particular
    worker brings — the worker introspects its own
    stream-reader registry at startup (whatever plug-ins ran
    before ``ada.comms.rest.worker`` connected) and publishes the
    resulting suffix set. ``/api/config`` then merges every
    online worker's list so the upload picker can include them
    without anything outside the plug-in repeating the list.
    Workers that fall off the heartbeat (online=false) still
    contribute briefly; the goal is to keep the picker stable
    across pod restarts, not to gate on liveness.

    Returns a sorted, lowercased list with a leading dot on each
    entry — ready to feed into the existing extension-check call
    sites without further normalisation.

    ``worker_registry`` is the app's cached snapshot
    (``RestContext.worker_registry``, refreshed off the request path) — a plain
    dict rather than a queue method, since reading it must not wait
    on NATS.
    """
    # Below the transport, like live_worker_specs: an extension allowlist is a
    # property of the registry snapshot, not a job anyone can submit. Without a
    # queue this process is the worker (its job processes run what it registered),
    # so it answers for itself.
    if not queue.enabled:
        return sorted({str(e).lower() for e in local_advertisement()["source_exts"]})
    workers = worker_registry["workers"]
    out: set[str] = set()
    for w in workers:
        for raw in w.get("source_exts") or []:
            if not isinstance(raw, str):
                continue
            ext = raw.strip().lower()
            if not ext:
                continue
            if not ext.startswith("."):
                ext = f".{ext}"
            out.add(ext)
    return sorted(out)


async def refresh_worker_registry(queue: JobQueue, worker_registry: dict) -> None:
    """Snapshot the worker registry + worker image tag into
    ``worker_registry`` (the app's cached snapshot). Defensive: a failed NATS call is logged and
    leaves the previous snapshot in place rather than blanking it."""
    if not queue.enabled:
        return
    try:
        workers = await queue.list_workers()
    except Exception:
        logger.exception("worker registry refresh: list_workers failed")
        return
    image_tag = worker_registry.get("image_tag")
    try:
        image_tag = await queue.get_meta("worker_image_tag")
    except Exception:
        logger.exception("worker registry refresh: get_meta failed")
    worker_registry["workers"] = workers
    worker_registry["image_tag"] = image_tag
    worker_registry["ts"] = time.time()


async def worker_advertised_conversions(queue: JobQueue, worker_registry: dict) -> list[dict]:
    """Merged conversion matrix across every currently-registered
    worker.

    Each worker publishes its own ``conversions: [{from, to:
    [...]}, ...]`` matrix on its NATS KV record (see
    ``worker.py``). This helper unions the per-worker
    per-source target lists into a single matrix so the SPA can
    render the /convert page's target dropdown without caring
    which worker pool will end up picking up the job.

    Returns a sorted list of ``{"from": ".step", "to": ["glb",
    "ifc", ...]}`` entries — same shape ConverterRegistry.matrix()
    produces, just aggregated across workers. Empty list when no
    worker has registered yet. Without a queue, what THIS process
    converts: its job processes are the worker (job_transport).
    """
    if not queue.enabled:
        return local_advertisement()["conversions"]
    workers = worker_registry["workers"]
    merged: dict[str, set[str]] = {}
    # from → target → option-name → option-dict. Per-job knob schemas are unioned across workers
    # by merge_option_into: enum VALUES, each enum_by list, and the per-value label/runtime maps
    # all union, so an engine only one pool can run still appears — fully described — in the list.
    # (Pair with capability routing so the job lands on a pool that actually advertises that
    # engine — see queue source-ext routing.)
    merged_opts: dict[str, dict[str, dict[str, dict]]] = {}
    now = time.time()
    for w in workers:
        # Only LIVE pools define the capability matrix — a dead/stale registration (a pod that
        # crashed or scaled down before unregistering) must not keep advertising engines it no
        # longer runs. Mirrors the routing staleness window; prune_stale_workers GCs them for good.
        hb = w.get("last_heartbeat")
        if not (isinstance(hb, (int, float)) and (now - hb) <= JobQueue.WORKER_STALE_AFTER_S):
            continue
        for entry in w.get("conversions") or []:
            if not isinstance(entry, dict):
                continue
            frm = (entry.get("from") or "").strip().lower()
            if not frm:
                continue
            if not frm.startswith("."):
                frm = f".{frm}"
            tos = entry.get("to")
            if not isinstance(tos, list):
                continue
            opts_by_target = entry.get("options") or {}
            bucket = merged.setdefault(frm, set())
            for t in tos:
                if not (isinstance(t, str) and t.strip()):
                    continue
                target = t.strip().lstrip(".").lower()
                bucket.add(target)
                for opt in opts_by_target.get(t) or opts_by_target.get(target) or []:
                    if not isinstance(opt, dict) or not opt.get("name"):
                        continue
                    slot = merged_opts.setdefault(frm, {}).setdefault(target, {})
                    cur = slot.get(opt["name"])
                    if cur is None:
                        slot[opt["name"]] = copy.deepcopy(opt)
                    else:
                        merge_option_into(cur, opt)
    return [
        {
            "from": frm,
            "to": sorted(merged[frm]),
            "options": {tgt: list(by_name.values()) for tgt, by_name in merged_opts.get(frm, {}).items()},
        }
        for frm in sorted(merged)
    ]


async def worker_advertised_utilities(queue: JobQueue, worker_registry: dict) -> list[dict]:
    """Merged utility specs across every currently-registered worker.

    Each worker publishes ``utilities: [{name, description, kwargs, inputs,
    affects, returns}, ...]`` on its NATS KV record (see worker.py). We dedupe
    by name (first writer wins) so the SPA's Utilities panel lists each once,
    regardless of how many worker pods advertise it. Empty when no worker
    has registered yet; without a queue, the utilities this process registered.
    """
    if not queue.enabled:
        return local_advertisement()["utilities"]
    workers = worker_registry["workers"]
    by_name: dict[str, dict] = {}
    for w in workers:
        for spec in w.get("utilities") or []:
            if isinstance(spec, dict) and isinstance(spec.get("name"), str):
                by_name.setdefault(spec["name"], spec)
    return [by_name[n] for n in sorted(by_name)]


def convert_enabled(queue: JobQueue, jobs: JobTransport, conversion_matrix: list[dict]) -> bool:
    """Whether this server converts files. Behind a queue, the workers do. Without one, this
    process does -- when it has anything to convert with (a slim API image has no converters,
    and offering conversions it would 501 on is worse than not offering them)."""
    return jobs.supports("conversion") and (queue.enabled or bool(conversion_matrix))


async def publish_capability_requirements(queue: JobQueue, value: str | None) -> None:
    """Mirror the requirement document into the NATS KV meta keyspace.

    Workers read it from there, not from Postgres — deliberately. The worker
    this gate exists for is the one least likely to have a database
    connection: an off-cluster machine has no reason to be given one, and
    making qualification depend on Postgres would leave exactly that worker
    ungated. KV is already how it learns everything else about the
    deployment.

    Best-effort. Failing to publish must not fail the admin's write: the
    setting is stored either way, and the next successful publish (or a
    restart) reconciles. Workers that cannot read it fail OPEN, so the
    blast radius of this not landing is "the gate is not yet enforced",
    never "the fleet stopped".
    """
    # Not a transport concern at all: this uses the queue as a KEY-VALUE
    # STORE that workers read, not as a way to run work.
    if not queue.enabled:
        return
    try:
        await queue.set_meta(CAPABILITY_REQUIREMENTS_KEY, value or "")
    except Exception:
        logger.exception("could not publish capability requirements to the job queue")


async def is_accepted_source(queue: JobQueue, worker_registry: dict, key: str) -> bool:
    """``is_supported_source`` plus a check against the workers'
    advertised extra extensions. Use this on every upload / bake
    endpoint that needs to gate "is this file something we can
    actually process" — the static check alone misses extensions
    contributed by capability workers."""
    if is_supported_source(key):
        return True
    ext = pathlib.PurePosixPath(key).suffix.lower()
    return ext in await worker_advertised_exts(queue, worker_registry)


# Human-readable label for a source's detected format, keyed on extension —
# shared by the user-facing files listing (routes/storage.py) and the admin
# storage view (routes/admin_storage.py).
SOURCE_FORMAT_NAMES: dict[str, str] = {
    ".ifc": "IFC",
    ".step": "STEP",
    ".stp": "STEP",
    ".stl": "STL",
    ".obj": "OBJ",
    ".ply": "PLY",
    ".dae": "Collada",
    ".off": "OFF",
    ".gltf": "glTF",
    ".glb": "glTF (binary)",
    ".feashow": "Result shown from Python",
    ".xml": "Genie XML",
    ".gnx": "Genie workspace",
    ".inp": "Abaqus input",
    ".fem": "Sesam FEM",
    ".sat": "ACIS",
    ".acis": "ACIS",
    ".zip": "Bundle (zip)",
    ".sif": "Sesam Result (sif)",
    ".sin": "Sesam Result (sin, Norsam binary)",
    ".radanim": "OpenCourant Result (animation states)",
}


def format_label(key: str) -> str:
    ext = pathlib.PurePosixPath(key).suffix.lower()
    return SOURCE_FORMAT_NAMES.get(ext, ext.lstrip(".").upper() or "—")


class SystemUser:
    """Synthetic ``User`` stand-in used by the scheduler ticks + cron-fired
    runs. ``parse_scope`` only reads ``.sub`` (and only on ``user:me``, which
    a scheduled run wouldn't sensibly use), but we still give it a
    recognisable identifier so audit rows say ``created_by=system`` rather
    than ``None``."""

    sub = "system"
    is_admin = True


def validate_cron(cron_expr: str) -> str:
    """Parse-and-normalise a 5-field cron expression. Returns the
    cleaned form on success; raises HTTPException(400) on a
    malformed input so the REST handler can surface a useful
    message instead of a 500."""
    from croniter import CroniterBadCronError, croniter  # type: ignore

    cleaned = cron_expr.strip()
    if not cleaned:
        raise HTTPException(status_code=400, detail="cron_expr is required")
    try:
        croniter(cleaned)
    except (CroniterBadCronError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"invalid cron expression: {exc}",
        ) from exc
    return cleaned


def next_fire(cron_expr: str, *, after=None):
    """Compute the next firing instant from ``after`` (defaults to
    now). Returns a timezone-aware UTC datetime — Postgres
    ``TIMESTAMPTZ`` round-trips it without conversion surprises."""
    import datetime as _datetime

    from croniter import croniter  # type: ignore

    base = after or _datetime.datetime.now(_datetime.timezone.utc)
    return croniter(cron_expr, base).get_next(_datetime.datetime)


async def advertised_engine_capability(queue: JobQueue, slug: str | None) -> str | None:
    """The worker capability of an engine a live worker advertises itself.

    Complements the database lookup at every routing site: a self-advertising
    engine has no row, so without this its jobs would silently route to the
    DEFAULT pool -- the engine would appear in the list, be selectable, and
    then run somewhere that does not have it.

    A row always wins where one exists; this is only consulted when the
    lookup came back empty.
    """
    if not slug:
        return None
    from ada.comms.engine_specs import is_offerable

    spec = (await live_worker_specs(queue, "procedural_engine_specs")).get(slug)
    if spec is None or not is_offerable(spec):
        return None
    return spec.get("worker_capability")
