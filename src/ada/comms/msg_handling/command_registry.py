"""The FlatBuffers commands both transports answer, written once.

The viewer sends the same commands over the local websocket server and over the REST API's
``POST /api/rpc``. A command both serve has one handler here, ``handler(message, ctx) -> MessageDC |
None``. The :class:`CommandContext` supplies what differs between the transports: where the files
come from, how the server names itself, and whom a reply is addressed to. Each transport
deserializes the message, calls :func:`answer` and delivers what it returns.

A command a transport does not serve is refused with an ERROR reply that echoes the request's
``request_id``, so the client's pending request settles instead of timing out.

Stdlib and the generated wire types only at import: the slim API image runs this.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Awaitable, Callable, Mapping
from typing import Any, Protocol

from ada.comms.fb_wrap_model_gen import (
    CommandTypeDC,
    ErrorDC,
    FileObjectDC,
    MessageDC,
    SceneDC,
    SceneOperationsDC,
    ServerDC,
    ServerProcessInfoDC,
    ServerReplyDC,
)
from ada.comms.msg_handling.reply_to import reply_to


class CommandError(Exception):
    """A command that cannot be answered as asked (a missing file, say): an ERROR reply with this
    message, not a server failure."""


class CommandContext(Protocol):
    """What a transport supplies to the shared handlers."""

    #: How the server identifies itself in a reply (``Message.instance_id``).
    instance_id: int
    #: The ``ServerReply.message`` of a GET_SERVER_INFO answer.
    server_label: str
    #: The scene operation a VIEW_FILE_OBJECT answer asks the viewer to apply.
    view_operation: SceneOperationsDC | None

    def reply_target(self, message: MessageDC) -> Mapping[str, Any]:
        """``target_id`` / ``target_group`` for a reply to ``message``."""

    async def list_file_objects(self) -> list[FileObjectDC]:
        """The files the viewer may open."""

    async def view_file_object(self, name: str) -> FileObjectDC:
        """The GLB to show for ``name``, its bytes in ``filedata``. :class:`CommandError` when there
        is none."""


Handler = Callable[[MessageDC, CommandContext], Awaitable[MessageDC | None]]


def _reply(message: MessageDC, ctx: CommandContext, **fields: Any) -> MessageDC:
    return reply_to(message, instance_id=ctx.instance_id, **ctx.reply_target(message), **fields)


def error_reply(message: MessageDC | None, ctx: CommandContext, text: str, code: int | None = 1) -> MessageDC:
    """An ERROR answering ``message`` (``None`` when it could not be read at all)."""
    target = ctx.reply_target(message) if message is not None else {}
    return reply_to(
        message,
        instance_id=ctx.instance_id,
        command_type=CommandTypeDC.ERROR,
        **target,
        server_reply=ServerReplyDC(
            reply_to=message.command_type if message is not None else None,
            error=ErrorDC(code=code, message=text),
        ),
    )


async def list_file_objects(message: MessageDC, ctx: CommandContext) -> MessageDC:
    return _reply(
        message,
        ctx,
        command_type=CommandTypeDC.SERVER_REPLY,
        server=ServerDC(all_file_objects=await ctx.list_file_objects()),
        server_reply=ServerReplyDC(reply_to=CommandTypeDC.LIST_FILE_OBJECTS),
    )


async def view_file_object(message: MessageDC, ctx: CommandContext) -> MessageDC:
    name = ((message.server.get_file_object_by_name if message.server is not None else None) or "").strip()
    if not name:
        raise CommandError("view_file_object: missing file name")
    glb = await ctx.view_file_object(name)
    return _reply(
        message,
        ctx,
        command_type=CommandTypeDC.SERVER_REPLY,
        server_reply=ServerReplyDC(reply_to=CommandTypeDC.VIEW_FILE_OBJECT, file_objects=[glb]),
        scene=SceneDC(operation=ctx.view_operation, current_file=glb),
    )


async def get_server_info(message: MessageDC, ctx: CommandContext) -> MessageDC:
    from ada.config import logger

    log_path = next((h.baseFilename for h in logger.handlers if hasattr(h, "baseFilename")), "")
    return _reply(
        message,
        ctx,
        command_type=CommandTypeDC.SERVER_REPLY,
        server_reply=ServerReplyDC(
            reply_to=CommandTypeDC.GET_SERVER_INFO,
            message=ctx.server_label,
            # The wire schema declares thread_id int32; get_ident() is pointer-sized.
            process_info=ServerProcessInfoDC(
                pid=os.getpid(), thread_id=threading.get_ident() & 0x7FFFFFFF, log_file_path=log_path
            ),
        ),
    )


#: The commands every transport answers the same way.
SHARED_COMMANDS: Mapping[CommandTypeDC, Handler] = {
    CommandTypeDC.LIST_FILE_OBJECTS: list_file_objects,
    CommandTypeDC.VIEW_FILE_OBJECT: view_file_object,
    CommandTypeDC.GET_SERVER_INFO: get_server_info,
}


def refusal(message: MessageDC, ctx: CommandContext, transport: str) -> MessageDC:
    """The answer to a command ``transport`` does not serve."""
    return error_reply(message, ctx, f"command_type {message.command_type} not supported in {transport} mode")


async def answer(message: MessageDC, ctx: CommandContext, *, transport: str) -> MessageDC | None:
    """``message``'s reply from its shared handler: an ERROR for a :class:`CommandError` or for a
    command not shared (the transport's own commands are its own to answer before this)."""
    handler = SHARED_COMMANDS.get(message.command_type)
    if handler is None:
        return refusal(message, ctx, transport)
    try:
        return await handler(message, ctx)
    except CommandError as exc:
        return error_reply(message, ctx, str(exc))


__all__ = [
    "SHARED_COMMANDS",
    "CommandContext",
    "CommandError",
    "Handler",
    "answer",
    "error_reply",
    "refusal",
]
