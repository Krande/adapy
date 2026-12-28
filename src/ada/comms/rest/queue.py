"""NATS JetStream-backed conversion job queue.

Two NATS primitives are used together:

* a JetStream **stream** with `WORK_QUEUE` retention — work-queue
  semantics mean a message is removed once acked, so each job is
  processed exactly once across any number of workers.
* a JetStream **KV bucket** — point-in-time status lookups for the
  frontend to poll. The work-queue stream alone can't answer
  "what's the state of job X right now?" efficiently.

The queue stream carries only the `job_id` as the message body; the
full Job record (status, progress, error, ...) is stored in KV under
that id and updated as the worker progresses.

Both connect-time stream/bucket creation are idempotent; restarts are
safe.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import random
import time
import uuid
from dataclasses import asdict, dataclass
from typing import Callable

import nats
from nats.errors import MaxPayloadError
from nats.js.api import ConsumerConfig, RetentionPolicy, StreamConfig
from nats.js.errors import (
    BadRequestError,
    BucketNotFoundError,
    KeyNotFoundError,
    KeyWrongLastSequenceError,
    NotFoundError,
)

from ada.config import logger

from .config import QueueConfig
from .converter import derived_key_for
from .kv_mirror import KvMirror
from .nats_ws import install_websocket_close_fix

JOB_STATUS_QUEUED = "queued"
JOB_STATUS_RUNNING = "running"
JOB_STATUS_DONE = "done"
JOB_STATUS_ERROR = "error"
JOB_STATUS_CANCELLED = "cancelled"

#: The stage the worker's poison-pill guard leaves on a job it gave up on after too many
#: deliveries (``worker.process``), and how its error message starts.
POISON_STAGE = "aborted"
POISON_ERROR_PREFIX = "worker exceeded"


def is_poison_aborted(job) -> bool:
    """Whether ``job`` (a :class:`Job`, or its ``asdict`` payload) ended only because the poison-pill
    guard gave up on its deliveries.

    That error is a VERDICT ABOUT DELIVERIES, not about the work: a long job whose lease refreshes
    were lost is redelivered while its first delivery is still running, and the guard may write it
    off before that delivery finishes. The work's own outcome, when it arrives, wins over it
    (``JobQueue.finish`` and ``update_progress``; core's ``run_driver.wait_for_job``)."""
    get = job.get if isinstance(job, dict) else lambda k, d=None: getattr(job, k, d)
    return (
        get("status") == JOB_STATUS_ERROR
        and get("stage") == POISON_STAGE
        and str(get("error") or "").startswith(POISON_ERROR_PREFIX)
    )


@dataclass
class Job:
    job_id: str
    source_key: str
    derived_key: str
    status: str
    target_format: str = "glb"
    progress: float = 0.0
    stage: str = ""
    error: str | None = None
    created_at: float = 0.0
    updated_at: float = 0.0
    # Scope under which the source/derived blobs live. Defaults to
    # "shared" for backward compat with phase-1 jobs already in flight
    # at the moment of upgrade.
    scope_kind: str = "shared"
    scope_id: str | None = None
    # FEA result selection. None means "let the converter pick a
    # default" — the auto-convert path leaves these unset so the
    # default-rendered GLB lives at the bare derived_key. A picker
    # request sets both, and derived_key is computed off the pair so
    # picked combos cache distinct from the default.
    step: int | None = None
    field: str | None = None
    # Per-conversion overrides for the global app_settings knobs
    # (use_sat_pcurves / skip_shapefix /
    # merge_meshes / profile_conversions). Worker merges these on
    # top of the global settings before forking. Stored as plain
    # str/bool/None so the JSON round-trip through KV stays stable.
    conversion_options: dict | None = None
    # Worker-pool routing (M2 admin audit panel). When set, only
    # workers whose ``ADA_WORKER_CAPABILITIES`` env-derived
    # capability set includes this token will accept the job;
    # everything else NAKs with a small delay so a matching pool
    # has a chance to grab the redelivery. The audit dispatcher
    # stamps this from the run config; regular user-driven
    # ``/convert`` leaves it None so any worker can pick the job
    # up. Honoured by the existing capability gate in
    # ``worker.py:_run`` alongside the extension allowlist.
    target_capability: str | None = None
    # Skip the worker's cached-blob short-circuit and actually
    # re-run the conversion. Set by the audit dispatcher when the
    # operator picks "force rebuild" — used for perf measurement
    # runs where a cache hit defeats the point. Regular convert
    # jobs leave this False so the worker keeps its safety-net
    # short-circuit on NATS redelivery.
    force_rebuild: bool = False
    # How much of a running job's output is already in storage, for a client that
    # can use it before the job ends. The FEA bake sets ``{"mesh_ready": bool,
    # "fields_ready": int, "fields_total": int | None, "complete": bool}`` as its
    # uploader lands the preliminary manifests (formats/fea.py). None: nothing to say.
    artefacts_ready: dict | None = None
    # What the finished result lacks of its source, or states less exactly, a line each in words
    # for the user (``converters.engine_record.warn``). None: nothing to say.
    warnings: list[str] | None = None
    # ``"browser"``: a CLAIM -- the job record of a core job the viewer runs in its own browser
    # (``browser_jobs``), kept but never published to a pool unless the browser hands it to one
    # (``"worker"`` then). None: an ordinary job.
    run_on: str | None = None
    # The delivery running the job (a token the worker draws per delivery) and when it last said
    # so: the worker refreshes ``lease_at`` beside its JetStream lease (``refresh_lease``). A
    # redelivery that finds the job ``running`` under another, freshly refreshed owner is a
    # duplicate of a job still being run, and is deferred (NAKed with a delay) instead of
    # starting a second run.
    lease_owner: str | None = None
    lease_at: float = 0.0
    # Deliveries of the message that were deferred because another delivery was running the job:
    # not attempts, so the worker's poison-pill guard leaves them out.
    deferred_deliveries: int = 0

    def to_json(self) -> bytes:
        return json.dumps(asdict(self)).encode("utf-8")

    @classmethod
    def from_json(cls, raw: bytes) -> "Job":
        # Tolerate older serialized jobs that pre-date scope_kind /
        # scope_id by ignoring unknown fields and supplying defaults.
        data = json.loads(raw.decode("utf-8"))
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


class QueueDisabled(RuntimeError):
    """Raised when queue operations are attempted but no NATS URL is configured."""


class MissingTransportDependency(RuntimeError):
    """A connection option needs a package this environment does not have."""


class TemplateDocTooLarge(RuntimeError):
    """Raised by :meth:`JobQueue.put_template_doc` when a procedural template's ``doc`` alone
    -- before any KV publish framing -- would not fit in one value under this connection's
    :attr:`JobQueue.max_payload`. The caller's call to make (see
    ``worker/registration.py``): log the template it belongs to and leave it out of the
    heartbeat, rather than fail the whole registration over one oversized template."""

    def __init__(self, size: int, limit: int):
        self.size = size
        self.limit = limit
        super().__init__(f"{size} bytes exceeds the {limit} byte per-KV-value limit")


def _canonical_json_bytes(value: object) -> bytes:
    """A stable JSON encoding: sorted keys, no incidental whitespace, so the SAME content
    always encodes to the SAME bytes regardless of dict insertion order."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")


def template_doc_ref(doc: dict) -> str:
    """The content hash a procedural template's ``doc`` is addressed by in the registry's
    doc store (:meth:`JobQueue.put_template_doc` / :meth:`JobQueue.get_template_doc`): sha256
    of the doc's canonical JSON. The SAME doc content -- from different workers, or the same
    worker's repeated heartbeats -- hashes to the SAME ref and so shares one KV key; a changed
    doc gets a new one."""
    return hashlib.sha256(_canonical_json_bytes(doc)).hexdigest()


#: Optional packages ``nats-py`` imports lazily, and what each one buys.
#: ``nats-py`` itself declares neither, so an environment can be perfectly
#: healthy and still be unable to do these two things.
_TRANSPORT_EXTRAS = {
    "aiohttp": "WebSocket transport (ws:// and wss:// URLs)",
    "nkeys": "nkey and credentials-file authentication",
}


def _require(package: str, feature: str, setting: str) -> None:
    """Fail early, and in a sentence, when a configured option cannot work.

    ``nats-py`` imports ``aiohttp`` and ``nkeys`` lazily, deep inside connect —
    so without this the operator gets a bare ``ImportError`` (or, for
    websockets, ``Could not import aiohttp transport``) raised from inside a
    library they did not configure, at the bottom of a stack that mentions
    neither the setting they set nor the package to install.

    It matters most for exactly the deployment this exists to serve: a worker
    on a machine somebody assembled by hand, where the environment is not the
    one CI tested. The check is cheap and it runs before any socket is opened.
    """
    import importlib.util

    if importlib.util.find_spec(package) is not None:
        return
    raise MissingTransportDependency(
        f"{setting} is set, which needs {_TRANSPORT_EXTRAS.get(package, package)}, "
        f"but the {package!r} package is not installed in this environment. "
        f"Install it (adapy's viewer-api environment carries it; a hand-built env may not) "
        f"or unset {setting}."
    )


#: Longest a single capability token may be. Generous for a project code or a
#: device name, short enough that a pasted paragraph cannot become a subject.
MAX_CAPABILITY_TOKEN_LEN = 48


def capability_token(value: object) -> str:
    """Normalise ``value`` into one NATS subject token, or ``""``.

    A capability becomes a subject segment (``ada.viewer.jobs.convert.<cap>``)
    and a durable-consumer name suffix, so it may not contain ``.``, ``*``,
    ``>`` or whitespace — a project code with a dot in it would silently create
    a *deeper* subject that no consumer filters on, and the job would sit in the
    stream forever looking merely slow.

    THIS FUNCTION IS THE CONTRACT between the API and the worker. The API
    derives the subject it publishes on and the worker derives the subject it
    subscribes to; if the two normalised differently — one lower-casing, the
    other not — every sharded job would be published to a subject nobody is
    listening on. Both call this.

    Underscore is kept, not rewritten to a dash. It is a legal subject
    character and existing pools are named with it (``fem_solver``), so
    rewriting it would move those workers to a new subject while some job
    producers still published to the old one — a silent delivery failure caused
    by a normaliser meant to prevent exactly that.

    Idempotent: ``capability_token(capability_token(x)) == capability_token(x)``,
    which is what makes it safe to apply at more than one point on the path.

    Returns ``""`` when nothing usable survives, which callers must read as "no
    shard", never as a token.
    """
    text = str(value or "").strip().lower()
    out: list[str] = []
    for ch in text:
        if ch.isascii() and (ch.isalnum() or ch in "-_"):
            out.append(ch)
        elif out and out[-1] != "-":
            # Collapse any run of separators (dots, spaces, slashes) into one
            # dash rather than dropping them: `site-a/2` and `site-a 2` should
            # not both become `site-a2`, which would merge two distinct pools.
            out.append("-")
    return "".join(out).strip("-")[:MAX_CAPABILITY_TOKEN_LEN].strip("-")


#: How long NATS keeps a key scan's consumer once the scan has unsubscribed.
#: nats-py's ``KeyValue.keys()`` hard-codes five minutes (and ignores any
#: ``inactive_threshold`` passed to it), and ``KeyWatcher.stop()`` only
#: unsubscribes — so every scan left an ephemeral consumer on the server for
#: five minutes. A registry refresh every few seconds kept 100+ of them alive,
#: each holding a replay of the whole bucket, and that OOM-killed the server.
_KEY_SCAN_INACTIVE_S = 5.0


async def _scan_keys(bucket) -> list[str]:
    """Every live key in ``bucket``, without leaving a consumer behind.

    Same result as ``bucket.keys()`` (deletes and purges skipped, values not
    fetched), except an empty bucket returns ``[]`` instead of raising
    ``NoKeysError``. The consumer it opens is removed by the server
    ``_KEY_SCAN_INACTIVE_S`` after the scan finishes.
    """
    watcher = await bucket.watch(
        ">",
        ignore_deletes=True,
        meta_only=True,
        inactive_threshold=_KEY_SCAN_INACTIVE_S,
    )
    keys: list[str] = []
    try:
        async for entry in watcher:
            # None marks the end of the initial replay.
            if entry is None:
                break
            keys.append(entry.key)
    finally:
        await watcher.stop()
    return keys


def _worker_advertises_engine(w: dict, ext: str, engine: str) -> bool:
    """True if worker registry entry ``w`` lists ``engine`` in its step_glb_pipeline enum for the
    ``ext`` → glb conversion — i.e. that pool can actually run the requested STEP→GLB engine."""
    want = ext.lstrip(".").lower()
    for entry in w.get("conversions") or []:
        if not isinstance(entry, dict):
            continue
        if (entry.get("from") or "").strip().lstrip(".").lower() != want:
            continue
        for opt in (entry.get("options") or {}).get("glb") or []:
            if isinstance(opt, dict) and opt.get("name") == "step_glb_pipeline":
                return engine in (opt.get("enum") or [])
    return False


class _CasExhausted(Exception):
    """Every try of a compare-and-set write lost its race."""


class JobQueue:
    """Connection-managed wrapper around NATS JetStream + KV."""

    def __init__(self, cfg: QueueConfig):
        self._cfg = cfg
        self._nc = None
        self._js = None
        self._kv = None
        self._up = False
        # The bucket holding worker registry rows. Aliases ``_kv`` unless
        # ``registry_kv_bucket`` names a different one, so every registry method
        # below has exactly one code path whichever mode the deployment is in.
        self._registry_kv = None
        # Live copies of the buckets, keyed by bucket name. Only the API starts
        # them (see ``start_mirrors``); without one, bucket-wide reads scan.
        self._mirrors: dict[str, KvMirror] = {}
        # id(bucket handle) -> monotonic time of this process's last write.
        self._last_write: dict[int, float] = {}
        # doc_hash -> doc, warmed by a successful put_template_doc/get_template_doc. A busy
        # /procedural-templates poll then resolves every ``doc_ref`` it has already seen
        # without a KV round trip. Unbounded: the templates a fleet advertises are few and
        # change rarely, so this never grows into something worth evicting from.
        self._template_doc_cache: dict[str, dict] = {}

    # --- lifecycle ---------------------------------------------------

    @property
    def registry_bucket(self) -> str:
        """Bucket the worker registry lives in — the jobs bucket unless split out."""
        return self._cfg.registry_kv_bucket or self._cfg.kv_bucket

    @property
    def max_payload(self) -> int:
        """The connected server's configured max NATS payload (mirrors
        ``nats.aio.client.Client.max_payload``) -- nats-py's own pre-handshake default (1 MiB)
        when this queue has not connected (or is a test double with no ``_nc``). Used to keep
        any one KV value this process writes -- a registration row, a stored template doc --
        clear of the limit ``nats.errors.MaxPayloadError`` enforces."""
        if self._nc is not None:
            return self._nc.max_payload
        from nats.aio.client import DEFAULT_MAX_PAYLOAD_SIZE

        return DEFAULT_MAX_PAYLOAD_SIZE

    @property
    def registry_is_separate(self) -> bool:
        """True when the registry has a bucket of its own.

        The only thing this changes is whether a NATS credential *can* be
        scoped to one worker's own row; nothing about the data differs.
        """
        return bool(self._cfg.registry_kv_bucket) and self._cfg.registry_kv_bucket != self._cfg.kv_bucket

    @property
    def _registry_bucket_handle(self):
        """The KV handle registry rows are written to.

        Derived rather than assigned in the un-split mode: that mode IS the jobs
        bucket, and a second attribute that has to be kept pointing at ``_kv``
        is a second thing that can be forgotten to be set (by a new connect
        path, or by a test that builds a queue by hand).
        """
        if self.registry_is_separate:
            return self._registry_kv
        return self._kv

    @property
    def enabled(self) -> bool:
        return self._cfg.url is not None

    @property
    def connected(self) -> bool:
        """Whether :meth:`connect` has completed (and :meth:`close` has not been called since).
        A bus that drops afterwards is nats-py's to reconnect, so this stays True through that."""
        return self._up

    # Default capability tag for jobs with no explicit ``target_capability``.
    # Maps to the per-pool subject suffix the base worker subscribes to,
    # so a user-driven /convert with no pool selection always lands on the
    # base pool. Capability workers only get jobs whose
    # ``target_capability`` matches their tag — NATS subject routing
    # replaces the in-loop NAK gate that previously burned the message's
    # delivery budget when a capability pod pulled a job it couldn't
    # handle.
    DEFAULT_CAPABILITY = "base"

    # Heartbeat-staleness window for treating a registered worker as online.
    # Must match the admin endpoint's threshold (``/api/admin/workers``) so the
    # routing view and the UI view agree on which pools are live.
    WORKER_STALE_AFTER_S = 60.0

    # How long ``connect(manage=False)`` waits for the KV bucket the API
    # is responsible for creating. A non-managing client that starts
    # before the API has nothing to bind to; rather than fail on the
    # first attempt (crash-loop on ordering alone) or wait forever (a
    # worker that looks healthy but is bound to nothing), poll for a
    # window that comfortably covers a rolling restart and then raise
    # with a message that names the real cause.
    _BIND_WAIT_SECONDS = 60.0
    _BIND_POLL_SECONDS = 2.0

    @staticmethod
    def _is_websocket_url(url: str) -> bool:
        """Whether this URL selects nats-py's WebSocket transport.

        Off the URL rather than off a credential, because the URL is what
        actually chooses the transport.
        """
        return url.startswith("ws://") or url.startswith("wss://")

    @staticmethod
    def _connection_policy_options() -> dict:
        """How the client behaves when the connection drops. Not credentials.

        Kept apart from :meth:`_connect_options` on purpose: that one answers
        "what did the operator configure", and its tests assert the mapping is
        exact. This one is policy that always applies, whatever the credentials.

        RECONNECT FOR AS LONG AS THE PROCESS LIVES. nats-py gives up after
        ``max_reconnect_attempts`` (60) tries at ``reconnect_time_wait`` (2s) —
        about two minutes — and giving up is not a pause. It raises
        ``NoServersError``, calls ``close()``, and from then on EVERY operation
        raises ``ConnectionClosedError: nats: connection closed`` for the life of
        the process. There is no path back: nothing retries a closed client, and
        a closed client is what the process is left holding.

        Two minutes is shorter than an ordinary restart of the bus, so the
        default turns a routine restart into a permanent outage for whichever
        long-lived processes were not restarted alongside it. An API in that
        state still serves HTTP — so it stays healthy to a liveness probe while
        failing every request that touches the queue, and nothing restarts it
        either.

        A negative value is nats-py's "never stop reconnecting". There is no
        scenario in which one of these processes wants to stop trying to reach
        the bus and carry on running: without the bus there is nothing it can do.
        """

        async def _disconnected() -> None:
            logger.warning("queue: disconnected from NATS; reconnecting until it comes back")

        async def _reconnected() -> None:
            logger.info("queue: reconnected to NATS")

        async def _closed() -> None:
            # With unlimited retries this should only ever follow a deliberate
            # close. If it appears without one, the policy above is not in force
            # and every later operation on this client will fail.
            logger.warning("queue: NATS connection closed")

        return {
            "max_reconnect_attempts": -1,
            # Say it out loud when the connection comes and goes. Otherwise the
            # only account of a disconnect is whatever the library's own logger
            # emits, and the transition that matters most — reconnected, so the
            # backlog is draining — is invisible.
            "disconnected_cb": _disconnected,
            "reconnected_cb": _reconnected,
            "closed_cb": _closed,
        }

    def _connect_options(self, name: str | None) -> dict:
        """Build the ``nats.connect()`` kwargs for the configured credentials.

        Everything is optional and everything defaults to absent, so a
        server with no accounts block behaves exactly as it did before
        these fields existed.

        Raises :class:`MissingTransportDependency` when the configuration asks
        for something the installed environment cannot do. See :func:`_require`
        for why that check is here rather than left to nats-py.
        """
        # A ws:// or wss:// URL selects nats-py's WebSocket transport, which
        # needs aiohttp. Checked off the URL rather than off a credential
        # because that is what actually chooses the transport — and a
        # WebSocket URL is the shape an off-cluster worker uses when the bus is
        # reached through an HTTPS ingress rather than a raw TCP port.
        url = (self._cfg.url or "").strip().lower()
        if self._is_websocket_url(url):
            _require("aiohttp", "the WebSocket transport", "ADA_VIEWER_NATS_URL")

        opts: dict = {}
        if name:
            # Shows up in `nats server report connections` / monitoring.
            # Worth setting: during an auth rollout the useful question is
            # "which principal is this connection", and an unnamed client
            # answers it with an ip:port.
            opts["name"] = name
        cfg = self._cfg
        if cfg.creds_file:
            _require("nkeys", "a credentials file", "ADA_VIEWER_NATS_CREDS")
            opts["user_credentials"] = cfg.creds_file
        if cfg.nkey_seed_file and cfg.nkey_seed:
            # Both point at the same principal in any sane deployment, so this
            # is redundancy rather than danger — not worth refusing to start
            # over. Deterministic and said out loud beats a silent coin flip:
            # the wrong pick would surface as an auth failure that reads like a
            # network problem.
            logger.warning(
                "queue: both ADA_VIEWER_NATS_NKEY_SEED (file) and "
                "ADA_VIEWER_NATS_NKEY_SEED_VALUE (inline) are set; using the file"
            )
        if cfg.nkey_seed_file:
            _require("nkeys", "nkey authentication", "ADA_VIEWER_NATS_NKEY_SEED")
            opts["nkeys_seed"] = cfg.nkey_seed_file
        elif cfg.nkey_seed:
            # The seed itself rather than a path to it. Secret-injection systems
            # that populate the environment (rather than mounting files) have no
            # way to use the path form, and writing the seed to a temp file just
            # to hand back a path would put it on disk for no reason.
            _require("nkeys", "nkey authentication", "ADA_VIEWER_NATS_NKEY_SEED_VALUE")
            opts["nkeys_seed_str"] = cfg.nkey_seed
        if cfg.user:
            opts["user"] = cfg.user
        if cfg.password:
            opts["password"] = cfg.password
        if cfg.token:
            opts["token"] = cfg.token
        if cfg.tls_ca:
            import ssl

            ctx = ssl.create_default_context()
            ctx.load_verify_locations(cafile=cfg.tls_ca)
            opts["tls"] = ctx
        if cfg.inbox_prefix:
            # A remote worker's private reply inboxes (QueueConfig.inbox_prefix).
            opts["inbox_prefix"] = cfg.inbox_prefix
        return opts

    async def connect(self, manage: bool = True, name: str | None = None) -> None:
        """Connect, and when ``manage`` is set, create the stream and bucket.

        ``manage=True`` is the API: it owns the JetStream topology and
        brings it forward on deploy. ``manage=False`` is a worker: it
        only ever *uses* the topology, so its credential needs no
        stream-admin rights. That split is the prerequisite for granting
        workers a narrower permission set than the API — until it existed
        a worker's first act was ``add_stream``, which meant nothing in
        the design distinguished a worker from an administrator.
        """
        if not self.enabled:
            raise QueueDisabled("ADA_VIEWER_NATS_URL not set")
        options = {**self._connect_options(name), **self._connection_policy_options()}
        if self._is_websocket_url((self._cfg.url or "").strip().lower()):
            # Teach nats-py to treat a server-closed WebSocket as EOF, so it
            # reconnects instead of dying silently inside its read loop. See
            # ada.comms.rest.nats_ws for what breaks without this. Installed
            # here rather than at import so it only touches processes that
            # actually use the transport.
            install_websocket_close_fix()
        self._nc = await nats.connect(self._cfg.url, **options)
        self._js = self._nc.jetstream()

        if not manage:
            await self._bind_existing()
            self._up = True
            return

        # Stream — idempotent. Carries both the legacy bare subject
        # (so messages already in flight at the moment of upgrade
        # keep draining) and the new wildcard form
        # ``<subject>.<capability>`` that powers per-pool routing.
        # The wildcard is what every new ``enqueue`` publishes on;
        # the bare subject is kept in the subject list only so the
        # stream accepts in-flight ``convert`` messages already
        # queued by a pre-upgrade replica.
        stream_subjects = [self._cfg.subject, f"{self._cfg.subject}.>"]
        try:
            await self._js.add_stream(
                StreamConfig(
                    name=self._cfg.stream,
                    subjects=stream_subjects,
                    retention=RetentionPolicy.WORK_QUEUE,
                )
            )
        except BadRequestError:
            # Stream exists with a different config; bring it
            # forward to include the wildcard subject. ``update_stream``
            # is idempotent and tolerant of the existing config so
            # repeated calls are safe.
            try:
                await self._js.update_stream(
                    StreamConfig(
                        name=self._cfg.stream,
                        subjects=stream_subjects,
                        retention=RetentionPolicy.WORK_QUEUE,
                    )
                )
            except Exception:
                logger.exception(
                    "queue: could not update stream %r to subjects %s",
                    self._cfg.stream,
                    stream_subjects,
                )
                # Every enqueue publishes on the wildcard subject: without it
                # each publish fails with no cause in sight. Carry on only if
                # the stream already has it.
                await self._require_stream_subject(f"{self._cfg.subject}.>")

        # Remove the legacy un-filtered durable consumer if a
        # previous deploy created it. The new per-pool design uses
        # ``<durable>-<capability>`` consumers; leaving the legacy
        # ``<durable>`` consumer alive would just be dead weight on
        # the stream (no one subscribes to it after this deploy).
        # Idempotent: not-found is the usual answer. Anything else is
        # left behind, but logged: it is dead weight, not an outage.
        try:
            await self._js.delete_consumer(self._cfg.stream, self._cfg.durable)
        except NotFoundError:
            pass
        except Exception:
            logger.warning(
                "queue: could not delete the legacy consumer %r on stream %r",
                self._cfg.durable,
                self._cfg.stream,
                exc_info=True,
            )

        # KV bucket — idempotent.
        try:
            self._kv = await self._js.create_key_value(bucket=self._cfg.kv_bucket, history=1)
        except BadRequestError:
            self._kv = await self._js.key_value(self._cfg.kv_bucket)

        # Registry bucket — also idempotent, and created LAST for the same
        # reason the jobs bucket is: ``_bind_existing`` waits on it, so a bucket
        # that exists has to imply everything created before it exists too.
        if self.registry_is_separate:
            try:
                self._registry_kv = await self._js.create_key_value(bucket=self._cfg.registry_kv_bucket, history=1)
            except BadRequestError:
                self._registry_kv = await self._js.key_value(self._cfg.registry_kv_bucket)
        self._up = True

    async def _require_stream_subject(self, subject: str) -> None:
        """Raise unless the queue's stream lists ``subject``. Leaves the queue
        not connected, so readiness reports it and the caller's retry runs again."""
        try:
            info = await self._js.stream_info(self._cfg.stream)
        except Exception as exc:
            raise RuntimeError(
                f"queue: stream {self._cfg.stream!r} could not be updated and could not be read back: {exc}"
            ) from exc
        subjects = list(info.config.subjects or [])
        if subject not in subjects:
            raise RuntimeError(
                f"queue: stream {self._cfg.stream!r} has subjects {subjects}, not {subject!r}, and could not be "
                f"updated (see the error logged above); jobs published on {subject!r} would all be rejected. "
                "Update the stream's subjects by hand, or give this API's NATS credential stream-admin rights."
            )
        logger.info("queue: stream %r already has subject %r; carrying on", self._cfg.stream, subject)

    async def _bind_existing(self) -> None:
        """Bind to the API-created KV bucket without creating anything.

        Waiting on the bucket also covers the stream: ``connect(manage=True)``
        creates the stream first and the bucket last, so a bucket that
        exists implies a stream that exists. Keep that order if you touch
        the managing path — a worker that binds the bucket then finds no
        stream to ``pull_subscribe`` on is a much worse failure than
        waiting a little longer here.
        """
        deadline = time.monotonic() + self._BIND_WAIT_SECONDS
        while True:
            try:
                self._kv = await self._js.key_value(self._cfg.kv_bucket)
                break
            # BucketNotFoundError subclasses NotFoundError; the plain
            # form also covers "the backing KV_<bucket> stream is absent".
            except NotFoundError:
                if time.monotonic() >= deadline:
                    raise RuntimeError(
                        f"KV bucket {self._cfg.kv_bucket!r} does not exist after "
                        f"{self._BIND_WAIT_SECONDS:.0f}s. It is created by the API on startup — "
                        "either the API has not come up yet, or this client's credentials "
                        "cannot see the bucket."
                    ) from None
                logger.info(
                    "queue: waiting for KV bucket %s to be created by the API",
                    self._cfg.kv_bucket,
                )
                await asyncio.sleep(self._BIND_POLL_SECONDS)

        if not self.registry_is_separate:
            return

        # The registry bucket, on the same terms. Deliberately NOT fatal when it
        # is missing: registration is best-effort everywhere else in this class
        # (``register_worker`` returns quietly when there is no bucket, the
        # admin panel just shows one fewer row), and an API that has not yet
        # been upgraded to create this bucket must not stop a worker from
        # pulling jobs it is otherwise able to serve. A worker that cannot
        # register is a worker missing from a listing; a worker that will not
        # start is an outage.
        deadline = time.monotonic() + self._BIND_WAIT_SECONDS
        while True:
            try:
                self._registry_kv = await self._js.key_value(self._cfg.registry_kv_bucket)
                return
            except NotFoundError:
                if time.monotonic() >= deadline:
                    logger.warning(
                        "queue: registry KV bucket %r does not exist after %.0fs — this worker "
                        "will run but will not appear in the worker registry. It is created by "
                        "the API on startup; either the API has not been upgraded to a version "
                        "that creates it, or this client's credentials cannot see it.",
                        self._cfg.registry_kv_bucket,
                        self._BIND_WAIT_SECONDS,
                    )
                    return
                logger.info(
                    "queue: waiting for registry KV bucket %s to be created by the API",
                    self._cfg.registry_kv_bucket,
                )
                await asyncio.sleep(self._BIND_POLL_SECONDS)

    # --- bucket mirrors ----------------------------------------------
    #
    # Every bucket-wide question — routing a job to a pool, the worker list,
    # the cleanup of finished jobs — reads ``_bucket_items``. With a mirror
    # running that is a dictionary lookup; without one it is a scan plus one
    # ``get`` per key, which is fine for a worker that asks rarely and ruinous
    # for an API that asks per enqueued job. See ada.comms.rest.kv_mirror.

    #: How long ``start_mirrors`` waits for the initial replay before letting
    #: startup carry on. Readers scan until the mirror is ready, so a slow
    #: replay costs speed, not correctness.
    MIRROR_READY_TIMEOUT_S = 30.0

    #: Delete markers younger than this are kept. A marker is what tells a
    #: watcher that a key went away, so dropping one too early could hide a
    #: deletion from a watcher that is catching up after a disconnect.
    TOMBSTONE_RETENTION_S = 3600.0

    async def start_mirrors(self) -> None:
        """Start one mirror per bucket this queue is bound to. Idempotent."""
        buckets = [(self._cfg.kv_bucket, self._kv)]
        if self.registry_is_separate:
            buckets.append((self._cfg.registry_kv_bucket, self._registry_kv))
        started = []
        for name, kv in buckets:
            if kv is None or name in self._mirrors:
                continue
            mirror = KvMirror(kv, name)
            mirror.start()
            self._mirrors[name] = mirror
            started.append(mirror)
        for mirror in started:
            if not await mirror.wait_ready(self.MIRROR_READY_TIMEOUT_S):
                logger.warning(
                    "queue: KV mirror %s not ready after %.0fs; scanning until it is",
                    mirror.name,
                    self.MIRROR_READY_TIMEOUT_S,
                )

    def _mirror_for(self, bucket) -> KvMirror | None:
        for mirror in self._mirrors.values():
            if mirror.kv is bucket and mirror.ready:
                return mirror
        return None

    #: After this process writes to a bucket, bucket-wide reads within this
    #: window first wait for the mirror to catch up (see ``_bucket_items``).
    READ_YOUR_WRITES_S = 10.0
    #: Longest such a read waits before answering from the mirror as it is.
    READ_YOUR_WRITES_WAIT_S = 2.0

    def _wrote(self, bucket) -> None:
        """Record that this process just wrote to ``bucket``."""
        self._last_write[id(bucket)] = time.monotonic()

    async def _bucket_items(self, bucket, prefix: str = "") -> list[tuple[str, bytes]]:
        """``(key, value)`` for every live key in ``bucket`` starting with
        ``prefix``: from the mirror when one is ready, otherwise by scanning.

        Read-your-writes: the server acknowledges a write before the mirror's
        watcher delivers it, so a read straight after this process wrote (a
        prune followed by the listing, say) waits for the mirror to reach the
        stream's last sequence. One stream-info request, no consumer, and only
        within ``READ_YOUR_WRITES_S`` of a local write.
        """
        mirror = self._mirror_for(bucket)
        if mirror is not None:
            wrote = self._last_write.get(id(bucket))
            if wrote is not None and time.monotonic() - wrote < self.READ_YOUR_WRITES_S and self._js is not None:
                try:
                    info = await self._js.stream_info(f"KV_{mirror.name}")
                    await mirror.catch_up(info.state.last_seq, self.READ_YOUR_WRITES_WAIT_S)
                except Exception:
                    logger.debug("queue: could not sync KV mirror %s before a read", mirror.name, exc_info=True)
            return list(mirror.items(prefix))
        out: list[tuple[str, bytes]] = []
        for key in await _scan_keys(bucket):
            if not key.startswith(prefix):
                continue
            try:
                entry = await bucket.get(key)
            except KeyNotFoundError:
                continue
            except Exception:
                continue
            if entry.value is not None:
                out.append((key, entry.value))
        return out

    async def purge_old_tombstones(self, older_than_s: float | None = None) -> int:
        """Remove delete markers older than ``older_than_s`` from every
        mirrored bucket. Returns how many were removed.

        A KV delete or purge leaves a marker that NATS keeps until it is
        removed explicitly, so without this every job ever run leaves one
        behind and every replay of the bucket sends them all.

        Each purge is bounded by the marker's own sequence (``seq`` is
        exclusive), so a value written to the same key after the marker can
        never be removed with it.
        """
        if self._js is None:
            return 0
        age = self.TOMBSTONE_RETENTION_S if older_than_s is None else older_than_s
        removed = 0
        for mirror in list(self._mirrors.values()):
            if not mirror.ready:
                continue
            for key, revision in mirror.tombstones_older_than(age):
                try:
                    await self._js.purge_stream(
                        f"KV_{mirror.name}",
                        seq=revision + 1,
                        subject=f"$KV.{mirror.name}.{key}",
                    )
                except Exception:
                    logger.exception("queue: could not remove delete marker for %s in %s", key, mirror.name)
                    continue
                mirror.forget_tombstone(key, revision)
                removed += 1
        if removed:
            logger.info("queue: removed %d old delete marker(s) from the KV", removed)
        return removed

    async def close(self) -> None:
        self._up = False
        for mirror in self._mirrors.values():
            await mirror.stop()
        self._mirrors = {}
        if self._nc is not None:
            await self._nc.drain()
            self._nc = None
            self._js = None
            self._kv = None
            self._registry_kv = None

    # --- plain request/reply (job grants) -----------------------------

    async def request(self, subject: str, payload: bytes, timeout: float = 10.0) -> bytes:
        """One NATS request on this connection; the reply's body. A remote worker asks for its job
        grant this way (``ada.comms.rest.remote_worker``); the reply comes back on the connection's
        inbox prefix (``QueueConfig.inbox_prefix``). Raises nats-py's errors as they are
        (``NoRespondersError``, ``TimeoutError``) so a caller can tell them apart."""
        if self._nc is None:
            raise QueueDisabled("not connected")
        msg = await self._nc.request(subject, payload, timeout=timeout)
        return msg.data

    async def subscribe(self, subject: str, *, queue: str, cb):
        """A core-NATS subscription in a queue group (the API's grant responder). Returns it, for
        ``unsubscribe()``."""
        if self._nc is None:
            raise QueueDisabled("not connected")
        return await self._nc.subscribe(subject, queue=queue, cb=cb)

    async def ensure_bucket(self, bucket: str, *, ttl_s: float | None = None):
        """A KV bucket the API owns, created when missing (``manage=True`` connections only). The
        job-grant bindings live in one, apart from the jobs bucket every worker may write."""
        if self._js is None:
            raise QueueDisabled("not connected")
        try:
            return await self._js.key_value(bucket)
        except (BucketNotFoundError, NotFoundError):
            pass
        kwargs = {"bucket": bucket, "history": 1}
        if ttl_s:
            kwargs["ttl"] = ttl_s
        try:
            return await self._js.create_key_value(**kwargs)
        except BadRequestError:
            return await self._js.key_value(bucket)

    async def purge_jobs(self, job_ids) -> int:
        """Delete still-queued work-queue messages whose body (a job_id) is in
        ``job_ids``. WORK_QUEUE retention removes a message on ack, so the stream
        only holds the un-processed backlog — the scan is over the pending jobs,
        not all history. Used to deep-clean a cancelled/deleted audit run's cells
        so the worker never pulls and (partially) processes a doomed conversion.
        Best-effort; returns the count purged."""
        ids = {j for j in (job_ids or []) if j}
        if not ids or self._js is None:
            return 0
        try:
            info = await self._js.stream_info(self._cfg.stream)
        except Exception:
            logger.exception("queue: stream_info failed during purge")
            return 0
        first = info.state.first_seq or 1
        last = info.state.last_seq or 0
        purged = 0
        for seq in range(first, last + 1):
            try:
                msg = await self._js.get_msg(self._cfg.stream, seq)
            except Exception:
                continue  # already acked/deleted — gap in the sequence
            data = getattr(msg, "data", b"") or b""
            try:
                jid = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
            except Exception:
                continue
            if jid in ids:
                try:
                    await self._js.delete_msg(self._cfg.stream, seq)
                    purged += 1
                except Exception:
                    logger.debug("queue: delete_msg failed for seq %s", seq)
        if purged:
            logger.info("queue: purged %d cancelled job message(s) from the stream", purged)
        return purged

    # --- producer side (called from API) -----------------------------

    async def enqueue(
        self,
        source_key: str,
        target_format: str = "glb",
        *,
        scope_kind: str = "shared",
        scope_id: str | None = None,
        step: int | None = None,
        field: str | None = None,
        conversion_options: dict | None = None,
        derived_key: str | None = None,
        target_capability: str | None = None,
        force_rebuild: bool = False,
        publish: bool = True,
        run_on: str | None = None,
    ) -> Job:
        # ``derived_key`` lets callers pin an explicit produced-blob
        # path. The convert flow leaves it None and lets
        # ``derived_key_for`` derive ``_derived/<src>.<fmt>``; the
        # fea_artefacts flow passes the manifest key explicitly because
        # the bake's TARGET_FORMATS has no entry for it (the bake
        # produces a tree of files, not one bytes blob).
        if derived_key is None:
            derived_key = derived_key_for(source_key, target_format, step=step, field=field)
        now = time.time()
        job = Job(
            job_id=uuid.uuid4().hex,
            source_key=source_key,
            derived_key=derived_key,
            status=JOB_STATUS_QUEUED,
            target_format=target_format,
            progress=0.0,
            stage="queued",
            created_at=now,
            updated_at=now,
            scope_kind=scope_kind,
            scope_id=scope_id,
            step=step,
            field=field,
            conversion_options=conversion_options,
            target_capability=target_capability,
            force_rebuild=force_rebuild,
            run_on=run_on,
        )
        if run_on == "browser":
            job.stage = "browser"
        # Resolve which pool should handle this job. When the caller
        # passes ``target_capability`` explicitly (admin audit form,
        # CI pipeline tagging), honour it. Otherwise look up the
        # source extension in the live worker registry: whichever
        # pool advertises this extension picks it up. Falls back to
        # ``DEFAULT_CAPABILITY`` (= base) when nothing matches —
        # which surfaces as an explicit misroute error at the worker
        # instead of stuck-pending forever, so the operator sees
        # the actual problem (unsupported file type, missing pool).
        if target_capability is None:
            target_capability = await self.resolve_capability(source_key, target_format, conversion_options)
            # Persist the resolved capability so the worker / UI can
            # show which pool a job was dispatched to without a second
            # registry lookup.
            job.target_capability = target_capability
        # Always persist before publishing so the worker (and the
        # /api/convert/{job_id} status endpoint) can read the job
        # record back from KV. Previously this _put only ran in the
        # auto-routing branch — explicit target_capability callers
        # (component_build) lost the record and the worker saw the
        # job_id from NATS but couldn't look it up.
        await self._put(job)
        # ``publish=False`` hands the caller the persisted Job without letting a
        # worker see it yet, so the caller can write its audit row first.
        if publish:
            await self.publish(job)
        return job

    async def publish(self, job: Job) -> None:
        """Hand an already-persisted job to its pool's subject.

        Split out of :meth:`enqueue` so a caller that ALSO records the job in
        Postgres can insert that row BEFORE any worker can see the message. The
        worker's audit writes are ``UPDATE audit_log ... WHERE job_id = $1``
        (:func:`db.mark_audit_running`, :func:`db.update_audit_by_job`) with no
        upsert — they silently affect zero rows when the row is not there yet.
        A job the worker finishes in tens of milliseconds (a ``plugin_job``, or
        anything hitting the cached-derived-blob short circuit) can outrun the
        API's INSERT, and the row is then created as ``queued`` and stays there
        forever: no message left in the work queue, and the KV entry gone once
        the terminal-status cleanup sweep runs.
        """
        # Normalised HERE rather than at each producer. `target_capability` is
        # set from a dozen places — the plugin route, the audit dispatcher, a
        # detailing spec, a procedural engine lookup, a manifest — and several
        # of them pass a value straight through from a worker's advertisement.
        # The worker derives its subscription subject through the same function,
        # so converging here is what guarantees the two agree no matter which
        # producer built the job. Doing it per-producer would mean the next one
        # added is a silent delivery failure nobody notices.
        cap = capability_token(job.target_capability) or self.DEFAULT_CAPABILITY
        subject = f"{self._cfg.subject}.{cap}"
        await self._js.publish(subject, job.job_id.encode("utf-8"))

    async def resolve_capability(
        self,
        source_key: str,
        target_format: str = "glb",
        conversion_options: dict | None = None,
    ) -> str:
        """The capability pool a job with no explicit ``target_capability`` routes to.

        Public so the worker-access gate in ``QueueJobTransport.submit`` judges the
        SAME pool :meth:`enqueue` will dispatch to — a user granted only ``abaqus``
        must be let through for an ``.odb`` bake, which arrives with no capability.
        """
        # A STEP→GLB job pinned to a specific engine routes to a pool that ADVERTISES that engine
        # (capability gating makes that truthful); otherwise route by source extension as before.
        requested_engine = None
        if target_format == "glb" and conversion_options:
            requested_engine = conversion_options.get("step_glb_pipeline")
        return await self._capability_for_ext(source_key, requested_engine)

    async def _capability_for_ext(self, source_key: str, engine: str | None = None) -> str:
        """Look up the capability tag of the online worker pool that should handle this job.

        Routes to the first online pool whose advertised ``source_exts`` includes the source's suffix
        (a solver's result suffix → its capability pool). When ``engine`` is given (a STEP→GLB job pinned to a specific
        tessellation engine), PREFER a pool that also advertises that engine in its conversion matrix
        — so an ``adacpp-native`` job lands on a pool that actually has adacpp — and fall back to any
        ext-capable pool (the worker's own engine fallback chain then applies) rather than stranding it.

        Falls back to :data:`DEFAULT_CAPABILITY` when no online worker advertises the extension. The
        worker-side misroute guard catches that case and writes an explicit error so the operator sees
        what's wrong instead of a silently-stuck job.
        """
        import pathlib

        ext = pathlib.PurePosixPath(source_key).suffix.lower()
        try:
            workers = await self.list_workers()
        except Exception:
            return self.DEFAULT_CAPABILITY
        # ``list_workers`` returns the raw registry entries, which carry a
        # ``last_heartbeat`` timestamp but NO ``online`` key — that boolean is
        # derived downstream (the admin endpoint annotates it for the UI). So we
        # must compute staleness here too; reading ``w["online"]`` directly would
        # be falsy for EVERY worker and silently route every job to the default
        # pool (the ``.odb`` → base misroute bug). Mirror the admin endpoint's
        # 60s threshold via the shared :data:`WORKER_STALE_AFTER_S`.
        now = time.time()
        ext_cap: str | None = None  # first ext-capable pool — fallback when no pool has the engine
        for w in workers:
            hb = w.get("last_heartbeat")
            if not (isinstance(hb, (int, float)) and (now - hb) <= self.WORKER_STALE_AFTER_S):
                continue
            if not any(isinstance(s, str) and s.strip().lower() == ext for s in (w.get("source_exts") or [])):
                continue
            cap = self.DEFAULT_CAPABILITY
            for c in w.get("capabilities") or []:
                if isinstance(c, str) and c.strip():
                    cap = c.strip().lower()
                    break
            if ext_cap is None:
                ext_cap = cap
            # No engine pinned → the first ext-capable pool wins (unchanged behaviour). Engine pinned →
            # only accept a pool whose matrix advertises that engine for this source.
            if engine is None or _worker_advertises_engine(w, ext, engine):
                return cap
        return ext_cap or self.DEFAULT_CAPABILITY

    async def get(self, job_id: str) -> Job | None:
        try:
            entry = await self._kv.get(job_id)
        except KeyNotFoundError:
            return None
        except BucketNotFoundError:
            return None
        return Job.from_json(entry.value)

    #: How long a plain :meth:`update` keeps retrying a record others keep changing, and the
    #: jittered pause between tries, before it writes unconditionally.
    _UPDATE_BUDGET_S = 10.0
    _UPDATE_BACKOFF_S = (0.005, 0.05)
    #: Rounds of compare-and-set tries after the budget, before the write is forced.
    _UPDATE_FINAL_ROUNDS = 20

    async def update(self, job_id: str, **fields) -> Job | None:
        """Merge ``fields`` into the job, as a compare-and-set (:meth:`update_if`) so a write racing
        another writer (a lease refresh, a deferred-delivery count) re-reads instead of putting back
        stale values. None when there is no such job.

        Unlike :meth:`update_if`, this never silently loses its write. Its ~170 callers ignore the
        return value and many write a final state (``done`` / ``error`` with the result); a dropped
        one leaves the job running for ever. So a lost race is retried with a short jittered
        backoff for up to ``_UPDATE_BUDGET_S``, and if the record is still contended by then the
        fields are retried as a compare-and-set for further rounds (so a cancel cannot be overwritten) and
        only then written unconditionally (a WARNING says so): a stale ``lease_at`` is a lesser
        harm than a lost outcome. An exception was not chosen because the worker's own error path
        records its failure through this same method, so raising here would only lose that write
        one level up."""

        def apply(job: Job) -> None:
            changes = fields
            if (
                job.status == JOB_STATUS_CANCELLED
                and changes.get("status", JOB_STATUS_CANCELLED) != JOB_STATUS_CANCELLED
            ):
                # A cancel stays a cancel: a worker that had not seen it yet must not report the job
                # done (or failed) over it. Its progress still lands.
                changes = {k: v for k, v in changes.items() if k not in ("status", "error")}
            for k, v in changes.items():
                setattr(job, k, v)

        deadline = time.monotonic() + self._UPDATE_BUDGET_S
        while True:
            try:
                return await self._cas(job_id, lambda j: True, apply, {}, self._CAS_ATTEMPTS)
            except _CasExhausted:
                if time.monotonic() >= deadline:
                    break
                await asyncio.sleep(random.uniform(*self._UPDATE_BACKOFF_S))
        logger.warning(
            "queue: update of job %s still conflicting after %.0fs; retrying it as a compare-and-set",
            job_id,
            self._UPDATE_BUDGET_S,
        )
        # The write stays conditional on the revision: a cancel landing between our read and our put
        # would otherwise be overwritten by the stale record. Only when even this bounded final loop
        # keeps losing is the write forced, so a final state is never silently lost.
        for _ in range(self._UPDATE_FINAL_ROUNDS):
            try:
                return await self._cas(job_id, lambda j: True, apply, {}, self._CAS_ATTEMPTS)
            except _CasExhausted:
                await asyncio.sleep(random.uniform(*self._UPDATE_BACKOFF_S))
        logger.warning("queue: update of job %s still conflicting; writing it unconditionally", job_id)
        job = await self.get(job_id)
        if job is None:
            return None
        apply(job)
        job.updated_at = time.time()
        await self._put(job)
        return job

    async def _put(self, job: Job) -> None:
        self._wrote(self._kv)
        await self._kv.put(job.job_id, job.to_json())

    #: Attempts of a compare-and-set write before it gives up on a record others keep changing.
    _CAS_ATTEMPTS = 8

    async def update_if(
        self,
        job_id: str,
        when: Callable[[Job], bool],
        *,
        apply: Callable[[Job], None] | None = None,
        **fields,
    ) -> Job | None:
        """``update``, as a COMPARE-AND-SET on the record's KV revision: the fields are written only
        if ``when(job)`` holds for the record as it is at the moment of writing. A write that lost a
        race to another writer re-reads and decides again, so a stale decision -- say, a late
        redelivery's "give up on this job" -- can never land over a newer state (a ``done``).
        ``apply(job)`` changes the record from what it holds (a counter), after ``fields``.
        Returns the written job, or None when there is no such job or ``when`` said no."""
        try:
            return await self._cas(job_id, when, apply, fields, self._CAS_ATTEMPTS)
        except _CasExhausted:
            logger.warning(
                "queue: gave up a compare-and-set write of job %s after %d tries", job_id, self._CAS_ATTEMPTS
            )
            return None

    async def _cas(
        self,
        job_id: str,
        when: Callable[[Job], bool],
        apply: Callable[[Job], None] | None,
        fields: dict,
        attempts: int,
    ) -> Job | None:
        """The compare-and-set loop. Raises ``_CasExhausted`` when every try lost its race."""
        for _ in range(attempts):
            try:
                entry = await self._kv.get(job_id)
            except (KeyNotFoundError, BucketNotFoundError):
                return None
            if entry.value is None:
                return None
            job = Job.from_json(entry.value)
            if not when(job):
                return None
            for k, v in fields.items():
                setattr(job, k, v)
            if apply is not None:
                apply(job)
            job.updated_at = time.time()
            self._wrote(self._kv)
            try:
                await self._kv.update(job_id, job.to_json(), last=entry.revision)
            except KeyWrongLastSequenceError:
                continue  # someone wrote in between: look again
            return job
        raise _CasExhausted

    async def update_unless_terminal(self, job_id: str, **fields) -> Job | None:
        """``update`` unless the job already ended (``done`` / ``error`` / ``cancelled``), as a
        compare-and-set (:meth:`update_if`). None when it had ended, or does not exist."""
        return await self.update_if(job_id, lambda j: j.status not in self._TERMINAL_STATUSES, **fields)

    async def update_progress(self, job_id: str, stage: str, progress: float) -> bool:
        """A running job's stage and progress, as a compare-and-set (:meth:`update_if`).

        NOT a plain :meth:`update`: that reads the record and writes the whole of it back, so a
        progress write racing another writer put back what it had read -- a lease the worker had
        just refreshed (``lease_at``), a deferred delivery just counted (``deferred_deliveries``)
        -- and a chatty job lost exactly the fields that keep its own redeliveries from being
        counted as attempts. Never moves a finished job; on one the poison-pill guard wrote off
        (:func:`is_poison_aborted`) it only stamps ``updated_at``, which is how a reader can see
        that the work is in fact still going. False when nothing was written."""

        def apply(j: Job) -> None:
            if j.status not in self._TERMINAL_STATUSES:
                j.stage, j.progress = stage, progress

        job = await self.update_if(
            job_id, lambda j: j.status not in self._TERMINAL_STATUSES or is_poison_aborted(j), apply=apply
        )
        return job is not None

    async def finish(self, job_id: str, **fields) -> Job | None:
        """The work's own final outcome (``done`` with its result, usually), as a compare-and-set:
        written unless the job already ended -- except over the poison-pill guard's write-off
        (:func:`is_poison_aborted`), which the work's real outcome replaces. None when not written."""
        return await self.update_if(
            job_id, lambda j: j.status not in self._TERMINAL_STATUSES or is_poison_aborted(j), **fields
        )

    async def refresh_lease(self, job_id: str, owner: str) -> bool:
        """Stamp ``lease_at`` of a job ``owner`` is running (compare-and-set: never over a status
        another writer set meanwhile). False when the job is no longer running under ``owner``."""
        job = await self.update_if(
            job_id, lambda j: j.status == JOB_STATUS_RUNNING and j.lease_owner == owner, lease_at=time.time()
        )
        return job is not None

    # Terminal statuses whose KV entry is disposable once the client has had a
    # chance to read the final state. The durable record lives in Postgres
    # (audit_log / audit runs) and S3 (derived blobs, profiles) — the KV is only
    # a transient progress cache for in-flight polling.
    _TERMINAL_STATUSES = frozenset({JOB_STATUS_DONE, JOB_STATUS_ERROR, JOB_STATUS_CANCELLED})

    async def purge_job(self, job_id: str) -> bool:
        """Drop one job's KV entry outright. Returns False if there was none.

        For a job that will never reach a terminal state on its own -- queued
        against a capability no live worker serves, so nothing ever pulls it
        and ``purge_completed_jobs`` (terminal statuses only) never sweeps it.
        Such an entry sits in the bucket forever, is replayed by every registry
        scan, and shows in the admin panel as work still pending.

        PURGE, not update: an update leaves the entry to be swept later on a
        grace timer that only applies to terminal rows, which is how these
        accumulated in the first place. Postgres keeps the durable record
        (``audit_log`` says cancelled), so nothing is lost with the entry.
        """
        if self._kv is None:
            return False
        try:
            self._wrote(self._kv)
            await self._kv.purge(job_id)
            return True
        except KeyNotFoundError:
            return False
        except BucketNotFoundError:
            return False

    async def purge_completed_jobs(self, grace_s: float = 600.0) -> int:
        """Drop KV entries for jobs that reached a terminal state more than
        ``grace_s`` ago, so the bucket stays small and ``keys()`` scans stay
        cheap. Without this, completed job-status entries accumulated forever
        (observed: 47k entries), turning every registry scan into a full-bucket
        replay that hammered NATS. ``__meta_*`` keys are never touched."""
        if self._kv is None:
            return 0
        try:
            items = await self._bucket_items(self._kv)
        except (BucketNotFoundError, Exception):
            return 0
        cutoff = time.time() - grace_s
        purged = 0
        for key, value in items:
            if key.startswith(self._META_KEY_PREFIX):
                continue
            try:
                job = Job.from_json(value)
            except Exception:
                continue
            if job.status in self._TERMINAL_STATUSES and (job.updated_at or 0.0) < cutoff:
                try:
                    self._wrote(self._kv)
                    await self._kv.purge(key)
                    purged += 1
                except Exception:
                    pass
        if purged:
            logger.info("queue: purged %d completed job entr(ies) from the KV", purged)
        return purged

    # --- meta-state helpers ------------------------------------------
    #
    # The shared KV bucket also holds small operational metadata under
    # an ``__meta:`` prefix that can't collide with uuid.hex-shaped job
    # IDs. Used today for the worker pod self-reporting its image tag
    # so the viewer's /api/config can surface it.

    _META_KEY_PREFIX = "__meta_"

    async def set_meta(self, key: str, value: str) -> None:
        if self._kv is None:
            return
        self._wrote(self._kv)
        await self._kv.put(f"{self._META_KEY_PREFIX}{key}", value.encode("utf-8"))

    async def get_meta(self, key: str) -> str | None:
        if self._kv is None:
            return None
        try:
            entry = await self._kv.get(f"{self._META_KEY_PREFIX}{key}")
        except KeyNotFoundError:
            return None
        except BucketNotFoundError:
            return None
        if entry.value is None:
            return None
        return entry.value.decode("utf-8", errors="replace")

    # --- compression sweep state -------------------------------------
    #
    # One entry per scope under ``__meta_compress_sweep_<slug>``.
    # Survives a viewer pod restart so a new session can see an
    # in-flight sweep that was started elsewhere. State is a small
    # JSON blob; mutations are read-modify-write at low frequency
    # (per-file completion) so the race window is acceptable.
    #
    # NATS KV restricts key characters to ``[A-Za-z0-9_=./-]`` — so
    # scope labels containing ``:`` (``user:me``, ``project:<uuid>``)
    # need slugification before they're safe to use as the key tail.
    # The original label is stored inside the JSON payload so reads
    # return the same shape regardless of slugging.

    _COMPRESS_SWEEP_KEY_PREFIX = "__meta_compress_sweep_"

    @staticmethod
    def _slugify_scope(scope_label: str) -> str:
        # ``:`` -> ``__`` is reversible *by convention* (no normal scope
        # label uses double-underscores) but reverse-mapping isn't
        # needed at read time — the canonical label lives inside the
        # JSON payload.
        return scope_label.replace(":", "__")

    async def set_compress_sweep_state(self, scope_label: str, state: dict) -> None:
        if self._kv is None:
            return
        payload = dict(state)
        payload["scope"] = scope_label
        key = f"{self._COMPRESS_SWEEP_KEY_PREFIX}{self._slugify_scope(scope_label)}"
        self._wrote(self._kv)
        await self._kv.put(key, json.dumps(payload).encode("utf-8"))

    async def get_compress_sweep_state(self, scope_label: str) -> dict | None:
        if self._kv is None:
            return None
        key = f"{self._COMPRESS_SWEEP_KEY_PREFIX}{self._slugify_scope(scope_label)}"
        try:
            entry = await self._kv.get(key)
        except KeyNotFoundError:
            return None
        if entry.value is None:
            return None
        try:
            return json.loads(entry.value.decode("utf-8", errors="replace"))
        except ValueError:
            return None

    async def list_compress_sweep_states(self) -> dict[str, dict]:
        """Return ``{scope_label: state}`` for every recorded sweep.

        Uses the ``scope`` field inside each entry's JSON payload as
        the dict key — the KV key is slugified (``:`` -> ``__``) but
        the payload preserves the original label so callers see
        ``user:me`` / ``project:<uuid>`` round-trip intact.
        """
        if self._kv is None:
            return {}
        try:
            items = await self._bucket_items(self._kv, self._COMPRESS_SWEEP_KEY_PREFIX)
        except (BucketNotFoundError, Exception):
            return {}
        out: dict[str, dict] = {}
        for key, value in items:
            try:
                payload = json.loads(value.decode("utf-8", errors="replace"))
            except ValueError:
                continue
            if not isinstance(payload, dict):
                continue
            # Prefer the canonical scope from the payload; fall back to
            # the un-slugged key tail for forward compat with entries
            # written before this field existed.
            label = payload.get("scope") or key[len(self._COMPRESS_SWEEP_KEY_PREFIX) :]
            out[label] = payload
        return out

    # --- worker registry ---------------------------------------------
    #
    # Each running worker self-registers a small JSON blob under
    # ``__meta_worker:<worker_id>`` and refreshes it on a heartbeat.
    # The admin panel reads the whole set via ``list_workers``. Keys
    # are flat (no slashes) since NATS KV doesn't permit ``:`` in keys
    # — we use a hyphen-shaped worker id and rely on the meta prefix
    # for namespacing.

    _WORKER_KEY_PREFIX = "__meta_worker__"

    async def register_worker(self, worker_id: str, info: dict) -> None:
        """Write/refresh the worker entry. Idempotent — workers call
        this on startup and again on each heartbeat tick.

        Writes to the registry bucket, which is the jobs bucket unless
        ``registry_kv_bucket`` split it out. The key keeps its
        ``__meta_worker__`` prefix in both modes: it costs nothing, it keeps one
        code path, and it means a deployment can copy rows between buckets
        during a changeover without rewriting keys.
        """
        bucket = self._registry_bucket_handle
        if bucket is None:
            return
        key = f"{self._WORKER_KEY_PREFIX}{worker_id}"
        payload = json.dumps(info).encode("utf-8")
        self._wrote(bucket)
        try:
            await bucket.put(key, payload)
        except MaxPayloadError:
            # Name the actual number, not just "too big": this is the exact support ticket a
            # 801 kB ``procedural_template_specs`` field once caused (the heartbeat row went
            # over the server's default 1 MB max_payload and the worker never showed online).
            # ``worker/registration.py`` keeps that one field small now, but the next
            # advertised field someone adds unbounded hits this same wall, and this is the log
            # line that says so instead of a bare "registration failed".
            logger.error(
                "queue: registration row for worker %s is %d bytes, over the server's "
                "max_payload of %d bytes -- some advertised field grew too large, so this "
                "worker will not show as online until it shrinks",
                worker_id,
                len(payload),
                self.max_payload,
            )
            raise

    async def unregister_worker(self, worker_id: str) -> None:
        """Drop the worker entry. Best-effort — called from the worker's
        shutdown path. If it fails the entry will go stale within one
        heartbeat-staleness window, which the admin panel filters out."""
        key = f"{self._WORKER_KEY_PREFIX}{worker_id}"
        bucket = self._registry_bucket_handle
        if bucket is not None:
            try:
                self._wrote(bucket)
                await bucket.delete(key)
            except KeyNotFoundError:
                pass
        # A row this worker wrote before the registry moved buckets. Deleting it
        # is what stops a shut-down worker lingering in the listing for the full
        # prune horizon, and it is why ``list_workers`` can stop reading the old
        # bucket once no such rows come back. Broad except: a narrowed
        # credential may no longer be allowed to touch the jobs bucket's
        # registry rows at all, and that is not a shutdown failure.
        if self.registry_is_separate and self._kv is not None:
            try:
                self._wrote(self._kv)
                await self._kv.delete(key)
            except Exception:
                pass

    async def list_workers(self) -> list[dict]:
        """Return every worker entry. Each row carries whatever the
        worker last wrote — image_tag, capabilities, started_at,
        last_heartbeat — plus the id derived from the KV key.

        Staleness filtering is the caller's concern: this method just
        snapshots the bucket.

        Reads the OLD bucket too while the registry is split out, so that
        turning ``registry_kv_bucket`` on does not empty the admin panel — and
        with it ``/api/plugins`` and extension-based routing — for every worker
        that has not restarted onto the new bucket yet. A row in the dedicated
        bucket wins over a same-id row in the jobs bucket: that is the worker
        that has already moved, so its entry is the fresher one.
        """
        rows: dict[str, dict] = {}
        # Old bucket first, so the dedicated bucket's rows overwrite it.
        buckets = []
        if self.registry_is_separate and self._kv is not None:
            buckets.append(self._kv)
        handle = self._registry_bucket_handle
        if handle is not None:
            buckets.append(handle)
        for bucket in buckets:
            for worker_id, info in await self._read_worker_rows(bucket):
                rows[worker_id] = info
        return list(rows.values())

    async def _read_worker_rows(self, bucket) -> list[tuple[str, dict]]:
        """``(worker_id, entry)`` for every registry row in one KV bucket."""
        try:
            items = await self._bucket_items(bucket, self._WORKER_KEY_PREFIX)
        except (BucketNotFoundError, Exception):
            return []
        out: list[tuple[str, dict]] = []
        for key, value in items:
            try:
                info = json.loads(value.decode("utf-8", errors="replace"))
            except (ValueError, AttributeError):
                continue
            if not isinstance(info, dict):
                continue
            worker_id = key[len(self._WORKER_KEY_PREFIX) :]
            info["worker_id"] = worker_id
            out.append((worker_id, info))
        return out

    # Hard-prune horizon for dead worker entries — much longer than the ``WORKER_STALE_AFTER_S``
    # online window used for routing/UI. A pod that crashes or scales down can leave its registry
    # entry behind (``unregister_worker`` is best-effort); without pruning these accumulate and
    # pollute the capability union, so we drop entries unseen for 2 days.
    WORKER_PRUNE_AFTER_S = 2 * 24 * 3600

    async def prune_stale_workers(self, max_age_s: float | None = None) -> int:
        """Delete worker registry entries whose ``last_heartbeat`` is older than ``max_age_s`` (default
        :data:`WORKER_PRUNE_AFTER_S`, 2 days). Entries with a missing/garbage heartbeat are pruned too
        (they can never be online). Returns the number removed."""
        if self._kv is None:
            return 0
        cutoff = time.time() - (max_age_s if max_age_s is not None else self.WORKER_PRUNE_AFTER_S)
        pruned = 0
        for w in await self.list_workers():
            hb = w.get("last_heartbeat")
            if isinstance(hb, (int, float)) and hb >= cutoff:
                continue
            wid = w.get("worker_id")
            if wid:
                await self.unregister_worker(wid)
                pruned += 1
        return pruned

    # --- procedural template doc store --------------------------------
    #
    # A worker's heartbeat advertises each procedural template as {slug, name, engine,
    # doc_ref} (``worker/registration.py``) rather than carrying its full ``doc`` inline --
    # a plugin registering many sizeable templates otherwise pushes the registration row
    # past the server's max_payload (see ``register_worker`` above). The doc itself is
    # stored once per CONTENT, under the sha256 of its canonical JSON
    # (:func:`template_doc_ref`), in the registry bucket -- the same one ``register_worker``
    # writes rows to -- so identical docs from several workers, or repeated heartbeats of the
    # same worker, share one key, and a changed doc gets a new one.
    #
    # No TTL/max_age applies to either KV bucket this queue creates (see ``connect``'s
    # ``create_key_value`` calls), and ``purge_completed_jobs`` only ever touches job
    # records -- so once stored, a doc stays readable for the life of the bucket, with no
    # expiry for a live worker's advertisement to race.

    _TEMPLATE_DOC_KEY_PREFIX = "__meta_template_doc__"
    #: Headroom below ``max_payload`` left for the KV publish's own framing (subject,
    #: headers): a doc serialized to exactly ``max_payload`` bytes would still be refused
    #: once wrapped in the ``$KV.<bucket>.<key>`` message that carries it.
    _TEMPLATE_DOC_HEADROOM_BYTES = 4096

    async def put_template_doc(self, doc_hash: str, doc: dict) -> bool:
        """Store ``doc`` under its content hash ``doc_hash`` (:func:`template_doc_ref`) in the
        registry bucket. Idempotent and safe to call repeatedly with the SAME content -- a
        slow re-affirmation, several workers advertising the same template -- since it writes
        the same key every time.

        Returns False when there is no registry bucket to write to, or the write itself
        failed (logged, non-fatal: the caller still advertises the ref, and a later
        successful write of the same content -- this worker's or another's -- makes it
        resolvable). Raises :class:`TemplateDocTooLarge` when the doc alone cannot fit one KV
        value -- the caller's (``worker/registration.py``) to catch and act on; this method
        does not decide what happens to a template that does not fit.
        """
        bucket = self._registry_bucket_handle
        if bucket is None:
            return False
        payload = _canonical_json_bytes(doc)
        limit = self.max_payload - self._TEMPLATE_DOC_HEADROOM_BYTES
        if len(payload) > limit:
            raise TemplateDocTooLarge(len(payload), limit)
        self._template_doc_cache[doc_hash] = doc
        key = f"{self._TEMPLATE_DOC_KEY_PREFIX}{doc_hash}"
        try:
            self._wrote(bucket)
            await bucket.put(key, payload)
        except Exception:
            logger.exception("queue: could not store template doc %s", doc_hash)
            return False
        return True

    async def get_template_doc(self, doc_hash: str) -> dict | None:
        """The doc :meth:`put_template_doc` stored under ``doc_hash``, served from this
        process's cache once seen (a busy ``/procedural-templates`` poll then resolves every
        ref it has already seen without a KV round trip). ``None`` when there is no registry
        bucket, the key does not exist (a stale or never-written ref), or the stored value is
        not a JSON object -- the caller (``routes/procedural_models.py``) reads that as
        "unresolvable", logs it, and leaves the template out rather than failing the request.
        """
        cached = self._template_doc_cache.get(doc_hash)
        if cached is not None:
            return cached
        bucket = self._registry_bucket_handle
        if bucket is None:
            return None
        key = f"{self._TEMPLATE_DOC_KEY_PREFIX}{doc_hash}"
        try:
            entry = await bucket.get(key)
        except (KeyNotFoundError, BucketNotFoundError):
            return None
        except Exception:
            logger.exception("queue: could not read template doc %s", doc_hash)
            return None
        if entry.value is None:
            return None
        try:
            doc = json.loads(entry.value.decode("utf-8"))
        except ValueError:
            return None
        if not isinstance(doc, dict):
            return None
        self._template_doc_cache[doc_hash] = doc
        return doc

    # --- consumer side (called from worker) --------------------------

    # ack_wait is the window after which JetStream redelivers an un-acked
    # message — i.e. how long a *dead* worker's job sits stuck before retry.
    # It used to be 30 min so a long bake wouldn't be redelivered mid-run, but
    # that also meant an OOM-killed pod left its job stuck for 30 min × up to
    # MAX_DELIVERIES (~80 min observed). The worker now refreshes the deadline
    # with ``msg.in_progress()`` every IN_PROGRESS_REFRESH_SECONDS, so a healthy
    # long job keeps its lease indefinitely and ack_wait only governs how fast a
    # *crashed* worker is detected. Keep it a few minutes: long enough to absorb
    # a brief event-loop stall, short enough that a poison/OOM job dead-letters
    # in minutes. Must be comfortably larger than the worker's refresh cadence.
    #
    # A POOL MAY SET ITS OWN (``ack_wait_s``; the worker reads ``ADA_WORKER_ACK_WAIT_S``, see
    # ``worker.pools.ack_wait_seconds``). For a long-running pool -- an external provider's
    # multi-hour exports on a few licensed seats -- 15-30 min is recommended: one missed refresh or
    # a short connection drop then no longer lapses the lease and queues a redelivery of a job that
    # is still running. The 30 s in_progress refresh stays as it is; a dead worker's job is then
    # retried after that longer window instead of ~3 min.
    _ACK_WAIT_SECONDS = 3 * 60

    async def pull_subscribe(self, capability: str | None = None, *, ack_wait_s: float | None = None):
        """Create a per-pool durable pull-subscriber on the work-queue stream.

        Each worker pool subscribes to ONE capability subject suffix
        (default ``"base"``). The durable name embeds the capability
        so each pool gets its own cursor and JetStream's subject
        filter ensures a pod only ever pulls messages tagged for its
        pool. Replaces the previous shared-consumer design that
        forced every worker to NAK messages from other pools — that
        NAK loop burned the per-message delivery budget and surfaced
        as ``worker exceeded 3 delivery attempts`` errors on perfectly
        valid jobs (see the internal notes).

        Idempotent: ``pull_subscribe`` matches an existing durable by
        name if the config is compatible, so multiple pods in the
        same pool share one cursor.

        ``ack_wait_s``: this pool's own lease window (None: the default). A durable consumer
        that already exists keeps the config it was created with, so an EXPLICIT ``ack_wait_s``
        that differs from it is applied to it here (``ack_wait`` is editable on a live consumer).
        The default never overrides an existing consumer -- pods of one pool that disagree would
        otherwise flip it back and forth -- so to go back, set the default (180) explicitly.
        """
        cap = (capability or self.DEFAULT_CAPABILITY).strip().lower()
        filter_subject = f"{self._cfg.subject}.{cap}"
        durable = f"{self._cfg.durable}-{cap}"
        ack_wait = float(ack_wait_s) if ack_wait_s else float(self._ACK_WAIT_SECONDS)
        if ack_wait_s:
            await self._apply_ack_wait(durable, ack_wait)
        return await self._js.pull_subscribe(
            subject=filter_subject,
            durable=durable,
            config=ConsumerConfig(
                ack_wait=ack_wait,
                filter_subject=filter_subject,
            ),
        )

    async def _apply_ack_wait(self, durable: str, ack_wait: float) -> None:
        """Bring an EXISTING durable consumer's ``ack_wait`` to ``ack_wait`` seconds. Nothing to do
        when it does not exist yet (``pull_subscribe`` creates it with the value) or already has it.
        A refusal (a credential without consumer-create rights) is logged with the manual step."""
        try:
            info = await self._js.consumer_info(self._cfg.stream, durable)
        except NotFoundError:
            return
        except Exception as exc:  # noqa: BLE001 - the subscribe below still works, on the old window
            logger.warning("queue: could not read consumer %s to set its ack_wait: %s", durable, exc)
            return
        config = info.config
        if config.ack_wait is not None and abs(float(config.ack_wait) - ack_wait) < 1.0:
            return
        before = config.ack_wait
        config.ack_wait = ack_wait
        try:
            await self._js.add_consumer(self._cfg.stream, config=config)
        except Exception as exc:  # noqa: BLE001 - see the log line for the manual step
            logger.warning(
                "queue: could not change consumer %s's ack_wait from %ss to %ss (%s); set it by hand: "
                "nats consumer edit %s %s --wait %ds",
                durable,
                before,
                ack_wait,
                exc,
                self._cfg.stream,
                durable,
                int(ack_wait),
            )
            return
        logger.info("queue: consumer %s ack_wait %ss -> %ss", durable, before, ack_wait)

    async def pending_pools(self) -> dict[str, int] | None:
        """Messages held in the stream per pool, ``{capability token: count}``, in ONE request.

        Takes no lease and fetches nothing: it is ``STREAM.INFO`` with a subject filter, which
        the server answers from its per-subject index. A work-queue stream removes a message on
        ack, so a count covers messages waiting AND messages another worker is running -- the
        caller treats a non-zero count as "worth a fetch", never as "a fetch will return one".

        None when it cannot be asked: a credential without the stream-info permission (see
        deploy/worker-trust.md), an older server, a dropped connection. The worker then polls its
        pools in turn as it did before this existed.
        """
        if self._js is None:
            return None
        prefix = f"{self._cfg.subject}."
        try:
            info = await self._js.stream_info(self._cfg.stream, subjects_filter=f"{prefix}>")
        except Exception as exc:  # noqa: BLE001 - any failure means "cannot ask", not a fault
            logger.debug("queue: stream_info with a subject filter failed: %s", exc)
            return None
        subjects = getattr(getattr(info, "state", None), "subjects", None) or {}
        return {s[len(prefix) :]: int(n) for s, n in subjects.items() if s.startswith(prefix) and n}


