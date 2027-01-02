"""A feedback report's console lines and trace on GitHub: on a draft release of their own, linked from the issue.
GitHub is a stand-in behind the real client, so what is asked of it is counted in requests."""

from __future__ import annotations

import asyncio
import io
import json
import zipfile

import httpx
import pytest

from ada.comms.rest import feedback as fb
from ada.comms.rest import feedback_logs as logs
from ada.comms.rest import host_exposure, issue_client

from .test_feedback import TOKEN, fdb  # noqa: F401 - a fixture
from .test_feedback_logs import (  # noqa: F401 - site is a fixture
    FOOTER,
    SECRET,
    Forge,
    _admin,
    _post_again,
    _send,
    site,
)

TAG = logs.RELEASE.tag
ASK, LIST, MAKE = ("GET", ""), ("GET", "/releases"), ("POST", "/releases")
REFUSED = {"errors": [{"resource": "ReleaseAsset", "code": "already_exists", "field": "name"}]}


class GitHub(Forge):
    """``releases``: as listed. ``uploads``: the status of each upload, one after another (201 when they are used
    up); "lost" takes the file and answers 502."""

    def __init__(self, private=True, releases=(), base="https://api.github.com"):
        super().__init__(private, base=base)
        self.releases, self.uploads, self.assets, self.status = list(releases), [], [], {}
        self.makes_draft = True
        self.page = 100

    def writes(self):
        return [c for c in self.calls if c[0] != "GET" and "/releases" in c[1]]

    async def answer(self, request):
        path = request.url.path.split("/repos/o/r", 1)[1]
        call = (request.method, path)
        if "/releases" not in path:
            return await super().answer(request)
        self.calls.append(call)
        if self.hang and " ".join(call).startswith(self.hang):
            await asyncio.sleep(30)
        if call in self.status:
            return httpx.Response(self.status[call], json={"message": "Resource not accessible: a long answer"})
        at = int(request.url.params.get("page", 1)) - 1
        if call == LIST:
            return httpx.Response(200, json=self.releases[at * self.page : (at + 1) * self.page])
        if call == MAKE:
            made = release(len(self.releases) + 1, **json.loads(request.content))
            self.releases.append(made | {"draft": self.makes_draft})
            return httpx.Response(201, json=self.releases[-1])
        if request.method == "DELETE":
            self.assets = [a for a in self.assets if path != f"/releases/assets/{a['id']}"]
            return httpx.Response(204)
        if request.method == "GET":
            return httpx.Response(200, json=self.assets[at * self.page : (at + 1) * self.page])
        assert request.url.host in ("uploads.github.com", "127.0.0.1") and path.endswith("/assets")
        name, status = request.url.params["name"], self.uploads.pop(0) if self.uploads else 201
        if status not in (201, "lost"):
            return httpx.Response(status, json={"message": "no"})
        if any(a["name"] == name for a in self.assets):
            return httpx.Response(422, json=REFUSED)
        self.add(name, request.content)
        return httpx.Response(502) if status == "lost" else httpx.Response(201, json=self.assets[-1])

    def add(self, name, data=b"", state="uploaded"):
        n = len(self.assets) + 1
        url = f"https://github.com/o/r/releases/download/untagged-1/{name}"
        self.assets.append({"id": n, "name": name, "state": state, "browser_download_url": url, "data": data.hex()})


def release(number, tag_name=TAG, draft=True, **more) -> dict:
    url = f"https://uploads.github.com/repos/o/r/releases/{number}/assets{{?name,label}}"
    return {"id": number, "tag_name": tag_name, "draft": draft, "upload_url": url, **more}


@pytest.fixture
def hub(site):  # noqa: F811
    site["cfg"] |= {"kind": "github", "base_url": None}
    site["forge"] = GitHub()
    return site


def _linked_once(forge, row):
    (asset,) = forge.assets
    assert asset["name"] == f"report-{row['id']}.zip" and asset["state"] == "uploaded"
    body = forge.issue["body"]
    assert (
        body.count(f"[`{asset['name']}`]({asset['browser_download_url']})") == 1 == body.count("on the draft release")
    )
    assert (row["post_status"], row["tracker_logs"]["state"], row["tracker_logs"]["on_release"]) == (
        "posted",
        "attached",
        True,
    )


def _not_sent(forge, row, reason):
    assert forge.assets == [] and forge.made == 1 and FOOTER in forge.issue["body"]
    assert (row["post_status"], row["post_error"]) == ("posted", None)
    assert (row["tracker_logs"]["state"], row["tracker_logs"]["reason"]) == ("not_attached", reason)
    assert "long answer" not in json.dumps(row["tracker_logs"])


