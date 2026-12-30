from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

import ada.geom.curves as geo_cu
import ada.geom.solids as geo_so
import ada.geom.surfaces as geo_su
from ada import (
    Boolean,
    BoolHalfSpace,
    MassPoint,
    PrimBox,
    PrimCone,
    PrimCyl,
    PrimExtrude,
    PrimRevolve,
    PrimSphere,
    PrimSweep,
    Shape,
)
from ada.base.units import Units
from ada.cadit.ifc.plan.mirrored import body_geometry, is_mirrored
from ada.cadit.ifc.plan.places import (
    axis_scales,
    body_transforms,
    carried_primitive,
    in_one_product,
    is_left_handed,
)
from ada.cadit.ifc.utils import (
    add_colour,
    add_tesselated_shape,
    create_ifc_placement,
    create_object_placement,
    create_transformation_operator,
)
from ada.cadit.ifc.write.geom.curves import indexed_poly_curve, poly_line
from ada.cadit.ifc.write.geom.solids import faceted_brep
from ada.cadit.ifc.write.geom.surfaces import (
    advanced_face,
    create_closed_shell,
    create_half_space_geom,
    create_plane,
    curve_bounded_plane,
    triangulated_face_set,
)
from ada.cadit.ifc.write.shapes.box import generate_ifc_box_geom
from ada.cadit.ifc.write.shapes.cone import generate_ifc_cone_geom
from ada.cadit.ifc.write.shapes.cylinder import generate_ifc_cylinder_geom
from ada.cadit.ifc.write.shapes.prim_extrude_area import generate_ifc_prim_extrude_geom
from ada.cadit.ifc.write.shapes.prim_revolve_area_solid import (
    generate_ifc_prim_revolve_geom,
)
from ada.cadit.ifc.write.shapes.prim_sweep_area import generate_ifc_prim_sweep_geom
from ada.cadit.ifc.write.shapes.sphere import generate_ifc_prim_sphere_geom
from ada.geom import Geometry
from ada.geom.booleans import BooleanOperation
from ada.geom.mirror import MIRROR, MirrorNotSupported, mirror_geometry

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore

from ada.config import logger


def _is_raw_occ_shape(shape) -> bool:
    """STEP / SAT imports produce ``Shape`` instances whose only
    geometry is an OCC ``TopoDS_Shape`` sitting in the transient
    ``_occ_cache`` slot — there's no ``ada.geom.Geometry`` wrapper
    to drive the parametric IFC path. Tesselation handles them
    cleanly. Returns True for those.

    Done as a local helper without importing OCC at module load
    so non-OCC builds (Pyodide / docs-only env) don't carry a
    hard import on every IFC write.
    """
    if getattr(shape, "_geom", None) is not None:
        return False
    return getattr(shape, "_occ_cache", None) is not None


def _default_relative_placement(f):
    """
    Pick a stable placement anchor already in the IFC file.
    Prefer Storey -> Building -> Site -> Project.
    """
    for t in ("IfcBuildingStorey", "IfcBuilding", "IfcSite", "IfcProject"):
        elems = f.by_type(t)
        if elems:
            # These should have ObjectPlacement for spatial structure
            pl = getattr(elems[0], "ObjectPlacement", None)
            if pl is not None:
                return pl
    return None


def _ifc_profile(area, f):
    """An ada profile as an IFC profile def: arbitrary (any curve, an elliptical arc included) or
    a circle (IfcCircleProfileDef, centred on the solid's position)."""
    from ada.cadit.ifc.write.geom.surfaces import arbitrary_profile_def

    if isinstance(area, geo_su.CircleProfileDef):
        return f.create_entity("IfcCircleProfileDef", ProfileType="AREA", Radius=area.radius)
    return arbitrary_profile_def(area, f)


def _ifc_revolved_area_solid(ras, f):
    from ada.cadit.ifc.write.geom.solids import revolved_area_solid

    return revolved_area_solid(ras, f, profile=_ifc_profile(ras.swept_area, f))


def _ifc_extruded_area_solid(eas, f):
    from ada.cadit.ifc.write.geom.solids import extruded_area_solid

    return extruded_area_solid(eas, f, profile=_ifc_profile(eas.swept_area, f))


