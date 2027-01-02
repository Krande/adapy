"""Attaching a feedback report's console lines and trace to its issue (feedback_logs.py): only to a repository
that is private when asked just before, only when the reporter was told, and never at the cost of the issue. The
forge is a stand-in behind the real client, so what is asked of it is counted in requests."""

from __future__ import annotations

import asyncio
import inspect
import io
import json
import time
import zipfile

import httpx
import pytest

from ada.comms.rest import feedback as fb
from ada.comms.rest import feedback_logs as logs
from ada.comms.rest import host_exposure
from ada.comms.rest import issue_report as ir
from ada.comms.rest import report_model as rm
from ada.comms.rest.issue_client import ForgejoClient, GitHubClient
from ada.comms.rest.routes import feedback as routes

from .test_feedback import (  # noqa: F401 - fdb is a fixture
    B64,
    PNG,
    TOKEN,
    WEBM,
    _app,
    _as,
    _feedback,
    _user,
    fdb,
)

fastapi_testclient = pytest.importorskip("fastapi.testclient")
TestClient = fastapi_testclient.TestClient

BASE = "https://forge.invalid/api/v1"
SECRET = "s3cr3tVALUE0123456789"
FOOTER = (
    "_Opened from the viewer's Feedback panel. The images, the trace, any recording, the console lines and the open "
    "models are kept on the instance behind the link above (studio sign-in required)._"
)
MODELS = [{"kind": "stored", "path": "Quiet Folder/Hidden Bracket 7.stl", "scope": "user:me"}]


