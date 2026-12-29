"""How the files a reporter shares get to their place, what may be shared, and how much."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import uuid

import pytest

from ada.comms.rest import db as dbm
from ada.comms.rest import (
    derived_cache,
    report_share,
    report_share_files,
    report_share_sweep,
)
from ada.comms.rest.app import create_app
from ada.comms.rest.scope import Scope
from ada.comms.rest.storage import SHARE_MARKER, Storage

from .report_share_site import (
    NAME,
    S3_URL,
    STL,
    Jobs,
    needs_postgres,
    settings_for,
    with_jobs,
)

pytestmark = needs_postgres
SETTINGS = "/api/admin/feedback/share-settings"


def _utc() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


@pytest.fixture
def on(site):
    """The site with sharing switched on, and a file in the shared scope."""
    site.run(dbm.set_setting, site.pool, report_share.ENABLED_SETTING, "true", updated_by=None)
    site.run(site.ctx.storage.put_bytes, Scope.shared(), f"parts/{NAME}", STL)
    return site


def _limits(site, **limits):
    site.as_("admin", True)
    assert site.client.put(SETTINGS, json=limits).status_code == 200
    site.as_("reporter")


STORED = {"kind": "stored", "path": f"parts/{NAME}", "scope": "shared"}


def _local(name="own.stl"):
    return {"kind": "local", "path": name}


def _start(site, models, wanted=None, *, copy=True):
    """What filing a report with ``wanted`` does with its sharing: the report's id and the answers."""
    report_id = site.report()
    wanted = [{"model": i} for i in range(len(models))] if wanted is None else wanted

    async def go():
        started = await report_share_files.start(site.ctx, site.pool, site.user, report_id, models, wanted)
        if copy:
            await report_share_files.copy_stored(site.ctx, site.pool, report_id, started.copies)
        return started

    return report_id, site.run(go).answers


def _told(site, report_id):
    return site.client.get(f"/api/feedback/{report_id}/share").json()


def _scope(site, report_id):
    return site.run(report_share.scope_of, site.pool, report_id)


def _incoming(site):
    return Scope.report_incoming(site.run(dbm.report_share_instance, site.pool))


def _used(site) -> int:
    return site.run(dbm.report_share_bytes, site.pool)


# ── The switch ───────────────────────────────────────────────────────────────────────────────────


def test_sharing_is_off_until_an_admin_switches_it_on(site):
    site.run(site.ctx.storage.put_bytes, Scope.shared(), f"parts/{NAME}", STL)
    report_id, answers = _start(site, [STORED])
    assert [(a["state"], a["reason"], a["id"]) for a in answers] == [("failed", "off", None)]
    assert _told(site, report_id) == {"detail": "nothing is shared with this report"}
    config = site.run(report_share.public_config, site.pool, site.ctx.storage)
    assert config == {"enabled": False, "reason": "off"}

    assert site.client.get(SETTINGS).status_code == 403
    assert site.client.put(SETTINGS, json={"enabled": True}).status_code == 403
    site.as_("admin", True)
    view = site.client.put(SETTINGS, json={"enabled": True}).json()
    assert view["enabled"] is True and (view["max_bytes"], view["total_bytes"]) == (2 * 1024**3, 50 * 1024**3)
    config = site.run(report_share.public_config, site.pool, site.ctx.storage)
    assert config["enabled"] is True and config["upload"] == ("direct" if S3_URL else "stream")


def test_the_config_says_how_long_a_copy_is_kept(on, monkeypatch):
    def told():
        return on.run(report_share.public_config, on.pool, on.ctx.storage)

    assert told()["kept_days"] == {"after_closing": 30, "at_most": 180}
    monkeypatch.setattr(report_share, "AFTER_CLOSING", dt.timedelta(days=7))
    monkeypatch.setattr(report_share, "MAX_AGE", dt.timedelta(days=60))
    assert told()["kept_days"] == {"after_closing": 7, "at_most": 60}
    _limits(on, total_bytes=1)
    _start(on, [STORED])
    on.sql("UPDATE app_settings SET value = '0' WHERE key = $1", report_share.TOTAL_BYTES_SETTING)
    full = told()
    assert (full["enabled"], full["reason"], full["kept_days"]["at_most"]) == (False, "full", 60)
    _limits(on, enabled=False)
    assert told() == {"enabled": False, "reason": "off"}


