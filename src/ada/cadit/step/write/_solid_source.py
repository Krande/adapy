"""Shared per-solid STEP reader for the streaming non-glb writers.

Prefer the fast native adacpp ``StepNgeomStream`` reader; fall back to the
pure-Python stream reader. The native hydrate path (native NGEOM buffer ->
``deserialize_geometries`` -> ``ada.geom``) can still misdecode some complex
geometry (a cyclic/garbled buffer surfaces as a ``RecursionError`` or
``NgeomDecodeError``). ``read_solids`` probes the native reader's first solid and,
if it fails, transparently restarts the WHOLE file on the pure-Python reader — so
native can be preferred without risking a hard conversion failure or lost geometry.
"""

from __future__ import annotations

import copy
import functools
import pathlib
import re
import tempfile
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterator

from ada.cadit.ngeom.deserialize import NgeomDecodeError
from ada.config import logger
from ada.geom import Geometry

if TYPE_CHECKING:
    from ada.cadit.step.read.native_reader import NativeReadStats

# A native NGEOM hydrate failure that means "fall back to pure-Python for this file".
NATIVE_DECODE_ERRORS = (NgeomDecodeError, RecursionError)


def native_available() -> bool:
    from ada.cadit.step.read.native_reader import native_adacpp_step_available

    return native_adacpp_step_available()


# Loose curve/geometric-set roots (wireframe bodies — SAT wire bodies, evaluated alignment
# reference curves) that the native adacpp reader (solid-only) silently drops. "auto" must stay
# lossless, so a file carrying these routes to the pure-Python reader instead.
_CURVE_SET_MARKERS = (b"GEOMETRIC_CURVE_SET", b"GEOMETRIC_SET")


def step_has_curve_set_roots(src_path: str | pathlib.Path, size_limit: int = 64_000_000) -> bool:
    """Cheap check: does the STEP file contain loose curve/geometric-set roots that the native
    (solid-only) reader would drop? Bounded to files under ``size_limit`` — such wireframe bodies
    are small, and a multi-GB solid assembly is not worth a full extra scan (kept on the fast
    native path)."""
    try:
        p = pathlib.Path(src_path)
        if p.stat().st_size > size_limit:
            return False
        data = p.read_bytes()
    except OSError:
        return False
    return any(m in data for m in _CURVE_SET_MARKERS)


#: The statements adacpp's streaming STEP reader indexes as roots, one buffer each when resolved.
NATIVE_ROOT_KINDS = frozenset(
    {
        "MANIFOLD_SOLID_BREP",
        "SHELL_BASED_SURFACE_MODEL",
        "BREP_WITH_VOIDS",
        "EXTRUDED_AREA_SOLID",
        "REVOLVED_AREA_SOLID",
        "SWEPT_DISK_SOLID",
        "BOOLEAN_RESULT",
    }
)

#: What builds after 0.63.1 index beside them. Which kinds a build reads it does not say, only how many roots.
LATER_ROOT_KINDS = frozenset({"SPHERE", "EXTRUDED_FACE_SOLID", "REVOLVED_FACE_SOLID"})

#: The solids and surface models of AP242 (the subtypes of solid_model, the CSG primitives, and the models beside
#: them) that neither the reader of 0.63.1 nor the Python one takes. Not here: HALF_SPACE_SOLID, which is no body but
#: an operand of a boolean, and the abstract types, which no file has.
UNREAD_KINDS = frozenset(
    """
    SWEPT_FACE_SOLID EXTRUDED_FACE_SOLID EXTRUDED_FACE_SOLID_WITH_TRIM_CONDITIONS
    EXTRUDED_FACE_SOLID_WITH_DRAFT_ANGLE EXTRUDED_FACE_SOLID_WITH_MULTIPLE_DRAFT_ANGLES
    REVOLVED_FACE_SOLID REVOLVED_FACE_SOLID_WITH_TRIM_CONDITIONS
    SWEPT_AREA_SOLID SURFACE_CURVE_SWEPT_AREA_SOLID RULED_SURFACE_SWEPT_AREA_SOLID FIXED_REFERENCE_SWEPT_AREA_SOLID
    SOLID_REPLICA THICKENED_FACE_SOLID SCULPTURED_SOLID
    SHELLED_SOLID COMPLEX_SHELLED_SOLID DOUBLE_OFFSET_SHELLED_SOLID TRACK_BLENDED_SOLID_WITH_END_CONDITIONS
    RIGHT_ANGULAR_WEDGE ELLIPSOID ECCENTRIC_CONE CYCLIDE_SEGMENT_SOLID
    RECTANGULAR_PYRAMID TETRAHEDRON CONVEX_HEXAHEDRON FACETED_PRIMITIVE
    FACE_BASED_SURFACE_MODEL COMPLEX_TRIANGULATED_SURFACE_SET REPOSITIONED_TESSELLATED_ITEM
    """.split()
)
#: The solids with a hole, a pocket, a slot, a chamfer, ...: some thirty types of ``modified_solid``.
_UNREAD_PATTERN = rb"SOLID_WITH_(?!EXCESSIVE|WRONG)[A-Z_]+"  # those two are findings of a quality check
#: No root: it places another representation, with all that is in it, once more. The native reader does not.
_MAPPED_ITEM = "MAPPED_ITEM"
#: No root either: a set of meshes, of which the pure-Python reader reads some kinds as roots of their own.
MESH_SET = "TESSELLATED_GEOMETRIC_SET"
#: The meshes that may be in a set of meshes, or in a tessellated solid or shell.
FACE_SETS = frozenset(
    {
        "TRIANGULATED_FACE_SET",
        "COMPLEX_TRIANGULATED_FACE_SET",
        "TRIANGULATED_SURFACE_SET",
        "COMPLEX_TRIANGULATED_SURFACE_SET",
    }
)
#: What holds such meshes.
_MESH_HOLDERS = frozenset({MESH_SET, "TESSELLATED_SOLID", "TESSELLATED_SHELL"})

