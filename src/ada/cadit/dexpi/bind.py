"""Bind a P&ID to a procedural model that already exists.

:func:`ada.cadit.dexpi.read.to_procedural.dexpi_to_procedural_doc` *generates* a model from a P&ID:
it sizes the equipment from class defaults, lays it out on generated decks and routes the lot. That
is the right tool when there is no model yet. When there is one -- rooms drawn, equipment placed by
someone who knows where it goes -- the P&ID should not move anything. It should say what the
equipment *is connected to*. That is this module.

:func:`bind_dexpi` takes the procedural document and a DEXPI file (Proteus XML 1.3/1.4 or DEXPI
2.0) and returns a new document in which:

* every DEXPI equipment that matches a model equipment (by tag = ``NAME``, then by a forgiving
  comparison, or by an explicit ``mapping``) has its nozzles as ``PORTS`` on that row, placed on
  the row's **own** box (``LX``/``LY``/``LZ``) by the same per-class nozzle strategies the generator
  uses -- a pump's suction on its ``-X`` side, its discharge on top;
* every piping segment whose two ends are both on bound equipment is a system (``NAME`` = line
  number / segment number, ``NOMINAL_DIAMETER`` = the line size), which the compiler routes
  between those ports like any hand-made system;
* ``doc["dexpi"]`` records what was read and what became of each equipment and line, so the
  viewer can show bound and unbound items, and a re-import can replace what the last one wrote.

Nothing is placed, resized or created in the model. A line with an end on unbound equipment, on an
off-page connector or on a branch fitting is *not* added; it is listed with the reason. Re-binding
replaces the previous import's ports and systems (they are marked) and leaves hand-made ones alone.

DEXPI schematic coordinates are not used: a P&ID's positions are drawing millimetres.
"""

from __future__ import annotations

import copy
import dataclasses
import pathlib
import re
import xml.etree.ElementTree as ET
from typing import Any, Literal, Mapping

from . import attributes, class_table
from .equipment_list import equipment_items
from .model import DexpiDocument, ItemKind
from .read.procedural import ResolvedDexpi, dexpi_to_resolved
from .read.procedural.reports import DexpiImportReport
from .store import read_dexpi

__all__ = [
    "DEXPI_SOURCE",
    "DexpiBinding",
    "EquipmentBinding",
    "LineBinding",
    "bind_dexpi",
    "match_equipment",
    "normalize_tag",
]

#: The ``source`` stamped on every port and the key under every system's and row's ``METADATA``
#: that a binding wrote, so the next binding knows what it may replace.
DEXPI_SOURCE = "dexpi"

MatchKind = Literal["mapping", "exact", "normalized"]

_NON_ALNUM = re.compile(r"[^0-9a-z]+")


def normalize_tag(text: str) -> str:
    """A tag compared the forgiving way: case, spaces, dashes and underscores do not count, so
    ``P-101``, ``p101`` and ``P_101`` are the same equipment."""
    return _NON_ALNUM.sub("", str(text).lower())


@dataclasses.dataclass
class EquipmentBinding:
    """One DEXPI equipment and the model equipment it was bound to (``None`` when unbound)."""

    name: str
    tag: str | None
    dexpi_id: str | None
    dexpi_class: str | None
    description: str | None
    bound_to: str | None
    match: MatchKind | None
    ports: list[str]

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class LineBinding:
    """One P&ID run (a segment, a branched group or a signal line) and what became of it."""

    name: str
    type: str
    status: Literal["wired", "unbound"]
    ends: list[dict]
    line_number: str | None = None
    nominal_diameter: float | None = None
    piping_class: str | None = None
    reason: str | None = None

    def as_dict(self) -> dict:
        return dataclasses.asdict(self)


