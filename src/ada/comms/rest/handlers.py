"""RPC handlers for the REST viewer transport.

Each handler takes a deserialized Message + the storage backend and
returns a serialized response Message (bytes), shaped exactly like the
WS path so the frontend's existing dispatch (handleFlatbufferMessage)
works unchanged.

v1 implements the viewer subset:
- LIST_FILE_OBJECTS  — list keys in the configured bucket/prefix
- VIEW_FILE_OBJECT   — fetch a key (assumed already GLB) and return it
- GET_SERVER_INFO    — static process info

Other command types (procedures, multi-client, server lifecycle) only
make sense in desktop mode and return an ERROR Message.
"""

from __future__ import annotations

import os
import threading
from collections.abc import Awaitable, Callable, Iterable
from pathlib import PurePosixPath

from ada.comms.fb.fb_server_gen import ServerProcessInfoDC
from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import (
    CommandTypeDC,
    ErrorDC,
    FileObjectDC,
    FilePurposeDC,
    FileTypeDC,
    MessageDC,
    SceneDC,
    SceneOperationsDC,
    ServerDC,
    ServerReplyDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.reply_to import reply_to
from ada.config import logger

from .converter import (
    HIDDEN_PREFIXES,
    derived_key_for,
    is_hidden_key,
    is_supported_source,
)
from .scope import Scope
from .storage import Storage

# The REST server has no persistent instance id; this is the value that
# appears in outgoing Messages so frontend logs are coherent.
SERVER_INSTANCE_ID = 0

# Direct mappings to wire-level FileTypeDC values.
_EXT_TO_TYPE: dict[str, FileTypeDC] = {
    ".ifc": FileTypeDC.IFC,
    ".glb": FileTypeDC.GLB,
    ".gltf": FileTypeDC.GLB,
    ".sqlite": FileTypeDC.SQLITE,
    ".db": FileTypeDC.SQLITE,
    ".xlsx": FileTypeDC.XLSX,
    ".csv": FileTypeDC.CSV,
    # An ADA Studio FEA object (ada.simulation.fea_object). FileTypeDC has no data type for it, so it rides
    # on IFC like the other formats the viewer tells apart by extension; it is opened from its menu ("Open
    # FEA object"), never loaded into the scene (``canOpenInScene`` is false for it). Without an entry
    # here it was stored and missing from Storage.
    ".adafea": FileTypeDC.IFC,
}

# Convertable CAD/FEM source formats with no dedicated FileTypeDC entry.
# We flag them as IFC on the wire so the frontend's "non-GLB → needs
# conversion" branch fires; the actual format is recoverable from the
# filename extension if needed.
#
# .sif, .sin and .rmed land here so the FEA picker buttons in the storage
# browser are reachable. FileTypeDC has no FEA-specific value, so
# they ride on IFC like the other convertable sources; the frontend
# discriminates off the extension (isFEAResult / isStreamingFEAResult)
# rather than the wire type.
_CONVERTABLE_AS_IFC: frozenset[str] = frozenset(
    {
        ".step",
        ".stp",
        ".xml",
        ".inp",
        ".fem",
        ".sat",
        ".acis",
        ".obj",
        ".stl",
        ".ply",
        ".dae",
        ".off",
        ".sif",
        ".sin",
        ".rmed",
        ".radanim",
    }
)


def _infer_file_type(key: str, extra_source_exts: frozenset[str] | None = None) -> FileTypeDC | None:
    ext = PurePosixPath(key).suffix.lower()
    if ext in _EXT_TO_TYPE:
        return _EXT_TO_TYPE[ext]
    if ext in _CONVERTABLE_AS_IFC:
        return FileTypeDC.IFC
    # Extensions advertised by capability workers' stream-reader plug-ins
    # (e.g. a solver result format a capability worker is online for). adapy core
    # doesn't know these statically, so they'd otherwise be silently
    # filtered out of the storage overview even though the upload
    # succeeded. Flag them as IFC so the same convert-or-pick-step UX
    # the other source formats use kicks in.
    if extra_source_exts and ext in extra_source_exts:
        return FileTypeDC.IFC
    # Any other source the server accepts (``is_supported_source``: every registered
    # converter's sources, bundles, streaming FEA decks) lists the same way. The sets
    # above are hand-kept and had drifted from it: a GeniE workspace (.gnx) uploaded
    # through "Upload and open" was stored and converted, then missing from Storage.
    if is_supported_source(key):
        return FileTypeDC.IFC
    return None


def _error_reply(message: MessageDC, msg: str) -> bytes:
    reply = reply_to(
        message,
        instance_id=SERVER_INSTANCE_ID,
        command_type=CommandTypeDC.ERROR,
        target_id=message.instance_id,
        server_reply=ServerReplyDC(
            reply_to=message.command_type,
            error=ErrorDC(code=1, message=msg),
        ),
    )
    return serialize_root_message(reply)


async def _handle_list_file_objects(
    message: MessageDC,
    storage: Storage,
    scope: Scope,
    extra_source_exts: frozenset[str] | None = None,
) -> bytes:
    # Skip the hidden namespaces in the STORAGE layer, as GET /files does: a scope can hold far more
    # derived blobs than files, and listing them only to drop them made the storage panel's load time
    # grow with the conversion history instead of with the files.
    files = await storage.list(scope, skip_prefixes=HIDDEN_PREFIXES)
    file_objects: list[FileObjectDC] = []
    for entry in files:
        # Hide internal blobs (derived cache + auto-disposed overlays) from the file list.
        if is_hidden_key(entry.key):
            continue
        ftype = _infer_file_type(entry.key, extra_source_exts)
        if ftype is None:
            continue
        file_objects.append(
            FileObjectDC(
                name=entry.key,
                file_type=ftype,
                purpose=FilePurposeDC.DESIGN,
                filepath=entry.key,
                last_modified=entry.last_modified or "",
            )
        )

    reply = reply_to(
        message,
        instance_id=SERVER_INSTANCE_ID,
        command_type=CommandTypeDC.SERVER_REPLY,
        target_id=message.instance_id,
        server=ServerDC(all_file_objects=file_objects),
        server_reply=ServerReplyDC(reply_to=CommandTypeDC.LIST_FILE_OBJECTS),
    )
    return serialize_root_message(reply)


async def _handle_view_file_object(message: MessageDC, storage: Storage, scope: Scope) -> bytes:
    key = ""
    if message.server is not None:
        key = (message.server.get_file_object_by_name or "").strip()
    if not key:
        return _error_reply(message, "view_file_object: missing file name")

    # Resolve the GLB to actually serve. A direct GLB key is served as-is;
    # for any other supported source we serve its sibling derived GLB if
    # it has been converted already. Frontend kicks off /api/convert when
    # the derived blob is missing.
    glb_key: str | None = None
    if PurePosixPath(key).suffix.lower() == ".glb":
        glb_key = key
    elif is_supported_source(key):
        candidate = derived_key_for(key)
        if await storage.exists(scope, candidate):
            glb_key = candidate

    if glb_key is None:
        return _error_reply(
            message,
            f"view_file_object: no GLB available for {key!r}; convert it first",
        )

    try:
        glb_bytes = await storage.get_bytes(scope, glb_key)
    except Exception as exc:  # obstore raises a generic Exception subclass on miss
        logger.warning("view_file_object: storage error for %s: %s", glb_key, exc)
        return _error_reply(message, f"view_file_object: storage error: {exc}")

    glb_file = FileObjectDC(
        name=key,
        file_type=FileTypeDC.GLB,
        purpose=FilePurposeDC.DESIGN,
        filepath=glb_key,
        filedata=glb_bytes,
    )
    reply = reply_to(
        message,
        instance_id=SERVER_INSTANCE_ID,
        command_type=CommandTypeDC.SERVER_REPLY,
        target_id=message.instance_id,
        server_reply=ServerReplyDC(
            reply_to=CommandTypeDC.VIEW_FILE_OBJECT,
            file_objects=[glb_file],
        ),
        scene=SceneDC(operation=SceneOperationsDC.REPLACE, current_file=glb_file),
    )
    return serialize_root_message(reply)


async def _handle_get_server_info(message: MessageDC, _storage: Storage, _scope: Scope) -> bytes:
    log_path = ""
    for handler in logger.handlers:
        if hasattr(handler, "baseFilename"):
            log_path = handler.baseFilename  # type: ignore[attr-defined]
            break

    # threading.get_ident() returns a 64-bit value on most platforms, but
    # the wire schema declares thread_id as int32. Mask to fit.
    thread_id = threading.get_ident() & 0x7FFFFFFF

    reply = reply_to(
        message,
        instance_id=SERVER_INSTANCE_ID,
        command_type=CommandTypeDC.SERVER_REPLY,
        target_id=message.instance_id,
        server_reply=ServerReplyDC(
            reply_to=CommandTypeDC.GET_SERVER_INFO,
            message="REST viewer API",
            process_info=ServerProcessInfoDC(
                pid=os.getpid(),
                thread_id=thread_id,
                log_file_path=log_path,
            ),
        ),
    )
    return serialize_root_message(reply)


_HANDLERS = {
    CommandTypeDC.LIST_FILE_OBJECTS: _handle_list_file_objects,
    CommandTypeDC.VIEW_FILE_OBJECT: _handle_view_file_object,
    CommandTypeDC.GET_SERVER_INFO: _handle_get_server_info,
}


async def dispatch(
    payload: bytes,
    storage: Storage,
    scope: Scope,
    *,
    exts_provider: Callable[[], Awaitable[Iterable[str]]] | None = None,
) -> bytes | None:
    """Deserialize, dispatch (passing the request's scope to handlers),
    return serialized response (or None for no-reply).

    ``exts_provider`` lazily yields the set of source extensions
    advertised by online capability workers. Only LIST_FILE_OBJECTS
    consumes it (to surface plug-in formats like .odb in the storage
    overview), so it is resolved *inside* that branch — every other
    command (server info, view-file, ...) skips the worker-registry read
    entirely, keeping worker-listing off the critical file-listing path.
    """

    message = deserialize_root_message(payload)
    handler = _HANDLERS.get(message.command_type)
    if handler is None:
        logger.info("REST: unsupported command_type %s", message.command_type)
        return _error_reply(message, f"command_type {message.command_type} not supported in REST mode")
    if message.command_type == CommandTypeDC.LIST_FILE_OBJECTS:
        extra_source_exts: frozenset[str] = frozenset()
        if exts_provider is not None:
            try:
                extra_source_exts = frozenset(await exts_provider())
            except Exception:
                logger.exception("rpc: failed to read worker-advertised exts")
        return await handler(message, storage, scope, extra_source_exts)
    return await handler(message, storage, scope)