def _ifc_extruded_area_solid_tapered(eas, f):
    from ada.cadit.ifc.write.geom.placement import direction, ifc_placement_from_axis3d

    return f.create_entity(
        "IfcExtrudedAreaSolidTapered",
        SweptArea=_ifc_profile(eas.swept_area, f),
        Position=ifc_placement_from_axis3d(eas.position, f),
        ExtrudedDirection=direction(eas.extruded_direction, f),
        Depth=eas.depth,
        EndSweptArea=_ifc_profile(eas.end_swept_area, f),
    )


def _map_body(ifc_shape, matrices: list, f) -> None:
    """Put the body where the ``matrices`` do: a mapped item for each."""
    body = ifc_shape.Representations[0]
    source = f.create_entity("IfcRepresentationMap", MappingOrigin=create_ifc_placement(f), MappedRepresentation=body)
    items = [
        f.create_entity("IfcMappedItem", MappingSource=source, MappingTarget=create_transformation_operator(f, m))
        for m in matrices
    ]
    ifc_shape.Representations = [
        f.create_entity(
            "IfcShapeRepresentation",
            ContextOfItems=body.ContextOfItems,
            RepresentationIdentifier="Body",
            RepresentationType="MappedRepresentation",
            Items=items,
        )
    ]


def scale_body(ifc_shape, scales, f) -> None:
    """Scale the three axes of the body of an IfcProductDefinitionShape, which its placement cannot"""
    if not np.all(scales == 1.0):
        _map_body(ifc_shape, [np.diag([*scales, 1.0])], f)


def body_is_mirrored(shape, transforms: list | None = None) -> bool:
    """Whether the body of ``shape`` is written as its mirror image: with transforms, when the first one and the
    placement of the shape together are left-handed. The placement and the transformation operators then are not."""
    transforms = body_transforms(shape) if transforms is None else transforms
    return is_mirrored(shape) != bool(transforms and is_left_handed(transforms[0]))


def update_ifc_shape(ifc_store: IfcStore, shape: Shape):
    logger.warning("Updating IFC shape not implemented yet")


def write_ifc_shape(ifc_store: IfcStore, shape: Shape):
    """The product of ``shape``. One in several places that is not one product (``plan.places.in_one_product``) gives
    a product for each: the first is returned, the others are in ``IfcWriter.copies``."""
    if shape.parent is None:
        raise ValueError("Parent cannot be None for IFC export")
    transforms = None if _is_raw_occ_shape(shape) else body_transforms(shape)
    if transforms is None:
        return _write_shape(ifc_store, shape, None)
    try:
        # Before anything of it is in the file
        for matrix in transforms:
            axis_scales(matrix)
            if body_is_mirrored(shape, [matrix]):
                mirror_geometry(shape.geom)
            for boolean in shape.booleans:
                if not isinstance(boolean.primitive, BoolHalfSpace):
                    body_geometry(carried_primitive(boolean.primitive, shape, matrix)[0])
    except MirrorNotSupported:
        raise
    except ValueError as exc:
        logger.warning(f'"{shape.name}" is left out of the IFC file: {exc}')
        return None
    if in_one_product(shape, transforms):
        return _write_shape(ifc_store, shape, transforms)

    from ada.cadit.ifc.plan.model import copy_guid

    first = _write_shape(ifc_store, shape, transforms[:1])
    copies = ifc_store.writer.copies.setdefault(shape.guid, [])
    for k, matrix in enumerate(transforms[1:], start=1):
        element = _write_shape(ifc_store, shape, [matrix], copy_guid(shape.guid, k), f"{shape.name}_{k}")
        ifc_store.writer.create_ifc_openings(shape, element, matrix)
        copies.append(element)
    return first


