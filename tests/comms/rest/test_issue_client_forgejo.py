"""ForgejoClient against a fake Forgejo that enforces the real API shapes.

Forgejo (Gitea) differs from GitHub where the issue bot touches it: labels are written by
id (``[]int64``) and must exist first, listings page with ``page``/``limit`` (``per_page`` is
ignored), the issues listing includes pull requests unless ``type=issues``, and an unknown
label name in the ``labels=`` filter is dropped (the listing comes back unfiltered).
"""

from __future__ import annotations

import asyncio
import datetime
import json

import httpx
import pytest

from ada.comms.rest import audit_issue, issue_client
from ada.comms.rest.audit_issue import LocalIssueClaims, sync_run_issues
from ada.comms.rest.issue_client import ForgejoClient, IssueClientError, build_client

BASE = "https://git.example/api/v1"
REPO = "o/r"
PREFIX = f"/api/v1/repos/{REPO}"


@pytest.fixture(autouse=True)
def _fresh_local_claims(monkeypatch):
    monkeypatch.setattr(audit_issue, "_LOCAL_CLAIMS", LocalIssueClaims())


class FakeForgejo:
    """In-memory Forgejo repository: issues, pull requests and labels."""

    default_limit = 30
    max_limit = 50

    def __init__(self) -> None:
        self.labels: list[dict] = []
        self.issues: list[dict] = []
        self.calls: list[tuple[str, str, dict, object]] = []
        #: Names a concurrent writer creates just before our POST /labels lands.
        self.race_labels: set[str] = set()

    # -- helpers ----------------------------------------------------------
    def add_label(self, name: str) -> dict:
        lab = {"id": 100 + len(self.labels), "name": name, "color": "ededed"}
        self.labels.append(lab)
        return lab

    def add_issue(self, title: str, *, labels=(), state="open", pull=False, body="") -> dict:
        number = len(self.issues) + 1
        by_name = {lab["name"]: lab for lab in self.labels}
        d = {
            "number": number,
            "title": title,
            "body": body,
            "html_url": f"https://git.example/{REPO}/issues/{number}",
            "state": state,
            "labels": [by_name.get(n) or self.add_label(n) for n in labels],
            "pull_request": {"merged": False} if pull else None,
        }
        self.issues.append(d)
        return d

    def _page(self, items: list, params) -> httpx.Response:
        page = int(params.get("page") or 1)
        limit = int(params.get("limit") or self.default_limit)
        limit = min(limit, self.max_limit)
        chunk = items[(page - 1) * limit : page * limit]
        return httpx.Response(200, json=chunk, headers={"X-Total-Count": str(len(items))})

    # -- transport --------------------------------------------------------
    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        assert path.startswith(PREFIX), path
        rest = path[len(PREFIX) :].strip("/").split("/")
        params = request.url.params
        body = json.loads(request.content) if request.content else None
        self.calls.append((request.method, "/" + "/".join(rest), dict(params), body))
        m = request.method

        if rest == ["labels"]:
            if m == "GET":
                return self._page(self.labels, params)
            name = body["name"]
            if not (isinstance(body.get("color"), str) and body["color"]):
                return httpx.Response(422, json={"message": "color required"})
            if name in self.race_labels:
                self.race_labels.discard(name)
                self.add_label(name)
            if any(lab["name"] == name for lab in self.labels):
                return httpx.Response(409, json={"message": "label already exists"})
            return httpx.Response(201, json=self.add_label(name))

        if rest == ["issues"]:
            if m == "POST":
                ids = body.get("labels") or []
                if not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
                    return httpx.Response(422, json={"message": "[Labels]: cannot unmarshal string into int64"})
                by_id = {lab["id"]: lab for lab in self.labels}
                if any(i not in by_id for i in ids):
                    return httpx.Response(422, json={"message": "label does not exist"})
                d = self.add_issue(body["title"], body=body.get("body") or "")
                d["labels"] = [by_id[i] for i in ids]
                return httpx.Response(201, json=d)
            items = list(self.issues)
            kind = params.get("type")
            if kind == "issues":
                items = [d for d in items if not d["pull_request"]]
            elif kind == "pulls":
                items = [d for d in items if d["pull_request"]]
            state = params.get("state") or "open"
            if state != "all":
                items = [d for d in items if d["state"] == state]
            if params.get("labels"):
                # Forgejo resolves names to ids and silently drops unknown ones.
                known = {lab["name"] for lab in self.labels}
                wanted = [n for n in params["labels"].split(",") if n in known]
                if wanted:
                    items = [d for d in items if all(n in {lab["name"] for lab in d["labels"]} for n in wanted)]
            return self._page(items, params)

        number = int(rest[1])
        issue = next((d for d in self.issues if d["number"] == number), None)
        if issue is None:
            return httpx.Response(404, json={"message": "not found"})
        if len(rest) == 2:
            if m == "GET":
                return httpx.Response(200, json=issue)
            if m == "PATCH":
                for k in ("body", "state", "title"):
                    if k in body:
                        issue[k] = body[k]
                return httpx.Response(201, json=issue)
        if rest[2] == "comments" and m == "POST":
            issue.setdefault("comments_list", []).append(body["body"])
            return httpx.Response(201, json={"id": 1, "body": body["body"]})
        if rest[2] == "labels" and m == "POST":
            ids = body.get("labels") or []
            if not all(isinstance(i, int) for i in ids):
                return httpx.Response(422, json={"message": "labels must be ids"})
            by_id = {lab["id"]: lab for lab in self.labels}
            for i in ids:
                if by_id[i] not in issue["labels"]:
                    issue["labels"].append(by_id[i])
            return httpx.Response(200, json=issue["labels"])
        return httpx.Response(405)


