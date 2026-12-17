"""Who may talk to a LOCAL viewer: Host, Origin and an optional access token.

A viewer server on a workstation (``ada desktop``, ``show()``, ``ada serve api`` with no
environment) runs with auth off, so every request it answers is the local admin
(``User.local_dev``). Binding to loopback keeps the network out, but not everything on this
machine. Two things still reach a loopback port:

* **Web pages in the user's own browser.** A page on any site can send requests to
  ``http://127.0.0.1:PORT``. It cannot read the answers (this server sends no CORS headers),
  but a form post, an ``<img>`` or a websocket gets through, and a websocket is not bound by
  CORS at all. With DNS rebinding a page can even look same-origin: its own host name
  resolves to 127.0.0.1, but it still sends that name in ``Host``. So:

  - ``Host`` must name loopback (``127.0.0.1``, ``localhost``, ``[::1]``, any port), which
    stops DNS rebinding;
  - an ``Origin``, when there is one, must be this server's own (the request's ``Host``) or
    an explicitly allowed origin (``ADA_VIEWER_LOCAL_ALLOWED_ORIGINS``), which stops
    cross-site writes and websocket hijacking;
  - a request that is not a navigation and that the browser marks ``Sec-Fetch-Site:
    cross-site`` is refused, which stops cross-site ``<img>``/``<script>`` GETs from
    triggering work.

* **Other users of this machine.** Every user can connect to every loopback port. With an
  access token (``ADA_VIEWER_LOCAL_ACCESS_TOKEN``, which the launchers set from a per-user
  file only its owner can read), every request must carry it as the ``X-Ada-Local-Token``
  header or as this server's cookie. A browser gets the cookie from a launch link,
  ``/?ada_token=...``: the server answers it with the cookie (HttpOnly, SameSite=Strict) and
  a redirect to the same URL without the token, so the page itself never sees the token and
  needs no change. The cookie is named after the port, and outlives the launch, since the
  token is the user's own rather than the launch's.

  A cookie is not bound to a port. A page this browser opens on another local server on the
  same host name would receive it, so the token keeps out other users' programs, not a server
  you go and visit yourself.

The guard is on when :func:`load_settings` finds a loopback bind with auth off
(``ADA_VIEWER_LOCAL_GUARD``: ``auto`` (the default), ``on`` or ``off``). With auth on, the
bearer token is what protects the API, and the guard has nothing to add. ``/healthz`` and
``/readyz`` are always open, since they carry nothing.

It is pure ASGI middleware, so it covers websockets (``/api/viewer/ws``) as well as HTTP.
"""

from __future__ import annotations

import html
import ipaddress
import json
import secrets
from dataclasses import dataclass, field
from http.cookies import SimpleCookie
from typing import Iterable
from urllib.parse import parse_qsl, urlencode, urlsplit

ENV_GUARD = "ADA_VIEWER_LOCAL_GUARD"
ENV_TOKEN = "ADA_VIEWER_LOCAL_ACCESS_TOKEN"
ENV_ALLOWED_ORIGINS = "ADA_VIEWER_LOCAL_ALLOWED_ORIGINS"
#: The header a program sends the access token in.
HEADER = "X-Ada-Local-Token"
#: The query parameter a launch link carries the token in (swapped for the cookie on arrival).
QUERY = "ada_token"
#: Paths every client may reach: they say nothing and change nothing.
OPEN_PATHS = frozenset({"/healthz", "/readyz"})
#: How long the browser keeps the access cookie. The token is the user's, not the launch's.
COOKIE_MAX_AGE_S = 365 * 24 * 3600

GUARD_MODES = ("auto", "on", "off")


@dataclass(frozen=True)
class LocalAccess:
    """The guard's settings (``Settings.local_access``)."""

    #: Check Host, Origin and (with a token) the token on every request.
    enabled: bool = False
    #: The access token every request must carry; empty means Host and Origin checks only.
    token: str = ""
    #: Origins allowed besides the server's own (``scheme://host:port``, lower case).
    allowed_origins: tuple[str, ...] = field(default_factory=tuple)


