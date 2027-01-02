"""User-reported issues (migration 064): the minimum-information gate, the admin-only log, and a
tracker issue that links back to the log and carries nothing private. The forge client is a fake:
nothing is posted anywhere."""

from __future__ import annotations

import base64
import json
import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-issue-reports-"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import audit_issue  # noqa: E402
from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest import issue_report as ir  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.issue_client import IssueRef  # noqa: E402
from ada.comms.rest.routes import issue_reports as routes  # noqa: E402

from .test_worker_access import _settings  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
SEQUENCE = json.dumps({"format": "ada.viewer/animated-sequence@2", "name": "repro", "duration": 4.5, "channels": {}})
SECRET_URL = "https://store.example.com/bucket/model.sin?X-Amz-Credential=AKEXAMPLE&X-Amz-Signature=deadbeef"


def _user(*, sub: str = "member-1", is_admin: bool = False) -> User:
    return User(
        sub=sub,
        email=f"{sub}@example.com",
        display_name=f"Person {sub}",
        groups=frozenset({"admins"} if is_admin else set()),
        is_admin=is_admin,
    )


def _report(**over) -> dict:
    body = {
        "summary": "Hiding a beam hides the whole deck",
        "what_happened": "I hid one beam from the tree and every object on the deck disappeared.",
        "expected": "Only the selected beam is hidden.",
        "steps": "",
        "trail": [{"label": "load deck.ifc", "source": "viewer"}, {"label": "hide 1 object", "source": "viewer"}],
        "console_errors": [{"level": "error", "message": f"fetch failed: {SECRET_URL}"}],
        "env": {
            "adapy_version": "0.195.0",
            "frontend_sha": "abc1234",
            "plugin_api": "1.47.0",
            "plugins": [{"id": "example-plugin", "version": "1.2.3"}],
            "execution_path": {"convert": "pyodide"},
            "user_agent": "Mozilla/5.0 (private machine details)",
        },
        "model": {"scope": "project:secret-project-id", "sources": ["private/deck.ifc"]},
    }
    body.update(over)
    return body


# â”€â”€ The gate â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


def test_gate_names_what_is_missing():
    assert ir.missing_fields("", "", "", "", 0, False) == ["summary", "what_happened", "expected", "steps"]
    # A captured trail or a recorded sequence stands in for written steps; the rest cannot be captured.
    assert ir.missing_fields("A summary", "x" * 20, "y" * 10, "", 3, False) == []
    assert ir.missing_fields("A summary", "x" * 20, "y" * 10, "", 0, True) == []
    assert ir.missing_fields("A summary", "x" * 20, "y" * 10, "open the model", 0, False) == []
    assert ir.missing_fields("A summary", "short", "y" * 10, "", 3, False) == ["what_happened"]


def test_validate_rejects_and_normalises():
    with pytest.raises(ir.ReportRejected) as exc:
        ir.validate_report(_report(trail=[], steps=""))
    assert exc.value.fields == ["steps"]
    with pytest.raises(ir.ReportRejected):
        ir.validate_report(_report(screenshot=base64.b64encode(b"not a png").decode()))
    with pytest.raises(ir.ReportRejected):
        ir.validate_report(_report(sequence=json.dumps({"format": "something-else"})))
    ok = ir.validate_report(
        _report(screenshot="data:image/png;base64," + base64.b64encode(PNG).decode(), sequence=SEQUENCE)
    )
    assert ok.screenshot == PNG
    assert ok.sequence_meta == {"format": "ada.viewer/animated-sequence@2", "name": "repro", "duration": 4.5}
    # Console messages are redacted on the way in.
    assert "deadbeef" not in ok.console_errors[0]["message"]
    assert "store.example.com/bucket/model.sin?<redacted>" in ok.console_errors[0]["message"]


def test_redact():
    text = f"GET {SECRET_URL} failed; Authorization: Bearer abcdefghijklmnop; token=xyz123"
    out = ir.redact(text)
    for secret in ("AKEXAMPLE", "deadbeef", "abcdefghijklmnop", "xyz123"):
        assert secret not in out
    assert "https://store.example.com/bucket/model.sin" in out