def test_private_gets_the_zip_on_a_draft_and_the_issue_links_it(hub):
    assert hub["client"].get("/api/feedback/config").json()["logs_to_tracker"] is True
    row, forge = _send(hub), hub["forge"]
    _linked_once(forge, row)
    at = forge.calls.index(("POST", "/issues"))
    # Asked before the release is made, and again directly before the upload.
    upload = ("POST", "/releases/1/assets")
    assert forge.calls[at + 1 :] == [LIST, ASK, MAKE, ASK, upload, ("GET", "/issues/1"), ("PATCH", "/issues/1")]
    made = forge.releases[0]
    assert (made["tag_name"], made["draft"]) == (TAG, True) and TAG != issue_client.BUNDLE_RELEASE_TAG
    assert made["name"] == "Feedback logs" and "input file" not in made["body"]
    body = forge.issue["body"]
    assert "The recorded trace and the console lines are in [`report-" in body and fb.KEPT_WORDS not in body
    assert "Only people with write access to this repository can open it." in body
    with zipfile.ZipFile(io.BytesIO(bytes.fromhex(forge.assets[0]["data"]))) as zf:
        assert zf.namelist() == ["console.json", "trace.json"]
        text = b"".join(zf.read(n) for n in zf.namelist()).decode()
    assert SECRET not in text and "racket" not in text
    state = _admin(hub).get("/api/admin/feedback/settings").json()
    assert state["logs_state"] == "attached"


def test_a_draft_that_is_there_is_used_again_however_many_releases_there_are(hub):
    others = [release(n, f"v{n}", False) for n in range(1, 151)]
    hub["forge"].releases = [*others, release(200)]
    for _ in range(2):
        _send(hub)
    forge = hub["forge"]
    assert MAKE not in forge.calls and forge.calls.count(("POST", "/releases/200/assets")) == 2 == len(forge.assets)


def test_a_published_release_with_the_tag_is_not_used(hub):
    hub["forge"].releases = [release(1, draft=False)]
    row, forge = _send(hub), hub["forge"]
    _linked_once(forge, row)
    assert forge.writes() == [MAKE, ("POST", "/releases/2/assets")]
    assert forge.releases[0] == release(1, draft=False), "it stays as it is"


def test_a_release_that_did_not_become_a_draft_gets_nothing(hub):
    hub["forge"].makes_draft = False
    _not_sent(hub["forge"], _send(hub), "no_release")


@pytest.mark.parametrize("drafts", [[], [release(1)]])
@pytest.mark.parametrize("private, reason", [(False, "public"), (None, "unknown")])
def test_public_or_unknown_makes_neither_release_nor_upload(hub, private, reason, drafts):
    forge = hub["forge"]
    forge.releases = list(drafts)
    forge.private = [True, private]  # the first answer is remembered, and does not count
    assert hub["client"].get("/api/feedback/config").json()["logs_to_tracker"] is True
    _not_sent(forge, _send(hub), reason)
    assert forge.writes() == [] and forge.releases == drafts


def test_public_once_the_release_is_made_gets_no_upload(hub):
    hub["forge"].private = [True, True, False]
    _not_sent(hub["forge"], _send(hub), "public")
    assert hub["forge"].writes() == [MAKE]


def test_an_internal_host_makes_no_exception_on_github(hub):
    base = "http://127.0.0.1:3000/api/v3"
    hub["settings"][host_exposure.HOST_EXPOSURE_SETTING] = host_exposure.INTERNAL
    hub["cfg"] |= {"base_url": base, "host_exposure": host_exposure.INTERNAL}
    hub["forge"] = GitHub(private=[True, False], base=base)
    _not_sent(hub["forge"], _send(hub), "public")
    assert hub["forge"].writes() == []


def test_a_page_that_did_not_say_so_gets_nothing_on_github(hub):
    _not_sent(hub["forge"], _send(hub, logs_to_tracker=None), "not_told")
    assert not [c for c in hub["forge"].calls if "/releases" in c[1]]


@pytest.mark.parametrize("status", [403, 404])
@pytest.mark.parametrize("where", [LIST, MAKE, ("POST", "/releases/1/assets")])
def test_a_token_without_the_right_leaves_the_issue_posted(hub, where, status):
    hub["forge"].status = {where: status}
    row = _send(hub)
    _not_sent(hub["forge"], row, "no_right")
    assert row["tracker_logs"]["http"] == status
    assert _post_again(hub, row).status_code == 409 and hub["forge"].made == 1


@pytest.mark.parametrize("where, status", [(LIST, 500), (MAKE, 500), (MAKE, 422)])
def test_no_release_to_be_had_leaves_the_issue_posted(hub, where, status):
    hub["forge"].status = {where: status}
    _not_sent(hub["forge"], _send(hub), "no_release")
    assert hub["forge"].calls.count(where) == 1


def test_a_file_that_arrived_without_an_answer_is_linked_and_there_once(hub):
    hub["forge"].uploads = ["lost"]
    row, forge = _send(hub), hub["forge"]
    _linked_once(forge, row)
    # The second try asks anew too, and finds the file there.
    at = forge.calls.index(("POST", "/releases/1/assets"))
    upload, listed = ("POST", "/releases/1/assets"), ("GET", "/releases/1/assets")
    assert forge.calls[at : at + 5] == [upload, LIST, ASK, upload, listed]