@dataclasses.dataclass
class DexpiBinding:
    """The result of :func:`bind_dexpi`: the bound document and what was bound."""

    doc: dict
    equipment: list[EquipmentBinding]
    lines: list[LineBinding]
    unmatched_model_equipment: list[str]
    report: DexpiImportReport
    source: str | None = None
    flavour: str = ""

    @property
    def wired(self) -> list[LineBinding]:
        return [line for line in self.lines if line.status == "wired"]

    @property
    def unbound(self) -> list[LineBinding]:
        return [line for line in self.lines if line.status == "unbound"]

    def summary(self) -> str:
        bound = sum(1 for eq in self.equipment if eq.bound_to)
        return (
            f"{bound} of {len(self.equipment)} P&ID equipment bound, "
            f"{len(self.wired)} of {len(self.lines)} line(s) wired"
        )

    def as_dict(self) -> dict:
        """What ``doc["dexpi"]["binding"]`` holds."""
        return {
            "equipment": [eq.as_dict() for eq in self.equipment],
            "lines": [line.as_dict() for line in self.lines],
            "unmatched_model_equipment": list(self.unmatched_model_equipment),
            "summary": self.summary(),
        }


def match_equipment(
    dexpi_names: list[str],
    model_names: list[str],
    mapping: Mapping[str, str | None] | None = None,
) -> dict[str, tuple[str | None, MatchKind | None]]:
    """``{dexpi name: (model name or None, how it matched)}``.

    In order of precedence: an explicit ``mapping`` entry (``None`` or ``""`` keeps that item
    unbound on purpose, a name not in the model is ignored), the same name, then the same
    :func:`normalize_tag`. A model equipment is bound to at most one P&ID item -- the first to claim
    it, in the order above, then in ``dexpi_names`` order -- and an ambiguous forgiving match (two
    model names normalising alike) binds nothing.
    """
    mapping = dict(mapping or {})
    model = list(model_names)
    model_set = set(model)
    taken: set[str] = set()
    out: dict[str, tuple[str | None, MatchKind | None]] = {name: (None, None) for name in dexpi_names}

    for name in dexpi_names:
        if name not in mapping:
            continue
        target = mapping[name]
        if target and target in model_set and target not in taken:
            out[name] = (target, "mapping")
            taken.add(target)

    pending = [name for name in dexpi_names if name not in mapping]
    for name in pending:
        if name in model_set and name not in taken:
            out[name] = (name, "exact")
            taken.add(name)

    by_normal: dict[str, list[str]] = {}
    for target in model:
        by_normal.setdefault(normalize_tag(target), []).append(target)
    for name in pending:
        if out[name][0] is not None:
            continue
        candidates = [t for t in by_normal.get(normalize_tag(name), []) if t not in taken]
        if len(candidates) == 1:
            out[name] = (candidates[0], "normalized")
            taken.add(candidates[0])
    return out


def _read(source: Any, source_name: str | None) -> DexpiDocument:
    if isinstance(source, DexpiDocument):
        return source
    if isinstance(source, (bytes, bytearray)):
        doc = read_dexpi(ET.ElementTree(ET.fromstring(bytes(source))))
    elif isinstance(source, str) and source.lstrip().startswith("<"):
        doc = read_dexpi(ET.ElementTree(ET.fromstring(source)))
    else:
        doc = read_dexpi(pathlib.Path(source))
        source_name = source_name or pathlib.Path(source).name
    if source_name:
        doc.source = source_name
    return doc


def _row_name(row: Any) -> str | None:
    if isinstance(row, dict) and row.get("NAME"):
        return str(row["NAME"])
    return None


def _strip_previous(doc: dict) -> None:
    """Remove what an earlier binding wrote: its ports, its row metadata and its systems."""
    for row in doc.get("equipments") or []:
        if not isinstance(row, dict):
            continue
        ports = row.get("PORTS")
        if ports:
            kept = [p for p in ports if not (isinstance(p, dict) and p.get("source") == DEXPI_SOURCE)]
            if kept:
                row["PORTS"] = kept
            else:
                row.pop("PORTS", None)
        meta = row.get("METADATA")
        if isinstance(meta, dict) and DEXPI_SOURCE in meta:
            meta = {k: v for k, v in meta.items() if k != DEXPI_SOURCE}
            if meta:
                row["METADATA"] = meta
            else:
                row.pop("METADATA", None)
    doc["systems"] = [
        row
        for row in doc.get("systems") or []
        if not (isinstance(row, dict) and isinstance(row.get("METADATA"), dict) and row["METADATA"].get(DEXPI_SOURCE))
    ]


