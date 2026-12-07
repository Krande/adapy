"""``/api/local-bridge/...``: the browser's side of the local bridge, and the bridge's own legs.

The hub, pairing and who may reach whose computer are in :mod:`..local_bridge`; the bridge is
``ada client start`` (``ada.comms.local_bridge.client``). Every route is the CALLER's: clients and
requests are looked up by (user, id).

Viewer side (authenticated):

* ``GET  /local-bridge/clients``                 -- the caller's connected computers and their actions
* ``POST /local-bridge/requests``                -- ``{action, params, client_id?}``: run an action
* ``GET  /local-bridge/requests/{id}?after=&wait_s=`` -- its status and events (long-poll)
* ``POST /local-bridge/requests/{id}/cancel``
* ``POST /local-bridge/pair/confirm``            -- ``{code}``: pair the bridge showing that code
* ``POST /local-bridge/revoke``                  -- forget the caller's pairings, disconnect clients

Bridge side:

* ``POST /local-bridge/ws-ticket``   (authenticated: a CLI token, a pairing credential, or nothing on a
  studio with auth off) -- a single-use ticket for the socket
* ``POST /api/local-bridge/pair/start``, ``POST /api/local-bridge/pair/poll`` (no auth: the device-code
  flow; the poll's answer carries the credential once the user confirmed)
* ``GET  /api/local-bridge/ws?ticket=`` -- the bridge's websocket (``ada.comms.viewer_wire`` envelope)
"""

from __future__ import annotations

import asyncio

from fastapi import (
    APIRouter,
    Depends,
    HTTPException,
    Request,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.responses import JSONResponse

from ada.config import logger

from .. import auth as auth_module
from ..auth import User
from ..local_bridge import (
    MAX_MESSAGE_BYTES,
    TICKET_TTL_S,
    BridgeError,
    LocalBridgeHub,
    app_hub,
)

router = APIRouter()


def bridge_hub(request: Request) -> LocalBridgeHub:
    return app_hub(request.app)


async def _body(request: Request) -> dict:
    try:
        body = await request.json()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="the body must be JSON") from exc
    if body is None:
        return {}
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="the body must be a JSON object")
    return body


def _http(exc: BridgeError) -> HTTPException:
    return HTTPException(status_code=exc.status, detail=exc.detail)


# ── viewer side ──────────────────────────────────────────────────────────────────────────────────