class Forge:
    """One repository. ``private``: its answer, or the answers one after another (the last one stays); None
    fails. ``upload``: the status of an upload."""

    def __init__(self, private=True, upload=201, base=BASE):
        self.private, self.upload, self.base = private, upload, base
        self.calls: list[tuple[str, str]] = []
        self.issue: dict | None = None
        self.made = 0
        self.files: list[tuple[str, bytes]] = []
        self.hang: str | None = None
        self.fails: set[str] = set()

    def client(self):
        made = GitHubClient if "github" in self.base else ForgejoClient
        return made(base_url=self.base, repo="o/r", token=TOKEN, transport=httpx.MockTransport(self.answer))

    def _private(self):
        if isinstance(self.private, list):
            return self.private.pop(0) if len(self.private) > 1 else self.private[0]
        return self.private

    async def answer(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path.split("/repos/o/r", 1)[1]
        call = (request.method, path)
        self.calls.append(call)
        what = " ".join(call)
        if self.hang and what.startswith(self.hang):
            await asyncio.sleep(30)
        if what in self.fails:
            return httpx.Response(500, text="broken")
        if what == "GET ":
            private = self._private()
            return httpx.Response(200, json={"private": private}) if private is not None else httpx.Response(502)
        if path == "/labels":
            return httpx.Response(200, json=[]) if request.method == "GET" else httpx.Response(201, json={"id": 1})
        if what == "POST /issues":
            self.made += 1
            self.issue = {**json.loads(request.content), "number": self.made, "html_url": "https://forge.invalid/1"}
            return httpx.Response(201, json={**self.issue, "labels": []})
        if what == "GET /issues":
            listed = [{**self.issue, "labels": []}] if self.issue else []
            return httpx.Response(200, json=listed if request.url.params.get("page") == "1" else [])
        if path == "/issues/1" and request.method in ("GET", "PATCH"):
            if request.method == "PATCH":
                self.issue |= json.loads(request.content)
            return httpx.Response(200, json={**self.issue, "labels": []})
        if what == "POST /issues/1/assets":
            if self.upload != 201:
                return httpx.Response(self.upload, text="attachment.allowed_types does not have it: a long answer")
            content = request.content.split(b"\r\n\r\n", 1)[1].rsplit(b"\r\n--", 1)[0]
            self.files.append((request.url.params["name"], content))
            return httpx.Response(201, json={"browser_download_url": "https://forge.invalid/a"})
        raise AssertionError(what)


def _trace(**over) -> str:
    return json.dumps(
        {
            "format": fb.TRACE_FORMAT,
            "duration_ms": 10,
            "scene": {
                "models": [{"kind": "stored", "scope": "project:p-4711", "path": "Quiet Folder/Hidden Bracket 7.stl"}]
            },
            "events": [
                {"t": 0, "kind": "model", "sources": ["earlier/Closed Before.ifc"]},
                {"t": 1, "kind": "action", "label": "hide Closed Before", "state": "done"},
                {"t": 2, "kind": "console", "level": "error", "message": f"token={SECRET} in hidden%20bracket%207.stl"},
                {
                    "t": 3,
                    "kind": "x",
                    "deep": [{"er": {"msg": f"https://h.invalid/a?sig={SECRET}", "k token=" + SECRET: 1}}],
                },
            ],
            **over,
        }
    )


CONSOLE = [
    {
        "level": "error",
        "message": f"GET https://h.invalid/Quiet%20Folder/Hidden%20Bracket%207.stl?X-Amz-Signature={SECRET}",
    },
    {
        "level": "warn",
        "message": f"Bearer {SECRET} of Person member-1 <person@example.com>, id member-1, three@0.160.0",
    },
]


@pytest.fixture
def site(tmp_path, fdb, monkeypatch):  # noqa: F811
    """The app with the setting on, a private Forgejo repository as the target and a member signed in."""
    fdb["forge"] = Forge()
    fdb["cfg"] = {"kind": "forgejo", "repo": "o/r", "base_url": BASE, "token": TOKEN, "token_env": "T"}
    fdb["settings"][logs.ENABLED_SETTING] = "true"
    monkeypatch.setattr(routes, "_client", lambda _cfg: fdb["forge"].client())
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        fdb["app"], fdb["client"] = app, client
        yield fdb
        app.dependency_overrides.clear()


def _send(site, **over) -> dict:
    body = _feedback(
        **{"logs_to_tracker": True, "trace": _trace(), "console_errors": CONSOLE, "models": MODELS, **over}
    )
    body = {k: v for k, v in body.items() if v is not None}
    r = site["client"].post("/api/feedback", json=body)
    assert r.status_code == 201, r.text
    return site["rows"][r.json()["id"]]


def _uploads(forge) -> int:
    return sum(path.endswith("/assets") for _, path in forge.calls)


def _nothing_attached(site, row, reason):
    forge = site["forge"]
    assert _uploads(forge) == 0 and forge.files == []
    assert row["post_status"] == "posted" and forge.made == 1 and FOOTER in forge.issue["body"]
    assert (row["tracker_logs"]["state"], row["tracker_logs"]["reason"]) == ("not_attached", reason)


def _admin(site):
    _as(site["app"], _user(sub="admin-1", is_admin=True))
    return site["client"]


# ── Off ──────────────────────────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("value", [None, "false"])
def test_off_asks_the_forge_for_the_issue_alone_and_says_what_it_said(site, value):
    site["settings"].pop(logs.ENABLED_SETTING)
    if value:
        site["settings"][logs.ENABLED_SETTING] = value
    assert site["client"].get("/api/feedback/config").json()["logs_to_tracker"] is False
    row = _send(site)
    forge = site["forge"]
    assert forge.calls == [("GET", ""), ("GET", "/labels"), *[("POST", "/labels")] * 3, ("POST", "/issues")]
    assert FOOTER in forge.issue["body"] and "attached to this issue" not in forge.issue["body"]
    assert row.get("tracker_logs") is None


# ── On ───────────────────────────────────────────────────────────────────────────────────────────


def test_a_private_repository_gets_the_zip_once_and_the_issue_says_so(site):
    config = site["client"].get("/api/feedback/config")
    assert config.json()["logs_to_tracker"] is True
    assert "o/r" not in config.text and "forge.invalid" not in config.text
    row = _send(site, images=[B64(PNG)], video=B64(WEBM))
    forge = site["forge"]
    ((name, data),) = forge.files
    assert name == f"report-{row['id']}.zip"
    # The forge is asked again, and nothing comes between its answer and the upload.
    at = forge.calls.index(("POST", "/issues/1/assets"))
    assert forge.calls[at - 1] == ("GET", "") and forge.calls.index(("POST", "/issues")) < at - 1
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.namelist() == ["console.json", "trace.json"]
        console, trace = json.loads(zf.read("console.json")), json.loads(zf.read("trace.json"))
        text = (zf.read("console.json") + zf.read("trace.json")).decode()
    assert [c["level"] for c in console] == ["error", "warn"] and "three@0.160.0" in console[1]["message"]
    assert [e["kind"] for e in trace["events"]] == ["model", "action", "console", "x"]
    assert trace["events"][0]["sources"] == ["[model]"] and trace["events"][1]["label"] == "hide [model]"
    assert trace["format"] == fb.TRACE_FORMAT and trace["scene"]["models"][0]["kind"] == "stored"
    for hidden in (SECRET, "racket", "Quiet", "quiet", "Closed", "p-4711", "member-1", "Person", "person@"):
        assert hidden not in text, hidden
    body = forge.issue["body"]
    assert f"The recorded trace and the console lines are attached to this issue as `{name}`" in body
    assert fb.KEPT_WORDS not in body and "open models are kept on the instance" in body
    assert "> The hull plate near frame 12" in body
    assert row["tracker_logs"] == {"told": True, "state": "attached", "name": name, "console": True, "trace": True}
    seen = _admin(site).get(f"/api/admin/issue-reports/{row['id']}").json()
    assert seen["tracker_logs"]["state"] == "attached"


@pytest.mark.parametrize(
    "over, files, says",
    [
        ({"trace": None}, ["console.json"], "The console lines are attached"),
        ({"console_errors": []}, ["trace.json"], "The recorded trace is attached"),
        ({"console_errors": [], "trace": None}, None, None),
    ],
)
def test_only_what_there_is_goes_in(site, over, files, says):
    row = _send(site, **over)
    if files is None:
        return _nothing_attached(site, row, "nothing")
    ((_, data),) = site["forge"].files
    assert zipfile.ZipFile(io.BytesIO(data)).namelist() == files and says in site["forge"].issue["body"]


@pytest.mark.parametrize("category", list(fb.CATEGORIES))
def test_every_category_gets_its_trace_into_the_zip_once(site, category):
    row = _send(site, category=category)
    ((_, data),) = site["forge"].files
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.namelist() == ["console.json", "trace.json"]
        assert len(json.loads(zf.read("trace.json"))["events"]) == row["assets"]["trace.json"]["events"] == 4
        assert len(json.loads(zf.read("console.json"))) == len(CONSOLE)


# ── Only a repository that is private now ────────────────────────────────────────────────────────


@pytest.mark.parametrize("private, reason", [(False, "public"), (None, "unknown")])
def test_public_or_unknown_gets_nothing(site, private, reason):
    site["forge"].private = private
    assert site["client"].get("/api/feedback/config").json()["logs_to_tracker"] is False
    site["forge"].private = [private]
    site["forge"].calls.clear()
    row = _send(site)
    forge = site["forge"]
    assert _uploads(forge) == 0 and forge.made == 1
    assert row["tracker_logs"]["reason"] == reason


@pytest.mark.parametrize("then, reason", [(False, "public"), (None, "unknown")])
def test_a_remembered_private_does_not_count(site, then, reason):
    site["forge"].private = [True, then]
    assert site["client"].get("/api/feedback/config").json()["logs_to_tracker"] is True
    row = _send(site)
    _nothing_attached(site, row, reason)
    assert "> The hull plate" in site["forge"].issue["body"], "the notes went by the remembered answer"


def test_no_answer_in_time_gets_nothing(site, monkeypatch):
    assert site["client"].get("/api/feedback/config").json()["logs_to_tracker"] is True
    monkeypatch.setattr(logs, "ASK_TIMEOUT_S", 0.05)
    forge, answer = site["forge"], site["forge"].answer

    async def only_the_repository_hangs(request):
        forge.hang = "GET " if request.url.path.endswith("/repos/o/r") else None
        return await answer(request)

    forge.answer = only_the_repository_hangs
    _nothing_attached(site, _send(site), "unknown")


def test_an_internal_host_makes_no_exception(site, monkeypatch):
    async def internal(*_a, **_k):
        raise AssertionError("the exception for debug bundles is not asked for")

    site["settings"][host_exposure.HOST_EXPOSURE_SETTING] = host_exposure.INTERNAL
    site["cfg"] |= {"base_url": "http://127.0.0.1:3000/api/v1", "host_exposure": host_exposure.INTERNAL}
    site["forge"].base = "http://127.0.0.1:3000/api/v1"
    for name in [n for n in dir(host_exposure) if inspect.iscoroutinefunction(getattr(host_exposure, n))]:
        monkeypatch.setattr(host_exposure, name, internal)
    site["forge"].private = False
    assert site["client"].get("/api/feedback/config").json()["logs_to_tracker"] is False
    row = _send(site)
    assert _uploads(site["forge"]) == 0 and row["tracker_logs"]["reason"] == "public"


def test_an_unknown_kind_of_tracker_takes_no_files(site):
    assert [logs.takes_files(k) for k in ("forgejo", "gitea", "github", "other", None)] == [
        True,
        True,
        True,
        False,
        False,
    ]


# ── Only when the reporter was told ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("said", [None, False, "true", 1])
def test_a_page_that_did_not_say_so_gets_no_zip(site, said):
    row = _send(site, logs_to_tracker=said)
    _nothing_attached(site, row, "not_told")


def _post_again(site, row):
    return _admin(site).post(f"/api/admin/issue-reports/{row['id']}/post")


def test_a_report_from_before_the_switch_gets_none_when_it_is_posted_later(site):
    site["settings"][logs.ENABLED_SETTING] = "false"
    site["forge"].fails = {"POST /issues"}
    row = _send(site)  # the page says so, but it was not so
    assert row["post_status"] == "failed" and row.get("tracker_logs") is None
    site["settings"][logs.ENABLED_SETTING] = "true"
    site["forge"].fails = set()
    assert _post_again(site, row).json()["status"] == "posted"
    _nothing_attached(site, row, "not_told")


def test_switched_off_before_it_is_posted_attaches_nothing(site):
    site["forge"].fails = {"POST /issues"}
    row = _send(site)
    site["settings"][logs.ENABLED_SETTING] = "false"
    site["forge"].fails = set()
    assert _post_again(site, row).json()["status"] == "posted"
    _nothing_attached(site, row, "off")


@pytest.mark.parametrize("where", ["env", "model", "body"])
def test_a_request_cannot_write_what_the_server_notes(site, where):
    noted = {"tracker_logs": {"told": True}, "told": True}
    over = noted if where == "body" else {where: noted}
    row = _send(site, logs_to_tracker=None, **over)
    _nothing_attached(site, row, "not_told")


# ── The issue never pays for it ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("status, reason", [(413, "too_large"), (422, "refused"), (403, "refused"), (500, "no_answer")])
def test_a_refused_upload_leaves_the_issue_posted(site, status, reason):
    site["forge"].upload = status
    row = _send(site)
    forge = site["forge"]
    assert (row["post_status"], row["post_error"], forge.made, _uploads(forge)) == ("posted", None, 1, 1)
    assert row["tracker_logs"]["reason"] == reason and "allowed_types" not in json.dumps(row["tracker_logs"])
    assert FOOTER in forge.issue["body"]
    assert _post_again(site, row).status_code == 409 and (forge.made, _uploads(forge)) == (1, 1)


def test_a_slow_upload_leaves_the_issue_posted_and_is_not_tried_again(site, monkeypatch):
    monkeypatch.setattr(logs, "UPLOAD_TIMEOUT_S", 0.05)
    site["forge"].hang = "POST /issues/1/assets"
    started = time.monotonic()
    row = _send(site)
    assert time.monotonic() - started < 10, "the upload is not waited for to its end"
    assert (row["post_status"], row["tracker_logs"]["reason"]) == ("posted", "no_answer")
    assert _post_again(site, row).status_code == 409 and _uploads(site["forge"]) == 1


def test_an_attempt_that_broke_off_is_not_repeated(site):
    site["forge"].fails = {"POST /issues"}
    row = _send(site)
    row["tracker_logs"] = {"told": True, "state": "sending"}
    site["forge"].fails = set()
    assert _post_again(site, row).json()["status"] == "posted"
    assert _uploads(site["forge"]) == 0 and row["tracker_logs"]["state"] == "sending"


def test_posting_again_attaches_once_and_makes_no_second_issue(site, monkeypatch):
    forge, post = site["forge"], routes.db_module.set_issue_report_post

    async def forgets(pool, report_id, *, status, **kw):
        await post(pool, report_id, status="failed", error="no answer")

    with monkeypatch.context() as m:  # the issue is made, and its number is not saved
        m.setattr(routes.db_module, "set_issue_report_post", forgets)
        m.setattr(routes, "attach_logs", _nothing)
        row = _send(site)
    assert row["post_status"] == "failed" and forge.made == 1 and _uploads(forge) == 0
    assert _post_again(site, row).json()["number"] == 1
    assert (forge.made, len(forge.files), row["tracker_logs"]["state"]) == (1, 1, "attached")


async def _nothing(*_a, **_k):
    return None


@pytest.mark.parametrize("fails", ["GET /issues/1", "PATCH /issues/1"])
def test_an_issue_that_cannot_be_changed_is_noted(site, fails):
    site["forge"].fails = {fails}
    row = _send(site)
    assert row["post_status"] == "posted" and len(site["forge"].files) == 1
    assert (row["tracker_logs"]["state"], row["tracker_logs"]["issue_says"]) == ("attached", False)


def test_a_trace_that_is_gone_costs_only_the_zip(site, monkeypatch):
    async def gone(*_a, **_k):
        raise KeyError("gone")

    monkeypatch.setattr(logs, "_stored_trace", gone)
    _nothing_attached(site, _send(site), "error")


def test_too_large_a_zip_is_not_sent(site, monkeypatch):
    monkeypatch.setattr(logs, "ZIP_MAX_BYTES", 100)
    _nothing_attached(site, _send(site), "too_large")


# ── The setting ──────────────────────────────────────────────────────────────────────────────────


def test_only_an_admin_reads_or_changes_the_setting(site):
    url, client = "/api/admin/feedback/settings", site["client"]
    assert client.get(url).status_code == 403
    assert client.put(url, json={"attach_logs": False}).status_code == 403
    assert site["settings"][logs.ENABLED_SETTING] == "true"
    _admin(site)
    del site["settings"][logs.ENABLED_SETTING]
    got = client.get(url).json()
    assert (got["enabled"], got["attach_logs"], got["logs_state"]) == (True, False, "off")
    got = client.put(url, json={"attach_logs": True}).json()
    assert (got["enabled"], got["attach_logs"], got["logs_state"]) == (True, True, "attached")
    got = client.put(url, json={"enabled": False}).json()
    assert (got["enabled"], got["attach_logs"]) == (False, True)
    got = client.put(url, json={"enabled": True, "attach_logs": False}).json()
    assert (got["enabled"], got["attach_logs"]) == (True, False)
    before = dict(site["settings"])
    for bad in ({}, [], {"attach_logs": "true"}, {"enabled": True, "attach_logs": 1}, {"enabled": True, "other": True}):
        assert client.put(url, json=bad).status_code == 400, bad
    assert site["settings"] == before


@pytest.mark.parametrize("private, state", [(True, "attached"), (False, "public"), (None, "unknown")])
def test_it_can_be_switched_on_for_any_repository_and_says_what_it_does(site, private, state):
    site["forge"].private = private
    got = _admin(site).put("/api/admin/feedback/settings", json={"attach_logs": True}).json()
    assert got["attach_logs"] is True and got["logs_state"] == state
    site["cfg"] = None
    assert site["client"].get("/api/admin/feedback/settings").json()["logs_state"] == "no_target"


# ── The zip alone ────────────────────────────────────────────────────────────────────────────────


def _zipped(console=None, trace=None, model=None, people=()):
    data = logs.build_zip(console, trace and json.dumps(trace).encode(), model=model, people=list(people))
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: json.loads(zf.read(n)) for n in zf.namelist()}


