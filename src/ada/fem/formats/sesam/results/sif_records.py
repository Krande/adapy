"""A SIF text file's load, support and summary records, as an open SIN gives them.

:func:`~.statics.read_statics` reads a SIN's records through ``type_blocks``, ``iter_records`` and
``gather_ragged_records``. A SIF holds the same records as text; :class:`SifRecords` gives them the same way, so that
there is one reader for both.
"""

from __future__ import annotations

import pathlib
from collections.abc import Iterator

import numpy as np

from .sif_index import SifStepIndex

#: What is parsed: the load and boundary condition records, the mass matrices, the properties a mass is made of, the
#: result descriptions and sums, and the names. The mesh is the SIF reader's.
_WANTED_FIRST = ("B", "MG", "RD", "RS", "RB")
_WANTED = frozenset({"RVNODREA", "MISOSEL", "MORSMEL", "GELTH", "GBEAMG", "TDLOAD", "TDRESREF"})
#: The descriptions of result points and stresses: long, and of no use here.
_SKIPPED = frozenset({"RDPOINTS", "RDSTRESS", "RDIELCOR", "RDFORCES"})


def _wanted(name: str) -> bool:
    return name in _WANTED or (name.startswith(_WANTED_FIRST) and name not in _SKIPPED)


def _fields(line: str) -> list[float]:
    return [float(line[i : i + 16]) for i in range(8, len(line.rstrip()), 16) if line[i : i + 16].strip()]


class SifRecords:
    """The records of the SIF at ``path`` that every result case shares, less the mesh and the result tables.

    ``index``: the file's byte index; the result tables it lists are not read. A record that starts with its own
    length (``R*``) comes without it, and the control record at the head of a result table is left out, as in a SIN.
    """

    def __init__(self, path: pathlib.Path, index: SifStepIndex) -> None:
        self._numeric: dict[str, list[list[float]]] = {}
        self._text: dict[str, list[tuple[tuple[float, ...], str]]] = {}
        name, values, lines_of_text = "", [], []
        for line in [*_lines(path, index.header_ranges()), "IEND"]:
            if line[:1] in (" ", ""):
                if not name:
                    continue
                if name.startswith("TD"):
                    lines_of_text.append(line.strip())
                else:
                    values.extend(_fields(line))
                continue
            if name:
                self._add(name, values, lines_of_text)
            name = line[:8].strip()
            name = name if _wanted(name) else ""
            values, lines_of_text = (_fields(line) if name else []), []

    def _add(self, name: str, values: list[float], text: list[str]) -> None:
        if name.startswith("TD"):
            self._text.setdefault(name, []).append((tuple(values[1:]), text[0] if text else ""))
        elif name.startswith("R"):
            if values and values[0] > 0:
                self._numeric.setdefault(name, []).append(values[1 : int(values[0])])
        else:
            self._numeric.setdefault(name, []).append(values)

    @property
    def type_blocks(self) -> dict:
        return {**self._numeric, **self._text}

    def iter_records(self, name: str) -> Iterator[tuple[float, ...]]:
        for record in self._numeric.get(name, ()):
            yield tuple(record)

    def iter_text_records(self, name: str) -> Iterator[tuple[tuple[float, ...], str]]:
        yield from self._text.get(name, ())

    def gather_ragged_records(self, name: str) -> tuple[np.ndarray, np.ndarray] | None:
        records = self._numeric.get(name)
        if records is None:
            return None
        return np.array([len(r) for r in records], dtype=np.int64), np.array([v for r in records for v in r])

    def gather_keyed_records(self, name: str, key: tuple[int, ...]) -> tuple[np.ndarray, np.ndarray] | None:
        """As :meth:`gather_ragged_records`: a text file has every record of a key in a place of its own."""
        return self.gather_ragged_records(name)


def _lines(path: pathlib.Path, ranges: list[tuple[int, int]]) -> Iterator[str]:
    """The text lines in the byte ``ranges`` of the file, which start and end at line ends."""
    with open(path, "rb") as f:
        for start, end in ranges:
            f.seek(start)
            left = end - start
            while left > 0:
                line = f.readline(left)
                if not line:
                    break
                left -= len(line)
                yield line.decode("latin-1").rstrip("\r\n")


__all__ = ["SifRecords"]
