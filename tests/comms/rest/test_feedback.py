"""The Feedback panel (routes/feedback.py, feedback.py): offered only when an admin switched it on
and an issue target is ready; attachments checked and kept on the instance; the forge issue carries
a link, fixed facts and -- only for a private repository -- the reporter's own words; each user sees
their own log, with statuses read from the forge's labels. The forge is a fake: nothing is posted."""

from __future__ import annotations

import base64
import json
import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-feedback-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest import feedback as fb  # noqa: E402
from ada.comms.rest import issue_report as ir  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.issue_client import IssueRef  # noqa: E402
from ada.comms.rest.routes import admin_audit_perf  # noqa: E402
from ada.comms.rest.routes import feedback as routes  # noqa: E402

from .test_worker_access import _settings  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 32
WEBM = b"\x1a\x45\xdf\xa3" + b"\x00" * 64
SVG = b"<svg xmlns='http://www.w3.org/2000/svg'><script>alert(1)</script></svg>"
TOKEN = "ghp_s3cr3tTOKENvalue123456"
SECRET_URL = "https://store.example.com/bucket/deck.ifc?X-Amz-Credential=AKEXAMPLE&X-Amz-Signature=deadbeef"
B64 = lambda b: base64.b64encode(b).decode()  # noqa: E731


def _user(*, sub: str = "member-1", is_admin: bool = False) -> User:
    return User(
        sub=sub,
        email=f"{sub}@example.com",
        display_name=f"Person {sub}",
        groups=frozenset({"admins"} if is_admin else set()),
        is_admin=is_admin,
    )


def _trace() -> str:
    return json.dumps(
        {
            "format": fb.TRACE_FORMAT,
            "duration_ms": 4200,
            "scene": {"scope": "project:p1", "sources": ["models/deck.ifc"]},
            "events": [
                {"t": 0, "kind": "action", "label": "hide 1 object"},
                {"t": 100, "kind": "camera", "position": [1, 2, 3], "target": [0, 0, 0]},
                {"t": 200, "kind": "console", "level": "error", "message": f"fetch failed {SECRET_URL}"},
                {"t": 300, "kind": "console", "level": "warn", "message": f"Authorization: Bearer {TOKEN}"},
            ],
        }
    )


def _feedback(**over) -> dict:
    body = {
        "category": "bug",
        "summary": "Tessellated hull has a hole",
        "what_happened": "The hull plate near frame 12 renders with a missing triangle fan.",
        "expected": "A closed surface.",
        "steps": "Open the hull, orbit to frame 12",
        "trail": [{"label": "load hull.step", "source": "viewer"}],
        "console_errors": [{"level": "error", "message": f"GET {SECRET_URL} failed"}],
        "env": {"adapy_version": "0.206.0", "adacpp_version": "0.9.1", "plugins": [{"id": "p", "version": "1.0.0"}]},
        "model": {"scope": "project:secret-project-id", "sources": ["private/hull.step"]},
    }
    body.update(over)
    return body


class _FakeForge:
    def __init__(self, *, private: bool | None = True):
        self.created: list[dict] = []
        self.private = private
        self.issues: dict[int, IssueRef] = {}
        self.by_label: dict[str, list[IssueRef]] = {}
        self.reads = 0

    async def create_issue(self, *, title, body, labels):
        n = 7 + len(self.created)
        self.created.append({"title": title, "body": body, "labels": list(labels)})
        ref = IssueRef(
            number=n,
            title=title,
            body=body,
            html_url=f"https://forge.example.com/o/r/issues/{n}",
            labels=list(labels),
            state="open",
        )
        self.issues[n] = ref
        return ref

    async def find_issue_by_title(self, title, *, since=None):
        return next((i for i in self.issues.values() if i.title == title), None)

    async def repo_is_private(self):
        if self.private is None:
            raise RuntimeError("no answer")
        return self.private

    async def get_issue(self, number):
        self.reads += 1
        return self.issues[number]

    async def list_issues_by_label(self, label, *, state="open"):
        self.reads += 1
        return self.by_label.get(label, [])


