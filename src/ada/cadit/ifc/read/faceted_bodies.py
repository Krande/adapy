"""Which products of an IFC file have a body of several faceted B-reps and nothing else, found in its text.

The native stream gives such a body as one face set, which the numbers of faces of its items part again
(:mod:`ada.cadit.ngeom.faceted`). To open the file with ifcopenshell for these numbers takes as long as the rest of the
native reader, and the memory of the whole file. Only what is stated in the plainest way is taken here: whatever else
lists several body items is left to be read with ifcopenshell.
"""

from __future__ import annotations

import pathlib
import re
from collections import Counter
from typing import Iterator, NamedTuple

from ada.config import logger

__all__ = ["SEVERAL_ITEMS", "FacetedBodies", "faceted_bodies", "text_has"]

#: A body representation that lists more than one item
SEVERAL_ITEMS = re.compile(rb"'Body'\s*,\s*[^,]{0,80},\s*\(\s*#\d+\s*,")

_CHUNK = 4 * 1024 * 1024
_BODY = re.compile(rb"'Body'\s*,\s*[^,]{0,80},\s*\(([^()]*)\)")
_ROOTED = re.compile(rb"'[0-9A-Za-z_$]{22}'\s*,")
#: What follows in a record, to its end: a text in it may have a semicolon
_REST = re.compile(rb"[^';]*(?:'[^']*'[^';]*)*")
_REFERENCE = re.compile(rb"#(\d+)")
_ID = re.compile(rb"#(\d+)\s*=\s*(IFC\w+)\s*\([^=]*\Z")
#: Classes read as an object of their own kind where they have an axis beside the body
_TYPED = re.compile(rb"IFC(BEAM|COLUMN|MEMBER|PLATE|SLAB|WALL|PIPE|FLOW|FASTENER|MECHANICALFASTENER)")


class FacetedBodies(NamedTuple):
    """The products found"""

    faces: dict[str, tuple[int, ...]] = {}  #: by GlobalId: the number of faces of each item of the body
    all: bool = True  #: whether no other body of the file lists several items


def text_has(ifc_path, pattern: re.Pattern, longest: int) -> bool:
    """Whether the text of a file has ``pattern``, of at most ``longest`` bytes"""
    from ada.cadit.step.ifc_to_step_check import open_ifc_text

    tail = b""
    with open_ifc_text(ifc_path) as fh:
        while chunk := fh.read(_CHUNK):
            window = tail + chunk
            if pattern.search(window):
                return True
            tail = window[-longest:]
    return False


def faceted_bodies(ifc_path: str | pathlib.Path) -> FacetedBodies:
    """The products whose only ``Body`` lists several IfcFacetedBrep, without openings"""
    try:
        if not text_has(ifc_path, SEVERAL_ITEMS, 256):
            return FacetedBodies()
        found = _Found()
        for text in _whole_records(ifc_path):
            found.look_in(text)
        return found.products()
    except Exception as exc:  # noqa: BLE001 - the products are then left to be read with ifcopenshell
        logger.warning(f"{ifc_path} could not be searched for bodies of several faceted B-reps ({exc})")
        return FacetedBodies(all=False)


def _whole_records(ifc_path) -> Iterator[bytes]:
    """The text of a file in pieces that end with a record"""
    from ada.cadit.step.ifc_to_step_check import open_ifc_text

    rest = b""
    with open_ifc_text(ifc_path) as fh:
        while chunk := fh.read(_CHUNK):
            end = max(chunk.rfind(b";\n"), chunk.rfind(b";\r")) + 1  # no text has a line end
            if end:
                yield rest + chunk[:end]
                rest = chunk[end:]
            else:
                rest += chunk
    yield rest


def _ids(text: bytes) -> tuple[int, ...]:
    return tuple(map(int, _REFERENCE.findall(text)))


class _Found:
    def __init__(self):
        self.bodies: dict[int, tuple[int, ...]] = {}  # the items of each body representation
        self.breps: dict[int, int] = {}  # the shell of each faceted B-rep
        self.shells: dict[int, int] = {}  # the number of faces of each closed shell
        self.shapes: dict[int, tuple[int, ...]] = {}  # the representations of each product shape
        self.rooted: list[tuple[int, bytes, str, tuple[int, ...]]] = []  # id, class, GlobalId, what it refers to
        self.cut: set[int] = set()  # what relations of openings refer to

    def look_in(self, text: bytes) -> None:
        for match in _BODY.finditer(text):
            if (own := _record_before(text, match.start())) and own[1] == b"IFCSHAPEREPRESENTATION":
                self.bodies[own[0]] = _ids(match[1])
        for own, listed in _records_of(text, b"IFCFACETEDBREP("):
            self.breps[own] = int(listed[1:]) if listed[1:].isdigit() else 0
        for own, listed in _records_of(text, b"IFCCLOSEDSHELL(("):
            self.shells[own] = listed.count(b"#")
        for own, listed in _records_of(text, b"IFCPRODUCTDEFINITIONSHAPE("):
            self.shapes[own] = _ids(listed[listed.rfind(b"(") :])
        for match in _ROOTED.finditer(text):
            if (own := _record_before(text, match.start())) is None:
                continue
            if not own[1].startswith(b"IFCREL"):
                self.rooted.append((*own, match[0][1:23].decode(), _ids(_REST.match(text, match.end())[0])))
        at = -1
        while (at := text.find(b"IFCRELVOIDSELEMENT", at + 1)) >= 0:
            self.cut.update(_ids(_REST.match(text, at)[0]))

    def products(self) -> FacetedBodies:
        left = {own for own, items in self.bodies.items() if len(items) > 1}
        shapes_with = Counter(own for reps in self.shapes.values() for own in set(reps))
        users_of = Counter(own for *_, refers in self.rooted for own in set(refers) if own in self.shapes)
        faces = {}
        for own, kind, guid, refers in self.rooted:
            shapes = [i for i in refers if i in self.shapes]
            if len(shapes) != 1 or users_of[shapes[0]] != 1:
                continue
            representations = self.shapes[shapes[0]]
            bodies = [i for i in representations if i in self.bodies]
            if len(bodies) != 1 or bodies[0] not in left or shapes_with[bodies[0]] != 1:
                continue
            if kind == b"IFCOPENINGELEMENT":  # no object of its own
                left.discard(bodies[0])
                continue
            counts = tuple(self.shells.get(self.breps.get(i, 0), 0) for i in self.bodies[bodies[0]])
            if not all(counts) or own in self.cut or guid in faces or (len(representations) > 1 and _TYPED.match(kind)):
                continue
            faces[guid] = counts
            left.discard(bodies[0])
        return FacetedBodies(faces, not left)


def _record_before(text: bytes, at: int) -> tuple[int, bytes] | None:
    """The id and the class of the record that ``at`` is an attribute of"""
    start = text.rfind(b"#", 0, text.rfind(b"=", 0, at) + 1)
    match = _ID.match(text, start, at) if start >= 0 else None
    return match and (int(match[1]), match[2])


def _records_of(text: bytes, opening: bytes) -> Iterator[tuple[int, bytes]]:
    """The id of each record with this class and opening bracket, and what stands up to the closing one"""
    at = text.find(opening)
    while at >= 0:
        begin = at + len(opening)
        end = text.find(b")", begin)
        if own := _record_before(text, begin):
            yield own[0], text[begin:end]
        at = text.find(opening, end)
