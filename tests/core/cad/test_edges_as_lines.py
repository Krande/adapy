"""The edges of a CAD shape as polylines, and a body that has only edges drawn as lines, on every backend."""

from __future__ import annotations

import json
import math
import struct

import numpy as np
import pytest

import ada
from ada.cad import edge_polylines
from ada.cad.exceptions import UnableToSampleEdges
from ada.cad.polylines import MAX_STEPS
from ada.geom import Geometry
from ada.geom.curves import ArcLine, Circle, Edge, IndexedPolyCurve
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.visit.gltf.meshes import MeshType
from ada.visit.tessellate import (
    BatchTessellator,
    collect_tessellation_failures,
    tessellate_edges,
)

# A line of length 2 along X from START, then a quarter circle that turns from X to Y. X and Y are
# perpendicular, and parallel to no axis.
START = np.array([1.0, 2.0, 3.0])
X = np.array([0.48, 0.64, -0.6])
Y = np.array([-0.8, 0.6, 0.0])
CORNER = START + 2 * X
RADIUS = 0.5
CENTRE = CORNER + RADIUS * Y
END = CENTRE + RADIUS * X


def _arc_point(angle) -> np.ndarray:
    """On the quarter circle, ``angle`` from its start."""
    angle = np.asarray(angle)[..., None]
    return CENTRE - RADIUS * np.cos(angle) * Y + RADIUS * np.sin(angle) * X


def _build(backend, curve):
    return backend.build(Geometry(None, curve, None))


def _line_and_arc(backend):
    arc = ArcLine(Point(CORNER), Point(_arc_point(math.pi / 4)), Point(END))
    return _build(backend, IndexedPolyCurve([Edge(Point(START), Point(CORNER)), arc]))


@pytest.fixture
def sampling_backend(pinned_backend):
    """``pinned_backend``, where it can give points along an edge."""
    shape = _build(pinned_backend, IndexedPolyCurve([Edge(Point(0, 0, 0), Point(1, 0, 0))]))
    try:
        pinned_backend.edge_samples(shape, 3)
    except NotImplementedError as e:
        pytest.skip(f"this build of the {pinned_backend.name} backend cannot sample an edge ({e})")
    return pinned_backend


def _distance_to_polyline(points, line) -> np.ndarray:
    a, b = line[:-1], line[1:]
    p = np.asarray(points)[:, None]
    t = np.clip(np.sum((p - a) * (b - a), axis=2) / np.sum((b - a) ** 2, axis=1), 0, 1)
    return np.linalg.norm(p - (a + t[..., None] * (b - a)), axis=2).min(axis=1)


def _segments(positions, indices) -> np.ndarray:
    return np.asarray(positions, dtype=float).reshape(-1, 3)[np.asarray(indices).reshape(-1, 2)]


def _check_line_and_arc(segments, tolerance):
    """``segments``, ``(n, 2, 3)``, are the line and the quarter circle within ``tolerance``."""
    line, arc = segments[0], segments[1:]
    assert np.allclose(line, [START, CORNER], atol=1e-6)
    assert np.allclose(arc[0, 0], CORNER, atol=1e-6) and np.allclose(arc[-1, 1], END, atol=1e-6)
    assert np.allclose(arc[:-1, 1], arc[1:, 0], atol=0)  # no gap between the pieces

    points = arc.reshape(-1, 3)
    assert np.allclose(np.linalg.norm(points - CENTRE, axis=1), RADIUS, atol=1e-6)
    assert np.allclose((points - CENTRE) @ np.cross(X, Y), 0, atol=1e-6)
    on_curve = _arc_point(np.linspace(0, math.pi / 2, 1001))
    polyline = np.vstack([arc[:, 0], arc[-1:, 1]])
    assert _distance_to_polyline(on_curve, polyline).max() <= tolerance + 1e-6


# --- edge_polylines ----------------------------------------------------------------------------------