@pytest.mark.parametrize(
    "text, out",
    [
        ("token=Bearer s3cr3tVALUE0123 failed", "token=<redacted> failed"),
        ("api_key=Basic Qz7Xw9Kv3J== failed", "api_key=<redacted> failed"),
        ('token=Digest username="Qz7X", response="w9Kv"\nnext', "token=<redacted>\nnext"),
        ("password=my long pass\nnext", "password=<redacted>\nnext"),
        ("password=<redacted> long pass", "password=<redacted>"),
        ("password=x&page=2 failed", "password=<redacted>&page=2 failed"),
        ("token=x&page=2 failed", "token=<redacted>&page=2 failed"),
        ("token=Bearer\nnext", "token=<redacted>\nnext"),
        ("password field is empty", "password field is empty"),
        ("x-amz-security-token=abc end", "x-amz-security-token=<redacted> end"),
    ],
)
def test_redact_takes_a_value_whole(text, out):
    assert ir.redact(text) == out == ir.redact(ir.redact(text))


def test_audit_issue_body_is_redacted_and_links_back():
    body = audit_issue.issue_body(
        fp="0123456789abcdef",
        source_ext=".sin",
        target_format="glb",
        sanitized_source="corpus:x/file-1",
        error_msg=f"NetworkError: Failed to load '{SECRET_URL}'",
        traceback=f'File "x.py", line 1\nJsException: {SECRET_URL}',
        run_id="run-1",
        run_started_at=None,
        admin_link="https://viewer.example.com/admin#issues",
    )
    assert "deadbeef" not in body and "AKEXAMPLE" not in body
    assert "https://viewer.example.com/admin#issues" in body


# â”€â”€ The tracker issue â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


@pytest.mark.parametrize(
    "gpu, is_quoted",
    [
        ("intel gen-11", True),
        ("ANGLE (Vendor, Card 1 (0x00001234) Direct3D11 vs_5_0 ps_5_0, D3D11)", True),
        ("card `x`", False),
        ("card\n# heading", False),
        ("x" * 121, False),
        (None, False),
    ],
)
def test_issue_body_names_the_renderer_and_the_graphics_card(gpu, is_quoted):
    report = _report()
    report["env"] = {**report["env"], "renderer": "webgpu", "gpu": gpu}
    facts = ir.ReportFacts.of(ir.validate_report(report))
    body = ir.report_issue_body(report_id="1", created_at=None, facts=facts, link=None)
    assert "- Renderer: `webgpu`" in body
    assert ("Graphics card" in body) == is_quoted
    assert not is_quoted or f"- Graphics card: `{gpu}`" in body


def test_issue_body_links_back_and_carries_nothing_private():
    report = ir.validate_report(_report(screenshot=base64.b64encode(PNG).decode(), sequence=SEQUENCE))
    rid = "11111111-2222-3333-4444-555555555555"
    link = ir.report_link("https://viewer.example.com/", rid)
    assert link == f"https://viewer.example.com/admin#reports?id={rid}"
    body = ir.report_issue_body(
        report_id=rid, created_at="2026-01-01T00:00:00+00:00", facts=ir.ReportFacts.of(report), link=link
    )
    assert link in body
    assert "`0.195.0`" in body and "`example-plugin@1.2.3`" in body and "`convert=pyodide`" in body
    assert "Action trail: 2 step(s)" in body and "Screenshot: attached" in body
    for private in (
        "member-1",
        "Person",
        "example.com/bucket",
        "deck.ifc",
        "secret-project-id",
        "every object on the deck",
        "Only the selected beam",
        "private machine details",
        base64.b64encode(PNG).decode(),
    ):
        assert private not in body, private
    # Without a public URL there is no link, only the id.
    assert ir.report_link("", rid) is None
    assert ir.report_link("not-a-url", rid) is None
    no_link = ir.report_issue_body(report_id=rid, created_at=None, facts=ir.ReportFacts.of(report), link=None)
    assert rid in no_link and "http" not in no_link


# â”€â”€ Routes â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


class _FakeForge:
    def __init__(self):
        self.created: list[dict] = []

    async def create_issue(self, *, title, body, labels):
        self.created.append({"title": title, "body": body, "labels": list(labels)})
        return IssueRef(
            number=7,
            title=title,
            body=body,
            html_url="https://forge.example.com/o/r/issues/7",
            labels=list(labels),
            state="open",
        )


