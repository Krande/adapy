"""Sesam's own fixed-column layout (DNV [89-7012]: an 8-wide name/blank
field, then up to four 16-wide numeric fields) for the text ``_format_record``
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

import numpy as np
import pytest

from ada.fem.formats.sesam.read.deck_records import _fields
from ada.fem.formats.sesam.results.sin_to_sif import _format_record
from ada.fem.formats.sesam.write.write_utils import format_data

#: One name/blank field (8) followed by one to four 16-wide numeric fields.
_FIXED_COLUMNS_RE = re.compile(r"^.{8}(.{16}){1,4}$")


def test_record_lines_keep_the_fixed_sesam_columns():
    """A record with a negative value and more than four fields (so it needs
    a continuation line) is the case the old writer got wrong: a hard-coded
    ``"  {v:14.8E}"`` made a negative value 17 characters wide (one too many,
    the sign eating into the next field's space) and indented continuations
    by 10 rather than 8, shifting every field two columns further still."""
    values = (12.0, -3.5, 7.0, 100.25, -0.0001, 42.0)
    lines = _format_record("GCOORD", values).splitlines()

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
    (line,) = _format_record("BGUNIVEC", (-9.80665,)).splitlines()
    assert len(line) == 8 + 16
    assert line[:8] == "BGUNIVEC"
    assert _fields(line) == [-9.80665]


def test_continuation_lines_are_blank_for_eight_columns():
    """The continuation indent is 8 (the same width as the name field on the
    header line), not 10 — the previous writer's extra two columns shifted
    every continuation field out of alignment with the header line above it."""
    lines = _format_record("GELMNT1", (1.0, 2.0, 3.0, 4.0, 5.0)).splitlines()
    assert len(lines) == 2
    assert lines[1][:8] == " " * 8


@pytest.mark.parametrize("n", range(1, 11))
def test_a_record_is_what_the_writers_field_formatter_makes_of_its_numbers(n):
    """Any float32 there is, the zeros, the smallest and largest and those that are no number included."""
    special = [0.0, -0.0, 1.4e-45, -1.4e-45, 3.4028235e38, -3.4028235e38, np.nan, np.inf, -np.inf, 9.999999995e9]
    rng = np.random.default_rng(n)
    bits = rng.integers(0, 2**32, size=4000 * n, dtype=np.uint32).view(np.float32)
    pool = np.concatenate([bits, rng.choice(np.array(special, dtype=np.float32), size=200 * n)])
    for record in rng.permutation(pool).reshape(-1, n).tolist():
        rows = ["".join(format_data(v) for v in record[i : i + 4]) for i in range(0, n, 4)]
        assert _format_record("GCOORD", tuple(record)) == "GCOORD  " + "\n        ".join(rows) + "\n"