CFG = {"kind": "github", "repo": "o/r", "base_url": None, "token": TOKEN, "token_env": "T"}


@pytest.fixture
def fdb(monkeypatch):
    state: dict = {
        "rows": {},
        "settings": {ir.PUBLIC_URL_SETTING: "https://viewer.example.com", fb.ENABLED_SETTING: "true"},
        "failures": [],
        "cfg": dict(CFG),
        "forge": _FakeForge(),
    }

    async def _insert(pool, *, report_id, **kw):
        row = {
            "id": report_id,
            "created_at": f"2026-01-01T00:00:{len(state['rows']):02d}+00:00",
            "post_status": "pending",
            "post_error": None,
            "issue_number": None,
            "issue_url": None,
            **kw,
        }
        state["rows"][report_id] = row
        return dict(row)

    async def _get(pool, report_id):
        row = state["rows"].get(report_id)
        return dict(row) if row else None

    async def _list(pool, *, limit=100, offset=0, user_sub=None):
        return [dict(r) for r in state["rows"].values() if user_sub is None or r["user_sub"] == user_sub]

    async def _count(pool, user_sub, seconds):
        return sum(1 for r in state["rows"].values() if r["user_sub"] == user_sub)

    async def _failures(pool, *, user_sub, days=90, limit=50):
        return [f for f in state["failures"] if user_sub is None or f["user_sub"] == user_sub]

    async def _set_post(pool, report_id, *, status, error=None, issue_number=None, issue_url=None):
        state["rows"][report_id].update(
            post_status=status, post_error=error, issue_number=issue_number, issue_url=issue_url
        )

    async def _claim_logs(pool, report_id):
        logs = state["rows"][report_id].get("tracker_logs") or {}
        if not logs.get("told") or "state" in logs:
            return False
        state["rows"][report_id]["tracker_logs"] = {**logs, "state": "sending"}
        return True

    async def _set_logs(pool, report_id, outcome):
        row = state["rows"][report_id]
        row["tracker_logs"] = {**(row.get("tracker_logs") or {}), **outcome}

    async def _get_setting(pool, key):
        return state["settings"].get(key)

    async def _set_setting(pool, key, value, *, updated_by=None):
        state["settings"][key] = value

    async def _noop(*_a, **_k):
        return None

    async def _empty(*_a, **_k):
        return []

    async def _no_shares(*_a, **_k):
        return {}

    async def _not_waiting(*_a, **_k):
        return False, 0

    async def _cfg(pool):
        return state["cfg"]

    for name, fn in {
        "insert_issue_report": _insert,
        "get_issue_report": _get,
        "list_issue_reports": _list,
        "count_issue_reports_since": _count,
        "list_user_failures": _failures,
        "set_issue_report_post": _set_post,
        "claim_report_logs": _claim_logs,
        "set_report_logs": _set_logs,
        "get_setting": _get_setting,
        "set_setting": _set_setting,
        "get_corpus_by_slug": _noop,
        "create_corpus": _noop,
        "upsert_user": _noop,
        "list_user_projects": _empty,
        "list_corpora": _empty,
        "report_has_shared_copy": _noop,
        "report_share_summaries": _no_shares,
        "report_post_state": _not_waiting,
        "finish_report_post": _noop,
    }.items():
        monkeypatch.setattr(db_module, name, fn)
    monkeypatch.setattr(admin_audit_perf, "load_issue_target_config", _cfg)
    monkeypatch.setattr(routes, "_client", lambda cfg: state["forge"])
    routes.clear_cache()
    yield state
    routes.clear_cache()


def _app(tmp_path, who=None):
    app = create_app(_settings(tmp_path))
    return app


def _as(app, user):
    app.dependency_overrides[auth_module.current_user] = lambda: user


# ── Pure rules ─────────────────────────────────────────────────────────────────────────────────


