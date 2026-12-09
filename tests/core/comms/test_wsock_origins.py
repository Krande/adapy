"""The local websocket server is reachable only from pages it trusts, and opens only files it listed.

A browser sends the page's Origin on the handshake, and a page cannot change it. Without a check,
any page the user visits could connect to ``ws://localhost:8765`` and send commands; one of them
opens a file with the app the OS associates with it."""

from __future__ import annotations

import asyncio
import pathlib
import socket
from dataclasses import dataclass, field

import pytest
import websockets
from websockets.asyncio.client import connect

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import (
    CommandTypeDC,
    FileObjectDC,
    MessageDC,
    ServerDC,
    TargetTypeDC,
)
from ada.comms.msg_handling import start_local_app as start_mod
from ada.comms.wsock.server import WebSocketAsyncServer


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _accepted(port: int, origin: str | None, server: WebSocketAsyncServer) -> bool:
    try:
        async with connect(f"ws://127.0.0.1:{port}", origin=origin, open_timeout=5):
            return True
    except websockets.InvalidStatus as exc:
        assert exc.response.status_code == 403
        return False


def _check(origins: list[str | None], extra: tuple = ()) -> list[bool]:
    async def run() -> list[bool]:
        port = _free_port()
        server = WebSocketAsyncServer("127.0.0.1", port, origins=extra)
        await server.start_async_non_blocking()
        try:
            return [await _accepted(port, o, server) for o in origins]
        finally:
            await server.stop()

    return asyncio.run(run())


@pytest.mark.parametrize(
    "origin",
    [None, "null", "http://localhost:5173", "http://127.0.0.1:8890", "http://[::1]:9000", "vscode-webview://1abc2"],
)
def test_trusted_origins_connect(origin):
    assert _check([origin]) == [True]


@pytest.mark.parametrize(
    "origin", ["https://example.com", "http://localhost.example.com", "http://evil.test:8765", "https://127.0.0.2"]
)
def test_other_pages_are_refused(origin):
    assert _check([origin]) == [False]


def test_extra_origins_are_added():
    assert _check(["https://viewer.example.org"], extra=("https://viewer.example.org",)) == [True]


@dataclass
class _Scene:
    file_objects: list = field(default_factory=list)


@dataclass
class _Server:
    instance_id: int = 99
    scene: _Scene = field(default_factory=_Scene)
    sent: list = field(default_factory=list)

    def send_message_threadsafe(self, client, payload: bytes) -> None:
        self.sent.append(payload)


@dataclass
class _Client:
    instance_id: int = 5
    group_type: TargetTypeDC = TargetTypeDC.WEB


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


def test_a_listed_file_is_opened(tmp_path: pathlib.Path, opened):
    listed = tmp_path / "model.ifc"
    server = _Server(scene=_Scene([FileObjectDC(name="model", filepath=listed)]))
    start_mod.start_local_app(server, _Client(), _open(str(listed)))
    assert opened == [str(listed)]
    assert server.sent == []


def test_a_sidecar_of_a_listed_file_is_opened(tmp_path: pathlib.Path, opened):
    glb = tmp_path / "model.glb"
    fo = FileObjectDC(name="model", filepath=tmp_path / "model.ifc", glb_file=FileObjectDC(name="g", filepath=glb))
    start_mod.start_local_app(_Server(scene=_Scene([fo])), _Client(), _open(str(glb)))
    assert opened == [str(glb)]


@pytest.mark.parametrize("path", ["C:/Windows/System32/calc.exe", "", "{listed}/../other.exe"])
def test_any_other_path_is_refused_with_an_error(tmp_path: pathlib.Path, opened, path):
    listed = tmp_path / "model.ifc"
    server = _Server(scene=_Scene([FileObjectDC(name="model", filepath=listed)]))
    start_mod.start_local_app(server, _Client(), _open(path.format(listed=listed)))
    assert opened == []
    (reply,) = [deserialize_root_message(p) for p in server.sent]
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.request_id == "r-9"
