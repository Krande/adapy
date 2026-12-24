"""Which run of the server died (server_runs.py): told from a rollout, a restart, a clean stop and
a database that was away; counted once, also by several instances; and the whole path with a real
server process that is killed while it answers many requests."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import sys
import threading
import time
import urllib.request

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("obstore")

from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest import failures as fl  # noqa: E402
from ada.comms.rest import server_runs as sr  # noqa: E402
from ada.comms.rest.failure_store import failure_store  # noqa: E402
from ada.comms.rest.storage import Storage  # noqa: E402

from .fake_tracker import FakeTracker  # noqa: E402
from .server_process import ROUTE, Server  # noqa: E402
from .test_worker_access import _settings  # noqa: E402

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
STORES = [
    "file",
    pytest.param("database", marks=pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")),
]


class World:
    """Runs of the server on one store, with a clock of the test's own."""

    def __init__(self, pool, storage, monkeypatch) -> None:
        self.pool, self.storage = pool, storage
        self.failures = failure_store(pool, storage)
        self.now = 1000.0
        self.away = False
        monkeypatch.setattr(sr.time, "monotonic", lambda: self.now)

    def run(self, instance: str) -> sr.ServerRun:
        store = sr.run_store(self.pool, self.storage, self.failures)
        return sr.ServerRun(store, instance=instance, recorder=fl.FailureRecorder(), in_flight=fl.InFlight())

    async def start(self, instance: str) -> sr.ServerRun:
        run = self.run(instance)
        await run.judge_at_start()
        await run.beat()
        await run.look()
        return run

    async def turn(self, *alive: sr.ServerRun, times: int = 1) -> None:
        """``times`` heartbeats of every run that is alive."""
        for _ in range(times):
            self.now += sr.BEAT_S
            if self.away:
                continue
            for run in alive:
                await run.beat()
                await run.look()

    async def age(self, seconds: float, column: str = "beat_at") -> None:
        """Make every record of a run ``seconds`` older."""
        if self.pool is not None:
            await self.pool.execute(
                f"UPDATE server_runs SET {column} = {column} - make_interval(secs => $1)", float(seconds)
            )
            return
        for name in await self.storage.list_server_state("runs"):
            run = json.loads(await self.storage.get_server_state(name))
            if run[column] is not None:
                run[column] -= seconds
            await self.storage.put_server_state(name, json.dumps(run).encode())

    async def listed(self) -> list[tuple]:
        return [(f["kind"], f["count"]) for f in await self.failures.list()]


@pytest.fixture(params=STORES)
def world(request, tmp_path, monkeypatch):
    loop = asyncio.new_event_loop()
    pool = None
    if request.param == "database":
        pool = loop.run_until_complete(db_module.init_pool(POSTGRES_URL))
        loop.run_until_complete(pool.execute("TRUNCATE failures, server_runs"))
    w = World(pool, Storage.from_settings(_settings(tmp_path)), monkeypatch)
    w.do = loop.run_until_complete
    yield w
    if pool is not None:
        loop.run_until_complete(pool.close())
    loop.close()


def _busy(run: sr.ServerRun, *routes: str) -> None:
    async def endpoint():
        pass

    endpoint.__module__ = "ada.comms.rest.app"
    for path in routes:
        route = type("Route", (), {"path": path})()
        run._in_flight.enter({"method": "GET", "path": "/secret", "route": route, "endpoint": endpoint})


def test_one_instance_the_next_start_judges(world, monkeypatch):
    monkeypatch.setattr(fl, "_is_ada_code", lambda *_: True)

    async def story():
        run = await world.start("one")
        _busy(run, "/a/{id}", "/b/{id}", "/b/{id}")
        await run.beat()
        await world.age(sr.SILENT_S + 1)
        await world.start("one")
        (row,) = await world.failures.list()
        assert (row["kind"], row["method"], row["route"]) == ("server_death", "GET", "/b/{id}")
        assert row["in_flight"] == {"GET /b/{id}": 2, "GET /a/{id}": 1}
        assert row["rss_kb"] > 1000 and row["instance"] == "one" and row["count"] == 1
        assert "secret" not in json.dumps(row)
        await world.start("one")
        assert await world.listed() == [("server_death", 1)], "judged once"

    world.do(story())