def is_loopback(host: str | None) -> bool:
    """Whether ``host`` (an address or a name, no port) is this machine."""
    if not host:
        return False
    name = host.strip().strip("[]").lower()
    if name == "localhost" or name.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(name).is_loopback
    except ValueError:
        return False


def parse_guard_mode(raw: str | None) -> str:
    value = (raw or "").strip().lower() or "auto"
    aliases = {"true": "on", "1": "on", "yes": "on", "false": "off", "0": "off", "no": "off"}
    value = aliases.get(value, value)
    if value not in GUARD_MODES:
        raise ValueError(f"{ENV_GUARD}={raw!r}: expected auto, on or off")
    return value


def normalize_origin(raw: str) -> str:
    """``scheme://host[:port]`` of ``raw``, lower case, with no path; refused if it is not one."""
    u = urlsplit(raw.strip())
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ValueError(f"{ENV_ALLOWED_ORIGINS}: {raw!r} is not an http(s) origin")
    return f"{u.scheme}://{u.netloc}".lower()


def from_env(environ, *, host: str, auth_enabled: bool) -> LocalAccess:
    """The guard's settings from the environment, for a server bound to ``host``."""
    mode = parse_guard_mode(environ.get(ENV_GUARD))
    enabled = mode == "on" or (mode == "auto" and is_loopback(host) and not auth_enabled)
    raw_origins = [o for o in (environ.get(ENV_ALLOWED_ORIGINS) or "").replace(";", ",").split(",") if o.strip()]
    return LocalAccess(
        enabled=enabled,
        token=(environ.get(ENV_TOKEN) or "").strip() if enabled else "",
        allowed_origins=tuple(normalize_origin(o) for o in raw_origins),
    )


def cookie_name(port: int | str | None) -> str:
    return f"ada_local_{port}" if port else "ada_local"


# ── reading a request ─────────────────────────────────────────────────────


def _headers(scope) -> dict[str, str]:
    out: dict[str, str] = {}
    for k, v in scope.get("headers") or ():
        name = k.decode("latin-1").lower()
        value = v.decode("latin-1")
        # Repeated headers: keep them all (a second Host is itself suspicious, see host_name).
        out[name] = f"{out[name]},{value}" if name in out else value
    return out


def split_host(host_header: str) -> tuple[str, str | None]:
    """``(name, port)`` of a ``Host`` header (``[::1]:80`` -> ``("::1", "80")``)."""
    h = host_header.strip()
    if h.startswith("["):
        end = h.find("]")
        if end == -1:
            return h, None
        rest = h[end + 1 :]
        return h[1:end], rest[1:] if rest.startswith(":") else None
    if h.count(":") == 1:
        name, port = h.split(":", 1)
        return name, port
    return h, None


def _origin_ok(origin: str, host_header: str, access: LocalAccess) -> bool:
    origin = origin.strip().lower()
    if origin in access.allowed_origins:
        return True
    if origin == "null" or not origin:
        return False
    u = urlsplit(origin)
    if u.scheme not in ("http", "https") or not is_loopback(u.hostname):
        return False
    # Same origin as the request: the page that sent it was served by this server.
    return u.netloc.lower() == host_header.strip().lower()


def _cookie_token(headers: dict[str, str], name: str) -> str:
    raw = headers.get("cookie")
    if not raw:
        return ""
    jar = SimpleCookie()
    try:
        jar.load(raw)
    except Exception:  # noqa: BLE001 - a malformed cookie header carries no token
        return ""
    morsel = jar.get(name)
    return morsel.value if morsel is not None else ""


def _token_matches(given: str, token: str) -> bool:
    return bool(given) and secrets.compare_digest(given.encode(), token.encode())


@dataclass(frozen=True)
class Verdict:
    ok: bool
    status: int = 200
    reason: str = ""
    #: A launch link's token, valid: answer with the cookie and a redirect to this location.
    redirect_to: str | None = None


