import math
from contextlib import contextmanager
from contextvars import ContextVar

import ifcopenshell
import numpy as np

from ada.core.utils import flatten
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

from .curves import edge_loop, get_curve


def plane(ifc_entity: ifcopenshell.entity_instance) -> geo_su.Plane:
    from .placement import axis3d

    return geo_su.Plane(position=axis3d(ifc_entity.Position))


def half_space_solid(ifc_entity: ifcopenshell.entity_instance) -> geo_su.HalfSpaceSolid:
    """IfcHalfSpaceSolid (and the IfcPolygonalBoundedHalfSpace subtype) -> the unbounded
    HalfSpaceSolid adapy already knows how to cut with (see occ.geom.boolean). The polygonal
    bound of the subtype is dropped: half-spaces only appear here as boolean cut operands,
    where the unbounded plane gives the same trim for the clipped bodies in practice."""
    base = ifc_entity.BaseSurface
    if not base.is_a("IfcPlane"):
        raise NotImplementedError(f"HalfSpaceSolid base surface {base.is_a()} is not implemented")
    return geo_su.HalfSpaceSolid(base_surface=plane(base), agreement_flag=ifc_entity.AgreementFlag)


def get_surface(ifc_entity: ifcopenshell.entity_instance) -> geo_su.SURFACE_GEOM_TYPES:
    """An IfcProfileDef as adapy's own, in the coordinate system of the solid swept from it."""
    if ifc_entity.is_a("IfcArbitraryProfileDefWithVoids") or ifc_entity.is_a("IfcArbitraryClosedProfileDef"):
        return arbitrary_closed_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcDerivedProfileDef"):
        return derived_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcParameterizedProfileDef"):
        return _placed_profile(ifc_entity, _parameterized_profile_def(ifc_entity))
    else:
        raise NotImplementedError(f"Geometry type {ifc_entity.is_a()} not implemented")


def _parameterized_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.SURFACE_GEOM_TYPES:
    # ``is_a`` is true of a parent class too, so each subtype is asked for before its parent: read as the parent, a
    # hollow profile loses its void, a rounded one its corners and an asymmetric one its other flange.
    if ifc_entity.is_a("IfcAsymmetricIShapeProfileDef"):  # a subtype of IfcIShapeProfileDef in IFC2X3
        return asymmetric_i_shape_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcIShapeProfileDef"):
        return i_shape_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcTShapeProfileDef"):
        return t_shape_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcCircleHollowProfileDef"):
        return circle_hollow_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcCircleProfileDef"):
        return circle_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcRectangleHollowProfileDef"):
        return rectangle_hollow_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcRoundedRectangleProfileDef"):
        return rounded_rectangle_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcRectangleProfileDef"):
        return rectangle_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcUShapeProfileDef"):
        return u_shape_profile_def(ifc_entity)
    elif ifc_entity.is_a("IfcLShapeProfileDef"):
        return l_shape_profile_def(ifc_entity)
    else:
        raise NotImplementedError(f"Geometry type {ifc_entity.is_a()} not implemented")


def _placed_profile(
    ifc_entity: ifcopenshell.entity_instance, profile: geo_su.SURFACE_GEOM_TYPES
) -> geo_su.SURFACE_GEOM_TYPES:
    """``profile`` moved and turned by the entity's Position: adapy's profiles have none of their own."""
    position = getattr(ifc_entity, "Position", None)
    if position is None:
        return profile
    u = np.asarray(position.RefDirection.DirectionRatios if position.RefDirection else (1.0, 0.0), dtype=float)
    u = u / np.linalg.norm(u)
    r = np.array([[u[0], -u[1]], [u[1], u[0]]])
    t = np.asarray(position.Location.Coordinates, dtype=float)[:2]
    if np.array_equal(r, np.eye(2)) and not t.any():
        return profile
    from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

    return _transformed_profile(parametric_profile_to_arbitrary(profile), r, t)


def _transformed_profile(profile: geo_su.ArbitraryProfileDef, r: np.ndarray, t: np.ndarray):
    profile.outer_curve = _xform_curve_2d(profile.outer_curve, r, t)
    profile.inner_curves = [_xform_curve_2d(c, r, t) for c in profile.inner_curves]
    return profile


