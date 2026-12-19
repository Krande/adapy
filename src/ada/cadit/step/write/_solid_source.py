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

    def __init__(self, counts=(), *, statements=None, operands: int = 0, exact: bool = True):
        super().__init__(counts)
        self.statements = dict(self) if statements is None else statements
        self.operands = operands
        self.exact = exact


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
    bytes each) and the operand ids, and subtracts at the end. See :class:`RootCensus`."""
    from array import array

    regex = _root_regex()
    ids: dict[str, array] = {}
    operand_ids: set[int] = set()
    exact = True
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
                for m in regex.finditer(data):
                    if not begin <= m.start() < limit:
                        continue
                    kind = m.group(1).decode("ascii")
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
        {kind: n for kind, n in counts.items() if n}, statements=statements, operands=operands, exact=exact
    )


def roots_native_cannot_read(census: dict[str, int] | None) -> dict[str, int]:
    """The roots in ``census`` of kinds the pure-Python reader builds and the native reader does
    not index at all (CSG primitives, faceted and tessellated bodies, loose curve sets)."""
    if not census:
        return {}
    python_only = _python_root_kinds() - NATIVE_ROOT_KINDS
    return {kind: n for kind, n in sorted(census.items()) if kind in python_only and n}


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


def _python_solids(src_path) -> Iterator[Geometry]:
    # local_pool=False: random-access two-pass index (valid for any reference order).
    # Strict: ``reader="auto"`` is documented as lossless, so a solid the reader cannot build
    # raises ``StepStreamUnsupported`` instead of being dropped. Callers that accept losing
    # unsupported solids ask for ``reader="tolerant"`` explicitly.
    from ada.cadit.step.read.stream_reader import stream_read_step

    yield from stream_read_step(src_path, local_pool=False, tolerant=False)


def read_solids(src_path: str | pathlib.Path) -> Iterator[Geometry]:
    """Yield one ``ada.geom.Geometry`` per solid. Uses the native reader when it
    decodes cleanly and reads every kind of root the file holds; otherwise the
    pure-Python reader reads the file.

    The file's roots are counted first (:func:`step_root_census`). Roots of kinds the native
    reader does not index (CSG primitives, faceted and tessellated bodies, loose curve sets)
    send the whole file to the pure-Python reader, at any file size. A native stream that
    yields nothing gets the same second try. What the native reader passes over *while*
    streaming is known only at the end, when the solids before it have been handed on: it is
    counted and logged at WARNING there (and recorded in the conversion report), as a
    generator cannot take back what it yielded."""
    if not native_available():
        yield from _python_solids(src_path)
        return

    census = step_root_census(src_path)
    not_indexed = roots_native_cannot_read(census)
    if not_indexed:
        logger.info(
            "native STEP reader does not read %s in %s; using the pure-Python reader for the file",
            ", ".join(f"{n} {kind}" for kind, n in not_indexed.items()),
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
