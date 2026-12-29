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

import pathlib
import re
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
        kinds = sorted(NATIVE_ROOT_KINDS | _python_root_kinds(), key=len, reverse=True)
        _census_regex = re.compile(rb"=\s*(" + b"|".join(k.encode("ascii") for k in kinds) + rb")\s*\(")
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
    their own, and the native reader yields the boolean tree only. The counts leave those out."""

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

    def __init__(
        self,
        counts=(),
        *,
        statements=None,
        operands: int = 0,
        exact: bool = True,
        implied_knots: str | None = None,
        odd_strings: bool = False,
    ):
        super().__init__(counts)
        self.statements = dict(self) if statements is None else statements
        self.operands = operands
        self.exact = exact
        self.implied_knots = implied_knots
        self.odd_strings = odd_strings


_ID_BYTES = frozenset(b"0123456789")
_SPACE_BYTES = frozenset(b" \t\r\n")
_REF = re.compile(rb"\s*#(\d+)\s*\Z")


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


def step_root_census(src_path: str | pathlib.Path) -> RootCensus | None:
    """How many roots of each kind a STEP file holds, for every kind either reader takes as a
    root; ``None`` when the file cannot be read.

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
    exact = True
    implied_knots = None
    odd_strings = False
    quoted = _Quoted(src_path)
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
                if at_end:
                    break
                carry = data[limit - _CENSUS_LOOKBEHIND :]
                offset += limit - _CENSUS_LOOKBEHIND
                first = False
    except OSError:
        return None
    statements = {kind: len(kind_ids) for kind, kind_ids in ids.items()}
    counts = dict(statements)
    operands = 0
    if operand_ids:
        for kind, kind_ids in ids.items():
            used = sum(1 for sid in kind_ids if sid in operand_ids)
            operands += used
            counts[kind] -= used
    return RootCensus(
        {kind: n for kind, n in counts.items() if n},
        statements=statements,
        operands=operands,
        exact=exact,
        implied_knots=implied_knots,
        odd_strings=odd_strings,
    )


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


def implied_knots_in(census: dict[str, int] | None) -> str | None:
    """The B-spline entity with implied knots the census met, which the native reader reads wrongly."""
    return getattr(census, "implied_knots", None)


def what_native_cannot_read(census: dict[str, int] | None) -> str | None:
    """What in the file calls for the pure-Python reader, in words for a log line; None when nothing does."""
    what = [f"{n} {kind}" for kind, n in roots_native_cannot_read(census).items()]
    if entity := implied_knots_in(census):
        what.append(f"B-splines whose knots are implied ({entity})")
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

    @property
    def total(self) -> int:
        return self.skipped + self.undecodable + self.empty + sum(self.not_indexed.values())

    def python_reader_may_recover(self) -> bool:
        """Whether rereading the file with the pure-Python reader can give a complete model:
        something was lost, and the file holds no root of a kind only the native reader takes
        (those the Python reader would lose in turn)."""
        native_only = NATIVE_ROOT_KINDS - _python_root_kinds()
        return self.total > 0 and not any(self.native_roots.get(kind) for kind in native_only)


def native_losses(
    stats: "NativeReadStats", census: dict[str, int] | None, *, count_not_indexed: bool = True
) -> NativeLosses:
    """Set what a finished native read yielded against the file's root census."""
    exact = getattr(census, "exact", True)
    census = census or {}
    native_roots = {kind: n for kind, n in sorted(census.items()) if kind in NATIVE_ROOT_KINDS and n}
    short = max(sum(native_roots.values()) - stats.buffers, 0)
    return NativeLosses(
        skipped=short if exact else 0,
        skipped_unknown=bool(short) and not exact,
        undecodable=stats.undecodable,
        empty=stats.empty,
        not_indexed=roots_native_cannot_read(census) if count_not_indexed else {},
        native_roots=native_roots,
    )