def test_a_quick_restart_is_judged_after_a_minute_of_silence(world):
    async def story():
        await world.start("one")
        second = await world.start("one")
        assert await world.listed() == [], "it may be alive beside this one"
        await world.turn(second, times=3)
        assert await world.listed() == []
        await world.turn(second, times=2)
        assert await world.listed() == [("server_death", 1)]
        (row,) = await world.failures.list()
        assert row["route"] is None and row["fp"] == fl.failure_fp(fl.SERVER_DEATH), "idle: the kind alone"

    world.do(story())


def test_several_instances_count_a_death_once(world):
    async def story():
        await world.start("dies")
        others = [await world.start(f"other-{i}") for i in range(3)]
        if world.pool is None:
            for _ in range(8):
                await world.turn(*others)
        else:
            for _ in range(8):
                world.now += sr.BEAT_S
                await asyncio.gather(*(r.beat() for r in others))
                await asyncio.gather(*(r.look() for r in others))
        assert await world.listed() == [("server_death", 1)]

    world.do(story())


def test_a_rollout_and_a_clean_stop_are_no_deaths(world):
    async def story():
        old = await world.start("pod-a")
        new = await world.start("pod-b")
        await old.stopping("SIGTERM")  # ... and killed while a stream was still open
        await world.turn(new, times=10)
        clean = await world.start("pod-c")
        await clean.stopping("SIGTERM")
        await clean.ended()
        await world.turn(new, times=10)
        await world.age(3600)
        await world.start("pod-d")
        # Stopped without a signal (from its own page), then started again.
        assert ("server_death", 1) in await world.listed(), "pod-b, silent for an hour, was never told to stop"
        assert len(await world.listed()) == 1

    world.do(story())


def test_a_database_that_was_away_is_no_death(world):
    async def story():
        a, b = await world.start("a"), await world.start("b")
        world.away = True
        await world.turn(a, b, times=20)
        world.away = False
        await world.turn(b)  # b is back before a
        await world.turn(b, times=3)
        assert await world.listed() == []
        await world.turn(a, b, times=10)
        assert await world.listed() == []
        # A new instance starts right after the outage, before the others are heard again.
        await world.age(600)
        c = await world.start("c")
        await world.turn(a, b, c)
        assert await world.listed() == [], "taken back by the runs themselves"

    world.do(story())


def test_a_run_that_beats_again_takes_only_its_own_death_back(world):
    async def story():
        await world.start("dead")
        hung, watcher = await world.start("hung"), await world.start("watcher")
        await world.turn(watcher, times=6)
        assert await world.listed() == [("server_death", 2)]
        await world.turn(hung, watcher, times=6)
        assert await world.listed() == [("server_death", 1)]

    world.do(story())


@pytest.mark.parametrize(
    ("signal_name", "instance", "ago", "listed"),
    [
        ("SIGTERM", "same", 100, [("server_restarted", 1)]),
        ("SIGTERM", "same", 130, []),
        ("SIGTERM", "another", 5, []),
        ("SIGINT", "same", 5, []),
    ],
)
@pytest.mark.parametrize("clean", [True, False])
def test_sigterm_and_a_start_of_the_same_instance_is_listed_as_restarted(
    world, signal_name, instance, ago, listed, clean
):
    async def story():
        run = await world.start("same")
        await run.stopping(signal_name)
        if clean:
            await run.ended()
        await world.age(ago, "stopping_at")
        await world.start(instance)
        assert await world.listed() == listed
        if listed:
            (row,) = await world.failures.list()
            assert row["post"] is False and row["rss_kb"] > 1000
        await world.start(instance)
        assert await world.listed() == listed

    world.do(story())


# ── Signals ─────────────────────────────────────────────────────────


