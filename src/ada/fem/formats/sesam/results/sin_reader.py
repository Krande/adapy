"""Pure-Python reader for Sesam SIN (Norsam) binary result files.

Walks the file's per-type blocks and exposes:

* :func:`iter_named_blocks` — every preamble-marked block (file header
  records + per-type blocks), as ``(offset, name)`` tuples.
* :class:`TypeBlock` — decoded header for one data type
  (``name``, ``nfield``, ``ndim``, ``dims``, ``count``,
  ``pointer_table``, ``records_start``).
* :func:`open_sin` — entry point; returns a :class:`SinFile` with
  ``types`` (list of TypeBlock keyed by name) and ``iter_records``
  for record-by-record float access.

The layout is described in ``SIN_FORMAT.md`` in this directory.

Byte access goes through a :class:`ByteSource`
(:mod:`ada.fem.formats.sesam.results.byte_source`) so the same decoder
runs over an ``mmap`` of a local file (:func:`open_sin`, the default) or a
range-streamed object (no whole file on disk / past the browser's 2 GiB
buffer cap). Needs ``numpy``; the layout is random-access by design.
"""

from __future__ import annotations

import mmap
import re
import struct
from dataclasses import dataclass, field
from pathlib import Path
from typing import IO, Any, Iterator, Union

from ada.fem.formats.sesam.results.byte_source import ByteSource, MmapSource
from ada.fem.results import sin_native

PREAMBLE = 0x803
NAME_LEN = 8
SLOT_STRIDE = 8  # bytes between consecutive header values
SLOT_VALUE_OFFSET = 4  # high 4 bytes of each 8-byte slot hold the value
# Hard cap on records per type-block. SIF schema reality: the largest
# real Sesam result tables we've seen are <10 M records (large eigen
# RVFORCES blocks land near ~800 K). A block whose decoded
# ``prod(dims)`` exceeds this is rejected as garbage rather than
# allocating billions of Python ints into the pointer table — that
# path caused 15 GiB heap allocations on a 5 GB SIN and froze the
# host machine.
_MAX_RECORDS_PER_BLOCK = 50_000_000
# Upper bound on a single record's byte size. Real SIF records are
# NFIELD words wide; even outliers like GELMNT1 with 20 node-ids cap
# out at < 200 bytes. 4 KiB gives generous padding for variable-NFIELD
# rows + Fortran direct-access alignment when we jump past a block's
# records section during _discover_blocks.
_MAX_RECORD_BYTES = 4096


_SCAN_WINDOW = 64 * 1024 * 1024  # 64 MiB per find() chunk
_RECORD_CHUNK = 1 << 16  # records decoded per native call in iter_records


def _validate_first_record(data: Any, block: "TypeBlock") -> bool:
    """Read NFIELD of the first non-zero pointer and check it's sane.

    Real Sesam records start with a NFIELD count stored as a float;
    valid values are in [2, 64] (the per-type-block NFIELD is the
    minimum, individual records can be larger e.g. GELMNT1 with 20-
    node bricks → NFIELD=24). A false-positive preamble inside
    record data tends to point to garbage NFIELDs (huge negative
    values, NaN, ints reinterpreted as floats giving 1e38 etc.) —
    catching these here keeps phantom blocks from shadowing real
    ones in :attr:`SinFile.type_blocks`.
    """
    file_end = len(data)
    for word_ptr in block.pointer_table:
        if word_ptr <= 0:
            continue
        nfield_byte = (word_ptr - 1) * 4
        if nfield_byte < 0 or nfield_byte + 4 > file_end:
            return False
        try:
            nfield_f = struct.unpack_from("<f", data, nfield_byte)[0]
        except struct.error:
            return False
        # NaN/inf compare False. Cast via int() to surface huge floats
        # as out-of-range too. Accept NFIELD >= 1: some Sesam result
        # types (RDPOINTS on cantilever) write a leading "marker"
        # record with NFIELD=1.0 — real data, just a different shape
        # than the type-block's schema NFIELD. Real-record NFIELDs
        # observed up to ~64 (20-node solid elements via GELMNT1);
        # 256 is a generous upper bound for future formats.
        if not (nfield_f == nfield_f):  # NaN check
            return False
        if not (1.0 <= nfield_f <= 256.0):
            return False
        try:
            nfield_i = int(nfield_f)
        except (ValueError, OverflowError):
            return False
        if not (1 <= nfield_i <= 256):
            return False
        return True
    # Empty / all-zero pointer table — treat as valid (rare but
    # happens for capacity-only blocks like BNBCD with count=0).
    return True


# Pointer values are read in large contiguous blocks (cheap, sequential);
# the per-record NFIELD validity check — the only access that faults
# *scattered* record pages — runs in small early-exiting steps so the
# garbage cap-slots past the real cutoff are never dereferenced.
_PTR_READ_SLOTS = 1 << 16  # 64 K slots / 512 KiB per value-read block
_PTR_FINE_SLOTS = 256  # NFIELD-validation granularity (bounds garbage faults)


