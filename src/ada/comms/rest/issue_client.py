"""Thin async client for GitHub / Forgejo issue APIs.

Both forges expose nearly identical ``/repos/{owner}/{repo}/issues``
endpoints; we abstract the differences (auth header shape, base URL,
search-by-label payload) behind a small :class:`GitForgeClient`
protocol so the issue-bot dispatch loop in
:mod:`ada.comms.rest.app` doesn't need a branch per kind.

Endpoints we exercise:

* ``GET    /repos/{repo}/issues?labels=...&state=...`` — every issue with a label.
* ``GET/POST /repos/{repo}/labels`` — Forgejo only: labels are written by id there,
  so names are resolved (and missing labels created) first.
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
  (:data:`BUNDLE_RELEASE_TAG`) and the issue links it. Other files go on a draft
  release of their own (:class:`DraftRelease`).

The client is intentionally minimal — we don't wrap the full forge
APIs, just the verbs the bot uses. Errors propagate as
:class:`IssueClientError` with the HTTP status + body so the caller
can log a single line and mark the run ``issue_bot_status='failed'``.
"""

from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import AsyncIterator, Awaitable, Callable, Iterable, Protocol
from urllib.parse import quote, urlsplit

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


def worth_retrying(exc: BaseException) -> bool:
    """Whether the same call may work later: the forge (or the database that holds the claims)
    could not be reached, was busy or answered with a server error. A refusal (no access, no such
    repository, a request it will not take) is not."""
    if isinstance(exc, IssueClientError):
        if exc.status is None:
            return isinstance(exc.__cause__, httpx.HTTPError)
        if exc.status == 403:
            return "rate limit" in exc.body.lower()
        return exc.status in (408, 425, 429) or exc.status >= 500
    if isinstance(exc, (OSError, httpx.TransportError)):
        return True
    try:
        import asyncpg
    except ImportError:  # a client without the database's driver
        return False
    return isinstance(exc, (asyncpg.InterfaceError, asyncpg.PostgresConnectionError))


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
    #: When a closed issue was closed, as the forge says it (ISO 8601); ``None`` while it is open.
    closed_at: str | None = None


@dataclass(frozen=True)
class DraftRelease:
    """A draft release that holds uploaded files on GitHub; Forgejo attaches them to the issue instead."""

    tag: str
    name: str
    body: str
    #: Take nothing but a draft, looked for among all releases, and take a file that is there under the same name
    #: for the one sent. Debug bundles do without: each gets a name of its own, and a clash another one.
    checked: bool = True


#: Pages of 100 issues a GitHub listing may fill: a runaway listing must not pin the poller.
_GITHUB_MAX_PAGES = 100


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

    async def find_issue_by_title(self, title: str, *, since: datetime | None = None) -> IssueRef | None: ...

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

    async def prepare_upload(self, release: DraftRelease, *, allowed: Callable[[], Awaitable[None]]) -> None: ...

    async def upload_bundle(
        self, number: int, *, name: str, data: bytes, release: DraftRelease | None = None
    ) -> str: ...


# ── URL validation ─────────────────────────────────────────────────
#
# The forge base URL and the repository come from the admin's settings, and every request URL is
# built from them, so both are checked before any client is made (and when the admin saves them):
# a base URL is ``scheme://host[:port][/path]`` and nothing else, a repository is ``owner/name``.
# Request URLs are the checked base joined with fixed path templates whose variable segments are
# URL-quoted; an absolute URL taken from a forge response is only followed on the base's own origin
# (or, for api.github.com, its uploads host).

