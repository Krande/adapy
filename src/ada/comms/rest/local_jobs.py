"""In-process jobs, for a viewer running without a worker pool.

THIS IS THE ENGINE, NOT THE CONTRACT. Nothing outside
:mod:`ada.comms.rest.job_transport` calls into here: a route submits a
``JobRequest`` to ``RestContext.jobs`` and ``LocalJobTransport`` is what turns
that into the thread below. Start from ``job_transport`` for which job kinds exist without a
queue and what a route gets when one does not.

A plugin's on-demand backend job normally goes onto NATS and is picked up by a
capability worker. That is the right shape for a deployment: the checks are long,
CPU-heavy and want their own pods.

It is the wrong shape for one person running the viewer on their laptop. There is
no NATS, so ``/api/plugins/{id}/jobs`` answered 503 and the plugin's "run" button
was dead — in the exact setup the examples put you in, where you have the model
open, the plugin installed, and nothing between you and the answer but a message
saying the queue is disabled.

So: when no queue is configured, run the job HERE, in a thread, and report it
through a job id the existing ``GET /api/convert/{job_id}`` endpoint can serve.
The plugin sees the same contract either way — the same ``job_entrypoint``, the
same sync storage facade, the same ``on_progress`` and ``cancel_event`` — so
nothing about a plugin has to know which mode it is in.

A worker's own job kinds -- conversions, FEA bakes, utilities, component builds -- are
heavier than a thread should carry: a native fault in a CAD reader would take the server with
it. Those run in a CHILD PROCESS of this interpreter instead (``start_worker_job``, which starts
:mod:`ada.comms.rest.local_runner`), through the worker's own pipeline, and report back over a
pipe into the same registry. So does a procedural model's IFC / Genie export, which goes through
the same native writers (``start_procedural_model_job``).

Deliberately NOT a job queue in NATS's sense: one dict, no persistence, no retries, no
cross-process anything beyond a job's own process. A single-node convenience with the failure
modes of one: jobs die with the server. What it does have is a line to wait in --
:mod:`local_queue`, FIFO under a cap and a CPU budget, which every job here passes through
before it starts. Anything that wants more than that wants NATS, which is the thing this stands
in for rather than replaces.
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib
import inspect
import json
import logging
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
import uuid
from dataclasses import dataclass, field
from typing import IO, Any, Awaitable, Callable

from . import local_queue
from .plugin_registry import locally_registered_spec

logger = logging.getLogger(__name__)

#: Terminal + running states, spelled the way the queue spells them so the
#: frontend polling loop cannot tell the two paths apart.
STATUS_RUNNING = "running"
STATUS_DONE = "done"
STATUS_ERROR = "error"
STATUS_CANCELLED = "cancelled"


@dataclass
class LocalJob:
    job_id: str
    plugin_id: str
    scope_kind: str
    scope_id: str | None
    derived_key: str
    status: str = STATUS_RUNNING
    stage: str = "queued"
    progress: float = 0.0
    error: str | None = None
    result: dict[str, Any] | None = None
    started_at: float = field(default_factory=time.time)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    #: What a running job has already put in storage, as the queue's ``Job.artefacts_ready``.
    #: Set by a simulation run; None for every job that has nothing to say before it ends.
    artefacts_ready: dict[str, Any] | None = None
    #: The job process's pid, for a job run in one (``start_worker_job``); None for a thread.
    pid: int | None = None
    #: What the local queue gave it when it started: its share of the CPU budget, and the CPUs it
    #: is pinned to (empty: not pinned). See ``local_queue``.
    threads: int | None = None
    cpus: tuple[int, ...] = ()
    #: When the local queue let it start (``time.time()``); None while it waits.
    run_started_at: float | None = None

    def as_json(self) -> dict[str, Any]:
        """The shape ``GET /api/convert/{job_id}`` returns for a queued job."""
        out: dict[str, Any] = {
            "job_id": self.job_id,
            "status": self.status,
            "stage": self.stage,
            "progress": self.progress,
            "error": self.error,
            "derived_key": self.derived_key,
            "scope_kind": self.scope_kind,
            "scope_id": self.scope_id,
        }
        if self.artefacts_ready is not None:
            out["artefacts_ready"] = self.artefacts_ready
        return out


class LocalJobRegistry:
    """Every in-process job this server has run. Bounded, and never persisted."""

    #: Jobs are tiny (a dict and a status string) but unbounded growth in a
    #: long-lived dev server is still a leak. Oldest-first eviction, and only of
    #: finished jobs — a running job is never evicted out from under its poller.
    MAX_JOBS = 200

    #: ...which is why MAX_JOBS alone does not bound anything: a job that never
    #: reaches a terminal state is never evictable, so N stuck jobs hold N entries
    #: (and N daemon threads) forever and the cap silently stops applying. A
    #: plugin that deadlocks on a lock, blocks on a socket with no timeout, or
    #: loops on bad input does exactly that, and nothing else in this module can
    #: notice: the thread cannot be killed and the job has no deadline.
    #:
    #: Past this age a job is declared stuck. Its cancel_event is set — a plugin
    #: that observes it between units of work stops burning CPU, the same
    #: cooperative contract the worker's cancel poller uses — and it goes terminal,
    #: so its poller gets an answer instead of "running" until the process dies,
    #: and the cap can reclaim it. Well above the minutes-to-an-hour a real check
    #: takes, because the cost of being wrong here is abandoning a legitimate run.
    MAX_RUNTIME_S = 6 * 60 * 60

    def __init__(self) -> None:
        self._jobs: dict[str, LocalJob] = {}
        self._lock = threading.Lock()

    def _sweep_locked(self) -> None:
        """Declare over-age running jobs stuck. Caller holds ``_lock``."""
        now = time.time()
        for job in self._jobs.values():
            if job.status != STATUS_RUNNING or (now - job.started_at) <= self.MAX_RUNTIME_S:
                continue
            logger.warning(
                "local plugin job %s (%s) has run for %.0fs (limit %ds) — abandoning it",
                job.job_id,
                job.plugin_id,
                now - job.started_at,
                self.MAX_RUNTIME_S,
            )
            job.cancel_event.set()
            # STATUS_ERROR, not a status of its own: the frontend polls one loop
            # for both paths and only knows what the queue spells. The nuance
            # goes in `stage`, which is free text either way.
            job.error = f"job exceeded the {self.MAX_RUNTIME_S}s in-process limit and was abandoned"
            job.stage = "timeout"
            job.status = STATUS_ERROR

    def add(self, job: LocalJob) -> None:
        with self._lock:
            self._sweep_locked()
            self._jobs[job.job_id] = job
            if len(self._jobs) > self.MAX_JOBS:
                for jid, j in list(self._jobs.items()):
                    if j.status != STATUS_RUNNING:
                        del self._jobs[jid]
                    if len(self._jobs) <= self.MAX_JOBS:
                        break

    def get(self, job_id: str) -> LocalJob | None:
        with self._lock:
            # Sweeping on read, not only on write, is what makes the deadline
            # reachable at all: a server that runs one job and never another gets
            # no `add` to sweep from, and polling is the one thing that is
            # guaranteed to happen while someone is waiting on the answer.
            self._sweep_locked()
            return self._jobs.get(job_id)

    def cancel(self, job_id: str) -> bool:
        job = self.get(job_id)
        if job is None or job.status != STATUS_RUNNING:
            return False
        job.cancel_event.set()
        local_queue.queue.wake()  # a queued job leaves the queue now, not on the next poll
        return True


#: Module-level so the two endpoints (`POST .../jobs`, `GET /convert/{id}`) share
#: one registry without threading it through app state.
registry = LocalJobRegistry()


def _resolve_entrypoint(plugin_id: str) -> Any:
    """Import the callable a plugin advertises as its ``job_entrypoint``."""
    spec = locally_registered_spec(plugin_id)
    entry = (spec or {}).get("job_entrypoint")
    if not spec or not entry:
        raise LookupError(
            f"plugin {plugin_id!r} is not registered in this process or advertises no "
            f"job_entrypoint — is its backend on ADA_WORKER_PRELOAD / an ada.plugins "
            f"entry point? Running jobs in-process needs the plugin importable HERE, "
            f"not in a worker."
        )
    mod_name, _, attr = str(entry).partition(":")
    try:
        if not attr:
            raise ValueError(f"{entry!r} is not in 'module:callable' form")
        return getattr(importlib.import_module(mod_name), attr)
    except Exception as exc:
        # A registered plugin whose entrypoint does not import is a different
        # failure from an unregistered one, but it has the same answer here, so it
        # gets the same exception type. The worker turns this into a job error and
        # keeps serving; in-process there is no job yet, so it has to become the
        # response — and if it escapes as the raw ImportError/AttributeError it
        # becomes a bare 500 that names neither the plugin nor the entrypoint.
        #
        # The message carries the entrypoint string (already public: it rides in
        # the spec `GET /api/plugins` returns) and the exception TYPE, but not the
        # exception text — that is the one part that can quote a private module
        # path or a filesystem layout back to whoever called the endpoint. The
        # traceback goes to the log, where the person who can act on it is.
        logger.exception("local plugin job: entrypoint %r for plugin %r failed to resolve", entry, plugin_id)
        raise LookupError(
            f"plugin {plugin_id!r} advertises job_entrypoint {entry!r}, which this process could not "
            f"import ({type(exc).__name__}) — see the server log for the traceback. Running jobs "
            f"in-process needs the plugin importable HERE, not in a worker."
        ) from exc


def start_plugin_job(
    *,
    plugin_id: str,
    options: dict[str, Any],
    derived_prefix: str | None,
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a plugin job in a thread and return its handle immediately.

    Raises ``LookupError`` before returning if the plugin is not resolvable here
    (unregistered, or registered but its entrypoint will not import) — a 501 the
    caller can read beats a job id that reports an error two polls later.
    """
    fn = _resolve_entrypoint(plugin_id)
    loop = asyncio.get_running_loop()

    # The same synchronous storage view the worker hands a plugin, so the
    # entrypoint's `storage.get_bytes(...)` / `put_bytes(...)` work unchanged.
    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=plugin_id,
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _on_progress(stage: str, frac: float) -> None:
        # Called from the job thread. Plain assignment: these are only ever read
        # by the polling endpoint, and a torn read of a float progress bar is not
        # a correctness problem worth a lock on every tick.
        job.stage = str(stage)
        try:
            job.progress = max(0.0, min(1.0, float(frac)))
        except (TypeError, ValueError):
            pass

    # Only pass cancel_event to an entrypoint that accepts it, so a plugin whose
    # signature predates the kwarg keeps working.
    try:
        sig = inspect.signature(fn)
        accepts_cancel = "cancel_event" in sig.parameters or any(
            p.kind is inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_cancel = False

    def _run() -> None:
        try:
            kwargs: dict[str, Any] = {
                "storage": sync_storage,
                "scope": scope,
                "on_progress": _on_progress,
                "derived_prefix": derived_prefix,
            }
            if accepts_cancel:
                kwargs["cancel_event"] = job.cancel_event
            result = fn(options, **kwargs)
            if job.status != STATUS_RUNNING:
                # The registry already ruled on this job (age sweep) and a poller
                # may have read that verdict. Whatever the call finally returned,
                # the job is over — do not walk a terminal state back to `done`.
                return
            if job.cancel_event.is_set():
                job.status = STATUS_CANCELLED
                job.stage = "cancelled"
                return
            # Store the summary at `derived_key`, which is what the worker does
            # with the same return value. The caller was handed that key in the
            # POST response and fetches the JSON from it once the job reports
            # done, so without this write the two paths are identical right up to
            # the part where one of them produces an answer: the plugin runs, and
            # its result sits in a dict nothing can read (`as_json` does not
            # return it, by design — it is a blob, not a status field).
            payload = result if isinstance(result, dict) else {"result": result}
            job.stage = "upload"
            job.progress = 0.95
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            job.result = payload
            job.status = STATUS_DONE
            job.stage = "done"
            job.progress = 1.0
        except Exception as exc:  # noqa: BLE001 — the job's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status = STATUS_CANCELLED
                job.stage = "cancelled"
                return
            logger.exception("local plugin job %s (%s) failed", job.job_id, plugin_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local plugin job traceback:\n%s", traceback.format_exc())

    # A plain daemon thread rather than the default executor: a capacity check
    # runs for minutes to an hour, and parking that on the loop's shared pool
    # would starve every other threadpool user for the duration.
    _start_queued(job, _run, f"local-plugin-job-{plugin_id}")
    return job


class _LocalJobQueue:
    """What a worker handler does to its queue job, done to a :class:`LocalJob` instead.

    ``formats/procedural_build`` and ``formats/fea`` report through ``queue.update(job_id,
    status=, stage=, progress=, error=, artefacts_ready=)``; on a queue-less server those
    land on the local job the polling route reads, so the handler runs unchanged.
    """

    enabled = False

    def __init__(self, job: LocalJob) -> None:
        self.job = job

    async def update(self, job_id: str, **fields: Any) -> None:
        if "stage" in fields and fields["stage"] is not None:
            self.job.stage = str(fields["stage"])
        if fields.get("progress") is not None:
            self.job.progress = max(0.0, min(1.0, float(fields["progress"])))
        if "error" in fields:
            self.job.error = fields["error"]
        if fields.get("artefacts_ready") is not None:
            self.job.artefacts_ready = dict(fields["artefacts_ready"])
        status = fields.get("status")
        if status in (STATUS_DONE, STATUS_ERROR):
            self.job.status = status


#: The running in-process compiles and bakes, held so the loop does not drop their tasks.
_PROCEDURAL_TASKS: set[asyncio.Task] = set()

#: The FEA result kinds a queue-less server runs in-process (``formats/fea``): the
#: streaming-viewer bake, the step/field inventory, a lazy load combination or envelope of a
#: bake, and a SIN's record index alone.
LOCAL_FEA_KINDS: frozenset[str] = frozenset({"fea_artefacts", "fea_meta", "fea_case", "fea_envelope", "fea_index"})

#: Worker kinds that finish in a moment (a result deck's step/field inventory): they take the
#: local queue's light lane rather than wait behind conversions (``local_queue``).
LIGHT_WORKER_KINDS: frozenset[str] = frozenset({"fea_meta"})


#: The tail of a crashed job process's output carried in the job's error.
CRASH_TAIL_CHARS = 4000

#: Seconds a cancelled job process gets to exit on SIGTERM before it is killed.
CANCEL_GRACE_S = 5.0

#: Seconds a job process has, from its start, to reach the worker's pipeline -- its first update
#: other than its own boot line (``local_runner``). What runs before that is the interpreter, the
#: imports and the plugins' registration: seconds, a minute on a cold disk. A process still
#: short of it after this is stuck there (a plugin blocked at import), and is ended as an error
#: naming where it got to; without the limit the job reads "starting" until the server stops.
#: ``ADA_LOCAL_JOB_START_TIMEOUT_S`` overrides it.
START_TIMEOUT_S = 300.0
ENV_START_TIMEOUT = "ADA_LOCAL_JOB_START_TIMEOUT_S"


def _start_timeout() -> float:
    try:
        value = float(os.environ.get(ENV_START_TIMEOUT, "") or START_TIMEOUT_S)
    except ValueError:
        return START_TIMEOUT_S
    return value if value > 0 else START_TIMEOUT_S


def _child_env(threads: int | None = None) -> dict[str, str]:
    """The server's environment, for the job process: the same interpreter must find the same
    modules (``sys.path`` as ``PYTHONPATH``, so a path a launcher or a test added is there too)
    and the same plugins (``ADA_WORKER_PRELOAD`` is inherited)."""
    from .subprocess_convert import LOCAL_RUNNER_ENV

    env = dict(os.environ)
    paths: list[str] = []
    for entry in sys.path:
        entry = entry or os.getcwd()
        if entry not in paths:
            paths.append(entry)
    env["PYTHONPATH"] = os.pathsep.join(paths)
    env[LOCAL_RUNNER_ENV] = "1"
    # A worker's settings, not a server's: with them the pipeline would report the job's status
    # to an API over HTTP, and touch a liveness file a probe reads. This server holds the status.
    env.pop("ADA_VIEWER_API_URL", None)
    env.pop("ADA_VIEWER_TOKEN", None)
    env["WORKER_LIVENESS_FILE"] = os.devnull
    if threads is not None:
        # Its share of the CPU budget (local_queue): every pool the job starts sizes from these,
        # and the conversion processes it forks inherit them.
        env.update(local_queue.thread_env(threads))
    return env


def _describe_exit(code: int) -> str:
    if code < 0:
        try:
            name = signal.Signals(-code).name
        except ValueError:
            name = f"signal {-code}"
        hint = " (the system may have run out of memory)" if name == "SIGKILL" else ""
        return f"was killed by {name}{hint}"
    if sys.platform == "win32" and code >= 0xC0000000:
        return f"crashed (exit status 0x{code:08X})"
    return f"exited with status {code}"


def _tail(log: IO[bytes]) -> str:
    try:
        log.flush()
        size = log.seek(0, os.SEEK_END)
        log.seek(max(0, size - CRASH_TAIL_CHARS))
        return log.read().decode("utf-8", errors="replace").strip()
    except (OSError, ValueError):
        return ""


def _apply_update(job: LocalJob, fields: dict[str, Any]) -> None:
    """One ``queue.update`` from the job process, applied to the job the polling route reads."""
    if job.status != STATUS_RUNNING:
        return  # already ruled on (cancelled, or the age sweep)
    if fields.get("stage") is not None:
        job.stage = str(fields["stage"])
    if fields.get("progress") is not None:
        try:
            job.progress = max(0.0, min(1.0, float(fields["progress"])))
        except (TypeError, ValueError):
            pass
    if "error" in fields:
        job.error = fields["error"]
    if fields.get("artefacts_ready") is not None:
        job.artefacts_ready = dict(fields["artefacts_ready"])
    status = fields.get("status")
    if status in (STATUS_DONE, STATUS_ERROR, STATUS_CANCELLED):
        job.status = status


def _run_job_process(job: LocalJob, payload: dict[str, Any], *, light: bool = False) -> None:
    """Wait for the job's turn in the local queue, start the job process, relay its updates, and
    turn how it ended into the job's verdict. Runs on its own thread, one per job."""
    if not local_queue.queue.acquire(job, light=light):
        return  # cancelled while it waited: never started
    try:
        with tempfile.TemporaryFile(prefix="ada-local-job-") as log:
            _supervise(job, payload, log)
    except Exception as exc:  # noqa: BLE001 -- e.g. the interpreter could not be started
        logger.exception("local job %s: could not run its process", job.job_id)
        if job.status == STATUS_RUNNING:
            job.error = f"the job process could not be started: {type(exc).__name__}: {exc}"
            job.status, job.stage = STATUS_ERROR, "error"
    finally:
        local_queue.queue.release(job)


def _start_queued(job: LocalJob, target: Any, name: str, *, light: bool = False) -> None:
    """Run a thread job's ``target`` when the local queue gives it a turn (``local_queue``)."""

    def _queued() -> None:
        if not local_queue.queue.acquire(job, light=light):
            return
        try:
            target()
        finally:
            local_queue.queue.release(job)

    threading.Thread(target=_queued, name=name, daemon=True).start()


def _supervise(job: LocalJob, payload: dict[str, Any], log: IO[bytes]) -> None:
    kwargs: dict[str, Any] = {}
    if sys.platform == "win32":
        kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.Popen(
        [sys.executable, "-m", "ada.comms.rest.local_runner"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=log,
        env=_child_env(job.threads),
        **kwargs,
    )
    job.pid = proc.pid
    if job.cpus and hasattr(os, "sched_setaffinity"):
        # Before it starts its pools: threads and forked children inherit the mask.
        try:
            os.sched_setaffinity(proc.pid, set(job.cpus))
        except OSError:
            logger.debug("local job %s: could not pin to CPUs %s", job.job_id, job.cpus, exc_info=True)
    assert proc.stdin is not None and proc.stdout is not None
    try:
        proc.stdin.write((json.dumps(payload) + "\n").encode("utf-8"))
        proc.stdin.flush()
    except OSError:
        pass  # it died at once; its exit status says how

    #: Set by the pipeline's first update: from then on the job reports for itself.
    reported = threading.Event()

    def _relay(stream: IO[bytes]) -> None:
        for raw in stream:
            try:
                msg = json.loads(raw.decode("utf-8"))
            except ValueError:
                continue
            if isinstance(msg, dict) and isinstance(msg.get("update"), dict):
                if not msg.get("boot"):
                    reported.set()
                _apply_update(job, msg["update"])

    reader = threading.Thread(target=_relay, args=(proc.stdout,), name=f"{job.job_id}-relay", daemon=True)
    reader.start()

    def _stop() -> None:
        proc.terminate()
        try:
            proc.wait(timeout=CANCEL_GRACE_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()

    cancelled = False
    start_timeout = _start_timeout()
    start_deadline = time.monotonic() + start_timeout
    stuck = False
    while proc.poll() is None:
        if job.cancel_event.wait(0.2):
            cancelled = True
            _stop()
            break
        if not reported.is_set() and time.monotonic() > start_deadline:
            stuck = True
            _stop()
            break
    reader.join(timeout=5.0)
    try:
        proc.stdin.close()
    except OSError:
        pass
    code = proc.returncode

    if job.status != STATUS_RUNNING:
        return  # the process said how it ended (or the age sweep did)
    if cancelled:
        job.status, job.stage = STATUS_CANCELLED, "cancelled"
        return
    # The error is written before the status: a poller that sees STATUS_ERROR reads the error too.
    if stuck:
        tail = _tail(log)
        logger.error(
            "local job %s (%s): the job process did not start the job within %.0fs (at %r)\n%s",
            job.job_id,
            job.plugin_id,
            start_timeout,
            job.stage,
            tail,
        )
        job.error = (
            f"the job process did not start the job within {start_timeout:.0f}s (it got as far as "
            f"{job.stage!r}; a plugin it loads may be blocked) and was stopped"
            + (f"; its last output:\n{tail}" if tail else "")
        )
    elif code == 0:
        job.error = job.error or f"{job.plugin_id} ended without a result"
    else:
        tail = _tail(log)
        logger.error("local job %s (%s): the job process %s\n%s", job.job_id, job.plugin_id, _describe_exit(code), tail)
        job.error = f"the job process {_describe_exit(code)}" + (f"; its last output:\n{tail}" if tail else "")
    job.status, job.stage = STATUS_ERROR, "error"


def start_worker_job(
    *,
    target_format: str,
    source_key: str,
    derived_key: str,
    storage: Any,
    scope: Any,
    step: int | None = None,
    field_name: str | None = None,
    conversion_options: dict[str, Any] | None = None,
    force_rebuild: bool = False,
    model_row: dict[str, Any] | None = None,
) -> LocalJob:
    """Run one job of a worker's kind -- a conversion, a FEA bake, a utility, a component build,
    a procedural IFC / Genie export -- in a child process of this server, through the worker's
    own pipeline (:mod:`ada.comms.rest.local_runner`). Returns the handle at once.

    ``model_row`` is the procedural model a job on one reads (the export), as this server's
    file store holds it: the job process has no database to read it from.

    Raises ``LookupError`` before starting anything when this process has no handler for the
    kind, or its storage cannot be opened from another process -- a 501 the caller can read
    beats a job id that errors two polls later.
    """
    from .queue import Job

    try:
        from . import formats
    except ImportError as exc:
        raise LookupError(f"this environment cannot run worker jobs ({exc})") from exc

    queue_job = Job(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        source_key=source_key,
        derived_key=derived_key,
        status=STATUS_RUNNING,
        target_format=target_format,
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        step=step,
        field=field_name,
        conversion_options=conversion_options or None,
        force_rebuild=force_rebuild,
        created_at=time.time(),
    )
    try:
        formats.resolve(queue_job)
    except formats.UnknownJobKind as exc:
        raise LookupError(f"this server has no handler for {target_format!r} jobs") from exc
    spec = storage.process_spec() if hasattr(storage, "process_spec") else None
    if spec is None:
        raise LookupError("this server's storage cannot be opened by a job process, so it cannot run this job")

    job = LocalJob(
        job_id=queue_job.job_id,
        plugin_id=target_format,
        scope_kind=queue_job.scope_kind,
        scope_id=queue_job.scope_id,
        derived_key=derived_key,
        stage="queued",
    )
    registry.add(job)
    from dataclasses import asdict

    payload: dict[str, Any] = {"job": asdict(queue_job), "storage": spec}
    if model_row is not None:
        # Through JSON once here, so a row the pipe cannot carry fails now, not in the child.
        payload["model_row"] = json.loads(json.dumps(model_row, default=str))
    threading.Thread(
        target=_run_job_process,
        args=(job, payload),
        kwargs={"light": target_format in LIGHT_WORKER_KINDS},
        name=f"local-job-{target_format}",
        daemon=True,
    ).start()
    return job


def start_fea_job(
    *,
    target_format: str,
    source_key: str,
    derived_key: str,
    step: int | None,
    field_name: str | None,
    force_rebuild: bool,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Bake (or read the inventory of, or combine) a FEA result: the worker's own ``formats/fea``
    handler, in a job process (:func:`start_worker_job`).

    The queue-less half of the ``bake`` and ``result_meta`` features, for a local viewer:
    without it a result deck put there (a ``.sin`` from a GeniE/Sestra run) is a file Results
    and Capacity cannot open. The preliminary manifest a bake ships mesh first is in storage,
    so it is served while the job runs, as on a cluster.
    """
    if target_format not in LOCAL_FEA_KINDS:
        raise ValueError(f"not a local FEA job: {target_format!r}")
    return start_worker_job(
        target_format=target_format,
        source_key=source_key,
        derived_key=derived_key,
        storage=storage,
        scope=scope,
        step=step,
        field_name=field_name,
        force_rebuild=force_rebuild,
    )


def start_procedural_build(
    *,
    model_row: dict[str, Any],
    source_key: str,
    derived_key: str,
    conversion_options: dict[str, Any],
    force_rebuild: bool,
    storage: Any,
    scope: Any,
    db_pool: Any = None,
) -> LocalJob:
    """Compile a procedural model in this process: the worker's ``procedural_build``
    handler, run on this server's loop with the model it already read.

    ``db_pool`` is the server's pool when it has a database but no queue: the compile
    then resolves the scope's equipment/system catalogs and CAD links as a worker
    would, so the catalog fingerprint the route stamps describes what was built.

    The queue-less half of ``procedural_build``, for a local viewer: its models live in
    storage files (``procedural_store``) and its engines are the ones registered in
    this process (the built-ins, and any a preloaded tool registers with
    ``register_procedural_engine_capabilities``). The compile itself runs in the
    loop's executor inside the handler, so the loop keeps serving while it builds.
    """
    from .formats.procedural_build import _run_procedural_build
    from .queue import Job

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="procedural_build",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
        stage="build",
    )
    registry.add(job)
    queue_job = Job(
        job_id=job.job_id,
        source_key=source_key,
        derived_key=derived_key,
        status=STATUS_RUNNING,
        target_format="procedural_build",
        scope_kind=job.scope_kind,
        scope_id=job.scope_id,
        conversion_options=conversion_options,
        force_rebuild=force_rebuild,
    )

    async def _run() -> None:
        if not await asyncio.to_thread(local_queue.queue.acquire, job):
            return
        try:
            await _queued_build()
        finally:
            local_queue.queue.release(job)

    async def _queued_build() -> None:
        try:
            await _run_procedural_build(
                job=queue_job,
                scope=scope,
                storage=storage,
                queue=_LocalJobQueue(job),  # type: ignore[arg-type]
                db_pool=db_pool,
                started_at=time.monotonic(),
                model_row=model_row,
                audit=False,
            )
        except Exception as exc:  # noqa: BLE001 — the job's failure is data, not ours
            logger.exception("local procedural build %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.status = STATUS_ERROR
            job.stage = "error"
            return
        if job.status == STATUS_RUNNING:
            # The handler returned without a verdict: say so rather than poll for ever.
            job.error = job.error or "procedural build ended without a result"
            job.status = STATUS_ERROR

    task = asyncio.get_running_loop().create_task(_run())
    _PROCEDURAL_TASKS.add(task)
    task.add_done_callback(_PROCEDURAL_TASKS.discard)
    return job


#: The procedural jobs on a stored model, beyond the build, a queue-less server runs
#: itself: kind -> the ``formats`` module and handler that runs it. In-process, except the
#: IFC / Genie export without a database, which a job process runs (``start_worker_job``).
LOCAL_PROCEDURAL_MODEL_KINDS: dict[str, tuple[str, str]] = {
    "procedural_export_xlsx": ("procedural_export", "_run_procedural_export_xlsx"),
    "procedural_export_model": ("procedural_export", "_run_procedural_export_model"),
    "procedural_relocations": ("procedural_detail", "_run_procedural_relocations"),
}


def _start_procedural_handler(
    *,
    target_format: str,
    source_key: str,
    derived_key: str,
    conversion_options: dict[str, Any],
    force_rebuild: bool,
    scope: Any,
    handler: Callable[..., Awaitable[None]],
    handler_kwargs: dict[str, Any],
) -> LocalJob:
    """Run a ``formats/procedural_export`` handler on this server's loop, as
    :func:`start_procedural_build` runs the build: a :class:`LocalJob` the polling route
    reads, the local queue's slot around it, and a verdict on every exit."""
    from .queue import Job

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=target_format,
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
        stage="queued",
    )
    registry.add(job)
    queue_job = Job(
        job_id=job.job_id,
        source_key=source_key,
        derived_key=derived_key,
        status=STATUS_RUNNING,
        target_format=target_format,
        scope_kind=job.scope_kind,
        scope_id=job.scope_id,
        conversion_options=conversion_options,
        force_rebuild=force_rebuild,
    )

    async def _run() -> None:
        if not await asyncio.to_thread(local_queue.queue.acquire, job):
            return
        try:
            await handler(
                job=queue_job,
                scope=scope,
                queue=_LocalJobQueue(job),
                started_at=time.monotonic(),
                audit=False,
                **handler_kwargs,
            )
        except Exception as exc:  # noqa: BLE001 — the job's failure is data, not ours
            logger.exception("local %s %s failed", target_format, job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.status = STATUS_ERROR
            job.stage = "error"
            return
        finally:
            local_queue.queue.release(job)
        if job.status == STATUS_RUNNING:
            # The handler returned without a verdict: say so rather than poll for ever.
            job.status = STATUS_ERROR
            job.error = job.error or f"{target_format} ended without a result"

    task = asyncio.get_running_loop().create_task(_run())
    _PROCEDURAL_TASKS.add(task)
    task.add_done_callback(_PROCEDURAL_TASKS.discard)
    return job


def start_procedural_model_job(
    *,
    target_format: str,
    model_row: dict[str, Any],
    source_key: str,
    derived_key: str,
    conversion_options: dict[str, Any],
    force_rebuild: bool,
    storage: Any,
    scope: Any,
    db_pool: Any = None,
) -> LocalJob:
    """Run a job on a stored procedural model -- an export to its engine's Excel workbook
    (``procedural_export_xlsx``) or to an IFC / Genie file (``procedural_export_model``), or
    a relocation proposal (``procedural_relocations``) -- by the worker's handler, on the
    model the route already read from its store.

    The queue-less half of ``procedural_export`` / ``procedural_relocations``: a local
    viewer's "Export to Excel". The engine is resolved as the build resolves it: a
    built-in, or one registered in this process (``register_procedural_engine_capabilities``).

    The IFC / Genie export builds the model's ada assembly and writes it through the native
    writers, so on a server with no database it runs in a JOB PROCESS, as a conversion does
    (:func:`start_worker_job`): a native fault there fails the job, not the server. With a
    database it stays on this loop, where it resolves the scope's catalogs from the pool a
    job process would not have. Raises ``LookupError`` when the store cannot be opened from
    another process."""
    if target_format not in LOCAL_PROCEDURAL_MODEL_KINDS:
        raise ValueError(f"not a local procedural model job: {target_format!r}")
    if target_format == "procedural_export_model" and db_pool is None:
        return start_worker_job(
            target_format=target_format,
            source_key=source_key,
            derived_key=derived_key,
            storage=storage,
            scope=scope,
            conversion_options=conversion_options,
            force_rebuild=force_rebuild,
            model_row=model_row,
        )
    module, func = LOCAL_PROCEDURAL_MODEL_KINDS[target_format]
    handler = getattr(importlib.import_module(f"{__package__}.formats.{module}"), func)
    return _start_procedural_handler(
        target_format=target_format,
        source_key=source_key,
        derived_key=derived_key,
        conversion_options=conversion_options,
        force_rebuild=force_rebuild,
        scope=scope,
        handler=handler,
        handler_kwargs={"storage": storage, "db_pool": db_pool, "model_row": model_row},
    )


def start_procedural_import(
    *,
    source_key: str,
    derived_key: str,
    conversion_options: dict[str, Any],
    storage: Any,
    scope: Any,
    db_pool: Any = None,
) -> LocalJob:
    """Import an uploaded workbook into a NEW procedural model in this process, by the
    worker's ``procedural_import_xlsx`` handler, created in this server's store: postgres
    when it has a pool, else its storage files (``procedural_store``)."""
    from .formats.procedural_export import _run_procedural_import_xlsx
    from .procedural_store import procedural_store

    return _start_procedural_handler(
        target_format="procedural_import_xlsx",
        source_key=source_key,
        derived_key=derived_key,
        conversion_options=conversion_options,
        force_rebuild=True,
        scope=scope,
        handler=_run_procedural_import_xlsx,
        handler_kwargs={"storage": storage, "db_pool": db_pool, "store": procedural_store(db_pool, storage)},
    )


def start_asset_build(
    *,
    request: Any,
    capability: str,
    options: dict[str, Any],
    derived_prefix: str,
    derived_key: str,
    storage: Any,
    scope: Any,
    exclude_nodes: Any = (),
) -> LocalJob:
    """Run an ``asset_build`` in a thread -- the queue-less half of Decision 1's ``build`` kind.

    Same argument as ``start_plugin_job``: a single-node viewer with an asset published in its
    own scope should be able to load it, and a 503 there would make ``build`` a delivery kind
    that only exists in a cluster. The builder sees exactly what the worker hands it (the sync
    storage facade, the core-composed derived prefix, a cancel event), and the summary is
    validated and stored the same way, so neither the builder nor the browser can tell the
    transports apart.

    Raises ``LookupError`` before returning when no builder here serves the capability -- a 501
    the caller can read beats a job id that errors two polls later.
    """
    from ada.assets.build import (
        BuildError,
        BuildSummary,
        parse_build_summary,
        validate_build_summary,
    )
    from ada.assets.builders import (
        asset_builder,
        invoke_builder,
        unhonoured_exclusions_warning,
    )

    builder = asset_builder(capability)  # LookupError if this process does not serve it
    excluded = sorted({str(n) for n in exclude_nodes or ()})
    loop = asyncio.get_running_loop()

    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=capability,
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _on_progress(stage: str, frac: float) -> None:
        job.stage = str(stage)
        try:
            job.progress = max(0.0, min(1.0, float(frac)))
        except (TypeError, ValueError):
            pass

    def _run() -> None:
        try:
            result, honoured = invoke_builder(
                builder,
                options,
                exclude_nodes=excluded,
                request=request,
                storage=sync_storage,
                scope=scope,
                derived_prefix=derived_prefix,
                on_progress=_on_progress,
                cancel_event=job.cancel_event,
            )
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status = STATUS_CANCELLED
                job.stage = "cancelled"
                return
            summary = result if isinstance(result, BuildSummary) else parse_build_summary(result)
            validate_build_summary(
                summary,
                provider=request.provider,
                collection=request.collection,
                subject=request.subject,
                revision=request.revision,
                node=request.node,
                fingerprint=request.fingerprint,
                derived_prefix=derived_prefix,
            )
            job.stage = "upload"
            job.progress = 0.95
            payload = summary.to_dict()
            if not honoured:
                payload["warnings"] = [*payload.get("warnings", []), unhonoured_exclusions_warning(excluded)]
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            job.result = payload
            job.status = STATUS_DONE
            job.stage = "done"
            job.progress = 1.0
        except BuildError as exc:
            # A summary core refuses is the builder's bug, and it must not reach the store: the
            # browser would then validate a blob it did not ask for and blame the wrong side.
            if job.status != STATUS_RUNNING:
                return
            logger.error("local asset build %s refused its own summary: %s", job.job_id, exc)
            job.status = STATUS_ERROR
            job.error = str(exc)
            job.stage = "error"
        except Exception as exc:  # noqa: BLE001 — the build's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status = STATUS_CANCELLED
                job.stage = "cancelled"
                return
            logger.exception("local asset build %s (%s) failed", job.job_id, capability)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local asset build traceback:\n%s", traceback.format_exc())

    _start_queued(job, _run, f"local-asset-build-{capability}")
    return job


def start_asset_publish(
    *,
    provider_id: str,
    staged: dict[str, str],
    collection: "str | None",
    options: dict[str, Any],
    published_by: str,
    published_by_display: "str | None",
    published_via: str,
    dry_run: bool,
    replace_existing: bool,
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run an ``asset_publish`` in a thread. The queue-less half of the publish surface.

    The provider PLANS and core writes here too (``apply_publish_plan``), so the owner gate and
    the manifests-last ordering hold identically on a laptop and on a cluster -- a publish is the
    one operation where "it behaved differently in the small deployment" would mean a store whose
    records cannot be trusted.
    """
    from ada.assets.manifest import Actor
    from ada.assets.publish import apply_publish_plan, stored_encoding
    from ada.assets.publishers import asset_publisher

    publisher = asset_publisher(provider_id)  # LookupError if this process cannot publish it
    loop = asyncio.get_running_loop()

    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=provider_id,
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        try:
            job.stage = "derive"
            job.progress = 0.1
            plan = publisher.derive(
                scope,
                dict(staged),
                storage=sync_storage,
                collection=collection,
                options=dict(options),
                dry_run=dry_run,
            )
            if job.status != STATUS_RUNNING:
                return
            occupied: set[str] = set()
            for prefix in sorted({w.key.rsplit("/", 1)[0] for w in plan.writes}):
                occupied.update(sync_storage.list_keys(f"{prefix}/"))
            job.stage = "publish"
            job.progress = 0.6
            outcome = apply_publish_plan(
                plan,
                published_by=Actor(id=published_by, display=published_by_display),
                published_via=published_via,
                dry_run=dry_run,
                replace_existing=replace_existing,
                occupied=occupied,
                # A spine arrives gzip-compressed (gzip at rest): stored as-is, and labelled.
                write=lambda key, data: sync_storage.put_bytes(
                    key, data, content_encoding=stored_encoding(data), pre_compressed=stored_encoding(data) is not None
                ),
                provider=provider_id,
            )
            payload = outcome.to_dict()
            job.stage = "upload"
            job.progress = 0.95
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            # Clear what the publish consumed, as the queued path does (see `consumed_staging`).
            from ada.comms.rest.formats.asset_publish import consumed_staging

            for key in consumed_staging(staged, dry_run=dry_run):
                try:
                    asyncio.run_coroutine_threadsafe(storage.delete(scope, key), loop).result()
                except Exception:  # noqa: BLE001 — a key left staged is listed as such, not lost
                    logger.warning("local asset publish %s could not clear staged %s", job.job_id, key)
            job.result = payload
            job.status = STATUS_DONE
            job.stage = "done"
            job.progress = 1.0
        except Exception as exc:  # noqa: BLE001 — the publish's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            logger.exception("local asset publish %s (%s) failed", job.job_id, provider_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local asset publish traceback:\n%s", traceback.format_exc())

    _start_queued(job, _run, f"local-asset-publish-{provider_id}", light=True)
    return job


def start_clash_check(
    *,
    source_key: str,
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a ``clash_check`` in a thread -- the queue-less half of Decision 10's identification
    surface. Same argument as ``start_asset_build``: a single-node viewer with a model open in its
    own scope should be able to check it for joints without a cluster, and it needs no capability
    pool to do that -- identifying and typing joints wants no kernel this process does not already
    have (the worker-side handler's own comment: "nothing here needs a capability pool")."""
    from ada.cadit.ifc.read.native_members import load_members_or_model
    from ada.clash import ClashOptions, run_clash_check
    from ada.clash.builtin_specs import register_builtin_specs
    from ada.comms.rest.converters.ada_load import _load_with_ada
    from ada.core.file_system import new_temp_path

    loop = asyncio.get_running_loop()

    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="clash_check",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        tmp = new_temp_path(suffix=pathlib.PurePosixPath(source_key).suffix or None)
        try:
            job.stage, job.progress = "loading", 0.15
            sync_storage.fetch_to_path(source_key, tmp)
            # For an IFC this reads MEMBERS natively -- no ifcopenshell, no geometry -- which is
            # the whole of what a check needs; anything else falls back to the full reader.
            model = load_members_or_model(tmp, tmp.suffix.lower(), _load_with_ada)
            with open(tmp, "rb") as fh:  # chunked: a source can be GBs
                source_sha256 = hashlib.file_digest(fh, "sha256").hexdigest()
            register_builtin_specs()
            clash_options = ClashOptions.from_dict(options)
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "clash", 0.55
            # No live pool exists behind this transport (`advertised_specs` always answers
            # {} -- see LocalJobTransport below), so `capability_of` is left at its default:
            # every non-builtin spec that happens to be registered here reports capability
            # None, which the panel already reads as "registered, served by nobody right
            # now" -- the honest answer for a queue-less viewer.
            result = run_clash_check(
                model,
                source_key=source_key,
                options=clash_options,
                source_sha256=source_sha256,
            )
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.95
            payload = result.to_dict()
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            job.result = payload
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the check's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            logger.exception("local clash_check %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local clash_check traceback:\n%s", traceback.format_exc())
        finally:
            tmp.unlink(missing_ok=True)

    _start_queued(job, _run, "local-clash-check")
    return job


def start_clash_contacts(
    *,
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a ``clash_contacts`` job (check / annotate / detail) in a thread -- the queue-less half of
    ``formats/clash_contacts.py``, calling the very same ``contacts_work``. A detail here can serve a
    built-in spec, or one whose package this process imported; anything else fails by name."""
    from ada.comms.rest.assoc_links import (
        store_source_states_sync,
        store_subject_links_sync,
    )
    from ada.comms.rest.clash_runs import write_run_and_index_sync
    from ada.comms.rest.formats.clash_contacts import CONTACT_MODES, contacts_work

    mode = options.get("mode")
    if mode not in CONTACT_MODES:
        raise LookupError(f"clash_contacts needs a mode, one of {', '.join(CONTACT_MODES)} (got {mode!r})")
    loop = asyncio.get_running_loop()

    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=f"clash_{mode}",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _progress(stage: str, frac: float) -> None:
        job.stage, job.progress = stage, frac

    def _run() -> None:
        try:
            # No live pool behind this transport: capability_of stays None, exactly as
            # start_clash_check explains for the specs a check reports.
            outputs = contacts_work(dict(options), sync_storage, _progress)
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.95
            if mode == "detail":
                if options.get("glb_key"):
                    sync_storage.put_bytes(str(options["glb_key"]), outputs["glb"], content_encoding="gzip")
                sync_storage.put_bytes(derived_key, outputs["stats"], content_encoding="gzip")
                job.result = json.loads(outputs["stats"])
                if "subjects" in outputs:
                    store_subject_links_sync(sync_storage, json.loads(outputs["subjects"]).get("subjects") or ())
            elif mode == "subjects":
                sync_storage.put_bytes(derived_key, outputs["subjects"], content_encoding="gzip")
                job.result = json.loads(outputs["subjects"])
                store_subject_links_sync(sync_storage, job.result.get("subjects") or ())
            else:
                write_run_and_index_sync(sync_storage, derived_key, outputs["run"])
                if "states" in outputs:
                    store_source_states_sync(sync_storage, json.loads(outputs["states"]))
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the job's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            logger.exception("local clash_contacts %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local clash_contacts traceback:\n%s", traceback.format_exc())

    _start_queued(job, _run, f"local-clash-{mode}", light=mode == "detail")
    return job


def start_clash_check_asset(
    *,
    collection: str,
    subject: str,
    revision: "str | None",
    node: "str | None",
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a clash check over a PUBLISHED NODE in a thread -- the queue-less twin of
    ``start_clash_check``.

    No temp file and no extension: the model comes from the provider that owns the format, which
    reads whatever blobs it needs through the same storage facade. A single-node viewer can
    therefore check a published export it has no reader for, provided the provider's package is
    installed here -- and when it is not, the error says so by name rather than answering "no
    joints".
    """
    from ada.clash import ClashOptions
    from ada.clash.from_asset import clash_check_from_asset_node
    from ada.comms.rest.worker import _SyncStorageFacade

    loop = asyncio.get_running_loop()
    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="clash_check",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        try:
            job.stage, job.progress = "clash", 0.4
            clash_options = ClashOptions.from_dict(options)
            payload = clash_check_from_asset_node(
                collection=collection,
                subject=subject,
                storage=sync_storage,
                revision=revision,
                node=node,
                options=clash_options,
            )
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.95
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            job.result = payload
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the check's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            logger.exception("local clash_check_asset %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local clash_check_asset traceback:\n%s", traceback.format_exc())

    _start_queued(job, _run, "local-clash-check-asset")
    return job


def start_clash_check_group(
    *,
    group: dict[str, Any],
    token: str,
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a clash check over a named GROUP in a thread -- the queue-less twin of the worker's
    ``clash_check_group`` kind, through the same ``ada.clash.group_model.clash_check_group``.

    Every member's source is read here: files with this process's readers, published nodes with
    their providers' concepts. A member whose provider is not installed is left out with a warning
    naming it, the same as on a worker that cannot serve it.
    """
    from ada.clash import ClashOptions
    from ada.clash.group_model import clash_check_group
    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, asyncio.get_running_loop())

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="clash_check",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        try:
            job.stage, job.progress = "clash", 0.4
            payload = clash_check_group(
                group,
                token=token,
                options=ClashOptions.from_dict(options),
                storage=sync_storage,
            )
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.95
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            job.result = payload
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the check's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            logger.exception("local clash_check_group %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local clash_check_group traceback:\n%s", traceback.format_exc())

    _start_queued(job, _run, "local-clash-check-group")
    return job


def start_clash_detail(
    *,
    result_key: str,
    joint_ids: list[str],
    spec_name: str,
    options: dict[str, Any],
    glb_key: "str | None",
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a ``clash_detail`` in a thread. Same argument as ``start_clash_check``: a queue-less
    viewer must be able to hand a group of joints to a BUILT-IN generator without a cluster.

    An out-of-tree spec is never reachable here: ``get_registered`` raises before a job (and its
    thread) is even started when this process never imported it, which on a single-node viewer
    means it was never registered at all -- the caller gets a 501 naming the spec rather than a
    job id that errors two polls later.
    """
    from ada.api.connections.spec import get_registered

    try:
        registered = get_registered(spec_name)
    except KeyError as exc:
        raise LookupError(
            f"spec {spec_name!r} is not registered in this process -- a queue-less viewer can "
            "only detail a joint with a spec it has itself imported (the built-ins always are)"
        ) from exc

    from ada.clash import ClashOptions, ClashResultError, parse_clash_result
    from ada.clash.detail import build_detail, detail_progress, joints_by_id
    from ada.comms.rest.converters.ada_load import _load_with_ada
    from ada.core.file_system import new_temp_path

    loop = asyncio.get_running_loop()

    from ada.comms.rest.worker import _SyncStorageFacade

    sync_storage = _SyncStorageFacade(storage, scope, loop)

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=spec_name,
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        try:
            job.stage, job.progress = "fetch", 0.10
            raw = sync_storage.get_bytes(result_key)
            cached = parse_clash_result(raw)
            if not cached.source_key:
                raise ClashResultError(f"{result_key}: clash result carries no source_key")
            clash_options = ClashOptions.from_dict(cached.options)
            job.stage, job.progress = "loading", 0.25
            group = cached.provenance.get("group")
            if isinstance(group, dict):
                # A result over a named group: no one source to fetch, so the model is rebuilt the
                # way the check built it -- which is what makes the ids reproduce.
                from ada.clash.group_model import build_group_model

                model = build_group_model(group, storage=sync_storage).model
            else:
                tmp = new_temp_path(suffix=pathlib.PurePosixPath(cached.source_key).suffix or None)
                try:
                    sync_storage.fetch_to_path(cached.source_key, tmp)
                    model = _load_with_ada(tmp, tmp.suffix.lower())
                finally:
                    tmp.unlink(missing_ok=True)
            by_id = joints_by_id(model, clash_options)
            absent = [jid for jid in joint_ids if jid not in by_id]
            if absent:
                raise ValueError(
                    "joint id(s) not reproducible from this source at these options: "
                    f"{', '.join(absent)} -- the cached result and the source may have drifted apart"
                )
            if job.status != STATUS_RUNNING:
                return

            job.stage, job.progress = "detail", 0.55

            # The worker's loop, not a copy of it: the two engines must not differ in what a
            # builder receives (see `ada.clash.detail`).
            def _report(stage: str, progress: float) -> None:
                if job.status == STATUS_RUNNING:
                    job.stage, job.progress = stage, progress

            reporter = detail_progress(_report)
            glb_bytes, stats = build_detail(
                registered,
                spec_name=spec_name,
                joint_ids=joint_ids,
                by_id=by_id,
                gen_options=options,
                on_progress=reporter,
            )

            if job.status != STATUS_RUNNING:
                return
            if glb_key:
                reporter.upload("GLB", len(glb_bytes), index=0, count=2)
                sync_storage.put_bytes(glb_key, glb_bytes, content_encoding="gzip")
            reporter.upload("stats", index=1, count=2)
            payload = stats
            sync_storage.put_bytes(derived_key, json.dumps(payload).encode("utf-8"), content_encoding="gzip")
            job.result = payload
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the detail's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            logger.exception("local clash_detail %s (%s) failed", job.job_id, spec_name)
            job.error = f"{type(exc).__name__}: {exc}"
            job.stage = "error"
            job.status = STATUS_ERROR
            logger.debug("local clash_detail traceback:\n%s", traceback.format_exc())

    _start_queued(job, _run, f"local-clash-detail-{spec_name}", light=True)
    return job


def start_export_selection(
    *,
    source_key: "str | None",
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Write a selection as STEP/IFC in a thread -- the queue-less twin of the worker's
    ``export_selection`` / ``export_selection_asset`` kinds (``formats/export_selection.py``).

    ``source_key`` names a file this process reads; ``None`` means ``options`` names a published
    node, whose provider reads its own format here -- and says so by name when it is not
    installed. Either way the same leaf functions the worker calls do the work, so the file a
    single-node viewer hands out is the one a cluster would.
    """
    from ada.comms.rest.selection_export import (
        SELECTION_EXPORT_FORMATS,
        SelectionExportError,
        export_asset_selection,
        export_source_selection,
    )
    from ada.comms.rest.worker import _SyncStorageFacade
    from ada.core.file_system import new_temp_path

    fmt = str(options.get("format") or "")
    if fmt not in SELECTION_EXPORT_FORMATS:
        raise LookupError(f"unsupported export format {fmt!r} (expected one of {sorted(SELECTION_EXPORT_FORMATS)})")

    sync_storage = _SyncStorageFacade(storage, scope, asyncio.get_running_loop())

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="export_selection",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        out_path = new_temp_path(suffix=SELECTION_EXPORT_FORMATS[fmt])
        src = new_temp_path(suffix=pathlib.PurePosixPath(source_key).suffix or None) if source_key else None
        try:
            job.stage, job.progress = "export", 0.3
            element = options.get("element") or None
            path = options.get("path") or ()
            export_options = options.get("export_options")
            if source_key is not None:
                sync_storage.fetch_to_path(source_key, src)
                export_source_selection(src, fmt, out_path, element=element, path=path, export_options=export_options)
            else:
                export_asset_selection(
                    collection=str(options.get("collection") or ""),
                    subject=str(options.get("subject") or ""),
                    storage=sync_storage,
                    fmt=fmt,
                    out_path=out_path,
                    revision=options.get("revision") or None,
                    node=options.get("node") or None,
                    element=element,
                    path=path,
                    export_options=export_options,
                )
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.9
            # Identity, not gzip: the blob GET must hand the browser a file it can save as is.
            # Streamed from disk, never read whole.
            sync_storage.put_path(derived_key, out_path)
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the export's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            job.status = STATUS_ERROR
            job.stage = "error"
            if isinstance(exc, SelectionExportError):
                # The selection's own problem, worded for the user who made it.
                job.error = str(exc)
                return
            logger.exception("local export_selection %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            logger.debug("local export_selection traceback:\n%s", traceback.format_exc())
        finally:
            out_path.unlink(missing_ok=True)
            if src is not None:
                src.unlink(missing_ok=True)

    _start_queued(job, _run, "local-export-selection")
    return job


def start_asset_download(
    *,
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """A published node's selection in its provider's own format, in a thread -- the queue-less
    twin of the worker's ``asset_download`` kind, through the same ``write_provider_download``."""
    from ada.comms.rest.selection_export import (
        EXPORT_LOG_SUFFIX,
        SelectionExportError,
        write_provider_download,
    )
    from ada.comms.rest.worker import _SyncStorageFacade
    from ada.core.file_system import new_temp_path

    sync_storage = _SyncStorageFacade(storage, scope, asyncio.get_running_loop())
    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="export_selection",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        out_path = new_temp_path(suffix=str(options.get("extension") or ".bin"))
        try:
            job.stage, job.progress = "export", 0.3
            report = write_provider_download(
                collection=str(options.get("collection") or ""),
                subject=str(options.get("subject") or ""),
                storage=sync_storage,
                fmt=str(options.get("format") or ""),
                out_path=out_path,
                revision=options.get("revision") or None,
                node=options.get("node") or None,
                element=options.get("element") or None,
                path=options.get("path") or (),
            )
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.9
            sync_storage.put_path(derived_key, out_path)
            if report is not None:
                sync_storage.put_bytes(f"{derived_key}{EXPORT_LOG_SUFFIX}", json.dumps(report).encode("utf-8"))
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the provider's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            job.status, job.stage = STATUS_ERROR, "error"
            if isinstance(exc, SelectionExportError):
                job.error = str(exc)
                return
            logger.exception("local asset_download %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            logger.debug("local asset_download traceback:\n%s", traceback.format_exc())
        finally:
            out_path.unlink(missing_ok=True)

    _start_queued(job, _run, "local-asset-download")
    return job


def start_export_selection_group(
    *,
    options: dict[str, Any],
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Write a group's members as one STEP/IFC in a thread -- the queue-less twin of the worker's
    ``export_selection_group`` kind, through the same ``export_group_selection``."""
    from ada.comms.rest.selection_export import (
        EXPORT_LOG_SUFFIX,
        SELECTION_EXPORT_FORMATS,
        SelectionExportError,
        export_group_selection,
        failure_log,
    )
    from ada.comms.rest.worker import _SyncStorageFacade
    from ada.core.file_system import new_temp_path

    fmt = str(options.get("format") or "")
    if fmt not in SELECTION_EXPORT_FORMATS:
        raise LookupError(f"unsupported export format {fmt!r} (expected one of {sorted(SELECTION_EXPORT_FORMATS)})")
    group = options.get("group")
    if not isinstance(group, dict) or not group.get("members"):
        raise LookupError("export_selection_group needs 'group' in its options")
    geometry_provider = options.get("geometry_provider") or None

    sync_storage = _SyncStorageFacade(storage, scope, asyncio.get_running_loop())

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id="export_selection",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _run() -> None:
        out_path = new_temp_path(suffix=SELECTION_EXPORT_FORMATS[fmt])
        try:
            job.stage, job.progress = "export", 0.3
            warnings = export_group_selection(
                group,
                storage=sync_storage,
                fmt=fmt,
                out_path=out_path,
                geometry_provider=geometry_provider,
                export_options=options.get("export_options"),
            )
            if job.status != STATUS_RUNNING:
                return
            job.stage, job.progress = "upload", 0.9
            sync_storage.put_path(derived_key, out_path)
            report = {"geometry_provider": geometry_provider, "members": len(group["members"]), "warnings": warnings}
            sync_storage.put_bytes(f"{derived_key}{EXPORT_LOG_SUFFIX}", json.dumps(report).encode("utf-8"))
            job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
        except Exception as exc:  # noqa: BLE001 — the export's failure is data, not ours
            if job.status != STATUS_RUNNING:
                return
            if job.cancel_event.is_set():
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
                return
            if isinstance(exc, SelectionExportError):
                report = {"geometry_provider": geometry_provider, "members": len(group["members"]), "warnings": []}
                doc = failure_log(report, exc)
                if doc is not None:
                    # Before the job reads as failed, as the worker's handler does.
                    try:
                        sync_storage.put_bytes(f"{derived_key}{EXPORT_LOG_SUFFIX}", json.dumps(doc).encode("utf-8"))
                    except Exception:  # noqa: BLE001 - the sentence still says what failed
                        logger.warning("local export_selection_group %s: no failure log", job.job_id, exc_info=True)
                job.error = str(exc)
                job.status, job.stage = STATUS_ERROR, "error"
                return
            job.status = STATUS_ERROR
            job.stage = "error"
            logger.exception("local export_selection_group %s failed", job.job_id)
            job.error = f"{type(exc).__name__}: {exc}"
            logger.debug("local export_selection_group traceback:\n%s", traceback.format_exc())
        finally:
            out_path.unlink(missing_ok=True)

    _start_queued(job, _run, "local-export-selection-group")
    return job


def start_simulation_run(
    *,
    provider_id: str,
    run_id: str,
    derived_key: str,
    storage: Any,
    scope: Any,
) -> LocalJob:
    """Run a simulation provider in a thread -- the queue-less twin of the worker's
    ``simulation_run`` kind, through the same ``ada.simulation.runner.execute_run``.

    The provider has to be registered in THIS process; ``LookupError`` before a job (and its
    thread) is started when it is not. The run record at ``derived_key`` was written by the route
    and carries the parameters and inputs. Cancelling the job sets the event the provider's
    context reads, so a cooperative provider stops between units of work.
    """
    from ada.comms.rest.worker import _SyncStorageFacade
    from ada.simulation.registry import get_simulation_provider
    from ada.simulation.runner import execute_run
    from ada.simulation.runs import STATUS_CANCELLED as RUN_CANCELLED
    from ada.simulation.runs import STATUS_DONE as RUN_DONE
    from ada.simulation.runs import STATUS_ERROR as RUN_ERROR
    from ada.simulation.runs import dump_run_record, parse_run_record, utc_now

    provider = get_simulation_provider(provider_id)
    if provider is None:
        raise LookupError(
            f"simulation provider {provider_id!r} is not registered in this process -- running a "
            "simulation in-process needs the provider importable HERE (ADA_WORKER_PRELOAD / an "
            "ada.plugins entry point), not in a worker."
        )

    sync_storage = _SyncStorageFacade(storage, scope, asyncio.get_running_loop())

    job = LocalJob(
        job_id=f"local-{uuid.uuid4().hex[:16]}",
        plugin_id=f"simulation:{provider_id}",
        scope_kind=getattr(scope, "kind", "shared"),
        scope_id=getattr(scope, "id", None),
        derived_key=derived_key,
    )
    registry.add(job)

    def _on_progress(fraction: float, stage: str) -> None:
        # Below 1.0 until the run has ended: only the final status says it is over.
        job.stage, job.progress = stage or "running", min(fraction, 0.99)

    def _on_artefacts(artefacts: list[dict], complete: bool) -> None:
        job.artefacts_ready = {"artefacts": artefacts, "complete": complete}

    def _run() -> None:
        record: dict[str, Any] | None = None
        try:
            record = parse_run_record(sync_storage.get_bytes(derived_key))
            # The route could not know this id when it wrote the record; the first write of the
            # run puts it there.
            record["job_id"] = job.job_id
            finished = execute_run(
                provider,
                record,
                sync_storage,
                scope=scope.prefix(),
                cancel_event=job.cancel_event,
                on_progress=_on_progress,
                on_artefacts=_on_artefacts,
            )
            if job.status != STATUS_RUNNING:
                # The registry already ruled on this job (the age sweep): leave its verdict.
                return
            outcome = finished.get("status")
            if outcome == RUN_DONE:
                job.status, job.stage, job.progress = STATUS_DONE, "done", 1.0
            elif outcome == RUN_CANCELLED:
                job.status, job.stage = STATUS_CANCELLED, "cancelled"
            else:
                job.status, job.stage = STATUS_ERROR, "error"
                job.error = str(finished.get("error") or "the run failed")
        except Exception as exc:  # noqa: BLE001 — the run's failure is data, not ours
            # Not the provider failing (``execute_run`` reports that in the record): the record
            # could not be read or written.
            if job.status != STATUS_RUNNING:
                return
            logger.exception("local simulation run %s (%s) failed", run_id, provider_id)
            job.status, job.stage = STATUS_ERROR, "error"
            job.error = f"{type(exc).__name__}: {exc}"
            if record is not None:
                try:
                    failed = {**record, "status": RUN_ERROR, "stage": "error", "error": job.error}
                    failed["finished_at"] = utc_now()
                    sync_storage.put_bytes(derived_key, dump_run_record(failed), content_encoding="gzip")
                except Exception:  # noqa: BLE001 - the job still says what failed
                    logger.warning("local simulation run %s: the failure could not be recorded", run_id)

    _start_queued(job, _run, f"local-simulation-{provider_id}")
    return job
