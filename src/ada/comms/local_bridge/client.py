"""``ada client start``: the bridge between ADA Studio in the browser and this computer.

TRANSPORT. One outbound websocket to the studio's ``/api/local-bridge/ws`` (so no inbound port and
no firewall rule), carrying the same FlatBuffer envelope as viewer control (``ada.comms.viewer_wire``):
the studio sends ``VIEWER_COMMAND`` (a request: ``{"kind": "run", "action", "params"}`` or
``{"kind": "cancel"}``, the request id in ``request_id``); the bridge answers ``VIEWER_ANSWER`` (the
outcome) and reports ``VIEWER_STATE`` -- unasked, its hello (host, actions); with a ``request_id``, a
progress event of that request. A lost socket is reopened with backoff.

AUTH. The socket opens with a single-use ticket from ``POST /api/local-bridge/ws-ticket``, which the
bridge asks for as the user: with ``--token`` / ``ADAPY_API_TOKEN`` (a CLI token) when given, else with
a pairing credential. A studio with auth off (local dev) hands a ticket to anyone, so nothing more is
needed there. Otherwise the bridge pairs: the studio gives it a short code, shown here, which the user
enters in the viewer's "Local bridge" panel while signed in; the bridge then receives a read-only
credential for that user (``adabridge_...``, hours-long, held hashed in the studio's memory). It is
kept in the OS keyring when ``keyring`` is installed, otherwise only in memory. No token is printed,
logged or written to a file.

ACTIONS. Only those installed packages register (:mod:`.actions`), with the params validated against
the action's schema; each request is shown here and needs a "y" unless ``--auto-approve`` names it.
A directory a request names is confined to the work root (``--work-root``; see :mod:`.actions`).
"""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import platform
import socket
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .actions import (
    ActionCancelled,
    ActionContext,
    ActionError,
    LocalAction,
    prepare_params,
)
from .actions import work_root as default_work_root
from .schema import SchemaError

__all__ = ["BridgeClient", "CredentialStore", "StateFile", "studio_ws_url"]

KEYRING_SERVICE = "ada-local-bridge"
#: Longest a request waits for the user's y/n before it is refused.
APPROVE_TIMEOUT_S = 300.0
HEARTBEAT_S = 5.0
#: A state file not touched for this long belongs to a bridge that is gone.
STALE_S = 20.0


class AuthRequired(RuntimeError):
    """The studio wants a user: pair (or pass a token)."""


class PairingFailed(RuntimeError):
    pass


# â”€â”€ small helpers â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