#: ``scheme://host[:port][/path]``: no user info, query or fragment; the host a DNS name, an IPv4
#: literal or a bracketed IPv6 literal. Every quantifier is over a character class that the next
#: token cannot start with, so the match is linear.
_BASE_URL_RE = re.compile(
    r"(?i)https?://(?:[a-z0-9-]{1,63}(?:\.[a-z0-9-]{1,63}){0,30}|\[[0-9a-f:.]{2,45}\])(?::[0-9]{1,5})?"
    r"(?:/[a-z0-9._~-]{0,100}){0,20}/?"
)
#: ``owner/name`` as both forges allow them.
_REPO_RE = re.compile(r"[A-Za-z0-9_.-]{1,100}/[A-Za-z0-9_.-]{1,100}")
#: Host suffixes of names that only resolve inside a private network: plain ``http://`` is accepted
#: for these (and for single-label names and non-public IP literals), ``https://`` everywhere else.
_INTERNAL_SUFFIXES = (".internal", ".local", ".lan", ".home.arpa", ".localdomain")
#: Hosts a forge response may point an upload at besides the base URL's own host.
_UPLOAD_HOSTS = {"api.github.com": ("uploads.github.com",)}


def _is_internal_host(host: str) -> bool:
    """A host plain ``http`` may be used for: loopback, a private / link-local / CGNAT IP literal,
    ``localhost``, a single-label name or a name under a private-use suffix."""
    try:
        return not ipaddress.ip_address(host).is_global
    except ValueError:
        pass
    return host == "localhost" or "." not in host or host.endswith(_INTERNAL_SUFFIXES)


def base_url_problem(base_url: str) -> str | None:
    """What is wrong with ``base_url`` (a forge API root), or ``None`` when it is acceptable:
    ``scheme://host[:port][/path]``, ``https`` unless the host is internal
    (see :func:`_is_internal_host`)."""
    raw = (base_url or "").strip()
    if not _BASE_URL_RE.fullmatch(raw):
        return "base_url must be scheme://host[:port][/path] (http or https; no user info, query or fragment)"
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
        port = parts.port
    except ValueError:
        return "base_url has an invalid host or port"
    if not host:
        return "base_url has no host"
    if port is not None and not 0 < port < 65536:
        return "base_url has an invalid port"
    if any(seg in (".", "..") for seg in parts.path.split("/")):
        return "base_url path must not contain '.' or '..' segments"
    if parts.scheme.lower() != "https" and not _is_internal_host(host):
        return "base_url must use https (plain http only for internal hosts)"
    return None


def validate_base_url(base_url: str) -> str:
    """``base_url`` checked (:func:`base_url_problem`) and without a trailing ``/``, or
    :class:`ValueError`."""
    problem = base_url_problem(base_url)
    if problem:
        raise ValueError(problem)
    return base_url.strip().rstrip("/")


def repo_problem(repo: str) -> str | None:
    """What is wrong with ``repo`` as ``owner/name``, or ``None``."""
    raw = (repo or "").strip()
    if not _REPO_RE.fullmatch(raw) or any(p in (".", "..") for p in raw.split("/")):
        return "repo must be 'owner/name' (letters, digits, '_', '.', '-')"
    return None


def validate_repo(repo: str) -> str:
    """``repo`` checked as ``owner/name`` (:func:`repo_problem`), or :class:`ValueError`."""
    problem = repo_problem(repo)
    if problem:
        raise ValueError(f"{problem}: {repo!r}")
    return repo.strip()


def _origin(url: str) -> tuple[str, str, int | None]:
    parts = urlsplit(url)
    return parts.scheme.lower(), (parts.hostname or "").lower(), parts.port


# ── Base implementation (shared by GitHub + Forgejo) ───────────────


