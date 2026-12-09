"""A 1-D type's pointer table read on both table bases.

The reader asks for one slot past the dimension of a 1-D table: a 1-based table (slot 0 a zero
sentinel) keeps its last record in slot N. On a 0-based table slot N is the word after the table,
and a stale word there that points at another type's record passed the NFIELD check and was read
as one more record of this type -- for RDRESREF, RDSTRESS, RDIELCOR and every other 1-D type, not
only RDRESCMB, which had a guard of its own.

Fixtures: a deck written by ``sin_writer`` (1-based tables), and the same deck with one table
rewritten 0-based in place: ``[0, p1..pN]`` and ``[p1..pN, stale]`` are the same length.
"""

from __future__ import annotations

import struct

import pytest

from ada.fem.formats.sesam.results.sin_reader import SLOT_STRIDE, open_sin
from ada.fem.formats.sesam.results.sin_writer import SinDeck, write_sin

STRESS = [[1.0, 10.0, 2.0], [2.0, 20.0, 2.0], [3.0, 30.0, 2.0]]
OTHER = [[7.0, 70.0, 7.0, 7.0]]


def _deck(tmp_path):
    deck = SinDeck()
    deck.add_many("RDSTRESS", STRESS)
    deck.add_many("RDIELCOR", OTHER)
    return write_sin(deck, tmp_path / "one_based.SIN")


def _records(path, name):
    return [list(map(float, r)) for r in open_sin(path).iter_records(name)]


def _rewrite_zero_based(src, dst, name: str, stale_from: str):
    """``src`` with ``name``'s table made 0-based, its slot N a live pointer into ``stale_from``."""
    sin = open_sin(src)
    block, other = sin.type_blocks[name], sin.type_blocks[stale_from]
    ptrs = [int(p) for p in block.pointer_table]
    assert ptrs[0] == 0 and len(ptrs) == len(STRESS) + 1, "the writer's table is 1-based"
    data = bytearray(src.read_bytes())
    table = [*ptrs[1:], int(other.pointer_table[1])]  # the stale word: another type's record
    for i, p in enumerate(table):
        data[block.pointer_table_offset + i * SLOT_STRIDE : block.pointer_table_offset + (i + 1) * SLOT_STRIDE] = (
            struct.pack("<II", 0, p)
        )
    dst.write_bytes(bytes(data))
    return dst


def test_a_one_based_table_keeps_its_last_record(tmp_path):
    assert _records(_deck(tmp_path), "RDSTRESS") == STRESS


def test_a_zero_based_table_does_not_read_the_word_after_it(tmp_path):
    path = _rewrite_zero_based(_deck(tmp_path), tmp_path / "zero_based.SIN", "RDSTRESS", "RDIELCOR")
    got = _records(path, "RDSTRESS")
    assert got == STRESS, "no RDIELCOR record read as a fourth RDSTRESS"


@pytest.mark.parametrize("native", [True, False], ids=["native-kernels", "python"])
def test_both_read_paths_agree(tmp_path, monkeypatch, native):
    from ada.fem.results import sin_native

    if not native:
        monkeypatch.setattr(sin_native, "buffer", lambda source: None)
    path = _rewrite_zero_based(_deck(tmp_path), tmp_path / "zero_based.SIN", "RDSTRESS", "RDIELCOR")
    assert _records(path, "RDSTRESS") == STRESS
    assert _records(path, "RDIELCOR") == OTHER