def _client(fake: FakeForgejo) -> ForgejoClient:
    return ForgejoClient(repo=REPO, token="t", base_url=BASE, transport=httpx.MockTransport(fake))


def _calls(fake, method, path):
    return [c for c in fake.calls if c[0] == method and c[1] == path]


# -- the fake itself rejects GitHub's shape -----------------------------------


def test_fake_forgejo_rejects_label_names_on_create():
    fake = FakeForgejo()
    r = fake(httpx.Request("POST", f"{BASE}/repos/{REPO}/issues", json={"title": "t", "labels": ["bug"]}))
    assert r.status_code == 422


# -- labels -------------------------------------------------------------------


def test_create_issue_sends_label_ids_and_creates_missing_labels_once():
    fake = FakeForgejo()
    existing = fake.add_label("audit")
    client = _client(fake)
    a = asyncio.run(client.create_issue(title="A", body="b", labels=["audit", "audit-fp:1", "target:glb"]))
    b = asyncio.run(client.create_issue(title="B", body="b", labels=["audit", "audit-fp:1", "target:glb"]))
    assert a.labels == b.labels == ["audit", "audit-fp:1", "target:glb"]
    posted = _calls(fake, "POST", "/issues")
    assert all(isinstance(i, int) for c in posted for i in c[3]["labels"])
    assert posted[0][3]["labels"][0] == existing["id"]
    created = [c[3]["name"] for c in _calls(fake, "POST", "/labels")]
    assert created == ["audit-fp:1", "target:glb"], "each missing label is created once"
    assert all(c[3]["color"].startswith("#") for c in _calls(fake, "POST", "/labels"))
    assert len(_calls(fake, "GET", "/labels")) == 1, "the label list is cached per client"


def test_labels_listing_is_paged():
    fake = FakeForgejo()
    for i in range(120):
        fake.add_label(f"l{i}")
    client = _client(fake)
    ids = asyncio.run(client._label_ids_for(["l0", "l119"]))
    assert ids == [100, 219]
    pages = _calls(fake, "GET", "/labels")
    assert [c[2]["page"] for c in pages] == ["1", "2", "3"]
    assert all("limit" in c[2] and "per_page" not in c[2] for c in pages)
    assert not _calls(fake, "POST", "/labels")


def test_label_created_concurrently_is_refetched():
    fake = FakeForgejo()
    fake.race_labels.add("audit-fp:9")
    client = _client(fake)
    issue = asyncio.run(client.create_issue(title="A", body="b", labels=["audit-fp:9"]))
    assert issue.labels == ["audit-fp:9"]
    assert len(_calls(fake, "GET", "/labels")) == 2
    assert [lab["name"] for lab in fake.labels] == ["audit-fp:9"]


def test_label_create_failure_other_than_conflict_propagates():
    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json=[])
        return httpx.Response(403, json={"message": "no"})

    client = ForgejoClient(repo=REPO, token="t", base_url=BASE, transport=httpx.MockTransport(handler))
    with pytest.raises(IssueClientError) as exc:
        asyncio.run(client.create_issue(title="A", body="b", labels=["x"]))
    assert exc.value.status == 403


