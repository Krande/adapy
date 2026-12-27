"""How many beams and plates the reader makes of a Genie XML, without making them."""

from __future__ import annotations

import pathlib
import tempfile
import xml.etree.ElementTree as ET

from ada.cadit.gxml.read.helpers import (
    _read_inline_polygon,
    inline_polygon_elems,
    merged_face_outline,
    plate_face_refs,
)
from ada.cadit.gxml.read.read_beams import _guide_length, segments_along_beam
from ada.cadit.gxml.read.read_materials import get_materials
from ada.cadit.gxml.sat_helpers import write_sat_text_of_root
from ada.cadit.gxml.store import HOLE_INTERIOR_FACES_PATH
from ada.cadit.sat.store import SatReaderFactory
from ada.config import Config


def count_beams_and_plates(xml_root: ET.Element) -> tuple[int, int]:
    """The number of beams and of plates the reader makes of the model in ``xml_root``.

    A beam element gives a beam for each of its segments, and a plate element one plate or one for each face
    (:func:`ada.cadit.gxml.read.helpers.merged_face_outline`). The ACIS body is read for its face names, and for the
    outlines of the faces that share an element with others: nothing else depends on their shape. A face the body
    does not have gives no plate. One it has counts, also where the reader then finds its outline unusable."""
    from ada import Part

    part = Part("count")
    materials = set(get_materials(xml_root, part).name_map)

    def is_read(el: ET.Element) -> bool:
        ref = el.get("material_ref")
        return ref is None or ref in materials

    beams = 0
    for tag in ("straight_beam", "curved_beam"):
        for el in xml_root.iter(tag):
            for seg in segments_along_beam(el):
                # a straight segment without a length gives no beam
                has_length = seg.tag == "curved_segment" or _guide_length(seg) >= part.nodes._point_tol
                beams += is_read(seg) and has_length

    holes = {f.attrib["face_ref"] for f in xml_root.iterfind(HOLE_INTERIOR_FACES_PATH)}
    plates = 0
    faces_of_elements = []
    for tag in ("flat_plate", "curved_shell"):
        for el in xml_root.iter(tag):
            if not is_read(el):
                continue
            refs = plate_face_refs(el, holes)
            if refs:
                faces_of_elements.append(refs)
            else:
                plates += sum(len(_read_inline_polygon(poly)) >= 3 for poly in inline_polygon_elems(el))
    return beams, plates + _count_plates_of_faces(xml_root, faces_of_elements)


def _count_plates_of_faces(xml_root: ET.Element, faces_of_elements: list[list[str]]) -> int:
    if not faces_of_elements:
        return 0
    with tempfile.TemporaryDirectory(prefix="ada-gxml-count-") as tmp:
        sat_file = pathlib.Path(tmp) / "body.sat"
        write_sat_text_of_root(xml_root, sat_file)
        factory = SatReaderFactory(sat_file)
        named = factory.named_faces()

    shared = {ref for refs in faces_of_elements if len(refs) > 1 for ref in refs}
    records = [named[ref] for ref in shared if ref in named]
    if Config().gxml_import_advanced_faces is True:
        flat, curved = factory.read_flat_and_curved(records)
    else:
        flat, curved = factory.iter_flat_plates(records), {}
    outlines = {**{name: points for name, points, _ in flat}, **curved}
    factory.release()

    n = 0
    for refs in faces_of_elements:
        n += 1 if merged_face_outline(refs, outlines) is not None else sum(ref in named for ref in refs)
    return n
