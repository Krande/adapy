"""Failures of the server itself: a route that raised, a 5xx answer, the death of a server.

What is kept is an ALLOW-LIST of fields (:class:`Failure`) and nothing else: the kind, the route's
template and method, the status, the exception's type, this package's own frames (module and
function), the version, when, how often, and how many users. Never kept, logged or posted: who met
it, a path's values, a query, a file name, a body, or the exception's message. Code that is not of
``ada`` (a plugin's) is ``plugin route`` or ``plugin``, never its name.

:class:`FailureWatch` is the ASGI layer that sees every request; :class:`FailureRecorder` counts
equal failures in memory and one background task writes them, so recording never delays or breaks
an answer. The stores (Postgres, or a small file without a database) are in
:mod:`ada.comms.rest.failure_store`.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import pathlib
import secrets
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timezone

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

import ada
from ada.config import logger

from .audit_issue import fingerprint

ROUTE_ERROR = "route_error"
SERVER_DEATH = "server_death"
SERVER_RESTARTED = "server_restarted"
OVER_CAP = "over_cap"

PLUGIN_ROUTE = "plugin route"
PLUGIN = "plugin"
#: The route of a failure that happened before any route was chosen (in a middleware).
NO_ROUTE = "(no route)"

#: Different failures that may wait in memory to be written; what is over it is counted.
QUEUE_MAX = 200
FRAMES_MAX = 12
#: User ids held in memory per day, over all failures; further users are not counted.
USER_IDS_MAX = 20_000
#: The writer's pause between two writes, and its longest wait while the store is away.
WRITE_EVERY_S = 1.0
WRITE_BACKOFF_MAX_S = 60.0

#: Asked by probes; "not ready" is their normal answer while the server starts.
_PROBES = frozenset({"/healthz", "/readyz"})
_METHODS = frozenset({"GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"})
#: Libraries whose exception types may be named. Any other type is named by its nearest base here.
_PUBLIC_LIBRARIES = frozenset(
    {"asyncpg", "fastapi", "httpx", "nats", "numpy", "obstore", "pydantic", "pydantic_core", "starlette"}
)
_ADA_DIR = str(pathlib.Path(ada.__file__).resolve().parent) + os.sep

# What this module leaves on a request's ASGI scope, for the request's lifetime only.
_SCOPE_RAISED = "ada.failure.raised"
_SCOPE_ERROR_ID = "ada.failure.error_id"
_SCOPE_USER = "ada.failure.user"


@dataclass
class Failure:
    """One failure, or several equal ones: everything that is ever stored about it."""

    fp: str
    kind: str
    route: str | None = None
    method: str | None = None
    status: int | None = None
    exc_type: str | None = None
    frames: list[str] = field(default_factory=list)
    version: str | None = None
    #: False: listed for an admin, never posted to the tracker.
    post: bool = True
    count: int = 1
    #: How many users not yet counted for this failure today.
    users: int = 0
    first_seen: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    last_seen: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    instance: str | None = None
    rss_kb: int | None = None
    in_flight: dict[str, int] | None = None
    #: Not posted before then: it may be taken back.
    settle_at: datetime | None = None


def failure_fp(
    kind: str,
    *,
    route: str | None = None,
    method: str | None = None,
    status: int | None = None,
    exc_type: str | None = None,
    frames: list[str] | None = None,
) -> str:
    """The audit rows' fingerprint of a failure. The route goes in a field that is taken as it is:
    in the message, two routes would both read ``<path>``."""
    return fingerprint(
        source_ext=kind,
        target_format=f"{method or ''} {route or ''} {status or ''}",
        error_msg=exc_type,
        traceback=frames[-1] if frames else None,
    )


def server_version() -> str | None:
    try:
        return str(ada.__version__)
    except Exception:  # noqa: BLE001 - a build without version metadata
        return None


# ── What may be named ───────────────────────────────────────────────


def _is_ada_code(module: str | None, filename: str | None) -> bool:
    """Whether code is this package's own: by its module's name AND by where its file is."""
    if not module or module.split(".", 1)[0] != "ada" or not filename:
        return False
    return os.path.realpath(filename).startswith(_ADA_DIR)


def _own_endpoint(endpoint) -> str | None:
    """``module:function`` of a route's endpoint when it is this package's, else ``None``."""
    code = getattr(endpoint, "__code__", None)
    if code is None or not _is_ada_code(getattr(endpoint, "__module__", None), code.co_filename):
        return None
    return f"{endpoint.__module__}:{endpoint.__name__}"


def route_label(scope) -> str:
    """The template of the route a request was given to (``/x/{key:path}``), never its path."""
    route, endpoint = scope.get("route"), scope.get("endpoint")
    if route is None and endpoint is None:
        return NO_ROUTE
    path = getattr(route, "path", None)
    if not isinstance(path, str) or _own_endpoint(inspect.unwrap(endpoint) if endpoint else None) is None:
        return PLUGIN_ROUTE
    return path


def method_label(scope) -> str:
    method = scope.get("method")
    return method if method in _METHODS else "OTHER"


def public_type(exc: BaseException) -> str:
    """The exception's type, or its nearest base that is a builtin, the standard library's, a
    known library's or this package's own."""
    for cls in type(exc).__mro__:
        module = cls.__module__
        top = module.split(".", 1)[0]
        if top == "builtins":
            return cls.__name__
        if top == "ada":
            source = getattr(sys.modules.get(module), "__file__", None)
            if _is_ada_code(module, source):
                return f"{module}.{cls.__name__}"
        elif top in sys.stdlib_module_names or top in _PUBLIC_LIBRARIES:
            return f"{module}.{cls.__name__}"
    return "Exception"


def plugin_packages() -> frozenset[str]:
    """Top-level packages of the plugins this server loads, so their frames are told as
    ``plugin``; the frames of any other package are left out."""
    from importlib.metadata import entry_points

    from .plugin_registry import plugin_entry_point_group

    names = {m.strip() for m in os.environ.get("ADA_WORKER_PRELOAD", "").split(",") if m.strip()}
    try:
        names |= {ep.module for ep in entry_points(group=plugin_entry_point_group())}
    except Exception:  # noqa: BLE001 - only the "plugin" marks are lost
        logger.debug("failures: could not read the plugin entry points", exc_info=True)
    return frozenset(n.split(".", 1)[0] for n in names) - {"ada"}


def own_frames(exc: BaseException, plugins: frozenset[str] = frozenset()) -> list[str]:
    """``module:function`` of this package's frames in the exception's traceback, outermost first;
    a run of a plugin's frames is one ``plugin``. No line, no file name, no value."""
    out: list[str] = []
    tb = exc.__traceback__
    while tb is not None:
        code, module = tb.tb_frame.f_code, tb.tb_frame.f_globals.get("__name__")
        tb = tb.tb_next
        if _is_ada_code(module, code.co_filename):
            if module == __name__ or (module, code.co_name) == ("ada.comms.rest.app", "__call__"):
                continue
            out.append(f"{module}:{code.co_name}")
        elif module and module.split(".", 1)[0] in plugins and out[-1:] != [PLUGIN]:
            out.append(PLUGIN)
    return out[-FRAMES_MAX:]