class _BaseClient:
    """Common request plumbing. Subclasses provide the auth header
    shape + the base URL."""

    def __init__(
        self,
        *,
        base_url: str,
        repo: str,
        token: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        base = validate_base_url(base_url)
        repo = validate_repo(repo)
        # The checks again, in the shape CodeQL recognises as a request-forgery barrier: the URL
        # and the repository every request is built from are the values that matched.
        if not _BASE_URL_RE.fullmatch(base):
            raise ValueError("invalid forge base_url")
        if not _REPO_RE.fullmatch(repo):
            raise ValueError(f"invalid repo {repo!r}")
        self._base = base
        self._repo = repo
        scheme, host, port = _origin(self._base)
        self._origins = {(scheme, h, port) for h in (host, *_UPLOAD_HOSTS.get(host, ()))}
        self._token = token
        # 15 s is generous enough that a slow forge doesn't trip us,
        # tight enough that a stalled call doesn't pin the poller.
        self._timeout = httpx.Timeout(15.0)
        # Tests hand in an ``httpx.MockTransport``; production uses the default one.
        self._transport = transport

    @property
    def base_url(self) -> str:
        """The forge API root this client talks to (``host_exposure`` checks its host)."""
        return self._base

    def _headers(self) -> dict[str, str]:
        raise NotImplementedError

    def _issues_url(self, *suffix: str | int) -> str:
        return self._repo_url("issues", *suffix)

    def _repo_url(self, *suffix: str | int) -> str:
        """``{base}/repos/{owner}/{name}/{suffix...}``: every variable segment URL-quoted (a ``/``
        in one cannot add a path level), an issue number formatted as an integer."""
        owner, name = self._repo.split("/", 1)
        segments = [quote(owner, safe=""), quote(name, safe="")]
        for part in suffix:
            if isinstance(part, int) and not isinstance(part, bool):
                segments.append(str(int(part)))
            else:
                segments.append(quote(str(part), safe=""))
        return f"{self._base}/repos/" + "/".join(segments)

    def _same_origin(self, url: str) -> str:
        """``url`` (taken from a forge response) if it is on the base URL's origin (or a known
        upload host of it), else :class:`IssueClientError`: a response never points the client at
        another server."""
        try:
            origin = _origin(url)
        except ValueError as exc:
            raise IssueClientError(f"refusing malformed URL from the forge: {url[:200]!r}") from exc
        if origin not in self._origins:
            raise IssueClientError(f"refusing URL from the forge on another origin: {url[:200]!r}")
        return url

    async def _request(
        self,
        method: str,
        url: str,
        *,
        timeout: httpx.Timeout | None = None,
        headers: dict[str, str] | None = None,
        **kwargs,
    ) -> httpx.Response:
        async with httpx.AsyncClient(timeout=timeout or self._timeout, transport=self._transport) as client:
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
        """Every issue (never a pull request) with the label, oldest first, over all pages: an issue
        opened while this pages lands on the last one. A listing longer than the page limit raises
        rather than coming back cut: the caller opens an issue for what it doesn't find here."""
        params = {"labels": label, "state": state, "sort": "created", "direction": "asc", "per_page": 100}
        out: list[IssueRef] = []
        for page in range(1, _GITHUB_MAX_PAGES + 1):
            r = await self._request("GET", self._issues_url(), params={**params, "page": page})
            batch = r.json()
            out += [_parse_issue(d) for d in batch if not d.get("pull_request")]
            if not batch or (len(batch) < 100 and 'rel="next"' not in r.headers.get("Link", "")):
                return out
        raise IssueClientError(f"the issues labelled {label!r} fill more than {_GITHUB_MAX_PAGES} pages")

    async def find_issue_by_title(self, title: str, *, since: datetime | None = None) -> IssueRef | None:
        """The newest issue with the title. Without ``since`` only the newest 100 are looked through. With it
        every one opened from then on, and not finding it is certain: a listing that can't be read that far
        raises. One request as a rule, whatever the issues are labelled, as no more are newer."""
        if since is not None:
            return await self._find_since(title, since)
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

    async def _find_since(self, title: str, since: datetime) -> IssueRef | None:
        # Newest first: an issue opened while this pages moves the others on, so none is passed over.
        params = {"state": "all", "sort": "created", "direction": "desc", "per_page": 100}
        for page in range(1, _GITHUB_MAX_PAGES + 1):
            r = await self._request("GET", self._issues_url(), params={**params, "page": page})
            batch = r.json()
            for d in batch:
                if _opened_before(d, since):
                    return None
                if d.get("title") == title and not d.get("pull_request"):
                    return _parse_issue(d)
            if not batch or (len(batch) < 100 and 'rel="next"' not in r.headers.get("Link", "")):
                return None
        raise IssueClientError(f"the issues since {since.isoformat()} fill more than {_GITHUB_MAX_PAGES} pages")

    async def get_issue(self, number: int) -> IssueRef:
        """One issue by number -- unlike a listing, never behind a fresh write.
        A missing issue raises :class:`IssueClientError` with ``status`` 404 (410 on a
        forge that reports deletions as gone)."""
        r = await self._request("GET", self._issues_url(int(number)))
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
            self._issues_url(int(number), "comments"),
            json={"body": body},
        )

    async def issue_comments(self, number: int) -> list[str]:
        """The text of an issue's comments, oldest first."""
        out: list[str] = []
        for page in range(1, _GITHUB_MAX_PAGES + 1):
            r = await self._request(
                "GET", self._issues_url(int(number), "comments"), params={"per_page": 100, "page": page}
            )
            batch = r.json() or []
            out += [d.get("body") or "" for d in batch]
            if len(batch) < 100:
                break
        return out

    async def update_issue_body(self, number: int, *, body: str) -> None:
        await self._request(
            "PATCH",
            self._issues_url(int(number)),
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
            self._issues_url(int(number)),
            json={"state": state},
        )

    async def add_labels(self, number: int, *, labels: Iterable[str]) -> None:
        """Add ``labels`` to an issue, keeping its others (``POST .../issues/{n}/labels`` on both
        forges): how an issue opened under an older fingerprint takes the current one's label."""
        await self._request(
            "POST",
            self._issues_url(int(number), "labels"),
            json={"labels": list(labels)},
        )

    async def repo_is_private(self) -> bool:
        """Whether the repository is private (``GET /repos/{repo}``, ``private`` on both forges).
        A debug bundle carries the failing input file, so the bot uploads one only when this is
        True."""
        r = await self._request("GET", self._repo_url())
        return bool(r.json().get("private"))

    async def prepare_upload(self, release: DraftRelease, *, allowed: Callable[[], Awaitable[None]]) -> None:
        """Make ready what an upload to ``release`` needs. ``allowed`` is awaited before anything is written, and
        raises when it may not be."""

    async def upload_bundle(self, number: int, *, name: str, data: bytes, release: DraftRelease | None = None) -> str:
        """Upload a zip for issue ``number`` and return its download URL. ``release``: where it goes on a forge that
        attaches no files to issues; the debug bundles' when not given."""
        raise NotImplementedError


