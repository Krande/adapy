"""Large JSON values written, and carried over, as text.

The scene extras of a FE mesh name every element and node (``id_hierarchy``) and give each its
draw range (``draw_ranges_node<k>``): millions of entries, each a list and two strings once it is a
Python object. A :class:`JsonText` is such a value already encoded. :class:`HeldTexts` lets
``json.dumps`` write the rest of the document with a short placeholder in its place and then puts
the text where the placeholder stands, so the file is the one ``json.dumps`` alone would write.
"""

from __future__ import annotations

import json
import re
import struct
import uuid
from json.encoder import encode_basestring_ascii
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    import trimesh

_GLB_MAGIC = 0x46546C67
_CHUNK_JSON = 0x4E4F534A

#: The large maps of the scene extras, where they are flat: strings and arrays, no object inside.
#: A string holds this pattern only with its quotes escaped, so a match is always a real key. The
#: possessive quantifiers keep the matcher from remembering a way back for each entry.
_LARGE_MAPS = re.compile(
    rb'"(?:id_hierarchy|draw_ranges_node\d+)"\s*:\s*(\{(?:[^"{}]++|"(?:[^"\\]++|\\.)*+")*+\})', re.DOTALL
)


def quoted(values: Iterable[Any]) -> list[str]:
    """Each value as JSON, the way ``json.dumps`` writes it."""
    values = list(values)
    try:
        return list(map(encode_basestring_ascii, values))
    except TypeError:  # not all of them strings
        return [json.dumps(v) for v in values]


class JsonText:
    """One JSON value as encoded text, in parts."""

    __slots__ = ("parts",)

    def __init__(self, parts: Iterable[bytes | memoryview]):
        self.parts = list(parts)

    @classmethod
    def object_of(cls, members: Iterable[str]) -> JsonText:
        """The object of ``members``, each some ``"key":value`` members joined by commas."""
        parts = [b"{"]
        for text in members:
            if len(parts) > 1:
                parts.append(b",")
            parts.append(text.encode("ascii"))
        parts.append(b"}")
        return cls(parts)

    def __bytes__(self) -> bytes:
        return b"".join(self.parts)


class HeldTexts:
    """The texts of one document, each held behind a placeholder until the document is encoded."""

    def __init__(self):
        self._token = uuid.uuid4().hex
        self._texts: list[JsonText] = []

    def hold(self, value: Any) -> str:
        """The placeholder of a :class:`JsonText`. Raises TypeError for anything else, as the
        ``default`` of ``json.dumps`` should."""
        if not isinstance(value, JsonText):
            raise TypeError(f"Object of type {type(value).__name__} is not JSON serializable")
        self._texts.append(value)
        return f"{self._token}:{len(self._texts) - 1}"

    def fill(self, encoded: bytes) -> list[bytes | memoryview]:
        """``encoded`` with each text in its placeholder's place, padded with spaces to four bytes
        (a GLB's JSON chunk), in parts."""
        parts: list[bytes | memoryview] = []
        end = 0
        for found in re.finditer(rb'"%s:(\d+)"' % self._token.encode(), encoded):
            parts.append(encoded[end : found.start()])
            parts.extend(self._texts[int(found[1])].parts)
            end = found.end()
        parts.append(encoded[end:].rstrip(b" "))
        parts.append(b" " * (-sum(map(len, parts)) % 4))
        return parts

    def dump(self, tree: dict) -> list[bytes | memoryview]:
        """The JSON chunk of ``tree``, in parts; any value in it may be a :class:`JsonText`."""
        return self.fill(json.dumps(tree, separators=(",", ":"), default=self.hold).encode("utf-8"))

    def load(self, encoded: bytes) -> dict:
        """The glTF tree of a JSON chunk, with a placeholder for each large map of the extras.
        :meth:`dump` writes it back with the maps' own text, which is never parsed."""
        view = memoryview(encoded)
        parts: list[bytes | memoryview] = []
        end = 0
        for found in _LARGE_MAPS.finditer(encoded):
            start, stop = found.span(1)
            parts += [view[end:start], b'"%s"' % self.hold(JsonText([view[start:stop]])).encode()]
            end = stop
        parts.append(view[end:])
        return json.loads(b"".join(parts).decode("utf-8"))


def export_scene_glb(scene: trimesh.Scene, extras: dict[str, Any], **export_options) -> bytes:
    """``scene.export(file_type="glb")`` with ``extras`` written into the scene extras after
    ``scene.metadata``. Those that are a :class:`JsonText` are never made Python objects."""
    held = HeldTexts()
    metadata = dict(scene.metadata)
    scene.metadata.update({k: held.hold(v) if isinstance(v, JsonText) else v for k, v in extras.items()})
    try:
        data = scene.export(file_type="glb", **export_options)
    finally:
        scene.metadata.clear()
        scene.metadata.update(metadata)
    return _fill_glb(data, held) if extras else data


def _fill_glb(data: bytes, held: HeldTexts) -> bytes:
    """The GLB ``data`` with the texts of ``held`` in its JSON chunk."""
    json_len = struct.unpack_from("<I", data, 12)[0]
    parts = held.fill(data[20 : 20 + json_len])
    rest = memoryview(data)[20 + json_len :]
    json_len = sum(map(len, parts))
    head = struct.pack("<IIIII", _GLB_MAGIC, 2, 20 + json_len + len(rest), json_len, _CHUNK_JSON)
    return b"".join([head, *parts, rest])