@pytest.mark.parametrize(
    "bad", [None, {}, [], {"enabled": 1}, {"max_bytes": 0}, {"max_bytes": 2**40}, {"total_bytes": True}, {"other": 1}]
)
def test_a_setting_that_makes_no_sense_is_refused(site, bad):
    site.as_("admin", True)
    assert site.client.put(SETTINGS, json=bad).status_code == 400
    assert site.client.get(SETTINGS).json()["enabled"] is False


def test_switched_off_again_copies_stay_readable_and_end_in_time(on):
    report_id, _ = _start(on, [STORED])
    _limits(on, enabled=False)
    file = _told(on, report_id)["files"][0]
    opened = on.client.post(f"/api/feedback/{report_id}/share/files/{file['id']}/open", json={"kind": "view"}).json()
    assert on.get(opened).content == STL
    later = _utc() + dt.timedelta(days=181)
    on.run(lambda: report_share_sweep.tick(on.ctx.storage, on.ctx.jobs, on.pool, now=later))
    assert _told(on, report_id)["end_reason"] == "expired" and on.stored(_scope(on, report_id)) == []


def test_the_config_says_why_nothing_can_be_shared(site, tmp_path, running_client):
    assert site.client.get("/api/feedback/config").json()["share"] == {"enabled": False, "reason": "feedback_off"}
    (tmp_path / "none").mkdir()
    without = running_client(create_app(settings_for(tmp_path / "none")))
    answer = without.get("/api/feedback/config").json()
    assert answer == {"enabled": False, "share": {"enabled": False, "reason": "no_database"}}


# ── What may be shared ───────────────────────────────────────────────────────────────────────────


def test_a_stored_file_is_copied_and_the_original_stays(on):
    report_id, (answer,) = _start(on, [STORED])
    assert (answer["model"], answer["state"], answer["upload"]) == (0, "copying", None)
    file = _told(on, report_id)["files"][0]
    assert (file["state"], file["size"], file["name"], file["opens"]) == ("shared", len(STL), NAME, "viewer")
    scope = _scope(on, report_id)
    assert on.stored(scope) == sorted([SHARE_MARKER, f"{file['id']}.stl"])
    on.run(on.ctx.storage.put_bytes, Scope.shared(), f"parts/{NAME}", b"another version")
    assert on.run(on.ctx.storage.get_bytes, scope, f"{file['id']}.stl") == STL


def test_a_member_shares_a_projects_file_and_somebody_else_cannot(on):
    project = str(uuid.uuid4())
    on.report()
    on.sql("INSERT INTO projects (id, slug, name) VALUES ($1::uuid, $2, 'p')", project, project)
    on.sql("INSERT INTO project_members (project_id, user_sub, role) VALUES ($1::uuid, 'reporter', 'viewer')", project)
    on.run(on.ctx.storage.put_bytes, Scope.project(project), "a.stl", STL)
    there = {"kind": "stored", "path": "a.stl", "scope": f"project:{project}"}
    missing = {**there, "path": "b.stl"}
    assert [a["state"] for a in _start(on, [there])[1]] == ["copying"]

    on.as_("other")
    refused = _start(on, [there, missing])[1]
    assert [(a["state"], a["reason"]) for a in refused] == [("failed", "not_found")] * 2


