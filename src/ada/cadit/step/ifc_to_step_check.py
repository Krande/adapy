"""Did everything an IFC file holds arrive in the STEP file made of it?

A STEP file can be written without an error and hold no solid a CAD program finds, or solids without their
colours. What is left out on the way is known in different places: the IFC reader knows the products it could not
read, the STEP writer the objects it left out or wrote as facets, and only the file itself says whether it holds a
solid and a colour at all. :func:`check_ifc_to_step` puts them together: it raises :class:`NoSolidsWritten` for a
file that lost all of them, and records anything less in the conversion report
(:mod:`ada.fem.formats.conversion_report`), from where each converter hands it to the user.

The file is scanned once, as text. It is not read by a CAD kernel: that costs as much as the conversion.
"""

from __future__ import annotations

import functools
import gzip
import pathlib
import re
from dataclasses import dataclass, field
from typing import BinaryIO

_STAGE = "IFC to STEP"
_CHUNK = 4 * 1024 * 1024
#: Kept for the next chunk, so that no statement looked for is cut: they are all short.
_OVERLAP = 512

_NUMBER = rb"\s*([-+.\dEe]+)\s*"
_STATEMENT = re.compile(
    rb"=\s*(?:"
    rb"(MANIFOLD_SOLID_BREP|BREP_WITH_VOIDS)\s*\("
    rb"|(SHELL_BASED_SURFACE_MODEL)\s*\("
    rb"|COLOUR_RGB\s*\(\s*'[^']*'\s*," + _NUMBER + rb"," + _NUMBER + rb"," + _NUMBER + rb"\)"
    rb"|DRAUGHTING_PRE_DEFINED_COLOUR\s*\(\s*'([a-z]+)'\s*\))"
)
_PREDEFINED = {
    "red": (1.0, 0.0, 0.0),
    "green": (0.0, 1.0, 0.0),
    "blue": (0.0, 0.0, 1.0),
    "yellow": (1.0, 1.0, 0.0),
    "magenta": (1.0, 0.0, 1.0),
    "cyan": (0.0, 1.0, 1.0),
    "black": (0.0, 0.0, 0.0),
    "white": (1.0, 1.0, 1.0),
}


class NoSolidsWritten(RuntimeError):
    """The IFC file holds solids, or shapes, and the STEP file made of it holds none."""


@dataclass
class StepContent:
    """What a STEP file states: its solids, its loose shells and its colours."""

    solids: int = 0
    shells: int = 0
    colours: set[tuple[float, float, float]] = field(default_factory=set)


def step_content(path: str | pathlib.Path) -> StepContent:
    """The :class:`StepContent` of a file, in one pass over its text."""
    found = StepContent()
    tail = b""
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(_CHUNK)
            window = tail + chunk
            limit = len(window) if not chunk else max(len(window) - _OVERLAP, 0)
            for m in _STATEMENT.finditer(window):
                if m.start() >= limit:
                    break
                if m.group(1):
                    found.solids += 1
                elif m.group(2):
                    found.shells += 1
                elif m.group(6):
                    if (named := _PREDEFINED.get(m.group(6).decode())) is not None:
                        found.colours.add(named)
                else:
                    found.colours.add(tuple(round(float(m.group(i)), 4) for i in (3, 4, 5)))
            if not chunk:
                return found
            tail = window[limit:]


def open_ifc_text(ifc_path: str | pathlib.Path) -> BinaryIO:
    """An IFC file's text to read in pieces. One compressed with gzip under a plain name is inflated piece by piece,
    as ``ada.cadit.ifc.store.open_ifc_file`` opens it too."""
    with open(ifc_path, "rb") as fh:
        compressed = fh.read(2) == b"\x1f\x8b"
    return gzip.open(ifc_path, "rb") if compressed else open(ifc_path, "rb")


def states_colours(ifc_path: str | pathlib.Path) -> bool:
    """Whether an IFC file has a colour in it, by its text alone."""
    tail = b""
    with open_ifc_text(ifc_path) as fh:
        while chunk := fh.read(_CHUNK):
            window = tail + chunk
            if b"IFCCOLOURRGB" in window:
                return True
            tail = window[-16:]
    return False


_MAPPED_ITEM = re.compile(rb"=\s*IFCMAPPEDITEM\s*\(", re.I)
_SURFACE_MODEL = re.compile(rb"=\s*IFC(?:SHELL|FACE)BASEDSURFACEMODEL\s*\(", re.I)