def test_stale_cached_label_id_is_refreshed_on_create():
    fake = FakeForgejo()
    client = _client(fake)
    asyncio.run(client.create_issue(title="A", body="b", labels=["audit"]))
    fake.labels.clear()  # deleted by an admin
    issue = asyncio.run(client.create_issue(title="B", body="b", labels=["audit"]))
    assert issue.labels == ["audit"]


def test_add_labels_uses_ids():
    fake = FakeForgejo()
    fake.add_issue("old", labels=["audit-fp:old"])
    client = _client(fake)
    asyncio.run(client.add_labels(1, labels=["audit-fp:new"]))
    (call,) = _calls(fake, "POST", "/issues/1/labels")
    assert call[3] == {"labels": [fake.labels[-1]["id"]]}
    assert [lab["name"] for lab in fake.issues[0]["labels"]] == ["audit-fp:old", "audit-fp:new"]


# -- listing ------------------------------------------------------------------


def test_list_by_label_pages_filters_by_name_and_excludes_pulls():
    fake = FakeForgejo()
    for i in range(70):
        fake.add_issue(f"i{i}", labels=["audit"])
    fake.add_issue("pr", labels=["audit"], pull=True)
    fake.add_issue("other", labels=["unrelated"])
    fake.add_issue("closed", labels=["audit"], state="closed")
    client = _client(fake)
    got = asyncio.run(client.list_issues_by_label("audit", state="open"))
    assert len(got) == 70 and {i.title for i in got} == {f"i{i}" for i in range(70)}
    calls = _calls(fake, "GET", "/issues")
    assert len(calls) == 2
    for c in calls:
        assert c[2]["labels"] == "audit" and c[2]["type"] == "issues" and c[2]["state"] == "open"
        assert "limit" in c[2] and "per_page" not in c[2]


def test_list_by_unknown_label_returns_nothing_though_forgejo_ignores_the_filter():
    fake = FakeForgejo()
    fake.add_issue("a", labels=["audit-fp:other"])
    client = _client(fake)
    assert asyncio.run(client.list_issues_by_label("audit-fp:never", state="open")) == []


def test_find_issue_by_title_looks_past_the_first_page():
    fake = FakeForgejo()
    for i in range(80):
        fake.add_issue(f"i{i}")
    fake.add_issue("Audit status", state="closed")
    issue = asyncio.run(_client(fake).find_issue_by_title("Audit status"))
    assert issue is not None and issue.number == 81 and issue.state_reason is None


def test_build_client_forgejo():
    assert isinstance(build_client("gitea", repo=REPO, token="t", base_url=BASE), ForgejoClient)


# -- the bot end to end -------------------------------------------------------


def _job(key, target, error="ValueError: bad geometry"):
    return {
        "key": key,
        "target_format": target,
        "error": error,
        "traceback": None,
        "scope_kind": "corpus",
        "scope_id": "x",
        "status": "failed",
    }


def test_bot_opens_then_counts_a_recurrence_on_forgejo():
    fake = FakeForgejo()
    # Noise the bot must not mistake for its issue: an unrelated issue and a pull request.
    fake.add_issue("unrelated", labels=["bug"])
    fake.add_issue("a pr", pull=True)
    client = _client(fake)
    run = {"id": "r1", "started_at": "2026-12-01T00:00:00Z"}
    summary = asyncio.run(sync_run_issues(client, run=run, failed_jobs=[_job("a.step", "glb")]))
    assert summary["errors"] == [] and summary["opened"] == 1
    issue = fake.issues[-1]
    names = [lab["name"] for lab in issue["labels"]]
    assert names == ["audit", "target:glb"]

    # A fresh client (a later poll) finds the issue by its body and counts the recurrence.
    audit_issue._LOCAL_CLAIMS = LocalIssueClaims()
    summary = asyncio.run(
        sync_run_issues(_client(fake), run={"id": "r2", "started_at": None}, failed_jobs=[_job("b.step", "glb")])
    )
    assert summary["errors"] == [] and summary["opened"] == 0 and summary["commented"] == 1
    assert len([d for d in fake.issues if "audit" in {lab["name"] for lab in d["labels"]}]) == 1


def test_bot_reopens_a_closed_issue_on_forgejo():
    fake = FakeForgejo()
    client = _client(fake)
    asyncio.run(sync_run_issues(client, run={"id": "r1", "started_at": None}, failed_jobs=[_job("a.step", "glb")]))
    fake.issues[-1]["state"] = "closed"
    audit_issue._LOCAL_CLAIMS = LocalIssueClaims()
    summary = asyncio.run(
        sync_run_issues(_client(fake), run={"id": "r2", "started_at": None}, failed_jobs=[_job("a.step", "glb")])
    )
    assert summary["reopened"] == 1 and fake.issues[-1]["state"] == "open"