def _operator_2d_matrix(op: ifcopenshell.entity_instance) -> tuple[np.ndarray, np.ndarray]:
    """IfcCartesianTransformationOperator2D -> (R 2x2, t) so a point maps P' = R @ P + t.

    R = [u * Scale | v * Scale2], t = LocalOrigin. u is Axis1. v is at right angles to u, on the side Axis2 is on, or
    on the left when it is absent: IFC takes no more than the side from it (IfcBaseAxis), so the operator can mirror
    but not shear. Scale is 1 when absent, and Scale2 (of the nonUniform subtype) is Scale."""

    def unit(axis):
        ratios = np.asarray(axis.DirectionRatios, dtype=float)[:2]
        return ratios / np.linalg.norm(ratios)

    axis1, axis2 = op.Axis1 and unit(op.Axis1), op.Axis2 and unit(op.Axis2)
    if axis1 is not None:
        u, v = axis1, np.array([-axis1[1], axis1[0]])
        if axis2 is not None and float(axis2 @ v) < 0.0:
            v = -v
    elif axis2 is not None:
        u, v = np.array([axis2[1], -axis2[0]]), axis2
    else:
        u, v = np.eye(2)
    scale = float(op.Scale) if op.Scale is not None else 1.0
    scale2 = getattr(op, "Scale2", None)
    r = np.column_stack([u * scale, v * (scale if scale2 is None else float(scale2))])
    t = np.asarray(op.LocalOrigin.Coordinates if op.LocalOrigin is not None else (0.0, 0.0), dtype=float)[:2]
    return r, t


def _xform_curve_2d(curve: geo_cu.CURVE_GEOM_TYPES, r: np.ndarray, t: np.ndarray) -> geo_cu.CURVE_GEOM_TYPES:
    """Apply a 2D affine transform (R @ P + t) to a planar profile curve by transforming its points.
    Exact for straight edges, and for circles and arcs under one scale (a similarity map keeps a
    3-point arc a 3-point arc). Under two scales an arc becomes part of an ellipse, which adapy's
    extrusions do not have: NotImplementedError, and the caller falls back to its geometry kernel."""

    def xf(p):
        return (r @ np.asarray(p, dtype=float)[:2] + t).tolist()

    def one_scale():
        a, b = np.linalg.norm(r, axis=0)
        if abs(a - b) > 1e-9 * max(a, b):
            raise NotImplementedError("IfcDerivedProfileDef: an arc under two scales is part of an ellipse")
        return float(a)

    if isinstance(curve, geo_cu.IndexedPolyCurve):
        segs = []
        for s in curve.segments:
            if isinstance(s, geo_cu.ArcLine):
                one_scale()
                segs.append(geo_cu.ArcLine(xf(s.start), xf(s.midpoint), xf(s.end)))
            else:
                segs.append(geo_cu.Edge(xf(s.start), xf(s.end)))
        return geo_cu.IndexedPolyCurve(segs, curve.self_intersect)
    if isinstance(curve, geo_cu.PolyLine):
        return geo_cu.PolyLine([Point(*xf(p)) for p in curve.points])
    if isinstance(curve, geo_cu.Circle):
        # A whole circle: where it starts, and which way it runs, make no difference to the area in it.
        centre = Point(*xf(curve.position.location), 0.0)
        return geo_cu.Circle(Axis2Placement3D(centre), curve.radius * one_scale())
    raise NotImplementedError(f"IfcDerivedProfileDef transform of {type(curve).__name__} not supported")


def derived_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    """IfcDerivedProfileDef: a parent profile transformed by an IfcCartesianTransformationOperator2D.
    Read the parent natively and bake the 2D operator into its curve points, keeping the result a
    native ArbitraryProfileDef (no OCC)."""
    from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

    parent = parametric_profile_to_arbitrary(get_surface(ifc_entity.ParentProfile))
    if ifc_entity.is_a("IfcMirroredProfileDef"):  # its Operator is derived, and so not in the file: x becomes -x
        return _transformed_profile(parent, np.diag([-1.0, 1.0]), np.zeros(2))
    return _transformed_profile(parent, *_operator_2d_matrix(ifc_entity.Operator))


#: Set while a product that adapy wrote is read, see :func:`profiles_of_adapy_sections`.
_ADAPY_SECTIONS: ContextVar[bool] = ContextVar("adapy_sections", default=False)


@contextmanager
def profiles_of_adapy_sections(product: ifcopenshell.entity_instance):
    """Read the profiles of ``product`` with the origin of adapy's sections where adapy wrote it. That is another one
    for a channel only: its section has it on the back of the web, and the writers state no Position for that. A
    beam gets its place by its section; this is for one written as a column, a member or a cable tray, say."""
    from ada.cadit.ifc.read.reader_utils import written_by_adapy

    token = _ADAPY_SECTIONS.set(written_by_adapy(product))
    try:
        yield
    finally:
        _ADAPY_SECTIONS.reset(token)


