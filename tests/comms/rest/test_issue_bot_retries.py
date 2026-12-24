"""The issue bot takes up again what it could not finish (migration 068): a claim whose server died,
and a tracker that could not be reached. The tries end, and a repeated sync says nothing twice."""

from __future__ import annotations

import asyncio
import os

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("asyncpg")

import httpx  # noqa: E402

from ada.comms.rest import audit_issue  # noqa: E402
from ada.comms.rest import issue_client  # noqa: E402
from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest.issue_client import IssueClientError, worth_retrying  # noqa: E402
from ada.comms.rest.routes import admin_audit_perf as bot  # noqa: E402

from .fake_tracker import FakeTracker  # noqa: E402

POSTGRES_URL = os.environ.get("ADA_TEST_POSTGRES_URL", "").strip()
needs_postgres = pytest.mark.skipif(not POSTGRES_URL, reason="ADA_TEST_POSTGRES_URL not set")


def _from(exc: Exception, cause: Exception) -> Exception:
    exc.__cause__ = cause
    return exc


@pytest.mark.parametrize(
    ("exc", "again"),
    [
        (_from(IssueClientError("x"), httpx.ConnectError("x")), True),
        (_from(IssueClientError("x"), httpx.ReadTimeout("x")), True),
        (IssueClientError("the listing fills more than 100 pages"), False),
        (IssueClientError("x", status=500), True),
        (IssueClientError("x", status=429), True),
        (IssueClientError("x", status=403, body="API rate limit exceeded"), True),
        (IssueClientError("x", status=403), False),
        (IssueClientError("x", status=401), False),
        (IssueClientError("x", status=404), False),
        (IssueClientError("x", status=422), False),
        (ConnectionResetError(), True),
        (KeyError("x"), False),
    ],
)
def test_what_is_worth_another_try(exc, again):
    assert worth_retrying(exc) is again


@pytest.fixture
def world(monkeypatch):
    loop = asyncio.new_event_loop()
    pool = loop.run_until_complete(db_module.init_pool(POSTGRES_URL))
    tracker = FakeTracker()

    async def config(_pool):
        return {
            **{"kind": "github", "repo": "o/r", "base_url": None, "token": "t", "token_env": "T"},
            **{"attach_bundle": False, "bundle_max_mb": 1, "host_exposure": "internet"},
        }

    def client(_kind, *, repo, token, base_url=None):
        return issue_client.GitHubClient(
            repo=repo, token=token, base_url="https://tracker.example", transport=tracker.transport()
        )

    monkeypatch.setattr(bot, "load_issue_target_config", config)
    monkeypatch.setattr(issue_client, "build_client", client)
    loop.run_until_complete(
        pool.execute(
            "TRUNCATE audit_log, audit_runs, audit_issue_claims, audit_issue_rechecks RESTART IDENTITY CASCADE"
        )
    )
    yield pool, loop.run_until_complete, tracker
    loop.run_until_complete(pool.close())
    loop.close()


async def _failed_conversion(pool, **over) -> None:
    row = dict(user_sub="u", action="convert", target_format="glb", status="failed", error="boom", key="a.step")
    await db_module.insert_audit(pool, **{**row, "scope_kind": "shared", "scope_id": None, **over})


async def _tick(pool) -> bool:
    """One turn of the bot over the conversions: whether there was one to sync."""
    await db_module.settle_issue_bot_claims(pool)
    row = await db_module.claim_failed_conversion_for_issue_bot(pool)
    if row is not None:
        await bot.run_issue_bot_for_conversion(pool, row)
    return row is not None


async def _state(pool, table: str = "audit_log") -> tuple:
    r = await pool.fetchrow(
        f"SELECT issue_bot_status, issue_bot_attempts,"
        f" EXTRACT(EPOCH FROM issue_bot_next_at - NOW())::float8 AS wait FROM {table} ORDER BY id LIMIT 1"
    )
    return r["issue_bot_status"], r["issue_bot_attempts"], r["wait"]


async def _pass(pool, seconds: float, table: str = "audit_log") -> None:
    await pool.execute(f"UPDATE {table} SET issue_bot_next_at = issue_bot_next_at - make_interval(secs => $1)", seconds)


@needs_postgres
def test_a_tracker_that_is_away_is_tried_with_a_growing_wait_and_an_end(world):
    pool, do, tracker = world

    async def story():
        await _failed_conversion(pool)
        tracker.trouble = lambda when, method, path: 503
        for n, wait in enumerate(db_module.ISSUE_RETRY_S, start=1):
            assert await _tick(pool)
            status, attempts, left = await _state(pool)
            assert (status, attempts) == ("failed", n) and wait - 5 < left <= wait
            assert not await _tick(pool), "not before its time"
            await _pass(pool, wait)
        assert await _tick(pool)
        assert await _state(pool) == ("failed", len(db_module.ISSUE_RETRY_S) + 1, None)
        assert not await _tick(pool)
        assert await db_module.count_unposted_audit_failures(pool) == {"old": 0, "given_up": 1}
        # By hand it starts anew.
        tracker.trouble = lambda *_: None
        assert await db_module.reset_audit_log_issue_bot(pool, 1)
        assert await _tick(pool)
        assert (await _state(pool))[:2] == ("done", 1) and len(tracker.issues) == 1

    do(story())