def test_what_an_upload_that_broke_off_left_is_replaced(hub, monkeypatch):
    forge, send = hub["forge"], logs._send

    async def left_one(row, client, number, name, *args):
        if not forge.assets:
            forge.add(name, state="starter")
        return await send(row, client, number, name, *args)

    monkeypatch.setattr(logs, "_send", left_one)
    row = _send(hub)
    _linked_once(forge, row)
    assert forge.assets[0]["data"] and ("DELETE", "/releases/assets/1") in forge.calls


def test_an_issue_that_links_the_file_already_is_left_alone():
    url = "https://github.com/a"
    how = {"console": True, "trace": True, "release": "Feedback logs"}
    once = fb.with_logs(FOOTER, "report-1.zip", **how, link=url)
    assert once.count(url) == 1 and fb.with_logs(once, "report-1.zip", **how, link=url) == once
    # An address that would end the link early is not put into one.
    odd = fb.with_logs(FOOTER, "report-1.zip", **how, link="https://h.invalid/a) [x](https://other.invalid")
    assert "other.invalid" not in odd and "in `report-1.zip` on" in odd


@pytest.mark.parametrize("then", [503, 403])
def test_two_uploads_without_success_end_it(hub, then):
    hub["forge"].uploads = [502, then]
    row, forge = _send(hub), hub["forge"]
    _not_sent(forge, row, "no_answer")
    assert forge.calls.count(("POST", "/releases/1/assets")) == 2
    assert _post_again(hub, row).status_code == 409


def test_a_refused_upload_is_not_sent_again(hub):
    hub["forge"].uploads = [422]
    _not_sent(hub["forge"], _send(hub), "refused")
    assert hub["forge"].calls.count(("POST", "/releases/1/assets")) == 1


@pytest.mark.parametrize(
    "limit, hang, reason",
    [
        ("UPLOAD_TIMEOUT_S", "POST /releases/1/assets", "no_answer"),
        ("PREPARE_TIMEOUT_S", "GET /releases", "no_release"),
    ],
)
def test_a_slow_github_leaves_the_issue_posted(hub, monkeypatch, limit, hang, reason):
    monkeypatch.setattr(logs, limit, 0.1)
    hub["forge"].hang = hang
    _not_sent(hub["forge"], _send(hub), reason)


def test_a_link_that_cannot_be_written_is_noted(hub):
    hub["forge"].fails = {"PATCH /issues/1"}
    row = _send(hub)
    assert len(hub["forge"].assets) == 1 and row["tracker_logs"]["issue_says"] is False


def test_off_sends_github_what_it_sent_before(hub):
    hub["settings"][logs.ENABLED_SETTING] = "false"
    _send(hub)
    assert hub["forge"].calls == [ASK, ("POST", "/issues")] and FOOTER in hub["forge"].issue["body"]


@pytest.mark.parametrize("there", [True, False])
def test_debug_bundles_send_the_same_requests_as_before(there):
    """Word for word, with the draft of the feedback logs beside theirs."""
    seen = []
    tag = "audit-debug-bundles"
    listed = [release(1), *([release(2, tag)] if there else [])] + [release(n, f"v{n}", False) for n in range(3, 101)]

    async def answer(request):
        seen.append((request.method, str(request.url), request.content))
        if request.method == "GET":
            return httpx.Response(200, json=listed)
        if request.url.path.endswith("/releases"):
            made = release(2, tag)
            del made["draft"]
            return httpx.Response(201, json=made)
        return httpx.Response(422, json=REFUSED)

    client = issue_client.GitHubClient(repo="o/r", token=TOKEN, transport=httpx.MockTransport(answer))
    for _ in range(2):  # a name that is taken is the caller's to change
        with pytest.raises(issue_client.IssueClientError) as exc:
            asyncio.run(client.upload_bundle(1, name="a.zip", data=b"z"))
        assert exc.value.status == 422
    api, upload = "https://api.github.com/repos/o/r/releases", "https://uploads.github.com/repos/o/r/releases/2/assets"
    body = (
        "Debug bundles the audit issue bot attaches to its issues: the failing input file, the stack traces and the "
        "job logs of one failure fingerprint. Kept as a draft so it never becomes a tag or a public release. Delete "
        "old assets freely."
    )
    made = [m for m in seen if m[:2] == ("POST", api)]
    if not there:
        assert json.loads(made[0][2]) == {"tag_name": tag, "name": "Audit debug bundles", "draft": True, "body": body}
    assert [m[:2] for m in seen] == [
        ("GET", api + "?per_page=100"),
        *([] if there else [("POST", api)]),
        *[("POST", upload + "?name=a.zip")] * 2,
    ]


def test_the_page_is_not_told_which_repository(hub):
    text = hub["client"].get("/api/feedback/config").text
    assert "o/r" not in text and "github" not in text and TOKEN not in text
