"""The end of a sharing in time, and what is cleared from storage after it."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import os
import uuid
from types import SimpleNamespace

import pytest

from ada.comms.rest import db as dbm
from ada.comms.rest import private_tmp, report_share, report_share_sweep
from ada.comms.rest.issue_client import IssueRef
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import SHARE_MARKER, ShareEnded, Storage

from .report_share_site import POSTGRES_URL, STL, Jobs, needs_postgres, with_jobs

URL = "https://forge.invalid/o/r/issues/7"


def _utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _tick(site, client=None, *, sweeping=True, **later):
    now = _utc() + dt.timedelta(**later)
    site.run(
        lambda: report_share_sweep.tick(
            site.ctx.storage, site.ctx.jobs, site.pool, now=now, sweeping=sweeping, client=client or Tracker()
        )
    )


def _row(site, shared) -> dict:
    return site.run(dbm.get_report_share, site.pool, shared["id"])


class Tracker:
    """A forge that answers with ``issue``, or not at all."""

    def __init__(self, issue: IssueRef | None = None):
        self.issue, self.asked = issue, 0

    async def get_issue(self, _number):
        self.asked += 1
        if self.issue is None:
            raise ConnectionError("away")
        return self.issue


def _issue(closed: dt.datetime | None, url=URL) -> IssueRef:
    state = "open" if closed is None else "closed"
    at = closed.isoformat() if closed else None
    return IssueRef(number=7, title="t", body=None, html_url=url, labels=[], state=state, closed_at=at)


def _with_issue(site):
    shared = site.share()
    site.sql("UPDATE issue_reports SET issue_number = 7, issue_url = $2 WHERE id = $1::uuid", shared["id"], URL)
    return shared


# ── In time ──────────────────────────────────────────────────────────────────────────────────────


@needs_postgres
def test_a_share_ends_180_days_after_the_report(site):
    shared = site.share()
    _tick(site, days=179)
    assert _row(site, shared)["ended_at"] is None and shared["key"] in site.stored(shared["scope"])
    _tick(site, days=181)
    row = _row(site, shared)
    assert (row["end_reason"], row["ended_by"], row["purged_at"] is not None) == ("expired", None, True)
    assert site.stored(shared["scope"]) == []


@needs_postgres
def test_no_copy_is_read_past_its_end_even_when_no_job_ran(site):
    shared = site.share()
    opened = site.open(shared).json()
    site.sql("UPDATE report_shares SET expires_at = NOW() - INTERVAL '1 second'")
    assert site.get(opened).status_code == 410
    assert site.open(shared).status_code == 410
    assert site.client.get(f"/api/feedback/{shared['id']}/share").json()["shared"] is False


@needs_postgres
def test_a_share_ends_30_days_after_its_issue_was_closed(site):
    shared, closed = _with_issue(site), _utc()
    tracker = Tracker(_issue(closed))
    _tick(site, tracker, days=1)
    told = site.client.get(f"/api/feedback/{shared['id']}/share").json()
    assert told["expires_at"] == (closed + dt.timedelta(days=30)).isoformat()
    _tick(site, tracker, days=29)
    assert _row(site, shared)["ended_at"] is None
    _tick(site, tracker, days=31)
    assert _row(site, shared)["end_reason"] == "issue_closed" and site.stored(shared["scope"]) == []


@needs_postgres
def test_a_reopened_issue_counts_from_its_next_closing(site):
    shared, start = _with_issue(site), _utc()
    _tick(site, Tracker(_issue(start)), days=1)
    _tick(site, Tracker(_issue(None)), days=20)
    assert _row(site, shared)["issue_closed_at"] is None
    again = Tracker(_issue(start + dt.timedelta(days=25)))
    _tick(site, again, days=40)
    assert _row(site, shared)["ended_at"] is None
    _tick(site, again, days=56)
    assert _row(site, shared)["end_reason"] == "issue_closed"


@needs_postgres
@pytest.mark.parametrize("answer", ["none", "another issue"])
def test_a_tracker_that_cannot_say_ends_nothing_before_180_days(site, answer):
    shared, closed = _with_issue(site), _utc()
    _tick(site, Tracker(_issue(closed)), days=1)  # it was closed once, as far as is known
    other = _issue(closed, url="https://forge.invalid/o/other/issues/7")
    tracker = Tracker(None if answer == "none" else other)
    _tick(site, tracker, days=100)
    assert tracker.asked == 1 and _row(site, shared)["ended_at"] is None
    _tick(site, tracker, days=181)
    assert _row(site, shared)["end_reason"] == "expired"


@needs_postgres
def test_an_issue_is_read_once_a_day_whatever_the_processes(site):
    _with_issue(site)
    tracker = Tracker(_issue(None))
    now = _utc()

    async def at(when):
        ticks = (
            report_share_sweep.tick(site.ctx.storage, site.ctx.jobs, site.pool, now=when, client=tracker)
            for _ in range(3)
        )
        await asyncio.gather(*ticks)

    site.run(at, now)
    site.run(at, now + dt.timedelta(hours=23))
    assert tracker.asked == 1
    site.run(at, now + dt.timedelta(hours=25))
    assert tracker.asked == 2


def test_the_client_reads_when_an_issue_was_closed():
    from ada.comms.rest.issue_client import _parse_issue

    assert _parse_issue({"number": 1, "closed_at": "2026-01-02T03:04:05Z"}).closed_at == "2026-01-02T03:04:05Z"
    assert report_share_sweep._time("2026-01-02T03:04:05Z") == dt.datetime(2026, 1, 2, 3, 4, 5, tzinfo=dt.timezone.utc)


@needs_postgres
def test_a_crash_between_marking_and_deleting_is_made_good(site):
    shared = site.share()
    opened = site.open(shared).json()
    assert site.run(dbm.end_report_share, site.pool, shared["id"], by=None, reason="expired")  # and it died
    assert site.get(opened).status_code == 410 and shared["key"] in site.stored(shared["scope"])

    # Another one claimed it and died too: its claim runs out.
    claimed = site.run(
        lambda: dbm.claim_report_share_purges(site.pool, _utc(), until=_utc() + report_share_sweep.PURGE_CLAIM)
    )
    assert claimed == [shared["id"]]
    _tick(site, sweeping=False, minutes=5)
    assert shared["key"] in site.stored(shared["scope"])
    _tick(site, sweeping=False, minutes=11)
    assert site.stored(shared["scope"]) == [] and _row(site, shared)["purged_at"] is not None


# ── A step of the deletion that fails ────────────────────────────────────────────────────────────


class Away(Jobs):
    """A queue that is away: it raises, or answers as the transport does then."""

    def __init__(self, way):
        super().__init__()
        self.way, self.back = way, False

    async def cancel(self, job_id):
        if self.back:
            return await super().cancel(job_id)
        if self.way == "hangs":
            await asyncio.sleep(3600)
        if self.way == "raises":
            raise ConnectionError("queue away")
        return False

    async def status(self, _job_id):
        if self.way == "raises when asked":
            raise ConnectionError("queue away")
        return SimpleNamespace(status="running")


@needs_postgres
@pytest.mark.parametrize("way", ["raises", "raises when asked", "still runs", "hangs"])
def test_a_queue_that_is_away_keeps_no_copy_alive(site, monkeypatch, way):
    monkeypatch.setattr(report_share, "CANCEL_TIMEOUT_S", 0.3)
    jobs = with_jobs(site, Away(way))
    shared = site.share()
    opened = site.open(shared).json()
    body = {"source_key": opened["key"]}
    assert site.client.post(f"/api/scopes/{opened['scope']}/convert", json=body).status_code == 202
    told = site.end(shared).json()
    assert told["deleted"] is True and site.stored(shared["scope"]) == []
    row = _row(site, shared)
    assert "conversions" in row["purge_error"] and row["purge_next_at"] > _utc()

    jobs.back = True
    _tick(site, minutes=6)
    assert jobs.cancelled == ["job-1"]
    row = _row(site, shared)
    assert row["purge_error"] is None and row["purge_next_at"] is None


@needs_postgres
@pytest.mark.parametrize("failing", ["report", "report_incoming"])
def test_a_step_that_fails_leaves_the_others_to_their_work(site, monkeypatch, failing):
    jobs = with_jobs(site, Jobs())
    late = _utc() + dt.timedelta(hours=2)
    shared = site.share(uploads=[("random-key", late)])
    incoming = Scope.report_incoming(site.run(dbm.report_share_instance, site.pool))
    site.run(site.ctx.storage.put_bytes, incoming, "random-key", b"early")
    site.run(dbm.add_report_share_job, site.pool, shared["id"], "job-9")
    real = Storage.delete_many

    async def delete_many(self, scope, keys):
        if scope.kind == failing:
            raise OSError("no")
        return await real(self, scope, keys)

    with monkeypatch.context() as patched:
        patched.setattr(Storage, "delete_many", delete_many)
        assert site.end(shared).json()["deleted"] is False
    assert jobs.cancelled == ["job-9"]
    assert (site.stored(incoming) == []) == (failing == "report")
    assert (site.stored(shared["scope"]) == []) == (failing == "report_incoming")
    _tick(site, sweeping=False, minutes=6)
    assert site.stored(incoming) == [] and site.stored(shared["scope"]) == []
    assert _row(site, shared)["purged_at"] is not None


# ── Folders nobody answers for ───────────────────────────────────────────────────────────────────


def _folder(site, instance, *, ends: dt.datetime | None = None, marker: bytes | None = None) -> Scope:
    scope = Scope.report(instance, str(uuid.uuid4()))
    if ends is not None:
        marker = json.dumps({"ends": ends.isoformat()}).encode()
    if marker is not None:
        site.run(site.ctx.storage._put_payload, site.ctx.storage._full_key(scope, SHARE_MARKER), marker, None, False)
    key = site.ctx.storage._full_key(scope, f"{uuid.uuid4()}.stl")
    site.run(site.ctx.storage._put_payload, key, STL, None, False)
    return scope


def _sweep(site, **later):
    now = _utc() + dt.timedelta(**later)
    return site.run(lambda: report_share_sweep.sweep(site.ctx.storage, site.pool, now=now))


@needs_postgres
def test_a_folder_whose_report_ended_is_cleared_and_an_open_one_kept(site):
    ended, kept = site.share(), site.share()
    assert site.end(ended).json()["deleted"] is True
    late = site.ctx.storage._full_key(ended["scope"], f"_derived/{ended['key']}.glb")
    site.run(site.ctx.storage._put_payload, late, b"glTF", None, False)  # a worker died before it could look
    assert _sweep(site) == {"objects": 1, "bytes": 4}
    assert site.stored(ended["scope"]) == [] and len(site.stored(kept["scope"])) == 2
    _sweep(site, days=170)
    assert len(site.stored(kept["scope"])) == 2, "a known report's end is the database's to say"


@needs_postgres
def test_an_unknown_folder_goes_when_its_markers_end_has_passed(site):
    own = site.run(dbm.report_share_instance, site.pool)
    for instance in (own, str(uuid.uuid4())):
        folder = _folder(site, instance, ends=_utc() + dt.timedelta(days=10))
        _sweep(site, days=9)
        assert len(site.stored(folder)) == 2
        _sweep(site, days=11)
        assert site.stored(folder) == []


@needs_postgres
def test_an_unknown_folder_without_a_marker_goes_when_it_is_a_day_old(site):
    own = _folder(site, site.run(dbm.report_share_instance, site.pool))
    foreign = _folder(site, str(uuid.uuid4()))
    unreadable = _folder(site, site.run(dbm.report_share_instance, site.pool), marker=b"?")
    _sweep(site, hours=23)
    assert site.stored(own) != []
    _sweep(site, hours=25)
    assert site.stored(own) == []
    assert site.stored(foreign) != [], "another server's, without a word on its end"
    assert site.stored(unreadable) != [], "it has a marker, and nothing says that it has passed"


@needs_postgres
def test_an_unknown_upload_goes_when_it_is_a_day_old(site):
    own = site.run(dbm.report_share_instance, site.pool)
    waiting = site.share(uploads=[("waits", _utc() + dt.timedelta(hours=2))])
    scopes = [Scope.report_incoming(own), Scope.report_incoming(str(uuid.uuid4()))]
    for scope in scopes:
        site.run(site.ctx.storage.put_bytes, scope, "unknown", b"x")
    site.run(site.ctx.storage.put_bytes, scopes[0], "waits", b"x")
    _sweep(site, hours=23)
    assert [site.stored(s) for s in scopes] == [["unknown", "waits"], ["unknown"]]
    _sweep(site, hours=25)
    assert [site.stored(s) for s in scopes] == [["waits"], []]
    assert _row(site, waiting)["ended_at"] is None


@pytest.fixture
def second(site):
    """``second(clone)``: the pool of another server's database; as a clone it has the first one's instance id."""
    import asyncpg

    base, name = POSTGRES_URL.rsplit("/", 1)
    other = f"{name}_two"
    pools = []

    async def make(clone):
        await site.pool.execute(f'DROP DATABASE IF EXISTS "{other}" WITH (FORCE)')
        await site.pool.execute(f'CREATE DATABASE "{other}" TEMPLATE template0')
        pool = await dbm.init_pool(f"{base}/{other}")
        assert isinstance(pool, asyncpg.Pool)
        pools.append(pool)
        if clone:
            own = await dbm.report_share_instance(site.pool)
            await pool.execute("UPDATE report_share_instance SET id = $1::uuid", own)
        return pool

    yield lambda clone: site.run(make, clone)
    for pool in pools:
        site.run(pool.close)
    site.run(site.pool.execute, f'DROP DATABASE IF EXISTS "{other}" WITH (FORCE)')


@needs_postgres
@pytest.mark.parametrize("clone", [False, True], ids=["another database", "a copy of the database"])
def test_a_second_server_on_the_store_leaves_the_firsts_copies_alone(site, second, clone):
    shared = site.share(uploads=[("waits", _utc() + dt.timedelta(hours=2))])
    incoming = Scope.report_incoming(site.run(dbm.report_share_instance, site.pool))
    site.run(site.ctx.storage.put_bytes, incoming, "waits", b"x")
    pool = second(clone)

    async def there(now):
        await report_share_sweep.tick(site.ctx.storage, site.ctx.jobs, pool, now=now, client=Tracker())

    site.run(there, _utc())
    assert len(site.stored(shared["scope"])) == 2 and site.stored(incoming) == ["waits"]
    site.run(there, _utc() + dt.timedelta(days=179))
    assert len(site.stored(shared["scope"])) == 2
    assert site.get(site.open(shared).json()).content == STL
    # The first server is gone for good: the end it promised is kept by the other one.
    site.run(there, _utc() + dt.timedelta(days=181))
    assert site.stored(shared["scope"]) == []


# ── The worker ───────────────────────────────────────────────────────────────────────────────────


@needs_postgres
def test_a_job_takes_a_copy_past_the_cache_and_no_link(site, tmp_path, monkeypatch):
    from ada.comms.rest import source_cache
    from ada.comms.rest.worker.blobs import fetch_source

    def no_cache():
        raise AssertionError("the cache outlives the sharing")

    monkeypatch.setattr(source_cache, "default_cache", no_cache)
    shared = site.share(("a.sin", b"deck"))
    job = SimpleNamespace(job_id="j", source_key=shared["key"], target_format="glb", step=None)
    dest = tmp_path / "source.sin"
    got = site.run(fetch_source, site.ctx.storage, shared["scope"], job, dest)
    assert dest.read_bytes() == b"deck" and not dest.is_symlink() and dest.stat().st_nlink == 1
    assert (got.sin_source_uri, got.source_fetch_mode) == (None, "direct")


@needs_postgres
@pytest.mark.parametrize("when", ["before", "during"])
def test_a_job_on_a_copy_no_longer_shared_stops(site, tmp_path, monkeypatch, when):
    from ada.comms.rest.worker.blobs import fetch_source

    shared = site.share()
    real, fetched = Storage.stream_to_path, []

    async def stream(self, scope, key, dest):
        await real(self, scope, key, dest)
        fetched.append(key)
        await report_share.end_share(self, site.ctx.jobs, site.pool, shared["id"], by="reporter", reason="withdrawn")

    monkeypatch.setattr(Storage, "stream_to_path", stream)
    if when == "before":
        site.end(shared)
    job = SimpleNamespace(job_id="j", source_key=shared["key"], target_format="glb", step=None)
    with pytest.raises(ShareEnded):
        site.run(fetch_source, site.ctx.storage, shared["scope"], job, tmp_path / "source.stl")
    assert len(fetched) == (when == "during")


def test_a_killed_workers_folders_are_removed_at_the_next_start(tmp_path, monkeypatch):
    import subprocess
    import sys

    monkeypatch.setattr(private_tmp.tempfile, "tempdir", str(tmp_path))
    gone = subprocess.Popen([sys.executable, "-c", ""])
    gone.wait()
    scope = Scope.report(str(uuid.uuid4()), str(uuid.uuid4()))
    assert private_tmp.prefix_for(Scope.shared(), "ada-src-") == "ada-src-"
    names = {
        private_tmp.prefix_for(scope, "ada-src-") + "a": False,
        f"{private_tmp.PREFIX}{gone.pid}-b": False,
        f"{private_tmp.PREFIX}{os.getppid()}-c": True,
        "ada-src-d": True,
    }
    for name in names:
        (tmp_path / name).mkdir()
        (tmp_path / name / "source.stl").write_bytes(STL)
    assert private_tmp.remove_leftovers() == 2
    assert {n: (tmp_path / n).exists() for n in names} == names


def test_a_remote_worker_gets_no_grant_for_a_copy():
    from ada.comms.rest.job_grants import GrantRefused, job_access

    scope = Scope.report(str(uuid.uuid4()), str(uuid.uuid4()))
    job = SimpleNamespace(scope_kind=scope.kind, scope_id=scope.id, target_format="simulation_run")
    with pytest.raises(GrantRefused, match="shared copies"):
        asyncio.run(job_access(job, None, None))
