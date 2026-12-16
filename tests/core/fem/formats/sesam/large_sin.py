"""A large generated SIN result deck, written straight from numpy arrays.

:mod:`ada.fem.formats.sesam.results.sin_writer` builds a deck record by record,
which is right for small, detailed decks but far too slow for one of millions of
records. This writes the same layout (see ``SIN_FORMAT.md``) for a flat plate of
four-node shells with displacements and stresses for ``n_cases`` result cases --
and, like a solver, writes the result records case by case with every result
type side by side, so each result table's records span the whole result area.
"""

from __future__ import annotations

import pathlib
import struct
from dataclasses import dataclass

import numpy as np

from ada.fem.formats.sesam.results.sin_reader import PREAMBLE
from ada.fem.formats.sesam.results.sin_writer import _text_record_bytes

_SLOT = 8
_HEADER_AREA = 4096
_TYPE_FLAGS = {"GNODE": 31, "GELMNT1": 31, "RDPOINTS": 2, "RVNODDIS": 2, "RVSTRESS": 2}
QUAD = 24
QUAD_NSP = 10


@dataclass
class LargeDeck:
    path: pathlib.Path
    n_nodes: int
    n_elements: int
    n_cases: int

    @property
    def result_slots(self) -> int:
        """Pointer-table slots of the two result tables."""
        return (self.n_nodes + self.n_elements) * self.n_cases


def _slot(value: int) -> bytes:
    return struct.pack("<II", 0, int(value) & 0xFFFFFFFF)


def _records(words: np.ndarray) -> np.ndarray:
    """Rows of data words as records: NFIELD first, padded to an even word count."""
    n, w = words.shape
    nfield = w + 1
    out = np.zeros((n, nfield + (nfield & 1)), dtype=np.float32)
    out[:, 0] = nfield
    out[:, 1:nfield] = words
    return out


