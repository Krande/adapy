"""``show()`` on the local viewer: the per-user REST server (``python -m ada.comms.rest``).

This is the viewer ``show()``, ``ada view`` and ``FEAResult.show()`` open by default. It is the
same server ``ada desktop`` runs, with the same page, storage and job runner as a hosted studio,
on this machine:

1. **Find or start it.** The port is ``ada desktop``'s per-user port (``$ADA_DESKTOP_PORT``, else
   a fixed port for this user), or the one a previous ``show()`` fell back to when another program
   held that port. A local viewer already answering there with this user's access token is used
   as it is, whether ``ada desktop`` or an earlier ``show()`` started it. Otherwise one is started
   in the background, outliving this process, so the page keeps working after a script ends. It
   runs with local storage, no login and no queue, its own worker scope
   (``ADA_VIEWER_WORKER_SCOPE=own``: jobs prefer this machine's Python), viewer control on, and
   this user's access token (``ada.comms.rest.local_access``). It keeps running until it is
   stopped from its page (the stop control) or with :func:`stop`.
2. **Hand over the model.** The GLB, or an FEA result's bake (see :func:`upload_fea_bake`), goes
   into the personal scope (``user:me``) with ``PUT``, as ``ada desktop FILE`` does.
3. **Open it.** A viewer tab already open on the server is told to load it (the viewer-control
   command ``open_file``); with none, the browser opens ``/?scope=user:me&file=KEY``.

Without ``fastapi`` / ``uvicorn`` (and the rest of the server's stack, see :data:`SERVER_MODULES`)
``show()`` uses a local viewer that is already running, else falls back to the static viewer page
with the GLB inlined. A notebook always gets that
inlined page: a notebook output is an artefact, not a running viewer.

Only the standard library is used to talk to the server, and nothing from ``ada.comms.rest`` is
imported: that stack runs in the server's own process.
"""

from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from ada.config import logger

Runtime = Literal["local", "static"]
RUNTIMES: tuple[str, ...] = ("local", "static")
ENV_RUNTIME = "ADA_VIEWER_RUNTIME"
#: What the server process imports beyond adapy's own dependencies (``pixi.toml``'s viewer-api
#: feature, less the queue's): without one of them show() uses the static page.
SERVER_MODULES: tuple[str, ...] = ("fastapi", "uvicorn", "obstore", "jwt", "httpx")
#: The scope show() puts what it shows in: the local viewer's single user owns it.
SCOPE = "user:me"
#: How long an open tab gets to say it loaded what show() sent before a browser is opened instead.
OPEN_WAIT_S = 20.0
HEALTH_TIMEOUT_S = 90.0


class LocalViewerError(RuntimeError):
    """The local viewer could not be started or refused what was sent to it."""


def missing_server_modules() -> list[str]:
    return [m for m in SERVER_MODULES if importlib.util.find_spec(m) is None]


def resolve_runtime(runtime: str | None = None) -> Runtime:
    """Which viewer show() uses: ``runtime``, else ``$ADA_VIEWER_RUNTIME``, else ``"local"``.

    ``"local"`` without the server's stack installed becomes ``"static"`` (with a log line naming
    what is missing). The removed ``"wsock"`` (the websocket viewer) is refused with a message."""
    raw = runtime if runtime is not None else os.environ.get(ENV_RUNTIME, "")
    value = (raw or "local").strip().lower()
    if value == "wsock":
        raise ValueError(f"runtime {raw!r}: the websocket viewer was removed; use 'local' (the default) or 'static'")
    if value not in RUNTIMES:
        raise ValueError(f"runtime {raw!r}: expected one of {', '.join(RUNTIMES)}")
    if value == "local":
        missing = missing_server_modules()
        # Without the stack this process cannot start a viewer, but one of the user's may be running
        # already (started by `ada desktop` or show() from another environment): use that.
        if missing and _running_viewer() is None:
            logger.info(
                "show(): the local viewer needs %s (not installed); showing the static page instead. "
                "Install them (e.g. `pip install fastapi uvicorn obstore pyjwt httpx`) for the full viewer.",
                ", ".join(missing),
            )
            return "static"
    return value  # type: ignore[return-value]


