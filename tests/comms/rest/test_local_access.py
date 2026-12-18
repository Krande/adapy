"""A local viewer's guard (``local_access``): Host, Origin and the optional access token.

Pinned here:

* ``load_settings`` binds loopback by default and turns the guard on for a loopback bind with auth
  off; a deployment's ``0.0.0.0`` (or auth on) leaves it off, and a non-loopback bind with auth off
  logs a warning;
* a foreign ``Host`` (DNS rebinding), a foreign ``Origin`` (``null`` too: a ``file://`` page) and a cross-site subresource request
  are refused, over HTTP and on the websocket;
* the page's own origin, an allowed origin and a same-origin page pass;
* with a token, a request needs the header or the cookie, the ticketed websocket too; a launch link swaps the token for an
  HttpOnly SameSite=Strict cookie and a redirect without it;
* ``/healthz`` stays open.
"""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("ADA_VIEWER_STORAGE_KIND", "local")
os.environ.setdefault("ADA_VIEWER_LOCAL_PATH", tempfile.mkdtemp(prefix="ada-test-storage-"))

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from ada.comms.rest import local_access
from ada.comms.rest.app import create_app
from ada.comms.rest.config import (
    AuthConfig,
    LocalConfig,
    QueueConfig,
    Settings,
    load_settings,
)
from ada.comms.rest.local_access import LocalAccess

TOKEN = "tok-0123456789abcdef0123456789abcdef"
PORT = 38512
BASE = f"http://127.0.0.1:{PORT}"


def _settings(tmp_path, access: LocalAccess, *, host: str = "127.0.0.1", viewer_control: str = "off") -> Settings:
    return Settings(
        storage_kind="local",
        s3=None,
        local=LocalConfig(path=str(tmp_path), prefix=""),
        host=host,
        port=PORT,
        static_path="",
        queue=QueueConfig(
            url=None,
            stream="ada",
            subject="ada.viewer.jobs.convert",
            kv_bucket="ada-viewer-jobs",
            durable="ada-viewer-worker",
        ),
        auth=AuthConfig(enabled=False, issuer="", client_id="", audience="", admin_group="", cli_token_secret=""),
        database_url="",
        viewer_control=viewer_control,
        local_access=access,
    )


def _client(tmp_path, access: LocalAccess, base_url: str = BASE, **kw) -> TestClient:
    return TestClient(create_app(_settings(tmp_path, access, **kw)), base_url=base_url, follow_redirects=False)


GUARD = LocalAccess(enabled=True)
GUARD_TOKEN = LocalAccess(enabled=True, token=TOKEN)


# ── settings ──────────────────────────────────────────────────────────────


def _env(monkeypatch, tmp_path, **env):
    for k in ("ADA_VIEWER_HOST", local_access.ENV_GUARD, local_access.ENV_TOKEN, local_access.ENV_ALLOWED_ORIGINS):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("ADA_VIEWER_STORAGE_KIND", "local")
    monkeypatch.setenv("ADA_VIEWER_LOCAL_PATH", str(tmp_path))
    monkeypatch.setenv("ADA_VIEWER_AUTH_ENABLED", "false")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return load_settings()


def test_default_bind_is_loopback_with_the_guard_on(monkeypatch, tmp_path):
    s = _env(monkeypatch, tmp_path)
    assert s.host == "127.0.0.1"
    assert s.local_access.enabled
    assert s.local_access.token == ""


def test_token_and_allowed_origins_come_from_the_environment(monkeypatch, tmp_path):
    s = _env(
        monkeypatch,
        tmp_path,
        **{local_access.ENV_TOKEN: TOKEN, local_access.ENV_ALLOWED_ORIGINS: "http://localhost:39000/, http://[::1]:1"},
    )
    assert s.local_access.token == TOKEN
    assert s.local_access.allowed_origins == ("http://localhost:39000", "http://[::1]:1")


def test_a_deployment_bind_has_no_guard(monkeypatch, tmp_path):
    s = _env(monkeypatch, tmp_path, ADA_VIEWER_HOST="0.0.0.0", **{local_access.ENV_TOKEN: TOKEN})
    assert not s.local_access.enabled
    assert s.local_access.token == ""


def test_guard_modes(monkeypatch, tmp_path):
    assert _env(monkeypatch, tmp_path, **{local_access.ENV_GUARD: "off"}).local_access.enabled is False
    assert (
        _env(monkeypatch, tmp_path, ADA_VIEWER_HOST="0.0.0.0", **{local_access.ENV_GUARD: "on"}).local_access.enabled
        is True
    )
    with pytest.raises(ValueError):
        _env(monkeypatch, tmp_path, **{local_access.ENV_GUARD: "sometimes"})


def test_an_open_bind_with_auth_off_warns(tmp_path, monkeypatch):
    from ada.comms.rest import app as app_module

    said: list[str] = []
    monkeypatch.setattr(app_module.logger, "warning", lambda msg, *a: said.append(msg % a))
    create_app(_settings(tmp_path, LocalAccess(), host="0.0.0.0"))
    assert any("auth is off and the server listens on 0.0.0.0" in m for m in said)


# ── Host and Origin ───────────────────────────────────────────────────────


# (IPv6 hosts: see test_split_host; the test client cannot address one.)
@pytest.mark.parametrize("base", [BASE, f"http://localhost:{PORT}"])
def test_loopback_hosts_pass(tmp_path, base):
    with _client(tmp_path, GUARD, base_url=base) as c:
        assert c.get("/api/config").status_code == 200


def test_a_foreign_host_is_refused(tmp_path):
    with _client(tmp_path, GUARD, base_url=f"http://evil.example:{PORT}") as c:
        r = c.get("/api/config")
        assert r.status_code == 403
        assert "loopback host name" in r.json()["detail"]
        # A page, too, with a page's answer.
        assert c.get("/").status_code == 403
        # Health checks stay open.
        assert c.get("/healthz").status_code == 200


