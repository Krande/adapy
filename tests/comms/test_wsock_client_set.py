"""The WebSocket server's client set: a client dropped by a forward is not removed a second time by
its own handler, whose cleanup (``on_disconnect``) still runs; and the loops over the set work on a
snapshot because they await while clients come and go."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
import websockets
import websockets.protocol

from ada.comms.fb_wrap_model_gen import CommandTypeDC, MessageDC, TargetTypeDC
from ada.comms.wsock.server import WebSocketAsyncServer


class FakeWebSocket:
    """Enough of a ``ServerConnection``: the handshake request, a message stream that ends when
    ``close_stream`` is called, and a ``send`` that can fail."""

    def __init__(self, client_type: str, instance_id: int, send_fails: bool = False):
        self.request = SimpleNamespace(path="/", headers={"Client-Type": client_type, "instance-id": str(instance_id)})
        self.state = websockets.protocol.State.OPEN
        self.remote_address = ("127.0.0.1", instance_id)
        self.send_fails = send_fails
        self.sent: list = []
        self._closed = asyncio.Event()

    def close_stream(self):
        self._closed.set()

    def __hash__(self):
        return id(self)

    def __aiter__(self):
        return self

    async def __anext__(self):
        await self._closed.wait()
        raise StopAsyncIteration

    async def send(self, message):
        if self.send_fails:
            raise websockets.ConnectionClosedError(None, None)
        self.sent.append(message)


def _server(disconnected: list) -> WebSocketAsyncServer:
    async def on_disconnect(client):
        disconnected.append(client)

    return WebSocketAsyncServer("127.0.0.1", 0, on_disconnect=on_disconnect)


async def _until(pred, timeout=5.0):
    async with asyncio.timeout(timeout):
        while not pred():
            await asyncio.sleep(0.01)


@pytest.mark.asyncio
@pytest.mark.parametrize("how", ["state_closed", "send_fails"])
async def test_a_client_dropped_by_a_forward_is_removed_once_and_its_handler_cleans_up(how):
    disconnected: list = []
    server = _server(disconnected)
    gone = FakeWebSocket("web", 1, send_fails=how == "send_fails")
    sender = FakeWebSocket("local", 2)
    gone_task = asyncio.create_task(server.handle_client(gone))
    sender_task = asyncio.create_task(server.handle_client(sender))
    await _until(lambda: len(server.connected_clients) == 2)
    sender_client = next(c for c in server.connected_clients if c.websocket is sender)

    if how == "state_closed":
        gone.state = websockets.protocol.State.CLOSED
    msg = MessageDC(command_type=CommandTypeDC.PING, target_group=TargetTypeDC.WEB)
    assert await server.forward_message(b"x", sender_client, msg) is True

    # forward_message dropped it from both sets...
    assert [c.websocket for c in server.connected_clients] == [sender]
    assert server.connected_web_clients == set()
    # ...and its handler, ending afterwards, does not raise on the second removal.
    gone.close_stream()
    await asyncio.wait_for(gone_task, 5)
    assert [c.websocket for c in disconnected] == [gone]

    sender.close_stream()
    await asyncio.wait_for(sender_task, 5)
    assert server.connected_clients == set()


@pytest.mark.asyncio
async def test_a_forward_reaches_the_other_clients_when_one_send_fails():
    server = _server([])
    bad = FakeWebSocket("web", 1, send_fails=True)
    good = FakeWebSocket("web", 3)
    sender = FakeWebSocket("local", 2)
    tasks = [asyncio.create_task(server.handle_client(w)) for w in (bad, good, sender)]
    await _until(lambda: len(server.connected_clients) == 3)
    sender_client = next(c for c in server.connected_clients if c.websocket is sender)

    msg = MessageDC(command_type=CommandTypeDC.PING, target_group=TargetTypeDC.WEB)
    assert await server.forward_message(b"x", sender_client, msg) is True
    assert good.sent == [b"x"]
    assert {c.websocket for c in server.connected_clients} == {good, sender}

    for w in (bad, good, sender):
        w.close_stream()
    await asyncio.wait_for(asyncio.gather(*tasks), 5)