def test_categories_and_their_gates():
    assert list(fb.CATEGORIES) == ["bug", "feature", "question", "performance", "docs"]
    with pytest.raises(ir.ReportRejected) as exc:
        fb.validate_feedback(_feedback(category="rant"))
    assert exc.value.fields == ["category"]
    # A feature request needs a title and notes, nothing about what was expected.
    ok = fb.validate_feedback(
        {"category": "feature", "summary": "Measure between edges", "what_happened": "Snap to edge midpoints"}
    )
    assert ok.category == "feature" and ok.report.expected == "" and ok.report.steps == ""
    with pytest.raises(ir.ReportRejected) as exc:
        fb.validate_feedback({"category": "question", "summary": "short", "what_happened": "?"})
    assert exc.value.fields == ["summary", "what_happened"]
    # A bug keeps the report's own gate.
    with pytest.raises(ir.ReportRejected) as exc:
        fb.validate_feedback(_feedback(expected=""))
    assert exc.value.fields == ["expected"]


def test_attachment_types_and_limits():
    ok = fb.validate_feedback(
        _feedback(images=[B64(PNG), "data:image/jpeg;base64," + B64(JPEG)], video=B64(WEBM), trace=_trace())
    )
    assert [n for n, _, _ in ok.images] == ["image-1.png", "image-2.jpg"]
    assert ok.video[0] == "recording.webm"
    for bad, field in (
        ({"images": [B64(SVG)]}, "images"),  # an SVG can carry script: never accepted
        ({"images": [B64(PNG)] * (fb.IMAGES_MAX + 1)}, "images"),
        ({"images": ["!!"]}, "images"),
        ({"video": B64(PNG)}, "video"),
        ({"trace": json.dumps({"format": "other", "events": []})}, "trace"),
        ({"trace": "not json"}, "trace"),
    ):
        with pytest.raises(ir.ReportRejected) as exc:
            fb.validate_feedback(_feedback(**bad))
        assert exc.value.fields == [field], bad
    big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (fb.IMAGE_MAX_BYTES + 1)
    with pytest.raises(ir.ReportRejected):
        fb.validate_feedback(_feedback(images=[B64(big)]))


def test_the_trace_is_redacted_again_on_the_server():
    data, meta = fb.validate_trace(_trace())
    text = data.decode()
    for secret in ("deadbeef", "AKEXAMPLE", TOKEN):
        assert secret not in text
    assert "store.example.com/bucket/deck.ifc?<redacted>" in text
    assert (
        meta["events"] == 4
        and meta["kinds"] == {"action": 1, "camera": 1, "console": 2}
        and meta["duration_ms"] == 4200
    )


def test_status_reads_the_triage_and_release_labels():
    s = fb.issue_status
    assert s("open", None, [])["code"] == "open"
    assert s("open", None, ["triage:fix"])["code"] == "triaged"
    assert s("open", None, ["triage:not-ours"])["code"] == "not_ours"
    assert s("open", None, ["triage:recheck"])["code"] == "recheck"
    assert s("open", None, ["triage:fix", "status:in-progress"])["code"] == "in_progress"
    st = s("open", None, ["triage:fix", "status:fix-in-release", "release:plugins-1.4.0"])
    assert st["code"] == "fix_in_release" and st["release"] == ["plugins-1.4.0"] and "plugins-1.4.0" in st["label"]
    assert s("closed", "completed", ["status:released", "release:ada-py-0.207.0"])["code"] == "released"
    assert s("closed", "completed", [])["code"] == "fixed"
    assert s("closed", "not_planned", ["triage:duplicate"])["code"] == "duplicate"
    assert "Being worked on" in s("open", None, ["status:in-progress"])["tags"]


# ── Routes ─────────────────────────────────────────────────────────────────────────────────────


def test_config_is_off_without_the_switch_or_the_integration(tmp_path, fdb):
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        on = client.get("/api/feedback/config").json()
        assert on["enabled"] is True and on["notes_to_tracker"] is True
        assert "o/r" not in json.dumps(on) and TOKEN not in json.dumps(on)  # no repository, no token for users

        fdb["settings"][fb.ENABLED_SETTING] = "false"
        assert client.get("/api/feedback/config").json()["enabled"] is False
        assert client.post("/api/feedback", json=_feedback()).status_code == 404

        fdb["settings"][fb.ENABLED_SETTING] = "true"
        fdb["cfg"] = None  # no issue target (or its token env var unset)
        assert client.get("/api/feedback/config").json()["enabled"] is False
        assert client.post("/api/feedback", json=_feedback()).status_code == 404
        assert fdb["rows"] == {}
        app.dependency_overrides.clear()