def test_the_same_report_gives_the_same_bytes():
    model = {"refs": MODELS}
    made = {logs.build_zip(CONSOLE, _trace().encode(), model=model, people=["member-1", "P Q"]) for _ in range(3)}
    assert len(made) == 1 and logs.build_zip([], None, model=None, people=[]) is None


def test_the_format_stays_readable_when_a_model_is_called_like_a_word_of_it():
    trace = {
        "events": [
            {"kind": "camera", "position": [1, 2, 3]},
            {"kind": "console", "level": "error", "message": "camera position"},
        ]
    }
    got = _zipped(trace=trace, model={"sources": ["camera.glb", "position.glb", "events.glb", "error"]})["trace.json"]
    assert got["events"][0] == trace["events"][0]
    assert got["events"][1] == {"kind": "console", "level": "error", "message": "[model] [model]"}


def test_names_of_fields_are_cleaned_and_none_is_lost():
    got = _zipped(trace={"events": [], "Hidden Bracket 7": 1, "hidden bracket 7": 2}, model={"refs": MODELS})[
        "trace.json"
    ]
    assert got == {"events": [], "[model]": 1, "[model] (2)": 2}


@pytest.mark.parametrize("limit", [300, 400, 2000])
def test_a_name_that_a_limit_cut_is_hidden_too(limit):
    text = ("x" * limit + " at Quiet Folder/Hid")[-limit:]
    assert _zipped([{"message": text}], model={"refs": MODELS})["console.json"][0]["message"].endswith("x at [model]")


