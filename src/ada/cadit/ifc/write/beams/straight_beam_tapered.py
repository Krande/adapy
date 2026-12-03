from __future__ import annotations

from ifcopenshell import file as ifile

from ada.api.beams import BeamTapered
from ada.cadit.ifc.utils import add_colour, create_object_placement
from ada.cadit.ifc.write.geom.points import cpt
from ada.cadit.ifc.write.geom.solids import extruded_area_solid_tapered


def extrude_straight_tapered_beam(beam: BeamTapered, f: ifile, profile):
    """Extrude a straight beam with a tapered profile.

    As the straight beam (``straight_beam.extrude_straight_beam``): the body is in the local system
    of the beam, placed by the beam placement relative to its parent. (It used to be placed at the
    first node along the beam's axes on top of a body already in that local system, which turned
    the beam onto its side, and its representations came back in the wrong order.)"""
    parent = f.by_guid(beam.parent.guid)
    a = beam.parent.get_assembly()

    solid = extruded_area_solid_tapered(beam.solid_geom().geometry, f)

    # Add colour
    if beam.color is not None:
        add_colour(f, solid, str(beam.color), beam.color)

    body_context = a.ifc_store.get_context("Body")
    axis_context = a.ifc_store.get_context("Axis")
    loc_plac = create_object_placement(f, beam, relative_to=parent.ObjectPlacement)
    body = f.create_entity("IfcShapeRepresentation", body_context, "Body", "SweptSolid", [solid])
    ifc_polyline = f.create_entity("IfcPolyLine", [cpt(f, beam.n1.p), cpt(f, beam.n2.p)])
    axis = f.create_entity("IfcShapeRepresentation", axis_context, "Axis", "Curve3D", [ifc_polyline])

    return axis, body, loc_plac
