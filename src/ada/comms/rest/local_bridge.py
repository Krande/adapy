"""The studio's side of the local bridge (``ada client start``): connected clients, their requests,
websocket tickets and pairing. ``routes/local_bridge.py`` serves it; the bridge itself is
``ada.comms.local_bridge``.

WHOSE CLIENT. A client belongs to the user whose ticket opened its socket; every lookup is by
(user, id), so an id alone neither reads nor drives another user's computer. A request names an
action the client advertised and is validated against that action's schema here as well as on the
computer, which also asks its user to approve it.

PAIRING (a device-code flow, for studios with auth on). ``pair/start`` (no auth) gives the bridge a
secret ``device_code`` and a short ``user_code`` it shows; the signed-in user enters the code in the
viewer (``pair/confirm``); the bridge's ``pair/poll`` then receives a credential for that user. The
credential (``adabridge_`` + random) is held here only as a SHA-256 hash, lives
:data:`CREDENTIAL_TTL_S`, and is read-only: :func:`credential_user` (called from
``auth.current_user``) accepts it for GET/HEAD requests and for ``POST /api/local-bridge/ws-ticket``
alone, never as an admin.

ONE PROCESS. All of it lives in this process's memory, as the viewer-control hub does; a restart
drops the clients (they reconnect) and the credentials (the bridge pairs again).
"""

from __future__ import annotations

import asyncio
import hashlib
import secrets
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from typing import Any

from ada.comms.local_bridge.schema import SchemaError, validate

__all__ = [
    "CREDENTIAL_PREFIX",
    "LocalBridgeHub",
    "BridgeError",
    "credential_user",
]

CREDENTIAL_PREFIX = "adabridge_"
CREDENTIAL_TTL_S = 12 * 3600.0
TICKET_TTL_S = 60.0
PAIR_TTL_S = 600.0
PAIR_INTERVAL_S = 2.0
#: Pairings waiting at once (``pair/start`` needs no auth: bound the memory it can take).
MAX_PENDING_PAIRINGS = 500
#: Wrong codes a user may enter per window before ``pair/confirm`` refuses for a while.
MAX_CONFIRM_FAILURES = 10
CONFIRM_WINDOW_S = 600.0
MAX_CLIENTS_PER_USER = 8
REQUESTS_KEPT = 128
MAX_EVENTS_PER_REQUEST = 2000
MAX_MESSAGE_BYTES = 256 * 1024
LONG_POLL_MAX_S = 30.0
#: The user code's alphabet: no 0/O, 1/I/L.
_CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"
#: Request states that will not change any more.
FINAL = frozenset({"done", "error", "rejected", "cancelled", "gone"})
#: Routes a bridge credential may POST to.
CREDENTIAL_POST_PATHS = ("/api/local-bridge/ws-ticket",)


class BridgeError(Exception):
    """A refused request: ``status`` is the HTTP status the route answers."""

    def __init__(self, status: int, detail: Any) -> None:
        super().__init__(str(detail))
        self.status = status
        self.detail = detail


def _hash(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def _user_code() -> str:
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(8))
    return f"{raw[:4]}-{raw[4:]}"


def _norm_code(code: str) -> str:
    return "".join(ch for ch in str(code).upper() if ch.isalnum())


def _viewer_schema(schema: dict) -> dict:
    """The action's schema without ``studio_url``: the bridge fills that in with the studio it is
    connected to, so the viewer neither sends it nor is asked for it."""
    props = dict(schema.get("properties") or {})
    if "studio_url" not in props:
        return schema
    props.pop("studio_url")
    return {**schema, "properties": props, "required": [k for k in schema.get("required") or [] if k != "studio_url"]}


def _viewer_params(params: Any) -> Any:
    return {k: v for k, v in params.items() if k != "studio_url"} if isinstance(params, dict) else params


@dataclass
class _Client:
    client_id: str
    owner: str
    send: Any
    connected_at: float
    last_seen: float
    info: dict = field(default_factory=dict)
    actions: dict[str, dict] = field(default_factory=dict)
    #: Closes the client's websocket (``revoke``).
    close: Any = None

    def public(self) -> dict:
        return {
            "client_id": self.client_id,
            "connected_at": self.connected_at,
            "last_seen": self.last_seen,
            "client": self.info,
            "actions": list(self.actions.values()),
        }