@pytest.mark.parametrize("tolerance", [1e-2, 1e-4])
def test_polylines_of_a_line_and_an_arc(sampling_backend, tolerance):
    line, arc = edge_polylines(_line_and_arc(sampling_backend), tolerance)
    assert len(line) == 2
    _check_line_and_arc(np.stack([np.vstack([line[:-1], arc[:-1]]), np.vstack([line[1:], arc[1:]])], axis=1), tolerance)
    # Not many times more points than needed: the largest step has its middle at the tolerance
    needed = math.ceil(math.pi / 2 / (2 * math.acos(1 - tolerance / RADIUS)))
    assert needed <= len(arc) - 1 <= 3 * needed


@pytest.mark.parametrize("radius", [0.5, 1e-3])
def test_polyline_of_a_full_circle(sampling_backend, radius):
    """Closed, all the way round, and a circle smaller than the tolerance is not reduced to a point."""
    normal = np.cross(X, Y)
    circle = Circle(Axis2Placement3D(Point(CENTRE), Direction(normal), Direction(X)), radius)
    (points,) = edge_polylines(_build(sampling_backend, circle), 0.01)
    assert len(points) >= 9
    assert np.allclose(points[0], points[-1], atol=1e-9)
    assert np.allclose(np.linalg.norm(points - CENTRE, axis=1), radius, atol=1e-9)
    angles = np.unwrap(np.arctan2((points - CENTRE) @ np.cross(normal, X), (points - CENTRE) @ X))
    assert abs(angles[-1] - angles[0]) == pytest.approx(2 * math.pi, rel=1e-9)
    assert radius * (1 - math.cos(np.abs(np.diff(angles)).max() / 2)) <= 0.01


class _OneCurve:
    """A backend whose shapes have one edge: the curve ``f(t)``, t from 0 to 1."""

    name = "one curve"

    def __init__(self, f):
        self.f = f

    def edges(self, shape):
        return [shape]

    def edge_samples(self, shape, n=5):
        return [self.f(np.linspace(0, 1, n))]


def _curve(y):
    return lambda t: np.stack([t, y(t), 0 * t], axis=1)


@pytest.mark.parametrize(
    "y",
    [
        lambda t: t * (1 - t) * (1 - 2 * t),
        lambda t: 0.1 * np.sin(2 * np.pi * t),
        lambda t: 0.1 * np.sin(8 * np.pi * t),
        lambda t: 0.1 * np.sin(32 * np.pi * t),
        lambda t: np.maximum(0, t - 0.9) ** 2 * 10,
    ],
    ids=["S-shape", "one wave", "4 waves", "16 waves", "bent at one end"],
)
@pytest.mark.parametrize("tolerance", [1e-2, 1e-3])
def test_a_middle_on_the_chord_is_not_taken_for_a_straight_curve(y, tolerance):
    f = _curve(y)
    (points,) = edge_polylines(object(), tolerance, backend=_OneCurve(f))
    t = np.linspace(0, 1, 10007)
    k = np.minimum(np.searchsorted(points[:, 0], t, side="right") - 1, len(points) - 2)
    a, b = points[k], points[k + 1]
    s = np.clip(np.sum((f(t) - a) * (b - a), axis=1) / np.sum((b - a) ** 2, axis=1), 0, 1)
    assert np.linalg.norm(f(t) - a - s[:, None] * (b - a), axis=1).max() <= tolerance


def test_the_limit_on_points_is_said(monkeypatch):
    warnings = []
    monkeypatch.setattr("ada.cad.polylines.logger.warning", warnings.append)
    circle = _OneCurve(lambda t: 1e6 * np.stack([np.cos(t), np.sin(t), 0 * t], axis=1))
    (points,) = edge_polylines(object(), 1e-6, backend=circle)
    assert len(points) == MAX_STEPS + 1
    (warning,) = warnings
    assert "the most allowed" in warning


# --- drawn -------------------------------------------------------------------------------------------


def test_edges_of_a_wire_as_a_line_mesh(sampling_backend):
    mesh = tessellate_edges(_line_and_arc(sampling_backend), 1e-3)
    _check_line_and_arc(_segments(mesh.positions, mesh.indices), 1e-3)


