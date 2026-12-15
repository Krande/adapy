"""Thin async client for GitHub / Forgejo issue APIs.

Both forges expose nearly identical ``/repos/{owner}/{repo}/issues``
endpoints; we abstract the differences (auth header shape, base URL,
search-by-label payload) behind a small :class:`GitForgeClient`
protocol so the issue-bot dispatch loop in
:mod:`ada.comms.rest.app` doesn't need a branch per kind.

Endpoints we exercise:

* ``GET    /repos/{repo}/issues?labels=...&state=...`` — find by label.
* ``GET    /repos/{repo}/issues/{number}`` — read back a claimed issue.
* ``POST   /repos/{repo}/issues`` — open a new issue with body + labels.
* ``POST   /repos/{repo}/issues/{number}/comments`` — comment on existing.
* ``PATCH  /repos/{repo}/issues/{number}`` — update the body (used to
  rebuild the dashboard issue without spawning duplicates), and the
  state (a passing recheck closes an issue, a reproduction reopens it).
* ``GET    /repos/{repo}`` — is the repository private? A debug bundle is
  only ever uploaded to a private one.
* Debug-bundle upload: Forgejo attaches the zip to the issue
  (``POST /repos/{repo}/issues/{number}/assets``); GitHub has no issue
  attachment API, so the zip goes on one draft release kept for the purpose
  (:data:`BUNDLE_RELEASE_TAG`) and the issue links it.

The client is intentionally minimal — we don't wrap the full forge
APIs, just the verbs the bot uses. Errors propagate as
:class:`IssueClientError` with the HTTP status + body so the caller
can log a single line and mark the run ``issue_bot_status='failed'``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Protocol

import httpx

from ada.config import logger


class IssueClientError(RuntimeError):
    """Raised on non-2xx responses or transport errors. Carries the
    HTTP status + body so the caller can surface a useful diagnostic
    in the audit-runs UI."""

    def __init__(self, message: str, *, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body


@dataclass
class IssueRef:
    """One issue as the client sees it. ``number`` is the integer used
    in URLs; ``html_url`` is the user-facing link surfaced in the
    dashboard. Both forges return both fields with the same key
    name, so the same dataclass works for either."""

    number: int
    title: str
    body: str | None
    html_url: str | None
    labels: list[str]
    state: str
    #: Why a closed issue was closed: ``"completed"``, ``"not_planned"`` (GitHub's
    #: ``state_reason``); ``None`` where the forge does not say (Forgejo) or it is open.
    state_reason: str | None = None


class GitForgeClient(Protocol):
    """Subset of the issue API used by :mod:`audit_issue`'s bot
    loop. Both :class:`GitHubClient` and :class:`ForgejoClient`
    satisfy this protocol so the dispatch loop stays forge-agnostic."""

    async def list_issues_by_label(
        self,
        label: str,
        *,
        state: str = "open",
    ) -> list[IssueRef]: ...

    async def find_issue_by_title(self, title: str) -> IssueRef | None: ...

    async def get_issue(self, number: int) -> IssueRef: ...

    async def create_issue(
        self,
        *,
        title: str,
        body: str,
        labels: Iterable[str],
    ) -> IssueRef: ...

    async def comment_issue(self, number: int, *, body: str) -> None: ...

    async def update_issue_body(self, number: int, *, body: str) -> None: ...

    async def set_issue_state(self, number: int, *, state: str) -> None: ...

    async def add_labels(self, number: int, *, labels: Iterable[str]) -> None: ...

    async def repo_is_private(self) -> bool: ...

    async def upload_bundle(self, number: int, *, name: str, data: bytes) -> str: ...


# ── Base implementation (shared by GitHub + Forgejo) ───────────────


class _BaseClient:
    """Common request plumbing. Subclasses provide the auth header
    shape + the base URL."""

    def __init__(self, *, base_url: str, repo: str, token: str):
        if "/" not in repo:
            raise ValueError(
                f"repo {repo!r} must be 'owner/name'",
            )
        self._base = base_url.rstrip("/")
        self._repo = repo
        self._token = token
        # 15 s is generous enough that a slow forge doesn't trip us,
        # tight enough that a stalled call doesn't pin the poller.
        self._timeout = httpx.Timeout(15.0)

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _issues_url(self, *suffix: str) -> str:
        return self._repo_url("issues", *suffix)

    def _repo_url(self, *suffix: str) -> str:
        parts = (self._base, "repos", self._repo, *suffix)
        return "/".join(p.strip("/") for p in parts)

    async def _request(
        self,
        method: str,
        url: str,
        *,
        timeout: httpx.Timeout | None = None,
        headers: dict[str, str] | None = None,
        **kwargs,
    ) -> httpx.Response:
        async with httpx.AsyncClient(timeout=timeout or self._timeout) as client:
            try:
                r = await client.request(
                    method,
                    url,
                    headers={**self._headers(), **(headers or {})},
                    **kwargs,
                )
            except httpx.HTTPError as exc:
                raise IssueClientError(
                    f"{method} {url} transport failure: {exc}",
                ) from exc
        if r.status_code >= 400:
            raise IssueClientError(
                f"{method} {url} → {r.status_code}",
                status=r.status_code,
                body=r.text[:500],
            )
        return r

    async def list_issues_by_label(
        self,
        label: str,
        *,
        state: str = "open",
    ) -> list[IssueRef]:
        # Both forges return a JSON array; pagination is per_page=100
        # by default which suffices — the audit panel won't have
        # thousands of open fingerprints (if it does, we have bigger
        # problems than pagination).
        r = await self._request(
            "GET",
            self._issues_url(),
            params={"labels": label, "state": state, "per_page": 100},
        )
        return [_parse_issue(d) for d in r.json()]

    async def find_issue_by_title(self, title: str) -> IssueRef | None:
        # No dedicated search call — the dashboard is a single row so
        # filter the open issues list and compare titles. State='all'
        # so a manually-closed dashboard still gets re-found and
        # reopened by the body-update path.
        r = await self._request(
            "GET",
            self._issues_url(),
            params={"state": "all", "per_page": 100},
        )
        for d in r.json():
            if d.get("title") == title:
                return _parse_issue(d)
        return None

    async def get_issue(self, number: int) -> IssueRef:
        """One issue by number -- unlike the label search, never behind a fresh write.
        A missing issue raises :class:`IssueClientError` with ``status`` 404 (410 on a
        forge that reports deletions as gone)."""
        r = await self._request("GET", self._issues_url(str(number)))
        return _parse_issue(r.json())

    async def create_issue(
        self,
        *,
        title: str,
        body: str,
        labels: Iterable[str],
    ) -> IssueRef:
        payload = {
            "title": title,
            "body": body,
            "labels": list(labels),
        }
        r = await self._request("POST", self._issues_url(), json=payload)
        return _parse_issue(r.json())

    async def comment_issue(self, number: int, *, body: str) -> None:
        await self._request(
            "POST",
            self._issues_url(str(number), "comments"),
            json={"body": body},
        )

    async def update_issue_body(self, number: int, *, body: str) -> None:
        await self._request(
            "PATCH",
            self._issues_url(str(number)),
            json={"body": body},
        )

    async def set_issue_state(self, number: int, *, state: str) -> None:
        """Close (``"closed"``) or reopen (``"open"``) an issue -- a recheck closes one
        whose every cell passed, and a later reproduction reopens it. Same PATCH on both
        forges."""
        if state not in ("open", "closed"):
            raise ValueError(f"issue state must be 'open' or 'closed', not {state!r}")
        await self._request(
            "PATCH",
            self._issues_url(str(number)),
            json={"state": state},
        )

    async def add_labels(self, number: int, *, labels: Iterable[str]) -> None:
        """Add ``labels`` to an issue, keeping its others (``POST .../issues/{n}/labels`` on both
        forges): how an issue opened under an older fingerprint takes the current one's label."""
        await self._request(
            "POST",
            self._issues_url(str(number), "labels"),
            json={"labels": list(labels)},
        )

    async def repo_is_private(self) -> bool:
        """Whether the repository is private (``GET /repos/{repo}``, ``private`` on both forges).
        A debug bundle carries the failing input file, so the bot uploads one only when this is
        True."""
        r = await self._request("GET", self._repo_url())
        return bool(r.json().get("private"))

    async def upload_bundle(self, number: int, *, name: str, data: bytes) -> str:
        """Upload a debug bundle for issue ``number`` and return its download URL."""
        raise NotImplementedError


