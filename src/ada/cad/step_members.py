"""What each body of a STEP file is: its member data as standard STEP properties, and its names.

A STEP body is a finished B-rep. That it is a plate, how thick, its outline and its cutters is written
beside it as a ``PROPERTY_DEFINITION`` named :data:`MEMBER` on the body's product definition, with one
``DESCRIPTIVE_REPRESENTATION_ITEM`` per field: readable in a STEP viewer, and the whole
:class:`~ada.fem.hexpipe.models.PlateSpec` / ``SolidSpec`` as JSON in the ``spec`` items.

Many CAD programs drop such properties when they import and export a file, and most keep the names. So the
name of a body is written twice, as its product and as its solid, and :class:`StepText` reads both.

Text only: no CAD kernel and nothing above :mod:`ada.cad`, so the API can read and write it too.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping

#: The property's name.
MEMBER = "ada:member"
#: Characters of the JSON description per item: a reader need not take a string of any length.
_CHUNK = 8000
#: Names a writer gives to what has none.
_NO_NAME = re.compile(r"^(|solid|compound|compsolid|shell|body|none|untitled|open cascade step translator.*)$", re.I)

_STATEMENT = re.compile(r"#(\d+)\s*=\s*([^;']*(?:'[^']*'[^;']*)*);")
_STRING = re.compile(r"'((?:[^']|'')*)'")
_DATA = re.compile(r"'[^']*'|/\*(?s:.*?)\*/|DATA;")
_COMMENT = r"/\*(?s:.*?)\*/"
#: A whole string (its content in group 1) or a whole comment, else the start of one that is not closed.
_QUOTED = re.compile(rf"'([^']*(?:''[^']*)*)'(?!')|{_COMMENT}|'|/\*")
#: Text up to a string or a comment that is not closed. While there is more to read, also up to a quote or a slash at
#: the end, which may be the first of two characters that belong together.
_WHOLE = re.compile(rf"(?:[^'/]++|'[^']*+(?:''[^']*+)*+'|{_COMMENT}|/(?!\*))*+")
_WHOLE_SO_FAR = re.compile(rf"(?:[^'/]++|'[^']*+(?:''[^']*+)*+'(?=[^'])|{_COMMENT}|/(?=[^*]))*+")
#: The rest of a string up to its last quote, which is not part of it.
_STRING_REST = re.compile(r"[^']*(?:''[^']*)*")
_REF = re.compile(r"#(\d+)")
_KIND = re.compile(r"\s*([A-Z0-9_]+)\s*\(")
#: The directives of a STEP string. ``\N\`` and ``\T\`` are what OCCT writes for a line break and a tab.
_ESCAPE = re.compile(
    r"\\X2\\(?P<x2>(?:[0-9A-Fa-f]{4})*)\\X0\\|\\X4\\(?P<x4>(?:[0-9A-Fa-f]{8})*)\\X0\\|\\X\\(?P<x>[0-9A-Fa-f]{2})"
    r"|\\S\\(?P<s>[\x20-\x7e])|\\P(?P<page>[A-I])\\|\\(?P<c>[NT])\\|\\\\"
)
#: Text up to a string that is written anew (``restate_strings``), one with a directive or a line break in it, and the
#: content of that string.
_RESTATED = re.compile(rf"((?:[^'/]++|{_COMMENT}|/|'[^'\\\r\n]*+(?:''[^'\\\r\n]*+)*+')*+)(?:'([^']*+(?:''[^']*+)*+)')?")
#: The start of the keyword a header ends before, at the end of a text.
_DATA_CUT = re.compile(r"(?:D|DA|DAT|DATA)\Z")
#: A string is taken whole up to this many characters, or a part of the file if that is more.
_LONGEST = 1 << 16
#: How a STEP file is opened to be written again to the byte, whatever is in it.
_AS_IT_IS = dict(encoding="utf-8", errors="surrogateescape", newline="")
_SOLIDS = ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS", "FACETED_BREP")
#: The kinds that say what a body is, by a part of their names, which holds for their subtypes too.
_KEPT = re.compile("PRODUCT|DEFINITION|REPRESENTATION|ASSEMBLY|BREP|SHELL")
#: Geometry all the same: the 2D curves on the faces, and of the entities written as several in one the splines,
#: the contexts (one for each 2D curve) and the units.
_GEOMETRY = re.compile(
    r"DEFINITIONAL_REPRESENTATION\s*\(|\(.*\b(GEOMETRIC_REPRESENTATION_(ITEM|CONTEXT)|NAMED_UNIT)\s*\(", re.S
)


def _readable(text: str) -> str:
    """``text`` with the bytes ``surrogateescape`` kept as characters: UTF-8 where they are (a writer can break a
    line inside a character), else Latin-1. Any other lone surrogate, which no STEP string can hold, as U+FFFD."""

    def one(m: re.Match) -> str:
        raw = m.group(0).encode("utf-8", "surrogateescape")
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return raw.decode("latin-1")

    return re.sub("[\ud800-\udfff]", "\ufffd", re.sub("[\udc80-\udcff]+", one, text))


def step_string(text: str) -> str:
    r"""``text`` as a STEP string: quotes and backslashes doubled, other than ASCII as ``\X2\``. Bytes that were no
    UTF-8 when the text was read are written as the characters they stand for."""

    def coded(m: re.Match) -> str:
        return "\\X2\\" + m.group(0).encode("utf-16-be").hex().upper() + "\\X0\\"

    return "'" + re.sub(r"[^\x20-\x7e]+", coded, _readable(text).replace("\\", "\\\\").replace("'", "''")) + "'"


def step_text(raw: str) -> str:
    r"""The text a STEP string (without its outer quotes) stands for: ``\X2\``, ``\X4\``, ``\X\`` and ``\S\`` as their
    characters, doubled quotes and backslashes as one. A line break inside it is no part of it."""
    page = "iso8859-1"

    def one(m: re.Match) -> str:
        nonlocal page
        kind, value = m.lastgroup, m.group(m.lastgroup) if m.lastgroup else ""
        if kind == "x2":
            return bytes.fromhex(value).decode("utf-16-be", errors="replace")
        if kind == "x4":
            return bytes.fromhex(value).decode("utf-32-be", errors="replace")
        if kind == "x":
            return bytes.fromhex(value).decode("latin-1")
        if kind == "s":  # a character of the upper half of the ISO 8859 part that \P.\ chose, the first by itself
            return bytes([ord(value) + 128]).decode(page, errors="replace")
        if kind == "page":
            page = f"iso8859-{ord(value) - 64}"
            return ""
        if kind == "c":
            return "\n" if value == "N" else "\t"
        return "\\"

    return _ESCAPE.sub(one, re.sub(r"[\r\n]", "", raw).replace("''", "'"))


def is_name(name: str | None) -> bool:
    """Whether ``name`` says which body this is, and is not what a writer puts where there is none."""
    return bool(name) and not _NO_NAME.match(name.strip())


@dataclass(frozen=True)
class StepSolid:
    """One solid as the file states it: its ``names`` (product, solid, then the assemblies that hold nothing
    else), the name of its product and its number of faces."""

    names: tuple[str, ...]
    product: str
    faces: int


class StepText:
    """The products, solids and member properties of a STEP file.

    Only the statements about those are kept, with where they are in the text (``span``). The points, curves and
    faces are nearly all of a file, and as strings and lists several times its size."""

    def __init__(self, text: str):
        self.last_id = 0
        self.body: dict[int, str] = {}
        self.span: dict[int, tuple[int, int]] = {}
        self.kind: dict[int, str] = {}
        self.refs: dict[int, list[int]] = {}
        for m in _STATEMENT.finditer(text, max(text.find("DATA;"), 0)):
            i = int(m.group(1))
            self.last_id = max(self.last_id, i)
            kind = _KIND.match(text, m.start(2))
            if kind and not _KEPT.search(kind.group(1)):
                continue
            body = m.group(2)
            if _GEOMETRY.match(body):
                continue
            self.body[i], self.span[i] = body, m.span()
            self.kind[i] = kind.group(1) if kind else ""
            self.refs[i] = [int(r) for r in _REF.findall(_STRING.sub("", body))]

    def of(self, *kinds: str) -> list[int]:
        return [i for i, k in self.kind.items() if k in kinds]

    def string(self, i: int, k: int = 0) -> str:
        found = _STRING.findall(self.body.get(i, ""))
        return step_text(found[k]) if len(found) > k else ""

    def _first(self, i: int) -> int:
        return (self.refs.get(i) or [0])[0]

    def product_name(self, definition: int) -> str:
        """The name of the PRODUCT a PRODUCT_DEFINITION is of."""
        p = self._first(self._first(definition))
        return self.string(p, 1) or self.string(p, 0)

    def shapes(self) -> dict[int, list[int]]:
        """``{product definition: its shape representations}``."""
        linked: dict[int, list[int]] = {}
        for i in self.of("SHAPE_REPRESENTATION_RELATIONSHIP"):
            a, b = (self.refs[i] + [0, 0])[:2]
            linked.setdefault(a, []).append(b)
            linked.setdefault(b, []).append(a)
        out: dict[int, list[int]] = {}
        for i in self.of("SHAPE_DEFINITION_REPRESENTATION"):
            shape, rep = (self.refs[i] + [0, 0])[:2]
            if self.kind.get(shape) == "PRODUCT_DEFINITION_SHAPE":
                reps = out.setdefault(self._first(shape), [])
                reps += [r for r in (rep, *linked.get(rep, ())) if r not in reps]
        return out

    def own_solids(self, reps: list[int]) -> list[int]:
        return [s for r in reps for s in self.refs.get(r, ()) if self.kind.get(s) in _SOLIDS]

    def solids(self) -> list[StepSolid]:
        """The file's solids, in the order of their products and in each product's own order."""
        above: dict[int, list[int]] = {}
        below: dict[int, int] = {}
        for i in self.of("NEXT_ASSEMBLY_USAGE_OCCURRENCE"):
            parent, child = (self.refs[i] + [0, 0])[:2]
            above.setdefault(child, []).append(parent)
            below[parent] = below.get(parent, 0) + 1
        out = []
        for definition, reps in self.shapes().items():
            own = self.own_solids(reps)
            product = self.product_name(definition)
            around: list[str] = []
            at = definition
            while len(own) == 1 and len(above.get(at, ())) == 1 and below[above[at][0]] == 1 and len(around) < 8:
                at = above[at][0]
                around.append(self.product_name(at))
            for s in own:
                names = [product, self.string(s)] if len(own) == 1 else [self.string(s)]
                names = [n for n in dict.fromkeys(names + around) if is_name(n)]
                out.append(StepSolid(tuple(names), product, len(self.refs.get(self._first(s), ()))))
        return out

    def members(self) -> list[dict[str, Any]]:
        """The member data of the file's bodies: each the fields of :func:`member_doc`, with ``product`` the
        name of the product it is on. One whose description is not readable comes with ``spec`` None."""
        rep_of = {}
        for i in self.of("PROPERTY_DEFINITION_REPRESENTATION"):
            a, b = (self.refs[i] + [0, 0])[:2]
            rep_of[a] = b
        out = []
        for i in self.of("PROPERTY_DEFINITION"):
            if self.string(i) != MEMBER or i not in rep_of:
                continue
            doc: dict[str, Any] = {"product": self.product_name(self._first(i))}
            chunks: dict[int, str] = {}
            for item in self.refs.get(rep_of[i], ()):
                if self.kind.get(item) != "DESCRIPTIVE_REPRESENTATION_ITEM":
                    continue
                label, value = self.string(item, 0), self.string(item, 1)
                part = re.match(r"spec (\d+) of \d+$", label)
                if part:
                    chunks[int(part.group(1))] = value
                else:
                    doc[label] = value
            try:
                doc["spec"] = json.loads("".join(chunks[k] for k in sorted(chunks))) if chunks else None
            except ValueError:
                doc["spec"] = None
            out.append(doc)
        return out


def member_doc(
    name: str, spec: Any = None, *, piece: int = 1, pieces: int = 1, full: bool = True, size: Any = None
) -> dict[str, Any]:
    """The member data of one body: what it is, in words, and with ``full`` its whole description ``spec`` (a
    PlateSpec or SolidSpec). A body in several pieces has it on each. ``size``: the body's ``(volume, centre)`` in
    metres, by which a reader sees whether a solid is still the one its data is about."""
    doc: dict[str, Any] = {"name": name}
    if spec is None:
        return doc
    meta = spec.metadata or {}
    plate = hasattr(spec, "corners")
    doc["kind"] = "plate" if plate else "solid"
    for label, key in (("type", "type"), ("id", "guid"), ("source name", "source_name")):
        if meta.get(key):
            doc[label] = str(meta[key])
    if plate:
        doc["thickness [m]"] = repr(float(spec.thickness))
        doc["normal"] = " ".join(repr(float(v)) for v in spec.normal)
    elif spec.sweep_dir is not None:
        doc["sweep direction"] = " ".join(repr(float(v)) for v in spec.sweep_dir)
    if size is not None:
        doc["volume [m3]"] = repr(float(size[0]))
        doc["centre [m]"] = " ".join(repr(float(v)) for v in size[1])
    if pieces > 1:
        doc["piece"] = f"{piece} of {pieces}"
    if full:
        # a solid's own B-rep is the body beside it: only a plate needs its geometry said again
        doc["spec"] = {k: v for k, v in spec.to_dict().items() if plate or k != "brep"}
    return doc


def _miswritten(names: Iterable[str]) -> tuple[dict[str, str], dict[str, str]]:
    """Those of ``names`` that OCCT's writer gets wrong, by the text and by the raw string it writes for them: it takes
    the UTF-8 bytes of a name for Latin-1 characters and encodes them once more, and leaves what looks like a
    directive (``\\S\\d``) as it is, with which it stands for another character."""
    coded, literal = {}, {}
    for n in names:
        written = n.encode("utf-8").decode("latin-1")
        if not n.isascii():
            coded[written] = n
        raw = written.replace("'", "''")
        if "\\" in n and "\\\\" not in n and step_text(raw) != written:
            literal[raw] = n
    return coded, literal


def _data_at(text: str) -> int:
    """Where the DATA section of a STEP file starts, -1 when that is not in ``text``."""
    return next((m.start() for m in _DATA.finditer(text) if m.group(0)[0] == "D"), -1)


def with_written_names(text: str, names: Iterable[str], *, whole: bool = True) -> str:
    """``text``, as OCCT's writer wrote it, with those of ``names`` right that it gets wrong (:func:`_miswritten`; it
    may also break a line inside one). Every other string stays as it is, and so does the whole text when there is
    no such name. ``whole`` False: ``text`` is a part of the file after its header."""
    coded, literal = _miswritten(names)
    if not coded and not literal:
        return text

    def one(m: re.Match) -> str:
        if m.group(1) is None:  # a comment
            return m.group(0)
        name = literal.get(re.sub(r"[\r\n]", "", m.group(1))) if literal else None
        if name is None and not m.group(0).isascii():
            name = coded.get(_readable(step_text(m.group(1))))
        return m.group(0) if name is None else step_string(name)

    at = max(_data_at(text), 0) if whole else 0
    return text[:at] + _QUOTED.sub(one, text[at:])


def _parts(src, size: int) -> Iterator[tuple[str, bool]]:
    """The text of an open STEP file in parts of about ``size`` characters, each with whether its strings can be
    looked at: every string in it is then whole, and what is in a comment is no string.

    A part that may not be looked at is a piece of a comment, or of a string longer than any name (a file with a
    quote missing ends in one). So a part is never much longer than ``size``, whatever the file holds, and the text
    is gone through once: what is open at the end of a part is remembered, not worked out again."""
    longest = max(size, _LONGEST)
    text, inside, more = "", "", True
    while more:
        chunk = src.read(size)
        more = bool(chunk)
        text += chunk
        while inside or text:
            if inside:
                if inside == "'":
                    at = _STRING_REST.match(text).end()
                    closed = at < len(text) - more  # a last quote may be the first of two
                    end = at + closed
                else:
                    at = text.find("*/")
                    closed = at >= 0
                    end = at + 2 if closed else len(text) - (more and text.endswith("*"))
                if end:
                    yield text[:end], False
                text = text[end:]
                if not closed:
                    break
                inside = ""
                continue
            end = (_WHOLE_SO_FAR if more else _WHOLE).match(text).end()
            if end == len(text):
                if more and (cut := _DATA_CUT.search(text, max(end - 4, 0))):
                    end = cut.start()
            elif text.startswith("/*", end):
                inside = "/*"
            elif text[end] == "'" and (not more or len(text) - end >= longest):
                inside = "'"
            end += len(inside)
            if end:
                yield text[:end], True
            text = text[end:]
            if not inside:
                break  # what is left goes on in what is still to be read


def rewrite_names(path: str | Path, names: Iterable[str], size: int = 1 << 22) -> None:
    """:func:`with_written_names` on the file ``path``, ``size`` characters at a time. The file is not touched when
    OCCT's writer has all of ``names`` right."""
    names = [n for n in names if not n.isascii() or "\\" in n]
    coded, literal = _miswritten(names)
    if not coded and not literal:
        return
    path = Path(path)
    new = path.with_name(path.name + ".names.tmp")
    try:
        with open(path, **_AS_IT_IS) as src, open(new, "w", **_AS_IT_IS) as out:
            header = True
            for part, whole in _parts(src, size):
                starts = header and whole and _data_at(part) >= 0
                # plain ASCII without a backslash has none of the names in it
                right = not whole or (header and not starts) or (part.isascii() and not (literal and "\\" in part))
                out.write(part if right else with_written_names(part, names, whole=starts))
                header = header and not starts
        new.replace(path)
    finally:
        new.unlink(missing_ok=True)