def test_the_handlers_that_were_there_are_called_and_put_back(monkeypatch):
    calls = []

    def before(number, _frame):
        calls.append(number)

    class Store:
        async def stopping(self, _run_id, name):
            calls.append(name)

        async def ended(self, _run_id):
            calls.append("ended")

    original = signal.signal(signal.SIGTERM, before)
    try:

        async def story():
            run = sr.ServerRun(Store(), instance="x", recorder=fl.FailureRecorder(), in_flight=fl.InFlight())
            run._written = True
            run.watch_signals()
            assert signal.getsignal(signal.SIGTERM) is not before
            signal.raise_signal(signal.SIGTERM)
            signal.raise_signal(signal.SIGTERM)
            await asyncio.sleep(0.01)
            await run.ended()

        asyncio.run(story())
        assert signal.getsignal(signal.SIGTERM) is before
        assert calls == [signal.SIGTERM, signal.SIGTERM, "SIGTERM", "ended"]

        # Outside the main thread nothing is touched.
        def elsewhere():
            async def story():
                run = sr.ServerRun(Store(), instance="x", recorder=fl.FailureRecorder(), in_flight=fl.InFlight())
                run.watch_signals()

            asyncio.run(story())

        thread = threading.Thread(target=elsewhere)
        thread.start()
        thread.join()
        assert signal.getsignal(signal.SIGTERM) is before
    finally:
        signal.signal(signal.SIGTERM, original)


def test_a_slow_request_brings_a_heartbeat_forward_once(monkeypatch):
    in_flight = fl.InFlight()
    now = [100.0]
    monkeypatch.setattr(fl.time, "monotonic", lambda: now[0])
    in_flight.enter({"method": "GET", "path": "/x"})
    assert not in_flight.slow_since(0, seconds=1)
    now[0] += 1
    assert in_flight.slow_since(0, seconds=1)
    assert not in_flight.slow_since(in_flight.newest, seconds=1), "the last heartbeat told of it"
    in_flight.enter({"method": "GET", "path": "/healthz"})
    stream = in_flight.enter({"method": "GET", "path": "/events"})
    stream.stream = True
    now[0] += 5
    assert not in_flight.slow_since(1, seconds=1), "a probe and an event stream are no work in progress"
    assert in_flight.templates() == {"GET (no route)": 1}


# ── A real server ───────────────────────────────────────────────────

posix = pytest.mark.skipif(sys.platform == "win32", reason="signals of a POSIX server process")


def _requests(server: Server, n: int) -> None:
    """``n`` requests that never end by themselves."""

    def ask(i: int) -> None:
        try:
            urllib.request.urlopen(f"{server.base}/api/scopes/shared/blobs/slow-private-{i}?q=private", timeout=60)
        except OSError:
            pass

    for i in range(n):
        threading.Thread(target=ask, args=(i,), daemon=True).start()


class Records:
    """What the server process stored, read from beside it."""

    def __init__(self, folder, database_url: str) -> None:
        self.folder, self.url = folder, database_url

    def _read(self, fn):
        async def read():
            pool = await db_module.init_pool(self.url)
            storage = Storage.from_settings(_settings(self.folder))
            try:
                return await fn(pool, storage)
            finally:
                if pool is not None:
                    await pool.close()

        return asyncio.run(read())

    def clear(self) -> None:
        async def clear(pool, _storage):
            if pool is not None:
                await pool.execute("TRUNCATE failures, server_runs")

        self._read(clear)

    def failures(self) -> list[dict]:
        return self._read(lambda pool, storage: failure_store(pool, storage).list())

    def in_flight(self) -> dict:
        async def most(pool, storage):
            runs = await sr.run_store(pool, storage, failure_store(pool, storage)).others(
                "00000000-0000-0000-0000-000000000000"
            )
            return max((r["in_flight"] for r in runs), key=len, default={})

        return self._read(most)

    def wait(self, read, wanted, timeout: float = 30):
        deadline = time.monotonic() + timeout
        while True:
            got = read()
            if wanted(got):
                return got
            assert time.monotonic() < deadline, f"still {got!r}"
            time.sleep(0.2)


