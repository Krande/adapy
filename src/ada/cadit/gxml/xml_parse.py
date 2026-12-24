from __future__ import annotations

import pathlib
import re
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Iterable, Iterator, Sequence
from xml.parsers import expat

from ada.config import logger

# GeniE stamps `encoding="ASCII"` on every concept XML it exports, but it writes the
# model's text fields out in whatever Windows ANSI codepage it was running under. One
# object named with a non-ASCII character — `§`, `Ø`, `°` are all common in Norwegian
# yards — is therefore a byte expat is entitled to reject, and a single such byte in a
# 500 kB file used to cost the user the entire conversion. The user cannot fix the
# export: GeniE is what writes the mismatched declaration.
#
# cp1252 is tried before latin-1 because that is the codepage GeniE actually runs
# under on a Western-European Windows; the two differ only in 0x80-0x9F, where cp1252
# has the typographic quotes and dashes that latin-1 renders as control characters.
_DECLARED_ENCODING = re.compile(rb"""(<\?xml[^>]*?encoding\s*=\s*)(["'])[^"']*\2""", re.IGNORECASE)


def _decode_tolerantly(data: bytes) -> tuple[str, str]:
    """Decode XML bytes whose declared encoding we have already stopped trusting.

    UTF-8 is tried first and strictly. A file that really is UTF-8 (or ASCII) but is
    mis-declared as something else must come back byte-for-byte identical — pushing it
    through a single-byte codepage instead would turn valid text into mojibake silently,
    which is worse than the ParseError we are recovering from. Only bytes that cannot be
    valid UTF-8 fall through to the ANSI codepages.
    """
    try:
        # utf-8-sig also strips a BOM, which expat tolerates but str-level parsing does not.
        return data.decode("utf-8-sig"), "utf-8"
    except UnicodeDecodeError:
        pass

    try:
        return data.decode("cp1252"), "cp1252"
    except UnicodeDecodeError:
        # cp1252 leaves five byte values undefined; latin-1 maps all 256, so this
        # cannot raise. The glyph may be a guess, but the byte survives the round trip.
        return data.decode("latin-1"), "latin-1"


#: How much of a file is held at a time while it is parsed. In pieces of 1 MiB, a file of 72 MB took 0.3 s longer than
#: ``ET.parse``; in these, about as long.
_CHUNK = 8 << 20

#: Put into a section whose content is skipped, to find out from the tree where that was.
_SKIPPED_MARK = "ada-content-skipped"

#: An ACIS body in a section is read, wherever it is.
_EMBEDDED_SAT = b"<sat_embedded"

_DECLARATION = re.compile(rb"(?:\xef\xbb\xbf)?<\?xml[^>]*\?>")


class _CannotSkip(Exception):
    """The content cannot be skipped with the result a whole parse has."""


def _parse_skipping(chunks: Iterable[bytes], section_paths: Sequence[str]) -> ET.Element:
    """The tree of the XML in ``chunks``, without the elements in the sections at ``section_paths``.

    A section is found by its tag in the bytes. Its content goes to a parser that builds nothing, so that an error in
    it is still found; the tree gets a mark instead, which tells afterwards whether the tag was an element at one of
    the paths (and not in a comment, or somewhere else). Raises :class:`_CannotSkip` whenever something was skipped
    and it is not certain that a whole parse gives the same: a skipped error has another line number, for one. A
    section written in another way (attributes, an encoding of two bytes a character) is not skipped but parsed.
    """
    openings = [f"<{path.rsplit('/', 1)[1]}>".encode("ascii") for path in section_paths]
    keep = max(len(_EMBEDDED_SAT), *(len(opening) + 1 for opening in openings))
    parser = ET.XMLParser()
    mark = f"<{_SKIPPED_MARK}/>".encode("ascii")
    declaration = None
    n_skipped = 0
    checker = None  # the parser of the section being skipped
    closing = b""
    buf = b""
    try:
        for chunk in chunks:
            buf += chunk
            if declaration is None:
                found = _DECLARATION.match(buf)
                declaration = found.group() if found else b""
            while True:
                if checker is not None:
                    end = buf.find(closing)
                    content = buf if end < 0 else buf[:end]
                    if _EMBEDDED_SAT in content:
                        raise _CannotSkip
                    if end < 0:
                        checker.Parse(buf[:-keep])
                        buf = buf[-keep:]
                        break
                    checker.Parse(content)
                    checker.Parse(closing, True)
                    checker = None
                    buf = buf[end:]
                start, opening = min(((at, tag) for tag in openings if (at := buf.find(tag)) >= 0), default=(-1, b""))
                if start < 0:
                    parser.feed(buf[:-keep])
                    buf = buf[-keep:]
                    break
                first = buf.find(b"<", start + len(opening))
                if first < 0 or first + 1 == len(buf):  # more is needed to see what the section begins with
                    parser.feed(buf[:start])
                    buf = buf[start:]
                    break
                parser.feed(buf[:first])  # with the section's own text
                buf = buf[first:]
                if buf[1:2] in (b"!", b"?", b"/"):  # empty, or a comment its text may go on after
                    continue
                n_skipped += 1
                parser.feed(mark)
                closing = b"</" + opening[1:]
                checker = expat.ParserCreate(namespace_separator="}")  # as ElementTree has it
                checker.Parse(declaration + opening)
        if checker is not None:
            raise _CannotSkip
        parser.feed(buf)
        root = parser.close()
    except (ET.ParseError, expat.ExpatError) as e:
        if n_skipped:
            raise _CannotSkip from e
        raise
    if n_skipped:
        for path in section_paths:
            for section in root.iterfind(path):
                if len(section) and section[0].tag == _SKIPPED_MARK:
                    del section[0]
                    n_skipped -= 1
        if n_skipped:
            raise _CannotSkip
    return root


