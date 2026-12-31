"""Sesam input-deck (FEM T-file) export from a results file.

SESTRA echoes the whole input deck into the Results Interface File it writes:
geometry (GNODE/GCOORD/GELMNT1/GELREF1/GECCEN/GUNIVEC), sections and
thicknesses, materials, boundary conditions, loads, sets and their names all
sit beside the R* result records. Exporting the FEM file is therefore
EXTRACTION, not reconstruction: walk the SIN's record blocks, keep every
input record verbatim, drop the result records, and emit the fixed-format
text the Input Interface File ([89-7012]) defines. Nothing round-trips
through adapy's object model, so nothing a writer fails to model can be
silently lost.

Two record families, per the manual:

* text records (``TD*``, ``TEXT``, ``TSLAYER``) carry
  ``NFIELD ID CODNAM CODTXT`` followed by the name on its own line —
  NFIELD is a LOGICAL field there. ``DATE`` is the one exception: its
  head is ``TYPE SUBTYPE NRECS NBYTE`` (no NFIELD) followed by NRECS
  fixed-width banner lines;
* every other input record is plain numeric fields with no NFIELD (the
  NFIELD word in the SIN is a storage prefix, which the record iterator
  already strips).

Input records never start with "R"; the Results Interface File's own
additions all do (RD*/RV*/RB*/RSUM*). ``TDRESREF`` (result-case names) is
the one text record that belongs to the results side.

Comment lines attached to text records are not preserved: the reader
collapses a record's text words into one string, so CODNAM/CODTXT are
re-derived for the single name line actually emitted — a self-consistent
record beats one whose codes promise comment lines that are not there.
"""

from __future__ import annotations

import pathlib
from typing import TextIO

from .sin_reader import SinFile, SuperElementSpec, open_sin
from .sin_to_sif import _format_record

#: Record-name prefixes the Results Interface File adds on top of the input
#: deck. Everything else in a SIN is the input deck itself.
_RESULT_PREFIXES = ("RB", "RD", "RS", "RV")

#: Result-side records that do not follow the R-prefix convention.
_RESULT_TYPES = {"TDRESREF"}

#: Emitted first, in this order, when present — the header banner an input
#: file leads with. Everything else keeps the SIN's own on-disk block order.
#: IDENT before DATE: an input file's banner opens with IDENT, then DATE.
_HEADER_TYPES = ("IDENT", "DATE", "TEXT", "TDSUPNAM", "UNITS")

#: DNV's fixed line width for the DATE record's banner text (NBYTE in the
#: record head; [89-7012]'s DATE is always four 72-character lines).
_DATE_LINE_WIDTH = 72

#: The 4-byte word that leads every one of DATE's banner lines in the SIN's own encoding of the
#: record (confirmed against a real SESTRA file: present ahead of each of the four lines, never
#: inside one). Not part of the text -- a generic text-record decode that knows nothing of this
#: per-line convention (``SinFile.iter_text_records``, written for the single-string TD* layout)
#: hands the whole blob back with these words still embedded in it.
_DATE_LINE_MARKER = "\x13H\x00\x00"

#: Records whose LOGICAL first field is NFIELD, per the manual — for most
#: records the SIN's NFIELD word is a storage prefix the iterator strips,
#: but these carry it as part of the record proper and readers (adapy's own
#: design-model reader included) parse the fields after it.
_NFIELD_FIRST = frozenset({"GSETMEMB", "UNITS", "HIERARCH"})


def _has_logical_nfield(name: str) -> bool:
    # The structure-concept family (SCONCEPT / SCONMESH / SCONPLIS / …) is
    # NFIELD-first throughout its section of the manual.
    return name in _NFIELD_FIRST or name.startswith("SCON")


def is_result_record(name: str) -> bool:
    return name in _RESULT_TYPES or any(name.startswith(p) for p in _RESULT_PREFIXES)


def _is_text_type(name: str) -> bool:
    return name == "DATE" or name == "TEXT" or name == "TSLAYER" or name.startswith("TD")