_CENSUS_CHUNK = 4 * 1024 * 1024
#: Bytes of a chunk left for the next one: a statement that starts in them may be cut. A
#: BOOLEAN_RESULT longer than this cannot be read for its operands (the census is then inexact).
_CENSUS_OVERLAP = 4096
#: Bytes kept before the overlap, so the ``#id`` in front of a statement is never cut off.
_CENSUS_LOOKBEHIND = 64


def _python_root_kinds() -> frozenset[str]:
    from ada.cadit.step.read.stream_reader import _ROOT_BUILDERS

    return frozenset(_ROOT_BUILDERS)


_census_regex: re.Pattern | None = None


def _root_regex() -> re.Pattern:
    global _census_regex
    if _census_regex is None:
        kinds = NATIVE_ROOT_KINDS | _python_root_kinds() | UNREAD_KINDS | {_MAPPED_ITEM, MESH_SET}
        kinds = sorted(kinds, key=len, reverse=True)
        names = [k.encode("ascii") for k in kinds] + [_UNREAD_PATTERN]
        _census_regex = re.compile(rb"=\s*(" + b"|".join(names) + rb")\s*\(")
    return _census_regex


# B-splines that leave their knots to be implied by their type. adacpp's reader takes them without an error,
# and gives an edge without its curve, or a plane for the surface.
_IMPLIED_KNOTS_ENTITY = re.compile(rb"(?<![A-Za-z0-9_])(?:QUASI_)?(?:BEZIER|UNIFORM)_(?:CURVE|SURFACE)\s*\(")
#: All up to a string or a comment that is not closed, or a slash at the end, which may open one.
_WHOLE = re.compile(rb"(?:[^'/]++|'[^']*+'|/\*(?s:.*?)\*/|/(?=[^*]))*+")
_CLOSED_BY = {b"'": b"'", b"/*": b"*/"}


class _Quoted:
    """Whether a place in a STEP file is in a string or a comment. Asked for places in rising order: the file is read
    once, up to the last of them, and what is open there is remembered."""

    def __init__(self, src_path: str | pathlib.Path):
        self._path = src_path
        self._at = 0
        self._left = b""  # read, but it may be half of a comment's opening or closing
        self._inside = b""

    def __call__(self, place: int) -> bool:
        with open(self._path, "rb") as fh:
            fh.seek(self._at)
            while self._at < place and (data := fh.read(min(place - self._at, _CENSUS_CHUNK))):
                self._at += len(data)
                self._pass(self._left + data)
        return bool(self._inside)

    def _pass(self, data: bytes) -> None:
        self._left = b""
        at = 0
        if self._inside:
            closing = _CLOSED_BY[self._inside]
            at = data.find(closing)
            if at < 0:
                self._left = b"*" if closing == b"*/" and data.endswith(b"*") else b""
                return
            at += len(closing)
            self._inside = b""
        at = _WHOLE.match(data, at).end()
        if data.startswith(b"'", at):
            self._inside = b"'"
        elif data.startswith(b"/*", at):
            self._inside = b"/*"
            self._left = b"*" if data.endswith(b"*", at + 2) else b""
        else:
            self._left = data[at:]


def _implied_knots_entity(data: bytes, begin: int, limit: int, quoted: _Quoted, offset: int) -> str | None:
    """An entity that starts in ``data[begin:limit]`` and is a B-spline with implied knots, a statement of its own or
    a part of a complex one. ``data`` is at ``offset`` in the file that ``quoted`` is of."""
    names = [b"UNIFORM_CURVE", b"UNIFORM_SURFACE"]
    if b"Z" in data:  # a letter few files have, and one letter is found ten times as fast as a name
        names += [b"BEZIER_CURVE", b"BEZIER_SURFACE"]
    found = []
    for name in names:
        # Found by name first: the expression alone takes many times as long over a whole file.
        at = begin - 1
        while (at := data.find(name, at + 1)) >= 0:
            start = at - 6 if data.endswith(b"QUASI_", 0, at) else at
            if start >= limit:
                break
            if start >= begin and (m := _IMPLIED_KNOTS_ENTITY.match(data, start)):
                found.append((start, m.group()[:-1].decode("ascii").rstrip()))
    return next((entity for start, entity in sorted(found) if not quoted(offset + start)), None)


#: Directives adacpp's reader leaves as they are written: OCCT's line break and tab, and the pages B to I of ISO 8859.
_ODD_DIRECTIVE = re.compile(rb"\\(?:P[B-I]|[NT])\\")
#: Where a name is stated beside the root itself (the end of the entity's name is enough).
_NAMED = (b"PRODUCT", b"USAGE_OCCURRENCE")
#: Arguments up to a string that is broken over two lines, or up to where the data ends (``cut``) with the statement
#: not over. What is no string and no comment is passed over: ``$``, ``*``, references and lists.
_BROKEN_STRING = re.compile(
    rb"(?:\s|%(comment)s)*+"
    rb"(?:\((?:[^'/;]++|/(?!\*)|%(comment)s|(?P<string>'[^'\r\n]*'))*+(?:'[^'\r\n]*(?:[\r\n]|(?P<cut>\Z))|(?P<cut_after>/\*|\Z))"
    rb"|(?P<cut_before>/\*|\Z))" % {b"comment": rb"/\*(?s:.*?)\*/"}
)


def _has_broken_string(data: bytes, at: int, limit: int, name_first: bool = False) -> bool:
    """Whether the statement whose entity's name ends at ``data[at]`` has a string broken over two lines. One that
    starts before ``limit`` and is not over at the end of ``data`` is taken to have one, but for one whose name comes
    first (``name_first``) and is seen to be whole: what is so long is a list of faces."""
    m = _BROKEN_STRING.match(data, at)
    if m is None:
        return False
    if m["cut"] is None and m["cut_after"] is None and m["cut_before"] is None:
        return True
    return at < limit and not (name_first and m["string"])


