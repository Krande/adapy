"""show() on a real local viewer (``ada.visit.local_runtime`` against ``python -m ada.comms.rest``).

Pinned here:

* ``connect()`` starts one viewer (its own worker scope, the user's access token) and a second
  ``connect()`` finds it rather than starting another; ``stop()`` ends it;
* what show() puts there is in the personal scope, and a request without the token gets nothing;
* with no tab open, ``open()`` gives the browser a link that carries the token; with a tab open,
  the tab is sent ``open_file`` and the browser is left alone;
* a result's bake goes up as the artefacts of a ``.feashow`` marker and is served as its manifest;
  a marker whose bake is missing is a 409, never a bake job.
"""

from __future__ import annotations

import json
import pathlib
import socket
import threading
import urllib.error
import urllib.request

import pytest

from ada.comms.fb_wrap_model_gen import CommandTypeDC
from ada.comms.viewer_wire import answer_message, payload_of, read
from ada.visit import local_runtime as lr


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def viewer(tmp_path_factory):
    """One real local viewer for the module, in a home of its own."""
    root = tmp_path_factory.mktemp("local-viewer")
    static = root / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html><title>viewer</title>")
    mp = pytest.MonkeyPatch()
    for var, sub in (("XDG_CACHE_HOME", "cache"), ("XDG_CONFIG_HOME", "config"), ("XDG_DATA_HOME", "data")):
        mp.setenv(var, str(root / sub))
    mp.setenv("HOME", str(root))
    mp.setenv("USERPROFILE", str(root))
    mp.setenv("LOCALAPPDATA", str(root / "local"))
    mp.setenv("APPDATA", str(root / "roaming"))
    mp.setenv("ADA_DESKTOP_PORT", str(_free_port()))
    mp.setenv("ADA_VIEWER_STATIC_PATH", str(static))
    mp.delenv("ADA_VIEWER_CONTROL", raising=False)
    v = lr.connect(timeout=180)
    try:
        yield v
    finally:
        v.stop()
        mp.undo()


def test_connect_starts_one_viewer_and_finds_it_again(viewer):
    assert viewer.started
    again = lr.connect(start=False)
    assert (again.port, again.token, again.started) == (viewer.port, viewer.token, False)
    status, raw = viewer.request("GET", "api/config")
    assert status == 200
    config = json.loads(raw)
    assert config["viewerControl"] == "auto"
    assert config["localShutdown"]["available"] is True


def test_the_viewer_wants_the_users_token(viewer):
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(viewer.base + "api/config", timeout=10)
    assert e.value.code == 401
    stranger = lr.LocalViewer(viewer.port, "not-the-token")
    assert stranger.request("GET", "api/config")[0] == 401