@pytest.mark.parametrize(
    "ref, reason",
    [
        ({"scope": "user:somebody"}, "not_found"),
        ({"scope": "report:x"}, "not_found"),
        ({"scope": ""}, "not_found"),
        ({"path": "parts/../../users/other/a.stl"}, "not_found"),
        ({"path": "parts/none.stl"}, "not_found"),
        ({"path": "_derived/a.stl"}, "type"),
        ({"path": "_simulations/r/a.stl"}, "type"),
        ({"path": "a.txt"}, "type"),
        ({"path": "stl"}, "type"),
        ({"path": "empty.stl"}, "not_a_file"),
        ({"kind": "other"}, "not_a_file"),
    ],
)
def test_what_is_no_file_of_the_reporters_is_refused(on, ref, reason):
    for key, data in (("empty.stl", b""), ("_derived/a.stl", STL), ("_simulations/r/a.stl", STL), ("a.txt", STL)):
        on.run(on.ctx.storage.put_bytes, Scope.shared(), key, data)
    report_id, answers = _start(on, [{**STORED, **ref}, STORED])
    assert [(a["state"], a["reason"]) for a in answers] == [("failed", reason), ("copying", None)]
    assert [f["state"] for f in _told(on, report_id)["files"]] == ["failed", "shared"], "one file's refusal is its own"


@pytest.mark.parametrize("wanted", [None, "x", {}, []])
def test_no_wish_to_share_shares_nothing(on, wanted):
    report_id = on.report()
    started = on.run(report_share_files.start, on.ctx, on.pool, on.user, report_id, [STORED], wanted)
    assert started.answers == [] and on.sql("SELECT * FROM report_shares") == []


def test_a_wish_that_cannot_be_read_fails_alone(on):
    wanted = [{"model": 1}, {"model": True}, {}, 3, {"model": 0}, {"model": 0}]
    answers = _start(on, [STORED], wanted)[1]
    assert sorted(a["state"] for a in answers) == ["copying"] + ["failed"] * 5
    many = _start(on, [STORED] * 12)[1]
    assert [a["reason"] for a in many if a["state"] == "failed"] == ["too_many"] * 2


@pytest.mark.parametrize("broken", ["head", "copy", "list_report_copies"])
def test_a_store_that_fails_costs_the_sharing_and_never_raises(on, monkeypatch, broken, caplog):
    async def fails(*_args, **_kwargs):
        raise OSError(f"no {NAME}")

    monkeypatch.setattr(Storage, broken, fails)
    report_id, answers = _start(on, [STORED])
    monkeypatch.undo()
    if broken == "copy":
        assert _told(on, report_id)["files"][0]["reason"] == "storage_error"
    else:
        assert [(a["state"], a["reason"]) for a in answers] == [("failed", "storage_error")]
    assert on.run(dbm.get_issue_report, on.pool, report_id)["summary"] == "s"
    assert NAME not in caplog.text


# ── How much ─────────────────────────────────────────────────────────────────────────────────────


def test_the_files_of_one_report_stay_under_its_limit(on):
    size = len(STL)
    _limits(on, max_bytes=2 * size)
    _, answers = _start(on, [STORED, STORED, STORED])
    assert [(a["state"], a["reason"]) for a in answers] == [
        ("copying", None),
        ("copying", None),
        ("failed", "too_large"),
    ]
    _, (upload,) = _start(on, [_local()], [{"model": 0, "size": 2 * size + 1}])
    assert upload["reason"] == "too_large"


def test_the_total_refuses_and_deletes_nothing_and_an_end_makes_room(on):
    size = len(STL)
    _limits(on, total_bytes=2 * size)
    first, _ = _start(on, [STORED, STORED])
    assert _used(on) == 2 * size
    config = on.run(report_share.public_config, on.pool, on.ctx.storage)
    assert (config["enabled"], config["reason"]) == (False, "full")
    assert _start(on, [STORED])[1][0]["reason"] == "full"
    assert [f["state"] for f in _told(on, first)["files"]] == ["shared"] * 2
    assert on.client.delete(f"/api/feedback/{first}/share").json()["deleted"] is True
    assert _used(on) == 0
    assert _start(on, [STORED])[1][0]["state"] == "copying"


