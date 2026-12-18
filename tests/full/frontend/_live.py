"""What the browser tests share to drive a viewer: a console capture, the local viewer's Python and home
isolation, and waiting for a viewer tab to register for viewer control (the REST runtime's way of
saying the page is live and its viewport is ready for a model)."""

from __future__ import annotations

import asyncio
import json
import os
import pathlib
import sys
import time

from playwright.async_api import Page

from ada.visit import local_runtime as lr


def capture_console(page: Page) -> list[str]:
    """The page's console messages and errors from now on (attach before ``goto``): what a viewer that
    never came live printed is what tells a CI log why."""
    lines: list[str] = []
    page.on("console", lambda msg: lines.append(f"[{msg.type}] {msg.text}"))
    page.on("pageerror", lambda exc: lines.append(f"[pageerror] {exc}"))
    return lines


ENV_SERVER_PYTHON = "ADA_TEST_VIEWER_PYTHON"
SESSION_WAIT_S = 90.0


def server_python() -> str | None:
    explicit = os.environ.get(ENV_SERVER_PYTHON)
    if explicit:
        return explicit
    return sys.executable if not lr.missing_server_modules() else None


def playwright_browsers_path(environ=None) -> str:
    """Where Playwright looks for its browsers in ``environ`` (default: this process's): an explicit
    ``$PLAYWRIGHT_BROWSERS_PATH``, else its per-platform cache folder."""
    env = os.environ if environ is None else environ
    explicit = env.get("PLAYWRIGHT_BROWSERS_PATH")
    if explicit:
        return explicit
    home = env.get("USERPROFILE" if sys.platform == "win32" else "HOME") or os.path.expanduser("~")
    if sys.platform == "win32":
        return os.path.join(env.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local"), "ms-playwright")
    if sys.platform == "darwin":
        return os.path.join(home, "Library", "Caches", "ms-playwright")
    return os.path.join(env.get("XDG_CACHE_HOME") or os.path.join(home, ".cache"), "ms-playwright")


def isolate_home(tmp_path, monkeypatch) -> None:
    """Point this process's home (and the viewer it starts) at ``tmp_path``. Playwright resolves its
    browsers from the same variables, so their location is pinned first, from the real home."""
    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", playwright_browsers_path())
    for var, sub in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        monkeypatch.setenv(var, str(tmp_path / sub))
    for var in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(var, str(tmp_path))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "roaming"))


def ask(viewer: lr.LocalViewer, command: dict) -> dict:
    """``command`` sent to the one open tab; that tab's answer."""
    out = viewer.send_command(command, wait_s=30)
    assert out is not None, "no viewer tab is open"
    (answer,) = out["results"]
    return answer


def wait_for_tab(viewer: lr.LocalViewer, console: list[str]) -> dict:
    """The tab's session, once the tab is up and its viewport is ready for a model."""
    deadline = time.monotonic() + SESSION_WAIT_S
    while time.monotonic() < deadline:
        sessions = json.loads(viewer.request("GET", "api/viewer/sessions")[1])["sessions"]
        if sessions:
            answer = ask(viewer, {"action": "get_state"})
            if answer["status"] == "done" and (answer.get("state") or {}).get("viewport"):
                return answer
        time.sleep(0.5)
    tail = "\n".join(console[-40:]) or "(no console output captured)"
    raise AssertionError(f"the viewer tab never registered for viewer control; page console:\n{tail}")


async def add_model(viewer: lr.LocalViewer, name: str, glb: bytes) -> None:
    """Add the GLB ``glb`` to what the open tab shows, as the model ``name`` (the old scene-ADD): stored
    in the viewer's personal scope, then the tab is told to open it beside what it holds. Off the event
    loop: the calls are blocking and the page needs the loop to answer."""
    key = pathlib.PurePosixPath(name).with_suffix(".glb").name

    def run() -> bool:
        viewer.put(key, glb)
        return viewer.open_in_tab(key, replace=False)

    assert await asyncio.to_thread(run), f"the open viewer tab did not take {key}"