def _line_size(dexpi: DexpiDocument, segment_item, ports: list[dict], components: list) -> float | None:
    """The run's nominal diameter: the segment's own, else its line's, else the largest of its two
    nozzles', else the largest of its in-line components'."""
    size = attributes.nominal_diameter_of(segment_item)
    if size:
        return size
    parent = next((item for item in dexpi.ancestors(segment_item.id) if item.kind is ItemKind.PIPING_SYSTEM), None)
    if parent is not None:
        size = attributes.nominal_diameter_of(parent)
        if size:
            return size
    sizes = [float(p["nominal_diameter"]) for p in ports if p and p.get("nominal_diameter")]
    if sizes:
        return max(sizes)
    sizes = [s for s in (attributes.nominal_diameter_of(item) for item in components) if s]
    return max(sizes) if sizes else None


def bind_dexpi(
    source: Any,
    base_doc: dict,
    *,
    mapping: Mapping[str, str | None] | None = None,
    source_name: str | None = None,
    inline_components: Literal["metadata", "equipment"] = "metadata",
) -> DexpiBinding:
    """Bind the P&ID ``source`` to the equipment of the procedural document ``base_doc``.

    ``source`` is a path, the file's bytes or text, or an already-read
    :class:`~ada.cadit.dexpi.model.DexpiDocument`. ``mapping`` is ``{P&ID equipment name: model
    equipment NAME}`` for what the names do not match by themselves (a P&ID equipment's name is its
    tag; ``None`` keeps it unbound). ``base_doc`` is not modified; the bound document is
    :attr:`DexpiBinding.doc`. See the module docstring for what is and is not written.
    """
    dexpi = _read(source, source_name)
    doc = copy.deepcopy(dict(base_doc or {}))
    _strip_previous(doc)

    rows = {name: row for row in doc.get("equipments") or [] if (name := _row_name(row))}

    # First pass: names and identities only (the tag-based names do not depend on sizes).
    probe = dexpi_to_resolved(dexpi, inline_components=inline_components)
    real_ids = {item.id for item in equipment_items(dexpi)}
    names = [item.name for item in probe.items]
    matches = match_equipment(names, list(rows), mapping)

    # Second pass: each bound item's nozzles laid out on the MODEL's box, not the class default.
    dexpi_id_of = {name: (probe.provenance.get(name) or {}).get("dexpi", {}).get("dexpi_id") for name in names}
    bbox_by_id: dict[str, dict] = {}
    for name, (target, _) in matches.items():
        row = rows.get(target) if target else None
        dexpi_id = dexpi_id_of.get(name)
        if row is None or dexpi_id not in real_ids:
            continue
        try:
            bbox = {k: float(row[key]) for k, key in (("lx", "LX"), ("ly", "LY"), ("lz", "LZ"))}
        except (KeyError, TypeError, ValueError):
            continue
        if all(v > 0 for v in bbox.values()):
            bbox_by_id[dexpi_id] = {"bbox": bbox}

    def _definitions(item):
        return bbox_by_id.get(item.id)

    resolved: ResolvedDexpi = dexpi_to_resolved(dexpi, definitions=_definitions, inline_components=inline_components)
    slug_of = {item.name: item.type_slug for item in resolved.items}

    equipment: list[EquipmentBinding] = []
    ports_of: dict[str, list[dict]] = {}
    for name in [item.name for item in resolved.items]:
        target, kind = matches.get(name, (None, None))
        catalog_doc = resolved.catalog.get(slug_of.get(name) or "") or {}
        ports = [dict(p) for p in catalog_doc.get("ports") or []]
        provenance = (resolved.provenance.get(name) or {}).get("dexpi", {})
        dexpi_id = provenance.get("dexpi_id")
        item = dexpi.items.get(dexpi_id) if dexpi_id else None
        equipment.append(
            EquipmentBinding(
                name=name,
                tag=provenance.get("tag") or (item.tag if item is not None else None),
                dexpi_id=dexpi_id,
                dexpi_class=provenance.get("dexpi_class")
                or (class_table.resolve(item.class_name) if item is not None else None),
                description=attributes.description_of(item) if item is not None else None,
                bound_to=target,
                match=kind,
                ports=[p["name"] for p in ports],
            )
        )
        if target is None:
            continue
        ports_of[name] = ports
        row = rows[target]
        own = [p for p in row.get("PORTS") or [] if isinstance(p, dict)]
        names_new = {p["name"] for p in ports}
        row["PORTS"] = [p for p in own if p.get("name") not in names_new] + [
            {**{k: v for k, v in p.items() if v is not None}, "source": DEXPI_SOURCE} for p in ports
        ]
        meta = dict(row.get("METADATA") or {})
        meta[DEXPI_SOURCE] = {**provenance, "name": name}
        row["METADATA"] = meta

    bound = {eq.name: eq.bound_to for eq in equipment if eq.bound_to}
    port_by = {(name, p["name"]): p for name, ports in ports_of.items() for p in ports}

    lines: list[LineBinding] = []
    systems: list[dict] = []
    for spec in resolved.segments:
        entity = spec.entity
        meta = copy.deepcopy(entity.METADATA or {})
        dexpi_meta = dict(meta.get(DEXPI_SOURCE) or {})
        ends = [
            {"equipment": end.equipment, "port": end.port, "site": end.site, "bound_to": bound.get(end.equipment or "")}
            for end in spec.ends
        ]
        problems = []
        for end in spec.ends:
            if end.site is not None:
                problems.append(f"ends at off-page connector {end.site!r}, which has no place in the model")
            elif end.equipment not in bound:
                problems.append(f"{end.equipment!r} is not bound to equipment in the model")
        line_ports = [port_by.get((end.equipment, end.port)) for end in spec.ends if end.equipment in bound]
        size = (
            _line_size(dexpi, spec.item, [p for p in line_ports if p], spec.components)
            if entity.TYPE == "piping"
            else None
        )
        line = LineBinding(
            name=entity.NAME,
            type=entity.TYPE,
            status="unbound" if problems else "wired",
            ends=ends,
            line_number=dexpi_meta.get("line_number"),
            nominal_diameter=round(size, 6) if size else None,
            piping_class=dexpi_meta.get("piping_class"),
            reason="; ".join(dict.fromkeys(problems)) or None,
        )
        lines.append(line)
        if problems:
            continue
        dexpi_meta["source"] = resolved.source
        meta[DEXPI_SOURCE] = dexpi_meta
        row: dict = {
            "NAME": entity.NAME,
            "TYPE": entity.TYPE,
            "CONNECTIONS": [{"EQUIPMENT": bound[end.equipment], "PORT": end.port} for end in spec.ends],
            "METADATA": meta,
        }
        if entity.MEDIUM:
            row["MEDIUM"] = entity.MEDIUM
        if line.nominal_diameter:
            row["NOMINAL_DIAMETER"] = line.nominal_diameter
        if entity.STRUCTURE_NAME:
            row["STRUCTURE_NAME"] = entity.STRUCTURE_NAME
        systems.append(row)

    existing = {r.get("NAME"): i for i, r in enumerate(doc.get("systems") or []) if isinstance(r, dict)}
    merged = list(doc.get("systems") or [])
    for row in systems:
        if row["NAME"] in existing:
            # A hand-made system of the same name: the P&ID's run replaces it, as a re-import does.
            merged[existing[row["NAME"]]] = row
        else:
            merged.append(row)
    doc["systems"] = merged

    bound_targets = set(bound.values())
    binding = DexpiBinding(
        doc=doc,
        equipment=equipment,
        lines=lines,
        unmatched_model_equipment=[name for name in rows if name not in bound_targets],
        report=resolved.report,
        source=resolved.source,
        flavour=resolved.flavour,
    )
    doc[DEXPI_SOURCE] = {
        "mode": "bind",
        "source": resolved.source,
        "flavour": resolved.flavour,
        "reader_warnings": list(resolved.warnings),
        "report": resolved.report.as_dict(),
        # The explicit choices, kept so a re-import of an edited P&ID makes them again.
        "mapping": {k: (v or None) for k, v in dict(mapping or {}).items() if k in matches},
        "binding": binding.as_dict(),
    }
    return binding