def _write_shape(ifc_store: IfcStore, shape: Shape, transforms: list | None, guid: str = None, name: str = None):
    """A product of ``shape`` with its body where the ``transforms`` of its geometry put it"""

    a = shape.parent.get_assembly()
    f = a.ifc_store.f
    owner_history = a.ifc_store.owner_history

    parent_ifc = None
    parent_guid = getattr(shape.parent, "guid", None)

    if parent_guid:
        try:
            parent_ifc = f.by_guid(parent_guid)
        except RuntimeError:
            parent_ifc = None

    if parent_ifc is not None and getattr(parent_ifc, "ObjectPlacement", None) is not None:
        rel_to = parent_ifc.ObjectPlacement
    else:
        rel_to = _default_relative_placement(f)
        # If rel_to is still None, create_local_placement should be able to handle it,
        # but if not, you can explicitly create an absolute placement here.

    # The body is in the local system of the shape, placed by the shape placement relative to its parent
    shape_placement = create_object_placement(f, shape, relative_to=rel_to)

    # Choose between parametric (round-trippable IfcAdvancedFace /
    # ClosedShell / etc.) and tesselation. The parametric path
    # assumes ``shape.geom`` is an ``ada.geom.Geometry`` wrapper;
    # STEP / SAT imports come in with ``_geom`` as a raw OCC
    # ``TopoDS_Shape`` (no wrapper, no parametric description) and
    # fall straight through to the faceted-brep / triangulated path.
    # Similarly, Shapes constructed without geometry at all
    # (``_geom is None`` but ``solid_occ()`` produces something via
    # ``solid_geom()``) need the parametric path; we only switch to
    # tesselation when there's a concrete OCC body to mesh.
    use_tesselation = _is_raw_occ_shape(shape)
    mirrored = body_is_mirrored(shape, transforms or [])
    if not use_tesselation:
        try:
            ifc_shape = generate_parametric_solid(shape, f, mirrored)
        except (NotImplementedError, AttributeError) as exc:
            # Last-resort fallback for shapes that LOOK parametric
            # (Geometry wrapper present) but whose geometry kind
            # we don't know how to round-trip. Better to ship a
            # faceted brep than fail the whole IFC export — the
            # user still sees the geometry in viewers / queries
            # that don't care about the parametric details.
            logger.warning(
                "ifc-write: parametric path failed for %s (%s); " "falling back to tesselation",
                shape.name,
                exc,
            )
            use_tesselation = True
    if use_tesselation:
        tol = Units.get_general_point_tol(a.units)
        ifc_shape = add_tesselated_shape(f, shape.solid_occ(), tol, mirrored)

    if transforms:
        # The placement of the shape places the mirror image (``plan.mirrored``), and so may a transform
        before, after = (MIRROR if m else np.eye(4) for m in (is_mirrored(shape), mirrored))
        _map_body(ifc_shape, [before @ m @ after for m in transforms], f)

    # Add colour
    if shape.color is not None:
        color_name = next(ifc_store.writer.color_name_gen)
        items = list(ifc_shape.Representations[0].Items)
        add_colour(f, items if len(items) > 1 else items[0], color_name, shape.color)

    # Mark a MassPoint (sphere-bodied) so it reads back as MassPoint, not PrimSphere, and
    # persist its mass (geometry alone can't carry it).
    is_mass_point = isinstance(shape, MassPoint)

    from ada.cadit.ifc.plan.classes import shape_entity
    from ada.cadit.ifc.write.entity_choice import IfcOpenShellSchemaInfo

    choice = shape_entity(shape, IfcOpenShellSchemaInfo(f))
    typing = choice.attributes() or {"ObjectType": None}
    ifc_elem = f.create_entity(
        choice.entity,
        GlobalId=guid or shape.guid,
        OwnerHistory=owner_history,
        Name=name or shape.name,
        ObjectPlacement=shape_placement,
        Representation=ifc_shape,
        **typing,
    )

    if is_mass_point:
        from ada.cadit.ifc.utils import write_elem_property_sets

        write_elem_property_sets({"mass": float(shape.mass)}, ifc_elem, f, owner_history)

    return ifc_elem


def _edge_as_polyline(e, f):
    """A bare Edge (line segment) as an IfcPolyline — IfcEdge is a topology
    entity, not a geometric representation item, so it can't go in a
    ShapeRepresentation directly."""
    from ada.cadit.ifc.write.geom.points import cpt

    return f.create_entity("IfcPolyline", Points=[cpt(f, e.start), cpt(f, e.end)])


