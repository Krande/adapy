"""The nearest point of a B-spline surface: as a search without short cuts finds it, with less work."""

from __future__ import annotations

import numpy as np
import pytest
from tests.core.geom.bspline_reference import (
    SURFACES,
    PlainSearch,
    cylinder,
    surface,
    wavy,
)

from ada.geom import bspline_surface
from ada.geom.bspline_surface import BSplineSurfacePoints, SplineMap


def _places(plain, n=40):
    """Parameters inside, and at the corners, borders and some inner lines."""
    rng = np.random.default_rng(3)
    span = plain.hi - plain.lo
    at = np.array([(a, b) for a in (0.0, 0.3, 0.5, 1.0) for b in (0.0, 0.4, 0.5, 1.0)])
    return plain.lo + np.concatenate([rng.random((n, 2)), at]) * span


@pytest.fixture(scope="module", params=SURFACES)
def both(request):
    s = SURFACES[request.param]()
    return s, BSplineSurfacePoints(s), PlainSearch(s)


def test_points_and_derivatives_are_those_of_the_basis_functions(both):
    _, fast, plain = both
    uv = _places(plain)
    reach = np.abs(plain.net[..., :3] / plain.net[..., 3:]).max()
    for got, want in zip(fast.derivatives(uv), plain.jet(uv)):
        assert np.abs(got - want).max() <= 1e-12 * max(np.abs(want).max(), reach)


def test_a_point_on_the_surface_is_found_where_it_is(both):
    _, fast, plain = both
    pts = plain.jet(_places(plain))[0]
    (uv, off), (want, _) = fast.nearest(pts), plain.nearest(pts)
    assert off.max() <= 1e-9 * plain.size
    assert np.abs(uv - want).max() <= 1e-9


@pytest.mark.parametrize("away", [1e-4, 1e-2, 0.1, 10.0])
def test_a_point_off_the_surface_is_as_far_as_the_plain_search_says(both, away):
    _, fast, plain = both
    on = plain.jet(_places(plain))[0]
    pts = on + away * plain.size * np.random.default_rng(4).normal(size=on.shape)
    (uv, off), (want, want_off) = fast.nearest(pts), plain.nearest(pts)
    assert np.abs(off - want_off).max() <= 1e-9 * plain.size
    # a step is only taken for 1e-13 less, which leaves the place open by the root of that
    assert np.abs(fast.points(uv) - fast.points(want)).max() <= 1e-6 * plain.size


@pytest.mark.parametrize("name", [n for n in SURFACES if n != "40 x 40 spans"])
def test_no_place_is_nearer_to_a_point_beside_the_surface(name):
    plain = PlainSearch(SURFACES[name]())
    rng = np.random.default_rng(5)
    on, du, dv = plain.jet(plain.lo + (0.05 + 0.9 * rng.random((15, 2))) * (plain.hi - plain.lo))
    normal = np.cross(du, dv)
    pts = on + 1e-3 * plain.size * normal / np.linalg.norm(normal, axis=1, keepdims=True)
    off = BSplineSurfacePoints(SURFACES[name]()).nearest(pts)[1]
    assert np.abs(off - [plain.least_distance(p) for p in pts]).max() <= 1e-9 * plain.size


def test_a_point_on_the_seam_gets_the_lower_parameter():
    fast = BSplineSurfacePoints(cylinder())
    uv, off = fast.nearest(np.array([(r, 0.0, z) for r in (1.0, 1.1, 0.9) for z in (0.0, 0.7, 2.0)]))
    assert np.allclose(uv[:, 0], 0.0, atol=1e-9)
    assert np.allclose(off, [0.0] * 3 + [0.1] * 6, atol=1e-12)


@pytest.mark.parametrize("name", ["flat", "closed, rational", "40 x 40 spans"])
def test_the_patches_give_the_sample_all_of_them_give(name, monkeypatch):
    fast = BSplineSurfacePoints(SURFACES[name]())
    rng = np.random.default_rng(6)
    pts = np.concatenate([rng.random((60, 3)) * size for size in (1.0, 3.0, 100.0)])
    # as near to every sample of the closed one along a ring
    pts = np.concatenate([pts, [(0.0, 0.0, z) for z in (0.0, 0.5, 2.0)]])
    all_tried = fast.nearest(pts)
    monkeypatch.setattr(bspline_surface, "_FEW_PAIRS", 0)
    for room in (bspline_surface._PAIRS_AT_ONCE, 100):
        monkeypatch.setattr(bspline_surface, "_PAIRS_AT_ONCE", room)
        for got, want in zip(fast.nearest(pts), all_tried):
            assert np.array_equal(got, want)


