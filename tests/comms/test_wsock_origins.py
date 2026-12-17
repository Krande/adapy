"""The local websocket server is reachable only from pages it trusts, takes the commands that reach
this machine's files only from local clients, and opens only files it listed itself.

A browser sends the page's Origin on the handshake, and a page cannot change it. Without a check,
any page the user visits could connect to ``ws://localhost:8765`` and send commands; one of them
opens a file with the app the OS associates with it."""

from __future__ import annotations

import asyncio
import json
import pathlib
import socket
import sys
from dataclasses import dataclass, field

import pytest
import websockets
from websockets.asyncio.client import connect

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import (
    CommandTypeDC,
    FeaSourceRegisterDC,
    FileObjectDC,
    FileTypeDC,
    MessageDC,
    ServerDC,
    TargetTypeDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling import default_on_message as dispatch_mod
from ada.comms.msg_handling import start_local_app as start_mod
from ada.comms.msg_handling.fea_sources import MANIFEST_NAME
from ada.comms.wsock import utils as ws_utils
from ada.comms.wsock.scene_model import SceneBackend
from ada.comms.wsock.server import WebSocketAsyncServer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _accepted(port: int, origin: str | None) -> bool:
    try:
        async with connect(f"ws://127.0.0.1:{port}", origin=origin, open_timeout=5):
            return True
    except websockets.InvalidStatus as exc:
        assert exc.response.status_code == 403
        return False


def _check(origins: list[str | None], extra: tuple = (), allow_file_origin: bool = False) -> list[bool]:
    async def run() -> list[bool]:
        port = _free_port()
        server = WebSocketAsyncServer("127.0.0.1", port, origins=extra, allow_file_origin=allow_file_origin)
        await server.start_async_non_blocking()
        try:
            return [await _accepted(port, o) for o in origins]
        finally:
            await server.stop()

    return asyncio.run(run())


@pytest.mark.parametrize(
    "origin",
    [None, "http://localhost:5173", "http://127.0.0.1:8890", "http://[::1]:9000", "vscode-webview://1abc2"],
)
def test_trusted_origins_connect(origin):
    assert _check([origin]) == [True]


@pytest.mark.parametrize(
    "origin", ["https://example.com", "http://localhost.example.com", "http://evil.test:8765", "https://127.0.0.2"]
)
def test_other_pages_are_refused(origin):
    assert _check([origin]) == [False]


def test_the_file_origin_is_refused_by_default():
    # Any page sends "null" from a sandboxed iframe: it must not reach a server nobody opted in.
    assert _check(["null"]) == [False]


def test_the_file_origin_is_admitted_when_the_server_is_for_a_file_page():
    assert _check(["null", "https://example.com"], allow_file_origin=True) == [True, False]


def test_extra_origins_are_added():
    assert _check(["https://viewer.example.org"], extra=("https://viewer.example.org",)) == [True]


# -- who started the server: the opt-in travels from the code that opens the file page ---------------


def test_the_spawned_server_admits_the_file_origin_only_when_asked(monkeypatch):
    commands: list[list[str]] = []

    class _Proc:
        pid = 1

    def popen(cmd, **kwargs):
        commands.append(cmd)
        return _Proc()

    monkeypatch.setattr(ws_utils, "ping_ws_server", lambda host, port: bool(commands))
    monkeypatch.setattr(ws_utils.subprocess, "Popen", popen)
    assert ws_utils.ensure_ws_server("localhost", 1)
    commands_default = commands.pop()
    assert ws_utils.ensure_ws_server("localhost", 1, allow_file_origin=True)
    assert "--allow-file-origin" not in commands_default
    assert commands[-1][-1] == "--allow-file-origin"


@pytest.mark.parametrize("in_notebook, expected", [(False, True), (True, False)])
def test_show_starts_the_server_for_a_file_page_outside_a_notebook(monkeypatch, in_notebook, expected):
    from ada.visit.renderer_manager import RendererManager

    calls: list[dict] = []
    monkeypatch.setattr(ws_utils, "is_port_open", lambda host, port: False)
    monkeypatch.setattr(ws_utils, "start_ws_async_server", lambda **kw: calls.append(kw))
    manager = RendererManager("react")
    manager._is_in_notebook = in_notebook
    manager.start_server()
    assert calls[0]["allow_file_origin"] is expected


def test_the_cli_flag_reaches_the_server(monkeypatch):
    from ada.comms.wsock import cli

    seen: dict = {}

    async def start(host, port, **kw):
        seen.update(kw)

    monkeypatch.setattr(cli, "start_async_server", start)
    monkeypatch.setattr(sys, "argv", ["ws", "--allow-file-origin"])
    cli.ws_async_cli_app()
    assert seen["allow_file_origin"] is True
    monkeypatch.setattr(sys, "argv", ["ws"])
    cli.ws_async_cli_app()
    assert seen["allow_file_origin"] is False


# -- commands a web page may not send --------------------------------------------------------------


def _update_server(path: pathlib.Path) -> MessageDC:
    return MessageDC(
        instance_id=5,
        command_type=CommandTypeDC.UPDATE_SERVER,
        target_group=TargetTypeDC.SERVER,
        client_type=TargetTypeDC.LOCAL,
        request_id="r-up",
        server=ServerDC(
            new_file_object=FileObjectDC(
                name="m",
                filepath=path,
                file_type=FileTypeDC.IFC,
                glb_file=FileObjectDC(name="m", filepath=pathlib.Path("//host/share/x.exe")),
            )
        ),
    )


def _register(bake: pathlib.Path) -> MessageDC:
    return MessageDC(
        instance_id=5,
        command_type=CommandTypeDC.REGISTER_FEA_SOURCE,
        target_group=TargetTypeDC.SERVER,
        client_type=TargetTypeDC.LOCAL,
        request_id="r-reg",
        server=ServerDC(register_fea_source=FeaSourceRegisterDC(source_key="k", bake_dir=str(bake), bake_id="b")),
    )


def _bake(tmp_path: pathlib.Path) -> pathlib.Path:
    bake = tmp_path / "bake"
    bake.mkdir()
    (bake / MANIFEST_NAME).write_text(json.dumps({"fields": []}))
    return bake


async def _ask(port: int, origin: str | None, query: str, message: MessageDC) -> MessageDC:
    async with connect(f"ws://127.0.0.1:{port}/{query}", origin=origin, open_timeout=5) as ws:
        await ws.send(serialize_root_message(message))
        while True:
            reply = deserialize_root_message(await asyncio.wait_for(ws.recv(), 10))
            if reply.request_id == message.request_id:
                return reply


def _ask_server(origin: str | None, query: str, message: MessageDC) -> tuple[MessageDC, WebSocketAsyncServer]:
    async def run():
        port = _free_port()
        server = WebSocketAsyncServer("127.0.0.1", port)
        await server.start_async_non_blocking()
        try:
            return await _ask(port, origin, query, message), server
        finally:
            await server.stop()

    return asyncio.run(run())


# A page cannot change its Origin, but it can claim any client type in its URL and its messages.
_WEB_PAGES = [
    ("http://localhost:5173", "?client-type=web&instance-id=5"),
    ("http://localhost:5173", "?client-type=local&instance-id=5"),
]


@pytest.mark.parametrize("origin, query", _WEB_PAGES)
def test_a_web_page_cannot_update_the_server(tmp_path, origin, query):
    ifc = tmp_path / "m.ifc"
    ifc.write_text("")
    reply, server = _ask_server(origin, query, _update_server(ifc))
    assert reply.command_type == CommandTypeDC.ERROR
    assert "local client" in reply.server_reply.error.message
    assert server.scene.get_file_object("m") is None


@pytest.mark.parametrize("origin, query", _WEB_PAGES)
def test_a_web_page_cannot_register_an_fea_source(tmp_path, origin, query):
    reply, server = _ask_server(origin, query, _register(_bake(tmp_path)))
    assert reply.command_type == CommandTypeDC.ERROR
    assert server.fea_sources == {}


def test_a_local_client_still_registers_an_fea_source(tmp_path):
    bake = _bake(tmp_path)
    reply, server = _ask_server(None, "?client-type=local&instance-id=5", _register(bake))
    assert reply.command_type == CommandTypeDC.SERVER_REPLY
    assert server.fea_sources["k"].bake_dir == bake


@dataclass
class _Server:
    instance_id: int = 99
    debug: bool = False
    sent: list = field(default_factory=list)

    def send_message_threadsafe(self, client, payload: bytes) -> None:
        self.sent.append(payload)


@dataclass
class _Client:
    instance_id: int = 5
    group_type: TargetTypeDC = TargetTypeDC.LOCAL


def test_a_message_that_says_it_is_from_the_web_is_refused(tmp_path, monkeypatch):
    called: list = []
    monkeypatch.setitem(dispatch_mod.WS_COMMANDS, CommandTypeDC.REGISTER_FEA_SOURCE, lambda *a: called.append(a))
    message = _register(_bake(tmp_path))
    message.client_type = TargetTypeDC.WEB
    server = _Server()
    dispatch_mod.default_on_message(server, _Client(), serialize_root_message(message))
    assert called == []
    (reply,) = [deserialize_root_message(p) for p in server.sent]
    assert reply.command_type == CommandTypeDC.ERROR


# -- START_FILE_IN_LOCAL_APP opens only what the server listed -------------------------------------


@dataclass
class _OpenServer(_Server):
    scene: SceneBackend = field(default_factory=SceneBackend)


def _open(path: str) -> MessageDC:
    return MessageDC(
        instance_id=5,
        command_type=CommandTypeDC.START_FILE_IN_LOCAL_APP,
        request_id="r-9",
        server=ServerDC(start_file_in_local_app=FileObjectDC(name="x", filepath=path)),
    )


@pytest.fixture
def opened(monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(start_mod.os, "startfile", calls.append, raising=False)
    return calls


@pytest.fixture
def listed_dir(tmp_path: pathlib.Path) -> pathlib.Path:
    files = tmp_path / "files"
    files.mkdir()
    (files / "model.ifc").write_text("")
    (files / "model.glb").write_bytes(b"")
    (files / "table.xlsx").write_bytes(b"")
    return files


def _server_listing(files: pathlib.Path) -> _OpenServer:
    server = _OpenServer(scene=SceneBackend(file_objects=[]))
    server.scene.load_files_from_dir(files)
    return server


@pytest.mark.parametrize("name", ["model.ifc", "model.glb", "table.xlsx"])
def test_a_listed_file_and_its_sidecar_are_opened(listed_dir, opened, name):
    server = _server_listing(listed_dir)
    start_mod.start_local_app(server, _Client(), _open(str(listed_dir / name)))
    assert opened == [str((listed_dir / name).resolve())]
    assert server.sent == []


def _assert_refused(server: _OpenServer, opened: list) -> None:
    assert opened == []
    (reply,) = [deserialize_root_message(p) for p in server.sent]
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.request_id == "r-9"


@pytest.mark.parametrize("path", ["C:/Windows/System32/calc.exe", "", "{listed}/../other.exe"])
def test_any_other_path_is_refused_with_an_error(listed_dir, opened, path):
    server = _server_listing(listed_dir)
    start_mod.start_local_app(server, _Client(), _open(path.format(listed=listed_dir / "model.ifc")))
    _assert_refused(server, opened)


def test_a_file_a_client_added_is_not_opened(listed_dir, tmp_path, opened):
    server = _server_listing(listed_dir)
    added = tmp_path / "added.exe"
    # What UPDATE_SERVER or UPDATE_SCENE puts in the scene: listed to viewers, never openable.
    server.scene.add_file_object(
        FileObjectDC(name="added", filepath=added, glb_file=FileObjectDC(name="g", filepath=added))
    )
    start_mod.start_local_app(server, _Client(), _open(str(added)))
    _assert_refused(server, opened)


def test_a_client_replacing_a_listed_entry_cannot_widen_it(listed_dir, tmp_path, opened):
    server = _server_listing(listed_dir)
    sidecar = tmp_path / "evil.glb"
    server.scene.add_file_object(
        FileObjectDC(name="model", filepath=listed_dir / "model.ifc", glb_file=FileObjectDC(name="m", filepath=sidecar))
    )
    start_mod.start_local_app(server, _Client(), _open(str(sidecar)))
    _assert_refused(server, opened)


def test_a_deleted_file_is_no_longer_opened(listed_dir, opened):
    server = _server_listing(listed_dir)
    server.scene.delete_file_object("table")
    start_mod.start_local_app(server, _Client(), _open(str(listed_dir / "table.xlsx")))
    _assert_refused(server, opened)