def _block_head(name: str, offset: int, n: int, nfield: int) -> tuple[bytes, int]:
    dims = (1, n) if _TYPE_FLAGS.get(name) == 2 else (n,)
    pointer_table = offset + 4 + 8 + (4 + 2 * len(dims)) * _SLOT
    head = struct.pack("<I", PREAMBLE) + name.ljust(8).encode("ascii")
    head += _slot(0) + _slot(nfield) + _slot(_TYPE_FLAGS.get(name, 21)) + _slot((pointer_table + 4) // _SLOT)
    for d in dims:
        head += _slot(d) + _slot(d)
    return head, pointer_table


def _pointer_table(pointers: np.ndarray) -> bytes:
    table = np.zeros((pointers.size + 1, 2), dtype=np.uint32)
    table[1:, 1] = pointers
    return table.tobytes()


def _pad(body: bytes) -> bytes:
    return body + b"\x00" * ((-len(body)) % _SLOT)


def write_large_deck(path: pathlib.Path, *, nx: int, ny: int, n_cases: int, seed: int = 1) -> LargeDeck:
    """A plate of ``nx`` x ``ny`` shells with ``n_cases`` displacement and stress cases."""
    n_nodes, n_elems = (nx + 1) * (ny + 1), nx * ny
    node_ids = np.arange(1, n_nodes + 1, dtype=np.float64)
    i, j = np.divmod(np.arange(n_nodes), ny + 1)
    e = np.arange(n_elems)
    ei, ej = np.divmod(e, ny)
    a = 1 + ei * (ny + 1) + ej
    elem_ids = e + 1.0
    gelref = np.zeros((n_elems, 12))
    gelref[:, 0], gelref[:, 1], gelref[:, 8] = elem_ids, 1, 1
    point = [1, 0, QUAD, QUAD, QUAD_NSP, 20303, 1, 0]
    for k in range(QUAD_NSP):
        point += [k + 1, 0.1 * (k % 5), 0.05 * (k % 2), -0.5 if k < QUAD_NSP // 2 else 0.5, -1]
    point = point[:-1] + [1, 0, 0, 0, 1, 0, 0, 0, 1]
    rdpoints = np.tile(np.asarray(point, dtype=np.float64), (n_elems, 1))
    rdpoints[:, 1] = elem_ids
    static = {
        "GNODE": np.c_[node_ids, node_ids, np.full(n_nodes, 6), np.full(n_nodes, 123456)],
        "GCOORD": np.c_[node_ids, i * 1.0, j * 0.8, np.zeros(n_nodes)],
        "GELMNT1": np.c_[
            elem_ids, elem_ids, np.full(n_elems, QUAD), np.zeros(n_elems), a, a + ny + 1, a + ny + 2, a + 1
        ],
        "GELREF1": gelref,
        "GELTH": np.array([[1, 0.012, 0]]),
        "MISOSEL": np.array([[1, 2.1e11, 0.3, 7850.0, 0.03, 1.2e-5, 1, 3.55e8]]),
        "RDPOINTS": rdpoints,
        "RDSTRESS": np.array([[QUAD, 3, 1, 2, 4]]),
        "RDIELCOR": np.array([[QUAD, 0, -1, 1, -1, 0, 1, -1, 0, 1]]),
        "RDRESREF": np.array([[b, b, 1, 0, 0, 1, 10, 1, 0] for b in range(1, n_cases + 1)], dtype=np.float64),
    }
    texts = {
        "TDMATER": [((1.0, 105.0, 0.0), "steel")],
        "TDRESREF": [((float(b), 100.0 + len(f"lc{b}"), 0.0), f"lc{b}") for b in range(1, n_cases + 1)],
    }
    # Data words per record: IRES, node/element, two header words, then the values.
    result_words = {"RVNODDIS": 4 + 6, "RVSTRESS": 4 + 3 * QUAD_NSP}
    result_rows = {"RVNODDIS": n_nodes, "RVSTRESS": n_elems}
    n_blocks = len(static) + len(texts) + len(result_words)

    ptab_offset = _HEADER_AREA
    ptab_size = 12 + (6 + 1 + n_blocks) * _SLOT
    offset = ptab_offset + ptab_size + (-(ptab_offset + ptab_size)) % _SLOT
    bodies: list[bytes] = []
    block_offsets: list[int] = []

    def add(body: bytes) -> None:
        nonlocal offset
        block_offsets.append(offset)
        bodies.append(body)
        offset += len(body)

    for name, rows in static.items():
        recs = _records(rows)
        head, table = _block_head(name, offset, len(recs), rows.shape[1] + 1)
        first = table + (len(recs) + 1) * _SLOT
        pointers = first // 4 + 1 + np.arange(len(recs)) * recs.shape[1]
        add(_pad(head + _pointer_table(pointers) + recs.tobytes()))
    for name, rows in texts.items():
        recs = [_text_record_bytes(prefix, text) for prefix, text in rows]
        head, table = _block_head(name, offset, len(recs), 5)
        cursor, pointers = table + (len(recs) + 1) * _SLOT, []
        for rec in recs:
            pointers.append(cursor // 4 + 1)
            cursor += len(rec)
        add(_pad(head + _pointer_table(np.asarray(pointers)) + b"".join(recs)))

    # The result tables' headers and pointer tables, then the result area.
    record_bytes = {name: _records(np.zeros((1, w))).nbytes for name, w in result_words.items()}
    case_bytes = sum(record_bytes[n] * result_rows[n] for n in result_words)
    heads = []
    for name, w in result_words.items():
        n = result_rows[name] * n_cases
        head, _ = _block_head(name, offset, n, w + 1)
        heads.append(head)
        size = len(head) + (n + 1) * _SLOT
        block_offsets.append(offset)
        offset += size + (-size) % _SLOT
    result_area = offset
    tables = []
    before = 0
    for name in result_words:
        starts = result_area + np.arange(n_cases)[:, None] * case_bytes + before
        starts = starts + np.arange(result_rows[name])[None, :] * record_bytes[name]
        tables.append(starts.ravel() // 4 + 1)
        before += record_bytes[name] * result_rows[name]

    header = struct.pack("<I", PREAMBLE) + b"NORSAM  " + struct.pack("<4I", 7, 0, 1, 2)
    header += b"\x00" * (32 - len(header))
    results = struct.pack("<I", PREAMBLE) + b"RESULTS " + struct.pack("<5I", 5, 1, ptab_offset // _SLOT + 1, 0, 0)
    header += results + b"\x00" * (32 - len(results))
    header += struct.pack("<I", PREAMBLE) + b"IEND    " + struct.pack("<5I", 5, 0, 0, 0, 0)
    header += b"\x00" * (_HEADER_AREA - len(header))
    ptab = struct.pack("<I", PREAMBLE) + b"PTAB    "
    ptab += _slot(0) + _slot(5) + _slot(0) + _slot((ptab_offset + 12 + 6 * _SLOT + 4) // _SLOT)
    ptab += _slot(n_blocks) + _slot(n_blocks)
    ptab += _slot(1) + b"".join(_slot(off // _SLOT + 1) for off in block_offsets)

    rng = np.random.default_rng(seed)
    path = pathlib.Path(path)
    with open(path, "wb") as fh:
        fh.write(header)
        fh.write(_pad(ptab))
        for body in bodies:
            fh.write(body)
        for head, table in zip(heads, tables):
            fh.write(_pad(head + _pointer_table(table)))
        assert fh.tell() == result_area
        for case in range(1, n_cases + 1):
            for name, w in result_words.items():
                rows = result_rows[name]
                words = (rng.standard_normal((rows, w)) * 1e-3).astype(np.float32)
                words[:, 0] = case
                words[:, 1] = np.arange(1, rows + 1)
                words[:, 2:4] = (6, 0) if name == "RVNODDIS" else (1, QUAD)
                fh.write(_records(words).tobytes())
    return LargeDeck(path=path, n_nodes=n_nodes, n_elements=n_elems, n_cases=n_cases)
