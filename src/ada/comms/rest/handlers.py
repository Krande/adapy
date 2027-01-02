"""RPC handlers for the REST viewer transport.

Each handler takes a deserialized Message + the storage backend and
returns a serialized response Message (bytes), shaped exactly like the
WS path so the frontend's existing dispatch (handleFlatbufferMessage)
works unchanged.

The commands themselves are the shared handlers in
:mod:`ada.comms.msg_handling.command_registry` (LIST_FILE_OBJECTS, VIEW_FILE_OBJECT,
GET_SERVER_INFO); this module is the REST context they run in: the request scope's
storage is the file source. Other command types (procedures, multi-client, server
lifecycle) only make sense in desktop mode and get an ERROR Message.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from pathlib import PurePosixPath

from ada.comms.fb_wrap_deserializer import deserialize_root_message
from ada.comms.fb_wrap_model_gen import (
    FileObjectDC,
    FilePurposeDC,
    FileTypeDC,
    MessageDC,
    SceneOperationsDC,
)
from ada.comms.fb_wrap_serializer import serialize_root_message
from ada.comms.msg_handling.command_registry import (
    SHARED_COMMANDS,
    CommandError,
    answer,
)
from ada.config import logger

from .converter import (
    HIDDEN_PREFIXES,
    derived_key_for,
    is_hidden_key,
    is_supported_source,
)
from .derived_cache import is_usable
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


class MalformedEnvelope(ValueError):
    """The request body is not a message this server can read: a truncated buffer, or an enum
    value (command, target) it does not know. The client's error, not the server's."""


class _RestCommands:
    """The REST transport's :class:`~ada.comms.msg_handling.command_registry.CommandContext`: the
    request scope's storage is the file source."""

    instance_id = SERVER_INSTANCE_ID
    server_label = "REST viewer API"
    view_operation = SceneOperationsDC.REPLACE

    def __init__(
        self,
        storage: Storage,
        scope: Scope,
        exts_provider: Callable[[], Awaitable[Iterable[str]]] | None,
        may_view: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self.storage = storage
        self.scope = scope
        self.exts_provider = exts_provider
        self.may_view = may_view

    def reply_target(self, message: MessageDC) -> dict:
        return {"target_id": message.instance_id}

    async def _extra_source_exts(self) -> frozenset[str]:
        if self.exts_provider is None:
            return frozenset()
        try:
            return frozenset(await self.exts_provider())
        except Exception:
            logger.exception("rpc: failed to read worker-advertised exts")
            return frozenset()

    async def list_file_objects(self) -> list[FileObjectDC]:
        # Skip the hidden namespaces in the STORAGE layer, as GET /files does: a scope can hold far
        # more derived blobs than files, and listing them only to drop them made the storage panel's
        # load time grow with the conversion history instead of with the files.
        files = await self.storage.list(self.scope, skip_prefixes=HIDDEN_PREFIXES)
        extra_source_exts = await self._extra_source_exts()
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
        return file_objects

    async def view_file_object(self, key: str) -> FileObjectDC:
        # A direct GLB key is served as-is; any other supported source is served by its derived GLB
        # once it has been converted. The frontend starts /api/convert when that is missing.
        if self.may_view is not None:
            await self.may_view(key)
        glb_key: str | None = None
        if PurePosixPath(key).suffix.lower() == ".glb":
            glb_key = key
        elif is_supported_source(key):
            candidate = derived_key_for(key)
            if await is_usable(self.storage, self.scope, key, candidate):
                glb_key = candidate
        if glb_key is None:
            raise CommandError(f"view_file_object: no GLB available for {key!r}; convert it first")
        try:
            glb_bytes = await self.storage.get_bytes(self.scope, glb_key)
        except Exception as exc:
            logger.warning("view_file_object: storage error for %s: %s", glb_key, exc)
            raise CommandError("view_file_object: storage error") from exc
        return FileObjectDC(
            name=key,
            file_type=FileTypeDC.GLB,
            purpose=FilePurposeDC.DESIGN,
            filepath=glb_key,
            filedata=glb_bytes,
        )


async def dispatch(
    payload: bytes,
    storage: Storage,
    scope: Scope,
    *,
    exts_provider: Callable[[], Awaitable[Iterable[str]]] | None = None,
    may_view: Callable[[str], Awaitable[None]] | None = None,
) -> bytes | None:
    """Deserialize, answer through the shared command handlers
    (:mod:`ada.comms.msg_handling.command_registry`) and return the serialized reply (or None for
    no reply). Commands this transport does not serve get an ERROR reply.

    ``exts_provider`` lazily yields the source extensions online capability workers advertise. Only
    LIST_FILE_OBJECTS reads it (to list plug-in formats like .odb), so no other command pays for the
    worker-registry read.

    ``may_view`` is awaited with the key of a file before it is read, and raises when the caller may
    not see it; what it raises is the caller's to answer.
    """
    try:
        message = deserialize_root_message(payload)
    except Exception as exc:  # noqa: BLE001 - whatever the generated accessors raise on bad bytes
        raise MalformedEnvelope(f"unreadable message ({type(exc).__name__})") from exc
    if message.command_type not in SHARED_COMMANDS:
        logger.info("REST: unsupported command_type %s", message.command_type)
    reply = await answer(message, _RestCommands(storage, scope, exts_provider, may_view), transport="REST")
    return serialize_root_message(reply) if reply is not None else None
