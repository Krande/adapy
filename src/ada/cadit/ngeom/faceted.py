"""Faceted B-reps in the one face set an NGEOM buffer has for a body of several.

The native IFC stream writes the faces of such a body item after item, in the order of the file. With the number of
faces of each item, its faces can be told from the others' without comparing any, also where two items touch or overlap.
"""

from __future__ import annotations

import struct
from collections import Counter
from typing import Sequence

import numpy as np

from ada.cadit.ngeom.serialize import (
    _CONNECTED_FACE_SET,
    _FACE_BOUND,
    _FACE_SURFACE,
    _PLACEMENT3,
    _PLANE,
    _POLY_LOOP,
)
from ada.geom.curves import PolyLoop
from ada.geom.points import Point
from ada.geom.solids import FacetedBrep
from ada.geom.surfaces import ClosedShell, Face, FaceBound

__all__ = ["boxes_overlap", "drawn_buffer", "faceted_solids", "is_face_set_of"]

_HEADER = 16  # magic, version and number of records
_LONGEST_ID = 1024


def is_face_set_of(buffer, n_faces: int) -> bool:
    """Whether a buffer holds one face set of so many faces. Looks at its end only, where the face set stands as the
    last record, before the root that refers to it."""
    mv = memoryview(buffer).cast("B")
    size = 4 + 4 * n_faces
    header = struct.pack("<iii", _CONNECTED_FACE_SET, size, n_faces)
    from_ = max(len(mv) - size - _LONGEST_ID, _HEADER)
    at = bytes(mv[from_ : max(len(mv) - size - 8, from_)]).rfind(header[:8])
    if at < 0 or bytes(mv[from_ + at : from_ + at + 12]) != header:
        return False
    (n_records,) = struct.unpack_from("<i", mv, 12)
    end = from_ + at + 8 + size
    if len(mv) < end + 12:
        return False
    n_roots, root, id_length = struct.unpack_from("<iii", mv, end)
    return n_roots == 1 and root == n_records - 1 and end + 12 + id_length == len(mv)


def faceted_solids(buffer, faces_of_each: Sequence[int]) -> list[FacetedBrep] | None:
    """The solids of a buffer of one face set, each of as many faces as ``faces_of_each`` says, or None where the faces
    of one do not close, or are not all plain polygons."""
    raw = bytes(memoryview(buffer))
    two, three = struct.Struct("<ii").unpack_from, struct.Struct("<iii").unpack_from
    points = _Points()
    # By record: a loop, a bound, a face, and last the indices of the faces
    made: list = [None] * three(raw, 8)[1]
    at = _HEADER
    for i in range(len(made)):
        tag, size = two(raw, at)
        at += 8
        if tag == _PLACEMENT3 or tag == _PLANE:  # of a polygon, which states it
            pass
        elif tag == _POLY_LOOP:
            made[i] = PolyLoop([points[raw[o : o + 24]] for o in range(at + 4, at + size, 24)])
        elif tag == _FACE_BOUND:
            loop, orientation = two(raw, at)
            made[i] = FaceBound(made[loop], orientation != 0)
        elif tag == _FACE_SURFACE:
            n, own = two(raw, at + 8)
            bounds = (own,) if n == 1 else struct.unpack_from(f"<{n}i", raw, at + 12)
            made[i] = Face([made[bound] for bound in bounds])
        elif tag == _CONNECTED_FACE_SET:
            made[i] = struct.unpack_from(f"<{size // 4 - 1}i", raw, at + 4)
        else:
            return None
        at += size
    faces = [made[i] for i in made[-1]]
    if len(faces) != sum(faces_of_each):
        return None
    solids, first = [], 0
    for n in faces_of_each:
        own = faces[first : first + n]
        if not _close(own):
            return None
        solids.append(FacetedBrep(ClosedShell(own)))
        first += n
    return solids


