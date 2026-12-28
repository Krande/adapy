from __future__ import annotations

import numpy as np
from ifcopenshell import file as ifile

import ada.cadit.ifc.write.geom.solids as igeo_so
from ada import CurveRevolve
from ada.api.beams import BeamRevolve
from ada.cadit.ifc.plan.mirrored import body_geometry, is_mirrored, local_point
from ada.cadit.ifc.utils import (
    add_colour,
    create_ifc_placement,
    create_object_placement,
    plane_angle_scale,
)
from ada.cadit.ifc.write.geom.points import cpt
from ada.config import logger


def create_revolved_beam(beam: BeamRevolve, f: "ifile", profile):
    a = beam.parent.get_assembly()
    parent = f.by_guid(beam.parent.guid)

    body_context = a.ifc_store.get_context("Body")
    axis_context = a.ifc_store.get_context("Axis")

    # The body and the axis are in the local system of the beam, placed by the beam placement relative to its parent
    placement = create_object_placement(f, beam, relative_to=parent.ObjectPlacement)
    ifc_trim_curve = create_ifc_trimmed_curve(_written_curve(beam), f, name=beam.name)
    rev_area_solid = igeo_so.revolved_area_solid(body_geometry(beam, keep_profile=True).geometry, f)

    axis = f.create_entity("IfcShapeRepresentation", axis_context, "Axis", "Curve3D", [ifc_trim_curve])
    body = f.create_entity("IfcShapeRepresentation", body_context, "Body", "SweptSolid", [rev_area_solid])

    # Add colour
    if beam.color is not None:
        add_colour(f, rev_area_solid, str(beam.color), beam.color)

    return body, axis, placement


def _written_curve(beam: BeamRevolve) -> CurveRevolve:
    """The arc of ``beam`` in the system the beam is written in"""
    curve = beam.curve
    if not is_mirrored(beam):
        return curve
    p1, p2, center, axis = (local_point(v, True) for v in (curve.p1, curve.p2, curve.rot_origin, curve.rot_axis))
    # The mirror image turns the other way: as far about the opposite axis
    return CurveRevolve(p1, p2, radius=curve.radius, rot_axis=-axis, rot_origin=center, angle=curve.angle)


def create_ifc_trimmed_curve(curve: CurveRevolve, f: "ifile", name: str = ""):
    """The arc as a trimmed ``IfcCircle``. The parameters of a circle are angles about the Z axis of its placement,
    counted from its X axis: Z is the rotation axis and X points to the first point of the arc."""
    p1 = np.asarray(curve.p1, dtype=float)
    p2 = np.asarray(curve.p2, dtype=float)
    axis = np.asarray(curve.rot_axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    # The centre is the foot of p1 on the rotation axis, wherever along the axis its origin is given
    center = np.asarray(curve.rot_origin, dtype=float)
    center = center + axis * float(axis @ (p1 - center))
    radius = float(np.linalg.norm(p1 - center))

    # The trims name the arc the body is swept along
    end = np.asarray(curve.end_point(), dtype=float)
    miss = float(np.linalg.norm(end - p2))
    if miss <= 1e-4 * radius:
        end = p2
    else:
        logger.warning(
            f'Beam "{name}": its arc of {float(curve.angle):g} degrees ends {miss:g} from its second point. '
            "The IFC axis is written along the arc."
        )

    # A negative angle about an axis is the positive one about the opposite axis
    angle = float(curve.angle)
    loc_z = axis if angle >= 0 else -axis
    trim_angle = float(np.deg2rad(abs(angle))) / plane_angle_scale(f)
    position = create_ifc_placement(f, origin=center, loc_z=loc_z, loc_x=(p1 - center) / radius)
    return f.create_entity(
        "IfcTrimmedCurve",
        BasisCurve=f.create_entity("IfcCircle", position, radius),
        Trim1=(f.create_entity("IfcParameterValue", 0.0), cpt(f, p1)),
        Trim2=(f.create_entity("IfcParameterValue", trim_angle), cpt(f, end)),
        SenseAgreement=True,
        MasterRepresentation="PARAMETER",
    )
