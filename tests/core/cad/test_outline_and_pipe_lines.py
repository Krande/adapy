"""Outlines (edges, wire, face) and the centre lines of pipe segments, built by the active CAD backend.

Every test runs on each installed kernel, and measures the kernel's own shape against exact values.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

import ada
from ada.api.curves import CurvePoly2d, LineSegment, SplineSegment
from ada.api.piping.base_piping import PipeSegElbow, build_pipe_segments
from ada.cad import to_occ_shape
from ada.geom.curves import BSplineCurveFormEnum, BSplineCurveWithKnots, KnotType
from ada.geom.points import Point

# A frame turned about two axes, with exact decimals: no axis of it is an axis of the world
ORIGIN = np.array([1.0, 2.0, 3.0])
X = np.array([0.48, 0.64, -0.6])
Y = np.array([-0.8, 0.6, 0.0])
Z = np.array([0.36, 0.48, 0.8])

RADIUS = 0.5
#: A 3 x 2 rectangle with one rounded corner
CORNERS = [(0, 0), (3, 0), (3, 2, RADIUS), (0, 2)]
LENGTH = 2 * (3 + 2) - 2 * RADIUS + math.pi / 2 * RADIUS
AREA = 3 * 2 - (1 - math.pi / 4) * RADIUS**2


def _measure(backend, edge) -> tuple[float, np.ndarray, np.ndarray, np.ndarray]:
    """The length, start, middle and end of ``edge``."""
    try:
        (info,) = backend.edge_infos(edge)
    except NotImplementedError:
        # ada-cpp before 0.55 does not measure edges: pythonocc measures the same edge, passed as BREP text
        occ_backend = pytest.importorskip("ada.occ.backend", reason="no kernel here can measure an edge").OccBackend()
        (info,) = occ_backend.edge_infos(to_occ_shape(edge, backend))
    return info.length, *(np.asarray(p, dtype=float) for p in (info.start, info.mid, info.end))


def _placed(x: float, y: float) -> np.ndarray:
    return ORIGIN + x * X + y * Y


def _has_ends(start, end, a, b, tol=1e-9) -> bool:
    """Whether the edge from ``start`` to ``end`` joins ``a`` and ``b``, in either direction."""
    return any(np.allclose(start, p, atol=tol) and np.allclose(end, q, atol=tol) for p, q in ((a, b), (b, a)))


@pytest.fixture
def outline() -> CurvePoly2d:
    return CurvePoly2d(CORNERS, origin=ORIGIN, normal=Z, xdir=X)


def _check_outline_edges(backend, edges):
    assert [backend.shape_type(e) for e in edges] == ["edge"] * 5
    measured = [_measure(backend, e) for e in edges]
    assert sum(m[0] for m in measured) == pytest.approx(LENGTH, rel=1e-9)

    corners = [(0, 0), (3, 0), (3, 2 - RADIUS), (3 - RADIUS, 2), (0, 2)]
    for a, b in zip(corners, corners[1:] + corners[:1]):
        assert sum(_has_ends(s, e, _placed(*a), _placed(*b)) for _, s, _, e in measured) == 1, (a, b)

    # The middle of the arc is on the arc, not on the chord
    (mid,) = [m for length, _, m, _ in measured if length == pytest.approx(math.pi / 2 * RADIUS, rel=1e-9)]
    k = RADIUS * (1 - math.sqrt(0.5))
    assert np.allclose(mid, _placed(3 - k, 2 - k), atol=1e-9)


def test_outline_edges(pinned_backend, outline):
    _check_outline_edges(pinned_backend, outline.occ_edges())


def test_outline_wire(pinned_backend, outline):
    wire = outline.occ_wire()
    assert pinned_backend.shape_type(wire) == "wire"
    _check_outline_edges(pinned_backend, pinned_backend.edges(wire))


def test_plate_line(pinned_backend):
    plate = ada.Plate("pl", CORNERS, 0.01, origin=ORIGIN, normal=Z, xdir=X)
    _check_outline_edges(pinned_backend, pinned_backend.edges(plate.line_occ()))


def test_outline_face_is_in_its_own_coordinates(pinned_backend, outline):
    face = outline.face()
    assert pinned_backend.shape_type(face) == "face"
    assert len(pinned_backend.edges(face)) == 5
    assert pinned_backend.area(face) == pytest.approx(AREA, rel=1e-9)
    # At the origin in z = 0, whatever the placement of the outline
    assert np.allclose(pinned_backend.bbox(face), (0, 0, 0, 3, 2, 0), atol=1e-6)


def _outline_with_spline() -> CurvePoly2d:
    curve = BSplineCurveWithKnots(
        degree=3,
        control_points_list=[Point(0, 2, 0), Point(-0.6, 1.5, 0), Point(-0.6, 0.5, 0), Point(0, 0, 0)],
        curve_form=BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=False,
        self_intersect=False,
        knot_multiplicities=[4, 4],
        knots=[0.0, 1.0],
        knot_spec=KnotType.UNSPECIFIED,
    )
    corners = [(0, 0, 0), (3, 0, 0), (3, 2, 0), (0, 2, 0)]
    segments = [LineSegment(a, b) for a, b in zip(corners[:-1], corners[1:])]
    return CurvePoly2d.from_segments([*segments, SplineSegment(corners[-1], corners[0], curve=curve)])


@pytest.mark.parametrize("build", ["occ_edges", "occ_wire", "face"])
def test_outline_with_a_spline_is_never_drawn_straight(pinned_backend, build):
    """The spline is one exact edge, or the backend that has no spline edge says so."""
    outline = _outline_with_spline()
    if pinned_backend.name == "adacpp":
        with pytest.raises(NotImplementedError, match="cannot build a spline edge"):
            getattr(outline, build)()
        return

    shape = getattr(outline, build)()
    edges = shape if build == "occ_edges" else pinned_backend.edges(shape)
    assert len(edges) == 4
    # The curve's middle is 0.45 outside the straight line between its ends
    if build == "face":
        # With u = t(1 - t), the curve is x = -1.8 u with dy/dt = -(1.5 + 3 u): 0.63 between it and the line x = 0
        assert pinned_backend.area(shape) == pytest.approx(6 + 0.63, rel=1e-9)
    else:
        assert any(np.allclose(_measure(pinned_backend, e)[2], (-0.45, 1, 0), atol=1e-9) for e in edges)


# A bend of 90 degrees in a plane that is parallel to no axis. The wall gives a bend radius of 0.194.
LEG_1, LEG_2, BEND = 3.0, 2.0, 0.194


@pytest.fixture
def pipe() -> ada.Pipe:
    pipe = ada.Pipe("p", [ORIGIN - LEG_1 * X, ORIGIN, ORIGIN + LEG_2 * Y], ada.Section("s", "PIPE", r=0.1, wt=0.008))
    assert pipe.pipe_bend_radius == pytest.approx(BEND, rel=1e-12)
    return pipe


def _check_pipe_lines(backend, segments):
    assert len(segments) == 3
    lines = [seg.line_occ() for seg in segments]
    assert [backend.shape_type(line) for line in lines] == ["edge"] * 3
    first, bend, last = (_measure(backend, line) for line in lines)

    assert first[0] == pytest.approx(LEG_1 - BEND, rel=1e-9)
    assert bend[0] == pytest.approx(math.pi / 2 * BEND, rel=1e-9)
    assert last[0] == pytest.approx(LEG_2 - BEND, rel=1e-9)

    a, b = ORIGIN - BEND * X, ORIGIN + BEND * Y
    assert _has_ends(first[1], first[3], ORIGIN - LEG_1 * X, a)
    assert _has_ends(bend[1], bend[3], a, b)
    assert _has_ends(last[1], last[3], b, ORIGIN + LEG_2 * Y)
    k = BEND * (1 - math.sqrt(0.5))
    assert np.allclose(bend[2], ORIGIN - k * X + k * Y, atol=1e-9)


def test_pipe_centre_lines(pinned_backend, pipe):
    _check_pipe_lines(pinned_backend, pipe.segments)


def test_pipe_segments_built_from_the_corner_points(pinned_backend, pipe):
    _check_pipe_lines(pinned_backend, build_pipe_segments(pipe))


def test_elbow_from_its_corner_point(pinned_backend, pipe):
    elbow = PipeSegElbow("e", ORIGIN - LEG_1 * X, ORIGIN, ORIGIN + LEG_2 * Y, BEND, pipe.section)
    length, start, _, end = _measure(pinned_backend, elbow.line_occ())
    assert length == pytest.approx(math.pi / 2 * BEND, rel=1e-9)
    assert _has_ends(start, end, ORIGIN - BEND * X, ORIGIN + BEND * Y)
