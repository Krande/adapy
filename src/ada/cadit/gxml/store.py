from __future__ import annotations

import pathlib

from ada import Part
from ada.cadit.gxml.read.helpers import (
    apply_mass_density_factors,
    yield_plate_elems_to_plate,
)
from ada.cadit.gxml.read.read_bcs import get_boundary_conditions
from ada.cadit.gxml.read.read_beams import el_to_beam
from ada.cadit.gxml.read.read_equipment import get_equipment
from ada.cadit.gxml.read.read_joints import get_joints
from ada.cadit.gxml.read.read_loads import get_loads
from ada.cadit.gxml.read.read_masses import get_masses
from ada.cadit.gxml.read.read_materials import get_materials
from ada.cadit.gxml.read.read_sections import get_sections
from ada.cadit.gxml.read.read_sets import get_sets
from ada.cadit.gxml.sat_helpers import TemporarySatFile, write_sat_text_of_root
from ada.cadit.gxml.xml_parse import read_genie_xml_root
from ada.cadit.sat.store import SatReaderFactory
from ada.config import Config, logger

#: The property table, not ``.//thickness``: a meshed workspace also records the thicknesses its
#: mesh used as ``<thickness thickness_ref=".." id=".."/>`` under ``create_mesh/mirror_model``,
#: with no ``name`` and no value (see ``read_sections.SECTIONS_PATH``).
THICKNESSES_PATH = "./model/structure_domain/properties/thicknesses/thickness"

#: The faces GeniE's ``<hole>`` concepts cut out of their plates (``<interior>``; the
#: ``<boundary>`` names the edge around them).
HOLE_INTERIOR_FACES_PATH = "./model/structure_domain/structures/structure/hole/interior//face"

#: GeniE's record of which nodes and elements its last mesh put on each concept, one per meshed analysis.
MESH_MAP_PATH = "./model/analysis_domain/analyses/analysis/activities/create_mesh/mesh_map"

#: GeniE's guide points: drawing aids, not part of the structure.
GUIDE_POINTS_PATH = "./model/utilities/guide_geometry/guide_points"

#: Where the ACIS body of the model is embedded. A ``<sat_embedded>`` elsewhere holds one surface, of a surface load.
MODEL_BODY_PATHS = (".//geometry/sat_embedded", ".//sat_embedded_sequence")

#: Sections no reader looks at, left empty by the parse. A large model's tree is held in memory while
#: the model is built beside it, and these two can be most of its elements. A reader that comes to need one
#: of them has to take it off this list.
UNUSED_SECTION_PATHS = (MESH_MAP_PATH, GUIDE_POINTS_PATH)