def test_shares_at_once_never_pass_the_total_together(on):
    _limits(on, total_bytes=3 * len(STL))
    reports = [on.report() for _ in range(8)]

    async def all_at_once():
        return await asyncio.gather(
            *(report_share_files.start(on.ctx, on.pool, on.user, r, [STORED], [{"model": 0}]) for r in reports)
        )

    reasons = sorted(str(s.answers[0]["reason"]) for s in on.run(all_at_once))
    assert reasons == ["None"] * 3 + ["full"] * 5
    assert _used(on) == 3 * len(STL), "room is kept from the moment it is promised"


def test_converted_files_count_and_a_full_store_refuses_the_next_conversion(on):
    jobs = with_jobs(on, Jobs())
    size = len(STL)
    _limits(on, total_bytes=4 * size)
    report_id, _ = _start(on, [STORED])
    file = _told(on, report_id)["files"][0]
    opened = on.client.post(f"/api/feedback/{report_id}/share/files/{file['id']}/open", json={"kind": "view"}).json()
    url, body = f"/api/scopes/{opened['scope']}/convert", {"source_key": opened["key"]}
    assert on.client.post(url, json=body).status_code == 202
    log = f"_derived/{opened['key']}.job.log"
    on.run(on.ctx.storage.put_bytes, _scope(on, report_id), log, b"x" * (3 * size + 7))  # over it: it was running
    refused = on.client.post(url, json=body)
    assert refused.status_code == 409 and "full" in refused.json()["detail"] and len(jobs.requests) == 1
    assert _used(on) == 4 * size + 7
    assert on.get(opened).content == STL, "the copy stays"
    store, scope, result = on.ctx.storage, _scope(on, report_id), f"_derived/{opened['key']}.glb"
    made_from = on.run(derived_cache.read_versions, store, scope, opened["key"], result)
    on.run(
        derived_cache.store_result,
        store,
        scope,
        opened["key"],
        result,
        made_from,
        lambda: store.put_bytes(scope, result, b"glTF"),
    )
    assert on.client.post(url, json=body).json()["cached"] is True


# ── From the reporter's disk ─────────────────────────────────────────────────────────────────────


def _upload(site, size=len(STL), name="own.stl"):
    report_id, (answer,) = _start(site, [_local(name)], [{"model": 0, "size": size}])
    assert answer["state"] == "uploading", answer
    return report_id, answer, f"/api/feedback/{report_id}/share/files/{answer['id']}"


def _file(site, report_id):
    return _told(site, report_id)["files"][0]


def test_an_upload_through_the_server_is_shared(on):
    report_id, answer, url = _upload(on)
    if not S3_URL:
        assert answer["upload"]["via"] == "stream" and answer["upload"]["url"] == url
    for user in (("other", False), ("admin", True)):
        assert on.as_(*user).client.put(url, content=STL).status_code == 404, "only the reporter's own"
    got = on.as_("reporter").client.put(url, content=STL)
    assert (got.status_code, got.json()["state"], got.json()["size"]) == (200, "shared", len(STL))
    assert on.client.put(url, content=b"later").status_code == 409, "a shared copy is not replaced"
    file = _file(on, report_id)
    assert on.run(on.ctx.storage.get_bytes, _scope(on, report_id), f"{file['id']}.stl") == STL


@pytest.mark.parametrize("chunked", [False, True])
def test_an_upload_larger_than_announced_is_refused(on, chunked):
    report_id, _, url = _upload(on, size=10)
    body = (STL[i : i + 8] for i in range(0, len(STL), 8)) if chunked else STL
    assert on.client.put(url, content=body).status_code == 413
    file = _file(on, report_id)
    assert (file["state"], file["reason"]) == ("failed", "too_large")
    assert [k for k in on.stored(_scope(on, report_id)) if k != SHARE_MARKER] == [] and _used(on) == 0