def test_filing_keeps_attachments_home_and_posts_a_clean_issue(tmp_path, fdb):
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        r = client.post(
            "/api/feedback",
            json=_feedback(images=[B64(PNG)], trace=_trace(), video=B64(WEBM), screenshot=B64(PNG)),
        )
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        row = fdb["rows"][rid]
        assert row["user_sub"] == "member-1" and row["user_email"] is None and row["category"] == "bug"
        assert set(row["assets"]) == {"image-1.png", "trace.json", "recording.webm", ir.SCREENSHOT_NAME}
        assert row["env"]["origin"] == routes.ORIGIN
        (issue,) = fdb["forge"].created
        assert issue["labels"] == ["user-report", "source:feedback", "feedback:bug"]
        assert issue["title"].startswith("Bug: Tessellated hull has a hole [")
        body = issue["body"]
        assert f"https://viewer.example.com/admin#reports?id={rid}" in body
        assert "**Feedback category:** bug" in body and "- Images: 1" in body and "- Recorded trace: 4 event(s)" in body
        # A private repository gets the reporter's own words, quoted.
        assert "> The hull plate near frame 12" in body
        for private in (
            TOKEN,
            "member-1",
            "Person",
            "deadbeef",
            "AKEXAMPLE",
            "secret-project-id",
            "hull.step",
            "deck.ifc",
            B64(PNG),
            B64(WEBM),
            "X-Amz",
            "presigned",
        ):
            assert private not in body and private not in issue["title"], private
        app.dependency_overrides.clear()


@pytest.mark.parametrize("private", [True, False])
@pytest.mark.parametrize("category", list(fb.CATEGORIES))
def test_a_recording_of_any_category_is_kept_and_only_counted_in_the_issue(tmp_path, fdb, category, private):
    fdb["forge"] = _FakeForge(private=private)
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        sent = _feedback(category=category, trace=_trace(), video="data:video/webm;base64," + B64(WEBM))
        rid = client.post("/api/feedback", json=sent).json()["id"]
        alone = client.post("/api/feedback", json=_feedback(category=category, trace=_trace())).json()["id"]

        _as(app, _user(sub="admin-1", is_admin=True))
        items = {i["id"]: i for i in client.get("/api/feedback/mine?all=1").json()["items"]}
        assert items[rid]["category"] == category
        assert items[rid]["attachments"] == ["recording.webm", "trace.json"]
        assert items[alone]["attachments"] == ["trace.json"]
        assert set(client.get(f"/api/admin/issue-reports/{rid}").json()["assets"]) == {"recording.webm", "trace.json"}
        for at in (f"/api/feedback/{rid}/assets", f"/api/admin/issue-reports/{rid}/assets"):
            film, trace = client.get(f"{at}/recording.webm"), client.get(f"{at}/trace.json")
            assert film.status_code == trace.status_code == 200
            assert film.content == WEBM and len(trace.json()["events"]) == 4
        _as(app, _user(sub="member-2"))
        assert client.get(f"/api/feedback/{rid}/assets/recording.webm").status_code == 404

        issue, without_film = fdb["forge"].created
        assert issue["labels"][-1] == f"feedback:{category}"
        for told, film in ((issue, "attached"), (without_film, "no")):
            assert "- Recorded trace: 4 event(s)" in told["body"] and f"- Screen recording: {film}" in told["body"]
            for kept in (
                "recording.webm",
                "trace.json",
                "deck.ifc",
                "project:p1",
                "hide 1 object",
                "fetch failed",
                fb.TRACE_FORMAT,
                B64(WEBM),
                TOKEN,
            ):
                assert kept not in told["body"] and kept not in told["title"], kept
        app.dependency_overrides.clear()


