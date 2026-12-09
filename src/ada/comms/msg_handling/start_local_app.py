from __future__ import annotations

import os
import pathlib
from typing import TYPE_CHECKING

from ada.comms.fb_wrap_model_gen import MessageDC
from ada.config import logger

if TYPE_CHECKING:
    from ada.comms.wsock.server import ConnectedClient, WebSocketAsyncServer


def _known_paths(server: WebSocketAsyncServer) -> set[pathlib.Path]:
    """The files this server has listed to its viewers (and the GLB/IFC sidecars they carry)."""
    out: set[pathlib.Path] = set()
    stack = list(server.scene.file_objects)
    while stack:
        fo = stack.pop()
        if fo is None:
            continue
        if fo.filepath:
            out.add(pathlib.Path(fo.filepath).resolve())
        stack += [fo.glb_file, fo.ifcsqlite_file]
    return out


def start_local_app(server: WebSocketAsyncServer, client: ConnectedClient, message: MessageDC) -> None:
    """Open a file the server listed in its scene with the app the OS associates with it.

    Only such a file: the path comes from the client, and opening whatever a client names would let
    any page that reaches the socket run a file of its choosing."""
    from ada.comms.msg_handling.on_error_reply import on_error_reply

    requested = message.server.start_file_in_local_app.filepath
    if not requested or pathlib.Path(requested).resolve() not in _known_paths(server):
        logger.warning(f"Refused to open {requested!r}: not a file this server listed")
        on_error_reply(server, client, f"not a file this server listed: {requested}", request_message=message)
        return
    os.startfile(requested)
