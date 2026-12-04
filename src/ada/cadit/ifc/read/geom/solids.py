import ifcopenshell

from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

from .curves import get_curve
from .placement import axis1placement, axis2placement, axis3d, ifc_direction
from .surfaces import closed_shell, get_surface


def _distance_along(placement: ifcopenshell.entity_instance) -> float:
    """Arc-length distance of an IfcAxis2PlacementLinear along its base curve — the
    IfcPointByDistanceExpression.DistanceAlong at its Location."""
    dist = placement.Location.DistanceAlong
    return float(dist.wrappedValue if hasattr(dist, "wrappedValue") else dist)


def sectioned_solid_horizontal(ifc_entity: ifcopenshell.entity_instance) -> geo_su.TriangulatedFaceSet:
    """IfcSectionedSolidHorizontal — a profile swept along a (horizontal alignment) directrix, its
    cross-sections placed at distances along it. For a CONSTANT cross-section (all sections equal)
    this is a fixed-reference sweep over the directrix range [first, last] cross-section distance;
    we evaluate it natively to a triangulated shell (no OCC kernel, which otherwise explodes the
    swept solid into thousands of loose faces). Varying cross-sections aren't handled yet
    (NotImplementedError -> the caller's kernel fallback)."""
    import numpy as np

    from ada.cadit.ngeom._alignment_sweep import sectioned_solid_horizontal_mesh
    from ada.geom import curves as geo_cu

    cross = list(ifc_entity.CrossSections)
    if any(cs != cross[0] for cs in cross):
        raise NotImplementedError("IfcSectionedSolidHorizontal with varying cross-sections not yet native")

    profile = get_surface(cross[0])
    outer = getattr(profile, "outer_curve", None)
    # The 2D profile outline (the swept cross-section). IndexedPolyCurve/PolyLine expose their
    # vertices directly; a bare curve type without a vertex list can't seed a swept polygon.
    if isinstance(outer, geo_cu.IndexedPolyCurve):
        pts = outer.get_points()
    elif isinstance(outer, geo_cu.PolyLine):
        pts = [tuple(p) for p in outer.points]
    else:
        raise NotImplementedError(f"sectioned-solid profile outline {type(outer).__name__} not supported")
    if not pts or len(pts) < 3:
        raise NotImplementedError("sectioned-solid profile has no polygon outline")

    directrix = get_curve(ifc_entity.Directrix)
    dists = [_distance_along(p) for p in ifc_entity.CrossSectionPositions]
    fixed_ref = (0.0, 0.0, 1.0)
    coords, tris = sectioned_solid_horizontal_mesh(
        directrix, np.asarray(pts, dtype=float)[:, :2], dists[0], dists[-1], fixed_ref=fixed_ref
    )
    return geo_su.TriangulatedFaceSet(
        coordinates=[Point(float(c[0]), float(c[1]), float(c[2])) for c in coords],
        normals=[],
        indices=(tris + 1).reshape(-1).tolist(),  # IFC face indices are 1-based
    )


def faceted_brep(ifc_entity: ifcopenshell.entity_instance) -> geo_so.FacetedBrep:
    # Handles IfcFacetedBrep and the sibling IfcFacetedBrepWithVoids (adds inner void shells).
    voids = [closed_shell(v) for v in ifc_entity.Voids] if ifc_entity.is_a("IfcFacetedBrepWithVoids") else []
    return geo_so.FacetedBrep(outer=closed_shell(ifc_entity.Outer), voids=voids)


def swept_disk_solid(ifc_entity: ifcopenshell.entity_instance) -> geo_so.SweptDiskSolid:
    # Covers the IfcSweptDiskSolidPolygonal subtype (which adds a FilletRadius).
    fillet_radius = getattr(ifc_entity, "FilletRadius", None)
    return geo_so.SweptDiskSolid(
        directrix=get_curve(ifc_entity.Directrix),
        radius=ifc_entity.Radius,
        inner_radius=ifc_entity.InnerRadius,
        start_param=ifc_entity.StartParam,
        end_param=ifc_entity.EndParam,
        fillet_radius=fillet_radius,
    )


