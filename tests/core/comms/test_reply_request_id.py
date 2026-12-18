"""Every reply a server sends in answer to a command echoes the command's ``request_id`` (via
``reply_to``); unsolicited pushes carry none."""

from __future__ import annotations

import pytest

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import CommandTypeDC, MessageDC, TargetTypeDC
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.reply_to import reply_to


def _command(command_type: CommandTypeDC, request_id: str, **extra) -> MessageDC:
    return MessageDC(
        instance_id=5,
        command_type=command_type,
        target_group=TargetTypeDC.SERVER,
        client_type=TargetTypeDC.WEB,
        request_id=request_id,
        **extra,
    )


def test_reply_to_echoes_request_id_and_refuses_override():
    incoming = _command(CommandTypeDC.LIST_PROCEDURES, "r-1")
    reply = reply_to(incoming, instance_id=99, command_type=CommandTypeDC.SERVER_REPLY)
    assert reply.request_id == "r-1"
    assert reply.command_type == CommandTypeDC.SERVER_REPLY
    with pytest.raises(TypeError):
        reply_to(incoming, request_id="other")


def test_reply_to_without_message_or_with_empty_id_omits_the_field():
    # An unsolicited push (no message being answered) and a command from an
    # older client that never set the field both serialize without request_id.
    for reply in (reply_to(None, command_type=CommandTypeDC.PING), reply_to(MessageDC(request_id=""))):
        decoded = deserialize_root_message(serialize_root_message(reply))
        assert decoded.request_id is None