@dataclass
class _Request:
    request_id: str
    owner: str
    client_id: str
    action: str
    params: dict
    created_at: float
    status: str = "sent"
    events: list[dict] = field(default_factory=list)
    result: dict | None = None
    error: str | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def public(self, after: int = 0) -> dict:
        return {
            "request_id": self.request_id,
            "client_id": self.client_id,
            "action": self.action,
            "params": self.params,
            "created_at": self.created_at,
            "status": self.status,
            "final": self.status in FINAL,
            "events": self.events[after:],
            "next": len(self.events),
            "result": self.result,
            "error": self.error,
        }


@dataclass
class _Pairing:
    device_hash: str
    user_code: str
    expires_at: float
    client: dict
    user: Any = None
    collected: bool = False


@dataclass
class _Credential:
    user: Any
    expires_at: float


class LocalBridgeHub:
    """Clients, requests, tickets and pairings, per user. Runs on the API's event loop."""

    def __init__(self, clock=time.time) -> None:
        self._clock = clock
        self._clients: dict[str, _Client] = {}
        self._requests: OrderedDict[str, _Request] = OrderedDict()
        self._tickets: dict[str, tuple[str, float]] = {}
        self._pairings: dict[str, _Pairing] = {}
        self._by_code: dict[str, str] = {}
        self._credentials: dict[str, _Credential] = {}
        self._confirm_failures: dict[str, list[float]] = {}

    # -- tickets ---------------------------------------------------------------------------------

    def mint_ticket(self, owner: str) -> str:
        now = self._clock()
        self._tickets = {t: v for t, v in self._tickets.items() if v[1] > now}
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = (owner, now + TICKET_TTL_S)
        return ticket

    def redeem_ticket(self, ticket: str) -> str | None:
        got = self._tickets.pop(ticket or "", None)
        if got is None or got[1] < self._clock():
            return None
        return got[0]

    # -- clients ---------------------------------------------------------------------------------

    def register(self, owner: str, send: Any, close: Any = None) -> str:
        now = self._clock()
        mine = sorted((c for c in self._clients.values() if c.owner == owner), key=lambda c: c.last_seen)
        while len(mine) >= MAX_CLIENTS_PER_USER:
            self.drop(mine.pop(0).client_id)
        cid = uuid.uuid4().hex[:16]
        self._clients[cid] = _Client(cid, owner, send, now, now, close=close)
        return cid

    def hello(self, owner: str, cid: str, payload: dict) -> bool:
        c = self._mine(owner, cid)
        if c is None:
            return False
        info = payload.get("client") if isinstance(payload.get("client"), dict) else {}
        c.info = {k: info[k] for k in ("host", "platform", "adapy") if isinstance(info.get(k), str)}
        actions: dict[str, dict] = {}
        for a in payload.get("actions") or []:
            if isinstance(a, dict) and isinstance(a.get("name"), str) and isinstance(a.get("params_schema", {}), dict):
                actions[a["name"]] = {
                    "name": a["name"],
                    "title": str(a.get("title") or a["name"]),
                    "description": str(a.get("description") or ""),
                    "params_schema": a.get("params_schema") or {"type": "object"},
                }
        c.actions = actions
        c.last_seen = self._clock()
        return True

    def drop(self, cid: str) -> None:
        c = self._clients.pop(cid, None)
        if c is None:
            return
        for r in self._requests.values():
            if r.client_id == cid and r.status not in FINAL:
                self._finish(r, "gone", error="the local client disconnected")

    def _mine(self, owner: str, cid: str) -> _Client | None:
        c = self._clients.get(cid)
        return c if c is not None and c.owner == owner else None

    def clients(self, owner: str) -> list[dict]:
        mine = [c for c in self._clients.values() if c.owner == owner]
        return [c.public() for c in sorted(mine, key=lambda c: -c.connected_at)]

    # -- requests ----------------------------------------------------------------------------------

    async def submit(self, owner: str, action: str, params: Any, client_id: str | None = None) -> dict:
        mine = [c for c in self._clients.values() if c.owner == owner]
        if client_id:
            mine = [c for c in mine if c.client_id == client_id]
        if not mine:
            raise BridgeError(404, "no local client of yours is connected (run `ada client start`)")
        offering = [c for c in sorted(mine, key=lambda c: -c.connected_at) if action in c.actions]
        if not offering:
            raise BridgeError(404, f"no connected local client of yours offers {action!r}")
        client = offering[0]
        try:
            checked = validate(_viewer_params(params), _viewer_schema(client.actions[action]["params_schema"]))
        except SchemaError as exc:
            raise BridgeError(400, exc.errors) from exc
        rid = uuid.uuid4().hex
        req = _Request(rid, owner, client.client_id, action, checked, self._clock())
        self._requests[rid] = req
        while len(self._requests) > REQUESTS_KEPT:
            self._requests.popitem(last=False)
        from ada.comms.fb_wrap_model_gen import TargetTypeDC
        from ada.comms.viewer_wire import command_message

        try:
            await client.send(
                command_message(
                    rid, {"kind": "run", "action": action, "params": checked}, client_type=TargetTypeDC.SERVER
                )
            )
        except Exception as exc:  # noqa: BLE001 - the socket went away under us
            self.drop(client.client_id)
            raise BridgeError(503, "the local client went away") from exc
        return req.public()

    def _req(self, owner: str, rid: str) -> _Request | None:
        r = self._requests.get(rid)
        return r if r is not None and r.owner == owner else None

    def _finish(self, r: _Request, status: str, *, result: dict | None = None, error: str | None = None) -> None:
        r.status = status
        r.result = result
        r.error = error
        r.changed.set()
        r.changed = asyncio.Event()

    def event(self, owner: str, cid: str, rid: str, payload: dict) -> bool:
        r = self._req(owner, rid)
        if r is None or r.client_id != cid or r.status in FINAL:
            return False
        status = payload.get("status")
        if status in ("awaiting_approval", "running"):
            r.status = status
        ev = {"at": self._clock(), "status": status if isinstance(status, str) else "progress"}
        if isinstance(payload.get("message"), str):
            ev["message"] = payload["message"][:2000]
        if isinstance(payload.get("fraction"), (int, float)):
            ev["fraction"] = float(payload["fraction"])
        if isinstance(payload.get("data"), dict):
            ev["data"] = payload["data"]
        if len(r.events) < MAX_EVENTS_PER_REQUEST:
            r.events.append(ev)
        r.changed.set()
        r.changed = asyncio.Event()
        return True

    def complete(self, owner: str, cid: str, rid: str, payload: dict) -> bool:
        r = self._req(owner, rid)
        if r is None or r.client_id != cid or r.status in FINAL:
            return False
        status = payload.get("status")
        if status not in FINAL:
            status = "done" if payload.get("ok") else "error"
        result = payload.get("result") if isinstance(payload.get("result"), dict) else None
        error = str(payload["error"])[:2000] if payload.get("error") else None
        self._finish(r, status, result=result, error=error)
        return True

    async def cancel(self, owner: str, rid: str) -> dict | None:
        r = self._req(owner, rid)
        if r is None:
            return None
        c = self._clients.get(r.client_id)
        if r.status not in FINAL and c is not None:
            from ada.comms.viewer_wire import command_message

            try:
                await c.send(command_message(rid, {"kind": "cancel"}))
            except Exception:  # noqa: BLE001
                self.drop(c.client_id)
        return r.public()

    async def wait(self, owner: str, rid: str, after: int = 0, wait_s: float = 0.0) -> dict | None:
        """The request with its events from ``after`` on; waits up to ``wait_s`` for something new."""
        r = self._req(owner, rid)
        if r is None:
            return None
        if wait_s > 0 and len(r.events) <= after and r.status not in FINAL:
            try:
                await asyncio.wait_for(r.changed.wait(), timeout=min(wait_s, LONG_POLL_MAX_S))
            except asyncio.TimeoutError:
                pass
        return r.public(max(0, after))

    # -- pairing and credentials -----------------------------------------------------------------

    def pair_start(self, client: dict | None = None) -> dict:
        now = self._clock()
        self._expire_pairings(now)
        if len(self._pairings) >= MAX_PENDING_PAIRINGS:
            raise BridgeError(429, "too many pairings in progress; try again in a few minutes")
        device_code = secrets.token_urlsafe(32)
        code = _user_code()
        while _norm_code(code) in self._by_code:
            code = _user_code()
        h = _hash(device_code)
        info = {k: str(v)[:128] for k, v in (client or {}).items() if k in ("host", "platform")}
        self._pairings[h] = _Pairing(h, code, now + PAIR_TTL_S, info)
        self._by_code[_norm_code(code)] = h
        return {"device_code": device_code, "user_code": code, "expires_s": PAIR_TTL_S, "interval_s": PAIR_INTERVAL_S}

    def _expire_pairings(self, now: float) -> None:
        for h in [h for h, p in self._pairings.items() if p.expires_at < now]:
            p = self._pairings.pop(h)
            self._by_code.pop(_norm_code(p.user_code), None)

    def pair_confirm(self, user: Any, code: str) -> dict:
        now = self._clock()
        self._expire_pairings(now)
        fails = [t for t in self._confirm_failures.get(user.sub, []) if now - t < CONFIRM_WINDOW_S]
        if len(fails) >= MAX_CONFIRM_FAILURES:
            raise BridgeError(429, "too many wrong codes; wait a few minutes")
        h = self._by_code.get(_norm_code(code))
        p = self._pairings.get(h) if h else None
        if p is None or p.user is not None:
            fails.append(now)
            self._confirm_failures[user.sub] = fails
            raise BridgeError(404, "no pairing with that code (expired, already used, or mistyped)")
        p.user = user
        return {"paired": True, "client": p.client}

    def pair_poll(self, device_code: str) -> dict:
        now = self._clock()
        h = _hash(device_code or "")
        p = self._pairings.get(h)
        if p is None or p.expires_at < now:
            self._expire_pairings(now)
            return {"status": "expired"}
        if p.user is None:
            return {"status": "pending"}
        self._pairings.pop(h, None)
        self._by_code.pop(_norm_code(p.user_code), None)
        credential = CREDENTIAL_PREFIX + secrets.token_urlsafe(32)
        self._credentials = {k: v for k, v in self._credentials.items() if v.expires_at > now}
        self._credentials[_hash(credential)] = _Credential(p.user, now + CREDENTIAL_TTL_S)
        who = getattr(p.user, "email", "") or getattr(p.user, "display_name", "") or p.user.sub
        return {"status": "ok", "credential": credential, "expires_s": CREDENTIAL_TTL_S, "user": who}

    def credential_owner(self, credential: str) -> Any:
        c = self._credentials.get(_hash(credential))
        if c is None or c.expires_at < self._clock():
            return None
        return c.user

    async def revoke(self, owner: str) -> int:
        """Forget the caller's pairing credentials and disconnect their clients."""
        gone = [k for k, v in self._credentials.items() if v.user.sub == owner]
        for k in gone:
            self._credentials.pop(k, None)
        for c in [c for c in self._clients.values() if c.owner == owner]:
            self.drop(c.client_id)
            if c.close is not None:
                try:
                    await c.close()
                except Exception:  # noqa: BLE001 - already closed
                    pass
        return len(gone)


def app_hub(app) -> LocalBridgeHub:
    hub = getattr(app.state, "local_bridge_hub", None)
    if hub is None:
        hub = LocalBridgeHub()
        app.state.local_bridge_hub = hub
    return hub


def credential_user(request, token: str):
    """``auth.current_user`` for a bridge credential: the paired user, never an admin, for GET/HEAD
    (and the ws-ticket POST) only. Raises ``HTTPException`` otherwise."""
    from dataclasses import replace

    from fastapi import HTTPException

    user = app_hub(request.app).credential_owner(token)
    if user is None:
        raise HTTPException(status_code=401, detail="bridge credential not recognised (expired? pair again)")
    if request.method not in ("GET", "HEAD") and not request.url.path.endswith(CREDENTIAL_POST_PATHS):
        raise HTTPException(status_code=403, detail="a bridge credential is read-only")
    return replace(user, is_admin=False)