@needs_postgres
def test_a_refusal_and_the_old_failed_rows_are_not_tried_again(world):
    pool, do, tracker = world

    async def story():
        await _failed_conversion(pool)
        await _failed_conversion(pool, key="b.step", error="other")
        await pool.execute("UPDATE audit_log SET issue_bot_status = 'failed' WHERE id = 1")
        tracker.trouble = lambda when, method, path: 401
        assert await _tick(pool) and not await _tick(pool)
        assert (await _state(pool)) == ("failed", 0, None)
        assert await db_module.count_unposted_audit_failures(pool) == {"old": 1, "given_up": 1}

    do(story())


@needs_postgres
def test_an_answer_that_was_lost_opens_one_issue_and_counts_once(world):
    pool, do, tracker = world

    async def story():
        await _failed_conversion(pool)
        tracker.trouble = lambda when, method, path: "lost" if (when, method) == ("after", "POST") else None
        assert await _tick(pool)
        assert (await _state(pool))[0] == "failed" and len(tracker.issues) == 1
        tracker.trouble = lambda *_: None
        await _pass(pool, 60)
        assert await _tick(pool)
        assert (await _state(pool))[0] == "done" and len(tracker.issues) == 1
        assert audit_issue.occurrences(tracker.issues[0]["body"]).popitem()[1][0] == 1
        # The same failure again is one more; its lost answer changes nothing.
        await _failed_conversion(pool)
        tracker.trouble = lambda when, method, path: "lost" if (when, method) == ("after", "PATCH") else None
        await _tick(pool)
        tracker.trouble = lambda *_: None
        await _pass(pool, 60)
        assert await _tick(pool)
        assert audit_issue.occurrences(tracker.issues[0]["body"]).popitem()[1][0] == 2
        assert len(tracker.issues) == 1 and tracker.comments == {}

    do(story())


@needs_postgres
def test_a_claim_ends_when_its_server_died_and_not_while_it_syncs(world, monkeypatch):
    pool, do, tracker = world

    async def story():
        await _failed_conversion(pool)
        assert await db_module.claim_failed_conversion_for_issue_bot(pool)  # ... and the server dies
        assert not await _tick(pool)
        await _pass(pool, db_module.ISSUE_CLAIM_S)
        assert await _tick(pool)
        assert (await _state(pool))[:2] == ("done", 2)
        # A claim from before there was an end to one gets one.
        await pool.execute("UPDATE audit_log SET issue_bot_status = 'syncing', issue_bot_next_at = NULL")
        assert not await _tick(pool)
        await _pass(pool, db_module.ISSUE_CLAIM_S)
        assert await _tick(pool)
        # A row that ends every server is given up.
        await pool.execute(
            "UPDATE audit_log SET issue_bot_status = 'syncing', issue_bot_next_at = NOW(), issue_bot_attempts = 6"
        )
        assert not await _tick(pool)
        assert await _state(pool) == ("failed", 6, None)

        # A sync that takes longer than a claim lasts keeps it.
        await db_module.reset_audit_log_issue_bot(pool, 1)
        monkeypatch.setattr(db_module, "ISSUE_CLAIM_S", 0.15)
        monkeypatch.setattr(db_module.issue_bot, "ISSUE_CLAIM_S", 0.15)
        tracker.trouble = lambda when, method, path: 0.6 if when == "before" else None
        row = await db_module.claim_failed_conversion_for_issue_bot(pool)
        await _pass(pool, 15 * 60 - 0.15)
        sync = asyncio.create_task(bot.run_issue_bot_for_conversion(pool, row))
        await asyncio.sleep(0.4)
        assert await db_module.claim_failed_conversion_for_issue_bot(pool) is None
        await sync
        assert (await _state(pool))[0] == "done"

    do(story())


@needs_postgres
def test_a_verdict_is_said_once(world):
    pool, do, tracker = world

    async def story():
        await _failed_conversion(pool)
        await _tick(pool)
        fp = audit_issue.issue_fps(issue_client._parse_issue(tracker.issues[0]))[0]
        run = await db_module.create_audit_run(pool, scope="shared", worker_pool=None, trigger="issue-recheck")
        await db_module.create_issue_recheck(pool, fp=fp, run_id=run["id"], cells=[("a.step", "glb")], created_by=None)
        await _failed_conversion(pool, status="done", error=None, audit_run_id=run["id"])
        await pool.execute("UPDATE audit_runs SET status = 'finished', finished_at = NOW()")

        def comment_lost(when, method, path):
            return "lost" if when == "after" and path.endswith("/comments") else None

        tracker.trouble = comment_lost
        await bot.run_issue_bot_for(pool, await db_module.claim_audit_run_for_issue_bot(pool))
        status, attempts, left = await _state(pool, "audit_runs")
        assert (status, attempts) == ("failed", 1) and left > 0
        tracker.trouble = lambda *_: None
        await _pass(pool, 60, "audit_runs")
        again = await db_module.claim_audit_run_for_issue_bot(pool)
        assert again["issue_bot_attempts"] == 2
        await bot.run_issue_bot_for(pool, again)
        assert (await _state(pool, "audit_runs"))[0] == "done"
        assert len(tracker.comments[1]) == 1 and tracker.issues[0]["state"] == "closed"
        assert (await db_module.latest_rechecks(pool, [fp]))[fp]["verdict"] == "fixed"

    do(story())
