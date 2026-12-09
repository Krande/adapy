"""Every command is either answered or refused, on both transports, and a command both serve is
answered by the same handler (``command_registry.SHARED_COMMANDS``).

The websocket server and ``POST /api/rpc`` once had separate copies of the shared commands, which
drifted (the websocket's GET_SERVER_INFO reply named the client as its sender). A command a
transport does not serve must still settle the client's pending request: an ERROR reply echoing
its request_id, never silence and never an exception out of the transport."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import pytest

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import CommandTypeDC, MessageDC, ServerDC, TargetTypeDC
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.command_registry import SHARED_COMMANDS
from ada.comms.msg_handling.default_on_message import WS_COMMANDS, default_on_message

#: Replies and pushes: what a server sends, never what it is asked.
NOT_COMMANDS = {CommandTypeDC.SERVER_REPLY, CommandTypeDC.ERROR, CommandTypeDC.MESH_INFO_REPLY}


def _command(command_type: CommandTypeDC, **extra) -> MessageDC:
    return MessageDC(
        instance_id=5,
        command_type=command_type,
        target_group=TargetTypeDC.SERVER,
        client_type=TargetTypeDC.WEB,
        request_id="r-1",
        **extra,
    )


def test_the_websocket_serves_no_shared_command_on_its_own():
    assert not set(WS_COMMANDS) & set(SHARED_COMMANDS)


@dataclass
class _Scene:
    file_objects: list = field(default_factory=list)

    def get_file_object(self, name):
        return None


@dataclass
class _WsServer:
    instance_id: int = 99
    debug: bool = False
    scene: _Scene = field(default_factory=_Scene)
    sent: list = field(default_factory=list)

    def send_message_threadsafe(self, client, payload: bytes) -> None:
        self.sent.append(payload)


@dataclass
class _WsClient:
    instance_id: int = 5
    group_type: TargetTypeDC = TargetTypeDC.WEB


UNSERVED_WS = [c for c in CommandTypeDC if c not in WS_COMMANDS and c not in SHARED_COMMANDS]


@pytest.mark.parametrize("command", UNSERVED_WS, ids=lambda c: c.name)
def test_the_websocket_refuses_what_it_does_not_serve(command):
    server = _WsServer()
    default_on_message(server, _WsClient(), serialize_root_message(_command(command)))
    (reply,) = [deserialize_root_message(p) for p in server.sent]
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.request_id == "r-1"


@pytest.mark.parametrize(
    "command", [CommandTypeDC.LIST_FILE_OBJECTS, CommandTypeDC.GET_SERVER_INFO], ids=lambda c: c.name
)
def test_the_websocket_answers_the_shared_commands(command):
    server = _WsServer()
    default_on_message(server, _WsClient(), serialize_root_message(_command(command)))
    (reply,) = [deserialize_root_message(p) for p in server.sent]
    assert reply.command_type == CommandTypeDC.SERVER_REPLY
    assert reply.server_reply.reply_to == command


def test_a_websocket_view_of_an_unknown_file_is_an_error():
    server = _WsServer()
    message = _command(CommandTypeDC.VIEW_FILE_OBJECT, server=ServerDC(get_file_object_by_name="nope"))
    default_on_message(server, _WsClient(), serialize_root_message(message))
    (reply,) = [deserialize_root_message(p) for p in server.sent]
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.request_id == "r-1"


class _Storage:
    async def list(self, scope, *, skip_prefixes=()):
        return []

    async def exists(self, scope, key):
        return False


def _rest(message: MessageDC) -> MessageDC:
    pytest.importorskip("fastapi")
    from ada.comms.rest.handlers import dispatch
    from ada.comms.rest.scope import Scope

    payload = asyncio.run(dispatch(serialize_root_message(message), _Storage(), Scope.shared()))
    assert payload is not None, "every command gets a reply over REST"
    return deserialize_root_message(payload)


@pytest.mark.parametrize("command", [c for c in CommandTypeDC if c not in SHARED_COMMANDS], ids=lambda c: c.name)
def test_rest_refuses_what_it_does_not_serve(command):
    reply = _rest(_command(command))
    assert reply.command_type == CommandTypeDC.ERROR
    assert reply.request_id == "r-1"


@pytest.mark.parametrize(
    "command", [CommandTypeDC.LIST_FILE_OBJECTS, CommandTypeDC.GET_SERVER_INFO], ids=lambda c: c.name
)
def test_rest_answers_the_shared_commands(command):
    reply = _rest(_command(command))
    assert reply.command_type == CommandTypeDC.SERVER_REPLY
    assert reply.server_reply.reply_to == command
    assert reply.request_id == "r-1"


def test_a_rest_view_of_an_unconverted_file_is_an_error():
    reply = _rest(_command(CommandTypeDC.VIEW_FILE_OBJECT, server=ServerDC(get_file_object_by_name="m/a.step")))
    assert reply.command_type == CommandTypeDC.ERROR
    assert "convert it first" in reply.server_reply.error.message


def test_every_command_kind_is_accounted_for():
    """A new command type is a decision: serve it on a transport, or let both refuse it."""
    served = set(WS_COMMANDS) | set(SHARED_COMMANDS)
    assert NOT_COMMANDS.isdisjoint(served)
