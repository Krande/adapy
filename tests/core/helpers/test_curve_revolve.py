"""The centre, axis and angle ``CurveRevolve`` finds when it is given a radius or a point on the arc."""

import logging

import numpy as np
import pytest

import ada
from ada.config import logger
from ada.core.curve_utils import calc_center_from_start_end_radius

# axis, first and second point, radius: the line between the points is across the axis
ACROSS = [
    ((1, 0, 0), (0.5, 1, 0), (0.5, 0, 1), 1.0),
    ((-1, 0, 0), (0.5, 1, 0), (0.5, 0, 1), 1.0),
    ((0, 1, 0), (0, 0.2, 1), (1, 0.2, 0), 1.3),
    ((0, -1, 0), (0, 0, 0), (1, 0, 1), 1.3),
    ((0, 0, -1), (0, 0, 0), (0, 1, 0), 1.3),
    ((0, 0, -2), (1, 0, 0.4), (0, 1, 0.4), 1.0),
    ((0, -1, 1), (0, 0, 0), (1, 0.5, 0.5), 2.0),
]


@pytest.fixture
def warnings_visible(monkeypatch, caplog):
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level(logging.WARNING, logger=logger.name):
        yield caplog


def _turned(curve):
    axis = np.asarray(curve.rot_axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    center = np.asarray(curve.rot_origin, dtype=float)
    v = np.asarray(curve.p1, dtype=float) - center
    a = np.deg2rad(curve.angle)
    return center + v * np.cos(a) + np.cross(axis, v) * np.sin(a) + axis * (axis @ v) * (1 - np.cos(a))


@pytest.mark.parametrize("axis, p1, p2, radius", ACROSS)
def test_turning_from_the_first_point_ends_at_the_second(axis, p1, p2, radius, warnings_visible):
    curve = ada.CurveRevolve(p1, p2, radius, axis)
    np.testing.assert_allclose(_turned(curve), p2, atol=1e-6)
    np.testing.assert_allclose(curve.end_point(), p2, atol=1e-6)
    center = np.asarray(curve.rot_origin, dtype=float)
    assert np.linalg.norm(np.subtract(p1, center)) == pytest.approx(radius)
    assert np.dot(np.subtract(p1, center), axis) == pytest.approx(0, abs=1e-6)
    assert 0 < curve.angle < 180
    assert warnings_visible.records == []


def test_volume_of_a_beam_about_minus_y():
    beam = ada.BeamRevolve.from_points_and_radius("bm", (0, 0, 0), (1, 0, 1), 1.3, (0, -1, 0), "IPE300")
    from ada.cad import active_backend

    be = active_backend()
    length = 1.3 * np.deg2rad(beam.curve.angle)
    straight = ada.Beam("s", (0, 0, 0), (length, 0, 0), "IPE300")
    assert be.volume(be.build(beam.solid_geom())) == pytest.approx(be.volume(be.build(straight.solid_geom())), rel=1e-3)


@pytest.mark.parametrize(
    "p1, p2, radius, center, angle",
    [
        ((0, 0, 0), (0, 1, 0), 1.3, (1.2, 0.5, 0), 45.2397),
        ((2, 0, 0), (0, 2, 0), 2.0, (2, 2, 0), 90.0),
        ((0, 0, 0.4), (0, 1, 0.4), 1.3, (1.2, 0.5, 0.4), 45.2397),
    ],
)
def test_about_plus_z_the_centre_stays_and_the_warning_says_the_arc_ends_elsewhere(
    p1, p2, radius, center, angle, warnings_visible
):
    curve = ada.CurveRevolve(p1, p2, radius, (0, 0, 1))
    np.testing.assert_allclose(curve.rot_origin, center, atol=1e-6)
    assert curve.angle == pytest.approx(angle, abs=1e-3)
    (record,) = warnings_visible.records
    assert "does not end there" in record.getMessage()


def test_half_a_turn():
    curve = ada.CurveRevolve((0, 1, 0), (0, -1, 0), 1.0, (1, 0, 0))
    np.testing.assert_allclose(curve.rot_origin, (0, 0, 0), atol=1e-9)
    assert curve.angle == pytest.approx(180.0)


@pytest.mark.parametrize(
    "p1, p2, radius, axis, text",
    [
        ((0, 0, 0), (1, 0, 1), 1.3, (0, 0, 1), "not across the axis"),
        ((0, 0, 0), (1, 0, 1), 1.3, (1, 0, 0), "not across the axis"),
        ((0, 0, 0), (0, 0, 1), 1.3, (0, 0, 1), "not across the axis"),
        ((0, 0, 0), (0, 0, 1), 0.4, (1, 0, 0), "too large to fit"),
        ((0, 1, 0), (0, 1, 0), 0.4, (1, 0, 0), "coincide"),
    ],
)
def test_no_such_arc(p1, p2, radius, axis, text):
    with pytest.raises(ValueError, match=text):
        ada.CurveRevolve(p1, p2, radius, axis)


def test_the_two_centres_without_an_axis_are_in_the_xy_plane():
    one, two = calc_center_from_start_end_radius((0, 0, 0), (0, 1, 0), 1.3)
    np.testing.assert_allclose([one, two], [(-1.2, 0.5, 0), (1.2, 0.5, 0)], atol=1e-9)


@pytest.mark.parametrize("p2", [(0.5, 0.2, 1), (0.5, 0.2, -1)])
def test_points_along_z_need_an_axis(p2):
    with pytest.raises(ValueError, match="give the rot_axis"):
        calc_center_from_start_end_radius((0.5, 0.2, 0), p2, 1.3)
    with pytest.raises(ValueError, match="give the rot_axis"):
        ada.CurveRevolve((0.5, 0.2, 0), p2, 1.3)

    one, two = calc_center_from_start_end_radius((0.5, 0.2, 0), p2, 1.3, (1, 0, 0))
    assert np.isfinite([one, two]).all()


@pytest.mark.parametrize("angle", [60.0, 200.0, 300.0])
@pytest.mark.parametrize("axis, p1, p2, radius", ACROSS)
def test_an_arc_through_a_point(axis, p1, p2, radius, angle):
    base = ada.CurveRevolve(p1, p2, radius, axis)
    start, center = np.asarray(p1, dtype=float), base.rot_origin
    on, end = (
        ada.CurveRevolve(start, None, radius, axis, rot_origin=center, angle=a).end_point() for a in (angle / 3, angle)
    )
    for given in (axis, None):
        curve = ada.CurveRevolve(p1, tuple(end), point_on=tuple(on), rot_axis=given)
        np.testing.assert_allclose(curve.rot_origin, center, atol=1e-5)
        np.testing.assert_allclose(_turned(curve), end, atol=1e-5)
        assert curve.angle == pytest.approx(angle, abs=1e-3)
        assert curve.radius == pytest.approx(radius, abs=1e-5)

    opposite = ada.CurveRevolve(p1, tuple(end), point_on=tuple(on), rot_axis=tuple(-c for c in axis))
    np.testing.assert_allclose(_turned(opposite), end, atol=1e-5)
    assert opposite.angle == pytest.approx(-angle, abs=1e-3)


def test_an_arc_through_a_point_that_does_not_exist():
    with pytest.raises(ValueError, match="on one line"):
        ada.CurveRevolve((0, 0, 0), (2, 0, 0), point_on=(1, 0, 0), rot_axis=(0, 0, 1))
    with pytest.raises(ValueError, match="not about the given axis"):
        ada.CurveRevolve((1, 0, 0), (0, 1, 0), point_on=(0.6, 0.8, 0), rot_axis=(1, 0, 0))
