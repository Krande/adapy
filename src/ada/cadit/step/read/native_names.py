"""The names adacpp's native STEP reader gives, as the text they stand for.

From 0.63.0 on adacpp decodes the strings of a file itself; builds before that give them as the file codes them.
Decoding twice changes a name that looks like a directive, so the build is asked which one it is
(:func:`reader_decodes_names`).

Some spellings it still gives back undecoded, or with a line break that is none of the name's: a string broken over
two lines, as OCCT's writer does with a long one, ``\\N\\`` and ``\\T\\``, which OCCT writes for a line break and a tab,
and the pages ``\\PB\\`` to ``\\PI\\`` of ISO 8859. What comes back is then the same as for another name that holds those
characters, so it cannot be put right afterwards. The routes that hand adacpp a file give it a copy without those
spellings instead (:func:`with_plain_strings`); a file that has none, nearly every one, is used as it is.
"""

from __future__ import annotations

import contextlib
import functools
import pathlib
import tempfile
from typing import Iterator

from ada.cad.step_members import restate_strings, step_text
from ada.config import logger

_PROBE = (
    "ISO-10303-21;\nHEADER;\nFILE_DESCRIPTION((''),'2;1');\nFILE_NAME('','',(''),(''),'','','');\n"
    "FILE_SCHEMA(('AP242_MANAGED_MODEL_BASED_3D_ENGINEERING_MIM_LF { 1 0 10303 442 1 1 4 }'));\nENDSEC;\nDATA;\n"
    "#1=CARTESIAN_POINT('',(0.,0.,0.));\n#2=CARTESIAN_POINT('',(0.,0.,1.));\n#3=POLYLINE('',(#1,#2));\n"
    "#4=SWEPT_DISK_SOLID('a\\\\b',#3,1.,$,$,$);\nENDSEC;\nEND-ISO-10303-21;\n"
)


@functools.lru_cache(maxsize=1)
def reader_decodes_names() -> bool:
    """Whether the installed adacpp gives a name as text (0.63.0 on), not as the file codes it. Asked of the build
    itself, once a process and in less than a millisecond, with a rod whose name has a backslash in it."""
    from ada.cadit.step.read.native_reader import native_roots

    with tempfile.TemporaryDirectory() as folder:
        path = pathlib.Path(folder) / "names.stp"
        path.write_text(_PROBE)
        found = [meta.id for _, meta in native_roots(path)]
    return found != ["a\\\\b"]


def native_text(name: str) -> str:
    """The text of a ``name`` that adacpp's STEP reader gave. (Its IFC reader gives text, also in older builds.)"""
    if reader_decodes_names():
        return name
    # As the file codes it, but for its quotes, which are single already.
    return step_text(name.replace("'", "''"))


@contextlib.contextmanager
def with_plain_strings(step_path: str | pathlib.Path) -> Iterator[pathlib.Path]:
    """The file to hand adacpp for ``step_path``: itself, or for the time of the ``with`` block a copy, when it has
    names in a spelling adacpp does not decode. Only those strings differ in the copy; the numbers of the statements
    and their order are the same."""
    from ada.cadit.step.write._solid_source import file_census

    step_path = pathlib.Path(step_path)
    if not getattr(file_census(step_path), "odd_strings", False):
        yield step_path
        return
    logger.info("%s has names in a spelling adacpp does not decode; it reads a copy with them restated", step_path)
    with tempfile.TemporaryDirectory(prefix="ada-step-names-") as folder:
        copy = pathlib.Path(folder) / step_path.name
        restate_strings(step_path, copy)
        yield copy
