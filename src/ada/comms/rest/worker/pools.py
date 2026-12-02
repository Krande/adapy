"""Capability pools and scheduling policy: which pools this worker advertises/subscribes to,
fetch cadence and the round-robin cursor.
"""

from __future__ import annotations

import asyncio
import os
import time
from collections.abc import Awaitable

from ada.config import logger

from ..queue import capability_token

# How long the pull-subscriber waits per fetch round before re-issuing.
# Short enough to react to shutdown; long enough not to spam NATS.
FETCH_TIMEOUT = 5.0


# Workers fetch one message at a time — conversions are heavy and we
# don't want to hold a batch of acks open during a long-running job.
FETCH_BATCH = 1


# Maximum delivery attempts per job before we permanently mark it
# error and ack. Catches "poison pill" jobs whose conversion crashes
# the worker process (OS-level malloc / segfault) — the message gets
# redelivered each time without ever being acked, infinite-looping.
# After this many tries the worker stops attempting and acks so the
# message leaves the stream.
MAX_DELIVERIES = 3


# How many jobs in a row one pool may serve before the round-robin cursor moves
# on regardless.
#
# WHY THIS EXISTS. The pools are polled one at a time with a blocking fetch, so
# a worker serving N capabilities walks N-1 empty pools between consecutive jobs
# from the one pool that is busy — at ``_per_fetch_timeout`` each. On a combined
# worker (6 capabilities) that is ~2.1s of dead time per job: measured on a
# 907-cell sweep it was 20 minutes of a 69-minute run, and the run had been 40
# minutes on a single-pool image. Cell durations were unchanged; the pool was
# simply idle 39% of the time.
#
# Staying on a pool that just produced work removes that walk. The cap is what
# keeps it fair: without it a permanently-busy pool would starve every other
# capability this worker advertises, which is worse than the latency it fixes.
# At the default, another pool waits at most this many jobs plus one cycle.
#
# 0 or 1 restores the strict round-robin.
POOL_STREAK_LIMIT = max(1, int(os.environ.get("ADA_WORKER_POOL_STREAK_LIMIT", "8") or 8))


# While a job runs we refresh the JetStream ack deadline with
# ``msg.in_progress()`` on this cadence. A live worker keeps extending its
# lease; the moment it dies (OOM-killed pod, node failure, crash) the refreshes
# stop and JetStream redelivers within ~one ack_wait (see queue._ACK_WAIT_SECONDS)
# instead of the old fixed 30 min — so a poison/OOM job is detected and
# dead-lettered (MAX_DELIVERIES) in minutes, not ~80. Must be comfortably shorter
# than ack_wait; the conversion runs in a child process so the parent event loop
# stays free to fire these.
IN_PROGRESS_REFRESH_SECONDS = 30

# A job record ``running`` under another delivery whose ``lease_at`` is younger than this is being
# run right now (that delivery refreshes it every IN_PROGRESS_REFRESH_SECONDS): a redelivery of it
# is a duplicate and is dropped. Older means its runner is gone, and the redelivery runs it again.
LEASE_FRESH_SECONDS = 3 * IN_PROGRESS_REFRESH_SECONDS

# The smallest ack_wait a pool may set: comfortably above the refresh cadence.
MIN_ACK_WAIT_SECONDS = 3 * IN_PROGRESS_REFRESH_SECONDS


def ack_wait_seconds(capability: str, environ: dict[str, str] | None = None) -> float | None:
    """A pool's own JetStream lease window (``JobQueue.pull_subscribe``'s ``ack_wait_s``), or None
    for the default. ``ADA_WORKER_ACK_WAIT_S`` is either one number of seconds for every pool this
    worker serves, or a comma list ``pool=seconds`` (``"vendor=1800,base=180"``; a bare number in
    the list is the value for the pools not named). 15-30 min is the recommendation for a pool
    running an external provider's multi-hour jobs. A value below MIN_ACK_WAIT_SECONDS is raised to
    it; one that does not parse is ignored (with a warning)."""
    raw = str((os.environ if environ is None else environ).get("ADA_WORKER_ACK_WAIT_S", "") or "").strip()
    if not raw:
        return None
    cap = capability.strip().lower()
    chosen: str | None = None
    fallback: str | None = None
    for part in (p.strip() for p in raw.split(",") if p.strip()):
        name, sep, value = part.partition("=")
        if not sep:
            fallback = name
        elif name.strip().lower() == cap:
            chosen = value.strip()
    value = chosen if chosen is not None else fallback
    if value is None:
        return None
    try:
        seconds = float(value)
    except ValueError:
        logger.warning("worker: ADA_WORKER_ACK_WAIT_S has %r for pool %s, which is not a number; ignored", value, cap)
        return None
    if seconds <= 0:
        return None
    return max(float(MIN_ACK_WAIT_SECONDS), seconds)