def drawn_buffer(buffer, faces_of_each: Sequence[int], scale: float = 1.0):
    """The buffer itself, its points times ``scale``, to draw all solids of it at once, or None where the boxes of two
    share more than a side: what those have in common would be drawn twice. Builds no geometry."""
    raw = bytes(memoryview(buffer))
    two, three = struct.Struct("<ii").unpack_from, struct.Struct("<iii").unpack_from
    # By record: where the points of a loop, of a bound and of a face are, and last the indices of the faces
    made: list = [None] * three(raw, 8)[1]
    lengths = []  # where the numbers that are lengths are: how many, from where
    at = _HEADER
    for i in range(len(made)):
        tag, size = two(raw, at)
        at += 8
        if tag == _PLANE:
            pass
        elif tag == _PLACEMENT3:
            lengths.append((3, at))
        elif tag == _POLY_LOOP:
            made[i] = raw[at + 4 : at + size]
            lengths.append((size // 8, at + 4))
        elif tag == _FACE_BOUND:
            made[i] = made[two(raw, at)[0]]
        elif tag == _FACE_SURFACE:
            n, own = two(raw, at + 8)
            bounds = (own,) if n == 1 else struct.unpack_from(f"<{n}i", raw, at + 12)
            made[i] = made[own] if n == 1 else b"".join([made[bound] for bound in bounds])
        elif tag == _CONNECTED_FACE_SET:
            made[i] = struct.unpack_from(f"<{size // 4 - 1}i", raw, at + 4)
        else:
            return None
        at += size
    faces = made[-1]
    if len(faces) != sum(faces_of_each):
        return None
    of_each, first = [], 0
    for n in faces_of_each:
        of_each.append(b"".join([made[i] for i in faces[first : first + n]]))
        first += n
    points = np.frombuffer(b"".join(of_each), "<f8").reshape(-1, 3)
    starts = np.cumsum([0, *(len(p) // 24 for p in of_each[:-1])])
    if boxes_overlap(np.minimum.reduceat(points, starts), np.maximum.reduceat(points, starts)):
        return None
    if scale == 1.0:
        return buffer
    scaled = bytearray(raw)
    words = np.frombuffer(scaled, "<u4", len(raw) // 4)  # no number begins at a whole eight bytes
    n, at = np.array(lengths).T
    begins = np.repeat(at - 8 * (np.cumsum(n) - n), n) + 8 * np.arange(n.sum())
    both = (begins // 4)[:, None] + (0, 1)
    words[both] = (words[both].view("<f8") * scale).view("<u4")
    return bytes(scaled)


def boxes_overlap(low: np.ndarray, high: np.ndarray) -> bool:
    """Whether any two boxes share more than a side, from the lowest and the highest corner of each"""
    near = 1e-9 * float((high.max(axis=0) - low.min(axis=0)).max())
    for i in range(0, len(low), 64):  # so many at once with all the others
        meet = (low[:, None] < high[None, i : i + 64] - near) & (low[None, i : i + 64] < high[:, None] - near)
        with_another = meet.all(axis=2)
        with_another[range(i, min(i + 64, len(low))), range(len(with_another[0]))] = False  # a box meets itself
        if with_another.any():
            return True
    return False


class _Points(dict):
    """The point of the 24 bytes of its coordinates"""

    def __missing__(self, key: bytes) -> Point:
        point = self[key] = Point(*struct.unpack("<ddd", key))
        return point


def _close(faces: list[Face]) -> bool:
    """Whether two faces meet at each edge, as ``connected_face_set_is_closed`` tells it. Points of the same place are
    the same object here."""
    edges = []
    for face in faces:
        for bound in face.bounds:
            ids = list(map(id, bound.bound.polygon))
            edges += zip(ids, ids[1:] + ids[:1])
    ways = set(edges)
    if len(ways) == len(edges) and ways == {(b, a) for a, b in edges}:  # each once, and once the other way
        return bool(edges) and not any(a == b for a, b in edges)
    uses = Counter((a, b) if a < b else (b, a) for a, b in edges if a != b)
    return bool(uses) and set(uses.values()) == {2}