def u_shape_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    """IfcUShapeProfileDef -> ArbitraryProfileDef, about the middle of its bounding box as IFC has it; of a product
    adapy wrote, about the back of its web (:func:`profiles_of_adapy_sections`)."""
    h, w, tw, tf = (getattr(ifc_entity, k) for k in ("Depth", "FlangeWidth", "WebThickness", "FlangeThickness"))
    fillet, edge = ifc_entity.FilletRadius or 0.0, ifc_entity.EdgeRadius or 0.0
    x0 = 0.0 if _ADAPY_SECTIONS.get() and ifc_entity.Position is None else -w / 2
    lower = [(x0, -h / 2), (x0 + w, -h / 2), (x0 + w, tf - h / 2, edge), (x0 + tw, tf - h / 2, fillet)]
    return _outline(ifc_entity, lower + [(x, -y, *rest) for x, y, *rest in reversed(lower)])


def l_shape_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    """IfcLShapeProfileDef -> ArbitraryProfileDef, about the middle of its bounding box, with the heel at the lower left"""
    from ada.cadit.ifc.read.section_place import angle_dimensions

    of = angle_dimensions(ifc_entity.get_info(recursive=False))
    x, y, t = of["w_btn"] / 2, of["h"] / 2, of["t_w"]
    fillet, edge = of["r"] or 0.0, ifc_entity.EdgeRadius or 0.0
    corners = [(-x, -y), (x, -y), (x, t - y, edge), (t - x, t - y, fillet), (t - x, y, edge), (-x, y)]
    return _outline(ifc_entity, corners)


def _closed(curve):
    """An outline back at its first point, which some programs do not list again: the solid of one that is not lacks
    the side between its ends."""
    if not isinstance(curve, geo_cu.PolyLine) or len(curve.points) < 3:
        return curve
    points = np.array([p[:2] for p in curve.points], dtype=float)
    if np.linalg.norm(points[0] - points[-1]) <= 1e-9 * np.ptp(points, axis=0).max():
        return curve
    return geo_cu.PolyLine([*curve.points, curve.points[0]])


def arbitrary_closed_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    outer_curve = _closed(get_curve(ifc_entity.OuterCurve))

    inner_curves = []
    if hasattr(ifc_entity, "InnerCurves"):
        for inner_curve in ifc_entity.InnerCurves:
            inner_curves.append(_closed(get_curve(inner_curve)))

    return geo_su.ArbitraryProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        outer_curve=outer_curve,
        inner_curves=inner_curves,
    )


def _outline(ifc_entity: ifcopenshell.entity_instance, corners: list[tuple]) -> geo_su.ArbitraryProfileDef:
    """A profile by its corners, ``(x, y)`` or ``(x, y, radius)``, each radius an exact arc. What is not drawn is
    reported."""
    from ada.api.curves import CurvePoly2d
    from ada.fem.formats import conversion_report
    from ada.sections.profiles import radii_fit

    def not_drawn(why: str, **measure) -> None:
        subject = ifc_entity.ProfileName or f"#{ifc_entity.id()}"
        conversion_report.current().approximated("IFC reader", ifc_entity.is_a(), subject, why, **measure)

    for name in ("FlangeSlope", "WebSlope", "BottomFlangeSlope", "TopFlangeSlope", "LegSlope"):
        if slope := getattr(ifc_entity, name, None):
            not_drawn(f"{name} is not read, the flange, web or leg is straight", **{name: slope})
    if not radii_fit(corners):
        not_drawn("its radii do not fit its edges, the corners are sharp")
        corners = [c[:2] for c in corners]
    return geo_su.ArbitraryProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        outer_curve=CurvePoly2d([c if len(c) == 3 and c[2] else c[:2] for c in corners]).curve_geom(),
        profile_name=ifc_entity.ProfileName,
    )


def _i_corners(h, tw, top: tuple, bottom: tuple) -> list[tuple]:
    """``top`` and ``bottom``: a flange's width, thickness, fillet radius and edge radius."""
    (wt, tt, ft, et), (wb, tb, fb, eb) = top, bottom
    right = [(wb / 2, -h / 2), (wb / 2, tb - h / 2, eb), (tw / 2, tb - h / 2, fb)]
    right += [(tw / 2, h / 2 - tt, ft), (wt / 2, h / 2 - tt, et), (wt / 2, h / 2)]
    return right + [(-x, *rest) for x, *rest in reversed(right)]


