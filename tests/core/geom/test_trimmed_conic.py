"""``TrimmedCurve`` on circles and ellipses: its axes are worked out once, and again when they change."""

from __future__ import annotations

import copy
import pickle

import numpy as np
import pytest

from ada.geom import curves as geo_cu
from ada.geom.placement import Axis2Placement3D
from ada.geom.trimmed_curve import TrimmedCurve

ALONG = [0.0, 1 / 3, 1.0]
HALF, ROOT = 0.5, 0.75**0.5  # the sine and cosine of 30 degrees


def _position():
    """In the plane x = 1: the axis is x, and the first direction y once its part along x is taken away."""
    return Axis2Placement3D((1.0, 2.0, 3.0), (2.0, 0.0, 0.0), (5.0, 3.0, 0.0))


def _quarter(curve):
    return TrimmedCurve(curve, np.zeros(3), np.zeros(3), 0.0, np.pi / 2)


def _circle():
    return _quarter(geo_cu.Circle(_position(), 2.0))


def _ellipse():
    return _quarter(geo_cu.Ellipse(_position(), 4.0, 2.0))


# at 0, 30 and 90 degrees: (1, 2 + a cos t, 3 + b sin t)
CIRCLE = [(1, 4, 3), (1, 2 + 2 * ROOT, 3 + 2 * HALF), (1, 2, 5)]
ELLIPSE = [(1, 6, 3), (1, 2 + 4 * ROOT, 3 + 2 * HALF), (1, 2, 5)]
BOTH = pytest.mark.parametrize("make, points", [(_circle, CIRCLE), (_ellipse, ELLIPSE)], ids=["circle", "ellipse"])


@BOTH
def test_the_points_are_those_worked_out_by_hand(make, points):
    curve = make()
    for _ in range(2):  # with the axes just made, and with those kept
        assert np.allclose(curve.points(ALONG), points, rtol=0, atol=1e-14)
        along, off = curve.locate(np.array(points, dtype=float) + [0.5, 0.0, 0.0])
        assert np.allclose(along, ALONG, atol=1e-14) and np.allclose(off, 0.5, atol=1e-14)


@BOTH
def test_the_axes_are_worked_out_once(make, points, monkeypatch):
    calls = []
    cross = np.cross
    monkeypatch.setattr(np, "cross", lambda *args, **kwargs: calls.append(1) or cross(*args, **kwargs))
    curve = make()
    for _ in range(50):
        curve.points(ALONG)
        curve.locate(np.array(points, dtype=float))
    assert len(calls) == 1


def _turned(p):
    p.ref_direction = np.array([0.0, 0.0, 1.0])


def _tipped(p):
    p.axis = np.array([-1.0, 0.0, 0.0])


def _moved(p):
    p.location = np.array([0.0, 0.0, 0.0])


@pytest.mark.parametrize("change", [_turned, _tipped, _moved])
@pytest.mark.parametrize("make", [_circle, _ellipse])
def test_a_changed_curve_does_not_answer_for_the_old(make, change):
    curve, fresh = make(), make()
    before = curve.points(ALONG)
    for c in (curve, fresh):
        change(c.curve.position)
    after = curve.points(ALONG)
    assert np.array_equal(after, fresh.points(ALONG)) and not np.allclose(after, before)


def test_a_direction_changed_in_place_and_another_curve_are_seen():
    curve = _circle()
    curve.curve.position.ref_direction = direction = np.array([0.0, 1.0, 0.0])
    assert np.allclose(curve.points([0.0]), [(1, 4, 3)])
    direction[:] = 0.0, 0.0, 1.0
    assert np.allclose(curve.points([0.0]), [(1, 2, 5)])
    curve.curve = geo_cu.Circle(Axis2Placement3D((0, 0, 0), (0, 0, 1), (1, 0, 0)), 3.0)
    assert np.allclose(curve.points([0.0]), [(3, 0, 0)])
    curve.curve.radius = 7.0
    assert np.allclose(curve.points([0.0]), [(7, 0, 0)])


def test_the_kept_axes_are_no_part_of_the_curve():
    position = _position()
    ends = (1.0, 4.0, 3.0), (1.0, 2.0, 5.0)  # tuples: arrays have no single answer to ==
    used, unused = (TrimmedCurve(geo_cu.Circle(position, 2.0), *ends, 0.0, 1.0) for _ in range(2))
    points = used.points(ALONG)
    assert used == unused and repr(used) == repr(unused)
    assert TrimmedCurve.__hash__ is None
    for other in (copy.copy(used), copy.deepcopy(used), pickle.loads(pickle.dumps(used))):
        assert np.array_equal(other.points(ALONG), points)