def generate_parametric_solid(shape: Shape | PrimSphere, f, mirrored: bool | None = None):
    shape_representation = parametric_body_representation(shape, f, mirrored)
    ifc_shape = f.create_entity(
        "IfcProductDefinitionShape", Name=None, Description=None, Representations=[shape_representation]
    )

    return ifc_shape


#: What IFC takes as an operand of a boolean result, of the geometry written here as an item
_SOLID_OPERANDS = (geo_so.FacetedBrep, geo_so.RevolvedAreaSolid, geo_so.ExtrudedAreaSolid)


def half_space_item(half_space: geo_su.HalfSpaceSolid, f):
    return f.create_entity(
        "IfcHalfSpaceSolid",
        BaseSurface=create_plane(half_space.base_surface, f),
        AgreementFlag=half_space.agreement_flag,
    )


def boolean_item(operator: str, first, second, f):
    """The IFC item of ``first`` united with, cut by or intersected with ``second``. A clipping result takes a
    half-space off a swept solid or another clipping result only; anything else is the plain boolean result."""
    clips = (
        operator == "DIFFERENCE"
        and second.is_a("IfcHalfSpaceSolid")
        and any(first.is_a(n) for n in ("IfcSweptAreaSolid", "IfcSweptDiskSolid", "IfcBooleanClippingResult"))
    )
    kind = "IfcBooleanClippingResult" if clips else "IfcBooleanResult"
    return f.create_entity(kind, Operator=operator, FirstOperand=first, SecondOperand=second)


def _check_operands(geometry: Geometry) -> None:
    """Raises NotImplementedError for a body with operations that IFC cannot state, before anything is in the file"""
    if not isinstance(geometry.geometry, _SOLID_OPERANDS):
        raise NotImplementedError(f"boolean operations with a {type(geometry.geometry).__name__}")
    for operation in geometry.bool_operations:
        operand = operation.second_operand
        if not isinstance(operand.geometry, geo_su.HalfSpaceSolid):
            _check_operands(operand)
        elif operand.bool_operations or not isinstance(operand.geometry.base_surface, geo_su.Plane):
            raise NotImplementedError("a half-space that is more than one side of a plane")


def _with_operations(item, operations: list[BooleanOperation], converters: dict, f):
    """``item`` after ``operations``, each operand after its own"""
    for operation in operations:
        operand = operation.second_operand
        if isinstance(operand.geometry, geo_su.HalfSpaceSolid):
            second = half_space_item(operand.geometry, f)
        else:
            second = converters[type(operand.geometry)](operand.geometry, f)
            second = _with_operations(second, operand.bool_operations, converters, f)
        item = boolean_item(operation.operator.value, item, second, f)
    return item


