"""``TrimmedCurve.locate`` on B-splines: the nearest place, found with a few evaluations of the curve."""

from __future__ import annotations

import numpy as np
import pytest

from ada.geom import curves as geo_cu
from ada.geom import trimmed_curve
from ada.geom.trimmed_curve import TrimmedCurve


def _spline(degree, poles, knots, multiplicities, weights=None):
    args = (
        degree,
        [tuple(float(c) for c in p) for p in poles],
        geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
        bool(np.allclose(poles[0], poles[-1])),
        False,
        multiplicities,
        knots,
        geo_cu.KnotType.UNSPECIFIED,
    )
    if weights is None:
        return geo_cu.BSplineCurveWithKnots(*args)
    return geo_cu.RationalBSplineCurveWithKnots(*args, weights)


WAVE = [(0, 0, 0), (1, 0.6, 0.1), (2, -0.4, 0.3), (3, 0.5, 0.2), (4, 0.1, -0.2), (5, 0, 0)]
KINKED = [(0, 0, 0), (1, 0.5, 0), (2, 1.5, 0), (3, 0.5, 0), (4, 0, 0)]
LOOP = [(1, 0, 0), (1.2, 1, 0), (-0.9, 1.1, 0.1), (-1.1, -0.8, 0), (0.9, -1.2, 0), (1, 0, 0)]
QUARTER = [(2, 0, 0), (2, 2, 0), (0, 2, 0)]


def _wave():
    return _spline(3, WAVE, [0.0, 0.3, 1.0, 2.0], [4, 1, 1, 4])


def _moved():
    return _spline(3, np.array(WAVE) + [4000.0, -300.0, 20.0], [0.0, 0.3, 1.0, 2.0], [4, 1, 1, 4])


def _kinked():
    return _spline(2, KINKED, [0.0, 0.47, 1.0], [3, 2, 3])


CURVES = {
    "cubic": (_wave, 0.0, 2.0),
    "reversed": (_wave, 2.0, 0.0),
    "part": (_wave, 0.21, 1.37),
    "far from the origin": (_moved, 0.0, 2.0),
    "kink": (_kinked, 0.0, 1.0),
    "kink, reversed": (_kinked, 1.0, 0.0),
    "ends at the kink": (_kinked, 0.0, 0.47),
    "polyline": (lambda: _spline(1, KINKED, [0.0, 0.2, 0.5, 0.6, 1.0], [2, 1, 1, 1, 2]), 0.0, 1.0),
    "closed": (lambda: _spline(3, LOOP, [0.0, 1.0, 2.0, 3.0], [4, 1, 1, 4]), 0.0, 3.0),
    "rational": (lambda: _spline(2, QUARTER, [0.0, 1.0], [3, 3], [1.0, 0.5**0.5, 1.0]), 0.0, 1.0),
}


def _on(name) -> TrimmedCurve:
    make, t0, t1 = CURVES[name]
    curve = make()
    return TrimmedCurve.of(curve, *curve.points_at([t0, t1]), t0, t1)


def _points_about(edge: TrimmedCurve) -> np.ndarray:
    """On the curve, off it, past both ends and round its sharpest turn."""
    rng = np.random.default_rng(4)
    on = edge.points(np.array([0.0, 0.013, 0.25, 0.4, 0.47, 0.5, 0.77, 0.999, 1.0]))
    near = edge.points(rng.uniform(0.02, 0.98, 12))
    before, after = edge.points([0.0, 1e-3]), edge.points([1.0 - 1e-3, 1.0])
    past = [before[0] - 50 * (before[1] - before[0]), after[1] + 50 * (after[1] - after[0])]
    sharp = edge.points([0.47]) + rng.normal(size=(6, 3)) * 0.02
    offs = [near + rng.normal(size=near.shape) * by for by in (1e-6, 1e-3, 0.05)]
    return np.concatenate([on, *offs, past, sharp])


def _by_brute_force(edge: TrimmedCurve, p: np.ndarray) -> tuple[float, float]:
    """The nearest of many points on the curve, then of as many about the one found, and so on."""
    lo, hi = 0.0, 1.0
    for _ in range(6):
        at = np.linspace(lo, hi, 4001)
        gap = np.linalg.norm(edge.points(at) - p, axis=1)
        n = int(np.argmin(gap))
        lo, hi = at[max(n - 2, 0)], at[min(n + 2, 4000)]
    return at[n], gap[n]


@pytest.mark.parametrize("name", CURVES)
def test_the_nearest_place_is_that_of_a_dense_search(name):
    edge = _on(name)
    pts = _points_about(edge)
    length = np.linalg.norm(np.diff(edge.points(np.linspace(0, 1, 2001)), axis=0), axis=1).sum()
    along, gap = edge.locate(pts)
    want_along, want_gap = np.transpose([_by_brute_force(edge, p) for p in pts])
    assert np.abs(gap - want_gap).max() <= 1e-9 * length
    apart = np.abs(along - want_along)
    if name == "closed":  # its two ends are one place
        apart = np.minimum(apart, 1.0 - apart)
    # the distance is flat about its minimum: to rounding, places this far apart are equally near
    assert apart.max() <= 1e-6
    assert along.min() >= 0.0 and along.max() <= 1.0


