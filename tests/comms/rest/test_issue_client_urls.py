"""Request URLs of the forge issue client: the base URL and the repository (admin settings) are
checked before any client exists, every request URL is the checked base joined with fixed path
templates (variable segments quoted), and the admin PUT refuses what the client would refuse."""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from ada.comms.rest.issue_client import (
    ForgejoClient,
    GitHubClient,
    base_url_problem,
    build_client,
    repo_problem,
    validate_base_url,
)


@pytest.mark.parametrize(
    "url",
    [
        "https://git.example.internal/api/v1",
        "https://api.github.com",
        "https://github.example.com/api/v3/",
        "https://203.0.113.10:8443/api/v1",
        "http://git.example.internal/api/v1",  # plain http: internal suffix
        "http://forgejo-http.forgejo.svc.cluster.local:3000/api/v1",
        "http://forgejo:3000/api/v1",  # single-label name
        "http://10.0.0.5/api/v1",  # private IP literal
        "http://[fd7a:115c:a1e0::1]:3000/api/v1",
    ],
)
def test_acceptable_base_urls(url):
    assert base_url_problem(url) is None
    assert validate_base_url(url) == url.strip().rstrip("/")


@pytest.mark.parametrize(
    "url",
    [
        "",
        "git.example.internal/api/v1",  # no scheme
        "ftp://git.example.internal/api/v1",
        "file:///etc/passwd",
        "https://user:pw@git.example.internal/api/v1",  # user info
        "https://git.example.internal@203.0.113.5/api/v1",
        "https://git.example.internal/api/v1?x=1",  # query
        "https://git.example.internal/api/v1#frag",  # fragment
        "https://git.example.internal/api/../admin",  # dot segments
        "https://git.example.internal:99999/api/v1",  # port out of range
        "http://forge.example.com/api/v1",  # plain http to a public name
        "https://git.example.internal/api v1",
        "https:///api/v1",
    ],
)
def test_refused_base_urls(url):
    assert base_url_problem(url)
    with pytest.raises(ValueError):
        validate_base_url(url)
    with pytest.raises(ValueError):
        ForgejoClient(repo="o/r", token="t", base_url=url)


def test_base_url_check_is_linear():
    for hostile in ("https://" + "a." * 50_000, "https://a" + "/a" * 50_000 + "?", "http://" * 30_000):
        t0 = time.perf_counter()
        assert base_url_problem(hostile)
        assert time.perf_counter() - t0 < 1.0


@pytest.mark.parametrize("repo", ["", "o", "o/r/x", "../r", "o/..", "o/r?x", "o r/x", "/r", "o/"])
def test_refused_repos(repo):
    assert repo_problem(repo)
    with pytest.raises(ValueError):
        build_client("forgejo", repo=repo, token="t", base_url="https://git.example.internal/api/v1")
    with pytest.raises(ValueError):
        GitHubClient(repo=repo, token="t")


def test_request_urls_are_the_base_plus_fixed_templates():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        return httpx.Response(200, json={"number": 7, "title": "t", "labels": [], "state": "open"})

    client = ForgejoClient(
        repo="o-1/r.x",
        token="t",
        base_url="https://git.example.internal/api/v1/",
        transport=httpx.MockTransport(handler),
    )
    asyncio.run(client.get_issue(7))
    asyncio.run(client.comment_issue(7, body="b"))
    assert seen == [
        "https://git.example.internal/api/v1/repos/o-1/r.x/issues/7",
        "https://git.example.internal/api/v1/repos/o-1/r.x/issues/7/comments",
    ]
    # An issue "number" that is not an integer never becomes a path segment.
    with pytest.raises((TypeError, ValueError)):
        asyncio.run(client.get_issue("7/../../admin"))  # type: ignore[arg-type]