def _first_invalid(source: ByteSource, ptrs: Any, file_end: int, words: "list | None" = None) -> int:
    """Index of the first non-zero invalid pointer in *ptrs*.

    A pointer is valid iff it is 0 (sparse slot) or its NFIELD word (at
    ``ptr-1``) is an integral float in [1, 1024]. Real pointers form a
    contiguous valid prefix; the first non-zero pointer that fails marks
    the end of the real table — everything after is record data being
    misread as pointers.

    On multi-super-element files, huge RV* tables encode ``dims`` as a CAP
    (~20 M) rather than the real populated count, so this truncation is
    what keeps the reader from materialising millions of phantom records.

    Scanned in ``_PTR_FINE_SLOTS`` steps with an early exit. The NFIELD
    gather is the only access that faults scattered record pages: the
    garbage cap-slots beyond the cutoff are float-bit values pointing all
    over a multi-GB file, so validating the whole table at once faults ~3x
    the real record span just to find a cutoff in the first ~1.5 M slots.
    Stopping at the first invalid step touches only the real records' pages
    plus the single step that straddles the cutoff (see the range-IO
    backend notes; the mmap path benefits identically — fewer faults).

    ``words`` (a list): also collect, per slot up to the cutoff, the NFIELD word
    and the record's FIRST data word (IRES for an RV* table), read in the same
    gather -- the two words are adjacent, so they cost no page the NFIELD check
    does not already fetch. Appended as ``(nfields, firsts)`` float32 pairs (NaN
    where a slot has no such word in the file). A range-streamed reader groups
    each RV* table's records by case from these (:class:`_CaseIndex`) instead
    of sweeping the whole table again for them.
    """
    import numpy as np

    buf = sin_native.buffer(source)
    if buf is not None:
        return int(sin_native.kernels().first_invalid(buf, sin_native.int64s(ptrs)))
    total = int(ptrs.size)
    if total == 0:
        return 0
    for s in range(0, total, _PTR_FINE_SLOTS):
        seg = ptrs[s : s + _PTR_FINE_SLOTS]
        nonzero = seg != 0
        nfield_bytes = (seg - 1) * 4
        in_bounds = (nfield_bytes >= 0) & (nfield_bytes + 4 <= file_end)
        # Word index 0 is a safe placeholder for out-of-bounds/zero rows so
        # the gather can't raise — they get masked out below.
        word_idx = np.where(in_bounds & nonzero, nfield_bytes // 4, 0).astype(np.int64)
        if words is None:
            nfield_at = source.gather_f32(word_idx)
        else:
            has_first = in_bounds & nonzero & (seg * 4 + 4 <= file_end)
            first_idx = np.where(has_first, seg, 0).astype(np.int64)
            both = source.gather_f32(np.concatenate((word_idx, first_idx)))
            nfield_at, first_at = both[: seg.size], both[seg.size :]
        # NFIELD must be a positive integer in [1, 1024]. NaN/inf compare
        # False; casting to int32 then back catches non-integer floats.
        # The cast warns on NaN/inf — expected (garbage tail) and masked
        # out by the range check anyway.
        with np.errstate(invalid="ignore"):
            nfield_int = nfield_at.astype(np.int32).astype(np.float32)
        nfield_like = (nfield_at == nfield_int) & (nfield_at >= 1.0) & (nfield_at <= 1024.0)
        invalid = nonzero & ~(in_bounds & nfield_like)
        cut = int(np.argmax(invalid)) if invalid.any() else seg.size
        if words is not None:
            nf = np.where(in_bounds & nonzero, nfield_at, np.nan).astype(np.float32)
            fw = np.where(has_first, first_at, np.nan).astype(np.float32)
            words.append((nf[:cut], fw[:cut]))
        if cut < seg.size:
            return s + cut
    return total


def _truncate_pointer_table(source: Any, ptrs: Any) -> int:
    """Return the index of the first non-zero invalid pointer in *ptrs*.

    Thin wrapper over :func:`_first_invalid` that also accepts a raw
    bytes-like / ``mmap`` buffer (wrapping it in a :class:`MmapSource`),
    so callers and unit tests can pass either a :class:`ByteSource` or the
    underlying buffer.
    """
    if not isinstance(source, ByteSource):
        source = MmapSource(source)
    return _first_invalid(source, ptrs, source.size())


def _read_pointer_table(source: ByteSource, offset: int, max_slots: int, words: "list | None" = None) -> Any:
    """Stream a block's pointer table, validating in fine steps and
    stopping at the real cutoff.

    Pointer *values* are read in large contiguous ``_PTR_READ_SLOTS``
    blocks (cheap sequential bytes); validity is checked via
    :func:`_first_invalid` so the garbage cap-slots past the cutoff are
    never dereferenced. Returns the truncated numpy int64 word-offset
    table. This is the single pointer-table reader for both the mmap and
    the range-streamed backend.
    """
    import numpy as np

    buf = sin_native.buffer(source)
    if buf is not None:
        return sin_native.kernels().read_pointer_table(buf, int(offset), int(max_slots))
    file_end = source.size()
    avail = max(0, (file_end - offset) // SLOT_STRIDE)
    max_slots = min(max_slots, avail)
    if max_slots <= 0:
        return np.empty(0, dtype=np.int64)
    pieces: list[Any] = []
    pos = 0
    while pos < max_slots:
        n = min(_PTR_READ_SLOTS, max_slots - pos)
        u32 = source.frombuffer(np.uint32, n * 2, offset + pos * SLOT_STRIDE)
        ptrs = u32[1::2].astype(np.int64)  # value half of each 8-byte slot
        cut = _first_invalid(source, ptrs, file_end, words)
        pieces.append(ptrs[:cut])
        if cut < ptrs.size:
            break
        pos += n
    if not pieces:
        return np.empty(0, dtype=np.int64)
    return pieces[0] if len(pieces) == 1 else np.concatenate(pieces)


def _find_preamble(data: Any, start: int, stop: int) -> int:
    """Return offset of the next 0x803 preamble in ``data[start:stop]``,
    or -1 if not found. Wraps the bytes/mmap ``.find`` API."""
    needle = struct.pack("<I", PREAMBLE)
    return data.find(needle, start, stop)


def _find_preamble_chunked(data: Any, start: int, stop: int) -> int:
    """Scan for the next preamble in fixed-size windows, dropping each
    window's pages from the page cache after the chunk is searched.

    ``mmap.find`` is implemented in C and touches every page in its
    [start, stop) range. On a multi-GB SIN with blocks scattered
    across the file (Sesam writes some sections near offset 0, some
    near 5 GB), a single unbounded ``.find`` faults *every* page in
    the gap and pushes RSS past the 4 GiB cgroup limit. Chunking the
    scan + ``madvise(MADV_DONTNEED)`` after each chunk keeps the
    touched-but-resident set bounded to ``_SCAN_WINDOW``.

    NAME_LEN bytes of overlap between chunks guarantee a preamble
    straddling a chunk boundary is still found.
    """
    needle = struct.pack("<I", PREAMBLE)
    pos = start
    while pos < stop:
        win_end = min(pos + _SCAN_WINDOW, stop)
        hit = data.find(needle, pos, win_end)
        if hit >= 0:
            return hit
        if isinstance(data, mmap.mmap):
            try:
                page = mmap.ALLOCATIONGRANULARITY
                aligned_start = (pos // page) * page
                aligned_end = ((win_end + page - 1) // page) * page
                length = aligned_end - aligned_start
                if length > 0:
                    data.madvise(mmap.MADV_DONTNEED, aligned_start, length)
            except (AttributeError, OSError, ValueError):
                pass
        # Advance — but always strictly forward, so we don't spin if
        # the overlap brings us back to the same position (which
        # happens when the remaining range is smaller than NAME_LEN).
        new_pos = win_end - NAME_LEN
        if new_pos <= pos:
            new_pos = win_end
        pos = new_pos
    return -1


# Names of the four file-header records (in order) that open every
# SIN file. They aren't "data" types — pure control directives.
_HEADER_NAMES = ("NORSAM", "ALLOCATE", "RESULTS", "IEND")


def _read_u32_slot(source: ByteSource, off: int) -> int:
    """Return the u32 value stored in the high 4 bytes of an 8-byte slot."""
    if off + SLOT_STRIDE > source.size():
        return 0
    return source.u32(off + SLOT_VALUE_OFFSET)


_NAME_BODY = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789")
_NAME_FIRST = set(b"ABCDEFGHIJKLMNOPQRSTUVWXYZ")


def _is_block_name(raw: bytes) -> bool:
    """Return True iff ``raw`` looks like a real SIF type name.

    Real names are uppercase ASCII letters + optional trailing digits,
    space-padded to ``NAME_LEN`` (e.g. ``"GNODE   "``, ``"RVNODDIS"``,
    ``"GELMNT1 "``). The 4-byte preamble pattern (``0x00000803``) does
    occur inside record data; the previous "any printable ASCII"
    filter let those false positives through (``"FILENAME"`` appeared
    inside the NORSAM record on real-world files). This filter rules
    them out by requiring the first byte to be an uppercase letter
    and disallowing embedded spaces / lowercase / punctuation.
    """
    if not raw or raw[0] not in _NAME_FIRST:
        return False
    saw_space = False
    for b in raw:
        if b == 0x20:  # trailing-space pad — only valid after the name body
            saw_space = True
            continue
        if saw_space:
            return False
        if b not in _NAME_BODY:
            return False
    return True


def iter_named_blocks(data: Any) -> Iterator[tuple[int, str]]:
    """Yield ``(preamble_offset, name)`` for every block in ``data``.

    A block is a 4-byte preamble equal to :data:`PREAMBLE` followed
    by an 8-byte ASCII name (space-padded). Catches the four file-
    header records (NORSAM / ALLOCATE / RESULTS / IEND) plus every
    per-type data block.

    Accepts any object that supports ``.find(needle, pos)`` and
    ``__getitem__`` with byte slices — both ``bytes`` and
    ``mmap.mmap`` qualify.
    """
    needle = struct.pack("<I", PREAMBLE)
    i = 0
    while True:
        i = data.find(needle, i)
        if i < 0:
            return
        if i + 4 + NAME_LEN <= len(data):
            raw = bytes(data[i + 4 : i + 4 + NAME_LEN])
            if _is_block_name(raw):
                yield i, raw.decode("ascii").rstrip()
        i += 1


@dataclass
class TypeBlock:
    """Decoded header for one data-type block.

    ``records_start`` is the byte offset of the first record's first
    field (NFIELD). ``pointer_table`` lists the word offset of each
    record — multiply by 4 for byte offset. Records with a zero
    pointer represent unused capacity slots (the SIF spec allows
    pre-allocated tables with ``populated < capacity``).

    ``type_flag`` (slot[2], "+0x20") is a Norsam type-class enum: 31
    for "all-int" tables (GNODE, GELMNT1), 21 for mixed-int/float
    tables with header id (GCOORD, GELREF1, GELTH, BNBCD), 20 for
    material/section scalars (MISOSEL), 2 for 2-D result-vector
    tables (RVNODDIS, RVSTRESS, RDPOINTS), 1 for result-definition
    records (RDSTRESS, RDIELCOR, RDRESREF), 41 for text-tagged
    records (TDMATER, TDRESREF), 0 for the PTAB pointer table itself.
    Stored for diagnostics; the reader doesn't consume it.

    ``ptr_table_word`` (slot[3], "+0x28") is a redundant cross-check
    that holds the 8-byte-word offset of slot[6] (== the first
    pointer slot's value field). The decoder uses this to derive
    ``ndim`` deterministically instead of relying on a cap-vs-pop
    heuristic.
    """

    preamble_offset: int
    name: str
    nfield: int
    type_flag: int
    ptr_table_word: int
    ndim: int
    # slot[4 + 2d + 1] and slot[4 + 2d]. Usually equal; where a writer grew the
    # table (see _anchored_grown_ndim), ``dims`` is the allocation that sizes the
    # pointer table and ``capacity`` the highest id in use.
    dims: tuple[int, ...]  # populated count per dimension
    capacity: tuple[int, ...]  # allocated capacity per dimension
    pointer_table_offset: int
    # numpy int64 array of word-offsets (one per record slot). Stored
    # as numpy rather than ``list[int]`` because large eigen tables
    # have up to 20 M entries — Python int + list overhead would push
    # 600 MiB+ per block, blowing past the 4 GiB worker cap on the
    # biggest multi-super-element decks. int64 storage is 8 B/entry →
    # 160 MiB for the biggest table.
    pointer_table: Any
    records_start: int

    @property
    def count(self) -> int:
        """Number of populated (non-zero pointer) records."""
        # numpy fast path; falls back to Python iteration for lists.
        import numpy as np

        if isinstance(self.pointer_table, np.ndarray):
            return int((self.pointer_table != 0).sum())
        return sum(1 for p in self.pointer_table if p != 0)

    @property
    def record_words(self) -> int:
        """Per-record stride in 32-bit words (NFIELD + even-word pad)."""
        return self.nfield + (self.nfield & 1)


#: Result tables (RVNODDIS, RVSTRESS, RVFORCES, ...) share this prefix; an entry
#: listing one of them carries results.
_RESULT_BLOCK_PREFIX = "RV"

#: The records a superelement assembly's top level holds (Results Interface
#: File 4.3.2): the hierarchy itself, each superelement's statistics, and the
#: placement of each first-level repeat.
_HIERARCHY_BLOCK = "HIERARCH"
_TRANSFORM_BLOCK = "HSUPTRAN"


@dataclass(frozen=True)
class OmittedBlock:
    """A type-block of a SIN that could not be decoded, and so is missing from every read."""

    name: str
    offset: int  # byte offset of the block's preamble
    iref: int | None  # the super-element it belongs to, when known
    reason: str


class SuperElementError(ValueError):
    """A superelement selection that names nothing this SIN can read.

    The message lists every superelement in the file, with its element count
    and whether it has results, so the caller can pick one of them.
    ``alternatives`` holds the same rows as :class:`SuperElementInfo`.
    """

    def __init__(self, message: str, alternatives: "tuple[SuperElementInfo, ...]" = ()) -> None:
        super().__init__(message)
        self.alternatives = tuple(alternatives)


@dataclass(frozen=True)
class SuperElementInfo:
    """One superelement of a SIN, as :meth:`SinFile.hierarchy` lists it.

    A SIN written for a superelement assembly holds the whole assembly: one
    RESULTS entry per superelement that has data, plus the hierarchy (HIERARCH)
    that ties them together. The top level of such an assembly typically holds
    only the hierarchy records — no mesh, no results — while each first-level
    superelement carries its own mesh, numbering and result tables.

    A SIN without a hierarchy lists one row per RESULTS entry, with ``ihref``
    ``None``, ``index`` 1 and ``level`` 1.
    """

    #: HIERARCH IHREF (None when the file has no HIERARCH).
    ihref: int | None
    #: Superelement type number (IDENT SELTYP / HIERARCH ISELTY). A SIN entry
    #: without an IDENT record and outside any hierarchy uses its IREF.
    seltyp: int
    #: Instance of the type (HIERARCH INDSEL); 1 when there is no hierarchy.
    index: int
    #: HIERARCH ISLEVL; 1 is the first level.
    level: int
    #: IHREF of the parent, None for the top.
    parent: int | None
    #: IHREF of each child.
    children: tuple[int, ...]
    #: The RESULTS entry (IREF) carrying this superelement's data, or None.
    iref: int | None
    #: Populated GELMNT1 records (0 when there are none).
    element_count: int
    #: Populated GNODE (or GCOORD) records.
    node_count: int
    #: Every type-block name the entry's PTAB lists.
    block_names: frozenset[str]
    #: The superelement's placement from HSUPTRAN, when the hierarchy gives
    #: one: a 4x4 matrix as 16 values in ROW-major order, so
    #: ``np.reshape(transform, (4, 4))`` is the matrix. The file stores it
    #: column by column (Results Interface File 4.3.2.3: T(1,1), T(2,1),
    #: T(3,1), T(4,1), T(1,2), ...); the reader transposes it.
    transform: tuple[float, ...] | None = None

    @property
    def label(self) -> str:
        """Xtract's name for the superelement: ``SEL<type>.IND<instance>`` for
        a first-level (or any child) superelement, ``R<type>`` for the top of
        an assembly."""
        if self.level == 1 or self.parent is not None:
            return f"SEL{self.seltyp}.IND{self.index}"
        return f"R{self.seltyp}"

    @property
    def has_results(self) -> bool:
        """Whether the entry lists any result table (RV*). By name: a listed
        table may still be empty."""
        return any(n.startswith(_RESULT_BLOCK_PREFIX) for n in self.block_names)

    @property
    def has_mesh(self) -> bool:
        """Whether the entry has elements: populated GELMNT1 records, not just
        a GELMNT1 block (a summary-only entry can list empty stubs)."""
        return self.element_count > 0

    @property
    def is_top(self) -> bool:
        return self.parent is None

    def describe(self) -> str:
        """``"<label>: <n> elements, results: yes/no"`` plus why it cannot be
        read, when it cannot."""
        text = f"{self.label}: {self.element_count} elements, results: {'yes' if self.has_results else 'no'}"
        if self.iref is None or not self.has_mesh:
            text += " (top level, hierarchy only)" if self.is_top and self.children else " (no elements)"
        return text


#: What :meth:`SinFile.resolve_super_element` accepts.
SuperElementSpec = Union[int, str, tuple, SuperElementInfo]

_SPEC_PATTERN = re.compile(r"\s*(?:SEL|R)?\s*(\d+)\s*(?:\.\s*(?:IND)?\s*(\d+))?\s*", re.IGNORECASE)


def _parse_super_element_spec(spec: Any) -> tuple[int, int | None]:
    """``(seltyp, index or None)`` from an int, a ``(type, index)`` pair or a
    label such as ``"SEL10.IND1"``, ``"10.1"``, ``"10"`` or ``"R100"``."""
    import numbers

    if isinstance(spec, bool):
        raise SuperElementError(f"not a superelement: {spec!r}")
    if isinstance(spec, numbers.Integral):
        return int(spec), None
    if isinstance(spec, (tuple, list)) and len(spec) == 2:
        try:
            return int(spec[0]), int(spec[1])
        except (TypeError, ValueError):
            raise SuperElementError(f"not a superelement (type, index) pair: {spec!r}") from None
    if isinstance(spec, str):
        m = _SPEC_PATTERN.fullmatch(spec)
        if m is None:
            raise SuperElementError(
                f"not a superelement: {spec!r}; give a type number (10), type.instance (10.1) "
                "or Xtract's label (SEL10.IND1)"
            )
        return int(m.group(1)), (int(m.group(2)) if m.group(2) is not None else None)
    raise SuperElementError(f"not a superelement: {spec!r}")


def _trim_stale_packed_tail(pointer_table: Any, type_flag: int, dims: list[int]) -> Any:
    """Cut a 2-D result table's pointer table at its packed extent when stale slots follow.

    Some writers record a 2-D result table (type flag 2: cases × entities)
    with a single dim word holding ``n_cases * 100000 + n_entities`` — e.g.
    ``1200450`` for 12 cases of 450 nodes. On every packed table surveyed the
    real table spans exactly ``n_cases * n_entities`` slots (sometimes one
    more), which is also why eigen decks appear to report "~20 M".

    The capacity past that extent is not always zero-filled: a deck rewritten
    after its analysis was seen with stale pointers sprinkled among zeros
    there — every one of them also in the BELOAD1 pointer table, i.e. element
    load records, whose first word (the load case) is also a valid result
    case number. They pass the NFIELD check that otherwise ends the table, and
    read as extra rows of a result case — which then no longer lines up
    row-for-row with the other cases.

    Why a wrong unpacking must not cut data: the packing is ambiguous once
    ``n_entities >= 100000`` (8 cases of 150855 entities would read as
    9 × 50855), and the computed extent would then fall INSIDE the real table,
    where a sparse table (element tables have empty slots for elements without
    results) may well hold a zero. The writers surveyed do not pack in that
    case — one file stores its node table packed and its 128k-element table as
    two dims side by side; another stores [8, 150855] and [8, 318483] as two
    dims — but the guard does not rely on it. It trims only when:

    * the slot right at the extent is empty (a plain count misread as packed,
      on a dense table, has a live pointer there);
    * fewer slots follow the extent than precede it (an extent that landed
      inside a real table would leave most of it behind);

    and it only ever shortens the table. A stronger check (for instance that
    the tail's pointers resolve to another type's records) would need the
    other blocks, which are not decoded yet at this point.
    """
    if type_flag != 2 or len(dims) != 1 or dims[0] < 100_000:
        return pointer_table
    extent = (dims[0] // 100_000) * (dims[0] % 100_000)
    if extent <= 0 or pointer_table.size <= extent + 1:
        return pointer_table
    if pointer_table[extent] != 0:
        return pointer_table
    if pointer_table.size - (extent + 1) >= extent:
        return pointer_table
    return pointer_table[: extent + 1]


def _anchored_grown_ndim(source: ByteSource, payload: int, dim_bytes: int) -> int:
    """NDIM of a block whose dimension pairs record a table grown past its extent.

    Returns 0 unless the header matches the layout below exactly.

    Many writers put one more slot after the dimension pairs, so that the anchor
    (``ptr_table_word``) leaves ``2 * NDIM + 1`` slots between the fixed header and
    the pointer table: NDIM cannot be divided out of the gap, and the dimensions
    are found by walking pairs whose two words are equal. Most files write every
    pair that way. Some write a pair as two different words ``(used, allocated)``
    — seen on result-definition blocks of large decks, one of them with
    quasi-static wave cases and stored combinations (RDSTRESS ``(25, 100)`` whose
    only records are ids 24 and 25; RDIELCOR; RDNODBOC; a packed RDPOINTS, see
    :func:`_trim_stale_packed_tail`, whose second word packs twice the element
    count of the first), and on their result tables (an RVSTRESS written
    ``(c, c), (m, n)`` for c cases, n elements, highest stressed element m; an
    RDPOINTS written ``(1, 2), (n, n)``). In every one of them the pointer table spans exactly the
    product of the second words, its records lie inside the first words' range,
    and the next block's preamble follows its last slot. The walk stopped at the
    first unequal pair, so these blocks decoded one dimension short (or none) and
    read only a sliver of their table: a deck's shell stresses were dropped whole,
    and its result points reduced to two elements.

    Why this cannot change a block that reads today: the caller applies it only
    where the walk found FEWER pairs than the anchor has room for, which is a block
    that today reads a table cut short by a missing dimension. The anchor must
    leave room for exactly ``k`` pairs plus the trailing slot (``1 <= k <= 4``),
    and each pair must satisfy ``0 < used <= allocated``; a header that does not
    is left to the walk. The pointer table is then read from the same offset,
    only longer, and is still cut by the pointer-validity check, so the table read
    before is its prefix: records are only ever added.
    """
    if dim_bytes <= 0 or dim_bytes % (2 * SLOT_STRIDE) != SLOT_STRIDE:
        return 0
    k = dim_bytes // (2 * SLOT_STRIDE)
    if not 1 <= k <= 4:
        return 0
    for d in range(k):
        used = _read_u32_slot(source, payload + (4 + 2 * d) * SLOT_STRIDE)
        allocated = _read_u32_slot(source, payload + (4 + 2 * d + 1) * SLOT_STRIDE)
        if not 0 < used <= allocated:
            return 0
    return k


def _decode_type_block(
    source: ByteSource, preamble_off: int, next_preamble: int | None = None, *, _header_only: bool = False
) -> TypeBlock:
    """Decode one per-type block. ``next_preamble`` is accepted for
    signature compatibility; the pointer-table read is clamped to the file
    end and truncated at the real cutoff regardless."""
    name = source.read(preamble_off + 4, NAME_LEN).decode("ascii").rstrip()
    # Payload (slot stream) starts right after the 8-byte name.
    payload = preamble_off + 4 + NAME_LEN

    # Header slot layout:
    #   slot[0]: zero pad (always 0)
    #   slot[1]: NFIELD — base record width in 32-bit words
    #   slot[2]: type-flag enum (see TypeBlock.type_flag)
    #   slot[3]: ptr_table_word — 8-byte-word offset of slot[6]'s
    #            value field == first pointer entry. Lets us derive
    #            NDIM deterministically:
    #              NDIM = ((ptr_table_word*8 - 4 - payload) / 8 - 4) / 2
    #   slot[4..4+2*NDIM-1]: (capacity, populated) pairs
    #   slot[4+2*NDIM..]:    pointer table (NDIM-flattened)
    nfield = _read_u32_slot(source, payload + 1 * SLOT_STRIDE)
    type_flag = _read_u32_slot(source, payload + 2 * SLOT_STRIDE)
    ptr_table_word = _read_u32_slot(source, payload + 3 * SLOT_STRIDE)

    # Derive NDIM from ptr_table_word — slot[6+2*NDIM-2]'s value field
    # sits at ptr_table_word*8 bytes; that anchors where dims stop.
    ptr_value_off = ptr_table_word * SLOT_STRIDE
    pointer_table_offset = ptr_value_off - SLOT_VALUE_OFFSET
    # ((pointer_table_offset - payload) - 4*SLOT_STRIDE) / SLOT_STRIDE
    # = number of dim slots = 2 * NDIM
    dim_bytes = pointer_table_offset - payload - 4 * SLOT_STRIDE
    # Is ptr_table_word usable at all? It names the first pointer's value field
    # directly, so when it lands past the fixed header it is the best evidence in
    # the block about where the table starts — better than any walk over the
    # slots in between.
    anchored = ptr_table_word > 0 and dim_bytes >= 0
    if anchored and dim_bytes % (2 * SLOT_STRIDE) == 0:
        ndim = dim_bytes // (2 * SLOT_STRIDE)
        if ndim > 4:
            # Defensive — well-formed SIF types have ndim ≤ 2.
            ndim = 0
    else:
        # The gap does not divide into (capacity, populated) pairs, so NDIM
        # cannot be derived from it. That does NOT make the anchor wrong: some
        # writers put an extra header slot between the dims and the table (a
        # TDRESREF block observed with (cap=10, pop=10, 8) where TDLOAD in the
        # same file has (cap=8, pop=8)). Deriving NDIM by walking instead is
        # fine; throwing the anchor away with it is not.
        ndim = 0

    if ndim == 0:
        # Fallback path: walk consecutive (cap, pop) equal-u32 pairs
        # until we hit the first pointer (which varies record-to-
        # record). cap == pop is the dim invariant even when
        # capacity > population (BNBCD: cap=200, pop=200, count=13).
        dim_slot = 4
        while True:
            cap = _read_u32_slot(source, payload + dim_slot * SLOT_STRIDE)
            pop = _read_u32_slot(source, payload + (dim_slot + 1) * SLOT_STRIDE)
            if cap == 0 or cap != pop:
                break
            dim_slot += 2
            if (dim_slot - 4) // 2 >= 4:
                break
        ndim = (dim_slot - 4) // 2
        if anchored:
            ndim = max(ndim, _anchored_grown_ndim(source, payload, dim_bytes))
        # Only when there was no anchor to keep. Where the walk stopped short of
        # the anchor, it stopped on a header slot, and reading the table from
        # there takes that slot's value as the first pointer — which is not one.
        # It fails the NFIELD validity check, truncates the table to nothing, and
        # the block reads as empty: present in the file, ten records deep, and
        # invisible. That is how a deck's result-case names went missing while
        # every other tool could see them.
        if not anchored:
            pointer_table_offset = payload + dim_slot * SLOT_STRIDE

    caps: list[int] = []
    dims: list[int] = []
    for d in range(ndim):
        caps.append(_read_u32_slot(source, payload + (4 + 2 * d) * SLOT_STRIDE))
        dims.append(_read_u32_slot(source, payload + (4 + 2 * d + 1) * SLOT_STRIDE))

    total_records = 1
    for d in dims:
        total_records *= d

    # A dim slot can hold a junk / uninitialised value (e.g. a GSETMEMB ``cap``
    # field of ~1e8 in some exports). Do NOT drop the block over that — the
    # pointer table is authoritative: ``_read_pointer_table`` clamps the read to
    # the file size and truncates at the first invalid pointer, so it finds the
    # real record count regardless of the dim. Only cap the *requested* slot
    # count so a 2-billion dim can't balloon the request before that clamp.
    read_cap = total_records + 1
    if read_cap <= 0 or read_cap > _MAX_RECORDS_PER_BLOCK:
        read_cap = _MAX_RECORDS_PER_BLOCK

    # Stream the pointer table (each slot is 8 bytes, the value half in
    # the +4 word), validating + truncating at the real cutoff as it
    # reads. For huge tables (RVFORCES at a 20 M-slot CAP) this stores
    # 8 B/entry int64 instead of 600 MiB of Python ints, and the
    # fine-step truncation means the garbage cap-slots past the real
    # count are never dereferenced.
    #
    # ``dims`` is a CAP for huge multi-SE RV* tables (eigen decks report
    # ~20 M but the real count is n_modes × N nodes/elements); the
    # truncation is what keeps the table from yielding millions of
    # phantom records read out of record-data bytes.
    #
    # The pointer table is 1-based: slot[0] is a zero sentinel and
    # records live at slots[1..N]. dims=(N,) therefore needs N+1 slots,
    # otherwise the last record (id N) falls off the end — multi-super-
    # element files would lose one node/element per SE.
    header = _BlockHeader(
        preamble_off,
        name,
        nfield,
        type_flag,
        ptr_table_word,
        ndim,
        tuple(dims),
        tuple(caps),
        pointer_table_offset,
        read_cap,
    )
    if _header_only:
        return header
    # On a range-streamed source the words this read fetches anyway (see _first_invalid)
    # are kept: an RV* table's records are grouped by case from them, and any other
    # table keeps its NFIELD words. Every other way of finding one case's records -- the
    # stored-case list, the case index -- or a table's record widths would sweep the
    # whole table again, and a table of a large deck is far bigger than the page cache.
    words: list | None = [] if _is_range_source(source) else None
    pointer_table = _read_pointer_table(source, pointer_table_offset, read_cap, words)
    return _finish_type_block(source, header, pointer_table, words)


@dataclass
class _BlockHeader:
    """A type block's header, decoded; its pointer table not read yet."""

    preamble_offset: int
    name: str
    nfield: int
    type_flag: int
    ptr_table_word: int
    ndim: int
    dims: tuple
    capacity: tuple
    pointer_table_offset: int
    read_cap: int


def _trim_zero_based_extra_slot(pointer_table: Any, dims: tuple) -> Any:
    """Drop the slot read past a 0-based 1-D table.

    A 1-D table is read one slot past its dimension (``read_cap``): a 1-based table keeps a zero
    sentinel in slot 0 and its last record in slot N, which would otherwise fall off. A 0-based
    table holds its first record in slot 0 and ends at slot N-1, so slot N is the word after it --
    and a stale word there can pass the NFIELD check and point at another type's record (seen on a
    GeniE results file: an RDRESREF record read as an extra RDRESCMB recipe).

    Slot 0 holding a pointer marks the table 0-based. A 0-based table whose first slot is empty
    cannot be told from a 1-based one and is read as before."""
    if len(dims) != 1 or pointer_table.size != int(dims[0]) + 1 or pointer_table.size < 2:
        return pointer_table
    if int(pointer_table[0]) == 0:
        return pointer_table  # 1-based: slot N is its last record
    return pointer_table[:-1]


def _finish_type_block(
    source: ByteSource,
    h: _BlockHeader,
    pointer_table: Any,
    words: "list | None",
    *,
    nfields: Any = None,
    firsts: Any = None,
) -> TypeBlock:
    """The :class:`TypeBlock` of ``h`` and its (cut) ``pointer_table``.

    The NFIELD and first data words read with the table (on a range source) come either as
    ``words``, the ``(nfields, firsts)`` pieces :func:`_first_invalid` collects, or as the
    two arrays ``nfields`` and ``firsts`` aligned with the table, cut or longer. NFIELD may
    be float32 (NaN where a slot has none) or uint16 (0 where it has none)."""
    pointer_table = _trim_stale_packed_tail(pointer_table, h.type_flag, list(h.dims))
    pointer_table = _trim_zero_based_extra_slot(pointer_table, h.dims)
    total_records = int(pointer_table.size)
    records_start = h.pointer_table_offset + total_records * SLOT_STRIDE

    block = TypeBlock(
        preamble_offset=h.preamble_offset,
        name=h.name,
        nfield=h.nfield,
        type_flag=h.type_flag,
        ptr_table_word=h.ptr_table_word,
        ndim=h.ndim,
        dims=h.dims,
        capacity=h.capacity,
        pointer_table_offset=h.pointer_table_offset,
        pointer_table=pointer_table,
        records_start=records_start,
    )
    if words is not None:
        import numpy as np

        if words:
            nfields = np.concatenate([w[0] for w in words])
            firsts = np.concatenate([w[1] for w in words])
        else:
            nfields = firsts = np.empty(0, dtype=np.float32)
    if nfields is not None and nfields.size >= total_records:
        if h.name.startswith("RV"):
            block._case_index = _CaseIndex.from_words(
                pointer_table, nfields[:total_records], firsts[:total_records], source.size()
            )
        elif h.name in _PREFETCH_TABLES:
            # Every record's NFIELD, for the whole-table reads that would gather them again (only
            # the tables read whole: a load table of millions of records is never read).
            block._nfields = _nfield_floats(nfields[:total_records])
    return block


def _nfield_floats(nfields: Any) -> Any:
    """NFIELD words as float32, NaN where a slot has none (uint16 keeps 0 there)."""
    import numpy as np

    if nfields.dtype == np.float32:
        return nfields
    out = nfields.astype(np.float32)
    out[nfields == 0] = np.nan
    return out


def _read_candidate_slots(source: ByteSource, offset: int, max_slots: int) -> Any:
    """A block's pointer-table VALUES, read in ``_PTR_READ_SLOTS`` chunks up to the first
    non-zero slot that points outside the file (or ``max_slots``).

    Such a slot cannot be a record, so the real cutoff (:func:`_first_invalid`) lies at or
    before it; what lies past it is never read. Reading values is sequential and cheap --
    it is checking each record's NFIELD word that touches the record pages."""
    import numpy as np

    file_end = source.size()
    avail = max(0, (file_end - offset) // SLOT_STRIDE)
    max_slots = min(max_slots, avail)
    pieces: list[Any] = []
    pos = 0
    while pos < max_slots:
        n = min(_PTR_READ_SLOTS, max_slots - pos)
        u32 = source.frombuffer(np.uint32, n * 2, offset + pos * SLOT_STRIDE)
        ptrs = u32[1::2].astype(np.int64)
        outside = (ptrs != 0) & ((ptrs < 1) | (ptrs > file_end // 4))
        if outside.any():
            pieces.append(ptrs[: int(np.argmax(outside)) + 1])
            break
        pieces.append(ptrs)
        pos += n
    if not pieces:
        return np.empty(0, dtype=np.int64)
    return pieces[0] if len(pieces) == 1 else np.concatenate(pieces)


def _read_pointer_tables(
    source: ByteSource, headers: "list[_BlockHeader]", prefetch_case: Any = None
) -> "list[TypeBlock]":
    """Every block's pointer table, cut where :func:`_read_pointer_table` cuts it -- at the
    first non-zero slot whose NFIELD word is not one -- with every record's NFIELD and first
    data word kept (see :func:`_finish_type_block`), but the record pages visited ONCE, in
    file order, for all the tables together.

    A deck writes its result records case by case, every type side by side, so each table's
    records span the whole file -- and a table is not even monotone in it (a load table
    jumps back to the file's start a hundred times). Read one table after another, a step at
    a time, the checks swept the file again for every table and every jump back: 3.7 times
    over for a large deck's main superelement, through a page cache a tenth of its size.

    Here each table's values are read first, up to the first slot that points outside the
    file (the cutoff is at or before it, :func:`_read_candidate_slots`). Every monotone run
    of every table is then walked together, always advancing the run whose next records lie
    earliest in the file; the NFIELD and first words of a step are read in one gather. The
    cutoff of each table is the first slot found invalid, in slot order -- the same as a
    linear scan's, since validity is a property of the slot alone. Past it, only the few
    in-file slots before the first outside one are read, never the rest of a capped table.

    Memory is the pointer tables plus, for the tables that keep them, a first word
    (float32) and an NFIELD (uint16) per slot: a run is held as its slot range, and the
    words of every other table are checked and dropped step by step. Each block is built,
    and its working arrays freed, before the next.
    """
    import heapq

    import numpy as np

    file_end = source.size()
    last_word = file_end // 4
    tables = [_read_candidate_slots(source, h.pointer_table_offset, h.read_cap) for h in headers]
    # The words a table keeps (see _finish_type_block): an RV* table's case index, a
    # whole-read table's NFIELD. The others need only their cutoff.
    keeps = [h.name.startswith("RV") or h.name in _PREFETCH_TABLES for h in headers]
    nfields = [np.zeros(t.size, dtype=np.uint16) if k else None for t, k in zip(tables, keeps)]
    firsts = [np.full(t.size, np.nan, dtype=np.float32) if k else None for t, k in zip(tables, keeps)]
    # The first invalid slot found so far, per table: a slot pointing outside the file can
    # only be the last one read (_read_candidate_slots stops there).
    cuts = [int(t.size) - 1 if t.size and not (0 <= int(t[-1]) <= last_word) else int(t.size) for t in tables]
    # Monotone runs of the in-file slots of every table, as slot ranges [lo, hi).
    runs: list = []
    for ti, t in enumerate(tables):
        runs += [(ti, lo, hi) for lo, hi in _monotone_runs(t, last_word)]
    heap: list = []
    for ri, (ti, lo, hi) in enumerate(runs):
        nxt = _next_step(tables[ti], lo, hi, last_word)
        if nxt is not None:
            heap.append((nxt[0], ri, nxt[1]))
    heapq.heapify(heap)
    # The record words of the static result tables (RDPOINTS above all: one record per
    # element, spread over the whole result area), read in the same pass while their pages
    # are in the cache: read later, whole, they were every page of the file again.
    prefetch = [h.name in _PREFETCH_TABLES for h in headers]
    records: list[list] = [[] for _ in headers]
    # And one case's records of every RV* table (``prefetch_case``), for the same reason.
    case_of = [None if prefetch_case is None or not h.name.startswith("RV") else prefetch_case for h in headers]
    case_records: list[list] = [[] for _ in headers]
    case_word: list = [None if c in (None, "first") else int(c) for c in case_of]

    def gather_records_of(ptrs, nf, like):
        # ``like``: the slots to read whose NFIELD is plausible (``real`` below, narrowed).
        n_data = np.where(like, nf, 1).astype(np.int64) - 1
        ok = like & (n_data > 0) & (ptrs * 4 + n_data * 4 <= file_end)
        if not ok.any():
            return None
        nd = n_data[ok].astype(np.intp)
        offsets = np.cumsum(nd) - nd
        within = np.arange(int(nd.sum()), dtype=np.int64) - np.repeat(offsets, nd)
        return ok, nd, source.gather_f32(np.repeat(ptrs[ok], nd) + within)

    while heap:
        _, ri, k = heapq.heappop(heap)
        ti, _, hi = runs[ri]
        end = min(k + _PTR_FINE_SLOTS, hi)
        seg = tables[ti][k:end]
        in_file = (seg >= 1) & (seg <= last_word)
        sel = np.flatnonzero(in_file) + k
        if k < cuts[ti]:
            ptrs = seg[in_file]
            has_first = ptrs * 4 + 4 <= file_end
            first_idx = np.where(has_first, ptrs, 0)
            both = source.gather_f32(np.concatenate((ptrs - 1, first_idx)))
            nf, fw = both[: sel.size], np.where(has_first, both[sel.size :], np.nan).astype(np.float32)
            with np.errstate(invalid="ignore"):
                real = (nf == nf.astype(np.int32).astype(np.float32)) & (nf >= 1.0) & (nf <= 1024.0)
            if not real.all():
                cuts[ti] = min(cuts[ti], int(sel[int(np.argmax(~real))]))
            if keeps[ti]:
                nfields[ti][sel] = np.where(real, nf, 0).astype(np.uint16)
                firsts[ti][sel] = fw
            if prefetch[ti]:
                got = gather_records_of(ptrs, nf, real)
                if got is not None:
                    records[ti].append((sel[got[0]], got[1], got[2]))
            if case_of[ti] is not None:
                # (One reduction first: most steps hold no word below the case kept so far. A
                # record at the file's end has no first word, NaN, which would make it NaN.)
                if case_of[ti] == "first" and (
                    case_word[ti] is None
                    or float(np.min(fw, where=real & np.isfinite(fw), initial=np.inf)) < case_word[ti]
                ):
                    # Only words of records (a plausible NFIELD): the in-file slots read past a
                    # table's cutoff are not records, and their "first word" is anything.
                    with np.errstate(invalid="ignore"):
                        first_real = real & np.isfinite(fw) & (fw >= 1.0) & (fw == np.floor(fw))
                    finite = fw[first_real]
                    low = int(finite.min()) if finite.size else None
                    if low is not None and (case_word[ti] is None or low < case_word[ti]):
                        case_word[ti] = low
                        case_records[ti] = []
                in_case = real & (fw == case_word[ti]) if case_word[ti] is not None else None
                if in_case is not None and in_case.any():
                    got = gather_records_of(ptrs, nf, in_case)
                    if got is not None:
                        case_records[ti].append((sel[got[0]], got[1], got[2]))
        nxt = _next_step(tables[ti], end, hi, last_word) if end < cuts[ti] else None
        if nxt is not None:
            heapq.heappush(heap, (nxt[0], ri, nxt[1]))
    del heap, runs

    blocks = []
    for i, h in enumerate(headers):
        t, cut = tables[i], cuts[i]
        tables[i] = None
        nf, fw = nfields[i], firsts[i]
        nfields[i] = firsts[i] = None
        if nf is not None:
            nf, fw = nf[:cut], fw[:cut]
        block = _finish_type_block(source, h, t[:cut], None, nfields=nf, firsts=fw)
        del t, nf, fw
        if records[i]:
            block._record_cache = _record_cache(records[i], cut)
        records[i] = None
        if case_records[i] and case_word[i] is not None:
            block._case_cache = (int(case_word[i]), *_record_cache(case_records[i], cut))
        case_records[i] = None
        blocks.append(block)
    return blocks


def _monotone_runs(table: Any, last_word: int) -> "list[tuple[int, int]]":
    """The slot ranges ``[lo, hi)`` over which ``table``'s in-file pointers never decrease:
    each starts at an in-file slot and ends where the next one starts (or at the table's
    end). Found a ``_PTR_READ_SLOTS`` piece at a time, so no slot-sized array is made."""
    import numpy as np

    starts: list[int] = []
    prev = None
    for base in range(0, int(table.size), _PTR_READ_SLOTS):
        seg = table[base : base + _PTR_READ_SLOTS]
        pos = np.flatnonzero((seg >= 1) & (seg <= last_word))
        if pos.size == 0:
            continue
        vals = seg[pos]
        drops = np.flatnonzero(np.diff(vals) < 0) + 1
        if prev is None or int(vals[0]) < prev:
            starts.append(base + int(pos[0]))
        starts += (base + pos[drops]).tolist()
        prev = int(vals[-1])
    ends = starts[1:] + [int(table.size)]
    return list(zip(starts, ends))


def _next_step(table: Any, lo: int, hi: int, last_word: int) -> "tuple[int, int] | None":
    """``(pointer, slot)`` of the first in-file slot of ``table[lo:hi]``, or None. Its
    pointer is the smallest of the rest of a monotone run: the run's place in the walk."""
    import numpy as np

    window = _PTR_FINE_SLOTS  # widened while it finds nothing (a sparse stretch)
    while lo < hi:
        seg = table[lo : min(lo + window, hi)]
        pos = np.flatnonzero((seg >= 1) & (seg <= last_word))
        if pos.size:
            return int(seg[pos[0]]), lo + int(pos[0])
        lo += seg.size
        window = min(window * 4, _PTR_READ_SLOTS)
    return None


#: Static tables whose records :func:`_read_pointer_tables` reads with their pointer
#: tables on a range source: the result-point and result-reference tables every case read
#: needs whole, spread over the result area between the cases' records.
_PREFETCH_TABLES = frozenset({"RDPOINTS", "RDRESREF", "RDSTRESS", "RDIELCOR", "RDFORCES", "RDNODREA"})


def _record_cache(recs: list, cut: int):
    """``(slots, n_data, words)`` of the records gathered with a pointer table, in slot
    order and below its cutoff: what a whole-table read of the block yields, in order.

    Each piece of ``recs`` holds the records of one step of a monotone run, a slot range
    no other piece overlaps, in slot order: ordering the pieces orders the records."""
    import numpy as np

    recs = sorted(recs, key=lambda r: int(r[0][0]))
    slots = np.concatenate([r[0] for r in recs])
    nd = np.concatenate([r[1] for r in recs]).astype(np.int64)
    words = np.concatenate([r[2] for r in recs]).astype(np.float32, copy=False)
    del recs
    keep = int(np.searchsorted(slots, cut))
    if keep < slots.size:
        n_words = int(nd[:keep].sum())
        slots, nd, words = slots[:keep].copy(), nd[:keep].copy(), words[:n_words].copy()
    return slots, nd, words


def _cached_case(block: Any, index: Any, word: int):
    """``(n_data, words)`` of case ``word``'s records of ``block`` when the pointer-table
    read kept them (``SinFile.prefetch_case``) -- all of them, in the index's order --
    else None."""
    cache = getattr(block, "_case_cache", None)
    if cache is None or cache[0] != int(word) or not isinstance(index, _CaseIndex):
        return None
    _, slots, n_data, words = cache
    start, end = index.spans.get(int(word), (0, 0))
    if slots.size != end - start:
        return None
    return n_data, words


def _stashed_nfields(block: Any, ptrs: Any, keep: Any) -> Any:
    """``block``'s NFIELD words for ``ptrs = block.pointer_table[keep]``, as the pointer-table
    read collected them on a range source (see _decode_type_block), else None."""
    nfields = getattr(block, "_nfields", None)
    if nfields is None or nfields.size != block.pointer_table.size or keep.shape != nfields.shape:
        return None
    return nfields[keep]


def _is_range_source(source: Any) -> bool:
    """A source whose every page read is a fetch (the page-cached range source), where
    reading a table twice costs its bytes twice; not an mmap, which the OS pages in."""
    return sin_native.buffer(source) is None and hasattr(source, "page_bits") and hasattr(source, "bytes_fetched")


def _prefilter_pointers(source: ByteSource, pointers: Any, file_end: int, where_first_word, where_second_word):
    """Narrow a pointer table to the records :meth:`SinFile.iter_records`' filters keep.

    The same tests its per-record loop makes, as a few vectorised gathers. A
    filtered read -- one result case of an RV* table -- otherwise pays a Python
    iteration and a couple of scalar reads for every record of EVERY case, and
    superposing a deck's load combinations makes one such read per term per
    combination, each walking the whole multi-case table again.

    Order is kept, and a record whose words this cannot test (its NFIELD or first
    data word lies outside the file) is left in for the loop to skip, so the loop
    yields exactly what it yielded unfiltered.
    """
    import numpy as np

    ptrs = np.asarray(pointers, dtype=np.int64)
    testable = (ptrs >= 1) & (ptrs * 4 + 4 <= file_end)
    idx = ptrs[testable]
    if idx.size == 0:
        return ptrs
    keep_testable = np.ones(idx.shape, dtype=bool)
    if where_first_word is not None:
        keep_testable &= source.gather_f32(idx).astype(np.int64) == int(where_first_word)
    if where_second_word is not None:
        n_data = source.gather_f32(idx - 1).astype(np.int64) - 1
        has_second = (n_data >= 2) & (idx * 4 + 8 <= file_end)
        second = np.zeros(idx.shape, dtype=np.int64)
        second[has_second] = source.gather_f32(idx[has_second] + 1).astype(np.int64)
        wanted = np.fromiter((int(x) for x in where_second_word), dtype=np.int64)
        keep_testable &= has_second & np.isin(second, wanted)
    keep = np.ones(ptrs.shape, dtype=bool)
    keep[testable] = keep_testable
    return ptrs[keep]


def _case_keys(firsts: Any) -> Any:
    """First data words as integer case keys (truncated, as ``astype`` does): int32 when
    every word fits, else int64."""
    import numpy as np

    if firsts.size == 0:
        return firsts.astype(np.int64)
    with np.errstate(invalid="ignore"):
        fits = bool(np.isfinite(firsts).all()) and -(2.0**31) <= float(firsts.min()) and float(firsts.max()) < 2.0**31
    return firsts.astype(np.int32 if fits else np.int64)


@dataclass
class _CaseIndex:
    """A block's records grouped by first data word, built in one pass over the block.

    ``pointers[starts[w]:ends[w]]`` are the pointers, in table order, of the records whose
    first data word lies in the file and equals ``w``. ``nfield`` is the NFIELD every record
    shares, or None when the table is ragged.
    """

    pointers: Any
    spans: dict[int, tuple[int, int]]
    nfield: float | None
    #: The smallest in-file pointer of the block, None when it has none.
    min_pointer: int | None
    #: Each indexed record's NFIELD, aligned with ``pointers`` (uint16), when the index was
    #: built from words already read (:meth:`from_words`): a case read then needs none again.
    nfields: Any = None

    @classmethod
    def build(cls, source: ByteSource, pointer_table: Any) -> "_CaseIndex":
        import numpy as np

        file_end = source.size()
        ptrs = np.asarray(pointer_table, dtype=np.int64)
        nz = ptrs[(ptrs >= 1) & (ptrs <= file_end // 4)]
        if nz.size == 0:
            return cls(nz, {}, None, None)
        testable = nz[nz * 4 + 4 <= file_end]
        # The NFIELD and first data words in ONE gather: they are adjacent, so every
        # page is fetched once, not once for each (on a range source, twice the table).
        both = source.gather_f32(np.concatenate((nz - 1, testable)))
        nfields, first = both[: nz.size], both[nz.size :].astype(np.int64)
        del both
        nfield = float(nfields[0]) if np.all(nfields == nfields[0]) else None
        widths = nfields[nz * 4 + 4 <= file_end].astype(np.uint16)
        del nfields
        return cls._grouped(testable, first, nfield, int(nz.min()), widths)

    @classmethod
    def from_words(cls, pointer_table: Any, nfields: Any, firsts: Any, file_end: int) -> "_CaseIndex":
        """The index from the NFIELD and first data words the pointer-table read
        collected (see :func:`_first_invalid`), aligned with ``pointer_table`` -- no read.
        ``nfields``: float32 (NaN where a slot has none) or uint16 (0 where it has none)."""
        import numpy as np

        ptrs = np.asarray(pointer_table, dtype=np.int64)
        in_file = (ptrs >= 1) & (ptrs <= file_end // 4)
        if not in_file.any():
            return cls(np.empty(0, dtype=np.int64), {}, None, None)
        min_pointer = int(np.min(ptrs, where=in_file, initial=np.iinfo(np.int64).max))
        nf = np.asarray(nfields)
        nf0 = nf[int(np.argmax(in_file))]
        nfield = float(nf0) if bool(((nf == nf0) | ~in_file).all()) else None
        has_first = in_file & (ptrs <= (file_end - 4) // 4)
        del in_file
        firsts = np.asarray(firsts, dtype=np.float32)
        if has_first.all():  # the usual table: no copies to select its slots
            first, widths, testable = _case_keys(firsts), nf.astype(np.uint16), ptrs
        else:
            first, widths, testable = _case_keys(firsts[has_first]), nf[has_first].astype(np.uint16), ptrs[has_first]
        del has_first
        return cls._grouped(testable, first, nfield, min_pointer, widths)

    @classmethod
    def _grouped(
        cls, testable: Any, first: Any, nfield: float | None, min_pointer: int, widths: Any = None
    ) -> "_CaseIndex":
        import numpy as np

        if testable.size and int(testable.max()) <= np.iinfo(np.int32).max:
            testable = testable.astype(np.int32)  # half the memory; widened again per case
        # A table written case by case is in case order already: then no sort, no copies.
        order = None if bool((first[1:] >= first[:-1]).all()) else np.argsort(first, kind="stable")
        keys_sorted = first if order is None else first[order]
        bounds = np.flatnonzero(keys_sorted[1:] != keys_sorted[:-1]) + 1
        starts = np.concatenate(([0], bounds)) if keys_sorted.size else bounds
        ends = np.concatenate((bounds, [keys_sorted.size])) if keys_sorted.size else bounds
        spans = {int(keys_sorted[s]): (int(s), int(e)) for s, e in zip(starts, ends)}
        del keys_sorted, first
        if order is None:
            return cls(testable, spans, nfield, min_pointer, widths)
        pointers = testable[order]
        return cls(pointers, spans, nfield, min_pointer, None if widths is None else widths[order])

    def case_nfields(self, word: int) -> Any:
        """The NFIELD of each of :meth:`case`'s records, or None when the index keeps none."""
        if self.nfields is None:
            return None
        start, end = self.spans.get(int(word), (0, 0))
        return self.nfields[start:end].astype("float32")

    def first_words(self) -> Any:
        """Every indexed record's first data word (as :meth:`SinFile.gather_first_words`
        gives them, grouped by value rather than in table order)."""
        import numpy as np

        keys = np.fromiter(self.spans.keys(), dtype=np.int64, count=len(self.spans))
        counts = np.fromiter((e - s for s, e in self.spans.values()), dtype=np.intp, count=len(self.spans))
        return np.repeat(keys, counts).astype(np.float32)

    def case(self, word: int) -> Any:
        import numpy as np

        start, end = self.spans.get(int(word), (0, 0))
        return self.pointers[start:end].astype(np.int64)


class _NativeCaseIndex:
    """:class:`_CaseIndex` held by adacpp (``CaseIndex``), which also does the per-case gather."""

    def __init__(self, index: Any) -> None:
        self._index = index
        self.nfield: float | None = index.nfield
        self.min_pointer: int | None = index.min_pointer

    def case(self, word: int) -> Any:
        return self._index.pointers(int(word))

    def gather(self, buf: Any, word: int) -> Any:
        return self._index.gather(buf, int(word))


def _gather_case(source: ByteSource, index: "_CaseIndex | _NativeCaseIndex", word: int):
    """:meth:`SinFile.gather_records` with ``where_first_word=word``, from ``index``."""
    import numpy as np

    if isinstance(index, _NativeCaseIndex):
        buf = sin_native.buffer(source)
        if buf is not None:
            return index.gather(buf, word)
    file_end = source.size()
    empty = np.empty((0, 0), dtype=np.float64)
    if index.min_pointer is None:
        return empty
    sel = index.case(word)
    if index.nfield is None:
        if sel.size == 0:
            return None
        nfields = index.case_nfields(word) if isinstance(index, _CaseIndex) else None
        if nfields is None:
            nfields = source.gather_f32(sel - 1)
        if not np.all(nfields == nfields[0]):
            return None
        nfield = int(nfields[0])
    else:
        nfield = int(index.nfield)
    n_data = nfield - 1
    if n_data <= 0:
        return empty
    in_file = sel * 4 + n_data * 4 <= file_end
    # The full table's test: no record of the block holds its data words in the file.
    any_in_file = index.min_pointer * 4 + n_data * 4 <= file_end if index.nfield is not None else in_file.any()
    if not any_in_file:
        return empty
    sel = sel[in_file]
    if sel.size == 0:
        return np.empty((0, nfield), dtype=np.float64)
    word_idx = (sel[:, None] + np.arange(n_data, dtype=np.int64)[None, :]).ravel()
    out = np.empty((sel.size, nfield), dtype=np.float64)
    out[:, 0] = float(nfield)
    out[:, 1:] = source.gather_f32(word_idx).reshape(sel.size, n_data)
    return out


def _case_index(sin: Any, block: "TypeBlock") -> "_CaseIndex | _NativeCaseIndex | None":
    """``block``'s :class:`_CaseIndex` when ``sin`` keeps one (``index_cases``), else None."""
    if not getattr(sin, "index_cases", False):
        return None
    index = getattr(block, "_case_index", None)
    if index is None:
        buf = sin_native.buffer(sin.source)
        if buf is not None:
            index = _NativeCaseIndex(sin_native.kernels().CaseIndex(buf, sin_native.int64s(block.pointer_table)))
        else:
            index = _CaseIndex.build(sin.source, block.pointer_table)
        block._case_index = index
    return index


@dataclass
class SinFile:
    """Top-level handle for an opened ``.sin`` file.

    Byte access goes through a :class:`ByteSource` so one decoder serves
    both backends: :class:`MmapSource` (the :func:`open_sin` default — an
    ``mmap`` the OS pages in on demand, so a 5 GB SIN doesn't pin 5 GB of
    RSS) and the range-streamed
    :class:`~ada.fem.formats.sesam.results.byte_source.PagedByteSource`
    (no whole file on disk / past the browser's 2 GiB buffer cap). Use
    :meth:`types` to list every data type present and :meth:`iter_records`
    to walk a type's records as flat float32 tuples.

    Multi-super-element files: A Sesam SIN can carry data for multiple
    "first level super-elements" — each is an independent mesh + result
    set (e.g. tens of separate load cases in a large eigen deck). They
    appear as ``RESULTS`` records in the header. ``super_element_refs``
    lists every one; ``super_elements[iref]`` lazily decodes one on
    first access (each can hold a 20 M-entry pointer table — decoding
    every SE upfront would blow past a 4 GiB cgroup limit).
    ``type_blocks`` aliases the active super-element's blocks; defaults
    to the entry that carries a mesh and results (see
    :meth:`_pick_default_super_element`), override via
    :meth:`use_super_element` or :meth:`select_super_element`.

    Superelement assemblies: :meth:`hierarchy` lists every superelement with
    its type, instance, level and Xtract label (``SEL10.IND1``), and
    :meth:`select_super_element` (or ``open_sin(..., super_element=...)``)
    reads a chosen one.
    """

    source: ByteSource = field(repr=False)
    path: Path | None = None
    _fh: IO[bytes] | None = field(default=None, repr=False)
    header_blocks: list[tuple[int, str]] = field(default_factory=list)
    # Cheap directory: every RESULTS record's (IREF, PTAB byte offset).
    # Walking this is O(num_super_elements) and touches only header
    # pages — safe even on multi-GB files.
    super_element_refs: list[tuple[int, int]] = field(default_factory=list)
    # Lazily-populated dict of {iref: {type_name: TypeBlock}}. Filled
    # on first access via :meth:`get_super_element`.
    super_elements: dict[int, dict[str, TypeBlock]] = field(default_factory=dict)
    # Aliased view of the currently-active super-element's TypeBlocks;
    # populated by :meth:`use_super_element` (called automatically in
    # ``__post_init__`` for the first super-element).
    type_blocks: dict[str, TypeBlock] = field(default_factory=dict)
    _active_iref: int | None = field(default=None, repr=False)
    # {iref: {block name: preamble offset}} — names only, no pointer tables.
    _directories: dict[int, dict[str, int]] = field(default_factory=dict, repr=False)
    # {(iref, block name): populated record count} for blocks counted
    # without decoding their entry.
    _counts: dict[tuple[int, str], int] = field(default_factory=dict, repr=False)
    _hierarchy: tuple[SuperElementInfo, ...] | None = field(default=None, repr=False)
    _selected: SuperElementInfo | None = field(default=None, repr=False)
    # False: leave the default entry undecoded (a caller about to select
    # another one, see open_sin(super_element=...), would pay for it twice).
    _decode_default: bool = field(default=True, repr=False)
    #: Group each RV block's records by result case on its first case-filtered read, so a
    #: reader that visits every case reads the case words once instead of once per case.
    #: Costs one pointer per record per block read that way.
    index_cases: bool = field(default=False, repr=False)
    #: On a range source, the result case whose RV* records the pointer-table read keeps
    #: as it passes them (``"first"``: each table's lowest case): a reader that is about to
    #: read that case (the browser's bake of the first case, or of one case on request)
    #: then finds it read already, instead of fetching its pages a second time.
    prefetch_case: Any = field(default=None, repr=False)
    #: Type-blocks that could not be decoded and so are left out of every read, in the order
    #: they were met. Each is also logged at WARNING and recorded as an omission in the
    #: conversion report being collected (``ada.fem.formats.conversion_report``).
    omitted_blocks: list[OmittedBlock] = field(default_factory=list, repr=False)

    def _omit_block(self, offset: int, exc: BaseException, iref: int | None = None) -> None:
        if any(o.offset == offset for o in self.omitted_blocks):
            return  # the header walk and the full decode met the same block
        try:
            name = bytes(self.source.read(offset + 4, NAME_LEN)).decode("ascii", "replace").strip()
        except Exception:  # noqa: BLE001 - the name is for the report only
            name = "?"
        reason = f"{type(exc).__name__}: {exc}"
        self.omitted_blocks.append(OmittedBlock(name=name or "?", offset=offset, iref=iref, reason=reason))
        from ada.fem.formats import conversion_report

        where = f"type block at byte {offset}" + (f" (super-element IREF {iref})" if iref is not None else "")
        conversion_report.current().omitted(
            "sin reader", name or "?", where, f"could not be decoded ({reason}); its records are not read"
        )

    def close(self) -> None:
        """Release the byte source + file handle.

        Idempotent — safe to call multiple times. After ``close()`` the
        :class:`SinFile` is unusable; reads will raise.
        """
        if self.source is not None:
            try:
                self.source.close()
            except (ValueError, BufferError):
                pass
        if self._fh is not None:
            try:
                self._fh.close()
            except Exception:
                pass
            self._fh = None

    def __enter__(self) -> "SinFile":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def __post_init__(self) -> None:
        self._discover_blocks()

    def _discover_blocks(self) -> None:
        """Use the file's own directory structure (NORSAM → RESULTS →
        PTAB) to find every type-block per super-element.

        Per Sesam Interface File spec Appendix B (DNV GL, 2014):

        * The header area starts at byte 0 with NORSAM, ALLOCATE,
          (optionally FILENAME / IEXT), one RESULTS record **per
          super-element that carries result data**, and IEND.
        * Each RESULTS.IPFILE (a Fortran 1-indexed 64-bit-word
          address) points to that super-element's PTAB section.
        * Each PTAB is itself a type-block whose pointer table holds
          ``(ptr - 1) * 8 = preamble byte offset`` for every data
          type-block in the super-element (NORSAM, GNODE, GCOORD,
          GELMNT1, …, RVNODDIS, RVSTRESS, …).

        This replaces the earlier "scan the whole file for 0x803
        preambles" approach, which was both O(file_size) — fatal on
        multi-GB files — and prone to false positives (record float
        data occasionally contains the byte pattern ``03 08 00 00``
        followed by 8 printable ASCII bytes, which shadowed real
        type-blocks). The PTAB-driven walk is O(num_super_elements ×
        num_types) and visits only meaningful pages.
        """
        self.source.advise_random()

        # Step 1 — walk the header area to collect NORSAM / ALLOCATE /
        # RESULTS / IEND. Header records are packed contiguously starting
        # at byte 0; each starts with the 0x803 preamble.
        self.super_element_refs = self._walk_header_area()
        if not self.super_element_refs:
            # Defensive: SIN with no RESULTS records carries no super-
            # element data. The file is structurally invalid for our
            # purposes; leave type_blocks empty rather than guessing.
            return

        # Step 2 — pick the entry that carries a mesh and results as the
        # default, and decode only that one (see
        # _pick_default_super_element). Reading the block NAMES each PTAB
        # lists is cheap (one 8-byte name per block) and avoids
        # materialising the heavy pointer tables for the wrong default.
        default_iref = self._pick_default_super_element() if self._decode_default else None
        if default_iref is not None:
            if _is_range_source(self.source) and len(self.super_element_refs) > 1:
                # Every entry at once on a range source: an assembly's superelements store
                # their records side by side, so decoding them one by one swept the same
                # pages again for each (see decode_super_elements).
                self.decode_super_elements([ir for ir, b in self.super_element_refs if self._is_ptab(b)])
            self.use_super_element(default_iref)

    def decode_super_elements(self, irefs) -> None:
        """Decode these super-elements (those not decoded yet), together.

        On a range source their pointer tables are read in one file-ordered pass
        (:func:`_read_pointer_tables`) instead of one pass per entry; elsewhere this is
        :meth:`use_super_element`'s decode, entry by entry."""
        todo = [ir for ir in dict.fromkeys(int(i) for i in irefs) if ir not in self.super_elements]
        if not todo:
            return
        if not _is_range_source(self.source):
            for ir in todo:
                self.super_elements[ir] = self._decode_super_element(ir)
            return
        groups = [(ir, self._super_element_headers(ir)) for ir in todo]
        flat = [h for _, hs in groups for h in hs]
        try:
            blocks = _read_pointer_tables(self.source, flat, self.prefetch_case)
        except Exception:
            for ir in todo:
                self.super_elements[ir] = self._decode_super_element(ir)
            return
        k = 0
        for ir, hs in groups:
            out: dict[str, TypeBlock] = {}
            for block in blocks[k : k + len(hs)]:
                out[block.name] = block
            k += len(hs)
            self.super_elements[ir] = out

    def _super_element_headers(self, iref: int) -> "list[_BlockHeader]":
        """The headers of one super-element's type blocks, its pointer tables not read."""
        ptab_byte = next((b for ir, b in self.super_element_refs if ir == iref), None)
        if ptab_byte is None:
            raise KeyError(f"super-element IREF={iref} not in this SIN")
        src = self.source
        file_end = src.size()
        headers: list[_BlockHeader] = []
        for preamble_off in self._walk_ptab(ptab_byte):
            if preamble_off <= 0 or preamble_off + 12 > file_end:
                continue
            if src.u32(preamble_off) != PREAMBLE:
                continue
            if not _is_block_name(src.read(preamble_off + 4, NAME_LEN)):
                continue
            try:
                headers.append(_decode_type_block(src, preamble_off, None, _header_only=True))
            except Exception as exc:  # noqa: BLE001 - a corrupt block is left out, and recorded
                self._omit_block(preamble_off, exc, iref)
                continue
        return headers

    def _pick_default_super_element(self) -> int | None:
        """Return the IREF of the entry most likely to be the "main"
        superelement: the one with elements (populated GELMNT1 records), then
        result tables (RV* blocks listed), then the most type-blocks listed.
        A tie keeps the first entry. Caller can override via
        :meth:`use_super_element` / :meth:`select_super_element`.

        Not by the PTAB's allocated slot count (slot[4]): that is space
        reserved, not blocks written. A superelement assembly SIN whose
        top-level entry holds only the hierarchy records can allocate as many
        slots as the entry with the mesh, and with the first of a tie winning
        it opened the hierarchy and found no mesh. Nor by block names alone:
        a summary-only entry (as the first entry of a multi-superelement eigen
        deck) can list GELMNT1 and RV* blocks as empty stubs. Counting
        GELMNT1's populated records decodes one pointer table per entry —
        milliseconds even on a multi-GB file.
        """
        best_iref = None
        best_score: tuple[bool, bool, int] | None = None
        for iref, ptab_byte in self.super_element_refs:
            if not self._is_ptab(ptab_byte):
                continue
            names = self._block_directory(iref)
            score = (
                self._entry_count(iref, "GELMNT1") > 0,
                any(n.startswith(_RESULT_BLOCK_PREFIX) for n in names),
                len(names),
            )
            if best_score is None or score > best_score:
                best_score = score
                best_iref = iref
        return best_iref

    def _is_ptab(self, ptab_byte: int) -> bool:
        src = self.source
        if ptab_byte + 12 + 5 * SLOT_STRIDE + 4 > src.size():
            return False
        if src.u32(ptab_byte) != PREAMBLE:
            return False
        return src.read(ptab_byte + 4, NAME_LEN).decode("ascii", errors="replace").rstrip() == "PTAB"

    def _block_directory(self, iref: int) -> dict[str, int]:
        """``{block name: preamble offset}`` for every type-block one entry's
        PTAB lists. Reads only each block's preamble and name — no header
        slots, no pointer table. Later duplicates win, as in
        :meth:`_decode_super_element`."""
        cached = self._directories.get(iref)
        if cached is not None:
            return cached
        ptab_byte = next((b for ir, b in self.super_element_refs if ir == iref), None)
        out: dict[str, int] = {}
        if ptab_byte is not None:
            src = self.source
            file_end = src.size()
            for off in self._walk_ptab(ptab_byte):
                if off <= 0 or off + 12 > file_end or src.u32(off) != PREAMBLE:
                    continue
                raw = src.read(off + 4, NAME_LEN)
                if _is_block_name(raw):
                    out[raw.decode("ascii").rstrip()] = off
        self._directories[iref] = out
        return out

    def use_super_element(self, iref: int) -> None:
        """Set ``iref`` as the active super-element. Decodes its PTAB
        + type-block headers if not already cached. Updates
        :attr:`type_blocks` to point at this super-element's blocks.
        """
        if iref not in self.super_elements:
            self.super_elements[iref] = self._decode_super_element(iref)
        self._active_iref = iref
        self.type_blocks = self.super_elements[iref]
        if self._selected is not None and self._selected.iref != iref:
            self._selected = None

    # ── superelement hierarchy ───────────────────────────────────────
    def hierarchy(self) -> tuple[SuperElementInfo, ...]:
        """Every superelement of this SIN, one :class:`SuperElementInfo` each.

        With a hierarchy (HIERARCH records, on an assembly's top-level entry)
        there is one row per HIERARCH record, in the file's order — the top
        first — each mapped to the RESULTS entry whose IDENT names its type.
        Without one there is one row per RESULTS entry.

        Cheap: only the HIERARCH, HSUPTRAN, IDENT, GELMNT1 and GNODE blocks are
        decoded, and an entry that is already decoded is not decoded again.
        The active entry does not change. Cached on the instance.
        """
        if self._hierarchy is None:
            self._hierarchy = self._read_hierarchy()
        return self._hierarchy

    def is_assembly(self) -> bool:
        """Whether this SIN holds more than one superelement to choose from:
        more than one entry with elements, or a hierarchy whose top has
        children."""
        rows = self.hierarchy()
        meshed = {r.iref for r in rows if r.iref is not None and r.has_mesh}
        return len(meshed) > 1 or any(r.ihref is not None and r.is_top and r.children for r in rows)

    @property
    def selected(self) -> SuperElementInfo | None:
        """The superelement being read, on an assembly; None otherwise."""
        if self._active_iref is None or not self.is_assembly():
            return None
        if self._selected is not None:
            return self._selected
        return next(
            (r for r in self.hierarchy() if r.iref == self._active_iref and r.has_mesh),
            next((r for r in self.hierarchy() if r.iref == self._active_iref), None),
        )

    def resolve_super_element(self, spec: SuperElementSpec) -> SuperElementInfo:
        """The superelement ``spec`` names, or :class:`SuperElementError`.

        ``spec`` is a type number (``10``), a ``(type, instance)`` pair
        (``(10, 1)``), a label (``"SEL10.IND1"``, ``"10.1"``, ``"10"``,
        ``"R100"``; case-insensitive, the ``SEL``/``IND``/``R`` prefixes
        optional) or a row of :meth:`hierarchy`. A type number alone is enough
        when the type has one instance, when its instances share one RESULTS
        entry (and so the same results), or when only one of them has a mesh.

        Refused, with every superelement listed: a spec that matches nothing,
        one that matches instances in different entries, and one that names a
        superelement without a mesh to read (an assembly's top level).
        """
        rows = self.hierarchy()

        def fail(message: str) -> SuperElementError:
            listing = "\n".join(f"  {r.describe()}" for r in rows) or "  (none)"
            return SuperElementError(f"{message}. The superelements in this SIN:\n{listing}", rows)

        if isinstance(spec, SuperElementInfo):
            matches = [r for r in rows if r == spec]
            if not matches:
                raise fail(f"superelement {spec.label} is not in this SIN")
        else:
            try:
                seltyp, index = _parse_super_element_spec(spec)
            except SuperElementError as e:
                raise fail(str(e)) from None
            matches = [r for r in rows if r.seltyp == seltyp and (index is None or r.index == index)]
            if not matches:
                raise fail(f"no superelement {spec!r} in this SIN")
            if index is None and len({r.iref for r in matches}) > 1:
                readable = [r for r in matches if r.iref is not None and r.has_mesh]
                if len({r.iref for r in readable}) == 1:
                    # Only one of the instances has anything to read.
                    matches = readable
                else:
                    names = ", ".join(r.label for r in matches)
                    raise fail(f"superelement type {seltyp} has {len(matches)} instances ({names}); name one")
        choice = matches[0]
        if choice.iref is None or not choice.has_mesh:
            what = (
                "is the assembly's top level and holds only the hierarchy"
                if choice.is_top and choice.ihref is not None
                else "has no elements"
            )
            raise fail(f"superelement {choice.label} {what}; there is nothing to read in it")
        return choice

    def select_super_element(self, spec: SuperElementSpec) -> SuperElementInfo:
        """Make the superelement ``spec`` names the active one (see
        :meth:`resolve_super_element`) and return its row."""
        info = self.resolve_super_element(spec)
        assert info.iref is not None  # resolve_super_element refuses the others
        self.use_super_element(info.iref)
        self._selected = info
        return info

    def _entry_block(self, iref: int, name: str) -> TypeBlock | None:
        """One entry's block ``name``, decoded on its own when the entry is
        not decoded already (no other block of it is touched)."""
        decoded = self.super_elements.get(iref)
        if decoded is not None:
            return decoded.get(name)
        off = self._block_directory(iref).get(name)
        if off is None:
            return None
        try:
            block = _decode_type_block(self.source, off, None)
        except Exception as exc:  # noqa: BLE001 - a corrupt block is left out, and recorded
            self._omit_block(off, exc, iref)
            return None
        self._release_block_pages(block)
        return block

    def _entry_count(self, iref: int, name: str) -> int:
        """Populated records of one entry's block ``name`` (0 when it is not
        listed), without decoding the rest of the entry. Cached."""
        decoded = self.super_elements.get(iref)
        if decoded is not None:
            block = decoded.get(name)
            return block.count if block is not None else 0
        key = (iref, name)
        if key not in self._counts:
            block = self._entry_block(iref, name)
            self._counts[key] = block.count if block is not None else 0
        return self._counts[key]

    def _read_hierarchy(self) -> tuple[SuperElementInfo, ...]:
        # (iref, block directory, IDENT SELTYP or None, elements, nodes)
        entries: list[tuple[int, dict[str, int], int | None, int, int]] = []
        holder: int | None = None
        for iref, ptab_byte in self.super_element_refs:
            if not self._is_ptab(ptab_byte):
                continue
            names = self._block_directory(iref)
            ident_block = self._entry_block(iref, "IDENT") if "IDENT" in names else None
            ident = next(self._iter_block_records(ident_block), None) if ident_block is not None else None
            # IDENT: SLEVEL, SELTYP, SELMOD, ...
            seltyp = int(ident[1]) if ident is not None and len(ident) >= 2 else None
            node_name = "GNODE" if "GNODE" in names else "GCOORD"
            entries.append(
                (iref, names, seltyp, self._entry_count(iref, "GELMNT1"), self._entry_count(iref, node_name))
            )
            if holder is None and _HIERARCHY_BLOCK in names:
                holder = iref

        def row(entry, **kw) -> SuperElementInfo:
            iref, names, _, n_el, n_nodes = entry if entry is not None else (None, {}, None, 0, 0)
            return SuperElementInfo(
                iref=iref, element_count=n_el, node_count=n_nodes, block_names=frozenset(names), **kw
            )

        rows: list[SuperElementInfo] = []
        claimed: set[int] = set()
        if holder is not None:
            rows = self._hierarchy_rows(holder, entries, claimed, row)

        # An entry the hierarchy does not reach — or every entry, in a SIN
        # without a hierarchy — is listed on its own, so no data in the file is
        # hidden. Instances of one type are numbered in file order after those
        # the hierarchy names, so no two rows share a label.
        used: dict[int, set[int]] = {}
        for r in rows:
            used.setdefault(r.seltyp, set()).add(r.index)
        for e in entries:
            if e[0] in claimed:
                continue
            # An entry without IDENT states no superelement type; its IREF
            # stands in for one so that it still has a label to select it by.
            seltyp = e[2] if e[2] is not None else e[0]
            taken = used.setdefault(seltyp, set())
            index = next(i for i in range(1, len(taken) + 2) if i not in taken)
            taken.add(index)
            rows.append(row(e, ihref=None, seltyp=seltyp, index=index, level=1, parent=None, children=()))
        return tuple(rows)

    def _hierarchy_rows(self, holder: int, entries, claimed: set[int], row) -> list[SuperElementInfo]:
        """One row per HIERARCH record, each mapped to a RESULTS entry by the
        superelement type its IDENT names. Repeated instances of a type take
        that type's entries in file order; instances past the last entry share
        the type's first entry (repeats of one superelement have the same
        element-local results). Adds every mapped IREF to ``claimed``."""
        by_iref = {e[0]: e for e in entries}
        by_seltyp: dict[int, list[int]] = {}
        for e in entries:
            if e[2] is not None:
                by_seltyp.setdefault(e[2], []).append(e[0])
        unclaimed = {t: list(irefs) for t, irefs in by_seltyp.items()}

        hier_block = self._entry_block(holder, _HIERARCHY_BLOCK)
        records = list(self._iter_block_records(hier_block)) if hier_block is not None else []
        transforms: dict[int, tuple[float, ...]] = {}
        if _TRANSFORM_BLOCK in by_iref[holder][1]:
            # HSUPTRAN: ITREF, then T(1,1), T(2,1), T(3,1), T(4,1), T(1,2), ...
            # (column by column, Results Interface File 4.3.2.3); stored
            # row-major, see SuperElementInfo.transform.
            for rec in self._iter_block_records(self._entry_block(holder, _TRANSFORM_BLOCK)):
                if len(rec) >= 17:
                    columns = rec[1:17]
                    transforms[int(rec[0])] = tuple(float(columns[c * 4 + r]) for r in range(4) for c in range(4))

        rows: list[SuperElementInfo] = []
        holder_claimed = any(e[0] == holder and e[2] is not None for e in entries)
        for rec in records:
            if len(rec) < 7:
                continue
            # HIERARCH: IHREF, ISELTY, INDSEL, ISLEVL, ITREF, IHPREF, NSUB, IHSREF...
            ihref, isel, indsel, islevl, itref, ihpref, nsub = (int(v) for v in rec[:7])
            children = tuple(int(v) for v in rec[7 : 7 + max(nsub, 0)])
            queue = unclaimed.get(isel)
            if queue:
                iref: int | None = queue.pop(0)
            elif isel in by_seltyp:
                iref = by_seltyp[isel][0]
            elif ihpref == 0 and not holder_claimed:
                # The top level's own entry is the one holding the hierarchy.
                iref = holder
            else:
                iref = None
            if iref is not None:
                claimed.add(iref)
            rows.append(
                row(
                    by_iref.get(iref) if iref is not None else None,
                    ihref=ihref,
                    seltyp=isel,
                    index=indsel,
                    level=islevl,
                    parent=ihpref or None,
                    children=children,
                    transform=transforms.get(itref) if itref else None,
                )
            )
        return rows

    def _decode_super_element(self, iref: int) -> dict[str, TypeBlock]:
        """Walk one super-element's PTAB and decode every listed
        type-block. Caller is responsible for memory bookkeeping —
        each call materialises that super-element's per-block pointer
        tables (numpy int64 arrays, ~8 B per entry)."""
        ptab_byte = next((b for ir, b in self.super_element_refs if ir == iref), None)
        if ptab_byte is None:
            raise KeyError(f"super-element IREF={iref} not in this SIN")
        src = self.source
        file_end = src.size()
        out: dict[str, TypeBlock] = {}
        # A range source reads every block's header first and then all the pointer tables
        # together, in file order (see _read_pointer_tables): one sweep of the record pages
        # instead of one per table.
        merged = _is_range_source(src)
        headers: list[_BlockHeader] = []
        for preamble_off in self._walk_ptab(ptab_byte):
            if preamble_off <= 0 or preamble_off + 12 > file_end:
                continue
            # PTAB pointers can include NORSAM (preamble at byte 0)
            # — that's a header record, not a type-block. Skip.
            if preamble_off == 0:
                continue
            # Reject anything that doesn't actually start with 0x803
            # — guard against PTAB corruption.
            if src.u32(preamble_off) != PREAMBLE:
                continue
            raw = src.read(preamble_off + 4, NAME_LEN)
            if not _is_block_name(raw):
                continue
            if merged:
                try:
                    headers.append(_decode_type_block(src, preamble_off, None, _header_only=True))
                except Exception as exc:  # noqa: BLE001 - a corrupt block is left out, and recorded
                    self._omit_block(preamble_off, exc, iref)
                continue
            try:
                block = _decode_type_block(src, preamble_off, None)
            except Exception as exc:  # noqa: BLE001 - a corrupt block is left out, and recorded
                self._omit_block(preamble_off, exc, iref)
                continue
            # PTAB-sourced blocks are authoritative — skip the
            # post-decode NFIELD/type_flag sanity check that the
            # old scan path needed against false positives.
            out[block.name] = block
            # _decode_type_block (via _truncate_pointer_table) just
            # faulted this block's record pages reading each NFIELD
            # word; the decoded TypeBlock retains everything we need,
            # so drop those pages before the next block stacks its own.
            self._release_block_pages(block)
        if merged and headers:
            try:
                blocks = _read_pointer_tables(src, headers, self.prefetch_case)
            except Exception:
                # As the per-block path: a block that cannot be read is left out.
                blocks = []
                for h in headers:
                    try:
                        blocks.append(_decode_type_block(src, h.preamble_offset, None))
                    except Exception as exc:  # noqa: BLE001 - a corrupt block is left out, and recorded
                        self._omit_block(h.preamble_offset, exc, iref)
                        continue
            for block in blocks:
                out[block.name] = block
        return out

    def _walk_header_area(self) -> list[tuple[int, int]]:
        """Walk packed header records from byte 0 until IEND. Side-
        effect: populates ``self.header_blocks``. Returns the list of
        ``(IREF, PTAB byte offset)`` for every RESULTS record.
        """
        src = self.source
        file_end = src.size()
        out: list[tuple[int, int]] = []
        i = 0
        # Cap header walk to a generous prefix — the header area is
        # pre-allocated (~280 bytes per spec, larger when many RESULTS
        # records are present). 1 MiB is enough for any realistic file.
        max_header = min(file_end, 1024 * 1024)
        while i < max_header:
            if src.u32(i) != PREAMBLE:
                break
            raw = src.read(i + 4, NAME_LEN)
            if not _is_block_name(raw):
                break
            name = raw.decode("ascii").rstrip()
            self.header_blocks.append((i, name))
            if name == "RESULTS":
                # RESULTS layout (32 bytes total, per spec B.3.4):
                #   preamble (4) + "RESULTS " (8) + NFIELD (4) +
                #   IREF (4) + IPFILE_low (4) + IPFILE_high (4) +
                #   Not Used (4). IPFILE is a Fortran 1-indexed
                #   64-bit-word address; byte_offset = (IPFILE-1)*8.
                iref = src.u32(i + 16)
                ipfile_lo = src.u32(i + 20)
                ipfile_hi = src.u32(i + 24)
                ipfile = ipfile_lo | (ipfile_hi << 32)
                if ipfile > 0:
                    ptab_byte = (ipfile - 1) * 8
                    if 0 <= ptab_byte + 12 < file_end:
                        out.append((iref, ptab_byte))
            if name == "IEND":
                break
            # Header records are packed densely; the next preamble
            # follows immediately. Locate it via a small bounded
            # search so we don't depend on per-type record-size math.
            next_i = src.find(struct.pack("<I", PREAMBLE), i + 4, min(i + 4096, max_header))
            if next_i < 0:
                break
            i = next_i
        return out

    def _walk_ptab(self, ptab_byte: int) -> list[int]:
        """Decode one PTAB section and return preamble byte offsets
        for every type-block it lists.

        PTAB layout (verified empirically against cantilever fixtures
        plus large multi-super-element eigen decks):

            slot[1]  NFIELD       (= 5 on all PTABs seen)
            slot[2]  type_flag    (= 0 or 1)
            slot[3]  ptr_table_word — same convention as a normal
                     type-block header: pointer table starts at
                     ptr_table_word * 8 - 4
            slot[4]  count        (# of pointer entries)
            slot[5]  count-repeat (low half non-zero on some PTABs;
                     not fully understood, but slot[4] is the
                     authoritative count)
            slot[6..6+count-1]   8-byte pointer entries

        Each pointer is a Fortran 1-indexed 64-bit-word address into
        the file; ``(ptr - 1) * 8`` is the type-block's preamble byte
        offset.
        """
        src = self.source
        file_end = src.size()
        if ptab_byte + 12 > file_end:
            return []
        if src.u32(ptab_byte) != PREAMBLE:
            return []
        name = src.read(ptab_byte + 4, NAME_LEN).decode("ascii", errors="replace").rstrip()
        if name != "PTAB":
            return []
        payload = ptab_byte + 4 + NAME_LEN
        # slot[4] holds the count of type-block pointers *excluding* the
        # mandatory leading NORSAM reference. Verified on cantilever:
        # slot[4]=15, actual pointer table = slot[6..21] = 16 entries
        # (1 NORSAM + 15 type-blocks including TDMATER, TDRESREF). The
        # same +1 offset is needed on large multi-SE eigen decks —
        # e.g. slot[4]=48 lists 49 pointers each.
        count = _read_u32_slot(src, payload + 4 * SLOT_STRIDE) + 1
        if not (1 < count <= 1024):
            # PTAB with absurd count → likely corrupted header; bail.
            return []
        offsets: list[int] = []
        for idx in range(count):
            slot = payload + (6 + idx) * SLOT_STRIDE
            if slot + SLOT_STRIDE > file_end:
                break
            ptr_lo = src.u32(slot)
            ptr_hi = src.u32(slot + 4)
            # 64-bit pointer reconstruction: SLOT layout puts the LOW
            # 32 bits in bytes [+4..+7] (matching the rest of the
            # NSPI=2 convention). For values ≤ 2^32, ptr_hi=0 and
            # the value is ptr_lo at +4. For huge files the value
            # comes from the +0 word (verified on multi-SE eigen
            # decks where PTAB pointers stay well under 2^32).
            ptr = ptr_hi if ptr_lo == 0 else ptr_lo
            if ptr <= 0:
                continue
            offsets.append((ptr - 1) * 8)
        return offsets

    @property
    def types(self) -> list[str]:
        return list(self.type_blocks.keys())

    def get_count(self, name: str) -> int:
        block = self.type_blocks.get(name)
        return block.count if block is not None else 0

    def iter_record_first_word(self, name: str) -> Iterator[float]:
        """Yield just the first data word (4 bytes) of every populated
        record.

        For RV* result types (RVNODDIS, RVSTRESS, RVFORCES, …) the
        first data word is ``IRES`` — the step / result-reference
        index. Use :meth:`gather_first_words` instead when you need
        all values at once — that path is ~50× faster and uses
        ~100× less peak Python heap on big tables (numpy bulk read
        vs per-record float yield).
        """
        block = self.type_blocks.get(name)
        if block is None:
            return
        src = self.source
        file_end = src.size()
        for word_ptr in block.pointer_table:
            wp = int(word_ptr)
            if wp == 0:
                continue
            data_byte = wp * 4
            if data_byte + 4 > file_end:
                continue
            yield src.f32(data_byte)

    def first_word_values(self, name: str) -> set[int]:
        """The distinct first data words of a type's records (the result cases an RV*
        table stores): from the case index when there is one, which costs no read."""
        import numpy as np

        block = self.type_blocks.get(name)
        if block is None:
            return set()
        index = getattr(block, "_case_index", None)
        if isinstance(index, _CaseIndex):
            return {int(k) for k in index.spans}
        words = self.gather_first_words(name)
        return {int(x) for x in np.unique(words.astype(np.int64)).tolist()} if words.size else set()

    def gather_first_words(self, name: str):
        """Return a numpy ``float32`` array of every populated record's
        first data word — the bulk-IRES gather for RV* result types.

        For large RVFORCES tables (tens of millions of records) this
        materialises a single 80 MiB numpy buffer instead of yielding
        20 M Python float objects (each 28 B + GC churn). The bulk
        read is essential for staying under the worker's 4 GiB heap
        budget on real-world SINs.

        Returns an empty array if the type isn't present.
        """
        import numpy as np

        block = self.type_blocks.get(name)
        if block is None:
            return np.empty(0, dtype=np.float32)
        # Already read with the pointer table (a range source, see _decode_type_block):
        # sweeping the table again for them would fetch it all again.
        index = getattr(block, "_case_index", None)
        if isinstance(index, _CaseIndex):
            return index.first_words()
        # pointer_table is already a numpy int64 array (see
        # _decode_type_block). Filter out unused slots + EOF-overrun
        # pointers via vectorised masks.
        ptrs = block.pointer_table
        file_end = self.source.size()
        valid = (ptrs > 0) & (ptrs * 4 + 4 <= file_end)
        ptrs = ptrs[valid]
        # Gather the first data word of each record. On the mmap backend
        # this is a fancy-index over a zero-copy float view (one page read
        # per touched page); on the range backend the gather fetches only
        # the pages those words land in.
        return self.source.gather_f32(ptrs).copy()

    def _release_block_pages(self, block: "TypeBlock") -> None:
        """Drop a type-block's record region from resident memory.

        The dominant resident set on a multi-GB eigen SIN is the RV*
        record streams, faulted in two phases: once at decode time (the
        pointer-table truncation reads each record's NFIELD word) and
        again at read time (:meth:`gather_records`). Dropping a block's
        pages as soon as each phase finishes with it caps peak RSS at a
        single block's resident span instead of the cumulative sum across
        all 45 blocks. Correctness is unaffected — a later re-read simply
        re-faults the pages from the backing store.

        Reclaims [NFIELD-prefix of the first record .. _MAX_RECORD_BYTES
        past the last]. The mmap backend ``MADV_DONTNEED``s the span; the
        range backend's LRU already bounds residency, so its ``release``
        is a no-op.
        """
        # The span is fixed per block, and the block's pages are released after every read of it.
        span = getattr(block, "_record_span", None)
        if span is None:
            span = ()
            if block.pointer_table.size:
                nz = block.pointer_table[block.pointer_table > 0]
                if nz.size:
                    span = (max(0, (int(nz.min()) - 1) * 4), int(nz.max()) * 4 + _MAX_RECORD_BYTES)
            block._record_span = span
        if not span or span[1] <= span[0]:
            return
        self.source.release(*span)

    def release_record_pages(self, name: str) -> None:
        """Reclaim a type-block's record pages by name (see
        :meth:`_release_block_pages`). No-op if the type isn't present."""
        block = self.type_blocks.get(name)
        if block is not None:
            self._release_block_pages(block)

    def gather_records(self, name: str, *, where_first_word: int | None = None):
        """Bulk-read every populated *fixed-width* record into a single
        ``(count, nfield)`` float64 array — the vectorised analogue of
        :meth:`iter_records`.

        Column 0 holds the constant NFIELD (matching the SIF-style row
        ``[nfield, *data]``); columns 1.. hold the record's data words.
        One ``np.frombuffer`` view + a broadcast fancy-index does the
        whole table, so a million-row RVNODDIS materialises as one ~80
        B/row ndarray instead of a million Python ``list[float]`` rows
        (~376 B each) — the heap saving the streaming bake needs.

        Returns ``None`` when the records are **not** uniform width
        (e.g. GELMNT1, whose NFIELD varies per element), signalling the
        caller to fall back to the per-record :meth:`iter_records` path.
        With ``where_first_word``, a table that is ragged only across result
        cases (real and complex cases side by side) is judged on the selected
        case's records, so one case of it still vectorises.
        Returns an empty ``(0, 0)`` array when the type has no populated
        records.

        ``where_first_word`` mirrors :meth:`iter_records`: keep only
        records whose first data word (IRES for RV* types) equals it.
        """
        import numpy as np

        block = self.type_blocks.get(name)
        if block is None:
            return None
        ptrs = block.pointer_table
        src = self.source
        file_end = src.size()
        empty = np.empty((0, 0), dtype=np.float64)
        if ptrs.size == 0:
            return empty
        index = _case_index(self, block) if where_first_word is not None else None
        if index is not None:
            cached = _cached_case(block, index, int(where_first_word))
            if cached is not None:
                n_data, words = cached
                if n_data.size and np.all(n_data == n_data[0]):
                    out = np.empty((n_data.size, int(n_data[0]) + 1), dtype=np.float64)
                    out[:, 0] = float(n_data[0] + 1)
                    out[:, 1:] = words.reshape(n_data.size, int(n_data[0]))
                    block._case_cache = None  # read: not held on to
                    return out
                if n_data.size:
                    return None  # ragged: the caller reads it with gather_ragged_records
            return _gather_case(src, index, int(where_first_word))
        # Drop pointers whose NFIELD prefix word ((wp-1)*4) is out of
        # bounds before we touch the buffer.
        keep = (ptrs > 0) & (ptrs <= file_end // 4)
        nz = ptrs[keep]
        if nz.size == 0:
            return empty
        nfields = _stashed_nfields(block, ptrs, keep)
        if nfields is None:
            nfields = src.gather_f32(nz - 1)
        # Only vectorise truly fixed-width tables; a varying NFIELD
        # means the per-record path is the only correct reader.
        if not np.all(nfields == nfields[0]):
            if where_first_word is None:
                return None
            # A table may be ragged only ACROSS result cases: a deck that mixes
            # real cases with complex ones (RDRESREF COMPLX=1, e.g. quasi-static
            # wave cases) stores twice the value words for the complex ones
            # (Results Interface File 4.3.1.35 / 4.3.1.49: NFIELD grows by the
            # factor COMPLX+1). Then one case's slice is still fixed-width, and
            # vectorising it keeps a per-case read off the per-record path.
            in_file = (nz * 4 + 4) <= file_end
            nz, nfields = nz[in_file], nfields[in_file]
            keep = src.gather_f32(nz).astype(np.int64) == where_first_word
            nz, nfields = nz[keep], nfields[keep]
            if nz.size == 0 or not np.all(nfields == nfields[0]):
                return None
        nfield = int(nfields[0])
        n_data = nfield - 1
        if n_data <= 0:
            return empty
        # Each record needs n_data data words at [wp, wp+n_data).
        nz = nz[(nz * 4 + n_data * 4) <= file_end]
        if nz.size == 0:
            return empty
        # Per-step pre-filter: narrow the *pointer table* to the matching
        # records before the heavy gather. The first data word (word idx
        # ``wp``) is IRES for RV* types; reading just that column is one
        # small gather, so the big ``(count, n_data)`` allocation that
        # follows is sized to a single step rather than to all 200 steps
        # then sliced. On a per-mode streaming bake this keeps the heap
        # bounded to one mode instead of re-allocating the whole table on
        # every step.
        if where_first_word is not None:
            nz = nz[src.gather_f32(nz).astype(np.int64) == where_first_word]
            if nz.size == 0:
                return np.empty((0, nfield), dtype=np.float64)
        cache = getattr(block, "_record_cache", None)
        if where_first_word is None and cache is not None and cache[0].size == nz.size:
            # Read with the pointer table (_read_pointer_tables): the same records, in order.
            out = np.empty((nz.size, nfield), dtype=np.float64)
            out[:, 0] = float(nfield)
            out[:, 1:] = cache[2].reshape(nz.size, n_data)
            return out
        # (count, nfield) output: NFIELD constant in col 0, data in 1..
        # Gather the data words as one flat fancy-index then reshape (1-D
        # keeps the range backend's page-grouped gather happy), assigning
        # straight into the float64 buffer (numpy casts on store).
        word_idx = (nz[:, None] + np.arange(n_data, dtype=np.int64)[None, :]).ravel()
        out = np.empty((nz.size, nfield), dtype=np.float64)
        out[:, 0] = float(nfield)
        out[:, 1:] = src.gather_f32(word_idx).reshape(nz.size, n_data)
        return out

    def iter_records(
        self,
        name: str,
        *,
        where_first_word: int | None = None,
        where_second_word: set[int] | None = None,
    ) -> Iterator[tuple[float, ...]]:
        """Yield one tuple of float32 values per populated record (the
        SIF "data" fields).

        Each on-disk record is ``[NFIELD, …data…, opt pad]``. The
        per-record pointer points to the first data field; the NFIELD
        prefix sits one word earlier. Some data types have a *fixed*
        NFIELD (GNODE = 5, GCOORD = 5) and others vary per record
        (GELMNT1 carries 4/8/20 node-ids per element depending on
        element type, all under the same type-block) — so we read
        NFIELD per record rather than trusting the type-block header.
        Records with a zero pointer are skipped silently.

        ``where_first_word`` (optional): if provided, only records whose
        first data word equals this int are yielded. For RV* result
        types the first data word is ``IRES`` (the step / mode index),
        so passing ``where_first_word=step`` slices to that step
        without materialising any record outside it. On large eigen
        decks this typically cuts a single-step RVNODDIS slice from
        a million-plus records to a few thousand.
        """
        block = self.type_blocks.get(name)
        if block is None:
            return
        # Through the class, not ``self``: the helper reads only ``self.source``, and
        # callers (and tests) run iter_records on any object with ``source`` and
        # ``type_blocks``.
        yield from SinFile._iter_block_records(
            self, block, where_first_word=where_first_word, where_second_word=where_second_word
        )

    def iter_keyed_records(self, name: str, key: tuple[int, ...]) -> Iterator[tuple[float, ...]]:
        """:meth:`iter_records`, with the records a keyed table chains behind each slot.

        Sestra stores a two-dimensional table (BEUSLO: load case x element) with one pointer slot per key, and a
        second record of the same key -- two pressures on one element in one load case -- behind the first: the
        word three before a record's first data field (``wp - 3``) is the pointer of the next record of its key, 0
        for none. Measured on a Sestra V11.3 SIN with 400 and 600 Pa on every element of one case: 512 slots, each
        holding the 400 Pa record and chaining the 600 Pa one, whose own link is 0. :meth:`iter_records` yields the
        slots only.

        Followed only in a table of two or more dimensions (a one-dimensional table, as adapy's SIN writer makes,
        has its records back to back and that word is the previous record's), and only to a record whose ``key``
        words (data indices) equal the slot's, so a word that is not a link is never read as one.
        """
        block = self.type_blocks.get(name)
        if block is None:
            return
        if block.ndim < 2:
            yield from self.iter_records(name)
            return
        src = self.source
        file_end = src.size()

        def record(wp: int) -> tuple[float, ...] | None:
            if wp <= 0 or wp * 4 > file_end:
                return None
            n_data = int(src.f32((wp - 1) * 4)) - 1
            if n_data <= 0 or (wp + n_data) * 4 > file_end:
                return None
            return struct.unpack(f"<{n_data}f", src.read(wp * 4, n_data * 4))

        for word_ptr in block.pointer_table:
            wp = int(word_ptr)
            head = record(wp) if wp else None
            if head is None:
                continue
            yield head
            seen = {wp}
            while wp >= 3:
                (wp,) = struct.unpack("<i", src.read((wp - 3) * 4, 4))
                if wp in seen:
                    break
                seen.add(wp)
                nxt = record(wp)
                if nxt is None or any(k >= len(nxt) or nxt[k] != head[k] for k in key):
                    break
                yield nxt

    def _iter_block_records(
        self,
        block: TypeBlock | None,
        *,
        where_first_word: int | None = None,
        where_second_word: set[int] | None = None,
    ) -> Iterator[tuple[float, ...]]:
        """:meth:`iter_records` over a given block (which need not belong to
        the active super-element)."""
        if block is None:
            return
        src = self.source
        file_end = src.size()
        pointers = block.pointer_table
        if where_first_word is not None or where_second_word is not None:
            pointers = _prefilter_pointers(src, pointers, file_end, where_first_word, where_second_word)
        buf = sin_native.buffer(src)
        if buf is not None:
            native = sin_native.kernels()
            ptrs = sin_native.int64s(pointers)
            first = int(where_first_word) if where_first_word is not None else None
            second = sorted(int(x) for x in where_second_word) if where_second_word is not None else None
            # In chunks, so a big table is not held as tuples all at once.
            for start in range(0, int(ptrs.size), _RECORD_CHUNK):
                yield from native.records(buf, ptrs, start, start + _RECORD_CHUNK, first, second)
            return
        cache = getattr(block, "_record_cache", None)
        if cache is not None and where_first_word is None and where_second_word is None:
            # Read with the pointer table (_read_pointer_tables): the same records, in order.
            _, n_data, words = cache
            pos = 0
            for n in n_data.tolist():
                yield tuple(words[pos : pos + n].tolist())
                pos += n
            return
        for word_ptr in pointers:
            wp = int(word_ptr)
            if wp == 0:
                continue
            nfield_byte = (wp - 1) * 4
            if nfield_byte < 0 or nfield_byte + 4 > file_end:
                continue
            nfield = int(src.f32(nfield_byte))
            n_data = nfield - 1
            if n_data <= 0:
                continue
            data_byte = wp * 4
            if data_byte + n_data * 4 > file_end:
                continue
            if where_first_word is not None:
                # Cheap pre-filter: read just the first data word and
                # skip mismatches before paying for the full unpack.
                first = int(src.f32(data_byte))
                if first != where_first_word:
                    continue
            if where_second_word is not None:
                # Same cheap pre-filter on the second data word (e.g. IELNO
                # for RVFORCES) — skip records for elements the caller does
                # not need before paying for the full per-record unpack.
                if n_data < 2 or int(src.f32(data_byte + 4)) not in where_second_word:
                    continue
            yield struct.unpack(f"<{n_data}f", src.read(data_byte, n_data * 4))

    def gather_keyed_records(self, name: str, key: tuple[int, ...]):
        """:meth:`iter_keyed_records`' records as arrays, as :meth:`gather_ragged_records` gives them: the slots'
        records first, then the ones chained behind them, a link at a time. ``None`` when the type is absent."""
        import numpy as np

        first = self.gather_ragged_records(name)
        block = self.type_blocks.get(name)
        if first is None or block.ndim < 2:
            return first
        src = self.source
        last_word = src.size() // 4

        def gather(ptrs, n_data):
            offsets = np.cumsum(n_data) - n_data
            within = np.arange(int(n_data.sum()), dtype=np.int64) - np.repeat(offsets, n_data.astype(np.intp))
            return src.gather_f32(np.repeat(ptrs, n_data.astype(np.intp)) + within)

        def whole(ptrs):
            """``(which of ptrs point at a record in the file, their counts of data words)``."""
            ok = (ptrs >= 3) & (ptrs <= last_word)
            n_data = np.zeros(len(ptrs), dtype=np.int64)
            if ok.any():
                n_field = np.nan_to_num(src.gather_f32(ptrs[ok] - 1), nan=0.0, posinf=0.0, neginf=0.0)
                n_data[ok] = np.clip(n_field, 0, last_word).astype(np.int64) - 1
            return ok & (n_data > max(key)) & (ptrs + n_data <= last_word), n_data

        at = np.asarray(block.pointer_table, dtype=np.int64)
        at = at[whole(at)[0]]
        heads = np.stack([src.gather_f32(at + k) for k in key], axis=1) if len(at) else np.zeros((0, len(key)))
        counts, words = [first[0]], [first[1]]
        start, slot, seen = at, np.arange(len(at)), set()  # what each slot's chain has passed, against a ring
        while len(at):
            links = np.ascontiguousarray(src.gather_f32(at - 3), dtype="<f4").view("<i4").astype(np.int64)
            ok, n_data = whole(links)
            ok &= links != start
            at, n_data, heads, start, slot = links[ok], n_data[ok], heads[ok], start[ok], slot[ok]
            if not len(at):
                break
            same = (np.stack([src.gather_f32(at + k) for k in key], axis=1) == heads).all(axis=1)
            same &= np.array([pair not in seen for pair in zip(slot.tolist(), at.tolist())], dtype=bool)
            at, n_data, heads, start, slot = at[same], n_data[same], heads[same], start[same], slot[same]
            seen.update(zip(slot.tolist(), at.tolist()))
            if len(at):
                counts.append(n_data)
                words.append(gather(at, n_data))
        return np.concatenate(counts), np.concatenate(words)

    def gather_ragged_records(
        self,
        name: str,
        *,
        where_first_word: int | None = None,
        where_second_word: set[int] | None = None,
    ):
        """:meth:`iter_records`' records as arrays, for tables of varying width.

        Returns ``(n_data, words)``: each yielded record's count of data words,
        and all of their data words back to back as float32, in the order
        :meth:`iter_records` yields them -- the same filters, the same records
        skipped as malformed. ``None`` when the type is absent. One gather for
        the whole selection instead of a read and an unpack per record.
        """
        import numpy as np

        block = self.type_blocks.get(name)
        if block is None:
            return None
        src = self.source
        file_end = src.size()
        ptrs = np.asarray(block.pointer_table, dtype=np.int64)
        whole = True
        index = _case_index(self, block) if where_first_word is not None else None
        case_nfields = None
        if index is not None and where_second_word is not None:
            # The case's own records only: a few nodes of one case must not cost a pass over every case.
            ptrs, whole = index.case(int(where_first_word)), False
            ptrs = _prefilter_pointers(src, ptrs, file_end, None, where_second_word)
        elif index is not None:
            cached = _cached_case(block, index, int(where_first_word))
            if cached is not None:
                block._case_cache = None  # read: not held on to
                return cached
            ptrs, whole = index.case(int(where_first_word)), False
            if isinstance(index, _CaseIndex):
                case_nfields = index.case_nfields(int(where_first_word))
        elif where_first_word is not None or where_second_word is not None:
            ptrs, whole = _prefilter_pointers(src, ptrs, file_end, where_first_word, where_second_word), False
        buf = sin_native.buffer(src)
        if buf is not None:
            return sin_native.kernels().gather_ragged(buf, sin_native.int64s(ptrs))
        cache = getattr(block, "_record_cache", None)
        if whole and cache is not None:
            # Read with the pointer table (_read_pointer_tables): the same records, in order.
            return cache[1], cache[2]
        # iter_records' per-record checks, in its order.
        keep = (ptrs != 0) & (ptrs >= 1) & ((ptrs - 1) * 4 + 4 <= file_end)
        if whole:
            stashed = _stashed_nfields(block, ptrs, keep)
        elif case_nfields is not None and case_nfields.shape == keep.shape:
            stashed = case_nfields[keep]
        else:
            stashed = None
        ptrs = ptrs[keep]
        if stashed is not None:
            n_data = stashed.astype(np.int64) - 1
        else:
            n_data = src.gather_f32(ptrs - 1).astype(np.int64) - 1 if ptrs.size else np.empty(0, dtype=np.int64)
        keep = (n_data > 0) & (ptrs * 4 + n_data * 4 <= file_end)
        ptrs, n_data = ptrs[keep], n_data[keep]
        total = int(n_data.sum())
        if not total:
            return n_data, np.empty(0, dtype=np.float32)
        offsets = np.cumsum(n_data) - n_data
        within = np.arange(total, dtype=np.int64) - np.repeat(offsets, n_data.astype(np.intp))
        words = src.gather_f32(np.repeat(ptrs, n_data.astype(np.intp)) + within)
        return n_data, np.asarray(words, dtype=np.float32)

    def iter_text_records(self, name: str) -> Iterator[tuple[tuple[float, ...], str]]:
        """Yield ``(numeric_prefix, text)`` per record for text-typed
        data (``TDMATER``, ``TDRESREF``, ``TDSECT``, …).

        SIN encodes a TD* record as ``[NFIELD, ID, NCHAR_LEN, ?, len_word,
        char_word, char_word, …]``: a few numeric fields followed by a
        length-prefix word and ``ceil(nchars/4)`` words of packed ASCII.
        We split that into the numeric prefix (everything up to the
        length word) and the text payload (decoded ASCII, trailing
        spaces / nulls stripped — matches what SIF's text continuation
        line produces).
        """
        block = self.type_blocks.get(name)
        if block is None:
            return
        src = self.source
        file_end = src.size()
        for word_ptr in block.pointer_table:
            if word_ptr == 0:
                continue
            nfield_byte = (int(word_ptr) - 1) * 4
            if nfield_byte < 0 or nfield_byte + 4 > file_end:
                continue
            nfield = int(src.f32(nfield_byte))
            n_total = nfield - 1
            if n_total <= 0:
                continue
            data_byte = int(word_ptr) * 4
            if data_byte + n_total * 4 > file_end:
                continue
            # Read the whole record once, then unpack from the local copy.
            buf = src.read(data_byte, n_total * 4)
            # Layout: 3 numeric prefix words (ID, NCHAR_LEN, flag),
            # 1 length-prefix word, then text words. Cantilever
            # samples confirm this for TDMATER (NFIELD=6: 3 num + 1
            # len + 1 text) and TDRESREF (NFIELD=7: 3 num + 1 len +
            # 2 text). The "length" word's low byte is the flag,
            # next 3 bytes are the char count.
            n_numeric_prefix = 3
            n_text_words = n_total - n_numeric_prefix - 1
            if n_text_words <= 0:
                # Defensive — fall through with empty text on
                # malformed/short records rather than blow up.
                yield (struct.unpack_from(f"<{n_total}f", buf, 0), "")
                continue
            numeric_prefix = struct.unpack_from(f"<{n_numeric_prefix}f", buf, 0)
            len_word = struct.unpack_from("<I", buf, n_numeric_prefix * 4)[0]
            n_chars = (len_word >> 8) & 0xFFFFFF
            text_bytes = buf[(n_numeric_prefix + 1) * 4 : (n_numeric_prefix + 1) * 4 + n_text_words * 4]
            if n_chars and n_chars <= len(text_bytes):
                text = text_bytes[:n_chars].decode("ascii", errors="replace").rstrip()
            else:
                text = text_bytes.decode("ascii", errors="replace").rstrip("\x00 ")
            yield (numeric_prefix, text)


def _uri_scheme(target: str | Path) -> str:
    """Return the lowercased URI scheme of ``target`` (``""`` for a local
    path). Single-letter schemes are treated as Windows drive letters."""
    s = str(target)
    head, sep, _ = s.partition("://")
    if not sep:
        return ""
    return head.lower() if len(head) > 1 else ""


def _s3_client():
    """A boto3 S3 client using the standard credential/endpoint
    resolution. ``AWS_ENDPOINT_URL`` (or ``ADAPY_S3_ENDPOINT_URL``) points
    it at a non-AWS S3-compatible store; everything else (keys, region)
    comes from the usual environment / config chain."""
    import os

    import boto3

    endpoint = os.environ.get("ADAPY_S3_ENDPOINT_URL") or os.environ.get("AWS_ENDPOINT_URL")
    return boto3.client("s3", endpoint_url=endpoint) if endpoint else boto3.client("s3")


def open_sin(
    path: str | Path,
    *,
    page_kib: int = 1024,
    max_resident_mb: int = 256,
    s3_client: Any = None,
    super_element: SuperElementSpec | None = None,
) -> SinFile:
    """Open a ``.sin`` from a local path **or a URI** and decode its index.

    Routing by scheme:

    * local path / ``file://`` → memory-mapped (:class:`MmapSource`) so a
      multi-GB SIN doesn't load resident — the OS pages bytes in on access.
      Falls back to a one-shot read (bytes-backed) where ``mmap`` is
      unavailable (e.g. pyodide MEMFS).
    * ``s3://bucket/key`` → range-streamed from object storage
      (:class:`PagedByteSource` over
      :class:`~ada.fem.formats.sesam.results.byte_source.S3RangeSource`) —
      no whole file on disk. Pass ``s3_client`` to override the default
      boto3 client (built from the standard env/endpoint chain).
    * ``http(s)://url`` → range-streamed over HTTP
      (:class:`~ada.fem.formats.sesam.results.byte_source.HttpRangeSource`),
      e.g. a presigned URL.

    ``page_kib`` / ``max_resident_mb`` tune the streamed page cache. The
    returned :class:`SinFile` owns its source; call :meth:`SinFile.close`.

    ``super_element``: on a superelement assembly SIN, which superelement to
    read — a type number, a ``(type, instance)`` pair or a label such as
    ``"SEL10.IND1"`` (see :meth:`SinFile.resolve_super_element`). None, the
    default, reads the entry with a mesh and results. A spec naming nothing
    readable raises :class:`SuperElementError`, listing the superelements.
    """
    sf = _open_sin_file(
        path,
        page_kib=page_kib,
        max_resident_mb=max_resident_mb,
        s3_client=s3_client,
        decode_default=super_element is None,
    )
    if super_element is not None:
        try:
            sf.select_super_element(super_element)
        except BaseException:
            sf.close()
            raise
    return sf


def _open_sin_file(
    path: str | Path, *, page_kib: int, max_resident_mb: int, s3_client: Any, decode_default: bool = True
) -> SinFile:
    scheme = _uri_scheme(path)

    if scheme in ("s3", "http", "https"):
        from ada.fem.formats.sesam.results.byte_source import (
            HttpRangeSource,
            PagedByteSource,
            S3RangeSource,
        )

        page_bits = (page_kib * 1024).bit_length() - 1
        if scheme == "s3":
            rest = str(path)[len("s3://") :]
            bucket, _, key = rest.partition("/")
            if not key:
                raise ValueError(f"s3 URI must be s3://bucket/key, got {path!r}")
            fetcher: Any = S3RangeSource(s3_client or _s3_client(), bucket, key)
            name = Path(key).name
        else:
            from urllib.parse import unquote, urlsplit

            fetcher = HttpRangeSource(str(path))
            name = Path(unquote(urlsplit(str(path)).path)).name or "remote.sin"
        source = PagedByteSource(fetcher, page_bits=page_bits, max_resident_bytes=max_resident_mb << 20)
        return SinFile(source=source, path=Path(name), _decode_default=decode_default)

    # Local path (optionally file://) — mmap, with a bytes fallback.
    if scheme == "file":
        from urllib.parse import unquote, urlsplit

        p = Path(unquote(urlsplit(str(path)).path))
    else:
        p = Path(path)
    # A file the worker is still downloading (byte_source.ProgressiveDownload):
    # read it through the download, which fetches any chunk not yet on disk.
    from ada.fem.formats.sesam.results.byte_source import (
        ProgressiveMmapSource,
        progressive_file,
    )

    download = progressive_file(p)
    if download is not None:
        return SinFile(source=ProgressiveMmapSource(download), path=p, _decode_default=decode_default)
    fh = open(p, "rb")
    try:
        mm = mmap.mmap(fh.fileno(), 0, access=mmap.ACCESS_READ)
    except (OSError, ValueError):
        # mmap not available (e.g. emscripten/pyodide MEMFS) — read once.
        try:
            buf = fh.read()
        finally:
            fh.close()
        return SinFile(source=MmapSource(buf), path=p, _decode_default=decode_default)
    except Exception:
        fh.close()
        raise
    return SinFile(source=MmapSource(mm), path=p, _fh=fh, _decode_default=decode_default)


__all__ = [
    "PREAMBLE",
    "NAME_LEN",
    "TypeBlock",
    "SinFile",
    "SuperElementError",
    "SuperElementInfo",
    "OmittedBlock",
    "iter_named_blocks",
    "open_sin",
]
