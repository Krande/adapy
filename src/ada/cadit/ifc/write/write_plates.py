from __future__ import annotations

from typing import TYPE_CHECKING

from ada import Plate, PlateCurved
from ada.cadit.ifc.plan.mirrored import body_geometry, is_mirrored
from ada.cadit.ifc.utils import (
    add_colour,
    create_absolute_placement,
    create_object_placement,
)
from ada.cadit.ifc.write.geom.solids import extruded_area_solid
from ada.cadit.ifc.write.geom.surfaces import advanced_face
from ada.geom.mirror import mirror_item

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore

from ada.config import logger


def update_ifc_plate(ifc_store: IfcStore, plate: Plate):
    logger.warning("Updating IFC plate not implemented yet")


def _plate_placement(plate: Plate | PlateCurved, f):
    """The body is in the local system of the plate, placed by the plate placement relative to its parent"""
    try:
        parent_placement = f.by_guid(plate.parent.guid).ObjectPlacement
    except RuntimeError:
        return create_absolute_placement(f, plate)
    return create_object_placement(f, plate, relative_to=parent_placement)


def _plate_body(plate: Plate, f) -> "ifcopenshell.entity_instance":  # noqa: F821 - typing-only name
    """The plate's IFC body: an IfcExtrudedAreaSolid, or an IfcAdvancedBrep when the outline carries an
    analytic B-spline edge.

    IfcExtrudedAreaSolid can't take a spline boundary through the tools that matter —
    IfcIndexedPolyCurve is line/arc-only, and ifcopenshell's geometry engine won't build a wire from a
    B-spline IfcCompositeCurve segment — so those plates emit the exact analytic B-rep instead
    (planar caps/sides + the spline side face as the degree-1-in-v extrusion surface).
    """
    from ada.cadit.ifc.plan.model import plate_brep_shell
    from ada.cadit.ifc.write.geom.surfaces import create_closed_shell

    shell = plate_brep_shell(plate)  # the decision both writers take
    if shell is not None:
        return f.create_entity("IfcAdvancedBrep", Outer=create_closed_shell(shell, f))
    return extruded_area_solid(body_geometry(plate).geometry, f)


def write_ifc_plate(ifc_store: IfcStore, plate: Plate):
    if plate.parent is None:
        raise ValueError("Ifc element cannot be built without any parent element")

    owner_history = ifc_store.owner_history
    f = ifc_store.f

    plate_placement = _plate_placement(plate, f)

    solid = _plate_body(plate, f)
    body = f.createIfcShapeRepresentation(ifc_store.get_context("Body"), "Body", "SolidModel", [solid])

    product_shape = f.create_entity("IfcProductDefinitionShape", None, None, [body])

    ifc_plate = f.create_entity(
        "IfcPlate",
        GlobalId=plate.guid,
        OwnerHistory=owner_history,
        Name=plate.name,
        Description=plate.name,
        ObjectType=None,
        ObjectPlacement=plate_placement,
        Representation=product_shape,
        Tag=None,
    )

    # Add colour
    if plate.color is not None:
        add_colour(f, solid, str(plate.color), plate.color)

    return ifc_plate


def _plate_curved_body(plate: PlateCurved, f) -> "ifcopenshell.entity_instance":  # noqa: F821 - typing-only name
    """The curved plate's IFC body: an IfcAdvancedBrep of the thickness-t analytic
    ClosedShell when curved-shell thickening is active (``solid_geom`` returns the
    shell built by ``face_to_thick_shell``), else the historical bare IfcAdvancedFace.
    Any failure emitting the thick shell falls back to the bare face — never lose
    the plate."""
    import ada.geom.surfaces as geo_su
    from ada.cadit.ifc.write.geom.surfaces import create_closed_shell

    geom = None
    try:
        geom = body_geometry(plate)
    except Exception as e:  # noqa: BLE001 - degenerate face data
        logger.warning("PlateCurved %r: solid_geom failed (%s); writing the bare face", plate.name, e)
    if geom is not None and isinstance(geom.geometry, geo_su.ClosedShell):
        try:
            return f.create_entity("IfcAdvancedBrep", Outer=create_closed_shell(geom.geometry, f))
        except Exception as e:  # noqa: BLE001 - unsupported surface/curve in this shell
            logger.warning(
                "PlateCurved %r: thick-shell IFC emit failed (%s); falling back to the bare face", plate.name, e
            )
    face = plate.geom.geometry
    return advanced_face(mirror_item(face) if is_mirrored(plate) else face, f)


def write_ifc_plate_curved(ifc_store: IfcStore, plate: PlateCurved):
    if plate.parent is None:
        raise ValueError("Ifc element cannot be built without any parent element")

    owner_history = ifc_store.owner_history
    f = ifc_store.f

    plate_placement = _plate_placement(plate, f)

    solid = _plate_curved_body(plate, f)
    body = f.createIfcShapeRepresentation(ifc_store.get_context("Body"), "Body", "SolidModel", [solid])

    product_shape = f.create_entity("IfcProductDefinitionShape", None, None, [body])

    # Use keyword args to avoid positional mistakes and ensure GlobalId is correct.
    ifc_plate = f.create_entity(
        "IfcPlate",
        GlobalId=plate.guid,
        OwnerHistory=owner_history,
        Name=plate.name,
        Description=plate.name,
        ObjectType=None,
        ObjectPlacement=plate_placement,
        Representation=product_shape,
        Tag=None,
    )

    # Add colour
    if plate.color is not None:
        add_colour(f, solid, str(plate.color), plate.color)

    return ifc_plate
