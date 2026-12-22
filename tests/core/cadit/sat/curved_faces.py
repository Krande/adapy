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