#: Uploads are bigger than the issue calls: allow a slow link a few minutes.
_UPLOAD_TIMEOUT = httpx.Timeout(300.0, connect=15.0)

#: GitHub: the tag of the draft release that holds the debug bundles. A draft has no git tag, so
#: nothing appears in the repository's tags, and only people with write access see it.
BUNDLE_RELEASE_TAG = "audit-debug-bundles"
_BUNDLE_RELEASE_NAME = "Audit debug bundles"


def _parse_issue(d: dict) -> IssueRef:
    return IssueRef(
        number=int(d.get("number", 0)),
        title=d.get("title") or "",
        body=d.get("body"),
        html_url=d.get("html_url"),
        labels=[(lab.get("name") if isinstance(lab, dict) else str(lab)) for lab in (d.get("labels") or [])],
        state=d.get("state") or "",
        state_reason=d.get("state_reason"),
    )


# ── GitHub ─────────────────────────────────────────────────────────


class GitHubClient(_BaseClient):
    """github.com / GHE issues API.

    base_url defaults to the public API; pass an enterprise URL
    (``https://github.example.com/api/v3``) for self-hosted.
    """

    def __init__(
        self,
        *,
        repo: str,
        token: str,
        base_url: str = "https://api.github.com",
    ):
        super().__init__(base_url=base_url, repo=repo, token=token)

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def _bundle_release(self) -> dict:
        """The draft release that holds the debug bundles, created on first use. Drafts are listed
        only to tokens with write access, which the upload needs anyway."""
        cached = getattr(self, "_bundle_release_cache", None)
        if cached is not None:
            return cached
        r = await self._request("GET", self._repo_url("releases"), params={"per_page": 100})
        release = next(
            (d for d in r.json() if d.get("tag_name") == BUNDLE_RELEASE_TAG and d.get("draft")),
            None,
        )
        if release is None:
            r = await self._request(
                "POST",
                self._repo_url("releases"),
                json={
                    "tag_name": BUNDLE_RELEASE_TAG,
                    "name": _BUNDLE_RELEASE_NAME,
                    "draft": True,
                    "body": (
                        "Debug bundles the audit issue bot attaches to its issues: the failing input "
                        "file, the stack traces and the job logs of one failure fingerprint. Kept as a "
                        "draft so it never becomes a tag or a public release. Delete old assets freely."
                    ),
                },
            )
            release = r.json()
        self._bundle_release_cache = release
        return release

    async def upload_bundle(self, number: int, *, name: str, data: bytes) -> str:
        """GitHub has no API for issue attachments: upload the zip as an asset of the bundle draft
        release and return its download URL, for the issue comment to link."""
        release = await self._bundle_release()
        upload_url = (release.get("upload_url") or "").split("{", 1)[0]
        if not upload_url:
            raise IssueClientError("bundle release has no upload_url")
        r = await self._request(
            "POST",
            upload_url,
            params={"name": name},
            content=data,
            headers={"Content-Type": "application/zip"},
            timeout=_UPLOAD_TIMEOUT,
        )
        asset = r.json()
        return asset.get("browser_download_url") or asset.get("url") or ""


