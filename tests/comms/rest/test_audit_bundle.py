"""Debug bundles for audit issues (``audit_bundle``, the ``issue_bundle`` worker job, the forge
uploads and the sync hook)."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile
from urllib.parse import urlsplit

import pytest

from ada.comms.rest import audit_bundle, audit_issue, issue_client
from ada.comms.rest.audit_issue import LocalIssueClaims, sync_run_issues
from ada.comms.rest.issue_client import IssueClientError


@pytest.fixture(autouse=True)
def _fresh_local_claims(monkeypatch):
    monkeypatch.setattr(audit_issue, "_LOCAL_CLAIMS", LocalIssueClaims())


# ── fakes ────────────────────────────────────────────────────────────────────────────────────────


class _Storage:
    """``{(scope prefix, key): bytes}``; ``head`` reports the size."""

    def __init__(self, blobs: dict[tuple[str, str], bytes]):
        self.blobs = blobs

    async def head(self, scope, key):
        data = self.blobs.get((scope.prefix(), key))
        return None if data is None else {"size": len(data)}

    async def get_bytes(self, scope, key):
        try:
            return self.blobs[(scope.prefix(), key)]
        except KeyError:
            raise FileNotFoundError(key) from None


def _row(i, *, key="models/a.step", failure_key=None, log_key=None, error="ValueError: bad geometry", tb=None):
    return {
        "id": i,
        "ts": f"2026-12-0{i}T10:00:00+00:00",
        "scope_kind": "project",
        "scope_id": "p1",
        "action": "convert",
        "key": key,
        "target_format": "glb",
        "status": "failed",
        "error": error,
        "traceback": tb or f'Traceback (most recent call last):\n  File "x.py", line {i}\nValueError: bad geometry',
        "log_key": log_key,
        "failure_key": failure_key,
        "worker_image_tag": "worker:1.2.3",
        "convert_meta": {"tessellator": "adacpp:libtess2", "options": {"ADA_X": "1"}},
    }


def _unzip(data: bytes) -> dict[str, bytes]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _project_prefix():
    from ada.comms.rest.scope import Scope

    return Scope(kind="project", id="p1").prefix()


def _failure_prefix():
    from ada.comms.rest.failure_capture import failure_scope

    return failure_scope().prefix()


# ── the zip ──────────────────────────────────────────────────────────────────────────────────────


def test_bundle_holds_the_input_traces_logs_steps_and_manifest():
    storage = _Storage(
        {
            (_failure_prefix(), "abc.step"): b"ISO-10303-21; exact failing bytes",
            (_project_prefix(), "models/a.step"): b"a newer upload of the same file",
            (_project_prefix(), "_logs/1.log"): b"line\nsignature https://s3/x?X-Amz-Signature=secret\n",
        }
    )
    rows = [_row(1, failure_key="abc.step", log_key="_logs/1.log"), _row(2)]
    ctx = {"source_ext": ".step", "target_format": "glb", "jobs": rows}

    async def steps_for(job):
        return {
            "before": [{"id": 0, "ts": "t0", "action": "upload", "status": "done", "error": None}],
            "history": [{"id": -1, "ts": "t-1", "status": "ok", "worker_image_tag": "worker:1.2.2"}],
        }

    data, info = asyncio.run(
        audit_bundle.build_bundle(
            storage, fp="f" * 16, ctx=ctx, run={"id": "run-1"}, max_source_bytes=10_000, steps_for=steps_for
        )
    )
    files = _unzip(data)
    # The failure-corpus copy wins over the (possibly replaced) original.
    assert files["source/a.step"] == b"ISO-10303-21; exact failing bytes"
    assert {"traces/01-audit-1.txt", "traces/02-audit-2.txt", "logs/audit-1.log", "steps/audit-1.json"} <= set(files)
    assert b"adacpp:libtess2" in files["traces/01-audit-1.txt"]
    # Logs are redacted like the issue body.
    assert b"secret" not in files["logs/audit-1.log"]
    manifest = json.loads(files["manifest.json"])
    assert [r["id"] for r in manifest["rows"]] == [1, 2]
    assert manifest["rows"][0]["convert_meta"]["options"] == {"ADA_X": "1"}
    readme = files["README.md"].decode()
    assert "What led up to the failure" in readme and "upload" in readme
    assert "last passed" in readme and "worker:1.2.2" in readme
    assert info["traces"] == 2 and info["logs"] == 1 and info["steps"] == 1 and info["source"] == "a.step"


def test_an_input_over_the_cap_is_left_out_with_the_reason():
    storage = _Storage({(_project_prefix(), "models/a.step"): b"x" * 5000})
    ctx = {"source_ext": ".step", "target_format": "glb", "jobs": [_row(1)]}
    data, info = asyncio.run(
        audit_bundle.build_bundle(storage, fp="f" * 16, ctx=ctx, run={"id": "r"}, max_source_bytes=100)
    )
    files = _unzip(data)
    assert not any(n.startswith("source/") for n in files)
    assert info["source"] is None
    assert "cap" in files["README.md"].decode()


def test_a_gone_input_is_noted_not_fatal():
    ctx = {"source_ext": ".step", "target_format": "glb", "jobs": [_row(1)]}
    data, info = asyncio.run(
        audit_bundle.build_bundle(_Storage({}), fp="f" * 16, ctx=ctx, run={"id": "r"}, max_source_bytes=100)
    )
    assert info["source"] is None
    assert "gone" in _unzip(data)["README.md"].decode()


# ── names and links ──────────────────────────────────────────────────────────────────────────────


def test_bundle_names_never_collide():
    names = {audit_bundle.bundle_name("f" * 16, "run-1", issue=7) for _ in range(50)}
    assert len(names) == 50
    name = next(iter(names))
    assert name.startswith("audit-" + "f" * 16 + "-issue7-run-1-") and name.endswith(".zip")


def test_upload_retries_a_taken_name():
    class Client:
        def __init__(self):
            self.names = []

        async def upload_bundle(self, number, *, name, data):
            self.names.append(name)
            if len(self.names) == 1:
                raise IssueClientError("taken", status=422, body='{"errors":[{"code":"already_exists"}]}')
            return f"https://dl/{name}"

    c = Client()
    name, url = asyncio.run(audit_bundle.upload_unique(c, 3, fp="f" * 16, run_id="r", data=b"z"))
    assert len(c.names) == 2 and c.names[0] != c.names[1]
    assert url == f"https://dl/{name}"


def test_other_upload_errors_are_not_retried():
    class Client:
        calls = 0

        async def upload_bundle(self, number, *, name, data):
            Client.calls += 1
            raise IssueClientError("forbidden", status=403)

    with pytest.raises(IssueClientError):
        asyncio.run(audit_bundle.upload_unique(Client(), 3, fp="f" * 16, run_id="r", data=b"z"))
    assert Client.calls == 1


def test_issue_body_lists_every_bundle_above_the_footer():
    body = "**Fingerprint:** `x`\n\n---\n_Auto-opened by the bot._"
    once = audit_bundle.with_bundle_link(body, "a.zip", "https://dl/a.zip", "t1")
    twice = audit_bundle.with_bundle_link(once, "b.zip", "https://dl/b.zip", "t2")
    assert audit_bundle.bundle_links(twice) == [("a.zip", "https://dl/a.zip"), ("b.zip", "https://dl/b.zip")]
    assert twice.index("Debug bundles") < twice.index("---")
    # The same bundle twice is listed once.
    assert audit_bundle.bundle_links(audit_bundle.with_bundle_link(twice, "b.zip", "https://dl/b.zip")) == (
        audit_bundle.bundle_links(twice)
    )


def test_bundle_list_survives_an_occurrence_update():
    body = audit_issue.issue_body(
        fp="f" * 16,
        source_ext=".step",
        target_format="glb",
        sanitized_source="project:p1/a.step",
        error_msg="ValueError: bad",
        traceback=None,
        run_id="r",
        run_started_at="t",
    )
    body = audit_bundle.with_bundle_link(body, "a.zip", "https://dl/a.zip")
    body = audit_issue.with_occurrence(body, "P-1", "t2")
    assert audit_bundle.bundle_links(body) == [("a.zip", "https://dl/a.zip")]


# ── the sync hook ────────────────────────────────────────────────────────────────────────────────


class _Forge:
    def __init__(self, open_issue: dict | None = None):
        self.open_issue = open_issue
        self.created = []
        self.updated = []
        self.commented = []

    async def list_issues_by_label(self, label, *, state="open"):
        if self.open_issue and state in ("open", "all") and label in self.open_issue["labels"]:
            return [issue_client.IssueRef(**self.open_issue)]
        return []

    async def get_issue(self, number):
        if self.open_issue and number == self.open_issue["number"]:
            return issue_client.IssueRef(**self.open_issue)
        raise IssueClientError("404", status=404)

    async def create_issue(self, *, title, body, labels):
        self.created.append(title)
        return issue_client.IssueRef(
            number=11, title=title, body=body, html_url=None, labels=list(labels), state="open"
        )

    async def comment_issue(self, number, *, body):
        self.commented.append((number, body))

    async def update_issue_body(self, number, *, body):
        self.updated.append((number, body))

    async def set_issue_state(self, number, *, state):
        pass

    async def add_labels(self, number, *, labels):
        pass


def _calls():
    seen = []

    async def attach(client, number, fp, ctx, run):
        seen.append((number, fp, [j["id"] for j in ctx["jobs"]]))

    return seen, attach


def test_a_new_issue_gets_a_bundle_of_all_its_failing_rows():
    seen, attach = _calls()
    jobs = [_row(1), _row(2, key="models/b.step")]
    summary = asyncio.run(sync_run_issues(_Forge(), run={"id": "r"}, failed_jobs=jobs, attach_bundle=attach))
    assert summary["opened"] == 1 and summary["bundles"] == 1
    assert seen == [(11, seen[0][1], [1, 2])]


def test_a_recurrence_on_an_open_issue_gets_no_bundle():
    seen, attach = _calls()
    fp = audit_issue.fingerprint_job(_row(1))
    forge = _Forge(
        open_issue={
            "number": 5,
            "title": "t",
            "body": "b",
            "html_url": None,
            "labels": ["audit", audit_issue.fp_label(fp)],
            "state": "open",
        }
    )
    summary = asyncio.run(sync_run_issues(forge, run={"id": "r"}, failed_jobs=[_row(1)], attach_bundle=attach))
    assert summary["commented"] == 1 and seen == []


def test_a_failed_bundle_never_fails_the_sync():
    async def attach(*_a):
        raise RuntimeError("queue down")

    summary = asyncio.run(sync_run_issues(_Forge(), run={"id": "r"}, failed_jobs=[_row(1)], attach_bundle=attach))
    assert summary["opened"] == 1 and summary["errors"] == []
    assert summary["bundle_errors"] and "queue down" in summary["bundle_errors"][0]


# ── the worker job ───────────────────────────────────────────────────────────────────────────────

_CFG = {
    "kind": "github",
    "repo": "owner/repo",
    "base_url": None,
    "token": "ghp_secret_value",
    "token_env": "ADA_TEST_ISSUE_TOKEN",
    "bundle_max_mb": 3,
}


def test_job_options_carry_the_token_name_never_the_token():
    opts = audit_bundle.job_options(cfg=_CFG, number=4, fp="f" * 16, ctx={"jobs": [_row(1), _row(2)]}, run={"id": "r"})
    assert "ghp_secret_value" not in json.dumps(opts)
    assert opts["forge"]["token_env"] == "ADA_TEST_ISSUE_TOKEN"
    assert opts["row_ids"] == [1, 2] and opts["issue"] == 4
    assert opts["max_source_bytes"] == 3 * 1024 * 1024


def _opts():
    return audit_bundle.job_options(cfg=_CFG, number=4, fp="f" * 16, ctx={"jobs": [_row(1)]}, run={"id": "r"})


def test_worker_job_without_the_token_says_what_to_fix():
    with pytest.raises(audit_bundle.BundleJobError, match="ADA_TEST_ISSUE_TOKEN"):
        asyncio.run(audit_bundle.run_bundle_job(_opts(), storage=_Storage({}), db_pool=object(), env={}))


class _JobForge(_Forge):
    def __init__(self, private=True):
        super().__init__()
        self.private = private
        self.uploads = []
        self.body = "**Fingerprint:** `x`\n\n---\n_footer_"

    async def repo_is_private(self):
        return self.private

    async def upload_bundle(self, number, *, name, data):
        self.uploads.append((number, name, len(data)))
        return f"https://dl/{name}"

    async def get_issue(self, number):
        return issue_client.IssueRef(number=number, title="t", body=self.body, html_url=None, labels=[], state="open")


def _patch_job(monkeypatch, forge, rows):
    from ada.comms.rest import db as db_module

    monkeypatch.setattr(issue_client, "build_client", lambda *a, **k: forge)

    async def rows_for(pool, ids):
        return [r for r in rows if r["id"] in ids]

    async def none(*a, **k):
        return []

    monkeypatch.setattr(db_module, "audit_rows_for_bundle", rows_for)
    monkeypatch.setattr(db_module, "audit_log_steps_before", none)
    monkeypatch.setattr(db_module, "audit_log_history_for_cell", none)


def test_worker_job_refuses_a_public_repository(monkeypatch):
    forge = _JobForge(private=False)
    _patch_job(monkeypatch, forge, [_row(1)])
    with pytest.raises(audit_bundle.BundleJobError, match="not a private"):
        asyncio.run(
            audit_bundle.run_bundle_job(
                _opts(), storage=_Storage({}), db_pool=object(), env={"ADA_TEST_ISSUE_TOKEN": "t"}
            )
        )
    assert forge.uploads == []


def test_worker_job_uploads_links_and_comments(monkeypatch):
    forge = _JobForge()
    _patch_job(monkeypatch, forge, [_row(1)])
    url = asyncio.run(
        audit_bundle.run_bundle_job(_opts(), storage=_Storage({}), db_pool=object(), env={"ADA_TEST_ISSUE_TOKEN": "t"})
    )
    (number, name, _size) = forge.uploads[0]
    assert number == 4 and url == f"https://dl/{name}"
    assert forge.updated and url in forge.updated[0][1] and "Debug bundles" in forge.updated[0][1]
    assert forge.commented and url in forge.commented[0][1]


def test_issue_bundle_is_a_registered_synthetic_job_kind():
    from ada.comms.rest import formats

    assert audit_bundle.JOB_KIND in formats.synthetic_kinds()


# ── the forge uploads ────────────────────────────────────────────────────────────────────────────


class _Resp:
    def __init__(self, payload):
        self._payload = payload

    def json(self):
        return self._payload


def test_github_creates_the_draft_release_once_and_uploads_to_it(monkeypatch):
    client = issue_client.GitHubClient(repo="o/r", token="t")
    calls = []

    async def request(method, url, **kw):
        calls.append((method, url, kw))
        if method == "GET" and url.endswith("/releases"):
            return _Resp([{"tag_name": "v1", "draft": False}])
        if method == "POST" and url.endswith("/releases"):
            assert kw["json"]["draft"] is True
            return _Resp({"id": 9, "upload_url": "https://uploads.github.com/repos/o/r/releases/9/assets{?name,label}"})
        return _Resp({"browser_download_url": f"https://dl/{kw['params']['name']}"})

    monkeypatch.setattr(client, "_request", request)
    a = asyncio.run(client.upload_bundle(1, name="a.zip", data=b"1"))
    b = asyncio.run(client.upload_bundle(2, name="b.zip", data=b"2"))
    assert (a, b) == ("https://dl/a.zip", "https://dl/b.zip")
    assert [c[0] for c in calls].count("GET") == 1, "the release is looked up once per client"
    uploads = [c for c in calls if urlsplit(c[1]).hostname == "uploads.github.com"]
    assert [u[1] for u in uploads] == ["https://uploads.github.com/repos/o/r/releases/9/assets"] * 2
    assert uploads[0][2]["headers"]["Content-Type"] == "application/zip"


@pytest.mark.parametrize(
    "upload_url",
    [
        "https://attacker.example/repos/o/r/releases/9/assets{?name}",
        "http://uploads.github.com/repos/o/r/releases/9/assets",
        "https://uploads.github.com:8443/x",
        "https://uploads.github.com.attacker.example/x",
    ],
)
def test_github_refuses_an_upload_url_on_another_origin(monkeypatch, upload_url):
    """An absolute URL from a forge response is followed only on the base's origin (or GitHub's
    uploads host): a release pointing elsewhere gets no request, and no bundle bytes."""
    client = issue_client.GitHubClient(repo="o/r", token="t")
    calls = []

    async def request(method, url, **kw):
        calls.append((method, url))
        if method == "GET":
            return _Resp([{"tag_name": issue_client.BUNDLE_RELEASE_TAG, "draft": True, "upload_url": upload_url}])
        raise AssertionError(f"unexpected {method} {url}")

    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(IssueClientError, match="another origin"):
        asyncio.run(client.upload_bundle(1, name="a.zip", data=b"1"))
    assert [m for m, _ in calls] == ["GET"]


def test_forgejo_attaches_the_zip_to_the_issue(monkeypatch):
    client = issue_client.ForgejoClient(repo="o/r", token="t", base_url="https://git.example/api/v1")
    calls = []

    async def request(method, url, **kw):
        calls.append((method, url, kw))
        return _Resp({"browser_download_url": "https://git.example/attachments/x"})

    monkeypatch.setattr(client, "_request", request)
    url = asyncio.run(client.upload_bundle(7, name="a.zip", data=b"z"))
    assert url == "https://git.example/attachments/x"
    method, target, kw = calls[0]
    assert method == "POST" and target == "https://git.example/api/v1/repos/o/r/issues/7/assets"
    assert kw["files"]["attachment"][0] == "a.zip"
