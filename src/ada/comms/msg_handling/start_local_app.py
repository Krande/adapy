from __future__ import annotations

import os
import pathlib
from typing import TYPE_CHECKING

from ada.comms.fb_wrap_model_gen import MessageDC
from ada.config import logger

if TYPE_CHECKING:
    from ada.comms.wsock.server import ConnectedClient, WebSocketAsyncServer


def start_local_app(server: WebSocketAsyncServer, client: ConnectedClient, message: MessageDC) -> None:
    """Open a file the server listed itself with the app the OS associates with it.

    Only such a file (see ``SceneBackend.listed_paths``): the path comes from the client, and opening
    whatever a client names would let any page that reaches the socket open a file of its choosing.
    Entries a client added to the scene (UPDATE_SERVER, and the GLB/SQLite files it attached) never
    count, so a client cannot widen what may be opened."""
    from ada.comms.msg_handling.on_error_reply import on_error_reply

    requested = message.server.start_file_in_local_app.filepath
    resolved = pathlib.Path(requested).resolve() if requested else None
    if resolved is None or resolved not in server.scene.listed_paths:
        logger.warning(f"Refused to open {requested!r}: not a file this server listed")
        on_error_reply(server, client, f"not a file this server listed: {requested}", request_message=message)
        return
    os.startfile(str(resolved))