# ── Counting ────────────────────────────────────────────────────────


class FailureRecorder:
    """Counts failures in memory until they are written. Everything here runs on the event loop.

    The ids of the users who met a failure are held in this object only, for the current day, to
    count how many different ones there were; :meth:`note` turns them into a number at once."""

    def __init__(self) -> None:
        self.version = server_version()
        self.plugins: frozenset[str] = frozenset()
        self._waiting: dict[str, Failure] = {}
        self._over_cap = 0
        self._wake = asyncio.Event()
        self._users: dict[str, set[str]] = {}
        self._users_held = 0
        self._users_day: date | None = None

    def note(self, failure: Failure, user: str | None = None) -> None:
        failure.version = failure.version or self.version
        self._wake.set()
        waiting = self._waiting.get(failure.fp)
        if waiting is None and len(self._waiting) >= QUEUE_MAX:
            self._over_cap += failure.count
            return
        failure.users += self._new_user(failure.fp, user)
        self._merge(failure)

    def _merge(self, f: Failure) -> None:
        old = self._waiting.get(f.fp)
        if old is None:
            self._waiting[f.fp] = f
            return
        latest = f if f.last_seen >= old.last_seen else old
        self._waiting[f.fp] = replace(
            latest,
            count=old.count + f.count,
            users=old.users + f.users,
            first_seen=min(old.first_seen, f.first_seen),
        )

    def _new_user(self, fp: str, user: str | None) -> int:
        self.forget_old_users()
        if not user or self._users_held >= USER_IDS_MAX:
            return 0
        known = self._users.setdefault(fp, set())
        if user in known:
            return 0
        known.add(user)
        self._users_held += 1
        return 1

    def forget_old_users(self) -> None:
        """Drop the ids of an earlier day. Called for each failure, and by the heartbeat."""
        today = datetime.now(timezone.utc).date()
        if today != self._users_day:
            self._users, self._users_held, self._users_day = {}, 0, today

    def take(self) -> list[Failure]:
        """What waits to be written, with one more entry for what did not fit."""
        batch = list(self._waiting.values())
        if self._over_cap:
            batch.append(
                Failure(failure_fp(OVER_CAP), OVER_CAP, count=self._over_cap, version=self.version, post=False)
            )
        self._waiting, self._over_cap = {}, 0
        return batch

    def give_back(self, batch: list[Failure]) -> None:
        """Put back what could not be written."""
        for f in batch:
            if f.kind == OVER_CAP or (f.fp not in self._waiting and len(self._waiting) >= QUEUE_MAX):
                self._over_cap += f.count
            else:
                self._merge(f)

    async def flush(self, store) -> None:
        """Write what waits; when that fails it waits again, and the error is raised."""
        batch = self.take()
        if not batch:
            return
        try:
            await store.add(batch)
        except BaseException:
            self.give_back(batch)
            raise

    async def write_loop(self, store) -> None:
        """Background task: write what was counted, about once a second while there is any. While
        the store is away it tries less and less often, and says so once."""
        wait = WRITE_EVERY_S
        while True:
            await self._wake.wait()
            self._wake.clear()
            try:
                await self.flush(store)
                wait = WRITE_EVERY_S
            except Exception as exc:  # noqa: BLE001 - tried again
                if wait == WRITE_EVERY_S:
                    logger.warning("failures: could not be written (%s); trying again", type(exc).__name__)
                self._wake.set()
                wait = min(wait * 2, WRITE_BACKOFF_MAX_S)
            await asyncio.sleep(wait)


