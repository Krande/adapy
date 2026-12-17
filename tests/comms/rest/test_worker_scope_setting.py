"""``ADA_VIEWER_WORKER_SCOPE``: whose worker this server's "worker" engine is, and the launchers
that start a server on the user's own machine setting it."""

from __future__ import annotations

import pathlib
import sys
import types

import pytest

import ada_cli.main
from ada.comms.rest import config as rest_config
from ada_cli import desktop


@pytest.mark.parametrize(
    ("raw", "scope"),
    [(None, "shared"), ("", "shared"), (" Shared ", "shared"), ("own", "own"), ("OWN", "own")],
)
def test_parse_worker_scope(raw, scope):
    assert rest_config.parse_worker_scope(raw) == scope


def test_an_unknown_worker_scope_is_refused():
    with pytest.raises(ValueError, match="ADA_VIEWER_WORKER_SCOPE"):
        rest_config.parse_worker_scope("local")


def test_load_settings_reads_the_worker_scope(monkeypatch, tmp_path):
    monkeypatch.setenv("ADA_VIEWER_STORAGE_KIND", "local")
    monkeypatch.setenv("ADA_VIEWER_LOCAL_PATH", str(tmp_path))
    monkeypatch.setenv("ADA_VIEWER_STATIC_PATH", str(tmp_path))
    monkeypatch.delenv(rest_config.ENV_WORKER_SCOPE, raising=False)
    assert rest_config.load_settings().worker_scope == "shared"
    monkeypatch.setenv(rest_config.ENV_WORKER_SCOPE, "own")
    assert rest_config.load_settings().worker_scope == "own"


def test_the_launchers_name_the_same_setting_as_the_server():
    # ada_cli.desktop imports nothing from ada, so it keeps its own copy of these strings.
    assert desktop.ENV_WORKER_SCOPE == rest_config.ENV_WORKER_SCOPE
    assert desktop.WORKER_SCOPE_OWN == rest_config.WORKER_SCOPE_OWN
    assert desktop.LOCAL_HOST == rest_config.DEFAULT_HOST


def test_serve_api_defaults_to_the_users_own_worker_on_loopback_behind_the_guard(monkeypatch, tmp_path):
    """`ada serve api` with nothing set: own worker scope (the CLI) and a loopback bind (config.py's
    one host default), so the local access guard is on."""
    started: list = []
    _fake_server(monkeypatch, started)
    for name in (rest_config.ENV_WORKER_SCOPE, "ADA_VIEWER_HOST", "ADA_VIEWER_AUTH_ENABLED"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("ADA_VIEWER_STORAGE_KIND", "local")
    monkeypatch.setenv("ADA_VIEWER_LOCAL_PATH", str(tmp_path))
    monkeypatch.setenv("ADA_VIEWER_STATIC_PATH", str(tmp_path))
    assert ada_cli.main.main(["serve", "api"]) == 0
    settings = rest_config.load_settings()
    assert settings.worker_scope == "own"
    assert settings.host == rest_config.DEFAULT_HOST == "127.0.0.1"
    assert settings.local_access.enabled


def test_the_local_server_env_is_the_users_own(tmp_path):
    base = {
        "ADA_VIEWER_NATS_URL": "nats://example.invalid:4222",
        "ADA_VIEWER_WORKER_SCOPE": "shared",
        "KEEP": "1",
    }
    env = desktop.local_server_env(
        base, data=tmp_path, port=8123, token="t0k", static=pathlib.Path("/srv/viewer"), access_token="acc"
    )
    assert env[desktop.ENV_ACCESS_TOKEN] == "acc"
    assert env["ADA_VIEWER_WORKER_SCOPE"] == "own"
    assert env["ADA_VIEWER_STORAGE_KIND"] == "local"
    assert env["ADA_VIEWER_LOCAL_PATH"] == str(tmp_path)
    assert env["ADA_VIEWER_HOST"] == desktop.LOCAL_HOST
    assert env["ADA_VIEWER_PORT"] == "8123"
    assert env["ADA_VIEWER_AUTH_ENABLED"] == "false"
    assert env["ADA_VIEWER_LOCAL_SHUTDOWN_TOKEN"] == "t0k"
    assert env["ADA_VIEWER_STATIC_PATH"] == str(pathlib.Path("/srv/viewer"))
    assert "ADA_VIEWER_NATS_URL" not in env
    assert env["KEEP"] == "1"
    assert base["ADA_VIEWER_WORKER_SCOPE"] == "shared"  # the caller's mapping is not touched

    bare = desktop.local_server_env({}, data=tmp_path, port=1)
    assert "ADA_VIEWER_LOCAL_SHUTDOWN_TOKEN" not in bare
    assert "ADA_VIEWER_STATIC_PATH" not in bare
    assert desktop.ENV_ACCESS_TOKEN not in bare


def _fake_server(monkeypatch, started: list) -> None:
    # A stand-in for the server module: the real one imports uvicorn.
    server = types.ModuleType("ada.comms.rest.__main__")
    server.run = lambda: started.append(rest_config.os.environ.get(rest_config.ENV_WORKER_SCOPE))
    monkeypatch.setitem(sys.modules, "ada.comms.rest.__main__", server)


def test_serve_api_runs_as_the_users_own_unless_told_otherwise(monkeypatch):
    started: list = []
    _fake_server(monkeypatch, started)
    monkeypatch.delenv(rest_config.ENV_WORKER_SCOPE, raising=False)
    assert ada_cli.main.main(["serve", "api"]) == 0
    monkeypatch.setenv(rest_config.ENV_WORKER_SCOPE, "shared")
    assert ada_cli.main.main(["serve", "api"]) == 0
    assert started == ["own", "shared"]