# ── Forgejo ────────────────────────────────────────────────────────


class ForgejoClient(_BaseClient):
    """Forgejo (Gitea-compatible) issues API.

    base_url is the full host root including ``/api/v1``, e.g.
    ``https://git.example.com/api/v1``.
    """

    def __init__(self, *, repo: str, token: str, base_url: str):
        super().__init__(base_url=base_url, repo=repo, token=token)

    def _headers(self) -> dict[str, str]:
        # Forgejo / Gitea accepts both ``token <T>`` and ``Bearer <T>``;
        # the legacy ``token`` prefix works against older Gitea forks
        # that some deployments still run.
        return {
            "Authorization": f"token {self._token}",
            "Accept": "application/json",
        }

    async def upload_bundle(self, number: int, *, name: str, data: bytes) -> str:
        """Attach the zip to the issue itself (``POST .../issues/{n}/assets``, multipart field
        ``attachment``) and return its download URL. Needs the same ``write:issue`` scope as the
        rest of the bot; the instance's ``[attachment]`` settings must allow ``.zip`` files of this
        size (Forgejo allows zips by default)."""
        r = await self._request(
            "POST",
            self._issues_url(str(number), "assets"),
            params={"name": name},
            files={"attachment": (name, data, "application/zip")},
            timeout=_UPLOAD_TIMEOUT,
        )
        return r.json().get("browser_download_url") or ""


# ── Factory ────────────────────────────────────────────────────────


def build_client(
    kind: str,
    *,
    repo: str,
    token: str,
    base_url: str | None = None,
) -> GitForgeClient:
    """Construct the right client for the configured forge kind.

    ``kind`` is the wire string stored in ``app_settings``
    (``audit.issue_target.kind``). For unknown kinds we raise
    :class:`ValueError` — the poller catches it and marks the run
    ``issue_bot_status='failed'`` with the message so the admin
    sees a useful diagnostic in the UI.
    """
    k = kind.strip().lower()
    if k == "github":
        return GitHubClient(
            repo=repo,
            token=token,
            base_url=base_url or "https://api.github.com",
        )
    if k == "forgejo" or k == "gitea":
        if not base_url:
            raise ValueError(
                "forgejo client requires base_url " "(e.g. https://git.example.com/api/v1)",
            )
        return ForgejoClient(repo=repo, token=token, base_url=base_url)
    raise ValueError(f"unknown issue target kind {kind!r}")


# Re-exported so callers don't have to fish into this module to type-
# hint their interfaces.
__all__ = [
    "GitForgeClient",
    "GitHubClient",
    "ForgejoClient",
    "IssueRef",
    "IssueClientError",
    "build_client",
]


# Touch the logger so an unused-import lint pass keeps the import.
# The logger is intentionally available for callers that want to
# wrap this module's calls in their own try/except.
_ = logger
