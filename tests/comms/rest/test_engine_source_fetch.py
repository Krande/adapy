"""The engine-build worker fetches an engine's source as an HTTPS archive; it runs no ``git``."""

from __future__ import annotations

import io
import tarfile

import httpx
import pytest

from ada.comms.rest import engine_build
from ada.comms.rest.engine_build import archive_url, fetch_repo_archive
from ada.comms.rest.formats.engine_build import _engine_repo_token


@pytest.mark.parametrize(
    "repo_url, ref, expected",
    [
        ("https://github.com/org/engine", "main", "https://api.github.com/repos/org/engine/tarball/main"),
        ("https://github.com/org/engine.git", "v1.2", "https://api.github.com/repos/org/engine/tarball/v1.2"),
        (
            "https://forge.example.com/org/engine",
            "feat/x",
            "https://forge.example.com/api/v1/repos/org/engine/archive/feat%2Fx.tar.gz",
        ),
        (
            "https://gitlab.example.com/org/engine/-/archive/{ref}/engine-{ref}.tar.gz",
            "main",
            "https://gitlab.example.com/org/engine/-/archive/main/engine-main.tar.gz",
        ),
    ],
)
def test_archive_url(repo_url, ref, expected):
    assert archive_url(repo_url, ref) == expected


@pytest.mark.parametrize(
    "repo_url",
    [
        "git@github.com:org/engine.git",
        "ssh://git@github.com/org/engine.git",
        "http://github.com/org/engine",
        "https://user:token@github.com/org/engine",
        "https://github.com/org",
        "",
    ],
)
def test_archive_url_refuses_non_https_and_credentials(repo_url):
    with pytest.raises(ValueError):
        archive_url(repo_url, "main")


@pytest.mark.parametrize("ref", ["", "--upload-pack=x", "a b", "../x"])
def test_archive_url_refuses_odd_refs(ref):
    with pytest.raises(ValueError):
        archive_url("https://github.com/org/engine", ref)


def _tarball(members: dict[str, bytes], *, extra: list[tarfile.TarInfo] | None = None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
        for info in extra or []:
            tf.addfile(info)
    return buf.getvalue()


@pytest.fixture
def serve(monkeypatch):
    """Route the fetch's httpx.Client through a MockTransport; returns the request log."""
    requests: list[httpx.Request] = []
    responses: dict[str, httpx.Response] = {}
    real_client = httpx.Client

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return responses.get(str(request.url), httpx.Response(404))

    def client(*args, **kwargs):
        kwargs["transport"] = httpx.MockTransport(handler)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "Client", client)
    return requests, responses


def test_fetch_unpacks_the_archive_and_sends_the_token(tmp_path, serve):
    requests, responses = serve
    url = "https://api.github.com/repos/org/engine/tarball/main"
    responses[url] = httpx.Response(
        200, content=_tarball({"org-engine-abc/pyproject.toml": b"[project]\n", "org-engine-abc/pkg/__init__.py": b""})
    )

    root = fetch_repo_archive("https://github.com/org/engine", "main", tmp_path / "src", token="tok")

    assert root.name == "org-engine-abc"
    assert (root / "pyproject.toml").read_bytes() == b"[project]\n"
    assert requests[0].headers["Authorization"] == "token tok"


def test_fetch_without_token_sends_no_authorization(tmp_path, serve):
    requests, responses = serve
    url = "https://api.github.com/repos/org/engine/tarball/main"
    responses[url] = httpx.Response(200, content=_tarball({"x/pyproject.toml": b""}))
    fetch_repo_archive("https://github.com/org/engine", "main", tmp_path / "src")
    assert "Authorization" not in requests[0].headers


def test_fetch_reports_http_errors(tmp_path, serve):
    with pytest.raises(RuntimeError, match="HTTP 404"):
        fetch_repo_archive("https://github.com/org/engine", "main", tmp_path / "src")


def test_fetch_refuses_path_traversal(tmp_path, serve):
    _, responses = serve
    url = "https://api.github.com/repos/org/engine/tarball/main"
    responses[url] = httpx.Response(200, content=_tarball({"../escape.py": b"x"}))
    with pytest.raises(Exception):
        fetch_repo_archive("https://github.com/org/engine", "main", tmp_path / "src")
    assert not (tmp_path / "escape.py").exists()


def test_fetch_refuses_an_oversized_archive(tmp_path, serve, monkeypatch):
    _, responses = serve
    monkeypatch.setattr(engine_build, "MAX_ARCHIVE_BYTES", 10)
    url = "https://api.github.com/repos/org/engine/tarball/main"
    responses[url] = httpx.Response(200, content=_tarball({"x/big": b"0" * 1000}))
    with pytest.raises(RuntimeError, match="exceeds"):
        fetch_repo_archive("https://github.com/org/engine", "main", tmp_path / "src")


def test_repo_token_from_mounted_file(tmp_path, monkeypatch):
    token_file = tmp_path / "tok"
    token_file.write_text("abc123\n")
    monkeypatch.setenv("ENGINE_REPO_TOKEN_MY_ENGINE", str(token_file))
    monkeypatch.delenv("ENGINE_DEPLOY_KEY_MY_ENGINE", raising=False)
    assert _engine_repo_token("my-engine") == "abc123"
    assert _engine_repo_token(None) is None


def test_an_ssh_deploy_key_is_reported_not_silently_ignored(monkeypatch):
    monkeypatch.delenv("ENGINE_REPO_TOKEN_OLD", raising=False)
    monkeypatch.setenv("ENGINE_DEPLOY_KEY_OLD", "/secrets/id_ed25519")
    with pytest.raises(RuntimeError, match="ENGINE_REPO_TOKEN_OLD"):
        _engine_repo_token("old")