def surface_models(ifc_path: str | pathlib.Path) -> int:
    """How many surface models an IFC file states, by its text alone."""
    n, tail = 0, b""
    with open_ifc_text(ifc_path) as fh:
        while chunk := fh.read(_CHUNK):
            window = tail + chunk
            found = [m.end() for m in _SURFACE_MODEL.finditer(window)]
            n += len(found)
            tail = window[max(found[-1] if found else 0, len(window) - 64) :]
    return n


def has_mapped_items(ifc_path: str | pathlib.Path) -> bool:
    """Whether an IFC file has an IfcMappedItem, by which a shape may have several places."""
    tail = b""
    with open_ifc_text(ifc_path) as fh:
        while chunk := fh.read(_CHUNK):
            window = tail + chunk
            if _MAPPED_ITEM.search(window):
                return True
            tail = window[-64:]
    return False


def same_colour(a, b, tol: float = 0.01) -> bool:
    """Whether two colours are one, stated as they are or one of them as linear light: STEP writers do either."""
    return any(
        all(abs(x - y) <= tol for x, y in zip(p, q))
        for p, q in ((a, b), (tuple(map(_from_linear, a)), b), (a, tuple(map(_from_linear, b))))
    )


def _from_linear(c: float) -> float:
    c = min(max(float(c), 0.0), 1.0)
    return 12.92 * c if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055


def _is_exported(product) -> bool:
    """Whether a product has a shape that is written: an opening has one, and only its cut is."""
    return product.Representation is not None and not product.is_a("IfcFeatureElement")


def _is_body(rep) -> bool:
    return rep.RepresentationIdentifier in ("Body", "Facetation", None)


def _product_body_items(ifc_file):
    for product in ifc_file.by_type("IfcProduct"):
        if _is_exported(product):
            for rep in product.Representation.Representations:
                if _is_body(rep):
                    yield from rep.Items


def _is_type_library(ifc_file) -> bool:
    """Whether the bodies are those of the types: the reader takes them when no product is placed with one."""
    return next(_product_body_items(ifc_file), None) is None


def _type_body_items(ifc_file):
    for product_type in ifc_file.by_type("IfcTypeProduct"):
        for source in product_type.RepresentationMaps or ():
            if _is_body(source.MappedRepresentation):
                yield from source.MappedRepresentation.Items


def _bodies(ifc_file):
    """The items of every body representation of the exported products, each once; mapped ones resolved, at any
    depth."""
    seen = set()
    items = _type_body_items(ifc_file) if _is_type_library(ifc_file) else _product_body_items(ifc_file)
    for top in items:
        stack = [top]
        while stack:
            item = stack.pop()
            if item.id() in seen:
                continue
            seen.add(item.id())
            if item.is_a("IfcMappedItem"):
                stack.extend(reversed(item.MappingSource.MappedRepresentation.Items))
            else:
                yield item


class _InBodies:
    """Whether an item is one of :func:`_bodies`, or a part of one (an operand, a shell, a face).

    Asked from the item upwards, by what refers to it, so that the geometry of the file is not walked. What was
    found of an entity on the way is kept for the next item."""

    def __init__(self, ifc_file) -> None:
        self._file = ifc_file
        self._known: dict[int, bool] = {}

    def __contains__(self, item) -> bool:
        reached_from = {item.id(): None}
        stack = [item]
        while stack:
            entity = stack.pop()
            if self._known.get(entity.id()) or self._is_top(entity):
                step = entity.id()
                while step is not None:
                    self._known[step] = True
                    step = reached_from[step]
                return True
            if entity.id() in self._known:
                continue
            for user in self._users(entity):
                if user.id() not in reached_from:
                    reached_from[user.id()] = entity.id()
                    stack.append(user)
        self._known.update(dict.fromkeys(reached_from, False))
        return False

    def _users(self, entity):
        """What has ``entity`` as a part of its shape."""
        for user in self._file.get_inverse(entity):
            if user.is_a("IfcRepresentationItem"):
                if not user.is_a("IfcStyledItem"):
                    yield user
            elif user.is_a("IfcRepresentation") or user.is_a("IfcRepresentationMap"):
                yield user

    @functools.cached_property
    def _types(self) -> bool:
        return _is_type_library(self._file)

    def _is_top(self, entity) -> bool:
        """Whether ``entity`` is a body representation of a product, or the source of one of a type."""
        if entity.is_a("IfcRepresentation"):
            return _is_body(entity) and any(
                _is_exported(product)
                for shape in entity.OfProductRepresentation
                if shape.is_a("IfcProductDefinitionShape")
                for product in shape.ShapeOfProduct
            )
        return (
            self._types
            and entity.is_a("IfcRepresentationMap")
            and _is_body(entity.MappedRepresentation)
            and any(user.is_a("IfcTypeProduct") for user in self._file.get_inverse(entity))
        )


