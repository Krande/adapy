"""Sharing models from the feedback form: what a report's ``share`` does, when its issue is posted, and that the
issue names nothing of what is shared. The forge is a fake: nothing is posted."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import re
import time
from urllib.parse import quote, unquote

import pytest

from ada.comms.rest import db as dbm
from ada.comms.rest import feedback as fb
from ada.comms.rest import feedback_logs
from ada.comms.rest import issue_report as ir
from ada.comms.rest import (
    report_share,
    report_share_files,
    report_share_post,
    report_share_sweep,
)
from ada.comms.rest.app import create_app
from ada.comms.rest.issue_client import GitHubClient, IssueRef
from ada.comms.rest.routes import admin_audit_perf
from ada.comms.rest.routes import feedback as routes
from ada.comms.rest.scope import Scope

from .report_share_site import POSTGRES_URL, STL, needs_postgres, settings_for

pytestmark = needs_postgres

SENTENCE = "- A model is shared with the developers"
FOLDER, NAME = "Quiet Folder", "Hidden Bracket 7.stl"
PATH = f"{FOLDER}/{NAME}"
#: A file whose size is a number nothing else has, with a word of its own inside.
INSIDE = "word-from-inside"
BYTES = STL + INSIDE.encode() + b" " * (1_234_567 - len(STL) - len(INSIDE))


def _utc(**later) -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc) + dt.timedelta(**later)


class Forge:
    def __init__(self):
        self.created, self.issues, self.private, self.during, self.fails = [], [], True, None, None

    async def repo_is_private(self):
        return self.private

    async def find_issue_by_title(self, title, *, since=None):
        return next((i for i in self.issues if i.title == title), None)

    async def get_issue(self, number):
        return next(i for i in self.issues if i.number == number)

    async def create_issue(self, *, title, body, labels):
        if self.fails is not None:
            raise self.fails
        if self.during is not None:
            await self.during()
        self.created.append({"title": title, "body": body, "labels": list(labels)})
        n = len(self.created)
        url = f"https://forge.invalid/o/r/issues/{n}"
        self.issues.append(IssueRef(number=n, title=title, body=body, html_url=url, labels=list(labels), state="open"))
        return self.issues[-1]


@pytest.fixture
def on(site, monkeypatch):
    """The site with the feedback form and sharing switched on, and ``site.forge`` as its tracker."""

    async def target(_pool):
        return {"kind": "github", "repo": "o/r", "token": "t0ken", "base_url": "https://forge.invalid"}

    monkeypatch.setattr(admin_audit_perf, "load_issue_target_config", target)
    for key, value in {
        fb.ENABLED_SETTING: "true",
        report_share.ENABLED_SETTING: "true",
        ir.PUBLIC_URL_SETTING: "https://viewer.invalid",
    }.items():
        site.run(dbm.set_setting, site.pool, key, value, updated_by=None)
    site.run(site.pool.execute, "DELETE FROM issue_reports")  # only so many an hour are taken
    site.forge = Forge()
    monkeypatch.setattr(routes, "_client", lambda _cfg: site.forge)
    routes.clear_cache()
    site.run(site.ctx.storage.put_bytes, Scope.user("reporter"), PATH, BYTES)
    site.run(site.ctx.storage.put_bytes, Scope.shared(), "b.stl", STL)
    yield site
    routes.clear_cache()


STORED = {"kind": "stored", "path": PATH, "scope": "user:me"}
LOCAL = {"kind": "local", "path": "own.stl"}
OTHER = {"kind": "other", "path": "made here"}


def _send(site, models, share=None, **over):
    body = {
        "category": "question",
        "summary": "A question on a model",
        "what_happened": "How is this meant to look?",
        "models": models,
        **({} if share is None else {"share": share}),
        **over,
    }
    r = site.client.post("/api/feedback", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def _waiting(site):
    """A report whose only shared file, from disk, has not come yet."""
    sent = _send(site, [LOCAL], [{"model": 0, "size": len(STL)}])
    assert sent["share"][0]["state"] == "uploading" and site.forge.created == []
    return sent


def _upload(site, answer, data=STL):
    upload = answer["upload"]
    if upload["via"] == "stream":
        assert site.client.put(upload["url"], content=data).status_code == 200
        return
    import httpx

    assert httpx.put(upload["url"], content=data).status_code == 200
    assert site.client.post(upload["complete"]).status_code == 200


def _due(site, **later):
    site.run(lambda: report_share_post.post_due(site.pool, site.ctx.storage, now=_utc(**later)))


def _row(site, sent) -> dict:
    return site.run(dbm.get_issue_report, site.pool, sent["id"])


def _repost(site, sent):
    r = site.as_("admin", True).client.post(f"/api/admin/issue-reports/{sent['id']}/post")
    site.as_("reporter")
    return r


def _says_shared(issue) -> bool:
    return SENTENCE in issue["body"].splitlines()


def _copies(site) -> list[str]:
    return [e.key for w in (False, True) for e in site.run(lambda: site.ctx.storage.list_report_copies(incoming=w))]


# ── What is shared ───────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("share", [None, [], "all", {"model": 0}, True, 1])
def test_a_report_that_names_nothing_to_share_shares_nothing(on, share):
    before = _copies(on)
    assert _send(on, [{**STORED, "share": True}], share, view=None).keys() == {"id", "created_at"}
    assert on.sql("SELECT * FROM report_shares") == [] and _copies(on) == before
    assert len(on.forge.created) == 1 and not _says_shared(on.forge.created[0]), "posted at once"
    assert on.client.get("/api/feedback/mine").json()["items"][0]["share"] is None


def test_a_choice_counts_for_its_own_report_only(on):
    assert _send(on, [STORED], [{"model": 0}])["share"][0]["state"] == "copying"
    assert "share" not in _send(on, [STORED])
    assert len(on.sql("SELECT * FROM report_shares")) == 1


@pytest.mark.parametrize("share", [[None], [[]], [{"model": "0"}], [{"model": True}], [{"model": -1}], [{"model": 1}]])
def test_an_entry_that_names_no_model_fails_alone(on, share):
    """The last one is a model the user has taken out: the report has only one, so there is no second."""
    sent = _send(on, [STORED], share)
    assert [(a["state"], a["reason"], a["upload"]) for a in sent["share"]] == [("failed", "not_a_file", None)]
    assert _row(on, sent)["post_status"] == "posted" and not _says_shared(on.forge.created[0])
    assert on.sql("SELECT * FROM report_shares") == []
    assert on.client.get(f"/api/feedback/{sent['id']}/share").status_code == 404
    assert on.client.get("/api/feedback/mine").json()["items"][0]["share"] is None


def test_an_index_means_the_model_the_browser_meant(on):
    b = {"kind": "stored", "path": "b.stl", "scope": "shared"}
    sent = _send(on, [LOCAL, OTHER, STORED, b], [{"model": 3}, {"model": 1}])
    assert [(a["model"], a["state"]) for a in sent["share"]] == [(1, "failed"), (3, "copying")]
    on.as_("admin", True)
    files = on.client.get(f"/api/admin/issue-reports/{sent['id']}/share").json()["files"]
    assert [(f["model"], f["name"], f["state"]) for f in files] == [(1, "made here", "failed"), (3, "b.stl", "shared")]
    refs = on.client.get(f"/api/admin/issue-reports/{sent['id']}/models").json()["models"]
    assert {r["index"]: r["path"] for r in refs} == {0: "own.stl", 1: "made here", 2: PATH, 3: "b.stl"}
    opened = on.client.post(f"/api/feedback/{sent['id']}/share/files/{files[1]['id']}/open", json={"kind": "view"})
    assert on.get(opened.json()).content == STL


def test_switched_off_the_report_is_taken_and_nothing_shared(on):
    on.run(dbm.set_setting, on.pool, report_share.ENABLED_SETTING, "false", updated_by=None)
    sent = _send(on, [STORED], [{"model": 0}])
    assert sent["share"][0]["reason"] == "off" and _copies(on) == []
    assert not _says_shared(on.forge.created[0])


# ── When the issue is posted ─────────────────────────────────────────────────────────────────────


def test_the_issue_goes_out_once_the_last_file_is_there(on):
    models = [STORED, LOCAL, LOCAL]
    sent = _send(on, models, [{"model": 0}, {"model": 1, "size": len(STL)}, {"model": 2, "size": len(STL)}])
    assert on.forge.created == []
    _upload(on, sent["share"][1])
    assert on.forge.created == [] and _row(on, sent)["post_status"] == "pending"
    _upload(on, sent["share"][2])
    assert len(on.forge.created) == 1 and _says_shared(on.forge.created[0])
    assert _row(on, sent)["post_status"] == "posted"
    _due(on, hours=1)
    assert len(on.forge.created) == 1


def test_a_file_that_is_refused_on_the_way_holds_nothing_up(on):
    sent = _waiting(on)
    r = on.client.put(f"/api/feedback/{sent['id']}/share/files/{sent['share'][0]['id']}", content=STL + b"more")
    assert (r.status_code, r.json()["reason"]) == (413, "too_large")
    assert len(on.forge.created) == 1 and not _says_shared(on.forge.created[0])


@pytest.mark.parametrize("beside, says", [([], False), ([STORED], True)])
def test_a_closed_browser_delays_the_issue_two_minutes(on, beside, says):
    share = [{"model": 0, "size": len(STL)}, *({"model": i + 1} for i in range(len(beside)))]
    sent = _send(on, [LOCAL, *beside], share)
    _due(on, seconds=110)
    assert on.forge.created == []
    _due(on, seconds=125)
    assert len(on.forge.created) == 1 and _says_shared(on.forge.created[0]) is says
    _upload(on, sent["share"][0])  # it is shared all the same, and the issue stays as it is
    assert on.client.get(f"/api/feedback/{sent['id']}/share").json()["files_shared"] == 1 + len(beside)
    assert len(on.forge.created) == 1


def test_a_server_posts_what_is_due_when_it_starts(on, tmp_path, running_client):
    sent = _waiting(on)
    on.sql("UPDATE report_shares SET post_due_at = NOW() - INTERVAL '1 second'")
    (tmp_path / "second").mkdir()
    app = create_app(settings_for(tmp_path / "second", POSTGRES_URL))
    client = running_client(app)
    ends = time.monotonic() + 10
    while _row(on, sent)["post_status"] != "posted" and time.monotonic() < ends:
        time.sleep(0.05)
    assert _row(on, sent)["post_status"] == "posted" and len(on.forge.created) == 1
    client.portal.call(app.state.db_pool.close)


def test_a_server_that_dies_before_the_files_are_noted_loses_no_issue(on, monkeypatch):
    async def dies(*_a, **_k):
        raise RuntimeError("gone")

    monkeypatch.setattr(report_share_files, "start", dies)
    body = {"category": "question", "summary": "A question on a model", "what_happened": "How is this meant?"}
    r = on.client.post("/api/feedback", json={**body, "models": [STORED], "share": [{"model": 0}]})
    assert r.status_code == 500 and on.forge.created == []
    _due(on, seconds=125)
    assert len(on.forge.created) == 1 and not _says_shared(on.forge.created[0])


def test_many_processes_post_one_issue(on):
    sent = _waiting(on)
    on.sql("UPDATE report_share_files SET state = 'failed'")

    async def slow():
        await asyncio.sleep(0.1)

    async def at_once():
        now = _utc(seconds=125)
        due = [report_share_post.post_due(on.pool, on.ctx.storage, now=now) for _ in range(4)]
        settled = [report_share_post.post_when_settled(on.pool, on.ctx.storage, sent["id"]) for _ in range(4)]
        await asyncio.gather(*settled, *due)

    on.forge.during = slow
    on.run(at_once)
    assert len(on.forge.created) == 1


def test_a_crash_after_the_issue_was_made_makes_no_second(on, monkeypatch):
    sent = _waiting(on)
    with monkeypatch.context() as m:

        async def dies(*_a, **_k):
            raise ConnectionError("gone")

        m.setattr(dbm, "set_issue_report_post", dies)
        on.sql("UPDATE report_share_files SET state = 'failed'")
        on.run(report_share_post.post_when_settled, on.pool, on.ctx.storage, sent["id"])
    assert len(on.forge.created) == 1 and _row(on, sent)["post_status"] == "pending"
    assert _repost(on, sent).status_code == 409, "the next process has it"
    _due(on, seconds=290)
    assert _row(on, sent)["post_status"] == "pending", "left to whoever claimed it"
    _due(on, seconds=310)
    row = _row(on, sent)
    assert (row["post_status"], row["issue_number"], len(on.forge.created)) == ("posted", 1, 1)


def test_an_admin_posts_again_only_when_the_server_is_done(on, monkeypatch):
    sent = _send(on, [STORED, LOCAL], [{"model": 0}, {"model": 1, "size": len(STL)}])
    assert _repost(on, sent).status_code == 409 and on.forge.created == []
    on.forge.fails = RuntimeError("away")
    _due(on, seconds=125)
    _due(on, hours=1)
    assert _row(on, sent)["post_status"] == "failed", "a tracker that refuses is not asked again"
    on.forge.fails = None
    assert _repost(on, sent).json()["status"] == "posted"
    assert len(on.forge.created) == 1 and _says_shared(on.forge.created[0])
    assert _repost(on, sent).status_code == 409


def test_an_answer_that_never_came_makes_no_second_issue(on, monkeypatch):
    sent = _waiting(on)
    monkeypatch.setattr(report_share_post, "POST_TIMEOUT_S", 0.05)
    create = on.forge.create_issue

    async def made_but_silent(**kwargs):
        await create(**kwargs)
        await asyncio.sleep(30)

    monkeypatch.setattr(on.forge, "create_issue", made_but_silent)
    _due(on, seconds=125)
    assert _row(on, sent)["post_status"] == "failed"
    assert _repost(on, sent).json()["number"] == 1 and len(on.forge.created) == 1


@pytest.mark.parametrize("why", ["sharing off", "bad index", "nothing named"])
def test_a_report_without_files_remembers_that_its_issue_may_be_there(on, monkeypatch, why):
    if why == "sharing off":
        on.run(dbm.set_setting, on.pool, report_share.ENABLED_SETTING, "false", updated_by=None)
    create = on.forge.create_issue

    async def made_but_silent(**kwargs):
        await create(**kwargs)
        raise ConnectionError("no answer")

    with monkeypatch.context() as m:
        m.setattr(on.forge, "create_issue", made_but_silent)
        share = {"sharing off": [{"model": 0}], "bad index": [{"model": 7}, None], "nothing named": None}[why]
        sent = _send(on, [STORED], share)
    assert _row(on, sent)["post_status"] == "failed" and len(on.forge.created) == 1
    # The row that remembers it is no sharing to anybody.
    assert len(on.sql("SELECT * FROM report_shares")) == (share is not None)
    assert on.client.get("/api/feedback/mine").json()["items"][0]["share"] is None
    for call in (on.client.get, on.client.delete):
        assert call(f"/api/feedback/{sent['id']}/share").status_code == 404
    on.as_("admin", True)
    assert on.client.get(f"/api/admin/issue-reports/{sent['id']}/share").status_code == 404
    assert on.run(dbm.report_share_bytes, on.pool) == 0
    on.as_("reporter")

    assert _repost(on, sent).json()["number"] == 1 and len(on.forge.created) == 1
    assert on.sql("SELECT * FROM report_shares") == [], "nothing to remember any more"


def test_a_row_without_files_ends_in_time_without_harm(on):
    on.forge.fails = RuntimeError("away")
    sent = _send(on, [STORED], [{"model": 7}])
    on.run(lambda: report_share_sweep.tick(on.ctx.storage, on.ctx.jobs, on.pool, now=_utc(days=181)))
    (row,) = on.sql("SELECT * FROM report_shares")
    assert row["end_reason"] == "expired" and row["purged_at"] and row["purge_error"] is None
    on.forge.fails = None
    assert _repost(on, sent).json()["status"] == "posted" and not _says_shared(on.forge.created[0])


def test_an_issue_that_cannot_be_looked_for_is_not_made_again(on, monkeypatch):
    """The real client, on a forge that pages; the issue is on the third page, with pull requests between."""
    import httpx

    seen, broken = [], [True]
    sent = _send(on, [STORED])  # posted by the fake, whose issue is what the pages hold
    title = on.forge.created[0]["title"]
    on.sql("UPDATE issue_reports SET post_status = 'failed', issue_number = NULL WHERE id = $1::uuid", sent["id"])

    def handle(request):
        seen.append((request.method, dict(request.url.params)))
        if request.url.path.endswith("/o/r"):
            return httpx.Response(200, json={"private": True})
        assert request.method == "GET", "no issue is made"
        if broken[0]:
            return httpx.Response(500, text="broken")
        page, now = int(request.url.params["page"]), _utc().isoformat()
        rows = [
            {"number": n, "title": title if n % 2 or n == 14 else "t", "state": "open", "created_at": now}
            | ({"pull_request": {"url": "x"}} if n % 2 else {})
            for n in range(250, 0, -1)
        ]
        return httpx.Response(200, json=rows[(page - 1) * 100 : page * 100])

    client = GitHubClient(repo="o/r", token="t", transport=httpx.MockTransport(handle))
    monkeypatch.setattr(routes, "_client", lambda _cfg: client)
    assert _repost(on, sent).json()["status"] == "failed"
    broken[0] = False
    assert _repost(on, sent).json()["number"] == 14
    assert [p["page"] for m, p in seen if "page" in p] == ["1", "1", "2", "3"]


def test_a_withdrawal_while_the_issue_waits_posts_it_without_the_words(on):
    sent = _send(on, [STORED, LOCAL], [{"model": 0}, {"model": 1, "size": len(STL)}])
    assert on.client.delete(f"/api/feedback/{sent['id']}/share").json()["shared"] is False
    assert len(on.forge.created) == 1 and not _says_shared(on.forge.created[0])


# ── What the tracker is told ─────────────────────────────────────────────────────────────────────


def _private_things(site, sent) -> list[str]:
    (file,) = site.sql("SELECT * FROM report_share_files WHERE report_id = $1::uuid", sent["id"])
    version = json.loads(file["source_version"])
    out = [PATH, NAME, NAME.rpartition(".")[0], FOLDER, INSIDE, str(len(BYTES)), str(file["id"])]
    out += ["users/reporter", "user:me", "reporter", "report_copies", "/share", "/blobs/"]
    return out + [str(version["e_tag"]).strip('"')]


def _assert_tells_nothing(site, sent, issue):
    whole = "\n".join([issue["title"], issue["body"], *issue["labels"]])
    links = re.findall(r"[a-z]+://[^\s)>\]]+", whole)
    assert links == [ir.report_link("https://viewer.invalid", sent["id"])]
    # The fixed words of every issue are no news of this one.
    own = whole.replace("written by the reporter", "").replace("everything the reporter wrote", "")
    read = unquote(unquote(own)).casefold()
    assert [x for x in _private_things(site, sent) if x.casefold() in read] == []


TYPED = f"{NAME} / {quote(NAME)} / {NAME.upper()} / {quote(PATH.upper(), safe='')} / {PATH}"
TITLE_AND_NOTES = {"summary": f"{NAME} {quote(NAME)} {NAME.upper()}", "what_happened": TYPED}


@pytest.mark.parametrize("private", [True, False])
def test_the_tracker_learns_that_a_model_is_shared_and_nothing_of_it(on, private):
    on.forge.private = private
    on.forge.fails = RuntimeError("away")
    sent = _send(on, [STORED], [{"model": 0}], **TITLE_AND_NOTES)
    on.forge.fails = None
    first = _send(on, [STORED], [{"model": 0}], **TITLE_AND_NOTES)
    assert _repost(on, sent).json()["status"] == "posted"
    assert len(on.forge.created) == 2
    for report, issue in zip((first, sent), on.forge.created):
        assert issue["body"].count("shared with") == 1 and _says_shared(issue)
        assert ("### Notes" in issue["body"]) is private
        assert issue["labels"] == ["user-report", "source:feedback", "feedback:question"]
        _assert_tells_nothing(on, report, issue)


@pytest.mark.parametrize("private", [True, False])
def test_posted_again_after_a_withdrawal_the_words_are_gone(on, private):
    on.forge.private, on.forge.fails = private, RuntimeError("away")
    sent = _send(on, [STORED], [{"model": 0}], **TITLE_AND_NOTES)
    assert on.client.delete(f"/api/feedback/{sent['id']}/share").json()["deleted"] is True
    on.forge.fails = None
    assert _repost(on, sent).json()["status"] == "posted"
    (issue,) = on.forge.created
    assert "shared" not in issue["body"]
    _assert_tells_nothing(on, sent, issue)


def test_a_failed_post_keeps_and_logs_no_name(on, caplog):
    on.forge.fails = RuntimeError(f"422 for {TYPED}")
    with caplog.at_level("INFO"):
        sent = _send(on, [STORED], [{"model": 0}])
    error = _row(on, sent)["post_error"]
    assert error.startswith("422 for [model]") and _row(on, sent)["post_status"] == "failed"
    told = json.dumps(_repost(on, sent).json())
    ours = "\n".join(r.getMessage() for r in caplog.records if r.name.startswith("ada"))
    for text in (error, told, ours):
        assert NAME[:6].casefold() not in unquote(unquote(text)).casefold(), text


# ── What the reporter's log says ─────────────────────────────────────────────────────────────────


def _open(site, sent, file_id, sub, admin=False):
    r = site.as_(sub, admin).client.post(
        f"/api/feedback/{sent['id']}/share/files/{file_id}/open", json={"kind": "view"}
    )
    site.as_("reporter")
    assert r.status_code == 201, r.text
    return r.json()


def test_the_log_says_what_is_shared_with_one_question_for_all(on, monkeypatch):
    asked = []
    summaries = dbm.report_share_summaries

    async def counted(pool, ids):
        asked.append(len(ids))
        return await summaries(pool, ids)

    monkeypatch.setattr(dbm, "report_share_summaries", counted)
    shared, plain, over = _send(on, [STORED], [{"model": 0}]), _send(on, [STORED]), _send(on, [STORED], [{"model": 0}])
    waiting = _waiting_beside(on)
    _open(on, shared, shared["share"][0]["id"], "admin", True)
    _open(on, shared, shared["share"][0]["id"], "reporter")
    on.as_("admin", True).client.delete(f"/api/feedback/{over['id']}/share")
    on.as_("reporter")

    items = {i["id"]: i["share"] for i in on.client.get("/api/feedback/mine").json()["items"]}
    assert asked == [4]
    assert items[plain["id"]] is None
    got = items[shared["id"]]
    assert (got["shared"], got["files_shared"], got["files_waiting"], got["opened"]["count"]) == (True, 1, 0, 1)
    assert got["opened"]["last_at"] and got["ended_at"] is None and got["expires_at"]
    assert (items[waiting["id"]]["shared"], items[waiting["id"]]["files_waiting"]) == (True, 1)
    ended = items[over["id"]]
    assert (ended["shared"], ended["ended_by"], ended["end_reason"], ended["deleted"]) == (
        False,
        "admin",
        "withdrawn",
        True,
    )
    assert "admin-" not in json.dumps(items) and NAME not in json.dumps(items)
    one = on.client.get(f"/api/feedback/{shared['id']}/share").json()
    assert {k: v for k, v in one.items() if k != "files"} == got


def _waiting_beside(site):
    return _send(site, [LOCAL], [{"model": 0, "size": len(STL)}])


# ── From the form to the end ─────────────────────────────────────────────────────────────────────


def test_a_report_shares_two_models_until_they_are_withdrawn(on):
    config = on.client.get("/api/feedback/config").json()["share"]
    assert config["enabled"] is True and config["max_bytes"] == report_share.MAX_BYTES
    sent = _send(on, [STORED, LOCAL], [{"model": 0}, {"model": 1, "size": len(STL)}])
    _upload(on, sent["share"][1])

    on.as_("admin", True)
    assert on.client.get(f"/api/scopes/user:reporter/blobs/{quote(PATH)}").status_code in (400, 403, 404)
    states = on.client.get(f"/api/admin/issue-reports/{sent['id']}/models").json()["models"]
    assert [(s["index"], s["state"], s["reason"]) for s in states] == [
        (0, "refused", "personal"),
        (1, "refused", "local"),
    ]
    files = on.client.get(f"/api/admin/issue-reports/{sent['id']}/share").json()["files"]
    assert [(f["model"], f["name"], f["state"]) for f in files] == [(0, NAME, "shared"), (1, "own.stl", "shared")]
    opened = []
    for file, data in zip(files, (BYTES, STL)):
        r = on.client.post(f"/api/feedback/{sent['id']}/share/files/{file['id']}/open", json={"kind": "download"})
        opened.append(r.json())
        assert on.get(opened[-1]).content == data
    assert sum(sent["id"] in key for key in _copies(on)) >= 2
    on.as_("reporter")
    assert on.client.get(f"/api/feedback/{sent['id']}/share").json()["opened"]["count"] == 2

    done = on.client.delete(f"/api/feedback/{sent['id']}/share").json()
    assert (done["shared"], done["end_reason"], done["deleted"]) == (False, "withdrawn", True)
    for user in (("admin", True), ("reporter",)):
        on.as_(*user)
        for file in files:
            url = f"/api/feedback/{sent['id']}/share/files/{file['id']}/open"
            assert on.client.post(url, json={"kind": "view"}).status_code == 410
    on.as_("admin", True)
    assert [on.get(o).status_code for o in opened] == [410, 410]
    ids = [sent["id"], *(f["id"] for f in files)]
    assert [k for k in _copies(on) if any(i in k for i in ids)] == []
    assert on.run(on.ctx.storage.get_bytes, Scope.user("reporter"), PATH) == BYTES, "the original stays"
    assert _row(on, sent)["post_status"] == "posted"


# ── The console lines and the trace, attached once the issue is posted ───────────────────────────


@pytest.fixture
def attaching(on, monkeypatch):
    """``on`` with the logs attached to its issues, in a tracker that takes files."""
    on.forge.uploads, on.forge.during_upload = [], None

    async def target(_pool):
        return {"kind": "forgejo", "repo": "o/r", "token": "t0ken", "base_url": "https://forge.invalid"}

    async def prepare_upload(_release, *, allowed):
        pass

    async def upload_bundle(number, *, name, data, release):
        on.forge.uploads.append((number, name))
        if on.forge.during_upload is not None:
            await on.forge.during_upload()
        return ""

    async def update_issue_body(number, *, body):
        on.forge.issues[number - 1].body = body

    monkeypatch.setattr(admin_audit_perf, "load_issue_target_config", target)
    monkeypatch.setattr(on.forge, "prepare_upload", prepare_upload, raising=False)
    monkeypatch.setattr(on.forge, "upload_bundle", upload_bundle, raising=False)
    monkeypatch.setattr(on.forge, "update_issue_body", update_issue_body, raising=False)
    on.run(dbm.set_setting, on.pool, feedback_logs.ENABLED_SETTING, "true", updated_by=None)
    return on


LINES = {"console_errors": [{"level": "error", "message": "x"}], "logs_to_tracker": True}


@pytest.mark.parametrize("wish", [None, [{"model": 0}]])
def test_logs_are_attached_to_a_posted_issue(attaching, wish):
    sent = _send(attaching, [STORED], wish, **LINES)
    row = _row(attaching, sent)
    assert row["post_status"] == "posted" and attaching.forge.uploads == [(1, f"report-{sent['id']}.zip")]
    assert row["tracker_logs"] == {
        "told": True,
        "state": "attached",
        "name": f"report-{sent['id']}.zip",
        "console": True,
        "trace": False,
    }
    assert "The console lines are attached to this issue" in attaching.forge.issues[0].body


def test_an_upload_slower_than_a_post_may_be_leaves_the_issue_posted(attaching, monkeypatch):
    sent = _send(attaching, [LOCAL], [{"model": 0, "size": len(STL)}], **LINES)
    monkeypatch.setattr(report_share_post, "POST_TIMEOUT_S", 0.5)
    seen = []

    async def slow():
        seen.append(await dbm.report_post_state(attaching.pool, sent["id"]))
        await asyncio.sleep(1.0)

    attaching.forge.during_upload = slow
    _due(attaching, seconds=125)
    row = _row(attaching, sent)
    assert (row["post_status"], row["post_error"], row["tracker_logs"]["state"]) == ("posted", None, "attached")
    assert seen[0][0] is False, "nobody posts it again while it uploads"
    _due(attaching, hours=1)
    assert len(attaching.forge.created) == 1 and len(attaching.forge.uploads) == 1


def test_many_processes_attach_one_zip(attaching, monkeypatch):
    attaching.forge.fails = RuntimeError("away")
    sent = _send(attaching, [STORED], **LINES)
    attaching.forge.fails = None
    row = _row(attaching, sent)
    posted = attaching.run(routes.post_feedback_issue, attaching.pool, row)

    async def at_once():
        args = (attaching.pool, attaching.ctx.storage, row, posted)
        await asyncio.gather(*(routes.attach_logs(*args) for _ in range(6)))

    attaching.run(at_once)
    assert len(attaching.forge.uploads) == 1 and _row(attaching, sent)["tracker_logs"]["state"] == "attached"


def test_a_report_without_the_notice_has_none_to_claim(attaching):
    sent = _send(attaching, [STORED], **{**LINES, "logs_to_tracker": False}, env={"tracker_logs": {"told": True}})
    assert attaching.forge.uploads == []
    assert _row(attaching, sent)["tracker_logs"] == {"state": "not_attached", "reason": "not_told"}
    assert attaching.run(dbm.claim_report_logs, attaching.pool, sent["id"]) is False
