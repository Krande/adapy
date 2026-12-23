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
from typing import Any, Mapping

#: The property's name.
MEMBER = "ada:member"
#: Characters of the JSON description per item: a reader need not take a string of any length.
_CHUNK = 8000
#: Names a writer gives to what has none.
_NO_NAME = re.compile(r"^(|solid|compound|compsolid|shell|body|none|untitled|open cascade step translator.*)$", re.I)

_STATEMENT = re.compile(r"#(\d+)\s*=\s*((?:'[^']*'|[^;'])*);", re.S)
_STRING = re.compile(r"'((?:[^']|'')*)'")
_REF = re.compile(r"#(\d+)")
_KIND = re.compile(r"\s*([A-Z0-9_]+)\s*\(")
_ESCAPE = re.compile(r"\\X2\\((?:[0-9A-Fa-f]{4})*)\\X0\\|\\X\\([0-9A-Fa-f]{2})|\\\\")
_SOLIDS = ("MANIFOLD_SOLID_BREP", "BREP_WITH_VOIDS", "FACETED_BREP")


def step_string(text: str) -> str:
    r"""``text`` as a STEP string: quotes and backslashes doubled, other than ASCII as ``\X2\``."""

    def coded(m: re.Match) -> str:
        return "\\X2\\" + m.group(0).encode("utf-16-be").hex().upper() + "\\X0\\"

    return "'" + re.sub(r"[^\x20-\x7e]+", coded, text.replace("\\", "\\\\").replace("'", "''")) + "'"


def step_text(raw: str) -> str:
    """The text a STEP string (without its outer quotes) stands for. A line break inside it is no part of it."""

    def one(m: re.Match) -> str:
        if m.group(1) is not None:
            return bytes.fromhex(m.group(1)).decode("utf-16-be", errors="replace")
        if m.group(2) is not None:
            return bytes.fromhex(m.group(2)).decode("latin-1")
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
    """The products, solids and member properties of a STEP file."""

    def __init__(self, text: str):
        start = max(text.find("DATA;"), 0)
        self.body = {int(m.group(1)): m.group(2) for m in _STATEMENT.finditer(text, start)}
        self.kind: dict[int, str] = {}
        self.refs: dict[int, list[int]] = {}
        for i, b in self.body.items():
            m = _KIND.match(b)
            self.kind[i] = m.group(1) if m else ""
            self.refs[i] = [int(r) for r in _REF.findall(_STRING.sub("", b))]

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


def with_members(text: str, docs: Mapping[str, Mapping[str, Any]]) -> str:
    """``text`` with the member data ``{product name: fields}`` as properties of those products."""
    step = StepText(text)
    at = text.rfind("ENDSEC;")
    if at < 0 or not step.body:
        raise ValueError("not a STEP file")
    new = max(step.body) + 1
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
    rename: dict[int, str] = {}
    for definition, reps in step.shapes().items():
        own = step.own_solids(reps)
        if len(own) == 1 and not is_name(step.string(own[0])):
            rename[own[0]] = step.product_name(definition)
    if not rename:
        return text

    def one(m: re.Match) -> str:
        name = rename.get(int(m.group(1)))
        if name is None:
            return m.group(0)
        return f"#{m.group(1)} = " + _STRING.sub(lambda _: step_string(name), m.group(2), count=1) + ";"

    at = max(text.find("DATA;"), 0)
    return text[:at] + _STATEMENT.sub(one, text[at:])


__all__ = [
    "MEMBER",
    "StepSolid",
    "StepText",
    "is_name",
    "member_doc",
    "step_string",
    "step_text",
    "with_members",
    "with_solid_names",
]