def test_an_address_redacted_twice_is_marked_once_and_still_counts_as_cut():
    once = ir.redact("https://h.invalid/a?b=c " + "x" * 300 + " Quiet Fol")
    got = _zipped([{"message": ir.redact(once)}], model={"refs": MODELS})["console.json"][0]["message"]
    assert got == "https://h.invalid/a?<redacted> " + "x" * 300 + " [model]"


@pytest.mark.parametrize(
    "text",
    ["a HIDDEN bracket 7 b", "a/Quiet+Folder/x y", "nothing", "é Hidden Bracket 7.stl", "%48idden%20Bracket%207", ""],
)
@pytest.mark.parametrize("limit", [None, 9, 20])
def test_many_texts_are_hidden_as_one_is(text, limit):
    words = rm.private_words({"refs": MODELS})
    assert rm.hider(words)(text, limit) == rm.hide_models(text, words, limit=limit)
    assert "idden" not in rm.hide_models(text, words)


def test_a_reporter_in_a_path_and_a_path_in_a_reporter_are_hidden_whole():
    model = {"refs": [{"kind": "stored", "path": "by Ann Example/Plan of Ann.stl", "scope": "users/ann-1"}]}
    text = "by Ann Example/Plan of Ann.stl, Ann Example (ann-1), ann%2D1, Ann Example ann-1"
    got = _zipped([{"message": text}], model=model, people=["ann-1", "Ann Example ann-1", None])
    assert got["console.json"][0]["message"] == "[model], Ann Example ([model]), [model], [model]"


