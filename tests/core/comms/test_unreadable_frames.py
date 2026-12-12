"""A frame the websocket server cannot parse is answered with an ERROR, not by closing the socket.

Raised from ``handle_message``, the parse error would leave the connection's read loop: the client
reconnects and every request it has pending is lost. Driven with a stub socket, so the assertion is
on the bytes that would be sent back."""

from __future__ import annotations

import asyncio

import pytest

import flatbuffers
from ada.comms.fb.wsock import Message
from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import CommandTypeDC, MessageDC, TargetTypeDC
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.wsock.server import ConnectedClient, WebSocketAsyncServer


class _Socket:
    def __init__(self) -> None:
        self.sent: list[bytes] = []

    async def send(self, payload: bytes) -> None:
        self.sent.append(payload)


def _unknown_command(request_id: str | None) -> bytes:
    """A well-formed frame whose command type no enum member has (a newer client's, say)."""
    b = flatbuffers.Builder(256)
    rid = b.CreateString(request_id) if request_id else None
    Message.MessageStart(b)
    Message.MessageAddInstanceId(b, 7)
    Message.MessageAddCommandType(b, 120)
    Message.MessageAddTargetGroup(b, TargetTypeDC.SERVER.value)
    Message.MessageAddClientType(b, TargetTypeDC.WEB.value)
    if rid is not None:
        Message.MessageAddRequestId(b, rid)
    b.Finish(Message.MessageEnd(b))
    return bytes(b.Output())


def _handle(frame: bytes) -> list[MessageDC]:
    server = WebSocketAsyncServer("localhost", 0)
    socket = _Socket()
    client = ConnectedClient(websocket=socket, group_type=TargetTypeDC.WEB, instance_id=7)
    asyncio.run(server.handle_message(frame, client, socket))
    return [deserialize_root_message(p) for p in socket.sent]


@pytest.mark.parametrize("request_id", ["req-1", None])
def test_an_unknown_command_is_answered_with_an_error(request_id):
    (reply,) = _handle(_unknown_command(request_id))
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.target_id == 7
    assert reply.request_id == request_id, "the pending request settles instead of timing out"
    assert "unreadable message" in reply.server_reply.error.message


def test_a_truncated_frame_is_answered_with_an_error():
    frame = serialize_root_message(
        MessageDC(instance_id=7, command_type=CommandTypeDC.PING, target_group=TargetTypeDC.SERVER, request_id="r")
    )
    (reply,) = _handle(frame[:6])
    assert reply.command_type == CommandTypeDC.ERROR


def test_a_readable_frame_is_still_handled():
    frame = serialize_root_message(
        MessageDC(instance_id=7, command_type=CommandTypeDC.PING, target_group=TargetTypeDC.SERVER)
    )
    assert _handle(frame) == []  # a ping to the server: nothing to forward, no error