def _has_odd_strings(data: bytes, limit: int) -> bool:
    """Whether the name of a product or an occurrence in ``data``, or a directive anywhere in it, may be spelled in a
    way adacpp's reader does not decode (see ``native_names``). It may say so of a name that only looks like it:
    writing that one anew changes nothing. ``limit``: see :func:`_has_broken_string`."""
    if b"\\" in data and _ODD_DIRECTIVE.search(data):
        return True
    for name in _NAMED:
        at = -1
        while (at := data.find(name, at + 1)) >= 0:
            if _has_broken_string(data, at + len(name), limit):
                return True
    return False


class RootCensus(dict):
    """The roots of a STEP file by kind (``{kind: count}``), as :func:`step_root_census` counts them.

    A statement of a root kind is not always a root: the operands of a ``BOOLEAN_RESULT`` are
    themselves solids (extrusions, revolves, nested booleans, B-reps), written as statements of
    their own, and the native reader yields the boolean tree only. The counts leave those out.

    Kinds that neither reader takes (``UNREAD_KINDS``) are counted too, for what they are: lost."""

    #: Every statement of a root kind, operands included.
    statements: dict[str, int]
    #: Statements left out of the counts because a BOOLEAN_RESULT uses them as an operand.
    operands: int
    #: False when a BOOLEAN_RESULT could not be read for its operands: the counts may then hold
    #: operands, and nothing can be concluded from a native read that yields fewer buffers.
    exact: bool
    #: The type of a B-spline with implied knots in the file (``QUASI_UNIFORM_CURVE``), if it has one.
    implied_knots: str | None
    #: True when a name in the file may be in a spelling adacpp's reader does not decode.
    odd_strings: bool
    #: The MAPPED_ITEM statements: each places another representation once more, a body or something else.
    mapped_items: int
    #: What the CSG_SOLIDs are made of, by kind; "" for a kind that is not counted here.
    in_csg: dict[str, int]
    #: The TESSELLATED_GEOMETRIC_SET statements, which are not in the counts.
    mesh_sets: int
    #: Those of them without a mesh that the pure-Python reader reads: it gives nothing for one, and does not say so.
    unread_mesh_sets: int
    #: The meshes in a set, a tessellated solid or a shell, by kind. They are in the counts, as the pure-Python reader
    #: reads each as a root, but are no body beside what holds them.
    in_meshes: dict[str, int]

    #: The file, for what is looked up only when it is asked for.
    path: str | pathlib.Path | None = None

    #: Whether the contexts of the file name more than one unit for plane angles, as :class:`_AngleUnits` sees them.
    may_mix_angles: bool = False

    @functools.cached_property
    def _survey(self):
        """What takes a second pass over the file; None when it cannot be read."""
        from ada.cadit.step.read.stream_reader import survey_representations

        try:
            return None if self.path is None else survey_representations(self.path)
        except (OSError, ValueError):
            return None

    @property
    def mapped_bodies(self) -> int:
        """How many of the MAPPED_ITEMs place a body. All of them when that cannot be looked up."""
        return self._survey.mapped_bodies if self.mapped_items and self._survey else self.mapped_items

    @property
    def angle_units(self) -> int:
        """In how many different units for plane angles the bodies are, where any has such an angle."""
        return len(self._survey.angle_units) if self.may_mix_angles and self._survey else 1

    def __init__(
        self,
        counts=(),
        *,
        statements=None,
        operands: int = 0,
        exact: bool = True,
        implied_knots: str | None = None,
        odd_strings: bool = False,
        mapped_items: int = 0,
        in_csg: dict[str, int] | None = None,
        mesh_sets: int = 0,
        unread_mesh_sets: int = 0,
        in_meshes: dict[str, int] | None = None,
    ):
        super().__init__(counts)
        self.statements = dict(self) if statements is None else statements
        self.operands = operands
        self.exact = exact
        self.implied_knots = implied_knots
        self.odd_strings = odd_strings
        self.mapped_items = mapped_items
        self.in_csg = in_csg or {}
        self.mesh_sets = mesh_sets
        self.unread_mesh_sets = unread_mesh_sets
        self.in_meshes = in_meshes or {}


_ID_BYTES = frozenset(b"0123456789")
_SPACE_BYTES = frozenset(b" \t\r\n")


class _AngleUnits:
    """The units for plane angles that the contexts of a file name, found chunk by chunk."""

    _CONTEXT = b"GLOBAL_UNIT_ASSIGNED_CONTEXT"
    _UNIT = b"PLANE_ANGLE_UNIT"
    _LISTED = re.compile(rb"GLOBAL_UNIT_ASSIGNED_CONTEXT\s*\(\s*\(([^()]*)\)")
    _NAMED = re.compile(rb"\s*#(\d+)\s*=[^;]*?(?:CONVERSION_BASED_UNIT\s*\(\s*('[^']*')|SI_UNIT)")

    def __init__(self):
        self._used: set[bytes] = set()  # the ids in the contexts
        self._units: dict[bytes, bytes] = {}  # id -> name
        self._unclear = False

    def look(self, data: bytes, begin: int, limit: int) -> None:
        """At what starts in ``data[begin:limit]``."""
        for name in (self._CONTEXT, self._UNIT):
            at = begin - 1
            while 0 <= (at := data.find(name, at + 1)) < limit:
                if name is self._CONTEXT:
                    if m := self._LISTED.match(data, at):
                        self._used.update(_ANY_REF.findall(m[1]))
                    else:
                        self._unclear = True
                elif m := self._NAMED.match(data, data.rfind(b";", 0, at) + 1):
                    self._units[m[1]] = (m[2] or b"").upper()
                else:
                    self._unclear = True

    def may_differ(self) -> bool:
        return self._unclear or len({self._units[ref] for ref in self._used & self._units.keys()}) > 1


_REF = re.compile(rb"\s*#(\d+)\s*\Z")
_ANY_REF = re.compile(rb"#(\d+)")
_STRING = re.compile(rb"'[^']*'")
#: A statement up to its semicolon, which may also be in a string.
_STATEMENT = re.compile(rb"(?:[^;']++|'[^']*+')*+")


