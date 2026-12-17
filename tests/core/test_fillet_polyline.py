import math

import numpy as np
import pytest

import ada
from ada.core.fillet_util import fillet_polyline


def _pts(*coords):
    return [ada.Point(*c) for c in coords]


def test_discretization_below_two_raises():
    pts = _pts((0, 0, 0), (1, 0, 0), (1, 1, 0))
    for bad in (0, 1, -3):
        with pytest.raises(ValueError, match="at least 2"):
            fillet_polyline(pts, {1: 0.2}, bad)


def test_open_polyline_corner_arc():
    pts = _pts((0, 0, 0), (1, 0, 0), (1, 1, 0))
    r = 0.25
    out = fillet_polyline(pts, {1: r}, 5)
    assert len(out) == 2 + 5
    assert np.allclose(out[0], (0, 0, 0)) and np.allclose(out[-1], (1, 1, 0))
    # tangent points sit r from the corner for a 90 degree turn
    assert np.allclose(out[1], (1 - r, 0, 0))
    assert np.allclose(out[-2], (1, r, 0))
    # all arc points are at distance r from the arc centre
    centre = np.array([1 - r, r, 0])
    for p in out[1:-1]:
        assert math.isclose(np.linalg.norm(np.array(p) - centre), r, abs_tol=1e-9)


def test_discretization_two_gives_tangent_points_only():
    pts = _pts((0, 0, 0), (1, 0, 0), (1, 1, 0))
    out = fillet_polyline(pts, {1: 0.25}, 2)
    assert len(out) == 4
    assert np.allclose(out[1], (0.75, 0, 0))
    assert np.allclose(out[2], (1, 0.25, 0))


def test_open_endpoints_are_not_filleted():
    pts = _pts((0, 0, 0), (1, 0, 0), (1, 1, 0))
    out = fillet_polyline(pts, {0: 0.2, 2: 0.2}, 4)
    assert len(out) == 3
    for a, b in zip(out, pts):
        assert np.allclose(a, b)


def test_closed_polyline_filleted_and_reclosed():
    pts = _pts((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 0))
    out = fillet_polyline(pts, {0: 0.1, 1: 0.2, 2: 0.2, 3: 0.1}, 3)
    assert len(out) == 4 * 3 + 1
    assert np.allclose(out[0], out[-1])
    # first corner (index 0) is filleted too in a closed loop: the original corner is gone
    assert not any(np.allclose(p, (0, 0, 0)) for p in out)


def test_straight_corner_is_kept():
    pts = _pts((0, 0, 0), (1, 0, 0), (2, 0, 0))
    out = fillet_polyline(pts, {1: 0.3}, 4)
    assert len(out) == 3
    assert np.allclose(out[1], (1, 0, 0))


def test_radii_only_applied_to_listed_indices():
    pts = _pts((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0))
    out = fillet_polyline(pts, {1: 0.2}, 4)
    assert len(out) == 4 - 1 + 4
    assert np.allclose(out[-1], (0, 1, 0))
