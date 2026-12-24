"""The server's own failures in the issue tracker (failure_issues.py): one issue per fingerprint,
brought up to date and reopened, with nothing personal in it, within limits, and through a tracker
that loses its answers, is slow or refuses."""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

from ada.comms.rest import audit_issue  # noqa: E402
from ada.comms.rest import issue_client  # noqa: E402
from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest import failure_issues as fi  # noqa: E402
from ada.comms.rest import failures as fl  # noqa: E402
from ada.comms.rest.db import failures as db_failures  # noqa: E402
from ada.comms.rest.routes import admin_audit_perf as bot  # noqa: E402

from .fake_tracker import FakeTracker  # noqa: E402

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
pytestmark = pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")

ROUTE = "/api/things/{key:path}"


class World:
    def __init__(self, pool, do, monkeypatch) -> None:
        self.pool, self.do = pool, do
        self.tracker = FakeTracker()
        self.config: dict | None = {
            **{"kind": "github", "repo": "o/r", "base_url": None, "token": "t", "token_env": "T"},
            **{"attach_bundle": False, "bundle_max_mb": 1, "host_exposure": "internet"},
        }

        async def config(_pool):
            return self.config

        def client(_kind, *, repo, token, base_url=None):
            return issue_client.GitHubClient(
                repo=repo, token=token, base_url="https://tracker.example", transport=self.tracker.transport()
            )

        monkeypatch.setattr(bot, "load_issue_target_config", config)
        monkeypatch.setattr(issue_client, "build_client", client)

    async def fail(self, exc_type: str = "KeyError", **over) -> str:
        fp = fl.failure_fp(fl.ROUTE_ERROR, route=ROUTE, method="GET", status=500, exc_type=exc_type)
        what = dict(route=ROUTE, method="GET", status=500, exc_type=exc_type, frames=["ada.x:f"], version="1", users=1)
        failure = fl.Failure(fp, fl.ROUTE_ERROR, **{**what, **over})
        async with self.pool.acquire() as conn, conn.transaction():
            await db_module.add_failures(conn, [failure])
        return fp

    async def tick(self) -> None:
        await db_module.settle_issue_bot_claims(self.pool)
        await fi.post_failures(self.pool)

    async def later(self, hours: float) -> None:
        for column in ("issue_bot_synced_at", "issue_bot_next_at", "issue_opened_at", "settle_at"):
            await self.pool.execute(
                f"UPDATE failures SET {column} = {column} - make_interval(secs => $1)", hours * 3600
            )

    async def row(self) -> dict:
        (row,) = await db_module.list_failures(self.pool)
        return row


@pytest.fixture
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    pool = loop.run_until_complete(db_module.init_pool(POSTGRES_URL))
    loop.run_until_complete(pool.execute("TRUNCATE failures, server_runs, audit_issue_claims"))
    yield World(pool, loop.run_until_complete, monkeypatch)
    loop.run_until_complete(pool.close())
    loop.close()


def test_one_issue_that_is_brought_up_to_date_and_reopened(world):
    async def story():
        fp = await world.fail()
        await world.tick()
        (issue,) = world.tracker.issues
        assert issue["title"] == f"server: GET {ROUTE} failed with 500 (KeyError) [{fp}]"
        assert audit_issue.issue_fps(issue_client._parse_issue(issue)) == [fp]
        assert [x["name"] for x in issue["labels"]] == ["audit", "target:server"]
        assert "Seen 1 time, by about 1 user;" in issue["body"] and "`ada.x:f`" in issue["body"]
        row = await world.row()
        assert (row["issue_bot_status"], row["issue_number"], row["issue_url"]) == ("done", 1, issue["html_url"])

        await world.fail(version="2")
        calls = len(world.tracker.calls)
        await world.tick()
        assert len(world.tracker.calls) == calls, "not more often than every few hours"
        await world.later(7)
        await world.tick()
        assert "Seen 2 times, by about 2 users;" in issue["body"] and "Version: `2`" in issue["body"]
        assert issue["body"].count("Seen") == 1 and world.tracker.comments == {}
        await world.later(7)
        await world.tick()
        assert len(world.tracker.issues) == 1

        issue["state"] = "closed"
        await world.later(7)
        await world.tick()
        assert issue["state"] == "closed", "it has not happened again"
        await world.fail()
        await world.tick()
        assert issue["state"] == "open" and world.tracker.comments[1][0].startswith("**Reopened")
        issue.update(state="closed", state_reason="not_planned")
        await world.fail()
        await world.later(7)
        await world.tick()
        assert issue["state"] == "closed" and "not planned" in (await world.row())["issue_bot_last_error"]

    world.do(story())