class GxmlStore:
    """Reads a GeniE concept XML: the parsed tree (``xml_root``) and, through :meth:`to_part`, the model in it.

    To save memory, the sections in :data:`UNUSED_SECTION_PATHS`, which no reader looks at, are left
    empty. Pass ``keep_unused_sections=True`` to inspect them:
    ``GxmlStore(path, keep_unused_sections=True).xml_root.findall(MESH_MAP_PATH)`` (or ``GUIDE_POINTS_PATH``).
    For a ``.gnx`` workspace, unpack it first: ``path = genie_xml_from_gnx("model.gnx", "unpacked.xml")``
    (from ``ada.cadit.gxml.write.write_gnx``). That replaces an existing ``unpacked.xml``.

    Reading changes nothing in the folder of the XML. :attr:`sat_file` is the SAT text the faces and edges are read
    from:

    * ``sat_file``, when that is given: it holds all the bodies there are, and those in the XML are not looked at
      (``unpack_gnx_for_reader`` makes such a file).
    * Else the bodies embedded in the XML, written to a temporary file. A ``.sat`` beside the XML is not read then.
    * When the XML embeds none but names faces or edges of one, the file of the XML's name with ``.sat`` beside it,
      if there is one, whatever its age. A warning says so.
    * Else an empty temporary file.

    A temporary file is there as long as the store or its :attr:`sat_factory` is. :meth:`close`, or using the store
    in a ``with``, removes it at once.
    """

    def __init__(
        self,
        xml_path: str | pathlib.Path,
        keep_unused_sections: bool = False,
        sat_file: str | pathlib.Path | None = None,
    ):
        if isinstance(xml_path, str):
            xml_path = pathlib.Path(xml_path).resolve().absolute()

        self._temporary_sat: TemporarySatFile | None = None
        try:
            self._read(xml_path, keep_unused_sections, sat_file)
        except BaseException:
            self.close()  # the error's traceback would keep the store, and so the file
            raise

    def _read(self, xml_path: pathlib.Path, keep_unused_sections: bool, sat_file: str | pathlib.Path | None) -> None:
        unused = () if keep_unused_sections else UNUSED_SECTION_PATHS
        self.xml_root = read_genie_xml_root(xml_path, skip_sections=unused)
        # before the sections are emptied: the parse has kept one that embeds a body
        self.sat_file = pathlib.Path(sat_file) if sat_file is not None else self._sat_file_of(xml_path)
        for path in unused:  # those the parse did not skip
            for section in self.xml_root.findall(path):
                del section[:]
        self.sat_factory = SatReaderFactory(self.sat_file)
        # The factory reads the file when it is first asked for something, which may be after the store is gone.
        self.sat_factory.keeps_file = self._temporary_sat

        model = self.xml_root.find(".//model")
        p = Part(model.attrib["name"])
        self.p = p
        p._sections = get_sections(self.xml_root, p)
        p._materials = get_materials(self.xml_root, p)

    def _sat_file_of(self, xml_path: pathlib.Path) -> pathlib.Path:
        """The SAT file to read for an XML that came without one (see the class)."""
        self._temporary_sat = TemporarySatFile(f"{xml_path.stem}.sat")
        own = self._temporary_sat.path
        write_sat_text_of_root(self.xml_root, own)
        beside = xml_path.with_suffix(".sat")
        if not beside.is_file():
            return own
        if own.stat().st_size > 0:
            if any(self.xml_root.find(path) is not None for path in MODEL_BODY_PATHS):
                logger.info(f"{beside} is not read: {xml_path.name} embeds its ACIS body")
            else:
                logger.warning(
                    f"{beside} is not read: {xml_path.name} embeds ACIS bodies, but none under <geometry>. "
                    "Plates whose faces are only in that file are not read"
                )
            return own
        if not any("face_ref" in el.attrib or "edge_ref" in el.attrib for el in self.xml_root.iter()):
            logger.info(f"{beside} is not read: {xml_path.name} names no face or edge of an ACIS body")
            return own
        logger.warning(f"{xml_path.name} embeds no ACIS body: its faces and edges are read from {beside}")
        self.close()
        return beside

    def close(self) -> None:
        """Remove the temporary SAT file, if there is one. What was read already stays usable."""
        if self._temporary_sat is not None:
            self._temporary_sat.close()

    def __enter__(self) -> GxmlStore:
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def iter_geometry_from_xml(self):
        yield from self.iter_beams_from_xml()
        yield from self.iter_plates_from_xml()

    def iter_beams_from_xml(self):
        from .read.read_hinges import get_hinges

        p = self.p
        resolver = self.sat_factory.get_named_edge_curve
        hinges = get_hinges(self.xml_root)

        for bm in self.xml_root.iterfind(".//straight_beam"):
            yield from el_to_beam(bm, p, hinges=hinges)

        for curved_bm in self.xml_root.iterfind(".//curved_beam"):
            yield from el_to_beam(curved_bm, p, edge_curve_resolver=resolver, hinges=hinges)

    def iter_plate_shell_elem(self):
        for fp in self.xml_root.iterfind(".//flat_plate"):
            yield fp

        for fp in self.xml_root.iterfind(".//curved_shell"):
            yield fp

    def iter_plates_from_xml(self):
        # Always-build flat-polygon dict (planar fallback). This is
        # what gets attached to a PlateCurved as ``_flat_fallback_pts``
        # so a downstream OCC tessellation failure can degrade
        # gracefully to a flat plate instead of dropping the plate
        # entirely. Without this, the recent SAT exppc surface/curve
        # peel work caused a regression: faces that previously failed
        # advanced-face conversion (and therefore rendered flat via
        # ``Plate.from_3d_points``) now succeed advanced-face but
        # then fail the strict ``p-curve update incomplete`` guard
        # in surfaces.py — vanishing from output instead of falling
        # back.
        # ``edge_curves_d`` carries the analytic arc segments (circle/ellipse plate boundaries) parallel
        # to the corner points, so the flat-plate build can keep them analytic instead of the reader
        # sampling them into straight outline points. Keyed by face name, same as ``flat_d``.
        flat_d = {}
        edge_curves_d = {}
        if Config().gxml_import_advanced_faces is True:
            flat_plates, sat_faces = self.sat_factory.read_flat_and_curved()
        else:
            flat_plates, sat_faces = self.sat_factory.iter_flat_plates(), {}
        for name, points, edge_curves in flat_plates:
            flat_d[name] = points
            if edge_curves:
                edge_curves_d[name] = edge_curves
        sat_d = {**flat_d, **sat_faces}

        thick_map = dict()
        for thickn in self.xml_root.iterfind(THICKNESSES_PATH):
            res = thickn.find(".//constant_thickness")
            thick_map[thickn.attrib["name"]] = float(res.attrib["th"])

        # A GeniE hole is a concept of its own over a face of the plate's sheet: the plate
        # names the disc inside the hole as one of its faces (GeniE's own ``area`` of a 4 x 3
        # plate with a 0.8 m round hole is 12), and the hole names that disc as its interior
        # and the edge around it as its boundary. adapy has no hole concept, so the hole is
        # made geometry instead: the disc is not the plate's, and the face around it keeps the
        # hole as an inner loop.
        hole_faces = {f.attrib["face_ref"] for f in self.xml_root.iterfind(HOLE_INTERIOR_FACES_PATH)}

        resolver = self.sat_factory.get_named_face_normal
        for fp in self.xml_root.iterfind(".//flat_plate"):
            yield from yield_plate_elems_to_plate(
                fp,
                self.p,
                sat_d,
                thick_map,
                flat_fallback_d=flat_d,
                face_normal_resolver=resolver,
                edge_curves_d=edge_curves_d,
                excluded_faces=hole_faces,
            )

        for fp in self.xml_root.iterfind(".//curved_shell"):
            yield from yield_plate_elems_to_plate(
                fp,
                self.p,
                sat_d,
                thick_map,
                flat_fallback_d=flat_d,
                face_normal_resolver=resolver,
                edge_curves_d=edge_curves_d,
                excluded_faces=hole_faces,
            )

    def to_part(self, extract_joints=False) -> Part:
        from ada.api.containers import Beams, Plates

        p = self.p
        p._plates = Plates(self.iter_plates_from_xml(), parent=p)
        p._beams = Beams(self.iter_beams_from_xml(), parent=p)

        for bm in p.beams:
            p.nodes.add(bm.n1)
            p.nodes.add(bm.n2)
        p._groups = get_sets(self.xml_root, p)
        if extract_joints is True:
            p._connections = get_joints(self.xml_root, p)

        get_boundary_conditions(self.xml_root, p, edge_curve_resolver=self.sat_factory.get_named_edge_curve)
        get_masses(self.xml_root, p)
        # after the plates: a surface load names its plate
        get_loads(self.xml_root, p)
        get_equipment(self.xml_root, p)

        all_plates = len(p.plates)
        all_beams = len(p.beams)
        all_joints = len(p.connections)

        apply_mass_density_factors(self.xml_root, p)

        # everything no reader above looks at, named (unread.py)
        from .read.unread import report_unread

        report_unread(self.xml_root)

        logger.info(f"Finished importing Genie XML (beams={all_beams}, plates={all_plates}, joints={all_joints})")
        return p
