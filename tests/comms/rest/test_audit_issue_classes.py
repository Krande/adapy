"""The issue bot's failure classes, fingerprint version 2, occurrence counting, not-planned
closures and root-cause text. Every message here is synthetic; the forge is a fake."""

from __future__ import annotations

import asyncio
import itertools
import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-issue-classes-"))

from fastapi.testclient import TestClient  # noqa: E402

from ada.comms.rest import audit_issue as ai  # noqa: E402
from ada.comms.rest import auth as auth_module  # noqa: E402
from ada.comms.rest import db as db_module  # noqa: E402
from ada.comms.rest.app import create_app  # noqa: E402
from ada.comms.rest.auth import User  # noqa: E402
from ada.comms.rest.routes import admin_audit_perf  # noqa: E402

from .test_worker_access import _settings  # noqa: E402

BOOT = "the daemon exited with code 75 while booting {p}/USR: could not open the project's comms database"
LOCKED = "project_locked: {p}: the project is locked by another session on every copy"
BLOCKED = "blocked_access: {p}: communications DB unreadable on all copies: //host-a/share"
RETRY = " (1 of them failed within the last 6 h and were not booted again)"


def _job(error, *, key="", target="plugin_job", tb=None, jid=1, **extra):
    return {
        "id": jid,
        "key": key,
        "target_format": target,
        "scope_kind": "shared",
        "scope_id": None,
        "error": error,
        "traceback": tb,
        **extra,
    }


# ── Classes ──────────────────────────────────────────────────────────────────────────────────────


def test_classes_come_from_tokens_then_types_then_messages():
    assert ai.classify_failure(_job(LOCKED.format(p="QQA"))) == (ai.ENVIRONMENT, "token:project_locked")
    assert ai.classify_failure(_job(BLOCKED.format(p="QQA"))) == (ai.ENVIRONMENT, "token:blocked_access")
    tb = 'Traceback (most recent call last):\n  File "x.py", line 1\nworker.session.DaemonBadCredentials: refused'
    assert ai.classify_failure(_job("refused", tb=tb)) == (ai.ENVIRONMENT, "type:DaemonBadCredentials")
    tb = "Traceback\nada.comms.rest.converters.registry.UnsupportedFormat: SIN x.SIN has no RV* result fields"
    assert ai.classify_failure(_job("SIN x.SIN has no RV* result fields", tb=tb)) == (
        ai.INPUT,
        "type:UnsupportedFormat",
    )
    assert ai.classify_failure(_job("UnsupportedFormat: no reader for .xyz")) == (ai.INPUT, "type:UnsupportedFormat")
    # Fallback patterns, for a worker that names neither.
    assert (
        ai.classify_failure(_job("could not open project QQB as user USR: Project currently locked"))[0]
        == ai.ENVIRONMENT
    )
    assert ai.classify_failure(_job("could not open project QQB: Invalid Username or Password"))[0] == ai.ENVIRONMENT
    assert ai.classify_failure(_job("QQB: nobody is signed in on this machine"))[0] == ai.ENVIRONMENT
    assert ai.classify_failure(_job("QQB was not found under the project roots (//h/s)"))[0] == ai.ENVIRONMENT
    assert ai.classify_failure(_job("no mesh records found -- the file may be truncated"))[0] == ai.INPUT
    # A defect stays a defect.
    assert ai.classify_failure(_job("ValueError: bad geometry", tb="Traceback\nValueError: bad geometry")) == (
        ai.DEFECT,
        "",
    )
    assert ai.classify_failure(_job(BOOT.format(p="QQA")))[0] == ai.DEFECT


# ── Fingerprint version 2 ────────────────────────────────────────────────────────────────────────


def test_one_root_cause_is_one_fingerprint_whatever_the_project():
    a = _job(BOOT.format(p="QQA"))
    b = _job(BOOT.format(p="QQB"))
    c = _job(BOOT.format(p="QQC") + RETRY)
    d = _job("the daemon on pipe daemon-w2 did not answer", jid=2)
    e = _job("the daemon on pipe daemon-w5 did not answer", jid=3)
    assert ai.fingerprint_job(a) == ai.fingerprint_job(b) == ai.fingerprint_job(c)
    assert ai.fingerprint_job(d) == ai.fingerprint_job(e)
    # Version 1 told them apart -- the issues it opened are found again through it.
    assert ai.fingerprint_job_v1(a) != ai.fingerprint_job_v1(b)
    # A different root cause is still a different fingerprint.
    assert ai.fingerprint_job(a) != ai.fingerprint_job(_job("ValueError: bad geometry"))
    assert ai.failure_subjects(a) == ["QQA"]
    assert ai.failure_subjects(_job("QQD: comms DB unreadable")) == ["QQD"]
    assert ai.failure_subjects(_job("ValueError: bad geometry")) == []