def parametric_body_representation(shape: Shape | PrimSphere, f, mirrored: bool | None = None):
    """The ``Body`` IfcShapeRepresentation of a shape's parametric geometry (a primitive, or a Shape carrying an
    ada.geom solid/surface, with the boolean operations that geometry has of its own). ``shape.booleans`` are openings
    and clips of the product, for the caller. Raises NotImplementedError for geometry with no parametric IFC form.
    ``mirrored``: whether a carried geometry is written as its mirror image (``plan.mirrored``); that of its placement
    when not given."""
    a = shape.parent.get_assembly()
    body_context = a.ifc_store.get_context("Body")

    if isinstance(shape, Boolean):
        raise ValueError(f'Penetration type "{shape}" is not yet supported')

    param_geom_map = {
        PrimSphere: generate_ifc_prim_sphere_geom,
        MassPoint: generate_ifc_prim_sphere_geom,
        PrimBox: generate_ifc_box_geom,
        PrimCyl: generate_ifc_cylinder_geom,
        PrimCone: generate_ifc_cone_geom,
        PrimExtrude: generate_ifc_prim_extrude_geom,
        PrimRevolve: generate_ifc_prim_revolve_geom,
        PrimSweep: generate_ifc_prim_sweep_geom,
        geo_su.AdvancedFace: advanced_face,
        geo_su.CurveBoundedPlane: curve_bounded_plane,
        geo_su.ClosedShell: create_closed_shell,
        # Bare CONNECTED_FACE_SET: the native NGEOM reader's B-rep root form when the
        # closedness promotion couldn't verify the shell (e.g. edges split differently
        # across adjacent faces). Same face-set emit as ClosedShell.
        geo_su.ConnectedFaceSet: create_closed_shell,
        # Mesh-native bodies (IFC tessellated imports): 1:1 emit — the
        # tessellation fallback would need a kernel build these kinds don't have.
        geo_su.TriangulatedFaceSet: triangulated_face_set,
        geo_so.FacetedBrep: faceted_brep,
        # Swept solids handed over as bare geometry (a Shape with an ada.geom solid rather than
        # a Prim*): a revolve whose profile carries an elliptical arc, an oblique tapered
        # extrusion. Written as the swept solid they are, not tessellated.
        geo_so.RevolvedAreaSolid: _ifc_revolved_area_solid,
        geo_so.ExtrudedAreaSolid: _ifc_extruded_area_solid,
        geo_so.ExtrudedAreaSolidTapered: _ifc_extruded_area_solid_tapered,
        # Curve-only bodies (SAT wire bodies import as bare curve geometry):
        # emitted as a Curve3D representation instead of failing solid_occ().
        geo_cu.Edge: _edge_as_polyline,
        geo_cu.IndexedPolyCurve: indexed_poly_curve,
        geo_cu.PolyLine: poly_line,
        # Various
        BoolHalfSpace: create_half_space_geom,
    }

    from ada.api.shapes import ShapeProxy

    # A Shape, or a subclass that is no primitive of its own (a weld's bead), is the ada.geom geometry it carries.
    is_geom_shape = type(shape) in (Shape, ShapeProxy) or (
        isinstance(shape, Shape) and type(shape) not in param_geom_map and getattr(shape, "_geom", None) is not None
    )
    operations = []
    if is_geom_shape:
        param_geo, operations = shape.geom.geometry, shape.geom.bool_operations
    else:
        param_geo = shape

    ifc_geom_converter = param_geom_map.get(type(param_geo), None)
    if ifc_geom_converter is None:
        raise NotImplementedError(f'Shape type "{type(shape)}" is not yet supported for export to IFC')

    if operations:
        _check_operands(shape.geom)
    if is_geom_shape and (is_mirrored(shape) if mirrored is None else mirrored):
        image = mirror_geometry(shape.geom)
        param_geo, operations = image.geometry, image.bool_operations
    solid_geom = _with_operations(ifc_geom_converter(param_geo, f), operations, param_geom_map, f)

    repr_type_map = {
        PrimSphere: "CSG",
        PrimBox: "CSG",
        PrimCyl: "CSG",
        PrimCone: "CSG",
        PrimExtrude: "SweptSolid",
        PrimRevolve: "SweptSolid",
        PrimSweep: "AdvancedSweptSolid",
        geo_su.AdvancedFace: "AdvancedSurface",
        geo_su.CurveBoundedPlane: "AdvancedSurface",
        geo_su.ClosedShell: "AdvancedSurface",
        geo_su.TriangulatedFaceSet: "Tessellation",
        geo_so.FacetedBrep: "Brep",
        geo_so.RevolvedAreaSolid: "SweptSolid",
        geo_so.ExtrudedAreaSolid: "SweptSolid",
        geo_so.ExtrudedAreaSolidTapered: "SweptSolid",
        geo_cu.Edge: "Curve3D",
        geo_cu.IndexedPolyCurve: "Curve3D",
        geo_cu.PolyLine: "Curve3D",
    }
    repr_type_str = repr_type_map.get(type(param_geo), None)
    # A primitive written as a swept solid (shapes/swept_primitives.py) is one.
    if repr_type_str == "CSG" and solid_geom.is_a("IfcSweptAreaSolid"):
        repr_type_str = "SweptSolid"
    if operations:
        repr_type_str = "Clipping" if solid_geom.is_a("IfcBooleanClippingResult") else "CSG"
    return f.create_entity(
        "IfcShapeRepresentation",
        ContextOfItems=body_context,
        RepresentationIdentifier="Body",
        RepresentationType=repr_type_str,
        Items=[solid_geom],
    )