def test_a_wire_body_is_drawn_as_lines(sampling_backend):
    shape = ada.Shape("wire", _line_and_arc(sampling_backend))
    with collect_tessellation_failures() as failures:
        (store,) = BatchTessellator().batch_tessellate([shape])
    assert not failures
    assert store.type == MeshType.LINES
    _check_line_and_arc(_segments(store.position, store.indices), 0.01)


def test_a_wire_body_asked_for_as_triangles_is_drawn_as_lines(sampling_backend):
    store = BatchTessellator().tessellate_occ_geom(
        _line_and_arc(sampling_backend), "ref", ada.visit.colors.Color(1, 0, 0)
    )
    assert store.type == MeshType.LINES
    _check_line_and_arc(_segments(store.position, store.indices), 0.01)


def _glb_lines(path) -> list[np.ndarray]:
    """The segments ``(n, 2, 3)`` of every line primitive in the GLB, as stored."""
    data = path.read_bytes()
    (json_length,) = struct.unpack_from("<I", data, 12)
    doc, blob = json.loads(data[20 : 20 + json_length]), data[20 + json_length + 8 :]

    def read(index):
        accessor = doc["accessors"][index]
        view = doc["bufferViews"][accessor["bufferView"]]
        dtype = {5123: "<u2", 5125: "<u4", 5126: "<f4"}[accessor["componentType"]]
        n = accessor["count"] * {"SCALAR": 1, "VEC3": 3}[accessor["type"]]
        return np.frombuffer(blob, dtype, n, view.get("byteOffset", 0) + accessor.get("byteOffset", 0))

    primitives = [p for mesh in doc.get("meshes", []) for p in mesh["primitives"]]
    lines = [p for p in primitives if p.get("mode", 4) == 1]
    # Without indices, every two positions are a segment
    return [
        _segments(positions, read(p["indices"]) if "indices" in p else np.arange(len(positions) // 3))
        for p, positions in ((p, read(p["attributes"]["POSITION"])) for p in lines)
    ]


def test_a_wire_body_reaches_the_glb(sampling_backend, tmp_path):
    part = ada.Part("part") / ada.Shape("wire", _line_and_arc(sampling_backend))
    with collect_tessellation_failures() as failures:
        part.to_gltf(tmp_path / "wire.glb")
    assert not failures
    (segments,) = _glb_lines(tmp_path / "wire.glb")
    # Lengths do not depend on which axis of the GLB is up
    lengths = np.linalg.norm(segments[:, 1] - segments[:, 0], axis=1)
    assert lengths[0] == pytest.approx(2, rel=1e-6)
    assert math.pi / 2 * RADIUS * 0.98 < lengths[1:].sum() < math.pi / 2 * RADIUS


# --- reported ----------------------------------------------------------------------------------------


def _draw_with_a_box(backend, wire):
    box = ada.Shape("box", backend.make_box(1, 1, 1))
    part = ada.Part("part") / [ada.Shape("wire", wire), box]
    with collect_tessellation_failures() as failures:
        stores = list(BatchTessellator().batch_tessellate(part.get_all_physical_objects()))
    assert [s.type for s in stores] == [MeshType.TRIANGLES]  # the box is still drawn
    (failure,) = failures
    assert (failure.name, failure.path, failure.stage) == ("wire", ("part",), "tessellate")
    return failure


def test_a_body_whose_edges_cannot_be_sampled_is_reported(pinned_backend, monkeypatch):
    wire = _line_and_arc(pinned_backend)

    def no_samples(self, shape, n=5):
        raise NotImplementedError("no curve evaluator")

    monkeypatch.setattr(type(pinned_backend), "edge_samples", no_samples)
    with pytest.raises(UnableToSampleEdges, match="no curve evaluator"):
        edge_polylines(wire)
    failure = _draw_with_a_box(pinned_backend, wire)
    assert failure.error_type == "UnableToSampleEdges"
    assert "no curve evaluator" in failure.error


def test_a_body_with_neither_faces_nor_edges_is_reported(pinned_backend, monkeypatch):
    wire = _line_and_arc(pinned_backend)
    monkeypatch.setattr(type(pinned_backend), "edges", lambda self, shape: [])
    assert "empty mesh" in _draw_with_a_box(pinned_backend, wire).error
