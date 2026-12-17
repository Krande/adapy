import numpy as np
import pytest

from ada.api.transforms import EquationOfPlane


@pytest.mark.parametrize(
    "normal",
    [(1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, 0, 1), (0, 0, -1), (1, 1, 1), (0, 0, 2), [3, 0, 0], np.array([0, -2, 0])],
)
def test_lcsys_is_orthonormal_right_handed(normal):
    plane = EquationOfPlane((0, 0, 0), normal)
    x, y, z = (np.asarray(v, dtype=float) for v in plane.get_lcsys())
    for v in (x, y, z):
        assert np.isclose(np.linalg.norm(v), 1.0)
    assert np.isclose(x.dot(y), 0.0) and np.isclose(y.dot(z), 0.0) and np.isclose(x.dot(z), 0.0)
    assert np.allclose(np.cross(x, y), z)
    assert np.allclose(z, np.asarray(normal, dtype=float) / np.linalg.norm(normal))


def test_lcsys_x_axis_normal_does_not_raise():
    x, y, z = EquationOfPlane((0, 0, 0), (1, 0, 0)).get_lcsys()
    assert np.allclose(z, (1, 0, 0))


def test_tuple_normal_supported():
    plane = EquationOfPlane((0, 0, 1), (0, 0, 1))
    assert plane.is_point_in_plane((5, 5, 1))
    assert not plane.is_point_in_plane((5, 5, 2))
    assert np.isclose(plane.calc_distance_to_point((0, 0, 3)), 2.0)


def test_project_point_non_unit_normal():
    plane = EquationOfPlane((0, 0, 0), (0, 0, 2))
    assert np.allclose(plane.project_point_onto_plane((0, 0, 1)), (0, 0, 0))
    assert np.allclose(plane.project_point_onto_plane((3, 4, -5)), (3, 4, 0))


def test_project_point_offset_plane_and_oblique_normal():
    plane = EquationOfPlane((1, 1, 1), (5, 0, 0))
    assert np.allclose(plane.project_point_onto_plane((4, 2, 3)), (1, 2, 3))

    n = np.array([1.0, 1.0, 0.0])
    plane = EquationOfPlane((0, 0, 0), tuple(n * 3))
    proj = np.asarray(plane.project_point_onto_plane((2, 0, 7)))
    assert np.allclose(proj, (1, -1, 7))
    assert plane.is_point_in_plane(proj)


def test_project_point_unit_normal_unchanged():
    plane = EquationOfPlane((0, 0, 2), (0, 0, 1))
    assert np.allclose(plane.project_point_onto_plane((1, 2, 5)), (1, 2, 2))


def test_direction_and_point_inputs_keep_their_type():
    from ada.geom.direction import Direction
    from ada.geom.points import Point

    origin, normal, yvec = Point(1, 2, 3), Direction(0, 0, 1), Direction(0, 1, 0)
    eop = EquationOfPlane(origin, normal, yvec)
    assert type(eop.normal) is Direction and eop.normal is normal
    assert type(eop.yvec) is Direction
    assert type(eop.point_in_plane) is Point
    assert eop.d == pytest.approx(-3.0)


def test_tuple_and_list_inputs_become_float_arrays():
    eop = EquationOfPlane((1, 2, 3), [0, 0, 2], (0, 1, 0))
    for value in (eop.point_in_plane, eop.normal, eop.yvec):
        assert type(value) is np.ndarray and value.dtype == float
    assert eop.d == pytest.approx(-6.0)
    assert eop.calc_distance_to_point((0, 0, 5)) == pytest.approx(2.0)