def _running_viewer() -> tuple[int, str] | None:
    try:
        return _desktop().find_local_viewer()
    except Exception:  # noqa: BLE001 - a bad $ADA_DESKTOP_PORT or an unreadable token: no viewer found
        return None


def _desktop():
    # Stdlib only, importable without the CLI's dependencies: the port policy, the token file, the
    # bundled viewer, the process handling.
    from ada_cli import desktop

    return desktop


# ── the viewer ────────────────────────────────────────────────────────────


@dataclass
class LocalViewer:
    """A running local viewer this user may use: ``http://127.0.0.1:PORT/`` with ``token``."""

    port: int
    token: str
    #: Whether this call started it (False: it was already running).
    started: bool = False

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def request(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        *,
        json_body: object = None,
        headers: dict[str, str] | None = None,
        timeout: float = 60.0,
    ) -> tuple[int, bytes]:
        """``(status, body)`` of ``method path``; HTTP errors are returned, not raised."""
        hdrs = {"X-Ada-Local-Token": self.token, **(headers or {})}
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            hdrs["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path.lstrip("/"), data=body, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.read()

    def _detail(self, raw: bytes) -> str:
        try:
            detail = json.loads(raw.decode("utf-8")).get("detail")
        except (ValueError, AttributeError):
            detail = raw.decode("utf-8", "replace")
        return detail if isinstance(detail, str) else json.dumps(detail)

    def put(self, key: str, data: bytes, scope: str = SCOPE) -> str:
        """Store ``data`` under ``key`` in ``scope``; returns the key."""
        path = f"api/scopes/{scope}/blobs/{urllib.parse.quote(key)}"
        status, raw = self.request("PUT", path, data, headers={"Content-Type": "application/octet-stream"})
        if status >= 400:
            raise LocalViewerError(f"the local viewer refused {key}: {status} {self._detail(raw)[:300]}")
        return key

    def url(self, file_key: str | None = None, scope: str = SCOPE, render_backend: str | None = None) -> str:
        """The page, opening ``file_key`` from ``scope``; carries the access token once (the page
        swaps it for a cookie)."""
        params: dict[str, str] = {}
        if file_key:
            params.update(scope=scope, file=file_key)
        if render_backend:
            from ada.visit.rendering.renderer_react import RENDER_BACKENDS

            if render_backend not in RENDER_BACKENDS:
                raise ValueError(f"render_backend must be one of {sorted(RENDER_BACKENDS)}, got {render_backend!r}")
            params["renderer"] = RENDER_BACKENDS[render_backend]
        params["ada_token"] = self.token
        return self.base + "?" + urllib.parse.urlencode(params)

    def send_command(self, command: dict, wait_s: float = OPEN_WAIT_S) -> dict | None:
        """Send a viewer-control ``command`` to every open tab; their answers, or None when no tab
        is open (or the server has viewer control off)."""
        status, raw = self.request(
            "POST", "api/viewer/commands", json_body={"command": command, "wait_s": wait_s}, timeout=wait_s + 30
        )
        if status == 404:
            return None
        if status >= 400:
            raise LocalViewerError(f"the local viewer refused {command.get('action')}: {status} {self._detail(raw)}")
        return json.loads(raw.decode("utf-8"))

    def open_in_tab(self, file_key: str, scope: str = SCOPE, replace: bool = True) -> bool:
        """Have an open tab load ``file_key``; whether one did."""
        try:
            out = self.send_command({"action": "open_file", "file": file_key, "scope": scope, "replace": replace})
        except LocalViewerError as e:
            logger.info(f"show(): the open viewer did not take {file_key}: {e}")
            return False
        if not out:
            return False
        results = out.get("results") or []
        for r in results:
            if r.get("status") == "error":
                logger.warning(f"show(): viewer tab {r.get('session_id')} could not open {file_key}: {r.get('error')}")
        return any(r.get("status") == "done" for r in results)

    def open(
        self,
        file_key: str,
        scope: str = SCOPE,
        replace: bool = True,
        render_backend: str | None = None,
        open_browser: bool = True,
    ) -> str:
        """Show ``file_key``: in an open tab if there is one, else in a new browser tab. Returns
        ``"tab"`` or the URL that was (or, with ``open_browser=False``, would be) opened."""
        if self.open_in_tab(file_key, scope, replace):
            logger.info(f"show(): {file_key} opened in the viewer at {self.base}")
            return "tab"
        url = self.url(file_key, scope, render_backend)
        if open_browser:
            import webbrowser

            webbrowser.open(url)
        print(f"viewer: {self.base}?{urllib.parse.urlencode({'scope': scope, 'file': file_key})}", flush=True)
        return url

    def stop(self) -> bool:
        """Stop this viewer as its page's stop control does; whether it accepted."""
        status, raw = self.request("GET", "api/config", timeout=5)
        if status != 200:
            return False
        shutdown = json.loads(raw.decode("utf-8")).get("localShutdown") or {}
        if not shutdown.get("available") or not shutdown.get("token"):
            return False
        status, _ = self.request(
            "POST", "api/local/shutdown", headers={shutdown.get("header", "X-Ada-Local-Shutdown"): shutdown["token"]}
        )
        return status < 400


# ── finding or starting one ───────────────────────────────────────────────


def _serves_builtin_viewer(environ: Mapping[str, str]) -> bool:
    """Whether a server started with ``environ`` serves the viewer shipped in ada-py."""
    return not environ.get("ADA_VIEWER_STATIC_PATH") and not _desktop()._uses_installed_bundle(environ)


def server_environment(port: int, token: str, environ: dict[str, str] | None = None) -> dict[str, str]:
    """The environment a show() starts the local viewer with."""
    import secrets

    d = _desktop()
    data = d.data_root()
    data.mkdir(parents=True, exist_ok=True)
    # What every local server is (ada desktop's own): local storage, loopback, no login, no queue,
    # the user's own worker scope and their access token. The shutdown token is the page's stop
    # control: the server is not this process's child, so nobody else ends it.
    env = d.local_server_env(
        os.environ if environ is None else environ,
        data=data,
        port=port,
        token=secrets.token_urlsafe(24),
        access_token=token,
    )
    # Open tabs take show()'s models (`open_file`) unless their user turns External controls off.
    env.setdefault("ADA_VIEWER_CONTROL", "auto")
    # A Python started by a test runner or a notebook may not have the checkout on its path; the
    # server must import the same adapy as this process.
    ada_root = str(pathlib.Path(__file__).resolve().parents[2])
    paths = [p for p in env.get("PYTHONPATH", "").split(os.pathsep) if p]
    if ada_root not in paths:
        env["PYTHONPATH"] = os.pathsep.join([ada_root, *paths])
    if _serves_builtin_viewer(env):
        zip_path = d.bundled_zip()
        if zip_path is None:
            raise LocalViewerError("no bundled viewer (ada/visit/rendering/resources/index.zip) in this adapy")
        env["ADA_VIEWER_STATIC_PATH"] = str(d.static_dir(zip_path))
    return env


def _spawn(port: int, token: str) -> subprocess.Popen:
    """Start the viewer in the background, detached from this process (it outlives it)."""
    log_dir = _desktop().cache_root() / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"local-viewer-{port}.log"
    kw: dict = {}
    if os.name == "nt":
        kw["creationflags"] = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    else:
        kw["start_new_session"] = True
    with open(log_path, "ab") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "ada.comms.rest"],
            env=server_environment(port, token),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            **kw,
        )
    proc.log_path = log_path  # type: ignore[attr-defined]
    return proc