# ── Watching requests ───────────────────────────────────────────────


@dataclass
class _Request:
    scope: dict
    began: float
    number: int
    #: An event stream stays open for as long as its page: not work in progress.
    stream: bool = False


class InFlight:
    """The requests being answered now."""

    def __init__(self) -> None:
        self._requests: dict[int, _Request] = {}
        self._last = 0

    @property
    def newest(self) -> int:
        """The number of the newest request there was; they count up."""
        return self._last

    def enter(self, scope) -> _Request:
        self._last += 1
        r = _Request(scope, time.monotonic(), self._last)
        self._requests[r.number] = r
        return r

    def leave(self, r: _Request) -> None:
        self._requests.pop(r.number, None)

    def _working(self) -> list[_Request]:
        return [r for r in self._requests.values() if not r.stream and r.scope.get("path") not in _PROBES]

    def templates(self, limit: int = 20) -> dict[str, int]:
        """How many requests each route is answering, ``{"GET /x/{id}": 3}``, most first."""
        counts: dict[str, int] = {}
        for r in self._working():
            label = f"{method_label(r.scope)} {route_label(r.scope)}"
            counts[label] = counts.get(label, 0) + 1
        return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:limit])

    def slow_since(self, number: int, *, seconds: float) -> bool:
        """Whether a request newer than ``number`` has run for ``seconds``."""
        before = time.monotonic() - seconds
        return any(r.number > number and r.began <= before for r in self._working())


