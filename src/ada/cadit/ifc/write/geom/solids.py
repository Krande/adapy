from __future__ import annotations

import ifcopenshell

from ada.cadit.ifc.write.geom.placement import (
    direction,
    ifc_placement_from_axis3d,
    point,
)
from ada.config import logger
from ada.geom import curves as geo_cu
from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su

from .curves import (
    b_spline_curve_with_knots,
    circle_curve,
    indexed_poly_curve,
    poly_line,
    rational_b_spline_curve_with_knots,
)
from .surfaces import arbitrary_profile_def, create_closed_shell


def faceted_brep(fb: geo_so.FacetedBrep, f: ifcopenshell.file) -> ifcopenshell.entity_instance:
    """Converts a FacetedBrep to an IfcFacetedBrep, or IfcFacetedBrepWithVoids when it has
    inner void shells."""
    outer = create_closed_shell(fb.outer, f)
    if not fb.voids:
        return f.create_entity("IfcFacetedBrep", Outer=outer)
    voids = [create_closed_shell(v, f) for v in fb.voids]
    return f.create_entity("IfcFacetedBrepWithVoids", Outer=outer, Voids=voids)


def _directrix(curve: geo_cu.CURVE_GEOM_TYPES, f: ifcopenshell.file) -> ifcopenshell.entity_instance:
    """Write a sweep directrix curve to its matching IFC curve entity."""
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        return indexed_poly_curve(curve, f)
    elif isinstance(curve, geo_cu.PolyLine):
        return poly_line(curve, f)
    elif isinstance(curve, geo_cu.Circle):
        return circle_curve(curve, f)
    elif isinstance(curve, geo_cu.BSplineCurveWithKnots):
        return _b_spline_directrix(curve, f)
    raise NotImplementedError(f"Unsupported directrix curve type: {type(curve)}")


#: Points a B-spline directrix is sampled into where the schema has no B-spline with knots (IFC2X3).
SPLINE_DIRECTRIX_SAMPLES = 64


def _b_spline_directrix(curve: geo_cu.BSplineCurveWithKnots, f: ifcopenshell.file) -> ifcopenshell.entity_instance:
    """A B-spline directrix as the exact curve (IFC4 on), rational with its weights (an arc as a degree-2 rational
    B-spline); IFC2X3 has no B-spline with knots, so there it is a polyline through points sampled on the curve,
    which is said."""
    if f.schema == "IFC2X3":
        logger.warning(
            f"IFC2X3 has no {type(curve).__name__}: the sweep directrix is written as a polyline through "
            f"{SPLINE_DIRECTRIX_SAMPLES} points on the curve"
        )
        return poly_line(geo_cu.PolyLine(list(curve.sample(SPLINE_DIRECTRIX_SAMPLES))), f)
    if isinstance(curve, geo_cu.RationalBSplineCurveWithKnots):
        return rational_b_spline_curve_with_knots(curve, f)
    return b_spline_curve_with_knots(curve, f)


def fixed_reference_swept_area_solid(
    frs: geo_so.FixedReferenceSweptAreaSolid, f: ifcopenshell.file
) -> ifcopenshell.entity_instance:
    """Converts a FixedReferenceSweptAreaSolid to an IfcFixedReferenceSweptAreaSolid.

    The attributes come from ``plan.sweeps.ifc_fixed_reference_sweep``, which restates adapy's
    sweep with IFC's semantics (no second placement of the directrix, the profile's "up" as the
    fixed reference) -- the same statement every IFC writer makes of it."""
    from ada.cadit.ifc.plan.sweeps import ifc_fixed_reference_sweep
    from ada.geom.direction import Direction

    ifc = ifc_fixed_reference_sweep(frs)
    kwargs = dict(
        SweptArea=arbitrary_profile_def(ifc.swept_area, f),
        Directrix=_directrix(ifc.directrix, f),
        FixedReference=direction(Direction(*ifc.fixed_reference), f),
    )
    from ada.geom.placement import Axis2Placement3D

    # Stated even when it is the identity: IFC2X3 requires the attribute.
    kwargs["Position"] = ifc_placement_from_axis3d(ifc.position or Axis2Placement3D(), f)
    return f.create_entity("IfcFixedReferenceSweptAreaSolid", **kwargs)


def rectangular_pyramid(rp: geo_so.RectangularPyramid, f: ifcopenshell.file) -> ifcopenshell.entity_instance:
    """Converts a RectangularPyramid to an IfcRectangularPyramid."""
    return f.create_entity(
        "IfcRectangularPyramid",
        Position=ifc_placement_from_axis3d(rp.position, f),
        XLength=float(rp.x_length),
        YLength=float(rp.y_length),
        Height=float(rp.z_length),
    )


