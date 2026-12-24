"""One record per run of the server, and from it: which run died.

A run writes a heartbeat every :data:`BEAT_S` with its memory use and the templates of the routes
it is answering. A run that goes silent without having been told to stop has DIED (killed, out of
memory, crashed) and is counted once as a ``server_death`` failure, by whoever changes its state in
the database first.

How a death is told from everything else:

* **Another run is up** (several instances, or a new one that has started): it watches. A run is
  dead when its heartbeat stood still for :data:`SILENT_S` of the watcher's own successful
  heartbeats. Clocks are never compared, and after a gap in the watcher's own heartbeats (the
  database was away, for everyone) it starts to watch anew.
* **Nobody was up** -- one instance only, the usual case: the next start judges, as nobody watched
  in between. What counts then: the last heartbeat is at least :data:`SILENT_S` older than this
  start (four heartbeats missed) and the run was never told to stop. A last heartbeat younger than
  that (a container restarted at once) may be a run that is alive beside this one: it is watched,
  as above, and counted a minute later.
* **Told to stop**: ``stopping_at`` is written when the signal comes, not when the shutdown is
  over: a rollout may kill a server that still waits for an open stream. Silence after that is no
  death. A server too busy to write even that, and killed for it, is one.
* **Restarted**: a stop by SIGTERM and a start of the SAME instance within :data:`RESTART_S` is
  what a failed liveness check looks like. It is listed as ``server_restarted``, never posted. (A
  rollout starts an instance of another name.)
* **Judged too soon** (a server that hung, or whose database was away while another one started):
  its next heartbeat finds its own state changed and takes the death back. A death is not posted
  before :data:`SETTLE_S` have passed, so that this comes first.

A server that is told to stop while its database is away can't write so, and reads as dead.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Protocol

from ada.config import logger

from . import db as db_module
from .failure_store import FailureStore, FileFailureStore
from .failures import (
    SERVER_DEATH,
    SERVER_RESTARTED,
    Failure,
    FailureRecorder,
    InFlight,
    failure_fp,
)
from .storage import Storage

BEAT_S = 15.0
SILENT_S = 60.0
#: A gap in the watcher's own heartbeats after which it knows nothing about the others'.
GAP_S = 2.5 * BEAT_S
RESTART_S = 120.0
SETTLE_S = 60.0
#: A request that has run for SLOW_S brings the next heartbeat forward, at most every EARLY_S, so
#: that the record names it if it is the one that kills the server.
SLOW_S = 1.0
EARLY_S = 5.0
KEEP_DAYS = 7
_STORE_TIMEOUT_S = 10.0


def instance_name(port: int) -> str:
    """Which server this is, the same after a restart: the host (a pod's own name) and the port."""
    host = os.environ.get("HOSTNAME", "").strip() or socket.gethostname()
    return f"{host}:{port}"


def resident_kb() -> int | None:
    """The memory this process holds now."""
    try:
        with open("/proc/self/statm") as f:
            return int(f.read().split()[1]) * os.sysconf("SC_PAGE_SIZE") // 1024
    except (OSError, ValueError, IndexError, AttributeError):
        pass
    try:
        import psutil

        return psutil.Process().memory_info().rss // 1024
    except Exception:  # noqa: BLE001 - the reading is left out
        return None


def run_failure(run: dict, *, restarted: bool = False) -> Failure:
    """The failure a dead (or restarted) run is counted as: told by the route it was answering
    most requests of, or by its kind alone when it was answering none."""
    in_flight = run["in_flight"] or {}
    method = route = None
    if in_flight and not restarted:
        busiest = min(in_flight, key=lambda label: (-in_flight[label], label))
        method, route = busiest.split(" ", 1)
    kind = SERVER_RESTARTED if restarted else SERVER_DEATH
    return Failure(
        failure_fp(kind, route=route, method=method),
        kind,
        route=route,
        method=method,
        version=run["version"],
        post=not restarted,
        first_seen=run["beat_at"],
        last_seen=run["beat_at"],
        instance=run["instance"],
        rss_kb=run["rss_kb"],
        in_flight=in_flight,
        settle_at=datetime.now(timezone.utc) + timedelta(seconds=SETTLE_S),
    )


# ── Where the runs are kept ─────────────────────────────────────────
#
# A run is a dict: run_id, instance, version, beat_at, silent_s, beats, rss_kb, in_flight,
# stopping (bool).


class RunStore(Protocol):
    async def beat(self, run_id: str, *, instance: str, version, rss_kb, in_flight: dict) -> bool:
        """Write a heartbeat (the first one makes the record). True when the run had been judged:
        its failure is taken back."""

    async def others(self, run_id: str) -> list[dict]:
        """The runs in state ``running`` but this one."""

    async def stopped_by_sigterm(self, instance: str, within_s: float) -> list[dict]: ...

    async def judge(self, run: dict, failure: Failure) -> bool:
        """Count ``run`` as ``failure``, unless it was judged already or beat since it was read."""

    async def stopping(self, run_id: str, signal_name: str | None) -> None: ...

    async def ended(self, run_id: str) -> None: ...

    async def tidy(self) -> None: ...


class PgRunStore:
    def __init__(self, pool) -> None:
        self._pool = pool

    async def beat(self, run_id, *, instance, version, rss_kb, in_flight) -> bool:
        return await db_module.beat_server_run(
            self._pool, run_id, instance=instance, version=version, rss_kb=rss_kb, in_flight=in_flight
        )

    async def others(self, run_id) -> list[dict]:
        return await db_module.other_server_runs(self._pool, run_id)

    async def stopped_by_sigterm(self, instance, within_s) -> list[dict]:
        return await db_module.server_runs_stopped_by_sigterm(self._pool, instance, within_s)

    async def judge(self, run, failure) -> bool:
        return await db_module.judge_server_run(self._pool, run, failure)

    async def stopping(self, run_id, signal_name) -> None:
        await db_module.mark_server_run_stopping(self._pool, run_id, signal_name)

    async def ended(self, run_id) -> None:
        await db_module.mark_server_run_ended(self._pool, run_id)

    async def tidy(self) -> None:
        await db_module.tidy_server_runs(self._pool, keep_days=KEEP_DAYS)


class FileRunStore:
    """Without a database: one small file per run beside the file of failures. A clean end removes
    it. One process at a time judges here, as such a server is a single one."""

    FOLDER = "runs"

    def __init__(self, storage: Storage, failures: FileFailureStore) -> None:
        self._storage = storage
        self._failures = failures
        #: A heartbeat and a stop at once each read the file and write it back.
        self._lock = asyncio.Lock()

    def _name(self, run_id: str) -> str:
        return f"{self.FOLDER}/{run_id}.json"

    async def _read(self, name: str) -> dict | None:
        data = await self._storage.get_server_state(name)
        try:
            return json.loads(data) if data is not None else None
        except ValueError:
            return None

    async def _write(self, run: dict) -> None:
        await self._storage.put_server_state(self._name(run["run_id"]), json.dumps(run).encode())

    async def _all(self) -> list[dict]:
        found = [await self._read(name) for name in await self._storage.list_server_state(self.FOLDER)]
        return [r for r in found if r is not None]

    @staticmethod
    def _view(run: dict) -> dict:
        beat_at = datetime.fromtimestamp(run["beat_at"], timezone.utc)
        silent_s = time.time() - run["beat_at"]
        return {**run, "beat_at": beat_at, "silent_s": silent_s, "stopping": run["stopping_at"] is not None}

    async def beat(self, run_id, *, instance, version, rss_kb, in_flight) -> bool:
        async with self._lock:
            old = await self._read(self._name(run_id)) or {"beats": 0, "stopping_at": None, "stop_signal": None}
            judged = old.get("failure_fp")
            run = {**old, "run_id": run_id, "instance": instance, "version": version, "rss_kb": rss_kb}
            run.update(in_flight=in_flight, beat_at=time.time(), beats=old["beats"] + 1)
            await self._write({**run, "state": "running", "failure_fp": None})
        if judged:
            await self._failures.take_back(judged)
        return bool(judged)

    async def others(self, run_id) -> list[dict]:
        return [self._view(r) for r in await self._all() if r["run_id"] != run_id and r["state"] == "running"]

    async def stopped_by_sigterm(self, instance, within_s) -> list[dict]:
        since = time.time() - within_s
        return [
            self._view(r)
            for r in await self._all()
            if r["instance"] == instance
            and r["stop_signal"] == "SIGTERM"
            and r["stopping_at"] >= since
            and r["state"] in ("running", "ended")
        ]

    async def judge(self, run, failure) -> bool:
        now = await self._read(self._name(run["run_id"]))
        restarted = failure.kind == SERVER_RESTARTED
        if now is None or now["state"] not in (("running", "ended") if restarted else ("running",)):
            return False
        if not restarted and (now["beats"] != run["beats"] or now["stopping_at"] is not None):
            return False
        await self._write({**now, "state": "restarted" if restarted else "dead", "failure_fp": failure.fp})
        await self._failures.add([failure])
        return True

    async def stopping(self, run_id, signal_name) -> None:
        async with self._lock:
            run = await self._read(self._name(run_id))
            if run is not None:
                await self._write({**run, "stopping_at": time.time(), "stop_signal": signal_name})

    async def ended(self, run_id) -> None:
        run = await self._read(self._name(run_id))
        if run is not None and run["stop_signal"] == "SIGTERM":
            await self._write({**run, "state": "ended"})
        else:
            await self._storage.delete_server_state(self._name(run_id))

    async def tidy(self) -> None:
        now = time.time()
        for run in await self._all():
            silent = now - run["beat_at"]
            over = run["state"] != "running" or run["stopping_at"] is not None
            if (over and silent > 10 * RESTART_S) or silent > KEEP_DAYS * 86400:
                await self._storage.delete_server_state(self._name(run["run_id"]))


def run_store(pool, storage: Storage, failures: FailureStore) -> RunStore:
    if pool is not None:
        return PgRunStore(pool)
    assert isinstance(failures, FileFailureStore)
    return FileRunStore(storage, failures)


# ── This run ────────────────────────────────────────────────────────


class ServerRun:
    """This process's own run: its heartbeat, its stop, and its watch over the others."""

    def __init__(self, store: RunStore, *, instance: str, recorder: FailureRecorder, in_flight: InFlight) -> None:
        self.run_id = str(uuid.uuid4())
        self.instance = instance
        self._store = store
        self._recorder = recorder
        self._in_flight = in_flight
        self._written = False
        self._stopping = False
        self._warned = False
        #: The newest request the last heartbeat knew of.
        self._told = 0
        self._last_look: float | None = None
        #: Per other run: its count of heartbeats, and for how long it has stood there.
        self._watched: dict[str, tuple[int, float]] = {}
        self._looks = 0
        self._tasks: set[asyncio.Task] = set()
        self._handlers: dict[int, tuple] = {}

    async def beat(self) -> None:
        self._told = self._in_flight.newest
        taken_back = await self._store.beat(
            self.run_id,
            instance=self.instance,
            version=self._recorder.version,
            rss_kb=resident_kb(),
            in_flight=self._in_flight.templates(),
        )
        self._written = True
        if taken_back:
            logger.warning("server runs: this run was silent for so long that it was counted as dead; taken back")

    async def judge_at_start(self) -> None:
        """Judge the runs before this one that nobody watched."""
        for run in await self._store.stopped_by_sigterm(self.instance, RESTART_S):
            await self._store.judge(run, run_failure(run, restarted=True))
        for run in await self._store.others(self.run_id):
            if run["silent_s"] >= SILENT_S and not run["stopping"]:
                await self._count_death(run)
        await self._store.tidy()

    async def look(self) -> None:
        """After an own heartbeat: which others stood still meanwhile?"""
        now = time.monotonic()
        passed = now - self._last_look if self._last_look is not None else None
        self._last_look = now
        if passed is None or passed > GAP_S:
            self._watched, passed = {}, 0.0
        seen: dict[str, tuple[int, float]] = {}
        for run in await self._store.others(self.run_id):
            if run["stopping"]:
                continue
            beats, still = self._watched.get(run["run_id"], (None, 0.0))
            still = still + passed if beats == run["beats"] else 0.0
            if still >= SILENT_S:
                await self._count_death(run)
            else:
                seen[run["run_id"]] = (run["beats"], still)
        self._watched = seen
        self._looks += 1
        if self._looks % 240 == 0:
            await self._store.tidy()

    async def _count_death(self, run: dict) -> None:
        if await self._store.judge(run, run_failure(run)):
            logger.error(
                "server runs: a run of version %s died without being told to stop; last memory reading %s kB",
                run["version"],
                run["rss_kb"],
            )

    async def loop(self) -> None:
        """Background task: heartbeats, and the watch over the other runs. The store being away
        is told once; nobody is judged by what was missed meanwhile (:meth:`look`)."""
        started = False
        next_beat = 0.0
        last = -EARLY_S
        while True:
            now = time.monotonic()
            due = now >= next_beat
            if due or (now - last >= EARLY_S and self._in_flight.slow_since(self._told, seconds=SLOW_S)):
                last = now
                if due:
                    next_beat = now + BEAT_S
                    self._recorder.forget_old_users()
                try:
                    async with asyncio.timeout(_STORE_TIMEOUT_S):
                        if not started:
                            await self.judge_at_start()
                            started = True
                        await self.beat()
                        if due:
                            await self.look()
                    self._warned = False
                except Exception as exc:  # noqa: BLE001 - the next heartbeat tries again
                    if not self._warned:
                        logger.warning("server runs: no heartbeat could be written (%s)", type(exc).__name__)
                    self._warned = True
            await asyncio.sleep(min(SLOW_S, BEAT_S))

    # ── Its end ──

    async def stopping(self, signal_name: str | None = None) -> None:
        """Record that this run was told to stop. Never raises."""
        if self._stopping or not self._written:
            return
        self._stopping = True
        try:
            async with asyncio.timeout(_STORE_TIMEOUT_S):
                await self._store.stopping(self.run_id, signal_name)
        except Exception as exc:  # noqa: BLE001 - a clean end may still be written
            logger.warning("server runs: the stop could not be recorded (%s)", type(exc).__name__)

    async def ended(self) -> None:
        """Record a clean end. Never raises."""
        self.restore_signals()
        for task in list(self._tasks):
            await task
        if not self._written:
            return
        try:
            async with asyncio.timeout(_STORE_TIMEOUT_S):
                await self._store.ended(self.run_id)
        except Exception as exc:  # noqa: BLE001 - the server stops anyway
            logger.warning("server runs: the end could not be recorded (%s)", type(exc).__name__)

    def watch_signals(self) -> None:
        """Hear of a stop when it is asked for: the app's own shutdown comes only after the open
        connections have ended. The handlers that were there are called as before. Only in the main
        thread, where signals are handled, and only where a server has set a handler."""
        if threading.current_thread() is not threading.main_thread():
            return
        loop = asyncio.get_running_loop()
        for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
            signum = getattr(signal, name, None)
            before = signal.getsignal(signum) if signum is not None else None
            if not callable(before) or before is signal.default_int_handler:
                continue

            def told(number, frame, name=name, before=before) -> None:
                try:
                    loop.call_soon_threadsafe(self._told_to_stop, name)
                except RuntimeError:  # the loop has closed
                    pass
                before(number, frame)

            signal.signal(signum, told)
            self._handlers[signum] = (told, before)

    def _told_to_stop(self, name: str) -> None:
        task = asyncio.ensure_future(self.stopping(name))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def restore_signals(self) -> None:
        for signum, (ours, before) in self._handlers.items():
            if signal.getsignal(signum) is ours:
                signal.signal(signum, before)
        self._handlers = {}