def ifc_sphere(ifc_entity: ifcopenshell.entity_instance) -> geo_so.Sphere:
    center = Point(*ifc_entity.Position.Location.Coordinates)
    return geo_so.Sphere(center=center, radius=ifc_entity.Radius)


def extruded_solid_area(ifc_entity: ifcopenshell.entity_instance) -> geo_so.ExtrudedAreaSolid:
    extrude_dir = ifc_direction(ifc_entity.ExtrudedDirection)
    position = axis3d(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    swept_area = get_surface(ifc_entity.SweptArea)
    return geo_so.ExtrudedAreaSolid(
        swept_area=swept_area, position=position, depth=ifc_entity.Depth, extruded_direction=extrude_dir
    )


def extruded_solid_area_tapered(ifc_entity: ifcopenshell.entity_instance) -> geo_so.ExtrudedAreaSolidTapered:
    base = extruded_solid_area(ifc_entity)
    return geo_so.ExtrudedAreaSolidTapered(
        swept_area=base.swept_area,
        position=base.position,
        depth=base.depth,
        extruded_direction=base.extruded_direction,
        end_swept_area=get_surface(ifc_entity.EndSweptArea),
    )


def fixed_reference_swept_area_solid(
    ifc_entity: ifcopenshell.entity_instance,
) -> geo_so.FixedReferenceSweptAreaSolid:
    # StartParam / EndParam are intentionally dropped: for a bounded directrix (IfcGradientCurve) the
    # whole curve is swept. FixedReference (default +Z) IS kept — the native ngeom sweep uses it to
    # orient the profile frame (no Frenet roll).
    #
    # The entity is read with IFC's semantics into adapy's sweep convention
    # (``plan.sweeps.adapy_fixed_reference_sweep``, the inverse of what the writers state).
    from ada.cadit.ifc.plan.sweeps import adapy_fixed_reference_sweep

    position = axis3d(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    fixed_ref = (
        tuple(ifc_entity.FixedReference.DirectionRatios)
        if getattr(ifc_entity, "FixedReference", None) is not None
        else (0.0, 0.0, 1.0)
    )
    return adapy_fixed_reference_sweep(
        get_surface(ifc_entity.SweptArea), position, get_curve(ifc_entity.Directrix), fixed_ref
    )


def revolved_solid_area(ifc_entity: ifcopenshell.entity_instance) -> geo_so.RevolvedAreaSolid:
    revolve_axis = axis1placement(ifc_entity.Axis)
    position = axis3d(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    swept_area = get_surface(ifc_entity.SweptArea)
    return geo_so.RevolvedAreaSolid(
        swept_area=swept_area,
        position=position,
        axis=revolve_axis,
        angle=ifc_entity.Angle,
    )


def ifc_cylinder(ifc_entity: ifcopenshell.entity_instance) -> geo_so.Cylinder:
    position = axis2placement(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    return geo_so.Cylinder(position=position, radius=ifc_entity.Radius, height=ifc_entity.Height)


def ifc_cone(ifc_entity: ifcopenshell.entity_instance) -> geo_so.Cone:
    position = axis2placement(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    return geo_so.Cone(position=position, bottom_radius=ifc_entity.BottomRadius, height=ifc_entity.Height)


def ifc_rectangular_pyramid(ifc_entity: ifcopenshell.entity_instance) -> geo_so.RectangularPyramid:
    position = axis2placement(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    return geo_so.RectangularPyramid(
        position=position,
        x_length=ifc_entity.XLength,
        y_length=ifc_entity.YLength,
        z_length=ifc_entity.Height,
    )


def ifc_block(ifc_entity: ifcopenshell.entity_instance) -> geo_so.Box:
    position = axis2placement(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    return geo_so.Box(
        position=position, x_length=ifc_entity.XLength, y_length=ifc_entity.YLength, z_length=ifc_entity.ZLength
    )