def test_an_upload_that_breaks_off_can_be_sent_again(on):
    report_id, _, url = _upload(on)
    share = on.run(dbm.get_report_share, on.pool, report_id)
    file = share["files"][0]

    async def broken():
        async def chunks():
            yield STL[:20]
            raise ConnectionError("gone")

        now = _utc()
        hour, day = dt.timedelta(hours=1), dt.timedelta(days=1)
        held = await dbm.claim_report_share_upload(on.pool, file["id"], now=now, until=now + hour)
        assert await dbm.claim_report_share_upload(on.pool, file["id"], now=now, until=now + hour) is None
        done = await report_share_files.take_stream(on.ctx, on.pool, report_id, {**file, "deadline": held}, chunks())
        for mine in (now, held):  # only by whoever holds it
            assert (await dbm.get_report_share(on.pool, report_id))["files"][0]["state"] == "copying"
            await dbm.release_report_share_upload(on.pool, file["id"], held=mine, deadline=file["deadline"], most=day)
        return done

    assert on.run(broken) is False
    assert _file(on, report_id)["state"] == "uploading"
    assert on.client.put(url, content=STL).json()["state"] == "shared"


# ── A file that takes long ───────────────────────────────────────────────────────────────────────


@pytest.fixture
def later(monkeypatch):
    """``later(minutes=...)`` moves the clock by which files on their way are given up."""
    gone = [dt.timedelta(0)]
    monkeypatch.setattr(report_share_files, "clock", lambda: _utc() + gone[0])

    def move(**by):
        gone[0] += dt.timedelta(**by)

    return move


async def _settle(site):
    """What the clearing job of any server does at that time."""
    now = report_share_files.clock()
    await report_share_sweep.tick(site.ctx.storage, site.ctx.jobs, site.pool, now=now, sweeping=False)


def _slowly(site, later, size, minutes, *, before=None):
    """``size`` bytes, one each ``minutes``."""

    async def chunks():
        for i in range(size):
            later(minutes=minutes)
            await _settle(site)
            if before is not None:
                await before(i)
            yield b"x"

    return chunks()


def _answered(got):
    return got.status, json.loads(b"".join(got.pieces))


def test_an_upload_goes_on_past_its_first_deadline_while_bytes_arrive(on, later):
    report_id, answers = _start(
        on, [_local("a.stl"), _local("b.stl")], [{"model": 0, "size": 30}, {"model": 1, "size": 3}]
    )
    first, second = (f"/api/feedback/{report_id}/share/files/{a['id']}" for a in answers)
    status, file = _answered(on.send("PUT", first, _slowly(on, later, 30, 7)))  # three hours and a half
    assert (status, file["state"], file["size"]) == (200, "shared", 30)
    status, file = _answered(on.send("PUT", second, _slowly(on, later, 3, 1)))
    assert (status, file["state"]) == (200, "shared"), "the next one of the report has waited for it"


def test_an_upload_that_stops_is_given_up_after_ten_minutes(on, later):
    report_id, _, url = _upload(on, size=9)

    async def stops(i):
        if i == 4:
            later(minutes=11)
            await _settle(on)
            assert (await dbm.get_report_share(on.pool, report_id))["files"][0]["state"] == "failed"

    status, file = _answered(on.send("PUT", url, _slowly(on, later, 9, 2, before=stops)))
    assert (status, file["state"], file["reason"]) == (409, "failed", "timed_out")
    assert on.stored(_scope(on, report_id)) == [SHARE_MARKER] and _used(on) == 0


def test_no_upload_goes_on_for_more_than_a_day(on, later):
    report_id, _, url = _upload(on, size=400)
    seen = []

    async def count(i):
        seen.append(i)

    status, file = _answered(on.send("PUT", url, _slowly(on, later, 400, 9, before=count)))
    assert (status, file["reason"]) == (409, "timed_out") and 155 <= len(seen) <= 162


