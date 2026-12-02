"""Sesam's own fixed-column layout (DNV [89-7012]: an 8-wide name/blank
field, then up to four 16-wide numeric fields) for the text ``_format_record_line``
helper shared by the SIN-to-SIF and SIN-to-FEM (Results export) writers.

A column-strict reader (Xtract, GeniE) depends on every field landing on its
16-character boundary. adapy's own readers (:class:`SifReader`,
``read_deck_records``) are free-format — they split on runs of whitespace —
so they would happily read a misaligned deck back and hide the bug; these
tests therefore parse with the *same* fixed-width slicing the manual
specifies, not with adapy's tolerant reader.
"""

from __future__ import annotations

import re

from ada.fem.formats.sesam.read.deck_records import _fields
from ada.fem.formats.sesam.results.sin_to_sif import _format_record_line

#: One name/blank field (8) followed by one to four 16-wide numeric fields.
_FIXED_COLUMNS_RE = re.compile(r"^.{8}(.{16}){1,4}$")


def test_record_lines_keep_the_fixed_sesam_columns():
    """A record with a negative value and more than four fields (so it needs
    a continuation line) is the case the old writer got wrong: a hard-coded
    ``"  {v:14.8E}"`` made a negative value 17 characters wide (one too many,
    the sign eating into the next field's space) and indented continuations
    by 10 rather than 8, shifting every field two columns further still."""
    values = (12.0, -3.5, 7.0, 100.25, -0.0001, 42.0)
    lines = list(_format_record_line("GCOORD", values))

    assert len(lines) == 2, "six values split 4 + 2 across a continuation line"
    for line in lines:
        assert line.isascii()
        assert _FIXED_COLUMNS_RE.match(line), f"not on fixed 8+16 columns: {line!r}"

    # Column-strict parse (slice at fixed offsets, like Xtract) must recover
    # every value exactly — not just whatever adapy's tolerant whitespace
    # split happens to find.
    recovered = _fields(lines[0]) + _fields(lines[1])
    assert recovered == list(values)


def test_a_single_negative_value_does_not_shift_the_name_field():
    """Even the simplest case: one field, negative, still measures 16 wide so
    a second record's name stays on column 1 of the next line."""
    (line,) = _format_record_line("BGUNIVEC", (-9.80665,))
    assert len(line) == 8 + 16
    assert line[:8] == "BGUNIVEC"
    assert _fields(line) == [-9.80665]


def test_continuation_lines_are_blank_for_eight_columns():
    """The continuation indent is 8 (the same width as the name field on the
    header line), not 10 — the previous writer's extra two columns shifted
    every continuation field out of alignment with the header line above it."""
    lines = list(_format_record_line("GELMNT1", (1.0, 2.0, 3.0, 4.0, 5.0)))
    assert len(lines) == 2
    assert lines[1][:8] == " " * 8
