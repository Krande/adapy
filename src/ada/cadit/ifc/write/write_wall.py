from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada import Wall
from ada.base.units import Units
from ada.cadit.ifc.plan.mirrored import is_mirrored
from ada.cadit.ifc.utils import (
    add_tesselated_shape,
    create_ifc_placement,
    create_ifcextrudedareasolid,
    create_ifcpolyline,
    create_local_placement,
    create_object_placement,
    write_elem_property_sets,
)
from ada.config import logger
from ada.core.constants import O, X, Z
from ada.core.guid import create_guid
from ada.geom.mirror import mirror_point

from .write_building_components import write_door, write_window

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


def update_ifc_wall(ifc_store: IfcStore, wall: Wall):
    logger.warning("Updating IFC wall not implemented yet")


def write_ifc_wall(ifc_store: IfcStore, wall: Wall):
    if wall.parent is None:
        raise ValueError("Ifc element cannot be built without any parent element")

    f = ifc_store.f
    owner_history = ifc_store.owner_history

    parent = f.by_guid(wall.parent.guid)
    if parent is None:
        raise ValueError(f"Parent IFC element not found for wall.parent.guid={wall.parent.guid}")

    mirrored = is_mirrored(wall)
    elevation = wall.placement.origin[2]
    if np.allclose(wall.placement.rot_matrix, np.eye(3)) and not np.any(wall.placement.origin[:2]):
        # Raised at most: placed as its parent, the body has the height
        wall_placement = create_local_placement(f, relative_to=parent.ObjectPlacement)
    else:
        elevation = 0.0
        wall_placement = create_object_placement(f, wall, relative_to=parent.ObjectPlacement)
    points, outline = wall.points, wall.extrusion_area()
    if mirrored:
        points, outline = [mirror_point(p) for p in points], [mirror_point(p) for p in reversed(outline)]

    # Axis representation (2D curve)
    polyline2d = create_ifcpolyline(f, points)
    axis_representation = f.createIfcShapeRepresentation(
        ifc_store.get_context("Axis"),
        "Axis",
        "Curve2D",
        [polyline2d],
    )

    # Body representation (extruded swept solid)
    extrusion_placement = create_ifc_placement(
        f,
        (0.0, 0.0, float(elevation)),
        (0.0, 0.0, 1.0),
        (1.0, 0.0, 0.0),
    )

    polyline = create_ifcpolyline(f, outline)
    profile = f.createIfcArbitraryClosedProfileDef("AREA", None, polyline)

    solid = create_ifcextrudedareasolid(
        f,
        profile,
        extrusion_placement,
        (0.0, 0.0, 1.0),
        wall.height,
    )

    body = f.createIfcShapeRepresentation(
        ifc_store.get_context("Body"),
        "Body",
        "SweptSolid",
        [solid],
    )

    product_shape = f.createIfcProductDefinitionShape(None, None, [axis_representation, body])

    wall_el = f.create_entity(
        "IfcWall",
        GlobalId=wall.guid,
        OwnerHistory=owner_history,
        Name=wall.name,
        Description="An awesome wall",
        ObjectType=None,
        ObjectPlacement=wall_placement,
        Representation=product_shape,
    )

    # Thickness/offset can't be recovered unambiguously from the extruded footprint, so persist
    # them as properties for a faithful read-back (mirrors how the pipe elbow round-trips its
    # bend params). Points come from the Axis polyline and height from the body extrusion depth.
    write_elem_property_sets(
        {"thickness": float(wall.thickness), "offset": -float(wall.offset) if mirrored else float(wall.offset)},
        wall_el,
        f,
        owner_history,
    )

    return wall_el


def add_ifc_insert_elem(wall: Wall, shape_, opening_element, wall_el, ifc_type):
    a = wall.parent.get_assembly()
    ifc_store = a.ifc_store
    f = ifc_store.f

    owner_history = ifc_store.owner_history

    # Create a simplified representation for the Window
    insert_placement = create_local_placement(f, O, Z, X, wall_el.ObjectPlacement)

    shape = shape_.solid_occ()

    insert_shape = add_tesselated_shape(f, shape, Units.get_general_point_tol(a.units))

    # Link to representation context
    body_context = ifc_store.get_context("Body")
    for rep in insert_shape.Representations:
        rep.ContextOfItems = body_context

    insert_map = dict(IfcWindow=write_window, IfcDoor=write_door)

    insert_writer = insert_map.get(ifc_type, None)

    if insert_writer is None:
        raise ValueError(f'Currently unsupported ifc_type "{ifc_type}"')

    ifc_insert = insert_writer(f, owner_history, insert_placement, insert_shape)

    # Relate the window to the opening element
    f.create_entity(
        "IfcRelFillsElement",
        create_guid(),
        owner_history,
        None,
        None,
        opening_element,
        ifc_insert,
    )
    return ifc_insert