def swept_disk_solid(sds: geo_so.SweptDiskSolid, f: ifcopenshell.file) -> ifcopenshell.entity_instance:
    """Converts a SweptDiskSolid to an IfcSweptDiskSolid."""
    kwargs = dict(Directrix=_directrix(sds.directrix, f), Radius=float(sds.radius))
    if sds.inner_radius is not None:
        kwargs["InnerRadius"] = float(sds.inner_radius)
    if sds.start_param is not None:
        kwargs["StartParam"] = float(sds.start_param)
    if sds.end_param is not None:
        kwargs["EndParam"] = float(sds.end_param)
    return f.create_entity("IfcSweptDiskSolid", **kwargs)


def extruded_area_solid(
    eas: geo_so.ExtrudedAreaSolid, f: ifcopenshell.file, profile: ifcopenshell.entity_instance = None
) -> ifcopenshell.entity_instance:
    """Converts an ExtrudedAreaSolid to an IFC representation"""

    axis3d = ifc_placement_from_axis3d(eas.position, f)
    if profile is not None:
        pass
    elif isinstance(eas.swept_area, geo_su.ArbitraryProfileDef):
        profile = arbitrary_profile_def(eas.swept_area, f)
    else:
        raise NotImplementedError(f"Unsupported swept area type: {type(eas.swept_area)}")

    extrude_direction = direction(eas.extruded_direction, f)
    return f.create_entity("IfcExtrudedAreaSolid", profile, axis3d, extrude_direction, eas.depth)


def extruded_area_solid_tapered(
    eas: geo_so.ExtrudedAreaSolidTapered, f: ifcopenshell.file
) -> ifcopenshell.entity_instance:
    """Converts an ExtrudedAreaSolidTapered to an IFC representation"""

    axis3d = ifc_placement_from_axis3d(eas.position, f)
    profile = arbitrary_profile_def(eas.swept_area, f)
    end_profile = arbitrary_profile_def(eas.end_swept_area, f)
    extrude_direction = direction(eas.extruded_direction, f)

    return f.create_entity(
        "IfcExtrudedAreaSolidTapered",
        SweptArea=profile,
        Position=axis3d,
        ExtrudedDirection=extrude_direction,
        Depth=eas.depth,
        EndSweptArea=end_profile,
    )


def revolved_area_solid(
    ras: geo_so.RevolvedAreaSolid, f: ifcopenshell.file, profile: ifcopenshell.entity_instance = None
) -> ifcopenshell.entity_instance:
    """Converts a RevolvedAreaSolid to an IFC representation.

    The geom carries the revolution axis in global coordinates (the convention
    both CAD backends build from). ``IfcRevolvedAreaSolid.Axis`` is defined in the
    ``Position`` coordinate system, so we transform global -> local here — keeping
    the geom backend-native while emitting spec-correct IFC.

    ``profile`` lets the caller reuse a parametric profile def (carrying the ADA parameter bag)
    so the section round-trips exactly — used by the pipe elbow.
    """
    import math

    from ada.cadit.ifc.utils import plane_angle_scale

    axis3d = ifc_placement_from_axis3d(ras.position, f)

    if profile is not None:
        pass
    elif isinstance(ras.swept_area, geo_su.ArbitraryProfileDef):
        profile = arbitrary_profile_def(ras.swept_area, f)
    else:
        raise NotImplementedError(f"Unsupported swept area type: {type(ras.swept_area)}")

    loc_pt, loc_dir = _axis_global_to_position_local(ras)
    revolve_axis1 = f.create_entity("IfcAxis1Placement", point(loc_pt, f), direction(loc_dir, f))
    angle = math.radians(ras.angle) / plane_angle_scale(f)

    return f.create_entity("IfcRevolvedAreaSolid", SweptArea=profile, Position=axis3d, Axis=revolve_axis1, Angle=angle)


def _axis_global_to_position_local(ras: geo_so.RevolvedAreaSolid):
    """Express the (global) revolution axis in ``ras.position``'s local frame."""
    import numpy as np

    pos = ras.position
    xdir = np.asarray(pos.ref_direction, dtype=float)
    zdir = np.asarray(pos.axis, dtype=float)
    xdir = xdir / np.linalg.norm(xdir)
    zdir = zdir / np.linalg.norm(zdir)
    ydir = np.cross(zdir, xdir)
    rot = np.column_stack([xdir, ydir, zdir])  # local -> global

    origin = np.asarray(pos.location, dtype=float)
    ax_loc = np.asarray(ras.axis.location, dtype=float)
    ax_dir = np.asarray(ras.axis.axis, dtype=float)

    local_loc = rot.T @ (ax_loc - origin)
    local_dir = rot.T @ ax_dir
    return tuple(float(x) for x in local_loc), tuple(float(x) for x in local_dir)