def _date_lines(text: str) -> list[str]:
    """Split a DATE record's decoded banner text into Sesam's fixed 72-character lines.

    The SIN packs DATE's four banner lines (``DATE:``/``TIME:``, ``PROGRAM:``/``VERSION:``,
    ``COMPUTER:``/``INSTALLATION:``, ``USER:``/``ACCOUNT:``) back to back, each led by
    :data:`_DATE_LINE_MARKER` rather than by a stored line break; splitting on that marker is
    what recovers the real lines. A blind rewrap at 72 characters instead -- as an earlier
    version of this function did, after only dropping non-printable bytes -- leaves the marker's
    printable byte (an ASCII "H") IN the text: a stray "H" opens every line but the first, and
    every following line's columns are off by the marker's width. Each recovered line already
    carries its own leading 8 blanks (part of the line itself, as SESTRA writes it) and is at
    most 72 characters; the trailing one may be shorter than that (the whole blob is ``rstrip``-ed
    only at its very end by :meth:`SinFile.iter_text_records`, so only the LAST line ever loses
    trailing padding) -- callers write every line verbatim, with no re-indent.
    """
    parts = text.split(_DATE_LINE_MARKER)
    if len(parts) > 1:
        # The marker leads every line, including the first, so splitting on it leaves one
        # leading empty part ahead of line 1.
        return parts[1:] or [""]
    # No marker found: a SIN whose DATE banner is not encoded this way. Fall back to a blind
    # rewrap, at least keeping the record column-correct, after dropping whatever is not
    # printable ASCII (a marker's own non-printable bytes, had this file had one, would
    # otherwise end up in the text; a printable byte sequence such as a username is kept).
    clean = "".join(ch for ch in text if ch.isprintable() and ord(ch) < 128)
    lines = [clean[i : i + _DATE_LINE_WIDTH] for i in range(0, len(clean), _DATE_LINE_WIDTH)]
    return lines or [""]


def _write_text_records(sin: SinFile, name: str, out: TextIO) -> None:
    date_written = False
    for prefix, text in sin.iter_text_records(name):
        if name == "DATE":
            if date_written:
                # One banner is enough; a stray second DATE record (seen on a
                # real SESTRA file) would otherwise land ahead of IDENT and
                # confuse a column-strict reader.
                continue
            date_written = True
            lines = _date_lines(text)
            type_ = float(prefix[0]) if len(prefix) >= 1 else 1.0
            subtype = float(prefix[1]) if len(prefix) >= 2 else 0.0
            # DATE's head is TYPE SUBTYPE NRECS NBYTE — no NFIELD word (that
            # SIN storage convention does not apply to DATE), and NRECS is
            # the real number of lines written, not hard-coded to one.
            head = (type_, subtype, float(len(lines)), float(_DATE_LINE_WIDTH))
            out.write(_format_record(name, head))
            for text_line in lines:
                # Verbatim: each line already carries its own leading 8 blanks (see
                # `_date_lines`), so indenting here again would double it.
                out.write(f"{text_line}\n")
            continue
        if not text or len(prefix) != 3:
            # No text payload decoded — emit the numeric fields as-is rather
            # than invent an empty name line the reader would mis-consume.
            row = (float(len(prefix) + 1), *prefix)
            out.write(_format_record(name, row))
            continue
        # TD*: NFIELD ID CODNAM CODTXT + name (+ comment lines). CODNAM
        # re-derived for the emitted name; comments are dropped, so
        # CODTXT says none.
        codnam = 100.0 + float(len(text))
        head = (4.0, float(prefix[0]), codnam, 0.0)
        out.write(_format_record(name, head))
        out.write(f"        {text}\n")


def _consistent_records(name: str, records):
    """``records`` of the type block ``name``, without the stale ones.

    A BNBCD record is ``NODENO NDOF code...``, so its width is 2 + NDOF. A pointer table can end
    in a stale slot that points into another type's records (an element load, in a SESTRA file
    that was rewritten after its analysis); read as a BNBCD it is a bogus support on a real node,
    which then contradicts that node's own record. Such a record is dropped and reported.
    """
    if name != "BNBCD":
        yield from records
        return
    dropped = 0
    for record in records:
        if len(record) >= 2 and len(record) == 2 + int(record[1]):
            yield record
        else:
            dropped += 1
    if dropped:
        from ada.fem.formats import conversion_report

        conversion_report.current().omitted(
            "sin reader",
            "BNBCD",
            f"{dropped} record(s)",
            "records of the wrong width for a boundary condition, from a stale pointer in the SIN; not written",
        )