def _is_solid(item) -> bool:
    if item.is_a("IfcSolidModel") or item.is_a("IfcBooleanResult") or item.is_a("IfcCsgPrimitive3D"):
        return True
    if item.is_a("IfcTessellatedFaceSet") and getattr(item, "Closed", None) is True:
        from ada.cadit.ifc.read.geom.surfaces import (
            polygonal_face_set,
            triangulated_face_set,
        )
        from ada.geom.face_sets import closed_bodies

        if item.is_a("IfcTriangulatedFaceSet"):
            return bool(closed_bodies(triangulated_face_set(item)).bodies)
        if item.is_a("IfcPolygonalFaceSet"):
            return bool(closed_bodies(polygonal_face_set(item)).bodies)
        return True
    return False


def _by_type(ifc_file, name: str):
    """Entities of ``name`` in ``ifc_file``, or empty when the schema (e.g. IFC2X3) has no such entity."""
    try:
        return ifc_file.by_type(name)
    except RuntimeError:  # entity absent in older IFC schemas such as IFC2X3
        return ()


def _style_colours(ifc_file, style) -> set[tuple[float, float, float]]:
    """The colours of the surface styles in ``style``."""
    out = set()
    for surface in (s for s in ifc_file.traverse(style) if s.is_a("IfcSurfaceStyle")):
        for shading in surface.Styles:
            if shading.is_a("IfcSurfaceStyleShading") and shading.SurfaceColour is not None:
                c = shading.SurfaceColour
                out.add(tuple(round(float(v), 4) for v in (c.Red, c.Green, c.Blue)))
    return out


def _lost_colours(
    ifc_file,
    written: set[tuple[float, float, float]],
    bodies: _InBodies | None = None,
) -> list[tuple[float, float, float]]:
    """The colours on the bodies of the exported products, or on parts of them, that are not among ``written``.

    Where a colour is used is asked only of those that are not: they are few, or none."""
    of_style: dict[int, set] = {}
    arrived: dict[tuple, bool] = {}
    lost = set()
    bodies = _InBodies(ifc_file) if bodies is None else bodies
    for styled in ifc_file.by_type("IfcStyledItem"):
        if styled.Item is None:
            continue  # the style of a material
        missing = set()
        for style in styled.Styles or ():
            if style.id() not in of_style:
                of_style[style.id()] = _style_colours(ifc_file, style)
            missing |= of_style[style.id()]
        for c in missing - arrived.keys():
            arrived[c] = any(same_colour(c, w) for w in written)
        missing = {c for c in missing - lost if not arrived[c]}
        if missing and styled.Item in bodies:
            lost |= missing
    return sorted(lost)


def _lost_face_colours(
    ifc_file, written: set[tuple[float, float, float]], bodies: _InBodies
) -> tuple[list[tuple[float, float, float]], int]:
    """Per-face colours (IfcIndexedColourMap) on exported bodies that were not carried into STEP:
    returns ``(missing_colours, n_collapsed_sets)``."""
    missing: set[tuple[float, float, float]] = set()
    collapsed = 0
    for cmap in _by_type(ifc_file, "IfcIndexedColourMap"):
        if cmap.MappedTo is None or cmap.MappedTo not in bodies:
            continue
        colour_list = getattr(getattr(cmap, "Colours", None), "ColourList", None) or ()
        if not colour_list:
            continue
        indices = getattr(cmap, "ColourIndex", None) or ()
        valid = [int(i) for i in indices if 1 <= int(i) <= len(colour_list)]
        used = (
            {tuple(round(float(v), 4) for v in colour_list[i - 1]) for i in valid}
            if valid
            else {tuple(round(float(v), 4) for v in c) for c in colour_list}
        )
        if len(used) > 1:
            collapsed += 1
        for c in used:
            if not any(same_colour(c, w) for w in written):
                missing.add(c)
    return sorted(missing), collapsed


