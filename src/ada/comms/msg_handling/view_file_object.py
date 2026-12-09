from __future__ import annotations

import io
from typing import TYPE_CHECKING

import trimesh

from ada.comms.fb_wrap_model_gen import (
    CommandTypeDC,
    FileObjectDC,
    FileTypeDC,
    SceneDC,
    ServerReplyDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.command_registry import CommandError
from ada.comms.msg_handling.reply_to import reply_to
from ada.config import logger

if TYPE_CHECKING:
    from ada.comms.wsock.server import ConnectedClient, WebSocketAsyncServer


def glb_file_object(server: WebSocketAsyncServer, file_object_name: str) -> FileObjectDC:
    """The GLB the viewer is sent for ``file_object_name``, its bytes in ``filedata``. Keeps the
    GLB's metadata as the scene's mesh metadata (what MESH_INFO_CALLBACK answers from)."""
    result = server.scene.get_file_object(file_object_name)
    if result is None:
        raise CommandError(f"File object {file_object_name} not found")
    glb_file_obj = result.glb_file if result.file_type != FileTypeDC.GLB else result

    scene = trimesh.load(glb_file_obj.filepath)
    with io.BytesIO() as data:
        scene.export(file_obj=data, file_type="glb")
        glb = FileObjectDC(
            name=glb_file_obj.name, file_type=FileTypeDC.GLB, purpose=glb_file_obj.purpose, filedata=data.getvalue()
        )
    server.scene.mesh_meta = scene.metadata
    return glb


def view_file_object(server: WebSocketAsyncServer, client: ConnectedClient, file_object_name: str) -> None:
    """Push the GLB for ``file_object_name`` to ``client`` unasked (after a procedure produced it).
    A VIEW_FILE_OBJECT command is answered by the shared handler
    (:mod:`ada.comms.msg_handling.command_registry`)."""
    logger.info(f"Pushing file object {file_object_name} to {client.instance_id}")
    glb = glb_file_object(server, file_object_name)
    msg = reply_to(
        None,
        instance_id=server.instance_id,
        command_type=CommandTypeDC.SERVER_REPLY,
        server_reply=ServerReplyDC(reply_to=CommandTypeDC.VIEW_FILE_OBJECT, file_objects=[glb]),
        scene=SceneDC(current_file=glb),
        target_id=client.instance_id,
        target_group=client.group_type,
    )
    server.send_message_threadsafe(client, serialize_root_message(msg))
