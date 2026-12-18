"""Every command ``POST /api/rpc`` is sent is either answered or refused, and a command it serves has
one handler (``command_registry.SHARED_COMMANDS``). A command it does not serve must still settle the
client's pending request: an ERROR reply echoing its request_id, never silence and never an
exception out of the transport."""

from __future__ import annotations

import asyncio

import pytest

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import CommandTypeDC, MessageDC, ServerDC, TargetTypeDC
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.command_registry import SHARED_COMMANDS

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
    """A new command type is a decision: serve it, or let the transport refuse it."""
    assert NOT_COMMANDS.isdisjoint(set(SHARED_COMMANDS))