def test_the_end_of_the_sharing_breaks_an_upload_off(on, later):
    report_id, _, url = _upload(on, size=9)
    seen = []

    async def end(i):
        seen.append(i)
        if i == 3:
            await report_share.end_share(
                on.ctx.storage, on.ctx.jobs, on.pool, report_id, by="reporter", reason="withdrawn"
            )

    status, file = _answered(on.send("PUT", url, _slowly(on, later, 9, 2, before=end)))
    assert status == 410 and file["state"] != "shared" and len(seen) < 7
    assert on.stored(_scope(on, report_id)) == []


@pytest.mark.parametrize("way, status, reason", [("storage", 503, "storage_error"), ("empty", 409, "not_a_file")])
def test_an_upload_that_is_not_shared_is_no_success(on, monkeypatch, way, status, reason):
    report_id, _, url = _upload(on)

    async def broken(*_a, **_k):
        raise OSError("disk")

    if way == "storage":
        monkeypatch.setattr(Storage, "put_stream", broken)
    got = on.client.put(url, content=STL if way == "storage" else b"")
    assert (got.status_code, got.json()["state"], got.json()["reason"]) == (status, "failed", reason)
    assert on.client.post(f"{url}/complete").status_code == status


def test_a_file_whose_deadline_was_moved_is_not_given_up_and_one_server_has_it(on, later):
    report_id, _, _ = _upload(on)

    async def race():
        now = report_share_files.clock()
        file = (await dbm.get_report_share(on.pool, report_id))["files"][0]
        claims = (dbm.claim_report_share_upload(on.pool, file["id"], now=now, until=now) for _ in range(4))
        (held,) = [c for c in await asyncio.gather(*claims) if c is not None]
        (overdue,) = await dbm.report_share_files_overdue(on.pool, now)
        assert await report_share_files._move_deadline(on.pool, {**file, "deadline": held})
        await report_share_files.settle_overdue(on.ctx.storage, on.pool, overdue)
        assert (await dbm.get_report_share(on.pool, report_id))["files"][0]["state"] == "copying"
        assert not await report_share_files._move_deadline(on.pool, {**file, "deadline": held}), "another's now"

    on.run(race)


@pytest.mark.parametrize("way", ["stored", "link"])
def test_a_copy_inside_storage_that_takes_long_is_not_given_up(on, monkeypatch, direct, later, way):
    monkeypatch.setattr(report_share_files, "MOVE_EVERY", dt.timedelta(seconds=0.02))
    real = Storage.copy

    async def slow(self, *args, **kwargs):
        for _ in range(9):
            later(minutes=8)
            await asyncio.sleep(0.15)
            await _settle(on)
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Storage, "copy", slow)
    if way == "link":
        report_id, answer, url = _upload(on)
        direct(answer, STL)
        assert on.client.post(f"{url}/complete").json()["state"] == "copying"
    else:
        on.run(on.ctx.storage.put_bytes, Scope.shared(), "b.stl", STL)
        report_id, _ = _start(on, [STORED, {**STORED, "path": "b.stl"}])
    assert {f["state"] for f in _told(on, report_id)["files"]} == {"shared"}


@pytest.fixture
def direct(on, monkeypatch):
    """``direct(answer, data)`` sends bytes by an upload's link: over HTTP on S3, else into the place a link
    would name."""
    if S3_URL:
        import httpx

        def send(answer, data):
            assert httpx.put(answer["upload"]["url"], content=data).status_code == 200

        return send
    monkeypatch.setattr(Storage, "supports_presigned_uploads", property(lambda _self: True))

    async def link(_self, scope, key, expires_in_seconds=3600):
        assert scope.kind == "report_incoming" and expires_in_seconds <= 900
        return f"http://store.invalid/{key}"

    monkeypatch.setattr(Storage, "presigned_put_url", link)

    def send(answer, data):
        key = answer["upload"]["url"].rsplit("/", 1)[1]
        on.run(on.ctx.storage.put_bytes, _incoming(on), key, data)

    return send