def test_few_samples_of_a_large_surface_are_tried(monkeypatch):
    fast = BSplineSurfacePoints(SURFACES["40 x 40 spans"]())
    pts = np.random.default_rng(7).random((2000, 3))
    fast.nearest(pts[:1])
    tried = []
    distances, first_nearest = bspline_surface._distances, bspline_surface._Samples._first_nearest

    def patches(boxes, which, p):
        tried.append(len(which))
        return distances(boxes, which, p)

    def samples(self, gap, *args):
        tried.append(len(gap))
        return first_nearest(self, gap, *args)

    monkeypatch.setattr(bspline_surface, "_distances", patches)
    monkeypatch.setattr(bspline_surface._Samples, "_first_nearest", samples)
    fast.nearest(pts)
    assert 0 < sum(tried) < 0.01 * len(pts) * 321**2


def test_only_points_that_still_move_are_evaluated(monkeypatch):
    """One point takes many steps, beside many that are where they end after one or two."""
    # flat but for a bump round (0.8, 0.5)
    poles = wavy(23, 23, 0.0)
    poles[..., 2] = 0.2 * np.exp(-((poles[..., 0] - 0.8) ** 2 + (poles[..., 1] - 0.5) ** 2) / 0.02)
    fast = BSplineSurfacePoints(surface(poles, 3, 3))
    rng = np.random.default_rng(8)
    far = np.stack([0.3 * rng.random(500), rng.random(500), -5.0 - rng.random(500)], axis=1)
    slow = np.array([(0.83, 0.52, 0.12)])
    fast.nearest(slow)  # the surface has its samples
    rows = []
    evaluate = BSplineSurfacePoints.derivatives

    def counted(self, uv):
        rows.append(len(uv))
        return evaluate(self, uv)

    monkeypatch.setattr(BSplineSurfacePoints, "derivatives", counted)
    fast.nearest(slow)
    rounds = len(rows)
    assert rounds >= 8
    rows.clear()
    fast.nearest(np.concatenate([far, slow]))
    assert sum(rows) <= 4 * len(far) + rounds


def test_a_point_that_is_not_a_number_has_no_distance(monkeypatch):
    fast = BSplineSurfacePoints(SURFACES["curved"]())
    pts = np.array([(0.5, 0.5, 0.0), (np.nan, 0.0, 0.0), (0.2, 0.1, 1.0)])
    for few in (bspline_surface._FEW_PAIRS, 0):
        monkeypatch.setattr(bspline_surface, "_FEW_PAIRS", few)
        assert np.isnan(fast.nearest(pts)[1]).tolist() == [False, True, False]
    assert [len(x) for x in fast.nearest(np.empty((0, 3)))] == [0, 0]


def test_what_a_map_says_is_what_the_plain_search_says(both):
    s, _, plain = both
    fast, slow = SplineMap(s), SplineMap(s)
    slow.surface.nearest = plain.nearest
    span = plain.hi - plain.lo
    corners = plain.lo + np.array([(0.2, 0.2), (0.7, 0.25), (0.6, 0.8), (0.25, 0.7)]) * span
    at = np.linspace(0, 1, 9)[:, None]
    loop = np.concatenate([a + at * (b - a) for a, b in zip(corners, np.roll(corners, -1, axis=0))])
    on = plain.jet(loop)[0]
    segments = np.stack([on[:-1], on[1:]], axis=1)
    pts = plain.jet(_places(plain))[0]

    assert np.abs(fast.flat(segments) - slow.flat(segments)).max() <= 1e-9
    assert np.abs(fast.off(segments) - slow.off(segments)).max() <= 1e-9 * plain.size
    assert fast.area(segments) == pytest.approx(slow.area(segments), abs=1e-9)
    inside = fast.encloses_each(segments, pts)
    assert inside.tolist() == slow.encloses_each(segments, pts).tolist() and 0 < inside.sum() < len(pts)

    def line(t):
        return plain.jet(corners[0] + np.asarray(t)[:, None] * (corners[2] - corners[0]))[0]

    a, b = fast.pcurve(line, 0.0, 2.0), slow.pcurve(line, 0.0, 2.0)
    assert (a.degree, a.knots, a.knot_multiplicities) == (b.degree, b.knots, b.knot_multiplicities)
    assert np.abs(np.subtract(a.control_points_2d, b.control_points_2d)).max() <= 1e-9


def test_a_map_of_changed_data_does_not_answer_for_the_old():
    s = SURFACES["curved"]()
    at = np.array([(0.5, 0.5, 1.0)])
    before = SplineMap(s).off(at)[0]
    s.control_points_list = (np.array(s.control_points_list) + [0.0, 0.0, 0.5]).tolist()
    assert SplineMap(s).off(at)[0] == pytest.approx(before - 0.5, abs=0.02)