#: Uploads are bigger than the issue calls: allow a slow link a few minutes.
_UPLOAD_TIMEOUT = httpx.Timeout(300.0, connect=15.0)

#: GitHub: the tag of the draft release that holds the debug bundles. A draft has no git tag, so
#: nothing appears in the repository's tags, and only people with write access see it.
BUNDLE_RELEASE_TAG = "audit-debug-bundles"
_BUNDLE_RELEASE = DraftRelease(
    tag=BUNDLE_RELEASE_TAG,
    name="Audit debug bundles",
    body=(
        "Debug bundles the audit issue bot attaches to its issues: the failing input "
        "file, the stack traces and the job logs of one failure fingerprint. Kept as a "
        "draft so it never becomes a tag or a public release. Delete old assets freely."
    ),
    checked=False,
)


#: How far the forge's clock may be behind this server's.
_CLOCKS_APART = timedelta(hours=1)


def _opened_before(d: dict, since: datetime) -> bool:
    """Whether a listed issue is surely older than ``since``."""
    try:
        opened = datetime.fromisoformat(str(d.get("created_at")).replace("Z", "+00:00"))
        return opened < since - _CLOCKS_APART
    except (ValueError, TypeError):  # none, or one without a zone
        return False


def _parse_issue(d: dict) -> IssueRef:
    return IssueRef(
        number=int(d.get("number", 0)),
        title=d.get("title") or "",
        body=d.get("body"),
        html_url=d.get("html_url"),
        labels=[(lab.get("name") if isinstance(lab, dict) else str(lab)) for lab in (d.get("labels") or [])],
        state=d.get("state") or "",
        state_reason=d.get("state_reason"),
        closed_at=d.get("closed_at"),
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
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        super().__init__(base_url=base_url, repo=repo, token=token, transport=transport)
        #: The draft releases found or made, by tag.
        self._drafts: dict[str, dict] = {}

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self._token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }

    async def _find_draft(self, release: DraftRelease) -> dict | None:
        """The draft of ``release``. Drafts are listed only to tokens with write access, which the upload needs
        anyway. A published release with its tag is another one."""
        for page in range(1, _GITHUB_MAX_PAGES + 1):
            params = {"per_page": 100} if page == 1 else {"per_page": 100, "page": page}
            batch = (await self._request("GET", self._repo_url("releases"), params=params)).json()
            for d in batch:
                if d.get("tag_name") == release.tag and d.get("draft"):
                    return d
            if len(batch) < 100 or not release.checked:
                return None
        raise IssueClientError(f"the releases fill more than {_GITHUB_MAX_PAGES} pages")

    async def _draft(self, release: DraftRelease, allowed: Callable[[], Awaitable[None]] | None = None) -> dict:
        """The draft of ``release``, created on first use."""
        found = await self._find_draft(release)
        if found is None:
            if allowed is not None:
                await allowed()
            r = await self._request(
                "POST",
                self._repo_url("releases"),
                json={"tag_name": release.tag, "name": release.name, "draft": True, "body": release.body},
            )
            found = r.json()
            if release.checked and found.get("draft") is not True:
                raise IssueClientError("the release that was made is no draft")
        self._drafts[release.tag] = found
        return found

    async def prepare_upload(self, release: DraftRelease, *, allowed: Callable[[], Awaitable[None]]) -> None:
        """Find the draft ``release``, as it is now, or create it."""
        await self._draft(release, allowed)

    async def upload_bundle(self, number: int, *, name: str, data: bytes, release: DraftRelease | None = None) -> str:
        """GitHub has no API for issue attachments: upload the zip as an asset of the draft ``release`` and
        return its download URL, for the issue to link."""
        release = release or _BUNDLE_RELEASE
        draft = self._drafts.get(release.tag) or await self._draft(release)
        upload_url = (draft.get("upload_url") or "").split("{", 1)[0]
        if not upload_url:
            raise IssueClientError("bundle release has no upload_url")
        upload_url = self._same_origin(upload_url)

        async def upload() -> dict:
            r = await self._request(
                "POST",
                upload_url,
                params={"name": name},
                content=data,
                headers={"Content-Type": "application/zip"},
                timeout=_UPLOAD_TIMEOUT,
            )
            return r.json()

        try:
            asset = await upload()
        except IssueClientError as exc:
            if not release.checked or exc.status != 422 or "already_exists" not in exc.body:
                raise
            asset = await self._asset(draft, name)
            if asset is None:
                raise
            if asset.get("state", "uploaded") != "uploaded":
                # What an upload that broke off leaves: an empty file, which GitHub says to delete.
                await self._request("DELETE", self._repo_url("releases", "assets", int(asset["id"])))
                asset = await upload()
        return asset.get("browser_download_url") or asset.get("url") or ""

    async def _asset(self, draft: dict, name: str) -> dict | None:
        """The file ``name`` of a release."""
        url = self._repo_url("releases", int(draft["id"]), "assets")
        for page in range(1, _GITHUB_MAX_PAGES + 1):
            batch = (await self._request("GET", url, params={"per_page": 100, "page": page})).json()
            found = next((d for d in batch if d.get("name") == name), None)
            if found is not None or len(batch) < 100:
                return found
        return None