def check(scope, access: LocalAccess, port: int | None = None) -> Verdict:
    """What the guard makes of the request ``scope`` (an ASGI http or websocket scope)."""
    path = scope.get("path") or "/"
    if path in OPEN_PATHS:
        return Verdict(True)
    headers = _headers(scope)
    host_header = headers.get("host", "")
    if "," in host_header:
        return Verdict(False, 400, "more than one Host header")
    name, _ = split_host(host_header)
    if not is_loopback(name):
        return Verdict(
            False,
            403,
            f"this local viewer answers only to a loopback host name (127.0.0.1, localhost), not {name!r}",
        )
    origin = headers.get("origin")
    if origin is not None and not _origin_ok(origin, host_header, access):
        return Verdict(False, 403, f"requests from {origin!r} are not accepted by this local viewer")
    is_navigation = headers.get("sec-fetch-mode") == "navigate"
    if headers.get("sec-fetch-site") == "cross-site" and not is_navigation and origin is None:
        return Verdict(False, 403, "cross-site requests are not accepted by this local viewer")
    if not access.token:
        return Verdict(True)

    if _token_matches(headers.get(HEADER.lower(), ""), access.token):
        return Verdict(True)
    if _token_matches(_cookie_token(headers, cookie_name(port)), access.token):
        return Verdict(True)
    query = (scope.get("query_string") or b"").decode("latin-1")
    pairs = parse_qsl(query, keep_blank_values=True)
    given = next((v for k, v in pairs if k == QUERY), "")
    if scope.get("type") == "http" and scope.get("method") in ("GET", "HEAD") and _token_matches(given, access.token):
        rest = urlencode([(k, v) for k, v in pairs if k != QUERY])
        return Verdict(True, redirect_to=path + ("?" + rest if rest else ""))
    return Verdict(
        False,
        401,
        "this local viewer needs its access token: open it from the link `ada view`, `ada desktop` or "
        "show() prints, or send the X-Ada-Local-Token header",
    )


# ── the middleware ────────────────────────────────────────────────────────


def _refusal_page(reason: str) -> bytes:
    return (
        "<!doctype html><meta charset='utf-8'><title>Local viewer</title>"
        "<body style='font-family:sans-serif;max-width:40em;margin:3em auto'>"
        f"<h1>This viewer is private</h1><p>{html.escape(reason)}</p></body>"
    ).encode("utf-8")


class LocalAccessMiddleware:
    """Refuse what :func:`check` refuses; swap a launch link's token for the cookie."""

    def __init__(self, app, access: LocalAccess, port: int | None = None) -> None:
        self.app = app
        self.access = access
        self.port = port

    async def __call__(self, scope, receive, send):
        if scope.get("type") not in ("http", "websocket") or not self.access.enabled:
            return await self.app(scope, receive, send)
        verdict = check(scope, self.access, self.port)
        if verdict.ok and verdict.redirect_to is None:
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            # Refused before the handshake completes: the client sees a 403.
            await send({"type": "websocket.close", "code": 1008})
            return
        if verdict.ok:
            cookie = (
                f"{cookie_name(self.port)}={self.access.token}; Path=/; HttpOnly; SameSite=Strict; "
                f"Max-Age={COOKIE_MAX_AGE_S}"
            )
            await _respond(
                send,
                303,
                b"",
                "text/plain",
                [(b"location", verdict.redirect_to.encode("latin-1")), (b"set-cookie", cookie.encode("latin-1"))],
            )
            return
        wants_page = scope.get("method") == "GET" and not (scope.get("path") or "").startswith("/api")
        if wants_page:
            await _respond(send, verdict.status, _refusal_page(verdict.reason), "text/html; charset=utf-8")
        else:
            body = json.dumps({"detail": verdict.reason}).encode("utf-8")
            await _respond(send, verdict.status, body, "application/json")


async def _respond(send, status: int, body: bytes, content_type: str, extra: Iterable[tuple[bytes, bytes]] = ()):
    headers = [
        (b"content-type", content_type.encode("latin-1")),
        (b"content-length", str(len(body)).encode("latin-1")),
        (b"cache-control", b"no-store"),
        *extra,
    ]
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})