def asymmetric_i_shape_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    from ada.cadit.ifc.read.section_place import asymmetric_i_flanges

    info = ifc_entity.get_info(recursive=False)
    top, bottom = asymmetric_i_flanges(info)
    return _outline(ifc_entity, _i_corners(info["OverallDepth"], info["WebThickness"], top, bottom))


def i_shape_profile_def(
    ifc_entity: ifcopenshell.entity_instance,
) -> geo_su.IShapeProfileDef | geo_su.ArbitraryProfileDef:
    fillet, edge = ifc_entity.FilletRadius, getattr(ifc_entity, "FlangeEdgeRadius", None)  # no edge in IFC2X3
    if fillet or edge:
        flange = (ifc_entity.OverallWidth, ifc_entity.FlangeThickness, fillet or 0.0, edge or 0.0)
        return _outline(ifc_entity, _i_corners(ifc_entity.OverallDepth, ifc_entity.WebThickness, flange, flange))
    return geo_su.IShapeProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        overall_width=ifc_entity.OverallWidth,
        overall_depth=ifc_entity.OverallDepth,
        web_thickness=ifc_entity.WebThickness,
        flange_thickness=ifc_entity.FlangeThickness,
        fillet_radius=fillet,
        flange_edge_radius=edge,
        flange_slope=getattr(ifc_entity, "FlangeSlope", None),
    )


def t_shape_profile_def(
    ifc_entity: ifcopenshell.entity_instance,
) -> geo_su.TShapeProfileDef | geo_su.ArbitraryProfileDef:
    fillet, edge, foot = (getattr(ifc_entity, k) or 0.0 for k in ("FilletRadius", "FlangeEdgeRadius", "WebEdgeRadius"))
    if fillet or edge or foot:
        h, w = ifc_entity.Depth, ifc_entity.FlangeWidth
        tw, under = ifc_entity.WebThickness, h / 2 - ifc_entity.FlangeThickness
        right = [(tw / 2, -h / 2, foot), (tw / 2, under, fillet), (w / 2, under, edge), (w / 2, h / 2)]
        return _outline(ifc_entity, right + [(-x, *rest) for x, *rest in reversed(right)])
    return geo_su.TShapeProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        depth=ifc_entity.Depth,
        flange_width=ifc_entity.FlangeWidth,
        web_thickness=ifc_entity.WebThickness,
        flange_thickness=ifc_entity.FlangeThickness,
        fillet_radius=ifc_entity.FilletRadius,
        flange_edge_radius=ifc_entity.FlangeEdgeRadius,
        web_edge_radius=ifc_entity.WebEdgeRadius,
        web_slope=ifc_entity.WebSlope,
        flange_slope=ifc_entity.FlangeSlope,
    )


def circle_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.CircleProfileDef:
    return geo_su.CircleProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        radius=ifc_entity.Radius,
    )


def triangulated_face_set(ifc_entity: ifcopenshell.entity_instance) -> geo_su.TriangulatedFaceSet:
    return geo_su.TriangulatedFaceSet(
        coordinates=[Point(*x) for x in ifc_entity.Coordinates.CoordList],
        indices=flatten(ifc_entity.CoordIndex),
        # Normals is OPTIONAL in the schema (flat shading when absent).
        normals=[Direction(*x) for x in ifc_entity.Normals or []],
        closed=ifc_entity.Closed,
        precision=_stated_precision(ifc_entity),
    )


def polygonal_face_set(ifc_entity: ifcopenshell.entity_instance) -> geo_su.PolygonalFaceSet:
    # Each IfcIndexedPolygonalFace carries 1-based CoordIndex into the shared point list, and the subtype
    # IfcIndexedPolygonalFaceWithVoids the loops of its holes as well.
    faces, holes = [], {}
    for i, face in enumerate(ifc_entity.Faces):
        faces.append(list(face.CoordIndex))
        if face.is_a("IfcIndexedPolygonalFaceWithVoids"):
            holes[i] = [list(loop) for loop in face.InnerCoordIndices]
    return geo_su.PolygonalFaceSet(
        coordinates=[Point(*x) for x in ifc_entity.Coordinates.CoordList],
        faces=faces,
        # OPTIONAL, without a default: a file that leaves it out says nothing of it.
        closed=ifc_entity.Closed,
        holes=holes or None,
        precision=_stated_precision(ifc_entity),
    )