@pytest.mark.parametrize("category", list(fb.CATEGORIES))
def test_a_recording_too_large_or_of_a_wrong_kind_is_refused_in_any_category(tmp_path, fdb, monkeypatch, category):
    monkeypatch.setattr(fb, "VIDEO_MAX_BYTES", 1000)
    monkeypatch.setattr(fb, "TRACE_MAX_BYTES", 1000)
    long = json.dumps({"format": fb.TRACE_FORMAT, "events": [], "env": {"x": "y" * 1000}})
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        for bad, field in (
            ({"video": B64(WEBM + b"\x00" * 1000)}, "video"),
            ({"video": B64(PNG)}, "video"),
            ({"trace": long}, "trace"),
            ({"trace": json.dumps({"format": "other", "events": []})}, "trace"),
        ):
            r = client.post("/api/feedback", json=_feedback(category=category, **bad))
            assert r.status_code == 422 and r.json()["missing"] == [field], bad
        assert fdb["rows"] == {}
        app.dependency_overrides.clear()


def test_a_public_repository_gets_no_notes(tmp_path, fdb):
    for private in (False, None):  # public, or the forge could not say
        fdb["forge"] = _FakeForge(private=private)
        routes.clear_cache()
        app = _app(tmp_path)
        with TestClient(app) as client:
            app.state.db_pool = object()
            _as(app, _user())
            assert client.get("/api/feedback/config").json()["notes_to_tracker"] is False
            assert client.post("/api/feedback", json=_feedback()).status_code == 201
            (issue,) = fdb["forge"].created
            assert "frame 12" not in issue["body"] and "A closed surface" not in issue["body"]
            assert "everything the reporter wrote beyond the title" in issue["body"]
            app.dependency_overrides.clear()


def test_refusals_and_the_rate_limit(tmp_path, fdb):
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        r = client.post("/api/feedback", json=_feedback(images=[B64(SVG)]))
        assert r.status_code == 422 and r.json()["missing"] == ["images"]
        r = client.post("/api/feedback", json=_feedback(category="feature", what_happened=""))
        assert r.status_code == 422 and r.json()["missing"] == ["what_happened"]
        assert fdb["rows"] == {}
        for _ in range(fb.RATE_LIMIT):
            assert client.post("/api/feedback", json=_feedback()).status_code == 201
        assert client.post("/api/feedback", json=_feedback()).status_code == 429
        app.dependency_overrides.clear()


def test_attachments_need_the_reporter_or_an_admin(tmp_path, fdb):
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        rid = client.post("/api/feedback", json=_feedback(images=[B64(PNG)])).json()["id"]
        got = client.get(f"/api/feedback/{rid}/assets/image-1.png")
        assert got.status_code == 200 and got.content == PNG and got.headers["content-type"] == "image/png"
        assert got.headers["x-content-type-options"] == "nosniff"
        assert client.get(f"/api/feedback/{rid}/assets/report.json").status_code == 404
        assert client.get(f"/api/feedback/{rid}/assets/..%2Fetc").status_code == 404
        _as(app, _user(sub="member-2"))
        assert client.get(f"/api/feedback/{rid}/assets/image-1.png").status_code == 404
        _as(app, _user(sub="admin-1", is_admin=True))
        assert client.get(f"/api/feedback/{rid}/assets/image-1.png").status_code == 200
        assert client.get(f"/api/admin/issue-reports/{rid}/assets/image-1.png").status_code == 200
        app.dependency_overrides.clear()


