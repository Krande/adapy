import math

import pytest

from ada.geom.direction import Direction


def test_2d_length():
    assert Direction(3, 4).get_length() == pytest.approx(5.0)
    assert Direction(1, 0).get_length() == pytest.approx(1.0)


def test_3d_length_unchanged():
    assert Direction(1, 2, 2).get_length() == pytest.approx(3.0)


def test_2d_angle():
    assert Direction(1, 0).get_angle(Direction(0, 1)) == pytest.approx(math.pi / 2)
    assert Direction(1, 0).get_angle(Direction(1, 1), as_degrees=True) == pytest.approx(45.0)


def test_2d_angle_zero_vector_raises():
    with pytest.raises(ValueError):
        Direction(0, 0).get_angle(Direction(1, 0))


def test_2d_is_parallel():
    assert Direction(1, 0).is_parallel(Direction(-2, 0))
    assert Direction(1, 1).is_parallel(Direction(3, 3))
    assert not Direction(1, 0).is_parallel(Direction(0, 1))


def test_mixed_2d_3d_treated_as_z_zero():
    assert Direction(1, 0).get_angle(Direction(0, 1, 0)) == pytest.approx(math.pi / 2)
    assert Direction(1, 0).is_parallel(Direction(2, 0, 0))
    assert not Direction(1, 0).is_parallel(Direction(0, 0, 1))


def test_3d_angle_and_parallel_unchanged():
    assert Direction(1, 0, 0).get_angle(Direction(0, 0, 1)) == pytest.approx(math.pi / 2)
    assert Direction(0, 0, 1).is_parallel(Direction(0, 0, -5))
