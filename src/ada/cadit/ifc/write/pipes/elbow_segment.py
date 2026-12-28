from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada import PipeSegElbow, Units
from ada.cadit.ifc.plan.classes import fitting_entity_class, fitting_predefined_type
from ada.cadit.ifc.plan.mirrored import body_geometry, is_mirrored, local_point
from ada.cadit.ifc.utils import (
    add_colour,
    create_absolute_placement,
    create_ifc_placement,
    create_ifcpolyline,
    write_elem_property_sets,
)
from ada.cadit.ifc.write.geom import solids as igeo_so
from ada.core.constants import O
from ada.core.utils import to_real
from ada.core.vector_transforms import global_2_local_nodes
from ada.core.vector_utils import angle_between, calc_yvec, calc_zvec, unit_vector
from ada.geom import solids as geo_so

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


def write_pipe_elbow_seg(ifc_store: IfcStore, pipe_elbow: PipeSegElbow):  # -> ifcopenshell.entity_instance:
    if pipe_elbow.parent is None:
        raise ValueError("Parent cannot be None for IFC export")

    f = ifc_store.f
    owner_history = ifc_store.owner_history

    assembly = pipe_elbow.parent.get_assembly()
    tol = Units.get_general_point_tol(assembly.units)

    ifc_elbow = elbow_revolved_solid(pipe_elbow, f, tol)

    # The elbow geometry is in the local system of the segment. The segment carries its absolute placement, which
    # also decouples it from the pipe's IFC entity, which no longer exists when segments are written (the pipe is
    # now an IfcDistributionSystem created after).
    pfitting_placement = create_absolute_placement(f, pipe_elbow)

    fitting_class = fitting_entity_class(pipe_elbow)
    pfitting = f.create_entity(
        fitting_class,
        GlobalId=pipe_elbow.guid,
        OwnerHistory=owner_history,
        Name=pipe_elbow.name,
        Description="Curved pipe segment",
        ObjectType=None,
        ObjectPlacement=pfitting_placement,
        Representation=ifc_elbow,
        Tag=None,
        PredefinedType=fitting_predefined_type(fitting_class),
    )

    arc, mirrored = pipe_elbow.arc_seg, is_mirrored(pipe_elbow)
    props = dict(
        bend_radius=pipe_elbow.bend_radius,
        p1=local_point(arc.p1, mirrored),
        p2=local_point(arc.p2, mirrored),
        midpoint=local_point(arc.midpoint, mirrored),
    )

    write_elem_property_sets(props, pfitting, f, owner_history)

    return pfitting


def alt_elbow_revolved_solid(elbow: PipeSegElbow, f, tol=1e-1):
    arc = elbow.arc_seg

    xvec1 = unit_vector(arc.s_normal)
    xvec2 = unit_vector(arc.e_normal)
    normal = unit_vector(calc_zvec(xvec2, xvec1))

    a = elbow.get_assembly()
    ifc_store = a.ifc_store

    # Profile
    profile = ifc_store.get_profile_def(elbow.section)

    # Revolve Angle
    revolve_angle = 180 - np.rad2deg(angle_between(xvec1, xvec2))

    # Revolve Point
    diff = arc.center - arc.p1

    # Transform Axis normal and position to the local coordinate system
    yvec = calc_yvec(normal, xvec1)
    new_csys = (normal, yvec, xvec1)

    diff_tra = global_2_local_nodes(new_csys, O, [diff])[0]
    n_tra = global_2_local_nodes(new_csys, O, [normal])[0]

    n_tra_norm = to_real(unit_vector(n_tra))
    diff_tra_norm = to_real(diff_tra)

    # Revolve Axis
    rev_axis_dir = f.create_entity("IfcDirection", n_tra_norm)
    revolve_point = f.create_entity("IfcCartesianPoint", diff_tra_norm)
    revolve_axis1 = f.create_entity("IfcAxis1Placement", revolve_point, rev_axis_dir)

    position = create_ifc_placement(f, elbow.arc_seg.p1, xvec1, normal)
    ifc_shape = f.create_entity("IfcRevolvedAreaSolid", profile, position, revolve_axis1, revolve_angle)
    return ifc_shape


def elbow_revolved_solid(elbow: PipeSegElbow, f, tol=1e-1):
    core_geom = body_geometry(elbow, keep_profile=True)
    geom: geo_so.RevolvedAreaSolid = core_geom.geometry

    a = elbow.get_assembly()
    ifc_store = a.ifc_store

    # Reuse the section's parametric profile (carries the ADA parameter bag) so the elbow
    # section round-trips exactly, like the straight segment.
    profile = ifc_store.get_profile_def(elbow.section)
    rev_area_solid = igeo_so.revolved_area_solid(geom, f, profile)

    if core_geom.color is not None:
        add_colour(f, rev_area_solid, str(core_geom.color), core_geom.color)

    p1, p2, p3 = (local_point(n.p, is_mirrored(elbow)) for n in (elbow.p1, elbow.p2, elbow.p3))

    body = f.create_entity(
        "IfcShapeRepresentation", ifc_store.get_context("Body"), "Body", "SweptSolid", [rev_area_solid]
    )

    # Axis representation
    polyline = create_ifcpolyline(f, [p1, p2, p3])
    axis = f.create_entity("IfcShapeRepresentation", ifc_store.get_context("Axis"), "Axis", "Curve3D", [polyline])

    # Final Product Shape
    prod_def_shp = f.create_entity("IfcProductDefinitionShape", None, None, (body, axis))

    return prod_def_shp