def test_what_is_only_listed_and_what_is_not_settled_is_not_posted(world):
    async def story():
        await world.fail("A", status=503, post=False)
        await world.tick()
        soon = datetime.now(timezone.utc) + timedelta(seconds=60)
        await world.fail("B", settle_at=soon)
        old = datetime.now(timezone.utc) - timedelta(days=8)
        await world.fail("C", first_seen=old, last_seen=old)
        await world.tick()
        assert world.tracker.issues == []
        await world.later(1)
        await world.tick()
        assert len(world.tracker.issues) == 1 and "(B)" in world.tracker.issues[0]["title"]

    world.do(story())


def test_at_most_so_many_new_issues_a_day(world):
    async def story():
        for i in range(db_failures.NEW_ISSUES_PER_DAY + 2):
            await world.fail(f"E{i}")
        for _ in range(3):
            await asyncio.gather(world.tick(), world.tick())
        assert len(world.tracker.issues) == db_failures.NEW_ISSUES_PER_DAY
        # One that has its issue is still brought up to date.
        await world.fail("E0")
        await world.later(7)
        await world.tick()
        assert sum("Seen 2 times" in i["body"] for i in world.tracker.issues) == 1
        await world.later(18)
        await world.tick()
        assert len(world.tracker.issues) == db_failures.NEW_ISSUES_PER_DAY + 2

    world.do(story())


def test_without_a_tracker_it_waits_in_the_list(world):
    async def story():
        config, world.config = world.config, None
        await world.fail()
        await world.tick()
        assert (await world.row())["issue_bot_status"] is None
        world.config = config
        await world.tick()
        assert len(world.tracker.issues) == 1

    world.do(story())


def _trouble(when_, method_, what):
    return lambda when, method, path: what if (when, method) == (when_, method_) else None


@pytest.mark.parametrize(
    ("trouble", "status", "again"),
    [
        (_trouble("after", "POST", "lost"), "failed", True),
        (_trouble("before", "GET", "lost"), "failed", True),
        (_trouble("before", "POST", 502), "failed", True),
        (_trouble("before", "POST", 0.3), "done", False),
        (_trouble("before", "GET", 401), "failed", False),
        (_trouble("before", "POST", 422), "failed", False),
    ],
)
def test_a_tracker_that_loses_answers_is_slow_or_refuses(world, trouble, status, again):
    async def story():
        await world.fail()
        world.tracker.trouble = trouble
        await asyncio.gather(world.tick(), world.tick())
        row = await world.row()
        assert (row["issue_bot_status"], row["issue_bot_next_at"] is not None) == (status, again)
        world.tracker.trouble = lambda *_: None
        await world.later(0.1)
        await world.tick()
        assert len(world.tracker.issues) == (1 if again or status == "done" else 0)
        # A refusal is asked again only when the failure happens again, hours later.
        await world.fail()
        await world.later(7)
        await world.tick()
        assert len(world.tracker.issues) == 1 and "Seen 2 times" in world.tracker.issues[0]["body"]

    world.do(story())


def test_the_tracker_gets_only_the_stored_fields(world):
    async def story():
        await world.fail(instance="host-name:1", rss_kb=2048, in_flight={"GET plugin route": 2})
        row = await world.row()
        death = {**row, "kind": fl.SERVER_DEATH, "route": fl.PLUGIN_ROUTE}
        for text in (fi.title(row), fi.body(row, None), fi.title(death), fi.body(death, None)):
            assert "host-name" not in text
        assert "Last memory reading: 2 MB" in fi.body(death, None)
        assert "`GET plugin route` × 2" in fi.body(death, None)
        assert "no request" not in fi.body(death, None).lower()
        assert "No request was" in fi.body({**death, "in_flight": {}}, None)

    world.do(story())


def test_a_server_failure_is_not_offered_for_a_recheck(world):
    async def story():
        await world.fail()
        await world.tick()
        assert await bot._open_issue_fps(world.config) == []
        dashboard = await audit_issue.rebuild_dashboard_issue(bot._forge_client(world.config), last_run=None)
        assert dashboard["tracked"] == 1
        assert json.dumps(world.tracker.issues).count(ROUTE) >= 2

    world.do(story())
