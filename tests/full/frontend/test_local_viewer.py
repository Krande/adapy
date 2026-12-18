"""show() and the ``open_file`` viewer-control action, end to end: a real local viewer
(``python -m ada.comms.rest``, as show() starts it) and a real browser tab on it.

Pinned here:

* the tab opened from the launch link (``LocalViewer.url()``: the token becomes a cookie) registers a
  viewer-control session over the ticketed websocket;
* ``Part.show()`` stores the model and has that open tab load it (no second tab is opened);
* ``open_file`` adds a stored model beside the shown one, and one that is not stored is not reported
  as loaded;
* a page opened from a file (Origin "null") holding a valid ticket cannot open the socket.

The server needs its own stack (fastapi, uvicorn, ...), which the browser tests' environment does not
carry: ``$ADA_TEST_VIEWER_PYTHON`` names a Python that has it (CI: the viewer-api-tests environment's),
else this Python is used when it has it. show() then finds that running viewer as it would any other.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time

import pytest
from playwright.sync_api import sync_playwright

import ada
from ada.visit import local_runtime as lr

from ._live import capture_console

ENV_SERVER_PYTHON = "ADA_TEST_VIEWER_PYTHON"
SESSION_WAIT_S = 90.0


def _server_python() -> str | None:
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


@pytest.fixture
def local_viewer(tmp_path, monkeypatch):
    """A local viewer of this test's own: its own home, port and token, stopped afterwards."""
    python = _server_python()
    if python is None:
        why = f"no Python with the local viewer's stack: set ${ENV_SERVER_PYTHON}"
        if os.environ.get("CI"):
            pytest.fail(why)
        pytest.skip(why)
    isolate_home(tmp_path, monkeypatch)
    # After the directory's autouse fixture, which asks for the websocket viewer.
    monkeypatch.setenv(lr.ENV_RUNTIME, "local")
    for var in ("ADA_VIEWER_CONTROL", "ADA_VIEWER_STATIC_PATH"):
        monkeypatch.delenv(var, raising=False)

    d = lr._desktop()
    port = d.free_port()
    monkeypatch.setenv("ADA_DESKTOP_PORT", str(port))
    token = d.local_access_token()
    log_path = tmp_path / "local-viewer.log"
    with open(log_path, "wb") as log:
        proc = subprocess.Popen(
            [python, "-m", "ada.comms.rest"],
            env=lr.server_environment(port, token),
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    viewer = lr.LocalViewer(port, token)
    try:
        try:
            d.wait_healthy(viewer.base, proc, timeout=180, token=token, log_hint=f"see {log_path}")
        except d.DesktopError as e:
            pytest.fail(f"{e}\n{log_path.read_text(errors='replace')[-4000:]}")
        yield viewer
    finally:
        try:
            viewer.stop()
            proc.wait(timeout=30)
        except Exception:  # noqa: BLE001 - whatever went wrong, the server must not outlive the test
            proc.kill()
            proc.wait(timeout=10)


def _install_location(environ: dict[str, str]) -> str:
    """Where Playwright itself says chromium goes in ``environ`` (its install dry run; no download)."""
    out = subprocess.run(
        [sys.executable, "-m", "playwright", "install", "--dry-run", "chromium"],
        env=environ,
        capture_output=True,
        text=True,
        timeout=120,
        check=True,
    ).stdout
    return next(line.split(":", 1)[1].strip() for line in out.splitlines() if "Install location" in line)


def test_isolating_the_home_keeps_playwrights_browsers_where_they_are(tmp_path, monkeypatch):
    before = _install_location(dict(os.environ))
    assert os.path.dirname(before) == os.path.normpath(playwright_browsers_path())
    isolate_home(tmp_path, monkeypatch)
    assert os.environ["HOME"] == str(tmp_path)
    assert _install_location(dict(os.environ)) == before
    # The viewer show() starts still gets the isolated home.
    env = lr.server_environment(lr._desktop().free_port(), "t0k")
    assert env["HOME"] == str(tmp_path) and env["XDG_DATA_HOME"] == str(tmp_path / "data")


def _ask(viewer: lr.LocalViewer, command: dict) -> dict:
    """``command`` sent to the one open tab; that tab's answer."""
    out = viewer.send_command(command, wait_s=30)
    assert out is not None, "no viewer tab is open"
    (answer,) = out["results"]
    return answer


def _wait_for_tab(viewer: lr.LocalViewer, console: list[str]) -> dict:
    """The tab's session, once the tab is up and its viewport is ready for a model."""
    deadline = time.monotonic() + SESSION_WAIT_S
    while time.monotonic() < deadline:
        sessions = json.loads(viewer.request("GET", "api/viewer/sessions")[1])["sessions"]
        if sessions:
            answer = _ask(viewer, {"action": "get_state"})
            if answer["status"] == "done" and (answer.get("state") or {}).get("viewport"):
                return answer
        time.sleep(0.5)
    tail = "\n".join(console[-40:]) or "(no console output captured)"
    raise AssertionError(f"the viewer tab never registered for viewer control; page console:\n{tail}")


def _box(name: str):
    return ada.Part(name) / ada.PrimBox(f"{name}_box", (0, 0, 0), (1, 1, 1))


def test_show_and_open_file_reach_the_open_tab(local_viewer, monkeypatch, tmp_path):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            console = capture_console(page)
            page.goto(local_viewer.url(), timeout=30000)
            # The launch link swapped the token for a cookie and dropped it from the address.
            assert "ada_token" not in page.url
            _wait_for_tab(local_viewer, console)

            _box("shown").show()
            assert opened == [], "show() opened a second tab instead of using the open one"
            state = _ask(local_viewer, {"action": "get_state"})["state"]
            assert state["loaded_models"] == ["shown.glb"], console[-20:]

            # open_file, beside what is shown.
            glb = tmp_path / "beside.glb"
            _box("beside").to_gltf(glb)
            key = local_viewer.put("beside.glb", glb.read_bytes())
            answer = _ask(local_viewer, {"action": "open_file", "file": key, "scope": "user:me", "replace": False})
            assert answer["status"] == "done", answer
            assert answer["result"]["loaded"] is True
            assert set(answer["state"]["loaded_models"]) == {"shown.glb", "beside.glb"}

            # A file that is not stored is not reported as loaded (an error, or done with loaded false).
            missing = _ask(local_viewer, {"action": "open_file", "file": "nowhere.glb", "scope": "user:me"})
            assert missing["status"] == "error" or missing["result"]["loaded"] is False, missing
        finally:
            browser.close()


def test_a_page_opened_from_a_file_cannot_take_the_socket(local_viewer, tmp_path):
    status, raw = local_viewer.request("POST", "api/viewer/ws-ticket", json_body={"client": {"title": "file"}})
    assert status == 200, raw
    ticket = json.loads(raw)["ticket"]
    url = f"ws://127.0.0.1:{local_viewer.port}/api/viewer/ws?ticket={ticket}"
    page_file = tmp_path / "page.html"
    page_file.write_text("<!doctype html><title>a page on disk</title>", encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page()
            page.goto(page_file.as_uri())
            outcome = page.evaluate(
                """(url) => new Promise((done) => {
                    const ws = new WebSocket(url);
                    ws.onopen = () => { ws.close(); done("open"); };
                    ws.onclose = () => done("closed");
                    setTimeout(() => done("timeout"), 15000);
                })""",
                url,
            )
        finally:
            browser.close()
    assert outcome == "closed"
    assert json.loads(local_viewer.request("GET", "api/viewer/sessions")[1])["sessions"] == []