def connect(port: int | None = None, start: bool = True, timeout: float = HEALTH_TIMEOUT_S) -> LocalViewer:
    """This user's local viewer: one already running, else (``start``) a new one.

    ``port``: as ``ada desktop --port`` (default ``$ADA_DESKTOP_PORT``, else this user's port)."""
    d = _desktop()
    if start and _serves_builtin_viewer(os.environ) and (zip_path := d.bundled_zip()) is not None:
        from ada.visit.rendering.viewer_age import warn_if_older

        warn_if_older(zip_path)
    token = d.local_access_token()
    candidates = d.local_viewer_ports(port)
    requested = candidates[0]
    states: dict[int, str] = {}
    for p in candidates:
        states[p] = d.probe_port(p, token=token)
        if states[p] == "ours":
            return LocalViewer(p, token)
    if not start:
        raise LocalViewerError(f"no local viewer of yours is running (tried port {', '.join(map(str, candidates))})")

    target = next((p for p in candidates if states[p] == "free"), None)
    if target is None:
        target = d.free_port()
        logger.warning(
            f"show(): port {requested} is in use by another program; the viewer starts on port {target}. "
            f"It keeps layouts and settings per port: set ${d.ENV_PORT} to a free port to keep one."
        )
    proc = _spawn(target, token)
    try:
        d.wait_healthy(
            f"http://{d.LOCAL_HOST}:{target}/",
            proc,
            timeout=timeout,
            token=token,
            log_hint=f"see {proc.log_path}",  # type: ignore[attr-defined]
        )
    except d.DesktopError as e:
        # Another show() may have started one on the same port a moment earlier.
        if d.probe_port(target, token=token) == "ours":
            return LocalViewer(target, token)
        raise LocalViewerError(str(e)) from None
    d.remember_local_viewer_port(target)
    logger.info(f"show(): started the local viewer on {target} (log: {proc.log_path})")  # type: ignore[attr-defined]
    return LocalViewer(target, token, started=True)