def test_an_upload_by_link_is_copied_in_and_its_place_emptied(on, direct):
    report_id, answer, url = _upload(on)
    assert (answer["upload"]["via"], answer["upload"]["expires_in"]) == ("direct", 900)
    assert "own" not in answer["upload"]["url"] and report_id not in answer["upload"]["url"].split("?")[0]
    assert on.client.post(f"{url}/complete").status_code == 409, "nothing has arrived"
    direct(answer, STL)
    assert on.as_("admin", True).client.post(f"{url}/complete").status_code == 404
    assert on.as_("reporter").client.post(f"{url}/complete").json()["state"] == "copying"
    assert _file(on, report_id)["state"] == "shared"
    assert on.stored(_incoming(on)) == []
    assert on.client.post(f"{url}/complete").json()["state"] == "shared", "asked again, the same answer"


@pytest.mark.parametrize("data, reason", [(STL + b"x", "too_large"), (b"", "not_a_file")])
def test_storage_says_how_large_an_upload_is(on, direct, data, reason):
    report_id, answer, url = _upload(on)
    direct(answer, data)
    on.client.post(f"{url}/complete")
    assert (_file(on, report_id)["state"], _file(on, report_id)["reason"]) == ("failed", reason)
    assert on.stored(_incoming(on)) == [] and on.stored(_scope(on, report_id)) == [SHARE_MARKER]


def test_a_link_used_again_changes_no_copy_and_is_cleared_away(on, direct):
    report_id, answer, url = _upload(on)
    direct(answer, STL)
    on.client.post(f"{url}/complete")
    direct(answer, b"another file")
    file = _file(on, report_id)
    assert on.run(on.ctx.storage.get_bytes, _scope(on, report_id), f"{file['id']}.stl") == STL
    found = on.run(lambda: report_share_sweep.sweep(on.ctx.storage, on.pool, now=_utc()))
    assert found == {"objects": 1, "bytes": len(b"another file")} and on.stored(_incoming(on)) == []
    assert _file(on, report_id)["state"] == "shared"


# ── The end while a file is on its way ───────────────────────────────────────────────────────────


def _ending_during(monkeypatch, site, report_id, method):
    """End the sharing while ``Storage.<method>`` has written and not returned yet."""
    real = getattr(Storage, method)

    async def write(self, *args, **kwargs):
        monkeypatch.setattr(Storage, method, real)
        await report_share.end_share(self, site.ctx.jobs, site.pool, report_id, by="reporter", reason="withdrawn")
        return await real(self, *args, **kwargs)

    monkeypatch.setattr(Storage, method, write)


def test_a_withdrawal_while_a_file_is_copied_leaves_nothing(on, monkeypatch):
    report_id = on.report()

    async def go():
        started = await report_share_files.start(on.ctx, on.pool, on.user, report_id, [STORED], [{"model": 0}])
        _ending_during(monkeypatch, on, report_id, "copy")
        await report_share_files.copy_stored(on.ctx, on.pool, report_id, started.copies)

    on.run(go)
    told = _told(on, report_id)
    assert told["shared"] is False and told["files"][0]["state"] != "shared"
    assert on.stored(_scope(on, report_id)) == []


@pytest.mark.parametrize("way", ["stream", "link"])
def test_a_withdrawal_while_a_file_is_uploaded_leaves_nothing(on, monkeypatch, direct, way):
    report_id, answer, url = _upload(on)
    if way == "link":
        direct(answer, STL)
        _ending_during(monkeypatch, on, report_id, "copy")
        on.client.post(f"{url}/complete")
    else:
        _ending_during(monkeypatch, on, report_id, "put_stream")
        on.client.put(url, content=STL)
    assert _told(on, report_id)["shared"] is False
    assert on.stored(_scope(on, report_id)) == [] and on.stored(_incoming(on)) == []
    for got in (on.client.put(url, content=STL), on.client.post(f"{url}/complete")):
        assert got.status_code == 410


