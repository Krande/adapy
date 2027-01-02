"""Products the native IFC stream leaves out or has no one body of, read with ifcopenshell instead.

Two kinds. adacpp's ``IfcNgeomStream`` leaves out every product with a parametric profile it does not know, and its
member scan gives at most the dimensions of such a profile, not where it is. And it refuses a body of several items
unless all are B-reps, whose faces it gives as one face set, which is no solid. Each of these products is read as the
ifcopenshell reader reads it, and all others stay with the native reader. A file without such a profile or body is not
opened here: that is found by its text. Where ifcopenshell is not installed the products stay as the stream has them,
and the native reader reports those left out.
"""

from __future__ import annotations

import pathlib
import re
from contextlib import contextmanager
from typing import TYPE_CHECKING, Callable, Container, Iterator, NamedTuple

from ada.config import logger

from .faceted_bodies import SEVERAL_ITEMS, text_has

if TYPE_CHECKING:
    from ada import Part
    from ada.cadit.ifc.store import IfcStore

__all__ = ["NOT_IN_STREAM", "SeveralItems", "add_left_out", "products_of_several_items", "read_several_items"]

#: The profiles this adapy reads and the stream does not
NOT_IN_STREAM = ("IfcLShapeProfileDef", "IfcAsymmetricIShapeProfileDef")


def _names_a_profile(ifc_path) -> bool:
    """Whether the text of a file has one of :data:`NOT_IN_STREAM`"""
    words = [name.upper().encode() for name in NOT_IN_STREAM]
    return text_has(ifc_path, re.compile(b"|".join(words)), max(map(len, words)))


class SeveralItems(NamedTuple):
    """The products whose body has several items that are read as one here"""

    store: IfcStore | None = None  #: what the file was opened in, None where it was not
    objects: dict[str, tuple[tuple[str, ...], object]] = {}  #: by GlobalId: the names of what holds it, and the object


def _candidates(ifc_path) -> tuple[IfcStore, list] | None:
    """The products whose body lists several items, with the store the file was opened in; None where there is none or
    ifcopenshell is not installed"""
    from ada.cadit.ifc.backend import IfcOpenShellBackend

    from .read_shapes import all_items

    if not text_has(ifc_path, SEVERAL_ITEMS, 256) or not IfcOpenShellBackend().available():
        return None
    store = _store_of(ifc_path)
    products = (p for p in store.f.by_type("IfcProduct") if not p.is_a("IfcOpeningElement"))
    return store, [p for p in products if len(all_items(p)) > 1]


def products_of_several_items(ifc_path: str | pathlib.Path, among: set[str]) -> set[str]:
    """The GlobalIds ``among`` those given of the products whose body has several items that are read as one here"""
    from .read_shapes import python_geometries, reads_as_one

    try:
        _, products = _candidates(ifc_path) or (None, ())
        return {p.GlobalId for p in products if p.GlobalId in among and reads_as_one(p, python_geometries(p))}
    except Exception as exc:  # noqa: BLE001 - what the caller has is left to it
        logger.warning(f"{ifc_path} could not be searched for bodies of several items ({exc})")
        return set()


def read_several_items(ifc_path: str | pathlib.Path, besides: Container[str] = ()) -> SeveralItems:
    """Read the products whose body has several items, those that come as one body, ``besides`` those of these
    GlobalIds. Not the instances of one mapped item, which the stream gives as they are."""
    from ada.fem.formats import conversion_report

    try:
        store, products = _candidates(ifc_path) or (None, ())
        products = [p for p in products if p.GlobalId not in besides]
        objects = {}
        if products:
            with _reading(store) as reader:
                for product in products:
                    with conversion_report.collect() as findings:
                        obj = reader.import_product(product)
                    if obj is not None and product.id() in store.read_as_one:
                        conversion_report.current().absorb(findings)
                        objects[product.GlobalId] = _path_of(product), _let_go_of_file(obj)
        return SeveralItems(store, objects)
    except Exception as exc:  # noqa: BLE001 - the native reader's own objects are left, and what it reports
        logger.warning(f"native IFC reader: {ifc_path} could not be searched for bodies of several items ({exc})")
        return SeveralItems()


@contextmanager
def _reading(store: IfcStore):
    from .geom.placement import shared_parent_placements
    from .read_color import styles_looked_up_once
    from .read_ifc import IfcReader

    with shared_parent_placements(), styles_looked_up_once():
        yield IfcReader(store)


def _let_go_of_file(obj):
    """``obj``, which else keeps the whole file opened here in the model"""
    for holds_file in (obj, getattr(obj, "material", None)):
        if holds_file is not None:
            holds_file._ifc_store = None
    return obj


def _store_of(ifc_path) -> IfcStore:
    from ada import Assembly
    from ada.cadit.ifc.store import IfcStore

    store = IfcStore(ifc_file_path=ifc_path, assembly=Assembly("left_out"))
    store.use_units_of_assembly()
    return store


def add_left_out(
    ifc_path: str | pathlib.Path,
    in_stream: set[str],
    parent_of: Callable[[tuple[str, ...]], Part],
    several: SeveralItems = SeveralItems(),
) -> tuple[int, int]:
    """Add the products ``several``, and those of a file with a profile the stream does not know, except those whose
    GlobalId is ``in_stream``, in metres as the native reader has them. Each goes to the Part ``parent_of`` gives for
    the names of what holds it, from below the project down. Returns how many were added, and how many that reader
    could not read, and said so."""
    from ada.cadit.ifc.backend import IfcOpenShellBackend
    from ada.fem.formats import conversion_report

    from .reader_utils import add_to_parent

    for path, obj in several.objects.values():
        add_to_parent(parent_of(path), obj)
    added, unreadable = len(several.objects), 0
    with conversion_report.collect() as findings:
        try:
            if _names_a_profile(ifc_path) and IfcOpenShellBackend().available():
                store = several.store or _store_of(ifc_path)
                for was_read in _add_with_ifcopenshell(store, in_stream | several.objects.keys(), parent_of):
                    added += was_read
                    unreadable += not was_read
        except Exception as exc:  # noqa: BLE001 - what was read stays, and the native reader reports the rest
            logger.warning(f"native IFC reader: {ifc_path} could not be read with ifcopenshell either ({exc})")
    report = conversion_report.current()
    report.absorb(findings)
    if added:
        why = "read with ifcopenshell: the native reader does not know their profile, or has no one body of their items"
        report.note("native IFC reader", "IfcProduct", pathlib.Path(ifc_path).name, why, count=added)
    return added, unreadable


def _add_with_ifcopenshell(store, in_stream: set[str], parent_of) -> Iterator[bool]:
    """Read and add one product after the other: whether it could be read."""
    from .reader_utils import add_to_parent

    with _reading(store) as reader:
        for product in store.f.by_type("IfcProduct"):
            if product.is_a("IfcOpeningElement") or product.Representation is None or product.GlobalId in in_stream:
                continue
            if not _has_profile(product):
                continue
            obj = reader.import_product(product)
            if obj is None:
                yield False
                continue
            add_to_parent(parent_of(_path_of(product)), _let_go_of_file(obj))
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
