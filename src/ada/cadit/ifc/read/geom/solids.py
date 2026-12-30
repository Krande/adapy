import ifcopenshell

from ada.cadit.ifc.utils import plane_angle_scale
from ada.config import logger
from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point

from .curves import get_curve
from .placement import axis1placement, axis2placement, axis3d, ifc_direction
from .surfaces import closed_shell, get_surface


def _distance_along(placement: ifcopenshell.entity_instance) -> float:
    """Arc-length distance of an IfcAxis2PlacementLinear along its base curve — the
    IfcPointByDistanceExpression.DistanceAlong at its Location."""
    dist = placement.Location.DistanceAlong
    return float(dist.wrappedValue if hasattr(dist, "wrappedValue") else dist)


def sectioned_solid_horizontal(
    ifc_entity: ifcopenshell.entity_instance,
) -> geo_so.FixedReferenceSweptAreaSolid | geo_su.TriangulatedFaceSet:
    """IfcSectionedSolidHorizontal — a profile swept along a (horizontal alignment) directrix, its
    cross-sections placed at distances along it. For a CONSTANT cross-section (all sections equal)
    this is a fixed-reference sweep over the directrix range [first, last] cross-section distance,
    and along a horizontal alignment, with or without a gradient, it is read as one. Along any other
    directrix it is evaluated to a triangulated shell (no OCC kernel, which otherwise explodes the
    swept solid into thousands of loose faces). There, a profile with a void or an arc is not handled, nor are
    varying cross-sections along any directrix (NotImplementedError -> the caller's kernel fallback)."""
    import numpy as np

    from ada.cadit.ifc.plan.sweeps import profile_with_swapped_axes
    from ada.cadit.ngeom._alignment_sweep import (
        alignment_part,
        sectioned_solid_horizontal_mesh,
    )
    from ada.geom import curves as geo_cu

    cross = list(ifc_entity.CrossSections)
    if any(cs != cross[0] for cs in cross):
        raise NotImplementedError("IfcSectionedSolidHorizontal with varying cross-sections not yet native")

    profile = get_surface(cross[0])
    directrix = get_curve(ifc_entity.Directrix)
    dists = [_distance_along(p) for p in ifc_entity.CrossSectionPositions]
    if isinstance(directrix, geo_cu.GradientCurve) or (
        isinstance(directrix, geo_cu.CompositeCurve)
        and all(isinstance(s, geo_cu.CurveSegment) for s in directrix.segments)
    ):
        # Across is the section's x axis and up its y; a sweep along an alignment has them the other way round.
        return geo_so.FixedReferenceSweptAreaSolid(
            profile_with_swapped_axes(profile),
            Axis2Placement3D(),
            alignment_part(directrix, dists[0], dists[-1]),
            fixed_reference=Direction(0.0, 0.0, 1.0),
        )

    outer = getattr(profile, "outer_curve", None)
    if getattr(profile, "inner_curves", None):
        raise NotImplementedError("the sweep of one polygon has no void")
    if any(isinstance(s, geo_cu.ArcLine) for s in getattr(outer, "segments", None) or ()):
        raise NotImplementedError("the sweep of one polygon has no arcs")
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
    directrix = get_curve(ifc_entity.Directrix)
    _warn_of_a_part(ifc_entity, directrix)
    return geo_so.SweptDiskSolid(
        directrix=directrix,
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
    directrix = get_curve(ifc_entity.Directrix)
    _warn_of_a_part(ifc_entity, directrix)
    return adapy_fixed_reference_sweep(get_surface(ifc_entity.SweptArea), position, directrix, fixed_ref)


def surface_curve_swept_area_solid(
    ifc_entity: ifcopenshell.entity_instance,
) -> geo_so.FixedReferenceSweptAreaSolid:
    """IfcSurfaceCurveSweptAreaSolid along a curve in a plane. The profile's x axis follows the normal of the
    reference surface, so on a plane this is the sweep with that normal as its fixed reference. On a curved surface
    the normal turns along the path, which no fixed reference states (NotImplementedError)."""
    from ada.cadit.ifc.plan.sweeps import adapy_fixed_reference_sweep

    surface = ifc_entity.ReferenceSurface
    if not surface.is_a("IfcPlane"):
        raise NotImplementedError(f"IfcSurfaceCurveSweptAreaSolid on an {surface.is_a()}")
    directrix = get_curve(ifc_entity.Directrix)
    if not _covers_curve(directrix, ifc_entity.StartParam, ifc_entity.EndParam):
        raise NotImplementedError("IfcSurfaceCurveSweptAreaSolid over a part of its directrix")
    position = axis3d(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    normal = tuple(float(c) for c in axis3d(surface.Position).axis)
    return adapy_fixed_reference_sweep(get_surface(ifc_entity.SweptArea), position, directrix, normal)


def _warn_of_a_part(ifc_entity: ifcopenshell.entity_instance, directrix) -> None:
    """Sweeps carry no range of their directrix here: say so when the file states one that may be a part of it."""
    if not _covers_curve(directrix, ifc_entity.StartParam, ifc_entity.EndParam):
        logger.warning(
            "#%d %s: swept along its whole directrix; StartParam %s and EndParam %s are not applied",
            ifc_entity.id(),
            ifc_entity.is_a(),
            ifc_entity.StartParam,
            ifc_entity.EndParam,
        )


def _covers_curve(curve, start, end) -> bool:
    """Whether the parameters ``start`` and ``end`` (or None, not stated) are the ends of the bounded ``curve``."""
    from ada.geom import curves as geo_cu

    start, end = (None if p is None else float(getattr(p, "wrappedValue", p)) for p in (start, end))
    if start is None and end is None:
        return True
    if isinstance(curve, geo_cu.PolyLine):
        last = len(curve.points) - 1.0
    elif isinstance(curve, (geo_cu.IndexedPolyCurve, geo_cu.CompositeCurve)):
        last = float(len(curve.segments))
    elif isinstance(curve, geo_cu.BSplineCurveWithKnots):
        first, last = float(curve.knots[0]), float(curve.knots[-1])
        return abs((first if start is None else start) - first) < 1e-9 and (end is None or abs(end - last) < 1e-9)
    else:
        return False
    return abs(start or 0.0) < 1e-9 and (end is None or abs(end - last) < 1e-9)


def revolved_solid_area(ifc_entity: ifcopenshell.entity_instance) -> geo_so.RevolvedAreaSolid:
    """IfcRevolvedAreaSolid in the conventions of ``RevolvedAreaSolid``: the inverse of
    ``write.geom.solids.revolved_area_solid``."""
    position, axis, angle = revolved_solid_frame(ifc_entity)
    return geo_so.RevolvedAreaSolid(
        swept_area=get_surface(ifc_entity.SweptArea), position=position, axis=axis, angle=angle
    )


def revolved_solid_frame(ifc_entity: ifcopenshell.entity_instance) -> tuple[Axis2Placement3D, Axis1Placement, float]:
    """The position, axis and angle of an IfcRevolvedAreaSolid in the conventions of ``RevolvedAreaSolid``.

    ``Angle`` is in the plane angle unit of the file and becomes degrees. ``Axis`` is given in the
    coordinate system of ``Position`` and becomes global."""
    import math

    import numpy as np

    position = axis3d(ifc_entity.Position) if ifc_entity.Position is not None else Axis2Placement3D()
    axis = axis1placement(ifc_entity.Axis)

    zdir = np.asarray(position.axis, dtype=float)
    zdir = zdir / np.linalg.norm(zdir)
    xdir = np.asarray(position.ref_direction, dtype=float)
    if abs(float(xdir @ zdir)) > 1e-12:
        # IFC projects a RefDirection that is not normal to Axis onto the plane normal to it. State the
        # projection, so every consumer of the solid takes the axis back to this same frame.
        xdir = xdir - float(xdir @ zdir) * zdir
        position = Axis2Placement3D(position.location, position.axis, Direction(*(xdir / np.linalg.norm(xdir))))
    xdir = xdir / np.linalg.norm(xdir)
    rot = np.column_stack([xdir, np.cross(zdir, xdir), zdir])
    axis_location = rot @ np.asarray(axis.location, dtype=float) + np.asarray(position.location, dtype=float)

    return (
        position,
        Axis1Placement(Point(*axis_location), Direction(*(rot @ np.asarray(axis.axis, dtype=float)))),
        math.degrees(float(ifc_entity.Angle) * plane_angle_scale(ifc_entity.file)),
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