def test_a_place_on_either_side_of_the_seam_of_a_closed_curve():
    """The first and the last sample are one point, and equally near."""
    edge = _on("closed")
    at = np.array([0.003, 0.008, 0.992, 0.997])
    along, gap = edge.locate(edge.points(at))
    assert np.allclose(along, at, rtol=0, atol=1e-9)
    assert gap.max() <= 1e-9
    seam = edge.points([0.0])
    assert edge.locate(seam)[0].tolist() == [0.0]


@pytest.mark.parametrize("name", CURVES)
def test_a_search_takes_few_evaluations(name, monkeypatch):
    edge = _on(name)
    pts = _points_about(edge)[::6]
    sizes = []
    evaluate = geo_cu.BSplineCurveWithKnots._evaluate

    def counted(self, *args, **kwargs):
        out = evaluate(self, *args, **kwargs)
        sizes.append(len(out[0] if isinstance(out, tuple) else out))
        return out

    monkeypatch.setattr(geo_cu.BSplineCurveWithKnots, "_evaluate", counted)
    edge.locate(pts)
    assert len(sizes) <= 15  # narrowing a bracket by thirds takes 102
    first = sum(sizes)
    sizes.clear()
    edge.locate(pts)
    assert len(sizes) <= 12  # the samples are kept
    assert sum(sizes) <= min(12 * len(pts), first)


def test_a_changed_curve_is_searched_as_it_is_now():
    edge = _on("cubic")
    p = np.array([[2.5, 0.3, 0.1]])
    edge.locate(p)

    def fresh():
        return TrimmedCurve(edge.curve, edge.start, edge.end, edge.t0, edge.t1).locate(p)

    def change_weights():
        edge.curve = _spline(3, WAVE, [0.0, 0.3, 1.0, 2.0], [4, 1, 1, 4], [1.0, 2.0, 1.0, 5.0, 1.0, 1.0])

    changes = [
        lambda: edge.curve.control_points_list.__setitem__(2, (2.0, 0.9, 0.3)),
        lambda: edge.curve.knots.__setitem__(1, 0.6),
        lambda: setattr(edge, "t1", 1.5),
        lambda: setattr(edge, "t0", 0.2),
        change_weights,
        lambda: edge.curve.weights_data.__setitem__(3, 0.5),
    ]
    before = edge.locate(p)
    for change in changes:
        change()
        got, want = edge.locate(p), fresh()
        assert np.array_equal(got, want)
        assert not np.allclose(got, before, atol=1e-6)
        before = got


@pytest.mark.parametrize("name", ["cubic", "kink", "closed", "rational"])
def test_a_search_that_does_not_settle_narrows_the_bracket_instead(name, monkeypatch):
    pts = _points_about(_on(name))
    along, gap = _on(name).locate(pts)
    monkeypatch.setattr(trimmed_curve, "_MAX_STEPS", 1)
    got_along, got_gap = _on(name).locate(pts)
    assert np.allclose(got_gap, gap, rtol=0, atol=1e-8)
    assert np.allclose(got_along, along, rtol=0, atol=1e-6)


@pytest.mark.parametrize("name", ["cubic", "polyline", "closed", "rational"])
def test_derivatives_are_those_of_the_points(name):
    curve = CURVES[name][0]()
    at, h = np.array([0.11, 0.35, 0.55, 0.83]), 1e-4
    before, here, after = (curve.points_at(at + by) for by in (-h, 0.0, h))
    p, d1, d2 = curve.derivatives_at(at)
    assert np.array_equal(p, here)
    assert np.allclose(d1, (after - before) / (2 * h), atol=1e-5)
    assert np.allclose(d2, (after - 2 * here + before) / h**2, atol=1e-5)


def test_a_point_held_at_an_end_does_not_move():
    p, d1, d2 = _wave().derivatives_at([-0.5, 2.5])
    assert np.allclose(p, [WAVE[0], WAVE[-1]])
    assert not d1.any() and not d2.any()


def test_no_points_and_a_curve_that_is_one_point():
    along, gap = _on("cubic").locate(np.empty((0, 3)))
    assert along.shape == gap.shape == (0,)
    dot = _spline(1, [(1, 0, 0), (1, 0, 0)], [0.0, 1.0], [2, 2])
    along, gap = TrimmedCurve(dot, np.zeros(3), np.zeros(3), 0.0, 1.0).locate(np.zeros((1, 3)))
    assert 0.0 <= along[0] <= 1.0
    assert gap[0] == 1.0
