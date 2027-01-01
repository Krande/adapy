"""Products the native IFC stream leaves out because of their profile, read with ifcopenshell instead.

adacpp's ``IfcNgeomStream`` leaves out every product with a parametric profile it does not know, and its member scan
gives at most the dimensions of such a profile, not where it is. So each of these products is read as the ifcopenshell
reader reads it, and all others stay with the native reader. A file without such a profile is not opened here: that is
found by its text. Where ifcopenshell is not installed the products stay left out, and the native reader reports them.
"""

from __future__ import annotations

import pathlib
from typing import TYPE_CHECKING, Callable, Iterator

from ada.config import logger

if TYPE_CHECKING:
    from ada import Part

__all__ = ["NOT_IN_STREAM", "add_left_out"]

#: The profiles this adapy reads and the stream does not
NOT_IN_STREAM = ("IfcLShapeProfileDef", "IfcAsymmetricIShapeProfileDef")

_CHUNK = 4 * 1024 * 1024


def _names_a_profile(ifc_path) -> bool:
    """Whether the text of a file has one of :data:`NOT_IN_STREAM`"""
    from ada.cadit.step.ifc_to_step_check import open_ifc_text

    words = [name.upper().encode() for name in NOT_IN_STREAM]
    keep = max(map(len, words)) - 1
    tail = b""
    with open_ifc_text(ifc_path) as fh:
        while chunk := fh.read(_CHUNK):
            window = tail + chunk
            if any(word in window for word in words):
                return True
            tail = window[-keep:]
    return False


def add_left_out(
    ifc_path: str | pathlib.Path, in_stream: set[str], parent_of: Callable[[tuple[str, ...]], Part]
) -> tuple[int, int]:
    """Add the products of a file with a profile the stream does not know, except those whose GlobalId is ``in_stream``,
    in metres as the native reader has them. Each goes to the Part ``parent_of`` gives for the names of what holds it,
    from below the project down. Returns how many were added, and how many that reader could not read, and said so."""
    from ada.cadit.ifc.backend import IfcOpenShellBackend
    from ada.fem.formats import conversion_report

    added = unreadable = 0
    with conversion_report.collect() as findings:
        try:
            if _names_a_profile(ifc_path) and IfcOpenShellBackend().available():
                for was_read in _add_with_ifcopenshell(ifc_path, in_stream, parent_of):
                    added += was_read
                    unreadable += not was_read
        except Exception as exc:  # noqa: BLE001 - what was read stays, and the native reader reports the rest
            logger.warning(f"native IFC reader: {ifc_path} could not be read with ifcopenshell either ({exc})")
    report = conversion_report.current()
    report.absorb(findings)
    if added:
        why = "read with ifcopenshell: the native reader does not know their profile"
        report.note("native IFC reader", "IfcProduct", pathlib.Path(ifc_path).name, why, count=added)
    return added, unreadable


def _add_with_ifcopenshell(ifc_path, in_stream: set[str], parent_of) -> Iterator[bool]:
    """Read and add one product after the other: whether it could be read."""
    from ada import Assembly
    from ada.cadit.ifc.store import IfcStore

    from .geom.placement import shared_parent_placements
    from .read_ifc import IfcReader
    from .reader_utils import add_to_parent

    store = IfcStore(ifc_file_path=ifc_path, assembly=Assembly("left_out"))
    store.use_units_of_assembly()
    reader = IfcReader(store)
    with shared_parent_placements():
        for product in store.f.by_type("IfcProduct"):
            if product.is_a("IfcOpeningElement") or product.Representation is None or product.GlobalId in in_stream:
                continue
            if not _has_profile(product):
                continue
            obj = reader.import_product(product)
            if obj is None:
                yield False
                continue
            for holds_file in (obj, getattr(obj, "material", None)):
                if holds_file is not None:
                    holds_file._ifc_store = None  # else the model keeps the whole file opened here
            add_to_parent(parent_of(_path_of(product)), obj)
            yield True


def _has_profile(product) -> bool:
    """Whether one of :data:`NOT_IN_STREAM` is in the body of a product, or of an opening in it"""
    openings = [rel.RelatedOpeningElement for rel in getattr(product, "HasOpenings", None) or ()]
    return any(
        entity.is_a(name)
        for shape in (p.Representation for p in (product, *openings))
        if shape is not None
        for entity in product.file.traverse(shape)
        for name in NOT_IN_STREAM
    )


def _path_of(product) -> tuple[str, ...]:
    from .reader_utils import get_parent

    names = []
    while (product := get_parent(product)) is not None and not product.is_a("IfcProject"):
        names.append(product.Name or f"asm_{product.id()}")  # as the native reader names one without a name
    return tuple(reversed(names))