# ── What else a trace says of models ─────────────────────────────────────────────────────────────

MODEL_ID = "3f2c9a10-77de-4b1c-9c55-0a1b2c3d4e5f"
TAG = "9b2f0c7e51aa-3"
SIZE = 48213377
CHANGED = "2026-03-04T05:06:07.890Z"


def _trace_of_models() -> dict:
    return {
        "format": fb.TRACE_FORMAT,
        "env": {"adapy_version": "1.2.3"},
        "scene": {
            "scope": "project:p-4711",
            "models": [
                {
                    "kind": "stored",
                    "scope": "project:p-4711",
                    "path": "Hidden Bracket 7.stl",
                    "claimed": {"size": SIZE, "last_modified": CHANGED, "e_tag": f'W/"{TAG}"'},
                    "later": {"sha256": "aa11bb22cc33", "note": "anything"},
                },
                {"kind": "local", "path": "Second One.ifc", "claimed": {"size": 7}},
                {"kind": "unheard of", "path": "Third One.ifc"},
            ],
            "sources": ["Hidden Bracket 7.stl", "Fourth One.ifc"],
            "builder": {"modelId": MODEL_ID, "name": "Quiet Frame", "revision": 17, "undoable": 3, "replay": True},
            "later": {"name": "Fifth One.ifc", "volume": 1.5},
        },
        "events": [
            {"t": 1, "kind": "model", "sources": ["Second One.ifc", "Sixth One.ifc"], "versions": ["v17-beta"]},
            {"t": SIZE, "kind": "console", "level": "error", "message": f"GET /api/models/{MODEL_ID}/doc 404"},
            {"t": 3, "kind": "action", "label": f"open {MODEL_ID.upper()} v17-beta", "state": "done"},
            {"t": 4, "kind": "later", "deep": {"models": [{"id": "m-20417", "checksum": "dd44ee55"}], "n": SIZE}},
            {"t": 5, "kind": "note", "text": f"m-20417 dd44ee55 {TAG} {SIZE} bytes of {CHANGED}"},
            {"t": 6, "kind": "camera", "position": [SIZE, 2, 3], "target": [0, 0, 0]},
        ],
    }