class FailureWatch:
    """ASGI layer around the whole app: keeps the requests in flight, and records the ones that
    end in an exception or a 5xx answer."""

    def __init__(self, app, *, recorder: FailureRecorder, in_flight: InFlight) -> None:
        self.app = app
        self.recorder = recorder
        self.in_flight = in_flight

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        status = 0
        busy = complete = False
        request = self.in_flight.enter(scope)

        async def watched(message) -> None:
            nonlocal status, busy, complete
            if message["type"] == "http.response.start":
                status = message["status"]
                for name, value in message.get("headers") or ():
                    lowered = name.lower()
                    if lowered == b"content-type":
                        request.stream = value.startswith(b"text/event-stream")
                    elif lowered == b"retry-after":
                        busy = status == 503
            elif message["type"] == "http.response.body" and not message.get("more_body"):
                complete = True
            await send(message)

        try:
            await self.app(scope, receive, watched)
        except Exception as exc:
            await self._record(scope, receive, status or 500, complete, exc)
            raise
        else:
            if status >= 500 and not busy:
                await self._record(scope, receive, status, complete, None)
        finally:
            self.in_flight.leave(request)

    async def _record(self, scope, receive, status: int, complete: bool, exc: Exception | None) -> None:
        try:
            if scope.get("path") in _PROBES:
                return
            if not complete and await _caller_left(receive):
                return
            self.recorder.note(self._failure(scope, status, exc), scope.get(_SCOPE_USER))
        except Exception as err:  # noqa: BLE001 - recording never breaks an answer
            logger.warning("failures: one could not be recorded (%s)", type(err).__name__)

    def _failure(self, scope, status: int, exc: Exception | None) -> Failure:
        route, method = route_label(scope), method_label(scope)
        if exc is not None:
            exc_type, frames = public_type(exc), own_frames(exc, self.recorder.plugins)
        else:
            exc_type, frames = scope.get(_SCOPE_RAISED) or (None, [])
        if not frames:
            frames = [f for f in (_own_endpoint(scope.get("endpoint")),) if f]
        if exc is not None:
            error_id = scope[_SCOPE_ERROR_ID] = secrets.token_hex(6)
            logger.error("request failed (error id %s): %s %s: %s", error_id, method, route, exc_type)
        return Failure(
            failure_fp(ROUTE_ERROR, route=route, method=method, status=status, exc_type=exc_type, frames=frames),
            ROUTE_ERROR,
            route=route,
            method=method,
            status=status,
            exc_type=exc_type,
            frames=frames,
            # 501 and 503 mostly say "not set up here": shown to an admin, no defect to post.
            post=exc is not None or status not in (501, 503),
        )


async def _caller_left(receive) -> bool:
    """Whether the caller has closed the connection, asked without waiting. The request is over,
    so a part of its body read here is not missed."""
    asked = asyncio.ensure_future(receive())
    await asyncio.sleep(0)
    if not asked.done():
        asked.cancel()
        try:
            await asked
        except (asyncio.CancelledError, Exception):  # noqa: BLE001 - only the question is dropped
            pass
        return False
    return asked.exception() is None and asked.result().get("type") == "http.disconnect"


def remember_user(request, sub: str) -> None:
    """Leave the caller's id on the request, for :meth:`FailureRecorder.note` to count: in memory,
    until the request ends."""
    scope = getattr(request, "scope", None)
    if isinstance(scope, dict):
        scope[_SCOPE_USER] = sub


def install(app: FastAPI) -> None:
    """Watch every request of ``app``, and answer one that raised with an id its log line has."""
    app.state.failures = FailureRecorder()
    app.state.in_flight = InFlight()
    app.add_middleware(FailureWatch, recorder=app.state.failures, in_flight=app.state.in_flight)

    @app.exception_handler(StarletteHTTPException)
    async def _http_exception(request: Request, exc: StarletteHTTPException):
        if exc.status_code >= 500:
            # What it was raised from tells the faults of one route apart; the HTTPException itself
            # is the same for all of them.
            cause = exc.__cause__ or (None if exc.__suppress_context__ else exc.__context__) or exc
            plugins = app.state.failures.plugins
            request.scope[_SCOPE_RAISED] = (public_type(cause), own_frames(cause, plugins) or own_frames(exc, plugins))
        return await http_exception_handler(request, exc)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        error_id = request.scope.get(_SCOPE_ERROR_ID) or secrets.token_hex(6)
        return JSONResponse(
            status_code=500,
            content={"detail": f"internal server error (error id {error_id})", "error_id": error_id},
        )