def _stated_precision(item: ifcopenshell.entity_instance) -> float | None:
    """The precision of the context that ``item`` is represented in, or the finest of the file when that is not told
    by the item itself (an operand of a boolean). None when none is stated."""
    f = item.file
    contexts = [r.ContextOfItems for r in f.get_inverse(item) if r.is_a("IfcRepresentation")]
    # A subcontext derives its precision from its parent
    contexts = [getattr(c, "ParentContext", None) or c for c in contexts]
    contexts = contexts or f.by_type("IfcGeometricRepresentationContext", include_subtypes=False)
    stated = [c.Precision for c in contexts if getattr(c, "Precision", None)]
    return min((p for p in stated if p > 0.0), default=None)


def rectangle_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.RectangleProfileDef:
    return geo_su.RectangleProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        x_dim=ifc_entity.XDim,
        y_dim=ifc_entity.YDim,
    )


def _rectangle_outline(x_dim: float, y_dim: float, r: float | None) -> geo_cu.IndexedPolyCurve:
    """A rectangle about the origin, with a quarter circle of radius ``r`` in each corner where one is given."""
    hx, hy = float(x_dim) / 2.0, float(y_dim) / 2.0
    # A valid fillet can't exceed the half-extents; clamp defensively.
    r = min(float(r or 0.0), hx, hy)
    if r <= 1e-9:
        corners = [[-hx, -hy], [hx, -hy], [hx, hy], [-hx, hy]]
        return geo_cu.IndexedPolyCurve([geo_cu.Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])

    def arc(cx, cy, start, end, ang_mid_deg):
        # midpoint = the on-arc point at 45 deg into the corner (arc spans 90 deg)
        m = (cx + r * math.cos(math.radians(ang_mid_deg)), cy + r * math.sin(math.radians(ang_mid_deg)))
        return geo_cu.ArcLine(list(start), list(m), list(end))

    segs = [
        geo_cu.Edge([-hx + r, -hy], [hx - r, -hy]),  # bottom
        arc(hx - r, -hy + r, (hx - r, -hy), (hx, -hy + r), -45),  # bottom-right
        geo_cu.Edge([hx, -hy + r], [hx, hy - r]),  # right
        arc(hx - r, hy - r, (hx, hy - r), (hx - r, hy), 45),  # top-right
        geo_cu.Edge([hx - r, hy], [-hx + r, hy]),  # top
        arc(-hx + r, hy - r, (-hx + r, hy), (-hx, hy - r), 135),  # top-left
        geo_cu.Edge([-hx, hy - r], [-hx, -hy + r]),  # left
        arc(-hx + r, -hy + r, (-hx, -hy + r), (-hx + r, -hy), 225),  # bottom-left
    ]
    # A radius of half a side takes that side up whole.
    whole = [s for s in segs if isinstance(s, geo_cu.ArcLine) or math.dist(s.start, s.end) > 1e-9]
    return geo_cu.IndexedPolyCurve(whole)


def rounded_rectangle_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.SURFACE_GEOM_TYPES:
    """IfcRoundedRectangleProfileDef -> a rectangle (centred on the profile origin) with quarter-circle
    fillets of RoundingRadius at all four corners, materialised as an ArbitraryProfileDef whose outer
    curve is an IndexedPolyCurve of 4 Edges + 4 ArcLines. Falls back to a plain rectangle when the
    radius is ~0 (nothing to round). The dropped rounding was what made the bath-csg void read with
    sharp interior corners."""
    if float(ifc_entity.RoundingRadius or 0.0) <= 1e-9:
        return rectangle_profile_def(ifc_entity)
    return geo_su.ArbitraryProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        outer_curve=_rectangle_outline(ifc_entity.XDim, ifc_entity.YDim, ifc_entity.RoundingRadius),
        profile_name=ifc_entity.ProfileName,
    )


def rectangle_hollow_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    """IfcRectangleHollowProfileDef -> the outer rectangle and the void a wall inside it, each with the radius the
    file gives it, and sharp where it gives none."""
    x_dim, y_dim, wall = float(ifc_entity.XDim), float(ifc_entity.YDim), float(ifc_entity.WallThickness)
    inner = x_dim - 2.0 * wall, y_dim - 2.0 * wall
    return geo_su.ArbitraryProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        outer_curve=_rectangle_outline(x_dim, y_dim, ifc_entity.OuterFilletRadius),
        inner_curves=[_rectangle_outline(*inner, ifc_entity.InnerFilletRadius)] if min(inner) > 0.0 else [],
        profile_name=ifc_entity.ProfileName,
    )