async def write_progress(queue, job_id: str, stage: str, progress: float) -> None:
    """A running job's stage and progress: compare-and-set on a :class:`JobQueue`
    (:meth:`JobQueue.update_progress` -- a plain read-then-write would put back a lease refresh or a
    deferred-delivery count another writer had just made), a plain write on any other queue (a
    queue-less server's job process, the only writer of its job)."""
    if isinstance(queue, JobQueue):
        await queue.update_progress(job_id, stage, progress)
        return
    await queue.update(job_id, stage=stage, progress=progress)


async def write_finished(queue, job_id: str, **fields) -> bool:
    """The work's own final outcome (``done`` with its result): compare-and-set on a
    :class:`JobQueue` (:meth:`JobQueue.finish`: never over a job that already ended, except over the
    poison-pill guard's write-off, which a finished run replaces), a plain write on any other queue.
    True when written."""
    if isinstance(queue, JobQueue):
        return await queue.finish(job_id, **fields) is not None
    await queue.update(job_id, **fields)
    return True


__all__ = [
    "Job",
    "JobQueue",
    "QueueDisabled",
    "TemplateDocTooLarge",
    "capability_token",
    "is_poison_aborted",
    "template_doc_ref",
    "write_finished",
    "write_progress",
    "MAX_CAPABILITY_TOKEN_LEN",
    "JOB_STATUS_QUEUED",
    "JOB_STATUS_RUNNING",
    "JOB_STATUS_DONE",
    "JOB_STATUS_ERROR",
    "POISON_ERROR_PREFIX",
    "POISON_STAGE",
]