def test_origins(tmp_path):
    allowed = LocalAccess(enabled=True, allowed_origins=("http://localhost:39000",))
    with _client(tmp_path, allowed) as c:
        assert c.get("/api/config", headers={"Origin": BASE}).status_code == 200
        assert c.get("/api/config", headers={"Origin": "http://localhost:39000"}).status_code == 200
        for bad in ("https://evil.example", "null", f"http://127.0.0.1:{PORT + 1}", f"http://localhost:{PORT}"):
            assert c.post("/api/scopes/user:me/keys/rename", headers={"Origin": bad}).status_code == 403, bad


def test_cross_site_subresource_requests_are_refused(tmp_path):
    with _client(tmp_path, GUARD) as c:
        assert (
            c.get("/api/config", headers={"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "no-cors"}).status_code
            == 403
        )
        # Following a link here from another site is a navigation, and harmless.
        nav = {"Sec-Fetch-Site": "cross-site", "Sec-Fetch-Mode": "navigate"}
        assert c.get("/api/config", headers=nav).status_code == 200


def test_the_guard_covers_websockets(tmp_path):
    ws_url = f"ws://127.0.0.1:{PORT}/api/viewer/ws?ticket=x"
    with _client(tmp_path, GUARD, viewer_control="auto") as c:
        # A foreign page's socket is refused by the guard (1008) before the route sees it...
        with pytest.raises(WebSocketDisconnect) as refused:
            with c.websocket_connect(ws_url, headers={"Origin": "https://evil.example"}):
                pass
        assert refused.value.code == 1008
        # ...while the page's own reaches the route, which judges the ticket.
        with pytest.raises(WebSocketDisconnect) as judged:
            with c.websocket_connect(ws_url, headers={"Origin": BASE}):
                pass
        assert judged.value.code != 1008
        # A page opened from a file (Origin "null") is refused like any foreign one.
        with pytest.raises(WebSocketDisconnect) as null_page:
            with c.websocket_connect(ws_url, headers={"Origin": "null"}):
                pass
        assert null_page.value.code == 1008


def test_the_token_covers_the_websocket_too(tmp_path):
    """A ticket is not enough: the socket's handshake needs the launch token (header or cookie) as
    every HTTP request does, so a ticket that leaked cannot be used from anywhere else."""
    ws_url = f"ws://127.0.0.1:{PORT}/api/viewer/ws?ticket=x"
    with _client(tmp_path, GUARD_TOKEN, viewer_control="auto") as c:
        for headers in ({}, {local_access.HEADER: "wrong"}, {"Origin": BASE}):
            with pytest.raises(WebSocketDisconnect) as refused:
                with c.websocket_connect(ws_url, headers=headers):
                    pass
            assert refused.value.code == 1008, headers
        with pytest.raises(WebSocketDisconnect) as judged:
            with c.websocket_connect(ws_url, headers={local_access.HEADER: TOKEN}):
                pass
        assert judged.value.code != 1008
        c.cookies.set(local_access.cookie_name(PORT), TOKEN)
        with pytest.raises(WebSocketDisconnect) as judged:
            with c.websocket_connect(ws_url, headers={"Origin": BASE}):
                pass
        assert judged.value.code != 1008
        # The token does not let a file:// page in.
        with pytest.raises(WebSocketDisconnect) as null_page:
            with c.websocket_connect(ws_url, headers={"Origin": "null"}):
                pass
        assert null_page.value.code == 1008


# ── the access token ──────────────────────────────────────────────────────


def test_without_the_token_nothing_is_answered(tmp_path):
    with _client(tmp_path, GUARD_TOKEN) as c:
        r = c.get("/api/config")
        assert r.status_code == 401
        assert local_access.HEADER in r.json()["detail"]
        assert c.get("/").status_code == 401
        assert c.get("/api/config", headers={local_access.HEADER: "wrong"}).status_code == 401
        assert c.get("/healthz").status_code == 200


def test_the_header_lets_a_program_in(tmp_path):
    with _client(tmp_path, GUARD_TOKEN) as c:
        assert c.get("/api/config", headers={local_access.HEADER: TOKEN}).status_code == 200


def test_a_launch_link_becomes_a_cookie(tmp_path):
    with _client(tmp_path, GUARD_TOKEN) as c:
        r = c.get(f"/?scope=user:me&{local_access.QUERY}={TOKEN}&file=a.glb")
        assert r.status_code == 303
        assert r.headers["location"] == "/?scope=user%3Ame&file=a.glb"
        cookie = r.headers["set-cookie"]
        assert cookie.startswith(f"{local_access.cookie_name(PORT)}={TOKEN};")
        assert "HttpOnly" in cookie and "SameSite=Strict" in cookie
        # The client keeps the cookie, as a browser does: the page's own requests now pass.
        assert c.get("/api/config").status_code == 200
        # A wrong token in a link earns nothing.
        c.cookies.clear()
        assert c.get(f"/?{local_access.QUERY}=nope").status_code == 401


def test_the_cookie_is_named_after_the_port(tmp_path):
    with _client(tmp_path, GUARD_TOKEN) as c:
        c.cookies.set(local_access.cookie_name(PORT + 1), TOKEN)
        assert c.get("/api/config").status_code == 401
        c.cookies.set(local_access.cookie_name(PORT), TOKEN)
        assert c.get("/api/config").status_code == 200


def test_split_host():
    assert local_access.split_host("[::1]:80") == ("::1", "80")
    assert local_access.split_host("localhost:1") == ("localhost", "1")
    assert local_access.split_host("127.0.0.1") == ("127.0.0.1", None)
