"""May a stored STEP result be handed out, by the writer it names?

adacpp's STEP writers (0.44 to 0.63.0; later ones for some shapes) can write a file no CAD kernel finds a solid in,
count its solids as written, and such files are stored as the result of a conversion, by the worker and by browsers.
All of them open the file with the same description, whatever the source was; adapy's own writers and the CAD kernel's
do not. So a stored STEP file that opens with it is not used, and its source is converted again, unless the record
stored with it says that its writer had passed the check of its own output (``ada.cadit.step._native_audit``).

Only the first bytes are read, and only of STEP files. Stdlib-only: the API's image has no CAD package.
"""

from __future__ import annotations

import re
import zlib
from collections.abc import Mapping
from typing import Any

#: How much of a stored file is read: the description is the first statement of its header.
HEAD_BYTES = 4096

#: The key of a result's record that says its writer had passed the check. Only the server's own worker sets it.
CHECKED_KEY = "step_writer_checked"

_UNCHECKED = re.compile(
    rb"\A\s*ISO-10303-21\s*;\s*HEADER\s*;\s*FILE_DESCRIPTION\s*\(\s*\(\s*'adacpp native STEP->STEP'"
)

REASON = "written by a STEP writer that can leave a file without readable solids"


def is_step_key(key: str) -> bool:
    """Whether a storage key names a STEP file."""
    return key.lower().endswith((".step", ".stp"))


def head_of(raw: bytes) -> bytes:
    """The first bytes of a file as it is, from those of the stored object, which may be gzipped."""
    if raw[:2] != b"\x1f\x8b":
        return raw[:HEAD_BYTES]
    try:
        return zlib.decompressobj(wbits=31).decompress(raw, HEAD_BYTES)
    except zlib.error:
        return b""


def names_native_writer(raw: bytes) -> bool:
    """Whether a file whose stored form starts with ``raw`` was written by one of adacpp's STEP writers."""
    return _UNCHECKED.match(head_of(raw)) is not None


def step_result_fault(key: str, raw: bytes, record: Mapping[str, Any] | None = None) -> str | None:
    """Why the STEP file stored at ``key`` is not to be used, or None. ``raw``: the first bytes of the stored
    object, or of an upload. ``record``: what is stored with a result; none for an upload, whose word is not taken."""
    if not is_step_key(key) or (record or {}).get(CHECKED_KEY) is True:
        return None
    return REASON if names_native_writer(raw) else None


async def stored_step_fault(storage, scope, key: str, record: Mapping[str, Any] | None = None) -> str | None:
    """:func:`step_result_fault` of a stored object, read from ``storage``: one small range of a STEP file, and
    nothing at all of any other or of one whose record vouches for it."""
    if not is_step_key(key) or (record or {}).get(CHECKED_KEY) is True:
        return None
    return step_result_fault(key, await storage.get_range(scope, key, 0, HEAD_BYTES), record)


def record_entry(key: str, raw: bytes) -> dict[str, bool]:
    """What the worker adds to the record of a result it made itself: it uses adacpp's writers only after their
    check, so one that has their description is good."""
    return {CHECKED_KEY: True} if is_step_key(key) and names_native_writer(raw) else {}


def kept_entry(record: Mapping[str, Any] | None) -> dict[str, bool]:
    """What a new record of the same file, moved, takes over from its ``record``."""
    return {CHECKED_KEY: True} if (record or {}).get(CHECKED_KEY) is True else {}


__all__ = [
    "CHECKED_KEY",
    "HEAD_BYTES",
    "REASON",
    "head_of",
    "is_step_key",
    "kept_entry",
    "names_native_writer",
    "record_entry",
    "step_result_fault",
    "stored_step_fault",
]