@router.get("/local-bridge/clients")
async def api_bridge_clients(
    hub: LocalBridgeHub = Depends(bridge_hub), user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    """``{clients: [{client_id, connected_at, last_seen, client: {host, platform, adapy}, actions:
    [{name, title, description, params_schema}]}]}``, the newest first."""
    return JSONResponse({"clients": hub.clients(user.sub)})


@router.post("/local-bridge/requests")
async def api_bridge_request(
    request: Request, hub: LocalBridgeHub = Depends(bridge_hub), user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    """Ask the caller's computer to run ``action`` with ``params`` (validated against the action's
    schema; ``studio_url`` is the bridge's to fill in). 404 when no connected client offers it."""
    body = await _body(request)
    action = body.get("action")
    if not isinstance(action, str) or not action:
        raise HTTPException(status_code=400, detail="'action' is required")
    client_id = body.get("client_id")
    try:
        out = await hub.submit(
            user.sub, action, body.get("params") or {}, client_id if isinstance(client_id, str) else None
        )
    except BridgeError as exc:
        raise _http(exc) from exc
    return JSONResponse(out)


@router.get("/local-bridge/requests/{request_id}")
async def api_bridge_request_status(
    request_id: str,
    after: int = 0,
    wait_s: float = 0.0,
    hub: LocalBridgeHub = Depends(bridge_hub),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    """``{status, final, events (from ``after``), next, result, error, ...}``; with ``wait_s`` waits
    (at most 30 s) for a new event or the end."""
    out = await hub.wait(user.sub, request_id, after, max(0.0, wait_s))
    if out is None:
        raise HTTPException(status_code=404, detail=f"no request {request_id!r} of yours")
    return JSONResponse(out)


@router.post("/local-bridge/requests/{request_id}/cancel")
async def api_bridge_request_cancel(
    request_id: str, hub: LocalBridgeHub = Depends(bridge_hub), user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    out = await hub.cancel(user.sub, request_id)
    if out is None:
        raise HTTPException(status_code=404, detail=f"no request {request_id!r} of yours")
    return JSONResponse(out)


@router.post("/local-bridge/pair/confirm")
async def api_bridge_pair_confirm(
    request: Request, hub: LocalBridgeHub = Depends(bridge_hub), user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    body = await _body(request)
    code = body.get("code")
    if not isinstance(code, str) or not code.strip():
        raise HTTPException(status_code=400, detail="'code' is required")
    try:
        return JSONResponse(hub.pair_confirm(user, code))
    except BridgeError as exc:
        raise _http(exc) from exc


@router.post("/local-bridge/revoke")
async def api_bridge_revoke(
    hub: LocalBridgeHub = Depends(bridge_hub), user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    return JSONResponse({"revoked": await hub.revoke(user.sub)})


# ── bridge side ──────────────────────────────────────────────────────────────────────────────────


@router.post("/local-bridge/ws-ticket")
async def api_bridge_ws_ticket(
    hub: LocalBridgeHub = Depends(bridge_hub), user: User = Depends(auth_module.current_user)
) -> JSONResponse:
    """A single-use ticket for ``/api/local-bridge/ws``: ``{ticket, expires_s, path}``."""
    return JSONResponse(
        {"ticket": hub.mint_ticket(user.sub), "expires_s": TICKET_TTL_S, "path": "/api/local-bridge/ws"}
    )


#: Outside the authenticated ``/api`` router: pairing has no user yet, and the socket's ticket is its
#: credential. Included on the app itself (``create_app``).
public_router = APIRouter()

WS_CLOSE_TICKET = 4403
WS_CLOSE_REVOKED = 4401


@public_router.post("/api/local-bridge/pair/start")
async def api_bridge_pair_start(request: Request) -> JSONResponse:
    """``{device_code, user_code, expires_s, interval_s}``: the bridge keeps ``device_code`` to
    itself and shows ``user_code``, which the user enters in the viewer."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    client = body.get("client") if isinstance(body, dict) and isinstance(body.get("client"), dict) else {}
    try:
        return JSONResponse(app_hub(request.app).pair_start(client))
    except BridgeError as exc:
        raise _http(exc) from exc


@public_router.post("/api/local-bridge/pair/poll")
async def api_bridge_pair_poll(request: Request) -> JSONResponse:
    """``{status: pending | expired}``, or ``{status: ok, credential, expires_s, user}`` once."""
    try:
        body = await request.json()
    except ValueError:
        body = {}
    code = body.get("device_code") if isinstance(body, dict) else None
    if not isinstance(code, str) or not code:
        raise HTTPException(status_code=400, detail="'device_code' is required")
    return JSONResponse(app_hub(request.app).pair_poll(code))


@public_router.websocket("/api/local-bridge/ws")
async def api_bridge_ws(websocket: WebSocket, ticket: str = "") -> None:
    """A local bridge's session: requests down as ``VIEWER_COMMAND``; its hello and progress up as
    ``VIEWER_STATE``, outcomes as ``VIEWER_ANSWER``. The client is the ticket's user's."""
    from ada.comms.fb_wrap_model_gen import CommandTypeDC
    from ada.comms.viewer_wire import payload_of, read

    hub = app_hub(websocket.app)
    owner = hub.redeem_ticket(ticket)
    if owner is None:
        await websocket.close(code=WS_CLOSE_TICKET)
        return
    await websocket.accept()
    lock = asyncio.Lock()

    async def send(data: bytes) -> None:
        async with lock:
            await websocket.send_bytes(data)

    async def close() -> None:
        await websocket.close(code=WS_CLOSE_REVOKED)

    cid = hub.register(owner, send, close)
    try:
        while True:
            data = await websocket.receive_bytes()
            if len(data) > MAX_MESSAGE_BYTES:
                continue
            try:
                msg = read(data)
            except Exception:  # noqa: BLE001 - not a message: ignored
                logger.debug("local bridge ws: an unreadable message from %s", cid)
                continue
            payload = payload_of(msg)
            if not isinstance(payload, dict):
                continue
            if msg.command_type == CommandTypeDC.VIEWER_ANSWER and msg.request_id:
                hub.complete(owner, cid, msg.request_id, payload)
            elif msg.command_type == CommandTypeDC.VIEWER_STATE:
                if msg.request_id:
                    hub.event(owner, cid, msg.request_id, payload)
                elif payload.get("kind") == "hello":
                    hub.hello(owner, cid, payload)
    except WebSocketDisconnect:
        pass
    finally:
        hub.drop(cid)