def restate_strings(src: str | Path, dst: str | Path, size: int = 1 << 22) -> None:
    """``src`` at ``dst`` with each string that has a directive or a line break in it as :func:`step_string` writes
    its text. All else stays as it is, comments too."""

    def one(m: re.Match) -> str:
        return m.group(0) if m.group(2) is None else m.group(1) + step_string(step_text(m.group(2)))

    with open(src, **_AS_IT_IS) as source, open(dst, "w", **_AS_IT_IS) as out:
        for part, whole in _parts(source, size):
            out.write(_RESTATED.sub(one, part) if whole else part)


def with_members(text: str, docs: Mapping[str, Mapping[str, Any]]) -> str:
    """``text`` with the member data ``{product name: fields}`` as properties of those products."""
    step = StepText(text)
    at = text.rfind("ENDSEC;")
    if at < 0 or not step.last_id:
        raise ValueError("not a STEP file")
    new = step.last_id + 1
    lines: list[str] = []
    left = dict(docs)

    def add(statement: str) -> int:
        nonlocal new
        lines.append(f"#{new} = {statement};")
        new += 1
        return new - 1

    for definition, reps in step.shapes().items():
        doc = left.pop(step.product_name(definition), None)
        if doc is None:
            continue
        context = next(step.refs[r][-1] for r in reps if step.refs.get(r))  # a representation's last argument
        fields = [(str(k), str(v)) for k, v in doc.items() if k not in ("spec", "product") and v is not None]
        if doc.get("spec") is not None:
            whole = json.dumps(doc["spec"], separators=(",", ":"))
            parts = [whole[k : k + _CHUNK] for k in range(0, len(whole), _CHUNK)]
            fields += [(f"spec {k + 1} of {len(parts)}", part) for k, part in enumerate(parts)]
        items = [add(f"DESCRIPTIVE_REPRESENTATION_ITEM({step_string(k)},{step_string(v)})") for k, v in fields]
        prop = add(f"PROPERTY_DEFINITION({step_string(MEMBER)},'member data of the body',#{definition})")
        rep = add(f"REPRESENTATION({step_string(MEMBER)},({','.join(f'#{i}' for i in items)}),#{context})")
        add(f"PROPERTY_DEFINITION_REPRESENTATION(#{prop},#{rep})")
    if left:
        raise ValueError(f"no product in the file for {sorted(left)[:5]}")
    return text[:at] + "\n".join(lines) + "\n" + text[at:]


def with_solid_names(text: str) -> str:
    """``text`` with every unnamed solid named after its product, where the product holds that solid only."""
    step = StepText(text)
    renamed: dict[int, str] = {}
    for definition, reps in step.shapes().items():
        own = step.own_solids(reps)
        if len(own) == 1 and not is_name(step.string(own[0])):
            name = step_string(step.product_name(definition))
            body = _STRING.sub(lambda _: name, step.body[own[0]], count=1)
            renamed[own[0]] = f"#{own[0]} = {body};"
    if not renamed:
        return text
    parts, at = [], 0
    for i in sorted(renamed, key=step.span.get):
        start, end = step.span[i]
        parts += (text[at:start], renamed[i])
        at = end
    return "".join((*parts, text[at:]))


__all__ = [
    "MEMBER",
    "StepSolid",
    "StepText",
    "is_name",
    "member_doc",
    "restate_strings",
    "rewrite_names",
    "step_string",
    "step_text",
    "with_members",
    "with_solid_names",
    "with_written_names",
]