def test_of_a_model_the_trace_says_its_kind_alone():
    got = _zipped(trace=_trace_of_models())["trace.json"]
    hidden = "[model]"
    assert got["scene"] == {
        "models": [{"kind": "stored", "path": hidden}, {"kind": "local", "path": hidden}, {"path": hidden}],
        "sources": [hidden, hidden],
        "builder": {"name": hidden},
    }
    assert got["events"] == [
        {"t": 1, "kind": "model", "sources": [hidden, hidden]},
        {"t": SIZE, "kind": "console", "level": "error", "message": f"GET {hidden} 404"},
        {"t": 3, "kind": "action", "label": f"open {hidden} {hidden}", "state": "done"},
        {"t": 4, "kind": "later", "deep": {"models": [{"path": hidden}], "n": hidden}},
        {"t": 5, "kind": "note", "text": " ".join([hidden] * 4) + f" bytes of {hidden}"},
        {"t": 6, "kind": "camera", "position": [SIZE, 2, 3], "target": [0, 0, 0]},
    ]
    assert got["env"] == {"adapy_version": "1.2.3"}


def test_the_console_names_no_id_or_version_of_a_model_of_the_trace_or_the_report():
    ref = {
        "kind": "stored",
        "path": "Seventh One.ifc",
        "scope": "shared",
        "found": {"size": 90210455, "last_modified": "2026-05-06T07:08:09+00:00", "e_tag": "c0ffee-77"},
    }
    lines = [
        {"message": m}
        for m in (
            f"id={MODEL_ID}",
            f"If-None-Match {TAG}",
            "c0ffee-77 of 90210455",
            "since 2026-05-06T07:08:09Z",
            "1.2.3",
        )
    ]
    got = _zipped(lines, _trace_of_models(), model={"refs": [ref]})["console.json"]
    assert [e["message"] for e in got] == [
        "id=[model]",
        "If-None-Match [model]",
        "[model] of [model]",
        "since [model]Z",
        "1.2.3",
    ]