# ── Forgejo ────────────────────────────────────────────────────────


#: Forgejo pages with ``page``/``limit`` (``per_page`` is ignored). 50 is the default
#: ``[api] MAX_RESPONSE_ITEMS``; an instance with a lower cap just returns shorter pages.
_FORGEJO_PAGE_LIMIT = 50
#: Stop paging after this many pages: a runaway listing must not pin the poller.
_FORGEJO_MAX_PAGES = 200
#: Colour of a label the bot creates on Forgejo (it must exist before an issue can carry it).
_FORGEJO_LABEL_COLOR = "#ededed"


class ForgejoClient(_BaseClient):
    """Forgejo (Gitea-compatible) issues API.

    base_url is the full host root including ``/api/v1``, e.g.
    ``https://git.example.com/api/v1``.

    Where Forgejo differs from GitHub:

    * Labels are written by **id**: ``CreateIssueOption.labels`` and ``IssueLabelsOption.labels``
      are ``[]int64``, and a label must exist in the repository first (GitHub takes names and
      creates missing labels itself). The client lists the repository's labels once, caches
      ``name -> id``, and creates a missing label on first use.
    * Listing pages with ``page``/``limit`` (``per_page`` is ignored, so the server default of
      30 or so applies), and the issues listing includes pull requests unless ``type=issues``.
      Every listing here walks all pages.
    * The ``labels=`` filter is by name, but a name the repository does not have is dropped from
      the filter rather than matching nothing, so the listing comes back unfiltered. Results are
      therefore filtered by label on the client too.
    * There is no ``state_reason``: a closed issue reads ``state_reason=None``, so the bot cannot
      tell "closed as not planned" from "closed as completed" and reopens either on a recurrence.
    """

    def __init__(
        self,
        *,
        repo: str,
        token: str,
        base_url: str,
        transport: httpx.AsyncBaseTransport | None = None,
    ):
        super().__init__(base_url=base_url, repo=repo, token=token, transport=transport)
        #: Repository label ``name -> id``; ``None`` until first needed.
        self._label_ids: dict[str, int] | None = None

    def _headers(self) -> dict[str, str]:
        # Forgejo / Gitea accepts both ``token <T>`` and ``Bearer <T>``;
        # the legacy ``token`` prefix works against older Gitea forks
        # that some deployments still run.
        return {
            "Authorization": f"token {self._token}",
            "Accept": "application/json",
        }

    async def _pages(self, url: str, params: dict, *, whole: bool = False) -> AsyncIterator[list[dict]]:
        """Yield each page of a Forgejo listing until an empty page, or until ``X-Total-Count``
        items have been seen. With ``whole``, a listing longer than the page limit raises."""
        seen = 0
        for page in range(1, _FORGEJO_MAX_PAGES + 1):
            r = await self._request("GET", url, params={**params, "page": page, "limit": _FORGEJO_PAGE_LIMIT})
            batch = r.json() or []
            if not batch:
                return
            yield batch
            seen += len(batch)
            total = r.headers.get("X-Total-Count", "")
            if total.isdigit() and seen >= int(total):
                return
        if whole:
            raise IssueClientError(f"GET {url}: the listing fills more than {_FORGEJO_MAX_PAGES} pages")
        logger.warning("forgejo: stopped paging %s after %d pages", url, _FORGEJO_MAX_PAGES)

    async def _issues(self, params: dict, *, whole: bool = False) -> AsyncIterator[dict]:
        """Every issue (never a pull request) the listing ``params`` select, over all pages."""
        async for batch in self._pages(self._issues_url(), {**params, "type": "issues"}, whole=whole):
            for d in batch:
                if not d.get("pull_request"):
                    yield d

    async def list_issues_by_label(
        self,
        label: str,
        *,
        state: str = "open",
    ) -> list[IssueRef]:
        out = []
        async for d in self._issues({"labels": label, "state": state, "sort": "oldest"}, whole=True):
            issue = _parse_issue(d)
            # An unknown label name is dropped from Forgejo's filter (the listing comes back
            # unfiltered): keep only issues that really carry the label.
            if label in issue.labels:
                out.append(issue)
        return out

    async def find_issue_by_title(self, title: str, *, since: datetime | None = None) -> IssueRef | None:
        # With ``since`` as on GitHub: newest first until then, and a listing cut short raises.
        params = {"state": "all"} if since is None else {"state": "all", "sort": "latest"}
        async for d in self._issues(params, whole=since is not None):
            if since is not None and _opened_before(d, since):
                return None
            if d.get("title") == title:
                return _parse_issue(d)
        return None

    async def issue_comments(self, number: int) -> list[str]:
        # Forgejo lists an issue's comments whole, without pages.
        r = await self._request("GET", self._issues_url(int(number), "comments"))
        return [d.get("body") or "" for d in r.json() or []]

    async def _load_labels(self) -> dict[str, int]:
        ids: dict[str, int] = {}
        async for batch in self._pages(self._repo_url("labels"), {}):
            for d in batch:
                if d.get("name") is not None and d.get("id") is not None:
                    ids.setdefault(d["name"], int(d["id"]))
        self._label_ids = ids
        return ids

    async def _label_ids_for(self, names: Iterable[str]) -> list[int]:
        """The ids of the labels ``names``, creating any the repository lacks."""
        ids = self._label_ids if self._label_ids is not None else await self._load_labels()
        out: list[int] = []
        for name in dict.fromkeys(names):
            if name not in ids:
                try:
                    r = await self._request(
                        "POST",
                        self._repo_url("labels"),
                        json={"name": name, "color": _FORGEJO_LABEL_COLOR},
                    )
                    ids[name] = int(r.json()["id"])
                except IssueClientError as exc:
                    # Someone else created it since we listed: list again.
                    if exc.status not in (409, 422):
                        raise
                    ids = await self._load_labels()
                    if name not in ids:
                        raise
            out.append(ids[name])
        return out

    async def create_issue(
        self,
        *,
        title: str,
        body: str,
        labels: Iterable[str],
    ) -> IssueRef:
        names = list(labels)
        payload = {"title": title, "body": body, "labels": await self._label_ids_for(names)}
        try:
            r = await self._request("POST", self._issues_url(), json=payload)
        except IssueClientError as exc:
            # A cached label deleted meanwhile makes its id invalid: refresh once and retry.
            if exc.status != 422 or not names:
                raise
            self._label_ids = None
            payload["labels"] = await self._label_ids_for(names)
            r = await self._request("POST", self._issues_url(), json=payload)
        return _parse_issue(r.json())

    async def add_labels(self, number: int, *, labels: Iterable[str]) -> None:
        """``POST .../issues/{n}/labels`` with label ids (older Forgejo/Gitea reject names)."""
        await self._request(
            "POST",
            self._issues_url(int(number), "labels"),
            json={"labels": await self._label_ids_for(labels)},
        )

    async def upload_bundle(self, number: int, *, name: str, data: bytes, release: DraftRelease | None = None) -> str:
        """Attach the zip to the issue itself (``POST .../issues/{n}/assets``, multipart field
        ``attachment``) and return its download URL. Needs the same ``write:issue`` scope as the
        rest of the bot; the instance's ``[attachment]`` settings must allow ``.zip`` files of this
        size (Forgejo allows zips by default)."""
        r = await self._request(
            "POST",
            self._issues_url(int(number), "assets"),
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
    repo = validate_repo(repo)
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
    "DraftRelease",
    "GitForgeClient",
    "GitHubClient",
    "ForgejoClient",
    "IssueRef",
    "IssueClientError",
    "build_client",
    "base_url_problem",
    "repo_problem",
    "validate_base_url",
    "validate_repo",
]


# Touch the logger so an unused-import lint pass keeps the import.
# The logger is intentionally available for callers that want to
# wrap this module's calls in their own try/except.
_ = logger
