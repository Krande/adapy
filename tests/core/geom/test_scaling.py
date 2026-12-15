"""Kernel-free uniform scaling of ada.geom trees (used by Shape.units)."""

import numpy as np
import pytest

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.geom import Geometry
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.geom.scaling import scale_geometry, scale_item, unclassified_float_fields


def test_every_float_field_has_a_scaling_decision():
    assert unclassified_float_fields() == []


def test_box_lengths_and_origin_scale_directions_do_not():
    box = so.Box(Axis2Placement3D((1, 2, 3), (0, 0, 1), (1, 0, 0)), 1.0, 2.0, 3.0)
    out = scale_item(box, 1000.0)
    assert (out.x_length, out.y_length, out.z_length) == (1000.0, 2000.0, 3000.0)
    assert np.allclose(out.position.location, (1000, 2000, 3000))
    assert np.allclose(out.position.axis, (0, 0, 1))
    # the source is untouched
    assert box.x_length == 1.0 and np.allclose(box.position.location, (1, 2, 3))


def test_trim_parameters_follow_their_curve():
    line = cu.TrimmedCurve(cu.Line((0, 0, 0), (1, 0, 0)), 0.0, 2.0)
    circle = cu.TrimmedCurve(cu.Circle(Axis2Placement3D(), 2.0), 0.0, np.pi)
    out_line = scale_item(line, 0.001)
    out_circle = scale_item(circle, 0.001)
    assert out_line.trim2 == pytest.approx(0.002)
    assert out_circle.trim2 == pytest.approx(np.pi)  # angle
    assert out_circle.basis_curve.radius == pytest.approx(0.002)


def test_shared_edge_curve_stays_shared():
    ec = cu.EdgeCurve(Point(0, 0, 0), Point(1, 0, 0), cu.Line((0, 0, 0), (1, 0, 0)), True)
    loop1 = cu.EdgeLoop([cu.OrientedEdge(ec.start, ec.end, ec, True)])
    loop2 = cu.EdgeLoop([cu.OrientedEdge(ec.end, ec.start, ec, False)])
    out = scale_item([loop1, loop2], 2.0)
    assert out[0].edge_list[0].edge_element is out[1].edge_list[0].edge_element
    assert np.allclose(out[0].edge_list[0].edge_element.end, (2, 0, 0))


def test_plane_pcurve_uv_scales_cylinder_u_does_not():
    ec = cu.EdgeCurve(Point(0, 0, 0), Point(1, 0, 0), cu.Line((0, 0, 0), (1, 0, 0)), True)
    pc = cu.Pcurve2dBSpline(1, [(0.0, 0.0), (1.0, 2.0)], [0.0, 1.0], [2, 2])

    def face(surface):
        oe = cu.OrientedEdge(ec.start, ec.end, ec, True, pcurve=pc, t_start=0.0, t_end=1.0)
        return su.AdvancedFace([su.FaceBound(cu.EdgeLoop([oe]), True)], surface)

    plane = scale_item(face(su.Plane(Axis2Placement3D())), 10.0)
    cyl = scale_item(face(su.CylindricalSurface(Axis2Placement3D(), 1.0)), 10.0)
    p_oe = plane.bounds[0].bound.edge_list[0]
    c_oe = cyl.bounds[0].bound.edge_list[0]
    assert [tuple(p) for p in p_oe.pcurve.control_points_2d] == [(0.0, 0.0), (10.0, 20.0)]
    assert [tuple(p) for p in c_oe.pcurve.control_points_2d] == [(0.0, 0.0), (1.0, 20.0)]
    assert p_oe.t_end == pytest.approx(10.0)  # a line's parameter is a length


def test_geometry_transforms_and_booleans_scale():
    from ada.geom.booleans import BooleanOperation, BoolOpEnum

    m = np.eye(4)
    m[:3, 3] = (5, 0, 0)
    cutter = Geometry("c", so.Sphere(Point(0, 0, 0), 1.0))
    g = Geometry(
        "g",
        so.Sphere(Point(1, 0, 0), 2.0),
        bool_operations=[BooleanOperation(cutter, BoolOpEnum.DIFFERENCE)],
        transforms=[m],
    )
    out = scale_geometry(g, 2.0)
    assert out.geometry.radius == 4.0 and np.allclose(out.geometry.center, (2, 0, 0))
    assert out.bool_operations[0].second_operand.geometry.radius == 2.0
    # S @ M @ S^-1: the instance offset is in length units as well
    assert np.allclose(out.transforms[0][:3, 3], (10, 0, 0))
    assert np.allclose(g.transforms[0][:3, 3], (5, 0, 0))
