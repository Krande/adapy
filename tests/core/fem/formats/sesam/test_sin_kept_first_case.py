"""The first case a ranged SIN open keeps (``prefetch_case="first"``) is the lowest case word of
each result table, also when a step of the pointer pass holds a record with no first word."""

from __future__ import annotations

import numpy as np

from ada.fem.formats.sesam.results import sin_reader
from ada.fem.formats.sesam.results.byte_source import FileRangeSource, PagedByteSource
from ada.fem.formats.sesam.results.sin_reader import _BlockHeader, _read_pointer_tables


def _table_file(path) -> int:
    """A 1-based, 5-slot result table at word 0 and its records, laid out so that, two slots
    a step, the first step keeps case 5 and the second holds case 3 beside a record at the
    file's very end: its NFIELD is in the file, its first word is not (NaN to the pass)."""
    words = np.zeros(20, dtype=np.float32)
    u32 = words.view(np.uint32)
    pointers = [11, 14, 17, 20]  # slots 1..4; slot 0 is the 1-based sentinel
    for slot, p in enumerate(pointers, start=1):
        u32[2 * slot + 1] = p
    for p, case in zip(pointers[:3], (5, 9, 3)):
        words[p - 1] = 3.0  # NFIELD: two data words follow
        words[p] = case
        words[p + 1] = 0.5
    words[19] = 3.0  # the last record's NFIELD; its data would be past the end
    path.write_bytes(words.tobytes())
    return len(pointers) + 1


def test_a_lower_case_beside_a_record_with_no_first_word_is_kept(tmp_path, monkeypatch):
    path = tmp_path / "table.bin"
    n_slots = _table_file(path)
    monkeypatch.setattr(sin_reader, "_PTR_FINE_SLOTS", 2)
    header = _BlockHeader(
        preamble_offset=0,
        name="RVNODDIS",
        nfield=0,
        type_flag=1,
        ptr_table_word=0,
        ndim=1,
        dims=(n_slots,),
        capacity=(n_slots,),
        pointer_table_offset=0,
        read_cap=n_slots,
    )
    source = PagedByteSource(FileRangeSource(str(path)), page_bits=12)
    try:
        (block,) = _read_pointer_tables(source, [header], prefetch_case="first")
    finally:
        source.close()
    word, slots, n_data, data = block._case_cache
    assert word == 3
    assert slots.tolist() == [3] and n_data.tolist() == [2] and data.tolist() == [3.0, 0.5]