# ── Sync ─────────────────────────────────────────────────────────────────────────────────────────


class _Issue:
    def __init__(self, number, labels, *, body=None, state="open", state_reason=None, title="t"):
        self.number = number
        self.labels = list(labels)
        self.body = body
        self.state = state
        self.state_reason = state_reason
        self.title = title
        self.html_url = f"https://forge.example.com/o/r/issues/{number}"


class _Forge:
    def __init__(self, issues=()):
        self.issues = {i.number: i for i in issues}
        self.created: list[dict] = []
        self.comments: list[tuple[int, str]] = []
        self.bodies: list[tuple[int, str]] = []
        self.states: list[tuple[int, str]] = []
        self.added: list[tuple[int, list[str]]] = []

    async def list_issues_by_label(self, label, *, state="open"):
        return [i for i in self.issues.values() if label in i.labels and state in ("all", i.state)]

    async def get_issue(self, number):
        return self.issues[number]

    async def create_issue(self, *, title, body, labels):
        n = 100 + len(self.created)
        self.created.append({"title": title, "body": body, "labels": list(labels)})
        self.issues[n] = _Issue(n, labels, body=body, title=title)
        return self.issues[n]

    async def comment_issue(self, number, *, body):
        self.comments.append((number, body))

    async def update_issue_body(self, number, *, body):
        self.bodies.append((number, body))
        self.issues[number].body = body

    async def set_issue_state(self, number, *, state):
        self.states.append((number, state))
        self.issues[number].state = state

    async def add_labels(self, number, *, labels):
        self.added.append((number, list(labels)))
        self.issues[number].labels.extend(labels)


#: Every sync is one of its own: the same id again would be the same sync, repeated.
_RUNS = itertools.count(1)


def _sync(forge, jobs, **kw):
    return asyncio.run(
        ai.sync_run_issues(
            forge,
            run={"id": f"run-{next(_RUNS)}", "started_at": "2026-01-02T03:04:05Z"},
            failed_jobs=jobs,
            claims=ai.LocalIssueClaims(),
            **kw,
        )
    )


def test_environment_and_input_failures_are_held_back_never_posted():
    forge = _Forge()
    summary = _sync(
        forge,
        [
            _job(LOCKED.format(p="QQA")),
            _job(BLOCKED.format(p="QQB")),
            _job("UnsupportedFormat: no reader", key="a.xyz", target="glb"),
        ],
    )
    assert forge.created == [] and forge.comments == [] and forge.bodies == []
    assert summary["held_back"] == {"environment": 2, "input": 1}
    assert summary["opened"] == 0


def test_one_issue_for_one_root_cause_with_its_projects_counted():
    forge = _Forge()
    s = _sync(forge, [_job(BOOT.format(p="QQA"), jid=1), _job(BOOT.format(p="QQB") + RETRY, jid=2)])
    assert s["opened"] == 1 and len(forge.created) == 1
    body = forge.created[0]["body"]
    assert "`QQA` × 1" in body and "`QQB` × 1" in body
    # Recurrences are counted in the body, once per project, not commented.
    _sync(forge, [_job(BOOT.format(p="QQA"), jid=3), _job(BOOT.format(p="QQC"), jid=4)])
    occ = ai.occurrences(forge.issues[100].body)
    assert occ["QQA"][0] == 2 and occ["QQB"][0] == 1 and occ["QQC"][0] == 1
    assert forge.comments == [] and len(forge.created) == 1


def test_an_issue_closed_as_not_planned_is_not_reopened():
    fp = ai.fingerprint_job(_job(BOOT.format(p="QQA")))
    closed = _Issue(7, ["audit", ai.fp_label(fp)], state="closed", state_reason="not_planned")
    forge = _Forge([closed])
    s = _sync(forge, [_job(BOOT.format(p="QQA"))])
    assert s["suppressed"] == 1
    assert forge.states == [] and forge.comments == [] and forge.created == []


def test_an_issue_closed_as_completed_is_reopened():
    fp = ai.fingerprint_job(_job(BOOT.format(p="QQA")))
    forge = _Forge([_Issue(8, ["audit", ai.fp_label(fp)], state="closed", state_reason="completed")])
    s = _sync(forge, [_job(BOOT.format(p="QQA"))])
    assert s["reopened"] == 1 and forge.states == [(8, "open")]
    assert "Reopened" in forge.comments[0][1]


def test_an_open_issue_under_the_version_1_fingerprint_is_adopted():
    job = _job(BOOT.format(p="QQA"))
    old = _Issue(5, ["audit", ai.fp_label(ai.fingerprint_job_v1(job))], body="old body")
    forge = _Forge([old])
    s = _sync(forge, [job])
    assert s["commented"] == 1 and forge.created == []
    assert forge.added == []
    body = forge.issues[5].body
    assert body.startswith(f"**Fingerprint:** `{ai.fingerprint_job(job)}`\nold body") and "`QQA` × 1" in body