def stop(port: int | None = None) -> bool:
    """Stop this user's running local viewer (one started by show() or ``ada desktop``); whether
    one was running and stopped."""
    try:
        viewer = connect(port, start=False)
    except LocalViewerError:
        return False
    return viewer.stop()


# ── what show() sends ─────────────────────────────────────────────────────


def show_key(name: str | None, suffix: str) -> str:
    """The storage key show() uses for ``name``: the name made safe for a file name, plus ``suffix``.
    The same name gives the same key, so showing a model again replaces it."""
    raw = (name or "").strip() or "model"
    safe = "".join(c if c.isalnum() or c in "-_. " else "_" for c in raw).strip(" .") or "model"
    return safe[:120] + suffix


def show_glb(
    glb: bytes,
    name: str | None,
    *,
    replace: bool = True,
    render_backend: str | None = None,
    port: int | None = None,
    open_browser: bool = True,
) -> str:
    """Put ``glb`` into the local viewer as ``<name>.glb`` and open it there; see :meth:`LocalViewer.open`."""
    viewer = connect(port)
    key = viewer.put(show_key(name, ".glb"), glb)
    return viewer.open(key, replace=replace, render_backend=render_backend, open_browser=open_browser)


#: The marker a result shown from Python is stored as: a small JSON source whose ``.fea/`` artefacts
#: are the bake show() uploaded. The server and the viewer treat it as a streaming result source.
FEA_SHOW_SUFFIX = ".feashow"
FEA_SHOW_FORMAT = "ada.fea/show@1"


def upload_fea_bake(viewer: LocalViewer, bake_dir: pathlib.Path, name: str | None, bake_id: str) -> str:
    """Store a result's bake (``ada.fem.results.show_streaming.bake_for_show``) in the local viewer;
    returns the source key the viewer opens it by.

    The source is a marker (``<name>.feashow``: which bake, from where); the bake's files go where the
    server keeps a result's artefacts (``_derived/<source>.fea/``), through the same route the
    in-browser bake uploads by, so the viewer reads them as any other result's. The manifest goes up
    after every file it names, and the stamp after the manifest."""
    key = show_key(name, FEA_SHOW_SUFFIX)
    marker = {"format": FEA_SHOW_FORMAT, "name": name or "", "bake_id": bake_id}
    viewer.put(key, json.dumps(marker).encode("utf-8"))
    tail = {"fea.manifest.json": 1, "fea.stamp.json": 2}
    files = sorted(
        (p for p in pathlib.Path(bake_dir).iterdir() if p.is_file() and p.name.startswith("fea.")),
        key=lambda p: (tail.get(p.name, 0), p.name),
    )
    if not any(p.name == "fea.manifest.json" for p in files):
        raise LocalViewerError(f"{bake_dir} holds no fea.manifest.json")
    for p in files:
        query = urllib.parse.urlencode({"source": key, "name": p.name})
        status, raw = viewer.request(
            "POST",
            f"api/scopes/{SCOPE}/fea/artefact?{query}",
            p.read_bytes(),
            headers={"Content-Type": "application/octet-stream"},
            timeout=600,
        )
        if status >= 400:
            raise LocalViewerError(f"the local viewer refused {p.name} of {key}: {status} {viewer._detail(raw)[:300]}")
    return key