@pytest.fixture(params=STORES)
def records(request, tmp_path):
    r = Records(tmp_path, POSTGRES_URL if request.param == "database" else "")
    r.clear()
    return r


@posix
def test_a_killed_server_is_one_failure_with_its_route_and_memory(records):
    server = Server(records.folder, database_url=records.url)
    try:
        server.start()
        _requests(server, 25)
        records.wait(records.in_flight, lambda f: f.get(f"GET {ROUTE}") == 25)
        server.kill()
        server.start()
        (death,) = records.wait(records.failures, bool)
        assert (death["kind"], death["count"], death["route"]) == ("server_death", 1, ROUTE)
        assert death["in_flight"] == {f"GET {ROUTE}": 25} and death["rss_kb"] > 10_000
        assert "private" not in json.dumps(death)
        server.stop()
        server.start()
        time.sleep(sr.SILENT_S / 20)  # longer than the server's own silence, sped up
        assert [(f["kind"], f["count"]) for f in records.failures()] == [("server_death", 1)]
    finally:
        server.kill()


@posix
@pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")
def test_a_killed_server_becomes_one_issue(tmp_path):
    """The whole path: killed while many requests run, started again, one issue in the tracker,
    although the answer to its creation is lost."""
    records = Records(tmp_path, POSTGRES_URL)
    records.clear()
    tracker = FakeTracker()
    lost = []

    def lose_the_first_answer(when, method, path):
        if when == "after" and method == "POST" and not lost:
            lost.append(path)
            return "lost"

    tracker.trouble = lose_the_first_answer
    http, url = tracker.serve()

    async def point_at_the_tracker(pool, _storage):
        await pool.execute("TRUNCATE audit_issue_claims")
        for name, value in {"kind": "github", "repo": "o/r", "base_url": url, "token_env_name": "TRACKER_T"}.items():
            await db_module.set_setting(pool, f"audit.issue_target.{name}", value, updated_by=None)

    async def forget_the_tracker(pool, _storage):
        await pool.execute("DELETE FROM app_settings WHERE key LIKE 'audit.issue_target.%'")

    records._read(point_at_the_tracker)
    server = Server(tmp_path, database_url=POSTGRES_URL, TRACKER_T="t")
    try:
        server.start()
        _requests(server, 25)
        records.wait(records.in_flight, lambda f: f.get(f"GET {ROUTE}") == 25)
        server.kill()
        server.start()
        (death,) = records.wait(records.failures, lambda rows: rows and rows[0]["issue_number"])
        server.stop()
        server.start()
        time.sleep(4)
        (issue,) = tracker.issues
        assert lost and death["issue_number"] == 1 and death["issue_url"] == issue["html_url"]
        assert [(f["kind"], f["count"]) for f in records.failures()] == [("server_death", 1)]
        assert issue["title"] == f"server: died while answering GET {ROUTE} [{death['fp']}]"
        assert f"`GET {ROUTE}` × 25" in issue["body"]
        assert f"Last memory reading: {death['rss_kb'] / 1024:.0f} MB" in issue["body"]
        assert [x["name"] for x in issue["labels"]] == ["audit", "target:server"]
        assert "private" not in json.dumps(issue) and death["instance"] not in json.dumps(issue)
        print(issue["title"], issue["body"], sep="\n")
    finally:
        server.kill()
        http.shutdown()
        records._read(forget_the_tracker)


@posix
def test_sigterm_during_open_requests_is_a_restart_and_no_death(records):
    server = Server(records.folder, database_url=records.url)
    try:
        server.start()
        _requests(server, 3)
        records.wait(records.in_flight, bool)
        server.send(signal.SIGTERM)
        time.sleep(1)
        assert server.proc.poll() is None, "it waits for its requests"
        server.kill()
        server.start()
        (row,) = records.wait(records.failures, bool)
        assert (row["kind"], row["post"]) == ("server_restarted", False)
        time.sleep(3)
        assert len(records.failures()) == 1
    finally:
        server.kill()