@pytest.fixture
def report_db(monkeypatch):
    state: dict = {"rows": {}, "settings": {ir.PUBLIC_URL_SETTING: "https://viewer.example.com"}, "corpora": set()}

    async def _insert(pool, *, report_id, **kw):
        row = {
            "id": report_id,
            "created_at": "2026-01-01T00:00:00+00:00",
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

    async def _list(pool, *, limit=100, offset=0):
        return [
            {"id": r["id"], "summary": r["summary"], "post_status": r["post_status"]} for r in state["rows"].values()
        ]

    async def _set_post(pool, report_id, *, status, error=None, issue_number=None, issue_url=None):
        state["rows"][report_id].update(
            post_status=status, post_error=error, issue_number=issue_number, issue_url=issue_url
        )

    async def _get_setting(pool, key):
        return state["settings"].get(key)

    async def _get_corpus(pool, slug):
        return {"slug": slug} if slug in state["corpora"] else None

    async def _create_corpus(pool, *, slug, **kw):
        state["corpora"].add(slug)

    async def _noop(*_a, **_k):
        return None

    async def _empty(*_a, **_k):
        return []

    for name, fn in {
        "insert_issue_report": _insert,
        "get_issue_report": _get,
        "list_issue_reports": _list,
        "set_issue_report_post": _set_post,
        "get_setting": _get_setting,
        "get_corpus_by_slug": _get_corpus,
        "create_corpus": _create_corpus,
        "upsert_user": _noop,
        "list_user_projects": _empty,
        "list_corpora": _empty,
    }.items():
        monkeypatch.setattr(db_module, name, fn)
    forge = _FakeForge()

    async def _post(pool, row, client=None):
        return await _real_post(pool, row, client=forge)

    _real_post = routes.post_report_issue
    monkeypatch.setattr(routes, "post_report_issue", _post)
    state["forge"] = forge
    return state


def test_report_routes(tmp_path, report_db):
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        app.state.db_pool = object()
        app.dependency_overrides[auth_module.current_user] = lambda: _user()

        # The gate: a 422 naming what is missing, and nothing stored.
        r = client.post("/api/issue-reports", json=_report(summary="", trail=[]))
        assert r.status_code == 422
        assert r.json()["missing"] == ["summary", "steps"]
        assert report_db["rows"] == {}

        r = client.post(
            "/api/issue-reports",
            json=_report(screenshot=base64.b64encode(PNG).decode(), sequence=SEQUENCE),
        )
        assert r.status_code == 201, r.text
        rid = r.json()["id"]
        assert set(r.json()) == {"id", "created_at"}  # the reporter learns the id, not the tracker's
        row = report_db["rows"][rid]
        assert row["user_sub"] == "member-1"
        assert set(row["assets"]) == {ir.SCREENSHOT_NAME, ir.SEQUENCE_NAME}
        assert row["assets"][ir.SEQUENCE_NAME]["name"] == "repro"
        # Posted in the background, through the fake forge: link back, nothing private.
        assert row["post_status"] == "posted" and row["issue_number"] == 7
        (issue,) = report_db["forge"].created
        assert issue["labels"] == [ir.REPORT_LABEL]
        assert f"https://viewer.example.com/admin#reports?id={rid}" in issue["body"]
        for private in ("member-1", "Person member-1", "deck.ifc", "secret-project-id"):
            assert private not in issue["body"] and private not in issue["title"]

        # A member may not read the log.
        assert client.get("/api/admin/issue-reports").status_code == 403
        assert client.get(f"/api/admin/issue-reports/{rid}").status_code == 403
        assert client.get(f"/api/admin/issue-reports/{rid}/assets/{ir.SCREENSHOT_NAME}").status_code == 403
        assert client.post(f"/api/admin/issue-reports/{rid}/post").status_code == 403

        # An admin may.
        app.dependency_overrides[auth_module.current_user] = lambda: _user(sub="admin-1", is_admin=True)
        listed = client.get("/api/admin/issue-reports").json()
        assert [r["id"] for r in listed["reports"]] == [rid]
        assert listed["public_url_configured"] is True
        full = client.get(f"/api/admin/issue-reports/{rid}").json()
        assert full["trail"][1]["label"] == "hide 1 object"
        shot = client.get(f"/api/admin/issue-reports/{rid}/assets/{ir.SCREENSHOT_NAME}")
        assert shot.status_code == 200 and shot.content == PNG
        seq = client.get(f"/api/admin/issue-reports/{rid}/assets/{ir.SEQUENCE_NAME}")
        assert seq.status_code == 200 and json.loads(seq.content)["name"] == "repro"
        record = client.get(f"/api/admin/issue-reports/{rid}/assets/{ir.RECORD_NAME}")
        assert record.status_code == 200 and json.loads(record.content)["id"] == rid
        assert client.get(f"/api/admin/issue-reports/{rid}/assets/other.bin").status_code == 404
        assert client.get("/api/admin/issue-reports/not-a-uuid").status_code == 400
        # Already posted: no second issue.
        assert client.post(f"/api/admin/issue-reports/{rid}/post").status_code == 409
        app.dependency_overrides.clear()


def test_posting_without_a_tracker_is_skipped(monkeypatch):
    rows: dict = {}

    async def _set_post(pool, report_id, **kw):
        rows[report_id] = kw

    async def _no_cfg(pool):
        return None

    monkeypatch.setattr(db_module, "set_issue_report_post", _set_post)
    from ada.comms.rest.routes import admin_audit_perf

    monkeypatch.setattr(admin_audit_perf, "load_issue_target_config", _no_cfg)
    import asyncio

    out = asyncio.run(routes.post_report_issue(object(), {"id": "r1", "summary": "s", "env": {}}))
    assert out == {"status": "skipped"}
    assert rows["r1"]["status"] == "skipped"


def test_the_issue_reports_migration():
    import pathlib

    mig = pathlib.Path(ir.__file__).parent / "migrations"
    assert [p.name for p in mig.glob("064_*.sql")] == ["064_issue_reports.sql"]
    sql = (mig / "064_issue_reports.sql").read_text(encoding="utf-8")
    assert "CREATE TABLE IF NOT EXISTS issue_reports" in sql
    for column in ("trail", "console_errors", "env", "model", "assets", "post_status", "issue_url"):
        assert column in sql


def test_redact_url_queries_without_a_regex():
    out = ir.redact("see https://a.example/x?sig=1 and (http://b.example/y?z=2) and http://c.example/#q?no")
    assert out == "see https://a.example/x?<redacted> and (http://b.example/y?<redacted>) and http://c.example/#q?no"
    # Not a URL: a bare scheme, a query on nothing.
    assert ir.redact("https://?x=1 http:// end") == "https://?x=1 http:// end"


def test_redact_is_linear_on_hostile_input():
    """Many ``http://`` repeats (the shape a backtracking URL pattern is quadratic on) and an
    over-long text both return at once; the text is capped."""
    import time

    for hostile in ("http://" * 30_000, "x" + "http://a?" * 30_000, "https://" + "a" * 500_000):
        t0 = time.perf_counter()
        out = ir.redact(hostile)
        assert time.perf_counter() - t0 < 1.0
        assert len(out) <= ir.REDACT_MAX_CHARS + 64


def test_a_refused_report_answers_field_names_not_the_exception_text(tmp_path, report_db):
    """The 422 names fields (from the fixed list) and an error id; the exception's own text (here a
    base64 decoder's message) stays in the server log."""
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        app.state.db_pool = object()
        app.dependency_overrides[auth_module.current_user] = lambda: _user()
        r = client.post("/api/issue-reports", json=_report(screenshot="!!not base64!!"))
        assert r.status_code == 422
        data = r.json()
        assert data["missing"] == ["screenshot"]
        assert data["error_id"] and data["error_id"] in data["detail"]
        assert "base64" not in data["detail"] and "Error" not in data["detail"]
        app.dependency_overrides.clear()


def test_a_failed_post_answers_an_error_id_not_the_exception(monkeypatch):
    rows: dict = {}

    async def _set_post(pool, report_id, **kw):
        rows[report_id] = kw

    class _Broken:
        async def create_issue(self, **_kw):
            raise RuntimeError("POST https://forge.example.com/x?token=s3cret → 500\nTraceback (most recent call last)")

    monkeypatch.setattr(db_module, "set_issue_report_post", _set_post)
    monkeypatch.setattr(routes, "public_url", lambda pool: _none())
    import asyncio

    out = asyncio.run(routes.post_report_issue(object(), {"id": "r1", "summary": "s", "env": {}}, client=_Broken()))
    assert out["status"] == "failed"
    assert out["error_id"] in out["error"]
    assert "Traceback" not in out["error"] and "forge.example.com" not in out["error"]
    # The row keeps the redacted reason for the admin panel.
    assert "s3cret" not in rows["r1"]["error"] and out["error_id"] in rows["r1"]["error"]


async def _none():
    return None
