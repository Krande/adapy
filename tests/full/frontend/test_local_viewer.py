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

from playwright.sync_api import sync_playwright

import ada
from ada.visit import local_runtime as lr

from ._live import (
    ask,
    capture_console,
    isolate_home,
    playwright_browsers_path,
    wait_for_tab,
)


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
            wait_for_tab(local_viewer, console)

            _box("shown").show()
            assert opened == [], "show() opened a second tab instead of using the open one"
            state = ask(local_viewer, {"action": "get_state"})["state"]
            assert state["loaded_models"] == ["shown.glb"], console[-20:]

            # open_file, beside what is shown.
            glb = tmp_path / "beside.glb"
            _box("beside").to_gltf(glb)
            key = local_viewer.put("beside.glb", glb.read_bytes())
            answer = ask(local_viewer, {"action": "open_file", "file": key, "scope": "user:me", "replace": False})
            assert answer["status"] == "done", answer
            assert answer["result"]["loaded"] is True
            assert set(answer["state"]["loaded_models"]) == {"shown.glb", "beside.glb"}

            # A file that is not stored is not reported as loaded (an error, or done with loaded false).
            missing = ask(local_viewer, {"action": "open_file", "file": "nowhere.glb", "scope": "user:me"})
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