def test_with_no_tab_open_the_browser_gets_a_link_with_the_token(viewer, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    key = viewer.put(lr.show_key("box", ".glb"), b"glTF-not-really")
    assert key == "box.glb"
    status, raw = viewer.request("GET", "api/scopes/user:me/files")
    assert {"key": "box.glb", "size": 15} in json.loads(raw)["files"]
    url = viewer.open(key)
    assert opened == [url]
    assert url.startswith(viewer.base + "?scope=user%3Ame&file=box.glb&ada_token=")


def _tab(viewer: lr.LocalViewer, answered: dict, ready: threading.Event) -> None:
    """A viewer tab: takes a ticket, opens the socket, answers the first command it is sent."""
    from websockets.sync.client import connect

    status, raw = viewer.request("POST", "api/viewer/ws-ticket", json_body={"client": {"title": "tab"}})
    assert status == 200, raw
    ticket = json.loads(raw)["ticket"]
    url = f"ws://127.0.0.1:{viewer.port}/api/viewer/ws?ticket={ticket}"
    with connect(url, additional_headers={"X-Ada-Local-Token": viewer.token}, open_timeout=20) as ws:
        ready.set()
        msg = read(ws.recv(timeout=60))
        assert msg.command_type == CommandTypeDC.VIEWER_COMMAND
        answered["payload"] = payload_of(msg)
        ws.send(answer_message(msg.request_id, {"ok": True, "result": {"loaded": True}, "state": {}}))


def test_an_open_tab_is_told_to_load_it(viewer, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr("webbrowser.open", opened.append)
    answered: dict = {}
    ready = threading.Event()
    t = threading.Thread(target=_tab, args=(viewer, answered, ready), daemon=True)
    t.start()
    assert ready.wait(30)
    # The session registers as the socket opens; give the hub a moment.
    for _ in range(50):
        if json.loads(viewer.request("GET", "api/viewer/sessions")[1])["sessions"]:
            break
        threading.Event().wait(0.1)
    assert viewer.open("box.glb", replace=False) == "tab"
    t.join(30)
    assert answered["payload"] == {
        "command": {"action": "open_file", "file": "box.glb", "scope": "user:me", "replace": False}
    }
    assert opened == []


def test_a_ticket_alone_does_not_open_the_socket(viewer):
    """The ticketed viewer-control socket of a started viewer wants the launch token as well, and
    refuses a page opened from a file (Origin "null") even with it."""
    from websockets.exceptions import InvalidStatus
    from websockets.sync.client import connect

    def ticket() -> str:
        status, raw = viewer.request("POST", "api/viewer/ws-ticket", json_body={"client": {"title": "tab"}})
        assert status == 200, raw
        return json.loads(raw)["ticket"]

    url = f"ws://127.0.0.1:{viewer.port}/api/viewer/ws?ticket="
    token = {"X-Ada-Local-Token": viewer.token}
    for headers in ({}, {"Origin": viewer.base.rstrip("/")}, {**token, "Origin": "null"}):
        with pytest.raises(InvalidStatus) as refused:
            with connect(url + ticket(), additional_headers=headers, open_timeout=20):
                pass
        assert refused.value.response.status_code == 403, headers
    with connect(url + ticket(), additional_headers=token, open_timeout=20) as ws:
        ws.ping().wait(5)


def test_a_results_bake_is_served_as_its_markers_artefacts(viewer, tmp_path):
    bake = tmp_path / "bake"
    bake.mkdir()
    manifest = {"version": 1, "bake_version": 99, "fields": []}
    (bake / "fea.manifest.json").write_text(json.dumps(manifest))
    (bake / "fea.mesh.glb").write_bytes(b"glTF-mesh")
    (bake / "fea.stamp.json").write_text(json.dumps({"bake_version": 99}))
    (bake / "notes.txt").write_text("not an artefact")
    key = lr.upload_fea_bake(viewer, bake, "Cantilever", "abc123")
    assert key == "Cantilever.feashow"
    status, raw = viewer.request("GET", f"api/scopes/user:me/fea/manifest?key={key}")
    assert status == 200, raw
    import gzip

    body = gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw
    assert json.loads(body) == manifest
    marker = viewer.request("GET", f"api/scopes/user:me/blobs/{key}")[1]
    assert json.loads(marker) == {"format": lr.FEA_SHOW_FORMAT, "name": "Cantilever", "bake_id": "abc123"}


def test_a_marker_without_its_bake_is_reported_not_baked(viewer):
    viewer.put("orphan.feashow", b"{}")
    status, raw = viewer.request("GET", "api/scopes/user:me/fea/manifest?key=orphan.feashow")
    assert status == 409
    assert "show it again" in json.loads(raw)["detail"]


def test_a_bake_without_a_manifest_is_refused_before_anything_is_sent(viewer, tmp_path):
    with pytest.raises(lr.LocalViewerError, match="fea.manifest.json"):
        lr.upload_fea_bake(viewer, tmp_path, "empty", "x")


def test_stop_ends_the_viewer(tmp_path_factory, monkeypatch):
    """Last: a viewer of its own, so the module's stays up for the others."""
    root = tmp_path_factory.mktemp("stop")
    static = root / "static"
    static.mkdir()
    (static / "index.html").write_text("<!doctype html>")
    monkeypatch.setenv("XDG_CACHE_HOME", str(root / "cache"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(root / "config"))
    monkeypatch.setenv("XDG_DATA_HOME", str(root / "data"))
    monkeypatch.setenv("HOME", str(root))
    monkeypatch.setenv("ADA_DESKTOP_PORT", str(_free_port()))
    monkeypatch.setenv("ADA_VIEWER_STATIC_PATH", str(static))
    v = lr.connect(timeout=180)
    assert lr.stop() is True
    for _ in range(100):
        try:
            lr.connect(start=False)
        except lr.LocalViewerError:
            break
        threading.Event().wait(0.1)
    else:
        pytest.fail(f"the viewer on {v.port} is still running")
    assert lr.stop() is False
    assert pathlib.Path(root / "config" / "ada" / "desktop" / "local-access-token").is_file()
