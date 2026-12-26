"""Small made-up plate faces for the curved-face imprint: a plane, a B-spline and a cylinder patch."""

from __future__ import annotations

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

CORNERS = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
UV = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
CYL_RADIUS = 2.0
SAG = 0.2  # middle control row of the spline face, so the face is curved across x


def _pcurve(uv0, uv1):
    return geo_cu.Pcurve2dBSpline(
        degree=1, control_points_2d=[list(uv0), list(uv1)], knots=[0.0, 1.0], knot_multiplicities=[2, 2]
    )


def _line_edge(p1, p2, pcurve=None):
    d = np.asarray(p2, dtype=float) - np.asarray(p1, dtype=float)
    length = float(np.linalg.norm(d))
    line = geo_cu.Line(Point(*p1), tuple(d / length))
    ec = geo_cu.EdgeCurve(start=Point(*p1), end=Point(*p2), edge_geometry=line, same_sense=True)
    return geo_cu.OrientedEdge(
        start=Point(*p1), end=Point(*p2), edge_element=ec, orientation=True, pcurve=pcurve, t_start=0.0, t_end=length
    )


def _face(offset, surface, with_pcurves):
    pts = [tuple(c + o for c, o in zip(p, offset)) for p in CORNERS]
    edges = [
        _line_edge(pts[i], pts[(i + 1) % 4], _pcurve(UV[i], UV[(i + 1) % 4]) if with_pcurves else None)
        for i in range(4)
    ]
    return geo_su.AdvancedFace(
        bounds=[geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges), orientation=True)],
        face_surface=surface,
        same_sense=True,
    )


def plane_face(offset=(0.0, 0.0, 0.0)):
    plane = geo_su.Plane(
        position=Axis2Placement3D(location=Point(*offset), axis=(0.0, 0.0, 1.0), ref_direction=(1.0, 0.0, 0.0))
    )
    return _face(offset, plane, with_pcurves=False)


def spline_face(offset=(0.0, 0.0, 0.0)):
    """Quadratic across x (z rises to SAG / 2 at x = 0.5), straight along y."""
    ox, oy, oz = offset
    pts = [[Point(ox + 0.5 * iu, oy + iv / 3.0, oz + (SAG if iu == 1 else 0.0)) for iv in range(4)] for iu in range(3)]
    surface = geo_su.BSplineSurfaceWithKnots(
        u_degree=2,
        v_degree=3,
        control_points_list=pts,
        surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=[3, 3],
        v_multiplicities=[4, 4],
        u_knots=[0.0, 1.0],
        v_knots=[0.0, 1.0],
        knot_spec=geo_cu.KnotType.UNSPECIFIED,
    )
    return _face(offset, surface, with_pcurves=True)


def arched_edge(x0, x1, y):
    """The curve of the spline face's surface along x at ``y``, from ``x0`` to ``x1`` either way."""
    poles = [Point(0.0, y, 0.0), Point(0.5, y, SAG), Point(1.0, y, 0.0)]
    form = geo_cu.BSplineCurveFormEnum.UNSPECIFIED
    curve = geo_cu.BSplineCurveWithKnots(2, poles, form, False, False, [3, 3], [0.0, 1.0], geo_cu.KnotType.UNSPECIFIED)
    a, b = (Point(x, y, 2 * SAG * x * (1 - x)) for x in (x0, x1))
    ec = geo_cu.EdgeCurve(*((a, b) if x0 < x1 else (b, a)), curve, True)
    return geo_cu.OrientedEdge(a, b, ec, x0 < x1, t_start=x0, t_end=x1)


def arched_face(u_closed=False):
    """The spline face with its own border: its curves at y = 0 and 1, not the chords below them."""
    face = spline_face()
    if u_closed:
        face.face_surface.u_closed = True
    ends = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    edges = [
        arched_edge(0.0, 1.0, 0.0),
        _line_edge(CORNERS[1], CORNERS[2]),
        arched_edge(1.0, 0.0, 1.0),
        _line_edge(CORNERS[3], CORNERS[0]),
    ]
    for i, edge in enumerate(edges):
        backwards = edge.t_start > edge.t_end
        edge.pcurve = _pcurve(*((ends[(i + 1) % 4], ends[i]) if backwards else (ends[i], ends[(i + 1) % 4])))
        edge.pcurve.same_sense = not backwards
    return geo_su.AdvancedFace([geo_su.FaceBound(geo_cu.EdgeLoop(edges), True)], face.face_surface, True)


def arched_upright(x0, x1, y=0.5):
    """A flat face that stands on the spline face along x, its lower edge curved as the surface is."""
    a, b, c, d = (
        (x, y, z) for x, z in ((x0, 2 * SAG * x0 * (1 - x0)), (x1, 2 * SAG * x1 * (1 - x1)), (x1, 1), (x0, 1))
    )
    edges = [arched_edge(x0, x1, y), _line_edge(b, c), _line_edge(c, d), _line_edge(d, a)]
    plane = geo_su.Plane(Axis2Placement3D(Point(0.0, y, 0.0), (0.0, -1.0, 0.0), (1.0, 0.0, 0.0)))
    return geo_su.AdvancedFace([geo_su.FaceBound(geo_cu.EdgeLoop(edges), True)], plane, True)


def axis_across(offset, z):
    """A straight axis along y at x = 0.5, overhanging the face at both ends."""
    ox, oy, oz = offset
    return [(ox + 0.5, oy - 0.25, oz + z), (ox + 0.5, oy + 1.25, oz + z)]


def cylinder_face(offset=(0.0, 0.0, 0.0)):
    """A 60 degree patch of a cylinder about z, radius 2 and height 1, its crown at the offset."""
    ox, oy, oz = offset
    r, lo, hi = CYL_RADIUS, np.pi / 3, 2 * np.pi / 3
    centre = (ox, oy - r, oz)

    def at(angle, z):
        return Point(centre[0] + r * np.cos(angle), centre[1] + r * np.sin(angle), oz + z)

    def arc(t0, t1, z):
        position = Axis2Placement3D(Point(centre[0], centre[1], oz + z), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0))
        # the EdgeCurve runs with its curve, whichever way the loop runs the edge
        ec = geo_cu.EdgeCurve(at(min(t0, t1), z), at(max(t0, t1), z), geo_cu.Circle(position, r), True)
        return geo_cu.OrientedEdge(at(t0, z), at(t1, z), ec, t0 < t1, t_start=t0, t_end=t1)

    edges = [
        arc(lo, hi, 0.0),
        _line_edge(at(hi, 0.0), at(hi, 1.0)),
        arc(hi, lo, 1.0),
        _line_edge(at(lo, 1.0), at(lo, 0.0)),
    ]
    # up the axis seen from outside, the arc towards growing angle runs counter-clockwise
    surface = geo_su.CylindricalSurface(Axis2Placement3D(Point(*centre), (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)), r)
    return geo_su.AdvancedFace(
        bounds=[geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges), orientation=True)],
        face_surface=surface,
        same_sense=True,
    )