def test_listing_by_label_fails_rather_than_coming_back_cut(monkeypatch):
    fake = FakeForgejo()
    for n in range(3):
        fake.add_issue(f"i{n}", labels=["audit"])
    monkeypatch.setattr(issue_client, "_FORGEJO_MAX_PAGES", 1)
    monkeypatch.setattr(issue_client, "_FORGEJO_PAGE_LIMIT", 2)
    with pytest.raises(issue_client.IssueClientError, match="more than 1 pages"):
        asyncio.run(_client(fake).list_issues_by_label("audit", state="all"))


def _github(total: int, seen: list):
    def handle(request):
        seen.append(dict(request.url.params))
        page, size = int(request.url.params["page"]), int(request.url.params["per_page"])
        rows = [
            {"number": n, "title": "t", "body": "", "labels": [{"name": "audit"}], "state": "open"}
            | ({"pull_request": {"url": "x"}} if n == 1 else {})
            for n in range(1, total + 1)
        ]
        return httpx.Response(200, json=rows[(page - 1) * size : page * size])

    return issue_client.GitHubClient(repo="o/r", token="t", transport=httpx.MockTransport(handle))


def test_github_listing_reads_every_page_and_leaves_pull_requests_out():
    seen: list = []
    got = asyncio.run(_github(205, seen).list_issues_by_label("audit", state="all"))
    assert [i.number for i in got] == list(range(2, 206)) and len(seen) == 3
    assert seen[0]["sort"] == "created" and seen[0]["direction"] == "asc"


def test_github_listing_fails_rather_than_coming_back_cut(monkeypatch):
    monkeypatch.setattr(issue_client, "_GITHUB_MAX_PAGES", 2)
    with pytest.raises(issue_client.IssueClientError, match="more than 2 pages"):
        asyncio.run(_github(205, []).list_issues_by_label("audit", state="all"))


# -- one issue by its title, since a time -------------------------------------

SINCE = datetime.datetime(2026, 1, 2, tzinfo=datetime.timezone.utc)


def _dated(total, seen, title_at, first_new=1, forge="github"):
    """A forge with issues 1..total, listed newest first, those from ``first_new`` on opened after SINCE."""

    def handle(request):
        params = dict(request.url.params)
        seen.append(params)
        size = int(params.get("per_page") or params["limit"])
        rows = [
            {"number": n, "title": "wanted" if n == title_at else "t", "state": "open"}
            | {"created_at": "2026-01-03T00:00:00Z" if n >= first_new else "2025-06-01T00:00:00Z"}
            for n in range(total, 0, -1)
        ]
        page = int(params.get("page", 1))
        return httpx.Response(200, json=rows[(page - 1) * size : page * size])

    kind = issue_client.GitHubClient if forge == "github" else ForgejoClient
    base = {} if forge == "github" else {"base_url": BASE}
    return kind(repo="o/r", token="t", transport=httpx.MockTransport(handle), **base)


@pytest.mark.parametrize("forge, size, newest", [("github", 100, "desc"), ("forgejo", 50, "latest")])
def test_an_issue_is_looked_for_no_further_back_than_asked(monkeypatch, forge, size, newest):
    def find(client, **since):
        return asyncio.run(client.find_issue_by_title("wanted", **since))

    seen: list = []
    assert find(_dated(size * 4, seen, size + 3, forge=forge), since=SINCE).number == size + 3
    assert len(seen) == 3 and newest in (seen[0]["sort"], seen[0].get("direction"))
    seen.clear()
    assert find(_dated(size * 4, seen, 2, first_new=size * 4 - 5, forge=forge), since=SINCE) is None
    assert len(seen) == 1, "the first older one ends it"
    monkeypatch.setattr(issue_client, "_GITHUB_MAX_PAGES", 2)
    monkeypatch.setattr(issue_client, "_FORGEJO_MAX_PAGES", 2)
    with pytest.raises(issue_client.IssueClientError, match="more than 2 pages"):
        find(_dated(size * 4, [], 2, forge=forge), since=SINCE)
    # Without a time as before.
    seen.clear()
    assert find(_dated(size * 4, seen, 2, forge=forge)) is None
    assert "sort" not in seen[0] and len(seen) == (1 if forge == "github" else 2)