@pytest.mark.parametrize("scene", [None, [], "Eighth One.ifc", {"models": "Eighth One.ifc", "sources": None}])
def test_a_scene_of_another_shape_says_nothing(scene):
    event = {"kind": "note", "text": "Eighth One.ifc" if scene and "Eighth" in str(scene) else "-"}
    got = _zipped(trace={"scene": scene, "events": [event]})["trace.json"]
    assert "Eighth" not in json.dumps(got) and not any((got["scene"] or {}).values())


def test_models_listed_by_name_are_counted_and_not_named():
    trace = {
        "scene": {"sources": {"Ninth One.ifc": {"camera": [1, 2]}}},
        "events": [{"kind": "note", "text": "ninth one"}],
    }
    assert _zipped(trace=trace)["trace.json"] == {
        "scene": {"sources": ["[model]"]},
        "events": [{"kind": "note", "text": "[model]"}],
    }


def test_the_trace_on_the_instance_stays_whole(site):
    sent = _trace_of_models()
    row = _send(site, trace=json.dumps(sent))
    ((_, data),) = site["forge"].files
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert MODEL_ID not in zf.read("trace.json").decode()
    kept = _admin(site).get(f"/api/admin/issue-reports/{row['id']}/assets/{fb.TRACE_NAME}")
    assert kept.status_code == 200 and kept.json()["scene"] == sent["scene"]