def _parse_file(path: pathlib.Path, skip_sections: Sequence[str]) -> ET.Element:
    if skip_sections:
        try:
            # Closed here, not by a generator: a parse error holds on to that, and Windows deletes no open file.
            with open(path, "rb") as f:
                return _parse_skipping(iter(lambda: f.read(_CHUNK), b""), skip_sections)
        except _CannotSkip:
            pass
    return ET.parse(str(path)).getroot()


def _parse_bytes(data: bytes, skip_sections: Sequence[str]) -> ET.Element:
    if skip_sections:
        try:
            return _parse_skipping((data[i : i + _CHUNK] for i in range(0, len(data), _CHUNK)), skip_sections)
        except _CannotSkip:
            pass
    return ET.fromstring(data)


def _root_ignoring_declared_encoding(data: bytes, skip_sections: Sequence[str] = ()) -> tuple[ET.Element, str]:
    """Re-parse `data` on our own decode instead of the one the declaration asks for."""
    text, encoding = _decode_tolerantly(data)

    # Hand expat UTF-8 and say so. Re-encoding alone is not enough: a declaration still
    # reading `ASCII` would make expat reject the very bytes we just recovered. The
    # declaration is rewritten rather than stripped so `version`/`standalone` survive
    # as GeniE wrote them. A file with no declaration at all needs no substitution —
    # undeclared bytes default to UTF-8, which is what we are handing over.
    utf8 = _DECLARED_ENCODING.sub(rb'\g<1>"UTF-8"', text.encode("utf-8"), count=1)
    return _parse_bytes(utf8, skip_sections), encoding


def _recover(data: bytes, origin: str, strict_error: ET.ParseError, skip_sections: Sequence[str] = ()) -> ET.Element:
    try:
        root, encoding = _root_ignoring_declared_encoding(data, skip_sections)
    except ET.ParseError:
        # Re-decoding cannot explain this one, so the file is broken for real
        # (truncated, unbalanced tags, stray `&`). Surface the original expat error,
        # whose line/column point at the actual fault rather than at our retry.
        raise strict_error from None

    logger.warning(
        "%s does not parse under its declared encoding (%s); recovered by decoding it as %s. "
        "This is a known GeniE export defect — the file is otherwise well-formed.",
        origin,
        strict_error,
        encoding,
    )
    return root


#: ``(path, name)``: the name messages use for the file at ``path`` (:func:`named_as`).
_NAMED_AS: ContextVar[tuple[pathlib.Path, str] | None] = ContextVar("ada_genie_xml_named_as", default=None)


@contextmanager
def named_as(xml_file: pathlib.Path, name: str) -> Iterator[None]:
    """Inside the block, messages about ``xml_file`` call it ``name``: a temporary file is nothing to a user, the
    workspace it was unpacked from is."""
    token = _NAMED_AS.set((xml_file, name))
    try:
        yield
    finally:
        _NAMED_AS.reset(token)


def read_genie_xml_root(xml_file: str | pathlib.Path, skip_sections: Sequence[str] = ()) -> ET.Element:
    """Parse a GeniE concept XML from disk and return its root element.

    A strict parse is attempted first, so a file that is well-formed under its own
    declaration is handled by expat exactly as before, and a file that is genuinely
    malformed still raises instead of being quietly patched up. Only a ParseError
    sends us down the tolerant path.

    ``skip_sections``: paths of sections whose elements the caller has no use for. They are not built where that can
    be done with an otherwise equal tree, which saves the memory they take; else they are there as in any parse. An
    error in a skipped section is an error of the file all the same.
    """
    path = pathlib.Path(xml_file)
    try:
        return _parse_file(path, skip_sections)
    except ET.ParseError as strict_error:
        named = _NAMED_AS.get()
        origin = named[1] if named is not None and named[0] == path else str(path)
        return _recover(path.read_bytes(), origin, strict_error, skip_sections)


def genie_xml_root_from_bytes(data: bytes, origin: str = "<bytes>") -> ET.Element:
    """Same recovery as :func:`read_genie_xml_root`, for XML already held in memory.

    Used for the `modelData.xml` member of a `.gnx` workspace, which GeniE writes with
    the same declaration and the same disregard for it.
    """
    try:
        return ET.fromstring(data)
    except ET.ParseError as strict_error:
        return _recover(data, origin, strict_error)