# How often the worker re-publishes its registration. Also, incidentally, the
# only round-trip to the bus an IDLE worker makes: a pull fetch that times out
# with no messages is indistinguishable from a healthy quiet queue, so the
# heartbeat is the one thing whose failure means something.
BUS_HEARTBEAT_SECONDS = 15.0


# Consecutive heartbeat failures after which the worker exits non-zero instead
# of continuing to look alive.
#
# WHY THIS EXISTS. A worker whose connection is gone should either recover or
# stop; the state worth designing against is the third one, where it does
# neither. The client library is not guaranteed to fail loudly — a read loop can
# stop without raising, leaving ``is_connected`` true and every subsequent
# request timing out — and nothing else here would notice. The liveness file is
# touched by the poll loop, which keeps iterating happily against a dead
# connection, so it goes on reporting health. The registry row goes stale and
# the worker vanishes from the admin view, but the process does not care.
#
# So jobs route to a pool that no longer consumes, and sit. That is the failure
# this bounds: not the disconnect, which is ordinary, but the silence after it.
#
# The number is a compromise between the two ways of being wrong. Too low and a
# transient blip restarts a worker mid-job, losing work that would have
# recovered on its own. Too high and jobs queue against a dead pool for as long
# as it takes. At the cadence above this is a full minute of consecutive
# failures — far longer than a reconnect after a routine bus restart, short
# enough that nothing waits on it for long.
BUS_HEARTBEAT_FAILURE_LIMIT = 4


# How many jobs one worker may have in flight at once: ``ADA_WORKER_MAX_CONCURRENT_JOBS``,
# 1 by default, which is the worker as it always was -- one leased message, processed to its
# end before the next fetch.
#
# More is for a worker whose jobs do not run in this process's CPU: a simulation provider
# whose runs are containers or cluster Jobs it only follows (``ada.simulation``), where one
# worker can supervise several runs instead of one worker process per run. Each job in flight
# holds its own leased message and refreshes its own ack deadline (``IN_PROGRESS_REFRESH_SECONDS``),
# so a second lease no longer lapses while the first job runs; a new message is fetched only
# while a slot is free, so the worker never holds a lease it is not working on.
#
# The convert pools fork a child per job and size their memory for one at a time: raise it
# for those only knowing that.
def _max_concurrent_jobs(environ: dict[str, str] | None = None) -> int:
    raw = (os.environ if environ is None else environ).get("ADA_WORKER_MAX_CONCURRENT_JOBS", "")
    try:
        value = int(str(raw).strip() or "1")
    except ValueError:
        logger.warning("worker: ADA_WORKER_MAX_CONCURRENT_JOBS=%r is not a number; taking one job at a time", raw)
        return 1
    return max(1, value)


