"""One STEP assembly out of several files OCCT wrote, so that it never holds the whole model.

OCCT's document and its entities take about 1 MB for a beam with a bend, eight times the text, and all of it is
kept until the file is written. It gives that back afterwards: a model written a part at a time needs the memory
of one part. The parts are joined as text: their entities are numbered on, and the root assembly, which is the
first ten entities of each of these files, is stated once and lists the placements of all of them.

OCCT breaks its lines at some 72 characters, between any two tokens and inside long strings, so nothing here goes
by lines: a statement ends at a semicolon outside a string, and white space outside a string means nothing.
"""

from __future__ import annotations

import pathlib
import re

from ada.config import logger

_CHUNK = 4 << 20
_ROOT = 10  # entities 1 to 10 are the root assembly, the last of them its representation
_STRING = rb"'[^']*'"  # a quote in a string is written twice, which makes it two strings side by side
_DATA = re.compile(rb"(?:[^';]*(?:%s[^';]*)*;)*?\s*DATA\s*;" % _STRING)
_STATEMENT = re.compile(rb"\s*#(\d+)\s*=([^';]*(?:%s[^';]*)*);" % _STRING)
_SPACE = re.compile(rb"(%s)|\s+" % _STRING)
_ROOT_REPRESENTATION = re.compile(rb"SHAPE_REPRESENTATION\((?:%s)+,\((#\d+(?:,#\d+)*)\),(#\d+)\)" % _STRING)
_REFERENCE = re.compile(rb"%s|#(\d+)" % _STRING)
_END = re.compile(rb"ENDSEC\s*;\s*END-ISO-10303-21\s*;\s*\Z")
_TAIL = 256  # what is kept back, for the end of the file to be found in one piece


class JoinedStepParts:
    """Files of OCCT's STEP writer, all with the same root assembly, unit and schema, joined in ``path``."""

    def __init__(self, path: pathlib.Path):
        self.path = path
        self._last_id = 0
        self._placements: list[bytes] = []
        self._context = b""

    def add(self, part: pathlib.Path) -> bool:
        """Join ``part`` on. False, with nothing done, when it is the first and its root assembly is not laid out as
        expected. A later one like that is joined on as an assembly of its own, beside the first: the parts before
        it cannot be written again, and no solid is lost by it."""
        with open(part, "rb") as source:
            start, statements, placements, context, text = _read_root(source)
            offset = self._last_id
            if not context and not offset:
                return False
            with open(self.path, "ab") as out:
                if not offset:
                    self._context = context
                    out.write(start + b"\n" + b"".join(statements))
                if context:
                    self._placements += [self._moved(p, offset) for p in placements]
                    self._copy(text, source, out, offset, _ROOT)
                else:
                    logger.warning("OCCT laid a part of the STEP file out in another way: it gets a root of its own")
                    self._copy(b"".join(statements) + text, source, out, offset, 0)
        return True

    def close(self) -> None:
        lines = [b",".join(self._placements[i : i + 8]) for i in range(0, len(self._placements), 8)]
        with open(self.path, "ab") as out:
            out.write(b"\n#%d = SHAPE_REPRESENTATION('',(" % _ROOT + b",\n    ".join(lines))
            out.write(b"),%s);\nENDSEC;\nEND-ISO-10303-21;\n" % self._context)

    def _copy(self, text: bytes, source, out, offset: int, kept: int) -> None:
        """Write ``text`` and the rest of ``source`` but its end, the ids above ``kept`` moved on by ``offset``."""
        more = b" "
        while more:
            more = source.read(_CHUNK)
            text += more
            if more:
                cut = _last_statement_end(text, len(text) - _TAIL)
            else:
                end = _END.search(text, max(0, len(text) - _TAIL))
                if end is None:
                    raise RuntimeError("OCCT wrote a STEP file without an end")
                cut = end.start()
            piece, text = text[:cut], text[cut:]
            out.write(self._moved(piece, offset, kept))

    def _moved(self, text: bytes, offset: int, kept: int = _ROOT) -> bytes:
        last = self._last_id

        def moved(match):
            nonlocal last
            number = match.group(1)
            if number is None or (number := int(number)) <= kept:
                return match.group(0)
            number += offset
            if number > last:
                last = number
            return b"#%d" % number

        text = _REFERENCE.sub(moved, text)
        self._last_id = last
        return text


def _read_root(source) -> tuple[bytes, list[bytes], list[bytes], bytes, bytes]:
    """Of a part: its text up to the entities, the statements of the root but its representation, the placements in
    that and its context, and the text read beyond. Without a context when the root is not the one expected, and
    all statements read are then in the first list."""
    text = source.read(_CHUNK)
    while True:
        data = _DATA.match(text)
        found = []
        at = data.end() if data else 0
        while data and len(found) < _ROOT and (statement := _STATEMENT.match(text, at)):
            found.append(statement)
            at = statement.end()
        if len(found) == _ROOT or not (more := source.read(_CHUNK)):
            break
        text += more
    if data is None:
        raise RuntimeError("OCCT wrote a STEP file without a data section")
    start = text[: data.end()]
    said = [_SPACE.sub(lambda m: m.group(1) or b"", s.group(2)) for s in found]
    root = _ROOT_REPRESENTATION.fullmatch(said[-1]) if len(found) == _ROOT else None
    as_expected = (
        root is not None
        and [int(s.group(1)) for s in found] == list(range(1, _ROOT + 1))
        and said[2] == b"SHAPE_DEFINITION_REPRESENTATION(#4,#10)"
        and re.fullmatch(rb"PRODUCT_DEFINITION_SHAPE\((?:%s,)+#5\)" % _STRING, said[3])
        and said[4].startswith(b"PRODUCT_DEFINITION(")
        and said[6].startswith(b"PRODUCT(")
    )
    if not as_expected:
        return start, [s.group(0) for s in found], [], b"", text[at:]
    return start, [s.group(0) for s in found[:-1]], root.group(1).split(b","), root.group(2), text[at:]


def _last_statement_end(text: bytes, limit: int) -> int:
    """Where the last statement that ends before ``limit`` does, 0 when none does. The text starts with a statement,
    and a semicolon with an odd number of quotes before it is in a string."""
    cut = text.rfind(b";", 0, max(0, limit)) + 1
    while cut and text.count(b"'", 0, cut) % 2:
        cut = text.rfind(b";", 0, cut - 1) + 1
    return cut