def _statement_id(data: bytes, eq: int) -> int | None:
    """The ``#id`` in front of the ``=`` at ``data[eq]``, or None when there is none."""
    i = eq - 1
    while i >= 0 and data[i] in _SPACE_BYTES:
        i -= 1
    end = i + 1
    while i >= 0 and data[i] in _ID_BYTES:
        i -= 1
    if i < 0 or data[i] != 0x23 or end == i + 1:  # '#'
        return None
    return int(data[i + 1 : end])


def _top_level_args(data: bytes, start: int) -> list[bytes] | None:
    """The arguments of the statement whose opening parenthesis ends at ``start``, split at the
    top-level commas; None when its closing parenthesis is not in ``data``."""
    args: list[bytes] = []
    depth = 0
    arg_start = i = start
    n = len(data)
    while i < n:
        c = data[i]
        if c == 0x27:  # a string: skip to its closing quote ('' is an escaped quote)
            i += 1
            while i < n:
                if data[i] == 0x27:
                    if i + 1 < n and data[i + 1] == 0x27:
                        i += 1
                    else:
                        break
                i += 1
            if i >= n:
                return None
        elif c == 0x28:
            depth += 1
        elif c == 0x29:
            if depth == 0:
                args.append(data[arg_start:i])
                return args
            depth -= 1
        elif c == 0x2C and depth == 0:
            args.append(data[arg_start:i])
            arg_start = i + 1
        i += 1
    return None


def _held_by(src_path: str | pathlib.Path, places: list[tuple[str, int]]) -> list[tuple[str, set[int]]]:
    """What the statements at ``places`` (the kind, and where its arguments start) refer to. They are read again, as
    one of many meshes is longer than what the census has of the file at a time. Raises ``OSError``."""
    held = []
    if places:
        with open(src_path, "rb") as fh:
            for kind, place in places:
                fh.seek(place)
                text = b""
                while (end := _STATEMENT.match(text).end()) == len(text) and (more := fh.read(_CENSUS_OVERLAP)):
                    text += more
                held.append((kind, {int(ref) for ref in _ANY_REF.findall(_STRING.sub(b"", text[:end]))}))
    return held