class _JobSlots:
    """The jobs this worker has in flight, and how many it may have (``_max_concurrent_jobs``).

    The poll loop asks ``wait_for_free`` before each fetch and hands each message it gets to
    ``start``; on its way out it ``drain``s, so a stopped worker finishes what it holds, as the
    one-job worker always did with the job it was awaiting.
    """

    def __init__(self, limit: int) -> None:
        self.limit = max(1, int(limit))
        self.tasks: set[asyncio.Task] = set()

    @property
    def free(self) -> bool:
        return len(self.tasks) < self.limit

    def start(self, job: Awaitable[None], name: str = "") -> asyncio.Task:
        task = asyncio.ensure_future(job)
        if name:
            task.set_name(f"job-{name}")
        self.tasks.add(task)
        task.add_done_callback(self._done)
        return task

    def _done(self, task: asyncio.Task) -> None:
        self.tasks.discard(task)
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            # The job's own handler records failures; this is a failure of that handler.
            logger.error("worker: %s ended with an unhandled error", task.get_name(), exc_info=exc)

    async def wait_for_free(self, stop: asyncio.Event, timeout: float) -> bool:
        """Until a slot is free, ``stop`` is set or ``timeout`` passes. Whether a slot is free."""
        if self.free:
            return True
        stopping = asyncio.ensure_future(stop.wait())
        try:
            await asyncio.wait({*self.tasks, stopping}, timeout=timeout, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stopping.cancel()
        return self.free

    async def drain(self) -> None:
        if self.tasks:
            logger.info("worker: waiting for the %d job(s) in flight to finish", len(self.tasks))
            await asyncio.gather(*list(self.tasks), return_exceptions=True)


def _bool_env(name: str, *, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _worker_id() -> str:
    """This worker's registry key.

    Self-asserted today: whatever ``$HOSTNAME`` says, which in k8s is the
    pod name and off-cluster is whatever the operator exports. Once NATS
    credentials pin the registry KV key (``__meta_worker__<id>``) the
    server enforces the match and this becomes an authenticated identity
    rather than a claim — see deploy/worker-trust.md.
    """
    return os.environ.get("HOSTNAME", "").strip() or f"local-{os.getpid()}"


def licensed_pools(capabilities: list[str]) -> set[str]:
    """The pools (capability tokens) among ``capabilities`` that need a licence or an interactive
    session to run anything.

    ``ADA_WORKER_LICENSED_CAPABILITIES`` is a comma list of capabilities, or ``*`` for every one the
    worker serves. Whoever launches a worker on a licensed seat sets it; nothing is inferred from a
    pool's name. It does not change what the worker serves, only what the API prefers when a job
    could run on a licence-free pool instead (:func:`routes.clash_check._route_with_reader`).
    """
    raw = os.environ.get("ADA_WORKER_LICENSED_CAPABILITIES", "")
    names = [c.strip() for c in raw.split(",") if c.strip()]
    tokens = {t for c in capabilities if (t := capability_token(c))}
    if "*" in names:
        return {t for t in tokens if t != "base"}
    return {t for c in names if (t := capability_token(c)) and t in tokens}


def _declared_capabilities() -> list[str]:
    """What this worker advertises, after subtracting any disabled by env.

    ``ADA_WORKER_CAPABILITIES`` is the positive list, and normally comes from
    the IMAGE rather than from a deployment: the image is what actually carries
    the packages behind each capability, so it is the only place that can state
    the set correctly. A deployment repeating the list is a second copy of a
    fact it does not own, and it drifts -- one such copy sat a capability behind
    its image for weeks, advertising a pool that the image had and the manifest
    did not mention, with no error anywhere because a job for a pool nobody
    subscribes to is accepted and then simply never runs.

    ``ADA_WORKER_DISABLED_CAPABILITIES`` is the subtractive half, and is what a
    deployment SHOULD reach for. It is for one job: taking a misbehaving pool
    out of service without rebuilding or rolling back an image, which would
    revert every other capability and the adapy version along with it. Normally
    absent.

    Subtraction happens BEFORE the capability is advertised, not only before it
    is subscribed. Advertising a pool this worker will not serve recreates
    exactly the failure above -- the API routes to it and the job waits out its
    timeout -- so the two must never disagree.

    Compared through :func:`capability_token`, so ``Abaqus`` disables
    ``abaqus``: an operator typing a capability under incident pressure should
    not have to match case.

    Disabling everything falls back to ``base`` with a warning rather than
    leaving a worker that advertises nothing: a worker subscribed to nothing is
    not a configuration anyone wants, and scaling the deployment to zero is how
    you idle a pool.
    """
    declared = [c.strip() for c in os.environ.get("ADA_WORKER_CAPABILITIES", "base").split(",") if c.strip()]
    # An explicitly blank ADA_WORKER_CAPABILITIES means "unset", not "serve
    # nothing". Normalised here so that an empty list further down the pipeline
    # can only mean a deliberate verdict -- disabled here, or withheld by
    # qualification -- and never a variable somebody left empty.
    if not declared:
        declared = ["base"]
    raw_disabled = [c.strip() for c in os.environ.get("ADA_WORKER_DISABLED_CAPABILITIES", "").split(",") if c.strip()]
    if not raw_disabled:
        return declared

    disabled = {t for t in (capability_token(c) for c in raw_disabled) if t}
    kept = [c for c in declared if capability_token(c) not in disabled]

    dropped = [c for c in declared if capability_token(c) in disabled]
    if dropped:
        # WARNING, not info: this is a deliberate reduction in service, and the
        # symptom of forgetting to remove it later is jobs that queue forever.
        logger.warning(
            "worker: capabilities disabled by ADA_WORKER_DISABLED_CAPABILITIES: %s",
            ",".join(dropped),
        )
    # A sharded capability (`<token>-<suffix>`) is a distinct token, so disabling
    # `<token>` leaves its shards serving. Name them rather than prefix-match: a
    # prefix would also disable unrelated capabilities that merely start with it.
    for token in sorted(disabled):
        siblings = sorted(c for c in kept if capability_token(c).startswith(f"{token}-"))
        if siblings:
            logger.warning(
                "worker: disabled %s, but %s %s still advertised — disable %s separately",
                token,
                ",".join(siblings),
                "is" if len(siblings) == 1 else "are",
                "it" if len(siblings) == 1 else "them",
            )

    unmatched = sorted(disabled - {capability_token(c) for c in declared})
    if unmatched:
        # Names nothing this worker has. Usually a typo, and a typo here is
        # silent -- the pool it was meant to stop stays up.
        logger.warning(
            "worker: ADA_WORKER_DISABLED_CAPABILITIES names %s, which this worker does not advertise",
            ",".join(unmatched),
        )
    if not kept:
        # Falling back to `base` rather than serving nothing is right for the
        # deployments this exists for -- but only if `base` was ever this
        # worker's to serve. A worker that never declared it must not ACQUIRE
        # it by subtraction: an off-cluster machine joining for one capability
        # would start pulling ordinary conversion jobs from the cluster's
        # queue on an independently-installed adapy, which is the hazard
        # ADA_WORKER_BASE_CONVERSIONS exists to prevent. Reaching it through an
        # incident switch would be a particularly unpleasant route to it.
        if any(capability_token(c) == "base" for c in declared):
            logger.warning(
                "worker: every advertised capability was disabled; falling back to 'base'. "
                "Scale the deployment to zero to idle a pool instead."
            )
            return ["base"]
        logger.warning(
            "worker: every advertised capability was disabled and this worker does not serve "
            "'base', so it will subscribe to nothing. It stays up and keeps reporting, because a "
            "worker that exits is indistinguishable from one that was never started. Scale the "
            "deployment to zero to idle a pool instead."
        )
        return []
    return kept


def _pool_capabilities(capabilities: list[str]) -> list[str]:
    """Capability pools this worker should subscribe to.

    Normalised through :func:`capability_token` and de-duplicated while
    preserving order, so a repeated or differently-cased entry in
    ``ADA_WORKER_CAPABILITIES`` cannot open two consumers on the same subject.
    Falls back to ``["base"]`` so a worker is never left subscribed to nothing.

    Deliberately the same normaliser the API uses to build the subject it
    PUBLISHES on. A sharded capability like ``cad-Site A`` has to reduce to an
    identical token on both sides, or the job is published to a subject nothing
    is subscribed to and sits in the stream looking merely slow.
    """
    pools = [t for t in (capability_token(c) for c in capabilities) if t]
    # THE DEFAULT POOL also serves every ASSET BUILD capability whose builder is importable here
    # (`ada.assets.builders.available_build_capabilities`). Derived rather than configured,
    # because the two ways of getting it wrong are both silent: a pool that advertises a builder
    # it cannot import takes the job and times out, and one that serves the builder without
    # advertising it leaves the job queued for ever. Availability is the builder's own probe, so
    # the slim image -- which has no ifcopenshell -- simply does not claim the IFC build.
    #
    # ONLY FOR A WORKER THAT SERVES `base`, which is the narrow reading on purpose. A worker
    # declared for one capability is a worker an operator pointed at one kind of work -- a
    # licensed host, a GPU box, an off-cluster machine -- and having it quietly acquire asset
    # builds because its image happens to import ifcopenshell is exactly the surprise
    # ADA_WORKER_BASE_CONVERSIONS exists to prevent. A dedicated build pool is still reachable:
    # name the capability in ADA_WORKER_CAPABILITIES and it is declared like any other.
    if any(p == "base" for p in pools):
        try:
            from ada.assets.builders import available_build_capabilities

            pools.extend(t for t in (capability_token(c) for c in available_build_capabilities()) if t)
        except Exception as exc:  # noqa: BLE001 - a builder that will not import is not a pool
            logger.warning("worker: asset build capabilities unavailable: %s", exc)
    return list(dict.fromkeys(pools)) or ["base"]


def _capabilities_to_add(requested: list[str], serving: list[str]) -> list[str]:
    """Which of the capabilities a plugin REQUESTED after boot this worker should start serving.

    Those whose pool token is not already served, minus anything
    ``ADA_WORKER_DISABLED_CAPABILITIES`` names -- the incident switch applies to a pool a plugin
    asks for exactly as it applies to one the image declared, or a plugin could re-open a pool an
    operator just closed. Compared by :func:`capability_token`, de-duplicated, order kept.

    Pure, like the other helpers here, because the loop that calls it needs a live consumer.
    """
    raw_disabled = [c.strip() for c in os.environ.get("ADA_WORKER_DISABLED_CAPABILITIES", "").split(",") if c.strip()]
    disabled = {t for t in (capability_token(c) for c in raw_disabled) if t}
    seen = {t for t in (capability_token(c) for c in serving) if t}
    out: list[str] = []
    for cap in requested:
        token = capability_token(cap)
        if not token or token in seen:
            continue
        seen.add(token)
        if token in disabled:
            logger.warning(
                "worker: a plugin asked to serve %s, which ADA_WORKER_DISABLED_CAPABILITIES switches off",
                cap,
            )
            continue
        out.append(cap)
    return out


def summarise_names(names: list[str], limit: int = 3) -> str:
    """``names`` for a log line: all of them when few, else the first ``limit`` and a count.

    ``['a', 'b', 'c', 'd', 'e']`` -> ``'5: a, b, c, … (+2)'``. A worker can serve one pool per
    collection, and a startup log that prints every list in full on every line buries the lines
    that matter; the full list goes to DEBUG beside the summary. Pure, for the tests.
    """
    if len(names) <= limit + 1:  # "(+1)" would be no shorter than the name it hides
        return ", ".join(names)
    shown = ", ".join(names[: max(0, limit)])
    return f"{len(names)}: {shown}, … (+{len(names) - max(0, limit)})"


def _preferred_indices(pools: list[str], names: list[str]) -> list[int]:
    """Where in ``pools`` (tokens) the plugin-preferred ``names`` are, in the order named.

    Normalised like the capabilities, so ``Alpha`` finds ``alpha``; a name this worker does not
    serve is dropped -- a preference reorders this worker's pools and never adds one.
    """
    index = {p: i for i, p in enumerate(pools)}
    out: list[int] = []
    for name in names:
        i = index.get(capability_token(name))
        if i is not None and i not in out:
            out.append(i)
    return out


def _per_fetch_timeout(n_pools: int) -> float:
    """Per-pool fetch timeout so one full round-robin cycle takes ~FETCH_TIMEOUT.

    The pools are polled one at a time (see the poll loop for why), so without
    dividing the timeout a worker's pickup latency would grow linearly with the
    number of capabilities it serves. Floored so many pools cannot degenerate
    into a busy-loop of near-instant fetches.
    """
    return max(0.5, FETCH_TIMEOUT / max(1, n_pools))


# An IDLE worker that can see which pools hold messages (``JobQueue.pending_pools``) asks once
# per round instead of walking its pools: it fetches from the pools that hold something, then
# waits on one pool for this long and asks again. So pickup latency is about this, whatever the
# number of pools -- the walk cost ``_per_fetch_timeout`` per pool, 37 s a cycle at 74 pools.
IDLE_WAIT_SECONDS = 1.0

# The fetch timeout for a pool the stream says holds messages. Short: a message that is waiting
# comes back at once, and the only way to wait the full timeout is a pool whose messages are all
# being run by other workers (a work-queue stream counts those until they are acked).
CANDIDATE_FETCH_TIMEOUT = 0.5

# How long after the stream could not be asked which pools hold messages before it is asked again.
# A failed ask is not a lasting verdict: ``JobQueue.pending_pools`` answers None for a credential
# that lacks the permission and for a moment the bus did not reply alike, and a worker that took
# the second for the first walked its pools one at a time until it was restarted. At this cadence
# a credential that can never ask costs one refused request a minute.
PENDING_PROBE_RETRY_SECONDS = 60.0


class _PendingProbe:
    """Whether to ask the stream which pools hold messages this round, and what its answers changed.

    Asked every round while the stream answers; after a failed ask, once per ``retry_after``.
    Holds no connection: the clock is injected and the answers are handed in.
    """

    def __init__(self, retry_after: float = PENDING_PROBE_RETRY_SECONDS, clock=time.monotonic) -> None:
        self._retry_after = retry_after
        self._clock = clock
        self._retry_at: float | None = None  # None while the stream is answering

    def due(self) -> bool:
        return self._retry_at is None or self._clock() >= self._retry_at

    def record(self, pending: dict[str, int] | None) -> str | None:
        """Note an answer. ``"lost"`` or ``"restored"`` when it changed things, else None."""
        if pending is None:
            lost = self._retry_at is None
            self._retry_at = self._clock() + self._retry_after
            return "lost" if lost else None
        restored = self._retry_at is not None
        self._retry_at = None
        return "restored" if restored else None


def _fetch_plan(
    pools: list[str],
    rr: int,
    streak: int,
    pending: dict[str, int] | None,
    *,
    per_fetch_timeout: float,
    yielded: int | None = None,
    preferred: list[int] | tuple[int, ...] = (),
) -> list[tuple[int, float]]:
    """This round's fetches, in order: ``[(index into pools, timeout), ...]``.

    The loop runs them ONE AT A TIME and stops at the first that returns a message, so the
    worker still never holds more than one leased message: a plan is an order, not a batch of
    concurrent pulls. (Concurrent pulls on several pools would let two messages arrive; the
    second would sit leased, un-acked, for the whole first job, and then be redelivered with a
    delivery spent.)

    * mid-streak (``streak > 0``): the pool that just produced, as ``_advance_pool_cursor`` decided;
    * ``pending`` None (the stream cannot be asked): the round-robin pool, as before;
    * else every pool the stream says holds messages, round-robin order from the cursor, the pool
      that just used up its streak (``yielded``) last -- then a wait of :data:`IDLE_WAIT_SECONDS`
      on the cursor's pool, so an idle worker still has a pull open while it waits.

    ``preferred`` (indices, from ``ada.plugins.register_preferred_pools``) go FIRST: before the
    other pools holding messages, and as the pool waited on -- so while this worker holds what a
    pool needs, it has a pull open on that pool most of the time and wins its next job over a
    worker that would have to set up first. Without a probe, the preferred pools are fetched
    before the round-robin pool every round. Mid-streak nothing changes, and a preferred pool
    that just used up its streak is not preferred for the round after, so it cannot starve
    the rest.

    Pure, like the other helpers here.
    """
    n = len(pools)
    if n == 0:
        return []
    start = rr % n
    if streak > 0:
        return [(start, per_fetch_timeout)]
    first = [i for i in dict.fromkeys(preferred) if 0 <= i < n and i != yielded]
    if pending is None:
        return [*((i, per_fetch_timeout) for i in first if i != start), (start, per_fetch_timeout)]
    rotation = [(start + k) % n for k in range(n)]
    candidates = [i for i in [*first, *rotation] if pending.get(pools[i], 0) > 0]
    candidates = list(dict.fromkeys(candidates))
    if yielded is not None and yielded in candidates:
        candidates.remove(yielded)
        candidates.append(yielded)
    wait_on = first[0] if first else start
    return [*((i, CANDIDATE_FETCH_TIMEOUT) for i in candidates), (wait_on, IDLE_WAIT_SECONDS)]


def _advance_pool_cursor(rr: int, streak: int, produced: bool, limit: int = POOL_STREAK_LIMIT) -> tuple[int, int]:
    """Where the round-robin cursor goes after one fetch — ``(rr, streak)``.

    Split out from the poll loop because it is the whole scheduling policy and
    the loop around it is untestable: everything else there needs a live
    JetStream consumer.

    An empty pool advances immediately, as it always did. A pool that produced
    work is kept, so a saturated pool re-fetches instead of walking every other
    (empty) pool first — until it has served ``limit`` jobs in a row, at which
    point it yields whether or not it still has work. That bound is what stops a
    busy pool starving the other capabilities the worker advertises.
    """
    if not produced:
        return rr + 1, 0
    streak += 1
    if streak >= max(1, limit):
        return rr + 1, 0
    return rr, streak