def test_a_version_1_issue_known_by_its_body_is_recorded_under_version_2_there():
    """Without a database and without labels, the body is the only place that remembers it."""
    job = _job(BOOT.format(p="QQA"))
    new, old = ai.fingerprint_job(job), ai.fingerprint_job_v1(job)
    forge = _Forge([_Issue(5, ["audit"], body=f"**Fingerprint:** `{old}`\nrest")])
    _sync(forge, [job])
    assert ai.issue_fps(forge.issues[5]) == [new, old]
    # Closed since, and the claims are gone: found again under the new fingerprint.
    forge.issues[5].state = "closed"
    s = _sync(forge, [job])
    assert s["reopened"] == 1 and forge.created == [] and forge.added == []


def test_a_message_without_its_reason_gets_the_log_tail_and_a_log_link():
    log = "\n".join(f"line {i}" for i in range(40)) + "\nreason: the license server refused, token=abc123secret\n"
    job = _job(
        "the daemon could not start -- the environment is not usable on this machine:",
        jid=42,
        log_key="logs/42.txt",
        log_text=log,
    )
    assert ai.reason_missing(job["error"])
    assert ai.reason_missing("exited with code 0 while booting. Its console carries the reason.")
    assert not ai.reason_missing("ValueError: bad geometry")
    forge = _Forge()
    _sync(forge, [job], public_url="https://viewer.example.com")
    body = forge.created[0]["body"]
    assert "Root cause" in body and "the license server refused" in body
    assert "abc123secret" not in body  # redacted
    assert "line 0\n" not in body  # only the tail
    assert "https://viewer.example.com/api/admin/audit/42/log" in body
    # Without a log the issue is still opened, with the message alone.
    forge2 = _Forge()
    _sync(forge2, [_job(job["error"], jid=43)])
    assert "Root cause" not in forge2.created[0]["body"]


def test_held_back_groups_for_the_admin_list():
    rows = [
        {**_job(LOCKED.format(p="QQA"), jid=1), "ts": "2026-01-02T00:00:00"},
        {**_job(LOCKED.format(p="QQB"), jid=2), "ts": "2026-01-01T00:00:00"},
        {**_job("UnsupportedFormat: no reader", key="a.xyz", target="glb", jid=3), "ts": "2026-01-01T00:00:00"},
        {**_job("ValueError: bad geometry", jid=4), "ts": "2026-01-01T00:00:00"},
    ]
    groups = ai.held_back_groups(rows)
    assert [(g["class"], g["count"]) for g in groups] == [("environment", 2), ("input", 1)]
    assert groups[0]["subjects"] == ["QQA", "QQB"] and groups[0]["why"] == "token:project_locked"


# ── Routes ───────────────────────────────────────────────────────────────────────────────────────


def _admin() -> User:
    return User(sub="admin-1", email="a@example.com", display_name="A", groups=frozenset({"admins"}), is_admin=True)


def test_admin_issue_list_shows_what_is_held_back(tmp_path, monkeypatch):
    async def _recent(pool, *, days=30, limit=2000):
        return [{**_job(LOCKED.format(p="QQA")), "ts": "2026-01-02T00:00:00"}]

    async def _no_cfg(pool):
        return None

    async def _empty(*_a, **_k):
        return []

    async def _noop(*_a, **_k):
        return None

    monkeypatch.setattr(db_module, "list_recent_failures", _recent)
    monkeypatch.setattr(db_module, "upsert_user", _noop)
    monkeypatch.setattr(db_module, "list_user_projects", _empty)
    monkeypatch.setattr(db_module, "list_corpora", _empty)
    monkeypatch.setattr(admin_audit_perf, "load_issue_target_config", _no_cfg)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        app.state.db_pool = object()
        app.dependency_overrides[auth_module.current_user] = _admin
        r = client.get("/api/admin/audit/issues")
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["configured"] is False
        assert body["held"][0]["class"] == "environment" and body["held"][0]["subjects"] == ["QQA"]
        app.dependency_overrides.clear()


def test_a_held_back_user_conversion_is_marked_not_posted(monkeypatch):
    marks: list[dict] = []

    async def _mark(pool, audit_id, *, status, error):
        marks.append({"id": audit_id, "status": status, "error": error})

    async def _cfg(pool):
        raise AssertionError("an environment failure must not reach the forge")

    monkeypatch.setattr(db_module, "mark_audit_log_issue_bot", _mark)
    monkeypatch.setattr(admin_audit_perf, "load_issue_target_config", _cfg)
    asyncio.run(admin_audit_perf.run_issue_bot_for_conversion(object(), _job(LOCKED.format(p="QQA"), jid=9)))
    assert marks == [{"id": 9, "status": "skipped", "error": "held back: environment (token:project_locked)"}]
