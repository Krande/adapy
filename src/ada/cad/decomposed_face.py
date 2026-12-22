"""``adacpp.cad.decompose_face`` data as an ``ada.geom`` AdvancedFace.

The records are documented in adacpp's ``src/cad/face_decompose.h``. Only what maps exactly is
mapped: a surface or curve the kernel had to approximate, or one ``ada.geom`` has no form for,
raises :class:`~ada.cad.curved_imprint.UnmappedFace` naming it.
"""

from __future__ import annotations

from ada.cad.curved_imprint import UnmappedFace
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point


def advanced_face_from_decomposed(df) -> geo_su.AdvancedFace:
    surface = _surface(df.surface)
    on_spline = isinstance(surface, geo_su.BSplineSurfaceWithKnots)
    bounds = [
        geo_su.FaceBound(
            bound=geo_cu.EdgeLoop(edge_list=[_oriented_edge(e, on_spline) for e in wire]), orientation=True
        )
        for wire in df.wires
    ]
    if not bounds:
        raise UnmappedFace("a face with no boundary")
    return geo_su.AdvancedFace(bounds=bounds, face_surface=surface, same_sense=df.same_sense)


def _frame(d) -> Axis2Placement3D:
    return Axis2Placement3D(Point(*d.location), Direction(*d.axis), Direction(*d.x_direction))


def _surface(s):
    if s.type in ("plane", "cylinder") and not s.direct:
        raise UnmappedFace(f"a {s.type} in a left-handed frame")
    if s.type == "plane":
        return geo_su.Plane(position=_frame(s))
    if s.type == "cylinder":
        return geo_su.CylindricalSurface(position=_frame(s), radius=s.radius)
    if s.type != "bspline" or s.converted or s.u_periodic or s.v_periodic:
        form = " (converted)" if s.converted else " (periodic)" if s.u_periodic or s.v_periodic else ""
        raise UnmappedFace(f"a {s.type} surface{form}")
    data = dict(
        u_degree=s.u_degree,
        v_degree=s.v_degree,
        control_points_list=[[Point(*p) for p in row] for row in s.poles],
        surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=s.u_closed,
        v_closed=s.v_closed,
        self_intersect=False,
        u_multiplicities=list(s.u_multiplicities),
        v_multiplicities=list(s.v_multiplicities),
        u_knots=list(s.u_knots),
        v_knots=list(s.v_knots),
        knot_spec=geo_cu.KnotType.UNSPECIFIED,
    )
    if s.weights:
        return geo_su.RationalBSplineSurfaceWithKnots(weights_data=[list(row) for row in s.weights], **data)
    return geo_su.BSplineSurfaceWithKnots(**data)


def _curve(c):
    if c.type == "line":
        return geo_cu.Line(Point(*c.location), Direction(*c.direction))
    if c.type == "circle":
        return geo_cu.Circle(position=_frame(c), radius=c.radius)
    if c.type == "ellipse":
        return geo_cu.Ellipse(position=_frame(c), semi_axis1=c.major_radius, semi_axis2=c.minor_radius)
    if c.type != "bspline" or c.approximated or c.periodic:
        form = " (approximated)" if c.approximated else " (periodic)" if c.periodic else ""
        raise UnmappedFace(f"an edge on a {c.type} curve{form}")
    data = dict(
        degree=c.degree,
        control_points_list=[Point(*p) for p in c.poles],
        curve_form=geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=c.closed,
        self_intersect=False,
        knot_multiplicities=list(c.multiplicities),
        knots=list(c.knots),
        knot_spec=geo_cu.KnotType.UNSPECIFIED,
    )
    if c.weights:
        return geo_cu.RationalBSplineCurveWithKnots(weights_data=list(c.weights), **data)
    return geo_cu.BSplineCurveWithKnots(**data)


def _oriented_edge(e, on_spline: bool) -> geo_cu.OrientedEdge:
    if e.degenerated:
        raise UnmappedFace("an edge collapsed to a point")
    if e.seam:
        raise UnmappedFace("a seam edge")
    start, end = Point(*e.start), Point(*e.end)
    return geo_cu.OrientedEdge(
        start=start,
        end=end,
        edge_element=geo_cu.EdgeCurve(start=start, end=end, edge_geometry=_curve(e.curve), same_sense=True),
        orientation=e.same_sense,
        pcurve=_pcurve(e) if on_spline else None,
        t_start=e.t_start,
        t_end=e.t_end,
    )


def _pcurve(e) -> geo_cu.Pcurve2dBSpline:
    """The pcurve over its edge's own range, as ACIS reads it: ``pcurve(t)`` is the curve's point at
    ``t`` for a forward one and at ``-t`` for a reversed one, so a reversed one spans the negated range."""
    if not e.has_pcurve:
        raise UnmappedFace("an edge with no pcurve on a B-spline surface")
    p = e.pcurve
    if p.periodic:
        raise UnmappedFace("a periodic pcurve")
    lo, hi = sorted((e.t_start, e.t_end))
    if not e.pcurve_same_sense:
        lo, hi = -hi, -lo
    k0, k1 = p.knots[0], p.knots[-1]
    knots = list(p.knots)
    if abs(k0 - lo) > 1e-9 or abs(k1 - hi) > 1e-9:
        knots = [lo + (k - k0) * (hi - lo) / (k1 - k0) for k in knots]
    return geo_cu.Pcurve2dBSpline(
        degree=p.degree,
        control_points_2d=[tuple(uv) for uv in p.poles],
        knots=knots,
        knot_multiplicities=list(p.multiplicities),
        weights=list(p.weights) or None,
        closed=p.closed,
        same_sense=e.pcurve_same_sense,
    )