def circle_hollow_profile_def(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ArbitraryProfileDef:
    """IfcCircleHollowProfileDef -> two circles; one where the wall fills the whole profile, up to the noise of a
    float: a circle of no radius cannot be built."""
    radius = float(ifc_entity.Radius)
    inner = radius - float(ifc_entity.WallThickness)
    radii = [radius, inner] if inner > 1e-6 * radius else [radius]
    outer, *voids = (geo_cu.Circle(Axis2Placement3D(), r) for r in radii)
    return geo_su.ArbitraryProfileDef(
        profile_type=geo_su.ProfileType.from_str(ifc_entity.ProfileType),
        outer_curve=outer,
        inner_curves=voids,
        profile_name=ifc_entity.ProfileName,
    )


def curve_bounded_plane(ifc_entity: ifcopenshell.entity_instance) -> geo_su.CurveBoundedPlane:
    from .curves import get_curve

    inner = [get_curve(c) for c in ifc_entity.InnerBoundaries] if ifc_entity.InnerBoundaries else []
    return geo_su.CurveBoundedPlane(
        basis_surface=plane(ifc_entity.BasisSurface),
        outer_boundary=get_curve(ifc_entity.OuterBoundary),
        inner_boundaries=inner,
    )


def poly_loop(ifc_entity: ifcopenshell.entity_instance) -> geo_cu.PolyLoop:
    return geo_cu.PolyLoop(polygon=[Point(p.Coordinates) for p in ifc_entity.Polygon])


def face_bound(
    ifc_entity: ifcopenshell.entity_instance,
    basis_surface: ifcopenshell.entity_instance | None = None,
) -> geo_su.FaceBound:
    """``basis_surface`` is the parent face's FaceSurface entity, used to pick only the
    p-curves that live on THAT surface (shared edges carry p-curves of both faces)."""

    ifc_bound = ifc_entity.Bound
    if ifc_bound.is_a("IfcEdgeLoop"):
        bound = edge_loop(ifc_bound, basis_surface=basis_surface)
    elif ifc_bound.is_a("IfcPolyLoop"):
        bound = poly_loop(ifc_bound)
    else:
        raise NotImplementedError(f"{ifc_entity} is not yet implemented.")

    return geo_su.FaceBound(
        bound=bound,
        orientation=ifc_entity.Orientation,
    )


def face(ifc_entity: ifcopenshell.entity_instance) -> geo_su.Face:
    """IfcFace -> Face. IfcFaceBound and IfcFaceOuterBound both read as FaceBound."""
    return geo_su.Face(bounds=[face_bound(b) for b in ifc_entity.Bounds])


def bspline_surface_with_knots(
    ifc_entity: ifcopenshell.entity_instance,
) -> geo_su.BSplineSurfaceWithKnots | geo_su.RationalBSplineSurfaceWithKnots:
    kwargs = dict(
        u_degree=ifc_entity.UDegree,
        v_degree=ifc_entity.VDegree,
        control_points_list=[[Point(*p) for p in x] for x in ifc_entity.ControlPointsList],
        surface_form=geo_su.BSplineSurfaceForm.from_str(ifc_entity.SurfaceForm),
        u_closed=ifc_entity.UClosed,
        v_closed=ifc_entity.VClosed,
        self_intersect=ifc_entity.SelfIntersect,
        u_multiplicities=ifc_entity.UMultiplicities,
        v_multiplicities=ifc_entity.VMultiplicities,
        u_knots=ifc_entity.UKnots,
        v_knots=ifc_entity.VKnots,
        knot_spec=geo_cu.KnotType.from_str(ifc_entity.KnotSpec),
    )
    # IfcRationalBSplineSurfaceWithKnots is a subtype of IfcBSplineSurfaceWithKnots — preserve
    # its per-control-point weights instead of silently downcasting to a non-rational surface.
    if ifc_entity.is_a("IfcRationalBSplineSurfaceWithKnots"):
        return geo_su.RationalBSplineSurfaceWithKnots(
            **kwargs, weights_data=[list(row) for row in ifc_entity.WeightsData]
        )
    return geo_su.BSplineSurfaceWithKnots(**kwargs)


def cylindrical_surface(ifc_entity: ifcopenshell.entity_instance) -> geo_su.CylindricalSurface:
    from .placement import axis3d

    return geo_su.CylindricalSurface(position=axis3d(ifc_entity.Position), radius=ifc_entity.Radius)


def spherical_surface(ifc_entity: ifcopenshell.entity_instance) -> geo_su.SphericalSurface:
    from .placement import axis3d

    return geo_su.SphericalSurface(position=axis3d(ifc_entity.Position), radius=ifc_entity.Radius)


def toroidal_surface(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ToroidalSurface:
    from .placement import axis3d

    return geo_su.ToroidalSurface(
        position=axis3d(ifc_entity.Position),
        major_radius=ifc_entity.MajorRadius,
        minor_radius=ifc_entity.MinorRadius,
    )


def surface_of_revolution(ifc_entity: ifcopenshell.entity_instance) -> geo_su.SurfaceOfRevolution:
    from .curves import get_curve
    from .placement import axis1placement, axis3d

    swept = ifc_entity.SweptCurve
    # IFC SweptCurve is an IfcProfileDef; the generatrix is its wrapped Curve.
    curve = get_curve(swept.Curve) if swept.is_a("IfcArbitraryOpenProfileDef") else get_curve(swept)
    return geo_su.SurfaceOfRevolution(
        swept_curve=curve,
        axis_position=axis1placement(ifc_entity.AxisPosition),
        position=axis3d(ifc_entity.Position) if ifc_entity.Position is not None else None,
    )


def face_surface_geom(ifc_surface: ifcopenshell.entity_instance) -> geo_su.SURFACE_GEOM_TYPES:
    """Read any supported IfcSurface used as an AdvancedFace.FaceSurface."""
    # IfcRationalBSplineSurfaceWithKnots is a subtype of IfcBSplineSurfaceWithKnots — the one
    # reader handles both and preserves rationality.
    if ifc_surface.is_a("IfcBSplineSurfaceWithKnots"):
        return bspline_surface_with_knots(ifc_surface)
    elif ifc_surface.is_a("IfcCylindricalSurface"):
        return cylindrical_surface(ifc_surface)
    elif ifc_surface.is_a("IfcSphericalSurface"):
        return spherical_surface(ifc_surface)
    elif ifc_surface.is_a("IfcToroidalSurface"):
        return toroidal_surface(ifc_surface)
    elif ifc_surface.is_a("IfcSurfaceOfRevolution"):
        return surface_of_revolution(ifc_surface)
    elif ifc_surface.is_a("IfcSurfaceOfLinearExtrusion"):
        return surface_of_linear_extrusion(ifc_surface)
    elif ifc_surface.is_a("IfcPlane"):
        return plane(ifc_surface)
    raise NotImplementedError(f"Face surface type {ifc_surface.is_a()} is not implemented")


def surface_of_linear_extrusion(ifc_entity: ifcopenshell.entity_instance) -> geo_su.SurfaceOfLinearExtrusion:
    """IfcSurfaceOfLinearExtrusion -> SurfaceOfLinearExtrusion.

    The IFC form carries a TWO-dimensional profile curve in the XY plane of Position
    plus an extrusion direction in the Position frame (the writer's inverse — see
    ``ada.cadit.ifc.write.geom.surfaces.create_surface_of_linear_extrusion``). The
    adapy form models a WORLD-space swept curve with ``position=None``, so the 2D
    circle/ellipse is lifted through the Position frame here."""
    import numpy as np

    from ada.geom.direction import Direction
    from ada.geom.placement import Axis2Placement3D

    from .curves import get_curve
    from .placement import axis3d

    swept = ifc_entity.SweptCurve
    curve_ent = swept.Curve if swept.is_a("IfcArbitraryOpenProfileDef") else swept
    depth = float(ifc_entity.Depth) if ifc_entity.Depth is not None else 1.0
    d = np.asarray(list(ifc_entity.ExtrudedDirection.DirectionRatios), dtype=float)
    if d.shape[0] == 2:
        d = np.append(d, 0.0)

    pos = axis3d(ifc_entity.Position) if ifc_entity.Position is not None else None
    if pos is None:
        return geo_su.SurfaceOfLinearExtrusion(
            swept_curve=get_curve(curve_ent),
            position=None,
            extrusion_direction=Direction(*(d / np.linalg.norm(d))),
            depth=depth,
        )

    z = np.asarray(list(pos.axis), dtype=float)
    x = np.asarray(list(pos.ref_direction), dtype=float)
    z = z / np.linalg.norm(z)
    x = x / np.linalg.norm(x)
    y = np.cross(z, x)
    loc = np.asarray(list(pos.location), dtype=float)
    d_world = d[0] * x + d[1] * y + d[2] * z
    d_world = d_world / np.linalg.norm(d_world)

    if curve_ent.is_a("IfcCircle") or curve_ent.is_a("IfcEllipse"):
        p2 = curve_ent.Position
        c2 = np.asarray(list(p2.Location.Coordinates), dtype=float) if p2 is not None else np.zeros(2)
        r2 = (
            np.asarray(list(p2.RefDirection.DirectionRatios), dtype=float)
            if p2 is not None and p2.RefDirection is not None
            else np.array([1.0, 0.0])
        )
        center = loc + c2[0] * x + c2[1] * y
        ref3 = r2[0] * x + r2[1] * y
        placement = Axis2Placement3D(
            location=Point(*center), axis=Direction(*z), ref_direction=Direction(*(ref3 / np.linalg.norm(ref3)))
        )
        if curve_ent.is_a("IfcCircle"):
            curve = geo_cu.Circle(position=placement, radius=float(curve_ent.Radius))
        else:
            curve = geo_cu.Ellipse(
                position=placement,
                semi_axis1=float(curve_ent.SemiAxis1),
                semi_axis2=float(curve_ent.SemiAxis2),
            )
    else:
        raise NotImplementedError(
            f"IfcSurfaceOfLinearExtrusion profile curve {curve_ent.is_a()} with a Position frame is not implemented"
        )

    return geo_su.SurfaceOfLinearExtrusion(
        swept_curve=curve, position=None, extrusion_direction=Direction(*d_world), depth=depth
    )


def advanced_face(ifc_entity: ifcopenshell.entity_instance) -> geo_su.AdvancedFace:
    return geo_su.AdvancedFace(
        bounds=[face_bound(x, basis_surface=ifc_entity.FaceSurface) for x in ifc_entity.Bounds],
        face_surface=face_surface_geom(ifc_entity.FaceSurface),
        same_sense=bool(ifc_entity.SameSense) if ifc_entity.SameSense is not None else True,
    )


def closed_shell(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ClosedShell:
    from ada.cadit.ifc.read.geom.geom_reader import import_geometry_from_ifc_geom

    faces = []
    for face in ifc_entity.CfsFaces:
        faces.append(import_geometry_from_ifc_geom(face))
    return geo_su.ClosedShell(faces)


def open_shell(ifc_entity: ifcopenshell.entity_instance) -> geo_su.OpenShell:
    from ada.cadit.ifc.read.geom.geom_reader import import_geometry_from_ifc_geom

    faces = []
    for face in ifc_entity.CfsFaces:
        faces.append(import_geometry_from_ifc_geom(face))
    return geo_su.OpenShell(faces)


def shell_based_surface_model(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ShellBasedSurfaceModel:
    sbsm_boundary = []
    for face in ifc_entity.SbsmBoundary:
        if face.is_a("IfcOpenShell"):
            sbsm_boundary.append(open_shell(face))
        elif face.is_a("IfcClosedShell"):
            sbsm_boundary.append(closed_shell(face))
        else:
            raise NotImplementedError(f"{face} is not yet implemented.")

    return geo_su.ShellBasedSurfaceModel(sbsm_boundary=sbsm_boundary)


def connected_face_set(ifc_entity: ifcopenshell.entity_instance) -> geo_su.ConnectedFaceSet:
    """IfcConnectedFaceSet — a set of IfcFace (CfsFaces). Same shape as IfcClosed/OpenShell, but the
    generic (not necessarily closed) form used inside an IfcFaceBasedSurfaceModel."""
    from ada.cadit.ifc.read.geom.geom_reader import import_geometry_from_ifc_geom

    return geo_su.ConnectedFaceSet([import_geometry_from_ifc_geom(f) for f in ifc_entity.CfsFaces])


def face_based_surface_model(ifc_entity: ifcopenshell.entity_instance) -> geo_su.FaceBasedSurfaceModel:
    """IfcFaceBasedSurfaceModel — a set of IfcConnectedFaceSet (FbsmFaces). The face-set sibling of
    IfcShellBasedSurfaceModel; the OCC and NGEOM builders already sew/tessellate its face sets."""
    return geo_su.FaceBasedSurfaceModel(fbsm_faces=[connected_face_set(cfs) for cfs in ifc_entity.FbsmFaces])
