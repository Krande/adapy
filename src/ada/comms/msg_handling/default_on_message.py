from __future__ import annotations

import asyncio
import traceback
from collections.abc import Callable
from typing import TYPE_CHECKING

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import (
    CommandTypeDC,
    FileObjectDC,
    MessageDC,
    TargetTypeDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.command_registry import SHARED_COMMANDS, answer
from ada.comms.msg_handling.delete_file_object import delete_file_object
from ada.comms.msg_handling.fea_sources import (
    get_fea_blob,
    get_fea_manifest,
    register_fea_source,
)
from ada.comms.msg_handling.kernel_calls import call_kernel
from ada.comms.msg_handling.list_procedural_models import list_procedural_models
from ada.comms.msg_handling.list_procedures import list_procedures
from ada.comms.msg_handling.list_web_clients import list_web_clients_func
from ada.comms.msg_handling.load_procedural_model import load_procedural_model
from ada.comms.msg_handling.mesh_info_callback import mesh_info_callback
from ada.comms.msg_handling.on_error_reply import on_error_reply
from ada.comms.msg_handling.run_procedure import run_procedure
from ada.comms.msg_handling.save_procedural_model import save_procedural_model
from ada.comms.msg_handling.shutdown_server import shutdown_server_func
from ada.comms.msg_handling.start_local_app import start_local_app
from ada.comms.msg_handling.update_scene import update_scene
from ada.comms.msg_handling.update_server import update_server
from ada.comms.msg_handling.view_file_object import glb_file_object
from ada.comms.msg_handling.viewer_control import handle_viewer_message
from ada.config import logger

if TYPE_CHECKING:
    from ada.comms.wsock.server import ConnectedClient, WebSocketAsyncServer


class _WsCommands:
    """The websocket transport's :class:`~ada.comms.msg_handling.command_registry.CommandContext`:
    the server's own scene is the file source, and a reply goes to the client that asked."""

    server_label = "Server info retrieved successfully"
    #: Unset (ADD) on this transport, as it always was: the viewer adds the GLB it is sent.
    view_operation = None

    def __init__(self, server: WebSocketAsyncServer, client: ConnectedClient) -> None:
        self.server = server
        self.client = client
        self.instance_id = server.instance_id

    def reply_target(self, message: MessageDC) -> dict:
        return {"target_id": self.client.instance_id, "target_group": self.client.group_type}

    async def list_file_objects(self) -> list[FileObjectDC]:
        return list(self.server.scene.file_objects)

    async def view_file_object(self, name: str) -> FileObjectDC:
        return glb_file_object(self.server, name)


def _update_scene(server, client, message: MessageDC) -> None:
    if message.scene.current_file is not None:
        update_scene(server, client, message.scene.current_file)


#: The commands only this transport serves (the local server's scene, procedures, lifecycle).
#: The shared ones are in ``command_registry.SHARED_COMMANDS``; anything else is refused.
WS_COMMANDS: dict[CommandTypeDC, Callable[[WebSocketAsyncServer, ConnectedClient, MessageDC], None]] = {
    CommandTypeDC.UPDATE_SCENE: _update_scene,
    CommandTypeDC.UPDATE_SERVER: lambda server, client, m: update_server(server, client, m.server.new_file_object),
    CommandTypeDC.MESH_INFO_CALLBACK: mesh_info_callback,
    CommandTypeDC.LIST_PROCEDURES: list_procedures,
    CommandTypeDC.RUN_PROCEDURE: run_procedure,
    CommandTypeDC.DELETE_FILE_OBJECT: delete_file_object,
    CommandTypeDC.START_FILE_IN_LOCAL_APP: start_local_app,
    CommandTypeDC.LIST_WEB_CLIENTS: list_web_clients_func,
    CommandTypeDC.SHUTDOWN_SERVER: shutdown_server_func,
    CommandTypeDC.SAVE_PROCEDURAL_MODEL: save_procedural_model,
    CommandTypeDC.LIST_PROCEDURAL_MODELS: list_procedural_models,
    CommandTypeDC.LOAD_PROCEDURAL_MODEL: load_procedural_model,
    CommandTypeDC.REGISTER_FEA_SOURCE: register_fea_source,
    CommandTypeDC.GET_FEA_MANIFEST: get_fea_manifest,
    CommandTypeDC.GET_FEA_BLOB: get_fea_blob,
    CommandTypeDC.CALL_KERNEL: call_kernel,
    CommandTypeDC.VIEWER_COMMAND: handle_viewer_message,
    CommandTypeDC.VIEWER_ANSWER: handle_viewer_message,
    CommandTypeDC.VIEWER_STATE: handle_viewer_message,
}


#: Commands only a local (Python-side) client may send. UPDATE_SERVER adds a file at a path the
#: client names to the scene, and REGISTER_FEA_SOURCE lets every file under a directory the client
#: names be read back with GET_FEA_BLOB: from a web page either would expose this machine's files.
LOCAL_ONLY_COMMANDS: frozenset[CommandTypeDC] = frozenset(
    {CommandTypeDC.UPDATE_SERVER, CommandTypeDC.REGISTER_FEA_SOURCE}
)


def is_web_sender(client: ConnectedClient, message: MessageDC) -> bool:
    """Whether ``message`` may come from a web page: the connection is one (see
    ``ConnectedClient.is_web``), or the message says it is."""
    is_web = getattr(client, "is_web", None)
    if is_web is None:  # a client object without the property: go by its declared type
        is_web = client.group_type == TargetTypeDC.WEB
    return bool(is_web) or message.client_type == TargetTypeDC.WEB


def default_on_message(server: WebSocketAsyncServer, client: ConnectedClient, message_data: bytes) -> None:
    # Replies echo the request_id of the command they answer (see reply_to). The
    # parsed message is kept outside the try so the error path can still echo it
    # when the handler fails after parsing.
    message = None
    try:
        message = deserialize_root_message(message_data)
        if message.command_type in LOCAL_ONLY_COMMANDS and is_web_sender(client, message):
            logger.warning(f"Refused {message.command_type.name} from web client {client.instance_id}")
            on_error_reply(
                server,
                client,
                error_message=f"{message.command_type.name} is only accepted from a local client",
                request_message=message,
            )
            return
        own = WS_COMMANDS.get(message.command_type)
        if own is not None:
            own(server, client, message)
            return
        if message.command_type not in SHARED_COMMANDS:
            logger.error(f"Unknown command type: {message.command_type}")
        # Runs on a worker thread (the server offloads on_message), so it has no loop of its own.
        reply = asyncio.run(answer(message, _WsCommands(server, client), transport="websocket"))
        if reply is not None:
            server.send_message_threadsafe(client, serialize_root_message(reply))

    except Exception as e:
        trace_str = traceback.format_exc()
        logger.error(f"Error handling message: {e}")
        if server.debug:
            logger.error(trace_str)
        on_error_reply(server, client, error_message=str(e), request_message=message)