# ── A server that dies on the way ────────────────────────────────────────────────────────────────


def _tick(site, **later):
    now = _utc() + dt.timedelta(**later)
    site.run(lambda: report_share_sweep.tick(site.ctx.storage, site.ctx.jobs, site.pool, now=now))


@pytest.mark.parametrize("arrived", [True, False])
def test_a_copy_whose_server_died_is_settled_by_what_is_there(on, arrived):
    report_id, (answer,) = _start(on, [STORED], copy=False)
    if arrived:  # it died between the copy and the row
        assert on.run(report_share.write_marker, on.ctx.storage, on.pool, report_id)
        on.run(on.ctx.storage.put_bytes, _scope(on, report_id), f"{answer['id']}.stl", STL)
    _tick(on, minutes=50)
    assert _file(on, report_id)["state"] == "copying"
    _tick(on, minutes=61)
    file = _file(on, report_id)
    assert (file["state"], file["reason"]) == (("shared", None) if arrived else ("failed", "timed_out"))
    assert _used(on) == (len(STL) if arrived else 0)


def test_an_upload_that_never_ends_is_given_up_and_cleared_away(on, direct):
    report_id, answer, url = _upload(on)
    direct(answer, STL)  # arrived, and the browser was closed
    _tick(on, minutes=100)
    assert on.stored(_incoming(on)) != []
    _tick(on, minutes=121)
    assert (_file(on, report_id)["reason"], on.stored(_incoming(on)), _used(on)) == ("timed_out", [], 0)
    assert on.client.put(url, content=STL).status_code == 409


# ── Where a copy must not show ───────────────────────────────────────────────────────────────────


def test_only_the_storage_layer_reaches_the_store_and_only_the_clearing_job_lists_copies():
    import pathlib

    import ada.comms.rest

    package = pathlib.Path(ada.comms.rest.__file__).parent
    listing, raw = set(), set()
    for path in package.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "list_report_copies(" in text:
            listing.add(path.name)
        if "import obstore" in text or "from obstore" in text or "storage._store" in text:
            raw.add(path.name)
    assert listing == {"storage.py", "report_share.py", "report_share_sweep.py"}
    assert raw <= {"storage.py"} | RAW_STORE, raw


#: Modules besides ``storage.py`` that import the store's library, each looked at: none lists.
RAW_STORE = {"presign.py"}  # signs one URL again


def test_no_answer_of_the_server_names_a_copy(on):
    from .test_report_shares import _api_routes

    report_id, _ = _start(on, [{**STORED}, _local("secret-upload.stl")], [{"model": 0}, {"model": 1, "size": 5}])
    file = _file(on, report_id)
    on.run(on.ctx.storage.delete, Scope.shared(), f"parts/{NAME}")  # the original itself may be listed
    on.run(on.ctx.storage.put_bytes, _scope(on, report_id), f"_derived/{file['id']}.stl.glb", b"glTF")
    on.as_("admin", True)
    asked = 0
    for method, path in sorted(_api_routes(on.app)):
        if method != "GET" or "/share" in path or path.endswith(("/stream", "/events")) or "stream" in path:
            continue
        for scope in ("shared", "user:me", "providers", "corpus:issue-reports") if "{scope}" in path else (None,):
            url = path.replace("{scope}", str(scope))
            if "{" in url:
                continue
            got = on.client.get(url, params={"include_derived": "true", "prefix": "", "scope": "shared"})
            asked += 1
            for word in (NAME, "secret-upload", file["id"], "report_copies"):
                assert word not in got.text, f"{url} names a copy"
    assert asked > 60