def step_root_census(src_path: str | pathlib.Path) -> RootCensus | None:
    """How many roots of each kind a STEP file holds, for every kind either reader takes as a
    root and the solids and surface models neither does; ``None`` when the file cannot be read.

    One pass over the file in fixed-size chunks, about 1 GB/s, a few percent of what the native
    read of the same file costs. This is what lets the native read be checked for completeness,
    since the native stream itself reports nothing about the roots it did not yield.

    Roots, not statements: a solid a ``BOOLEAN_RESULT`` names as an operand is left out, as the
    native reader leaves it out of its roots (``BOOLEAN_RESULT('', op, #first, #second)``; it
    yields the boolean tree). For that the pass keeps the id of each counted statement (eight
    bytes each) and the operand ids, and subtracts at the end. See :class:`RootCensus`.

    The same pass looks for a B-spline whose knots are implied (``RootCensus.implied_knots``) and for names in a
    spelling the native reader does not decode (``RootCensus.odd_strings``)."""
    from array import array

    regex = _root_regex()
    ids: dict[str, array] = {}
    operand_ids: set[int] = set()
    csg_ids: set[int] = set()  # what a CSG_SOLID is made of
    holders: list[tuple[str, int]] = []  # of meshes: the kind, and where in the file its arguments start
    exact = True
    implied_knots = None
    odd_strings = False
    quoted = _Quoted(src_path)
    angle_units = _AngleUnits()
    offset = 0  # of ``data`` in the file
    carry = b""
    first = True
    overlap = min(_CENSUS_OVERLAP, _CENSUS_CHUNK // 2)  # never the whole chunk
    try:
        with open(src_path, "rb") as fh:
            while True:
                new = fh.read(_CENSUS_CHUNK)
                at_end = len(new) < _CENSUS_CHUNK
                data = carry + new
                # A statement starting in the last bytes of a chunk may be cut: it is counted
                # with the next chunk, which starts with those bytes (and a few before them,
                # for the statement's id).
                limit = len(data) if at_end else len(data) - overlap
                begin = 0 if first else _CENSUS_LOOKBEHIND
                if implied_knots is None:
                    implied_knots = _implied_knots_entity(data, begin, limit, quoted, offset)
                odd_strings = odd_strings or _has_odd_strings(data, limit)
                angle_units.look(data, begin, limit)
                for m in regex.finditer(data):
                    if not begin <= m.start() < limit:
                        continue
                    kind = m.group(1).decode("ascii")
                    odd_strings = odd_strings or _has_broken_string(data, m.end() - 1, limit, name_first=True)
                    sid = _statement_id(data, m.start())
                    ids.setdefault(kind, array("q")).append(-1 if sid is None else sid)
                    if kind == "BOOLEAN_RESULT":
                        args = _top_level_args(data, m.end())
                        if args is None:
                            exact = False  # longer than the overlap, or never closed
                            continue
                        for arg in args[2:4]:
                            ref = _REF.match(arg)
                            if ref:
                                operand_ids.add(int(ref.group(1)))
                    elif kind in _MESH_HOLDERS:
                        holders.append((kind, offset + m.end()))
                    elif kind == "CSG_SOLID":
                        args = _top_level_args(data, m.end()) or []
                        csg_ids.update(int(ref.group(1)) for arg in args[1:2] if (ref := _REF.match(arg)))
                if at_end:
                    break
                carry = data[limit - _CENSUS_LOOKBEHIND :]
                offset += limit - _CENSUS_LOOKBEHIND
                first = False
        held = _held_by(src_path, holders)
    except OSError:
        return None
    mesh_sets = len(ids.pop(MESH_SET, ()))
    mesh_ids = {kind: set(ids[kind]) for kind in FACE_SETS if kind in ids} if held else {}
    all_held = set().union(*(refs for _, refs in held))
    in_meshes = {kind: n for kind, found in sorted(mesh_ids.items()) if (n := len(found & all_held))}
    python_reads = set().union(*(found for kind, found in mesh_ids.items() if kind in _python_root_kinds()))
    unread_mesh_sets = sum(kind == MESH_SET and not refs & python_reads for kind, refs in held)
    mapped_items = len(ids.pop(_MAPPED_ITEM, ()))
    statements = {kind: len(kind_ids) for kind, kind_ids in ids.items()}
    counts = dict(statements)
    operands = 0
    in_csg: dict[str, int] = {}
    if csg_ids:
        for kind, kind_ids in ids.items():
            if n := len(csg_ids.intersection(kind_ids)):
                in_csg[kind] = n
        if other := len(csg_ids) - sum(in_csg.values()):
            in_csg[""] = other
    if operand_ids or csg_ids:
        taken = NATIVE_ROOT_KINDS | _python_root_kinds()
        for kind, kind_ids in ids.items():
            # A primitive that is not read is lost with the CSG_SOLID around it, which is counted.
            inside = operand_ids if kind in taken else operand_ids | csg_ids
            used = sum(1 for sid in kind_ids if sid in inside)
            operands += used
            counts[kind] -= used
    census = RootCensus(
        {kind: n for kind, n in counts.items() if n},
        statements=statements,
        operands=operands,
        exact=exact,
        implied_knots=implied_knots,
        odd_strings=odd_strings,
        mapped_items=mapped_items,
        in_csg=in_csg,
        mesh_sets=mesh_sets,
        unread_mesh_sets=unread_mesh_sets,
        in_meshes=in_meshes,
    )
    census.path = src_path
    census.may_mix_angles = angle_units.may_differ()
    return census


_last_census: tuple | None = None


def file_census(src_path: str | pathlib.Path) -> RootCensus | None:
    """:func:`step_root_census` of a file, taken once: a native route that refuses a file and the Python route it
    falls back to both ask for it, one after the other. Taken again when the file's size or time has changed."""
    global _last_census
    try:
        stat = pathlib.Path(src_path).stat()
    except OSError:
        return None
    key = (str(pathlib.Path(src_path).absolute()), stat.st_ino, stat.st_size, stat.st_mtime_ns)
    if _last_census is None or _last_census[0] != key:
        _last_census = (key, step_root_census(src_path))
    return _last_census[1]


def roots_native_cannot_read(census: dict[str, int] | None) -> dict[str, int]:
    """The roots in ``census`` of kinds the pure-Python reader builds and the native reader does
    not index at all (CSG primitives, faceted and tessellated bodies, loose curve sets)."""
    if not census:
        return {}
    python_only = _python_root_kinds() - NATIVE_ROOT_KINDS
    return {kind: n for kind, n in sorted(census.items()) if kind in python_only and n}


def roots_nobody_reads(census: dict[str, int] | None) -> dict[str, int]:
    """The solids and surface models in ``census`` of kinds that neither reader takes: no route recovers them."""
    taken = NATIVE_ROOT_KINDS | _python_root_kinds()
    return {kind: n for kind, n in sorted((census or {}).items()) if kind not in taken and n}


def is_unread(kind: str) -> bool:
    """Whether ``kind`` is a solid or a surface model that is known, and that neither reader takes."""
    return kind in UNREAD_KINDS or re.fullmatch(_UNREAD_PATTERN, kind.encode("ascii", "replace")) is not None


def in_csg_and_unread(census: dict[str, int] | None) -> dict[str, int]:
    """The CSG_SOLIDs in ``census`` around a primitive that neither reader takes, by its kind. The strict
    pure-Python reader raises at one, so it reads nothing of such a file."""
    python = _python_root_kinds()
    return {kind or "CSG_SOLID": n for kind, n in getattr(census, "in_csg", {}).items() if kind not in python}


def left_out_by_native(census: dict[str, int] | None) -> dict[str, int]:
    """The roots in ``census``, and the MAPPED_ITEMs, that the native reader of ada-cpp 0.63.1 passes over. A
    CSG_SOLID is what it wraps: a boolean is read, as a root of its own, and a primitive is not."""
    lost = roots_but(census, NATIVE_ROOT_KINDS)
    if n := getattr(census, "mapped_items", 0):
        lost[_MAPPED_ITEM] = n
    return lost


def roots_but(census: dict[str, int] | None, kinds: frozenset[str]) -> dict[str, int]:
    """The roots in ``census`` that are not of ``kinds``, with a CSG_SOLID counted as what it wraps, and meshes as
    what holds them: a set of meshes is one of the roots then."""
    rest = {kind: n for kind, n in (census or {}).items() if kind not in kinds and n}
    rest.pop("CSG_SOLID", None)
    for kind, n in in_csg_and_unread(census).items():
        rest[kind] = rest.get(kind, 0) + n
    for kind, n in getattr(census, "in_meshes", {}).items():
        if kind in rest and (left := rest.pop(kind) - n) > 0:
            rest[kind] = left
    if (n := getattr(census, "mesh_sets", 0)) and MESH_SET not in kinds:
        rest[MESH_SET] = n
    return rest


def roots_passed_over(roots: dict[str, int], more: int) -> dict[str, int]:
    """Those of ``roots`` (:func:`roots_but` ``NATIVE_ROOT_KINDS``) that a native read passed over which gave ``more``
    roots than the file has of ``NATIVE_ROOT_KINDS``. Those are taken for ``LATER_ROOT_KINDS`` first. Where it is not
    known which of several kinds are missing, they are counted together, as ``A or B``."""
    rest = {kind: n for kind, n in sorted(roots.items()) if n}
    for later in (True, False):
        kinds = [kind for kind in rest if (kind in LATER_ROOT_KINDS) is later]
        if more <= 0 or not kinds:
            continue
        there = sum(rest.pop(kind) for kind in kinds)
        if there > more:
            rest[" or ".join(kinds)] = there - more
        more -= there
    return dict(sorted(rest.items()))


def implied_knots_in(census: dict[str, int] | None) -> str | None:
    """The B-spline entity with implied knots the census met, which the native reader reads wrongly."""
    return getattr(census, "implied_knots", None)


def misread_by_native(census: dict[str, int] | None) -> str | None:
    """What the native reader takes from the file without an error, and wrongly, in words for a log line."""
    if entity := implied_knots_in(census):
        return f"B-splines whose knots are implied ({entity})"
    if (n := getattr(census, "angle_units", 1)) > 1:  # it takes one for the whole file
        return f"plane angles in {n} units"
    return None


#: The root that is a surface body, open or closed.
SURFACE_MODEL = "SHELL_BASED_SURFACE_MODEL"


def surfaces_python_tells(census: dict[str, int] | None) -> int:
    """How many surface models a file has that the pure-Python reader tells from solids: the native one gives the
    faces of either alike. 0 for a file it stops at."""
    census = census or {}
    return 0 if _python_stops_at(census) else census.get(SURFACE_MODEL, 0)


def python_loses_none(census: dict[str, int] | None) -> bool:
    """Whether the pure-Python reader takes every kind of root in ``census`` that the native one takes."""
    return not any((census or {}).get(kind) for kind in NATIVE_ROOT_KINDS - _python_root_kinds())


def mapped_need_python(census: dict[str, int] | None) -> int:
    """How many mapped items of a file place a body, which only the pure-Python reader puts there. 0 where that reader
    would lose a body the native one reads, or stop."""
    n = getattr(census, "mapped_items", 0)
    return census.mapped_bodies if n and python_loses_none(census) and not _python_stops_at(census) else 0


def _python_stops_at(census: dict[str, int]) -> bool:
    return bool(in_csg_and_unread(census) or census.get("TESSELLATED_SOLID") or census.get("TESSELLATED_SHELL"))


def what_native_cannot_read(census: dict[str, int] | None) -> str | None:
    """What in the file calls for the pure-Python reader, in words for a log line; None when nothing does."""
    what = [f"{n} {kind}" for kind, n in roots_native_cannot_read(census).items()]
    if misread := misread_by_native(census):
        what.append(misread)
    if n := mapped_need_python(census):
        what.append(f"what {n} {_MAPPED_ITEM} place")
    return ", ".join(what) or None


@dataclass
class NativeLosses:
    """The roots of one file that a native read did not turn into geometry."""

    #: Roots of a kind the native reader indexes that it passed over (it could not resolve them).
    skipped: int = 0
    #: True when ``skipped`` could not be worked out (an inexact census): it is then 0, the
    #: native read is not known to be partial, and nothing falls back because of it.
    skipped_unknown: bool = False
    #: Buffers the native reader yielded that decoded to no geometry.
    undecodable: int = 0
    #: Roots the native reader yielded as a face set with no faces.
    empty: int = 0
    #: Roots of kinds the native reader does not index, by kind.
    not_indexed: dict[str, int] = field(default_factory=dict)
    #: The native-kind roots in the file, by kind (what ``skipped`` is out of).
    native_roots: dict[str, int] = field(default_factory=dict)
    #: Roots of kinds no reader takes, by kind.
    unread: dict[str, int] = field(default_factory=dict)

    @property
    def total(self) -> int:
        return self.python_may_read + sum(self.unread.values())

    @property
    def python_may_read(self) -> int:
        """What of it is not lost for certain."""
        return self.skipped + self.undecodable + self.empty + sum(self.not_indexed.values())

    def python_reader_may_recover(self) -> bool:
        """Whether rereading the file with the pure-Python reader can give a complete model:
        something was lost, and the file holds no root of a kind only the native reader takes
        (those the Python reader would lose in turn)."""
        native_only = NATIVE_ROOT_KINDS - _python_root_kinds()
        return self.python_may_read > 0 and not any(self.native_roots.get(kind) for kind in native_only)


def native_losses(
    stats: "NativeReadStats", census: dict[str, int] | None, *, count_not_indexed: bool = True
) -> NativeLosses:
    """Set what a finished native read yielded against the file's root census."""
    exact = getattr(census, "exact", True)
    census = census or {}
    native_roots = {kind: n for kind, n in sorted(census.items()) if kind in NATIVE_ROOT_KINDS and n}
    more = stats.buffers - sum(native_roots.values())
    short = max(-more, 0)
    unread, not_indexed = roots_nobody_reads(census), roots_native_cannot_read(census)
    if more > 0:  # the installed build reads more kinds than those known here
        rest = roots_passed_over(roots_but(census, NATIVE_ROOT_KINDS | {MESH_SET}), more)
        python = _python_root_kinds()
        unread = {kind: n for kind, n in rest.items() if python.isdisjoint(kind.split(" or "))}
        not_indexed = {kind: n for kind, n in rest.items() if kind not in unread}
    return NativeLosses(
        skipped=short if exact else 0,
        skipped_unknown=bool(short) and not exact,
        undecodable=stats.undecodable,
        empty=stats.empty,
        not_indexed=not_indexed if count_not_indexed else {},
        native_roots=native_roots,
        unread=unread,
    )


def report_native_losses(
    src_path: str | pathlib.Path,
    stats: "NativeReadStats",
    census: dict[str, int] | None = None,
    *,
    action: str = "they are missing from the result",
    python_next: bool = False,
    mapped_items: bool = False,
) -> NativeLosses:
    """Account for a finished native read of ``src_path``: one WARNING for the file with the
    counts of what produced no geometry, and a finding per cause in the conversion report when
    one is being collected. Silent when nothing was lost. ``census`` is taken here unless the
    caller already has it. ``python_next``: the pure-Python reader gets the file, so nothing of this read is in the
    result and it is only logged. :func:`report_python_losses` and :func:`report_unresolved` then say what is missing. ``mapped_items``: for a conversion, name the
    MAPPED_ITEMs too, which place a representation once more, a body or something else."""
    if census is None:
        census = step_root_census(src_path)
    losses = native_losses(stats, census)
    if losses.skipped_unknown:
        # Not a count and not a loss anyone can name: said once, at INFO, and nothing follows from it.
        logger.info(
            "native STEP reader yielded %d root(s) of %s; whether it passed any over is unknown "
            "(a BOOLEAN_RESULT too long to read for its operands, which are not roots)",
            stats.buffers,
            src_path,
        )
    unread = {} if python_next else losses.unread
    mapped = getattr(census, "mapped_items", 0) if mapped_items and not python_next else 0
    roots = losses.python_may_read + sum(unread.values())
    if not roots and not mapped:
        return losses

    parts = []
    if losses.skipped:
        of = ", ".join(f"{n} {kind}" for kind, n in losses.native_roots.items())
        parts.append(f"{losses.skipped} root(s) it could not resolve (the file holds {of})")
    if losses.undecodable:
        parts.append(f"{losses.undecodable} buffer(s) that decoded to no geometry")
    if losses.empty:
        parts.append(f"{losses.empty} root(s) it resolved to no faces")
    if not_read := {**losses.not_indexed, **unread}:
        kinds = ", ".join(f"{n} {kind}" for kind, n in not_read.items())
        parts.append(f"{sum(not_read.values())} root(s) of kinds it does not read ({kinds})")
    if mapped:
        parts.append(_what_is_mapped(mapped))
    logger.warning(
        "native STEP reader left out %d of the roots in %s: %s; %s",
        roots,
        src_path,
        "; ".join(parts),
        action,
    )

    from ada.fem.formats import conversion_report

    if conversion_report.is_collecting() and not python_next:
        report = conversion_report.current()
        subject = str(src_path)
        stage = "native step reader"
        if losses.skipped:
            report.omitted(
                stage, "STEP root", subject, "the native reader could not resolve the root", count=losses.skipped
            )
        if losses.undecodable:
            report.omitted(
                stage, "NGEOM buffer", subject, "the buffer decoded to no geometry", count=losses.undecodable
            )
        if losses.empty:
            report.omitted(
                stage, "STEP root", subject, "the native reader resolved the root to no faces", count=losses.empty
            )
        for kind, n in not_read.items():
            report.omitted(stage, kind, subject, "the native reader does not read this kind of root", count=n)
        if mapped:
            report.omitted(stage, _MAPPED_ITEM, subject, _NOT_PLACED, count=mapped)
    return losses


_NOT_PLACED = "what a mapped item places once more is not in the result"


def _what_is_mapped(n: int) -> str:
    return f"{n} {_MAPPED_ITEM}, each of which places another representation once more"


def report_python_losses(src_path: str | pathlib.Path, census: dict[str, int] | None = None) -> dict[str, int]:
    """Say which roots of the file the pure-Python reader has no builder for: one WARNING with the kinds and counts,
    and a finding per kind in the conversion report when one is being collected. For every route that gives a file
    to that reader. Returns the counts by kind; ``census`` is taken here unless the caller has it. The reader itself
    says which MAPPED_ITEMs it could not follow."""
    census = file_census(src_path) if census is None else census
    python = _python_root_kinds()
    lost = {kind: n for kind, n in sorted((census or {}).items()) if kind not in python and n}
    for kind, n in getattr(census, "in_meshes", {}).items():
        if kind in lost:  # one body with the set that holds it
            if (left := lost.pop(kind) - n) > 0:
                lost[kind] = left
            if census.unread_mesh_sets:
                lost[MESH_SET] = census.unread_mesh_sets
    if not lost:
        return lost
    logger.warning(
        "pure-Python STEP reader leaves out of %s %d of the roots, of kinds it does not read: %s; they are missing "
        "from the result",
        src_path,
        sum(lost.values()),
        ", ".join(f"{n} {kind}" for kind, n in lost.items()),
    )
    from ada.fem.formats import conversion_report

    if conversion_report.is_collecting():
        report = conversion_report.current()
        stage, subject = "python step reader", str(src_path)
        for kind, n in lost.items():
            report.omitted(stage, kind, subject, "the pure-Python reader does not read this kind of root", count=n)
    return lost


def report_unresolved(
    src_path: str | pathlib.Path, census: dict[str, int] | None, not_taken: dict[str, int], read: int
) -> int:
    """Say how many roots of the file gave nothing in either reader, once the pure-Python one is through with a file
    that the native one gave up: a statement it does not recognise is passed over without an error. ``not_taken`` is
    what :func:`report_python_losses` returned, ``read`` how many solids it gave. Returns the number, 0 where the
    census is not exact."""
    if census is None or not getattr(census, "exact", True):
        return 0
    expected = sum(n - not_taken.get(kind, 0) for kind, n in census.items() if kind in NATIVE_ROOT_KINDS)
    if (missing := expected - read) <= 0:
        return 0
    from ada.fem.formats import conversion_report

    why = "neither reader could resolve the root"
    logger.warning("STEP reader left out %d of the roots in %s: %s", missing, src_path, why)
    if conversion_report.is_collecting():
        conversion_report.current().omitted("python step reader", "STEP root", str(src_path), why, count=missing)
    return missing


def _python_solids(src_path, given_up: dict[str, int] | None = None) -> Iterator[Geometry]:
    """The solids of the strict pure-Python reader. ``given_up`` is the census of a file the native reader gave up."""
    # local_pool=False: random-access two-pass index (valid for any reference order).
    # Strict: ``reader="auto"`` is documented as lossless, so a solid the reader cannot build
    # raises ``StepStreamUnsupported`` instead of being dropped. Callers that accept losing
    # unsupported solids ask for ``reader="tolerant"`` explicitly.
    from ada.cadit.step.read.stream_reader import stream_read_step

    not_taken, read = report_python_losses(src_path), 0
    for read, geom in enumerate(stream_read_step(src_path, local_pool=False, tolerant=False), 1):
        yield geom
    report_unresolved(src_path, given_up, not_taken, read)


#: What stands for a surface model in a copy for the native reader: as long, and no entity it knows.
_MASKED = b"SHELL_BASED_SURFACE_M0DEL"
_SURFACE_STATEMENT = re.compile(rb"(=\s*)" + SURFACE_MODEL.encode("ascii") + rb"(?=\s*\()")


def _mask_surfaces(src_path: str | pathlib.Path, masked: pathlib.Path) -> int:
    """Copy a STEP file to ``masked`` with its surface models made unknown to every reader; how many those are."""
    n, left = 0, b""
    with open(src_path, "rb") as fh, open(masked, "wb") as out:
        while new := fh.read(_CENSUS_CHUNK):
            data, more = _SURFACE_STATEMENT.subn(rb"\1" + _MASKED, left + new)
            n += more
            keep = max(len(data) - _CENSUS_OVERLAP, 0)  # a statement may be cut at the end
            out.write(data[:keep])
            left = data[keep:]
        out.write(left)
    return n


def _surfaces(src_path: str | pathlib.Path, n: int) -> Iterator[Geometry]:
    """The ``n`` surface models alone, by the pure-Python reader, which says of each shell whether it is open. It is
    much slower than the native one, so it gets nothing else to read."""
    from ada.cadit.step.read.stream_reader import read_roots_of_kinds

    read = 0
    for read, geom in enumerate(read_roots_of_kinds(src_path, {SURFACE_MODEL}), 1):
        yield geom
    report_unresolved(src_path, {SURFACE_MODEL: n}, {}, read)


def _solids_then_surfaces(src_path: str | pathlib.Path, census: RootCensus) -> Iterator[Geometry]:
    """The solids by the native reader, then the surface models by the pure-Python one."""
    with tempfile.TemporaryDirectory(prefix="ada-step-solids-") as folder:
        masked = pathlib.Path(folder) / pathlib.Path(src_path).name
        if _mask_surfaces(src_path, masked) == census.statements.get(SURFACE_MODEL):
            yield from _native_or_python(src_path, census, masked)
            return
    # One is written inside a string, or in a way the census reads and the copy does not have.
    yield from _python_solids(src_path)


def read_solids(src_path: str | pathlib.Path, *, tell_surfaces: bool = False) -> Iterator[Geometry]:
    """Yield one ``ada.geom.Geometry`` per solid. Uses the native reader when it
    decodes cleanly and reads every kind of root the file holds; otherwise the
    pure-Python reader reads the file.

    The file's roots are counted first (:func:`step_root_census`). Roots of kinds the native
    reader does not index (CSG primitives, faceted and tessellated bodies, loose curve sets)
    send the whole file to the pure-Python reader, at any file size, and so does a B-spline
    whose knots are implied, which the native reader reads wrongly without an error. A native stream that
    yields nothing gets the same second try. What the native reader passes over *while*
    streaming is known only at the end, when the solids before it have been handed on: it is
    counted and logged at WARNING there (and recorded in the conversion report), as a
    generator cannot take back what it yielded.

    ``tell_surfaces`` is for a writer that states a solid and a surface each as what it is: the surface models of a
    file are then read by the pure-Python reader (:func:`surfaces_python_tells`), after the solids."""
    if not native_available():
        yield from _python_solids(src_path)
        return

    census = file_census(src_path)
    unread = what_native_cannot_read(census)
    if unread:
        logger.info(
            "native STEP reader does not read %s in %s; using the pure-Python reader for the file",
            unread,
            src_path,
        )
        yield from _python_solids(src_path)
    elif tell_surfaces and (n := surfaces_python_tells(census)):
        logger.info("the pure-Python STEP reader reads the %d %s of %s", n, SURFACE_MODEL, src_path)
        if n < sum(census.values()):
            yield from _solids_then_surfaces(src_path, census)
        else:
            yield from _python_solids(src_path)
    else:
        yield from _native_or_python(src_path, census)


def _native_or_python(
    src_path: str | pathlib.Path, census: RootCensus | None, masked: pathlib.Path | None = None
) -> Iterator[Geometry]:
    """The solids by the native reader, or all by the pure-Python one when the native one gives nothing.
    ``masked`` is a copy without the surface models for the native one: those come after the solids then."""
    from ada.cadit.step.read.native_reader import (
        NativeReadStats,
        native_stream_read_step,
    )

    of_native = census
    if masked is not None:
        of_native = copy.copy(census)
        del of_native[SURFACE_MODEL]
    stats = NativeReadStats()
    gen = native_stream_read_step(masked or src_path, stats, report=False)
    # Probe the first solid: native decode failures show up here for files whose
    # geometry the hydrate path can't handle (the failing record kinds recur, so a
    # file that decodes its first solid reliably decodes the rest).
    try:
        first = next(gen)
    except StopIteration:
        # Nothing came out of the native reader. Whatever it passed over, the pure-Python
        # reader gets the file (as ``Part.read_step_file`` does): it builds the roots or raises.
        report_native_losses(
            src_path, stats, of_native, action="reading the file with the pure-Python reader", python_next=True
        )
        yield from _python_solids(src_path, census)
        return
    except NATIVE_DECODE_ERRORS as exc:
        logger.warning("native STEP reader failed (%s); falling back to pure-Python for %s", exc, src_path)
        yield from _python_solids(src_path, census)
        return

    yield first
    try:
        yield from gen
    except NATIVE_DECODE_ERRORS as exc:
        # A mid-stream native failure can't be un-yielded; surface it so the caller
        # fails loudly rather than silently truncating (rare — first-solid probe
        # catches the common case).
        raise NgeomDecodeError(f"native STEP reader failed mid-stream: {exc}") from exc
    report_native_losses(src_path, stats, of_native, mapped_items=True)
    if masked is not None:
        yield from _surfaces(src_path, census[SURFACE_MODEL])