def write_fem(sin: SinFile, out: TextIO, omit: frozenset[str] = frozenset()) -> dict[str, int]:
    """Stream the input deck of ``sin`` as Input Interface File text.

    ``omit``: record types left out (a deck written only to be read back, of records the reader
    has no card for). Returns ``{type: records}`` for those the SIN holds.
    """

    omitted = {n: int((b.pointer_table > 0).sum()) for n, b in sin.type_blocks.items() if n in omit}
    names = [n for n in sin.type_blocks if not is_result_record(n) and n not in omit]
    ordered = [n for n in _HEADER_TYPES if n in names]
    ordered += [n for n in names if n not in _HEADER_TYPES]

    if "IDENT" not in sin.type_blocks:
        # An input file leads with IDENT; a SIN without one (some solvers'
        # output) still needs the banner for downstream readers. Same
        # top-level values sin_to_sif emits: superelement level 1, type 1,
        # 3D analysis. Fixed Sesam columns (A8 + 4x16): "IDENT" padded to 8,
        # then four 16-wide fields — matches sin_to_sif's own header line.
        out.write("IDENT     1.00000000E+00  1.00000000E+00  3.00000000E+00  0.00000000E+00\n")

    for name in ordered:
        if _is_text_type(name):
            _write_text_records(sin, name, out)
            continue
        nfield_first = _has_logical_nfield(name)
        for record in _consistent_records(name, sin.iter_records(name)):
            if nfield_first:
                record = (float(len(record) + 1), *record)
            out.write(_format_record(name, record))

    # The input file's terminator. Not a type block in the SIN (NORSAM has its
    # own control records), so it is emitted rather than copied. Fixed Sesam
    # columns, as the synthesised IDENT line above.
    out.write("IEND      0.00000000E+00  0.00000000E+00  0.00000000E+00  0.00000000E+00\n")
    return omitted


def export_fem_from_sin(
    sin_path: str | pathlib.Path,
    fem_path: str | pathlib.Path | None = None,
    *,
    super_element: SuperElementSpec | None = None,
) -> pathlib.Path:
    """Materialise the FEM (input-deck) file embedded in ``sin_path``.

    Default output sits next to the SIN as ``<stem>.FEM``.

    ``super_element``: on a superelement assembly SIN, whose input deck to
    write (see :func:`~.sin_reader.open_sin`).
    """

    sin_path = pathlib.Path(sin_path)
    out = pathlib.Path(fem_path) if fem_path is not None else sin_path.with_suffix(".FEM")
    with open_sin(sin_path, super_element=super_element) as sin, open(out, "w", encoding="ascii", newline="\n") as f:
        write_fem(sin, f)
    return out


def _write_deck(sin_path, deck: pathlib.Path, super_element, omit: frozenset[str]) -> dict[str, int]:
    """:func:`write_fem` to a file. A function of its own so that the SIN's pointer tables, 8 bytes
    a record, are gone when it returns, and not held while the deck is read."""
    with open_sin(sin_path, super_element=super_element) as sin, open(deck, "w", encoding="ascii", newline="\n") as f:
        return write_fem(sin, f, omit=omit)


def read_deck_from_sin(sin_path: str | pathlib.Path, workdir: str | pathlib.Path, fem_name: str, *, super_element=None):
    """The input deck of ``sin_path`` read as an adapy Assembly, through a deck in ``workdir``.

    The deck leaves out the load records the reader has no card for (``read.stream.UNREAD_CARDS``):
    on a loaded SESTRA file that can be nine tenths of it, which would be formatted, written and
    re-parsed only to be dropped. Their counts go to the reader, so the report still names them.
    """
    from ada.fem.formats.sesam.read.reader import read_fem
    from ada.fem.formats.sesam.read.stream import UNREAD_CARDS

    deck = pathlib.Path(workdir) / "deck.FEM"
    unread = _write_deck(sin_path, deck, super_element, UNREAD_CARDS)
    return read_fem(deck, fem_name, unread=unread)


def export_fem_text(sin_path: str | pathlib.Path, *, super_element: SuperElementSpec | None = None) -> str:
    """The FEM text for ``sin_path``, in memory (``super_element``: see
    :func:`export_fem_from_sin`)."""

    from io import StringIO

    buf = StringIO()
    with open_sin(sin_path, super_element=super_element) as sin:
        write_fem(sin, buf)
    return buf.getvalue()


__all__ = ["export_fem_from_sin", "export_fem_text", "read_deck_from_sin", "write_fem", "is_result_record"]