def normalise_studio(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    if url and "://" not in url:
        url = f"https://{url}"
    return url


def studio_ws_url(studio: str, path: str, ticket: str) -> str:
    from urllib.parse import quote

    base = (
        studio.replace("https://", "wss://", 1)
        if studio.startswith("https://")
        else studio.replace("http://", "ws://", 1)
    )
    return f"{base}{path}?ticket={quote(ticket)}"


def http_json(
    method: str, url: str, body: Any = None, headers: dict | None = None, timeout: float = 30
) -> tuple[int, Any]:
    """``(status, parsed JSON body or {})``; a connection failure raises ``OSError``."""
    data = None if body is None else json.dumps(body).encode()
    hdrs = {"Accept": "application/json", **(headers or {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, method=method, headers=hdrs)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 - the studio's URL
            status, raw = resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        status, raw = exc.code, exc.read()
    try:
        return status, json.loads(raw) if raw else {}
    except ValueError:
        return status, {}


class CredentialStore:
    """The pairing credential, per studio, in the OS keyring; in memory only without ``keyring``."""

    def __init__(self, use_keyring: bool = True) -> None:
        self._mem: dict[str, str] = {}
        self._kr = None
        if use_keyring:
            try:
                import keyring  # type: ignore[import-not-found]

                self._kr = keyring
            except Exception:  # noqa: BLE001 - optional
                self._kr = None

    @property
    def persistent(self) -> bool:
        return self._kr is not None

    def get(self, studio: str) -> str | None:
        if studio in self._mem:
            return self._mem[studio]
        if self._kr is not None:
            try:
                return self._kr.get_password(KEYRING_SERVICE, studio)
            except Exception:  # noqa: BLE001
                return None
        return None

    def set(self, studio: str, credential: str) -> None:
        self._mem[studio] = credential
        if self._kr is not None:
            try:
                self._kr.set_password(KEYRING_SERVICE, studio, credential)
            except Exception:  # noqa: BLE001
                pass

    def delete(self, studio: str) -> None:
        self._mem.pop(studio, None)
        if self._kr is not None:
            try:
                self._kr.delete_password(KEYRING_SERVICE, studio)
            except Exception:  # noqa: BLE001
                pass


def state_dir() -> pathlib.Path:
    env = os.environ.get("ADA_LOCAL_BRIDGE_HOME")
    return pathlib.Path(env) if env else pathlib.Path.home() / ".ada" / "local-bridge"


@dataclass
class StateFile:
    """``state.json`` (pid, studio, started_at, heartbeat; never a token) and the ``stop`` marker
    ``ada client stop`` drops for the running bridge."""

    root: pathlib.Path = field(default_factory=state_dir)

    @property
    def path(self) -> pathlib.Path:
        return self.root / "state.json"

    @property
    def stop_path(self) -> pathlib.Path:
        return self.root / "stop"

    def write(self, info: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({**info, "heartbeat": time.time()}), encoding="utf-8")
        os.replace(tmp, self.path)

    def read(self) -> dict | None:
        try:
            info = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        info["alive"] = time.time() - float(info.get("heartbeat") or 0) < STALE_S
        return info

    def clear(self) -> None:
        for p in (self.path, self.stop_path):
            try:
                p.unlink()
            except OSError:
                pass

    def request_stop(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.stop_path.write_text(str(time.time()), encoding="utf-8")

    def stop_requested(self) -> bool:
        return self.stop_path.exists()


class _StdinLines:
    """One reader thread for stdin, so a prompt that timed out does not eat the next answer."""

    def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
        self.queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._loop = loop
        threading.Thread(target=self._read, daemon=True, name="ada-bridge-stdin").start()

    def _read(self) -> None:
        for line in sys.stdin:
            self._loop.call_soon_threadsafe(self.queue.put_nowait, line.strip())
        self._loop.call_soon_threadsafe(self.queue.put_nowait, None)


# â”€â”€ the bridge â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€


ConfirmFn = Callable[[str, str, dict], Awaitable[bool]]


class BridgeClient:
    """One bridge: connect (pairing first when the studio wants a user), serve requests, reconnect."""

    def __init__(
        self,
        studio_url: str,
        actions: dict[str, LocalAction],
        *,
        token: str | None = None,
        auto_approve: set[str] | frozenset[str] = frozenset(),
        confirm: ConfirmFn | None = None,
        out: Callable[[str], None] = print,
        credentials: CredentialStore | None = None,
        state: StateFile | None = None,
        approve_timeout_s: float = APPROVE_TIMEOUT_S,
        reconnect: bool = True,
        work_root: str | os.PathLike | None = None,
    ) -> None:
        self.studio = normalise_studio(studio_url)
        self.actions = actions
        self._token = token or None
        self.auto_approve = set(auto_approve)
        self._confirm = confirm
        self.out = out
        self.credentials = credentials or CredentialStore()
        self.state = state
        self.approve_timeout_s = approve_timeout_s
        self.reconnect = reconnect
        #: Where a request's directory params may point (``actions.work_root``; None: the default).
        self.work_root = default_work_root(work_root)
        self.stopping = asyncio.Event()
        self._running: dict[str, threading.Event] = {}
        self._prompt_lock = asyncio.Lock()
        self._stdin: _StdinLines | None = None
        self._send_lock = asyncio.Lock()
        self._ws: Any = None
        self._tasks: set[asyncio.Task] = set()
        self.connected = asyncio.Event()

    # -- auth ------------------------------------------------------------------------------------

    def _bearer(self) -> str | None:
        return self._token or self.credentials.get(self.studio)

    def auth_headers(self) -> dict:
        b = self._bearer()
        return {"Authorization": f"Bearer {b}"} if b else {}

    def _hello(self) -> dict:
        try:
            from importlib.metadata import version

            adapy = version("ada-py")
        except Exception:  # noqa: BLE001
            adapy = "unknown"
        return {
            "kind": "hello",
            "client": {
                "host": socket.gethostname()[:128],
                "platform": f"{platform.system()} {platform.release()}"[:128],
                "adapy": adapy,
                "pid": os.getpid(),
            },
            "actions": [a.public() for a in self.actions.values()],
        }

    async def _ticket(self) -> dict:
        status, body = await asyncio.to_thread(
            http_json,
            "POST",
            f"{self.studio}/api/local-bridge/ws-ticket",
            {"client": self._hello()["client"]},
            self.auth_headers(),
        )
        if status == 200 and isinstance(body, dict) and body.get("ticket"):
            return body
        if status in (401, 403):
            raise AuthRequired(str(body.get("detail") if isinstance(body, dict) else body))
        raise ConnectionError(f"ws-ticket: HTTP {status}: {body.get('detail') if isinstance(body, dict) else body}")

    async def pair(self, poll_s: float | None = None) -> None:
        """The pairing flow: show a code, wait for the user to enter it in the viewer."""
        status, body = await asyncio.to_thread(
            http_json, "POST", f"{self.studio}/api/local-bridge/pair/start", {"client": self._hello()["client"]}
        )
        if status != 200:
            raise PairingFailed(
                f"pairing could not start (HTTP {status}): {body.get('detail', '') if isinstance(body, dict) else ''}"
            )
        device_code, user_code = body["device_code"], body["user_code"]
        interval = float(poll_s if poll_s is not None else body.get("interval_s", 2))
        self.out("")
        self.out(f"  Pair this computer: in ADA Studio ({self.studio}), open Local bridge and enter the code")
        self.out(f"      {user_code}")
        self.out(f"  (expires in {int(body.get('expires_s', 600)) // 60} min)")
        self.out("")
        deadline = time.monotonic() + float(body.get("expires_s", 600))
        while time.monotonic() < deadline and not self.stopping.is_set():
            await asyncio.sleep(interval)
            status, got = await asyncio.to_thread(
                http_json, "POST", f"{self.studio}/api/local-bridge/pair/poll", {"device_code": device_code}
            )
            if status == 200 and got.get("status") == "ok" and got.get("credential"):
                self.credentials.set(self.studio, got["credential"])
                who = got.get("user") or "you"
                where = (
                    "kept in the OS keyring"
                    if self.credentials.persistent
                    else "kept in memory only (install keyring to keep it)"
                )
                self.out(f"Paired as {who}; the credential is {where}.")
                return
            if status != 200 or got.get("status") in ("expired", "denied"):
                raise PairingFailed(f"pairing {got.get('status', f'failed (HTTP {status})')}")
        raise PairingFailed("pairing expired")

    async def _connect_ticket(self) -> dict:
        try:
            return await self._ticket()
        except AuthRequired:
            if self._token:
                raise PairingFailed("the studio refused the token (expired or revoked?)")
            self.credentials.delete(self.studio)
            await self.pair()
            return await self._ticket()

    # -- the socket ------------------------------------------------------------------------------

    async def _send(self, data: bytes) -> None:
        async with self._send_lock:
            if self._ws is not None:
                await self._ws.send(data)

    async def _event(self, request_id: str, event: dict) -> None:
        from ada.comms.fb_wrap_model_gen import CommandTypeDC, TargetTypeDC
        from ada.comms.viewer_wire import _message

        await self._send(
            _message(
                CommandTypeDC.VIEWER_STATE,
                {"kind": "event", **event},
                request_id=request_id,
                target_group=TargetTypeDC.SERVER,
                client_type=TargetTypeDC.LOCAL,
            )
        )

    async def _answer(self, request_id: str, outcome: dict) -> None:
        from ada.comms.fb_wrap_model_gen import CommandTypeDC, TargetTypeDC
        from ada.comms.viewer_wire import _message

        await self._send(
            _message(
                CommandTypeDC.VIEWER_ANSWER,
                outcome,
                request_id=request_id,
                target_group=TargetTypeDC.SERVER,
                client_type=TargetTypeDC.LOCAL,
            )
        )

    async def run(self) -> int:
        """Connect and serve until stopped. 0 on a clean stop, 1 when pairing/auth failed."""
        try:
            import websockets
        except ImportError:
            self.out("ada client needs the 'websockets' package (pip install websockets).")
            return 1
        backoff = 1.0
        watcher = asyncio.create_task(self._watch_state())
        try:
            while not self.stopping.is_set():
                try:
                    ticket = await self._connect_ticket()
                    url = studio_ws_url(self.studio, ticket.get("path", "/api/local-bridge/ws"), ticket["ticket"])
                    async with websockets.connect(url, max_size=2**22) as ws:
                        backoff = 1.0
                        await self._serve(ws)
                except PairingFailed as exc:
                    self.out(f"Not connected: {exc}")
                    return 1
                except (OSError, ConnectionError) as exc:
                    self.out(f"Studio not reachable ({exc}); retrying in {int(backoff)} s")
                except Exception as exc:  # noqa: BLE001 - websockets' closed-connection errors, etc.
                    if self.stopping.is_set():
                        break
                    self.out(f"Disconnected ({type(exc).__name__}: {exc}); reconnecting in {int(backoff)} s")
                self._ws = None
                self.connected.clear()
                if not self.reconnect or self.stopping.is_set():
                    break
                try:
                    await asyncio.wait_for(self.stopping.wait(), timeout=backoff)
                except asyncio.TimeoutError:
                    pass
                backoff = min(backoff * 2, 30.0)
            return 0
        finally:
            watcher.cancel()
            for ev in self._running.values():
                ev.set()
            if self.state is not None:
                self.state.clear()

    async def _serve(self, ws) -> None:
        from ada.comms.fb_wrap_model_gen import CommandTypeDC, TargetTypeDC
        from ada.comms.viewer_wire import _message, payload_of, read

        self._ws = ws
        await self._send(
            _message(
                CommandTypeDC.VIEWER_STATE,
                self._hello(),
                target_group=TargetTypeDC.SERVER,
                client_type=TargetTypeDC.LOCAL,
            )
        )
        self.connected.set()
        names = ", ".join(sorted(self.actions)) or "none installed"
        self.out(f"Connected to {self.studio}. Actions: {names}. Ctrl+C or `ada client stop` to stop.")
        stop_wait = asyncio.create_task(self.stopping.wait())
        try:
            while True:
                recv = asyncio.create_task(ws.recv())
                done, _ = await asyncio.wait({recv, stop_wait}, return_when=asyncio.FIRST_COMPLETED)
                if stop_wait in done:
                    recv.cancel()
                    await ws.close()
                    return
                data = recv.result()
                if not isinstance(data, (bytes, bytearray)):
                    continue
                try:
                    msg = read(bytes(data))
                except Exception:  # noqa: BLE001
                    continue
                if msg.command_type != CommandTypeDC.VIEWER_COMMAND or not msg.request_id:
                    continue
                payload = payload_of(msg) or {}
                if payload.get("kind") == "cancel":
                    ev = self._running.get(msg.request_id)
                    if ev is not None:
                        ev.set()
                        self.out(f"[{msg.request_id[:8]}] cancel requested from the studio")
                elif payload.get("kind") == "run":
                    t = asyncio.create_task(self._handle(msg.request_id, payload))
                    self._tasks.add(t)
                    t.add_done_callback(self._tasks.discard)
        finally:
            stop_wait.cancel()

    async def _watch_state(self) -> None:
        if self.state is None:
            return
        info = {"pid": os.getpid(), "studio": self.studio, "started_at": time.time()}
        last = 0.0
        while True:
            if self.state.stop_requested():
                self.out("Stop requested (ada client stop).")
                self.stopping.set()
                return
            now = time.monotonic()
            if now - last >= HEARTBEAT_S:
                self.state.write({**info, "connected": self.connected.is_set()})
                last = now
            await asyncio.sleep(1.0)

    # -- one request ------------------------------------------------------------------------------

    async def _ask(self, request_id: str, action: str, params: dict) -> bool:
        if self._confirm is not None:
            return await self._confirm(request_id, action, params)
        async with self._prompt_lock:
            if self._stdin is None:
                self._stdin = _StdinLines(asyncio.get_running_loop())
            while not self._stdin.queue.empty():
                self._stdin.queue.get_nowait()
            self.out(f"  Approve {action}? [y/N] (auto-refused in {int(self.approve_timeout_s)} s)")
            try:
                line = await asyncio.wait_for(self._stdin.queue.get(), timeout=self.approve_timeout_s)
            except asyncio.TimeoutError:
                self.out("  no answer: refused")
                return False
            return (line or "").lower() in ("y", "yes")

    async def _handle(self, request_id: str, payload: dict) -> None:
        tag = f"[{request_id[:8]}]"
        name = str(payload.get("action") or "")
        action = self.actions.get(name)
        if action is None:
            self.out(f"{tag} refused: {name!r} is not an installed local action")
            await self._answer(request_id, {"ok": False, "status": "error", "error": f"unknown action {name!r}"})
            return
        try:
            params = prepare_params(action, payload.get("params") or {}, self.studio, self.work_root)
        except SchemaError as exc:
            self.out(f"{tag} refused {name}: invalid params: {exc}")
            await self._answer(request_id, {"ok": False, "status": "error", "error": f"invalid params: {exc}"})
            return
        self.out(f"{tag} Request: {action.title} ({name})")
        for k, v in params.items():
            self.out(f"      {k} = {v!r}")
        if name in self.auto_approve:
            self.out("      auto-approved (--auto-approve)")
        else:
            await self._event(
                request_id, {"status": "awaiting_approval", "message": "Waiting for approval in the terminal"}
            )
            if not await self._ask(request_id, name, params):
                await self._answer(
                    request_id, {"ok": False, "status": "rejected", "error": "refused on the local computer"}
                )
                return
        cancel = threading.Event()
        self._running[request_id] = cancel
        loop = asyncio.get_running_loop()

        def emit(event: dict) -> None:
            self.out(f"{tag} {event.get('message', '')}")
            asyncio.run_coroutine_threadsafe(self._event(request_id, event), loop)

        ctx = ActionContext(
            request_id=request_id,
            studio_url=self.studio,
            _emit=emit,
            _log=lambda m: self.out(f"{tag} {m}"),
            _auth_headers=self.auth_headers,
            _cancel=cancel,
        )
        await self._event(request_id, {"status": "running", "message": f"Running {action.title}"})
        try:
            result = await asyncio.to_thread(action.run, params, ctx)
            result = json.loads(json.dumps(result if result is not None else {}, default=str))
            if not isinstance(result, dict):
                result = {"value": result}
            self.out(f"{tag} done{': ' + str(result['output_path']) if result.get('output_path') else ''}")
            outcome = {"ok": True, "status": "done", "result": result}
        except ActionCancelled:
            self.out(f"{tag} cancelled")
            outcome = {"ok": False, "status": "cancelled", "error": "cancelled"}
        except ActionError as exc:
            self.out(f"{tag} failed: {exc}")
            outcome = {"ok": False, "status": "error", "error": str(exc)[:2000]}
        except Exception as exc:  # noqa: BLE001 - the action's own failure, reported
            self.out(f"{tag} failed:\n{traceback.format_exc()}")
            outcome = {"ok": False, "status": "error", "error": f"{type(exc).__name__}: {exc}"[:2000]}
        finally:
            self._running.pop(request_id, None)
        await self._answer(request_id, outcome)
