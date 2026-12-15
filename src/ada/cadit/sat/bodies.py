"""The ACIS bodies of a SAT text.

A SAT text may hold several bodies one after the other -- GeniE writes one per ``<sat_embedded>`` element, and the
XML readers join them -- each with its own three header lines, its own records numbered from ``-0`` and its own
``End-of-ACIS-data`` marker. Record numbers (and subtype ``ref`` numbers) restart in every body, so each body is read
on its own: in one table keyed on them, a later body's records would replace an earlier one's without a word.
"""

from __future__ import annotations

from typing import Iterable, Iterator

#: What ends one ACIS body's text (``End-of-ASM-data`` from the ASM-based writers).
END_MARKERS = ("End-of-ACIS-data", "End-of-ASM-data")


def _split_end_marker(line: str) -> tuple[bool, str]:
    """Whether ``line`` starts with an end-of-body marker, and the rest of it: bodies joined into one text (GeniE
    writes one per ``<sat_embedded>``) put the next body's first header line right after the marker."""
    stripped = line.lstrip()
    for marker in END_MARKERS:
        if stripped.startswith(marker):
            return True, stripped[len(marker) :]
    return False, line


def iter_sat_bodies(lines: Iterable[str]) -> Iterator[tuple[str, list[str]]]:
    """``(header, records)`` of each ACIS body in a SAT text, one after the other.

    A text may hold several bodies, each with its own three header lines, its own records numbered from ``-0`` and
    its own end marker. Record numbers (and subtype ``ref`` numbers) restart in every body, so each body's records
    must be read into a store of their own. A record runs to its ``#``; ``T @`` continuation records are dropped."""
    lines = iter(lines)
    header_lines: list[str] = []
    records: list[str] = []
    pending = ""
    for line in lines:
        if len(header_lines) < 3:
            if not header_lines and not line.strip():
                continue
            header_lines.append(line)
            continue
        ended, rest = _split_end_marker(line) if not pending else (False, line)
        if ended:
            yield "".join(header_lines), records
            header_lines, records = [], []
            if rest.strip():
                header_lines.append(rest.lstrip())
            continue
        pending += line
        if "#" in line:
            if not pending.startswith("T @"):
                records.append(pending)
            pending = ""
    # a record without its "#" at the end of the text is not one (as it never was)
    if header_lines and (records or len(header_lines) == 3):
        yield "".join(header_lines), records


def split_sat_bodies(lines: Iterable[str]) -> list[str]:
    """The text of each body (its header lines and records, without the end marker)."""
    bodies: list[str] = []
    current: list[str] = []
    for line in lines:
        ended, rest = _split_end_marker(line)
        if not ended:
            current.append(line)
            continue
        if "".join(current).strip():
            bodies.append("".join(current))
        current = [rest.lstrip()] if rest.strip() else []
    if "".join(current).strip():
        bodies.append("".join(current))
    return bodies