def _omitted_textures(ifc_file, bodies: _InBodies) -> int:
    """Count of exported bodies carrying surface textures (IfcIndexedTextureMap or IfcSurfaceStyleWithTextures)."""
    seen: set[int] = set()
    for tmap in _by_type(ifc_file, "IfcIndexedTextureMap"):
        if tmap.MappedTo is not None and tmap.MappedTo in bodies:
            seen.add(tmap.MappedTo.id())
    for styled in ifc_file.by_type("IfcStyledItem"):
        if styled.Item is None or styled.Item.id() in seen:
            continue
        if any(
            s.is_a("IfcSurfaceStyleWithTextures") for style in styled.Styles or () for s in ifc_file.traverse(style)
        ):
            if styled.Item in bodies:
                seen.add(styled.Item.id())
    return len(seen)


def _hex(colour) -> str:
    return "#" + "".join(f"{round(min(max(c, 0.0), 1.0) * 255):02x}" for c in colour)


def check_ifc_to_step(ifc_file, step_path: str | pathlib.Path, stats: dict | None = None) -> StepContent:
    """Compare the STEP file at ``step_path`` with the opened IFC file (``ifcopenshell.file``) it was made from.

    ``stats``: what the STEP writer says of its own output (``Part.to_stp``). Raises :class:`NoSolidsWritten` when
    the IFC file holds solids and the STEP file none, or when nothing was written at all. Anything less that was
    lost is recorded in the current conversion report."""
    from ada.fem.formats import conversion_report

    report = conversion_report.current()
    content = step_content(step_path)
    _record_stats(report, stats or {})

    if not content.solids:
        if any(_is_solid(item) for item in _bodies(ifc_file)):
            raise NoSolidsWritten(
                "the IFC file holds solids, and none of them could be written to STEP" + _why(stats or {})
            )
        if not content.shells and not (stats or {}).get("emitted"):
            raise NoSolidsWritten("the IFC file holds no shape that can be written to STEP" + _why(stats or {}))
        report.approximated(
            _STAGE, "solids", "", "the STEP file holds no solid: the IFC file has only surfaces or curves"
        )

    bodies = _InBodies(ifc_file)
    if lost := _lost_colours(ifc_file, content.colours, bodies):
        report.omitted(
            _STAGE,
            "colours",
            ", ".join(_hex(c) for c in lost[:10]) + (" ..." if len(lost) > 10 else ""),
            "colour(s) of the IFC file that no shape in the STEP file has",
            count=len(lost),
        )
    lost_face, collapsed_sets = _lost_face_colours(ifc_file, content.colours, bodies)
    if lost_face or collapsed_sets:
        subject = ", ".join(_hex(c) for c in lost_face[:10]) + (" ..." if len(lost_face) > 10 else "")
        report.omitted(
            _STAGE,
            "face colours",
            subject or f"{collapsed_sets} face set(s)",
            "per-face colours (IfcIndexedColourMap) were reduced to one colour per body",
            count=max(len(lost_face), collapsed_sets),
        )
    if n_textures := _omitted_textures(ifc_file, bodies):
        report.omitted(
            _STAGE,
            "textures",
            f"{n_textures} textured body(ies)",
            "STEP does not carry surface textures",
            count=n_textures,
        )
    return content


def _why(stats: dict) -> str:
    reasons = stats.get("reasons")
    return f" ({', '.join(f'{n} x {why}' for why, n in reasons.items())})" if reasons else ""


def _record_stats(report, stats: dict) -> None:
    from .write.ap242_stream import name_list

    if skipped := stats.get("skipped"):
        report.omitted(
            _STAGE, "shapes", name_list(stats.get("skipped_names", [])), "left out" + _why(stats), count=skipped
        )
    if faceted := stats.get("faceted"):
        report.approximated(
            _STAGE,
            "shapes",
            name_list(stats.get("faceted_names", [])),
            "written as flat triangles, not with exact surfaces",
            count=faceted,
        )
    if shells := stats.get("shells"):
        report.approximated(
            _STAGE,
            "shapes",
            name_list(stats.get("shell_names", [])),
            "written as open faces, not as a solid",
            count=shells,
        )


def findings_as_lines(report) -> list[str]:
    """What a user has to know of a conversion report, a line for each finding, the worst first."""
    from ada.fem.formats.conversion_report import ACTIONABLE

    return [
        f"{f.count} {f.keyword}: {f.reason}" + (f": {f.subject}" if f.subject else "")
        for kind in ACTIONABLE
        for f in report.of_kind(kind)
    ]


__all__ = [
    "has_mapped_items",
    "NoSolidsWritten",
    "StepContent",
    "check_ifc_to_step",
    "findings_as_lines",
    "open_ifc_text",
    "same_colour",
    "states_colours",
    "step_content",
    "surface_models",
]