def test_the_log_shows_own_items_with_their_status(tmp_path, fdb):
    fp = "0123456789abcdef"
    fdb["failures"] = [
        {
            "id": 1,
            "ts": "2026-01-02T00:00:00+00:00",
            "user_sub": "member-1",
            "key": "models/deck.ifc",
            "target_format": "glb",
            "status": "error",
            "fp": fp,
            "occurrences": 3,
        },
        {
            "id": 2,
            "ts": "2026-01-02T00:00:00+00:00",
            "user_sub": "member-2",
            "key": "x.step",
            "target_format": "glb",
            "status": "error",
            "fp": "fedcba9876543210",
            "occurrences": 1,
        },
    ]
    forge = fdb["forge"]
    forge.by_label["audit"] = [
        IssueRef(
            number=3,
            title="t",
            body=f"**Fingerprint:** `{fp}`",
            html_url="https://forge.example.com/o/r/issues/3",
            labels=["audit", "triage:fix", "status:in-progress"],
            state="open",
        )
    ]
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        mine = client.post("/api/feedback", json=_feedback()).json()["id"]
        forge.issues[7].labels.extend(["triage:fix", "status:fix-in-release", "release:plugins-1.4.0"])
        _as(app, _user(sub="member-2"))
        client.post("/api/feedback", json=_feedback(category="feature", what_happened="Please add a section box"))

        _as(app, _user())
        log = client.get("/api/feedback/mine").json()
        items = {i["id"]: i for i in log["items"]}
        assert set(items) == {mine, f"fp:{fp}"}  # not member-2's
        fbk = items[mine]
        assert fbk["status"]["code"] == "fix_in_release" and fbk["status"]["release"] == ["plugins-1.4.0"]
        # A member of a private repository's instance gets no link to the tracker.
        assert fbk["issue"]["url"] is None and fbk["issue"]["number"] == 7
        crash = items[f"fp:{fp}"]
        assert crash["kind"] == "crash" and crash["status"]["code"] == "in_progress" and crash["occurrences"] == 3
        assert "fp" not in crash
        # ?all=1 is an admin's only.
        assert client.get("/api/feedback/mine?all=1").json()["all"] is False
        assert TOKEN not in json.dumps(log)

        reads = forge.reads
        client.get("/api/feedback/mine")
        assert forge.reads == reads  # cached

        _as(app, _user(sub="admin-1", is_admin=True))
        everyone = client.get("/api/feedback/mine?all=1").json()
        assert everyone["all"] is True and len(everyone["items"]) == 4
        assert any(i["issue"] and i["issue"]["url"] for i in everyone["items"])
        app.dependency_overrides.clear()


def test_admin_switch(tmp_path, fdb):
    fdb["settings"][fb.ENABLED_SETTING] = None
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        assert client.put("/api/admin/feedback/settings", json={"enabled": True}).status_code == 403
        _as(app, _user(sub="admin-1", is_admin=True))
        got = client.get("/api/admin/feedback/settings").json()
        assert got["enabled"] is False and got["offered"] is False
        assert client.put("/api/admin/feedback/settings", json={"enabled": "yes"}).status_code == 400
        got = client.put("/api/admin/feedback/settings", json={"enabled": True}).json()
        assert got["enabled"] is True and got["offered"] is True and got["target"]["ready"] is True
        assert TOKEN not in json.dumps(got)
        assert fdb["settings"][fb.ENABLED_SETTING] == "true"
        app.dependency_overrides.clear()


def test_admin_repost_uses_the_feedback_body(tmp_path, fdb):
    fdb["forge"] = _FakeForge()

    class _Down(_FakeForge):
        async def create_issue(self, **_kw):
            raise RuntimeError(f"POST https://forge.example.com/x?token={TOKEN} -> 500")

    down = _Down()
    fdb["forge"] = down
    app = _app(tmp_path)
    with TestClient(app) as client:
        app.state.db_pool = object()
        _as(app, _user())
        rid = client.post(
            "/api/feedback", json=_feedback(category="docs", what_happened="The export page is unclear")
        ).json()["id"]
        assert fdb["rows"][rid]["post_status"] == "failed" and TOKEN not in fdb["rows"][rid]["post_error"]
        fdb["forge"] = up = _FakeForge()
        _as(app, _user(sub="admin-1", is_admin=True))
        out = client.post(f"/api/admin/issue-reports/{rid}/post").json()
        assert out["status"] == "posted"
        assert up.created[0]["labels"] == ["user-report", "source:feedback", "feedback:docs"]
        app.dependency_overrides.clear()


def test_the_feedback_migration():
    import pathlib

    mig = pathlib.Path(ir.__file__).parent / "migrations"
    sql = (mig / "065_feedback.sql").read_text(encoding="utf-8")
    assert "ADD COLUMN IF NOT EXISTS category" in sql and "issue_reports_user_created" in sql