def report_native_losses(
    src_path: str | pathlib.Path,
    stats: "NativeReadStats",
    census: dict[str, int] | None = None,
    *,
    action: str = "they are missing from the result",
) -> NativeLosses:
    """Account for a finished native read of ``src_path``: one WARNING for the file with the
    counts of what produced no geometry, and a finding per cause in the conversion report when
    one is being collected. Silent when nothing was lost. ``census`` is taken here unless the
    caller already has it."""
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
    if not losses.total:
        return losses

    parts = []
    if losses.skipped:
        of = ", ".join(f"{n} {kind}" for kind, n in losses.native_roots.items())
        parts.append(f"{losses.skipped} root(s) it could not resolve (the file holds {of})")
    if losses.undecodable:
        parts.append(f"{losses.undecodable} buffer(s) that decoded to no geometry")
    if losses.empty:
        parts.append(f"{losses.empty} root(s) it resolved to no faces")
    if losses.not_indexed:
        kinds = ", ".join(f"{n} {kind}" for kind, n in losses.not_indexed.items())
        parts.append(f"{sum(losses.not_indexed.values())} root(s) of kinds it does not read ({kinds})")
    logger.warning(
        "native STEP reader left out %d of the roots in %s: %s; %s",
        losses.total,
        src_path,
        "; ".join(parts),
        action,
    )

    from ada.fem.formats import conversion_report

    if conversion_report.is_collecting():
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
        for kind, n in losses.not_indexed.items():
            report.omitted(stage, kind, subject, "the native reader does not read this kind of root", count=n)
    return losses


def report_python_losses(src_path: str | pathlib.Path, census: dict[str, int] | None = None) -> dict[str, int]:
    """Say which roots of the file the pure-Python reader has no builder for: one WARNING with the kinds and counts,
    and a finding per kind in the conversion report when one is being collected. For every route that gives a file
    to that reader. Returns the counts by kind; ``census`` is taken here unless the caller has it."""
    census = file_census(src_path) if census is None else census
    lost = {kind: n for kind in sorted(NATIVE_ROOT_KINDS - _python_root_kinds()) if (n := (census or {}).get(kind))}
    if not lost:
        return lost
    logger.warning(
        "pure-Python STEP reader leaves out %d of the roots in %s, of kinds it does not read: %s; "
        "they are missing from the result",
        sum(lost.values()),
        src_path,
        ", ".join(f"{n} {kind}" for kind, n in lost.items()),
    )
    from ada.fem.formats import conversion_report

    if conversion_report.is_collecting():
        for kind, n in lost.items():
            conversion_report.current().omitted(
                "python step reader",
                kind,
                str(src_path),
                "the pure-Python reader does not read this kind of root",
                count=n,
            )
    return lost


def _python_solids(src_path) -> Iterator[Geometry]:
    # local_pool=False: random-access two-pass index (valid for any reference order).
    # Strict: ``reader="auto"`` is documented as lossless, so a solid the reader cannot build
    # raises ``StepStreamUnsupported`` instead of being dropped. Callers that accept losing
    # unsupported solids ask for ``reader="tolerant"`` explicitly.
    from ada.cadit.step.read.stream_reader import stream_read_step

    report_python_losses(src_path)
    yield from stream_read_step(src_path, local_pool=False, tolerant=False)


def read_solids(src_path: str | pathlib.Path) -> Iterator[Geometry]:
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
    generator cannot take back what it yielded."""
    if not native_available():
        yield from _python_solids(src_path)
        return

    census = file_census(src_path)
    if unread := what_native_cannot_read(census):
        logger.info(
            "native STEP reader does not read %s in %s; using the pure-Python reader for the file",
            unread,
            src_path,
        )
        yield from _python_solids(src_path)
        return

    from ada.cadit.step.read.native_reader import (
        NativeReadStats,
        native_stream_read_step,
    )

    stats = NativeReadStats()
    gen = native_stream_read_step(src_path, stats, report=False)
    # Probe the first solid: native decode failures show up here for files whose
    # geometry the hydrate path can't handle (the failing record kinds recur, so a
    # file that decodes its first solid reliably decodes the rest).
    try:
        first = next(gen)
    except StopIteration:
        # Nothing came out of the native reader. Whatever it passed over, the pure-Python
        # reader gets the file (as ``Part.read_step_file`` does): it builds the roots or raises.
        report_native_losses(src_path, stats, census, action="reading the file with the pure-Python reader")
        yield from _python_solids(src_path)
        return
    except NATIVE_DECODE_ERRORS as exc:
        logger.warning("native STEP reader failed (%s); falling back to pure-Python for %s", exc, src_path)
        yield from _python_solids(src_path)
        return

    yield first
    try:
        yield from gen
    except NATIVE_DECODE_ERRORS as exc:
        # A mid-stream native failure can't be un-yielded; surface it so the caller
        # fails loudly rather than silently truncating (rare — first-solid probe
        # catches the common case).
        raise NgeomDecodeError(f"native STEP reader failed mid-stream: {exc}") from exc
    report_native_losses(src_path, stats, census)
