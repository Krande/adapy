"""Unit tests for ada.geom.face_sets: closed-body detection, winding, vertex joining, holes, and cavities."""

from __future__ import annotations

import numpy as np
import pytest

from ada.geom import surfaces as geo_su
from ada.geom.face_sets import closed_bodies, oriented_face_loops, says_closed
from ada.geom.points import Point


def _box_points(dx=1.0, dy=2.0, dz=3.0, origin=(0.0, 0.0, 0.0)) -> list[Point]:
    ox, oy, oz = origin
    return [
        Point(ox, oy, oz),
        Point(ox + dx, oy, oz),
        Point(ox + dx, oy + dy, oz),
        Point(ox, oy + dy, oz),
        Point(ox, oy, oz + dz),
        Point(ox + dx, oy, oz + dz),
        Point(ox + dx, oy + dy, oz + dz),
        Point(ox, oy + dy, oz + dz),
    ]


# Outward-wound quads (1-based) for _box_points
_BOX_QUADS = [
    [1, 4, 3, 2],  # bottom (-z)
    [5, 6, 7, 8],  # top (+z)
    [1, 2, 6, 5],  # front (-y)
    [2, 3, 7, 6],  # right (+x)
    [3, 4, 8, 7],  # back (+y)
    [4, 1, 5, 8],  # left (-x)
]

_BOX_TRIS = [idx for q in _BOX_QUADS for idx in (q[0], q[1], q[2], q[0], q[2], q[3])]


def _signed_volume(points: np.ndarray, shell: list[list[list[int]]]) -> float:
    total = 0.0
    for face in shell:
        for loop in face:
            pts = points[loop]
            v0 = pts[0]
            for k in range(1, len(pts) - 1):
                total += float(np.dot(v0, np.cross(pts[k], pts[k + 1]))) / 6.0
    return total


def test_says_closed_semantics():
    pts = _box_points()
    assert says_closed(geo_su.TriangulatedFaceSet(pts, [], _BOX_TRIS, closed=True)) is True
    assert says_closed(geo_su.TriangulatedFaceSet(pts, [], _BOX_TRIS, closed=False)) is False
    assert says_closed(geo_su.TriangulatedFaceSet(pts, [], _BOX_TRIS, closed=None)) is False
    assert says_closed(geo_su.PolygonalFaceSet(pts, _BOX_QUADS, closed=True)) is True
    assert says_closed(geo_su.PolygonalFaceSet(pts, _BOX_QUADS, closed=False)) is False
    assert says_closed(geo_su.PolygonalFaceSet(pts, _BOX_QUADS, closed=None)) is False


def test_closed_block_tfs_and_pfs():
    pts = _box_points(1.0, 2.0, 3.0)
    for fs in (
        geo_su.TriangulatedFaceSet(pts, [], _BOX_TRIS, closed=True),
        geo_su.PolygonalFaceSet(pts, _BOX_QUADS, closed=True),
    ):
        found = closed_bodies(fs)
        assert found.why is None
        assert len(found.bodies) == 1
        assert found.bodies[0].is_plain
        assert _signed_volume(found.points, found.bodies[0].shells[0]) == pytest.approx(6.0, rel=1e-9)


def test_gap_reports_open_edges():
    pts = _box_points()
    fs = geo_su.TriangulatedFaceSet(pts, [], _BOX_TRIS[:-3], closed=True)
    found = closed_bodies(fs)
    assert not found.bodies
    assert found.why is not None and "not closed" in found.why


def test_flipped_and_mixed_winding_gives_positive_volume():
    pts = _box_points(1.0, 2.0, 3.0)
    all_flipped = [list(reversed(q)) for q in _BOX_QUADS]
    mixed = [list(reversed(q)) if i % 2 == 0 else list(q) for i, q in enumerate(_BOX_QUADS)]
    for faces in (all_flipped, mixed):
        found = closed_bodies(geo_su.PolygonalFaceSet(pts, faces, closed=True))
        assert found.why is None
        assert len(found.bodies) == 1
        assert _signed_volume(found.points, found.bodies[0].shells[0]) == pytest.approx(6.0, rel=1e-9)


def test_doubled_vertices_exact_and_within_precision():
    pts = _box_points(1.0, 2.0, 3.0)
    # One copy of each vertex per face corner (no shared indices at all)
    dup_pts = []
    dup_faces = []
    for q in _BOX_QUADS:
        base = len(dup_pts)
        for i in q:
            dup_pts.append(pts[i - 1])
        dup_faces.append([base + 1, base + 2, base + 3, base + 4])

    found = closed_bodies(geo_su.PolygonalFaceSet(dup_pts, dup_faces, closed=True))
    assert found.why is None
    assert len(found.bodies) == 1
    assert _signed_volume(found.points, found.bodies[0].shells[0]) == pytest.approx(6.0, rel=1e-9)

    # Perturb by 1e-6: open without precision or with tighter precision, closed with precision=1e-5
    jittered = [Point(p.x + (1e-6 if k % 3 == 0 else 0.0), p.y, p.z) for k, p in enumerate(dup_pts)]
    assert not closed_bodies(geo_su.PolygonalFaceSet(jittered, dup_faces, closed=True, precision=None)).bodies
    assert not closed_bodies(geo_su.PolygonalFaceSet(jittered, dup_faces, closed=True, precision=1e-8)).bodies
    found_tol = closed_bodies(geo_su.PolygonalFaceSet(jittered, dup_faces, closed=True, precision=1e-5))
    assert len(found_tol.bodies) == 1
    assert _signed_volume(found_tol.points, found_tol.bodies[0].shells[0]) == pytest.approx(6.0, rel=1e-4)


def test_face_with_hole_keeps_hole_and_orients_opposite():
    # 2x2x2 cube with a 1x1 square through-hole along z -> volume = 8 - 2 = 6
    outer = _box_points(2.0, 2.0, 2.0, origin=(0.0, 0.0, 0.0))
    inner = _box_points(1.0, 1.0, 2.0, origin=(0.5, 0.5, 0.0))
    coords = outer + inner  # outer 1..8, inner 9..16
    faces = [
        [1, 4, 3, 2],  # 0: bottom (has hole)
        [5, 6, 7, 8],  # 1: top (has hole)
        [1, 2, 6, 5],
        [2, 3, 7, 6],
        [3, 4, 8, 7],
        [4, 1, 5, 8],
        # Inner bore walls (normals pointing into the hole)
        [9, 13, 14, 10],
        [10, 14, 15, 11],
        [11, 15, 16, 12],
        [12, 16, 13, 9],
    ]
    # Intentionally wind hole 0 the same way as face 0 to verify re-orientation
    holes = {
        0: [[9, 12, 11, 10]],
        1: [[13, 14, 15, 16]],
    }
    pfs = geo_su.PolygonalFaceSet(coords, faces, closed=True, holes=holes)
    found = closed_bodies(pfs)
    assert found.why is None
    assert len(found.bodies) == 1
    assert not found.bodies[0].is_plain
    assert _signed_volume(found.points, found.bodies[0].shells[0]) == pytest.approx(6.0, rel=1e-9)

    unit_n, oriented = oriented_face_loops(found.points, found.bodies[0].shells[0][0])
    assert len(oriented) == 2
    assert float(np.linalg.norm(unit_n)) == pytest.approx(1.0)


def test_body_with_cavity():
    outer = _box_points(4.0, 4.0, 4.0, origin=(0.0, 0.0, 0.0))
    inner = _box_points(2.0, 2.0, 2.0, origin=(1.0, 1.0, 1.0))
    coords = outer + inner
    # Inner shell wound outwards too (cavities_wound_as_bodies should detect it by containment)
    faces = _BOX_QUADS + [[i + 8 for i in q] for q in _BOX_QUADS]
    found = closed_bodies(geo_su.PolygonalFaceSet(coords, faces, closed=True))
    assert found.why is None
    assert len(found.bodies) == 1
    assert len(found.bodies[0].shells) == 2
    assert found.cavities_wound_as_bodies == 1
    vol = _signed_volume(found.points, found.bodies[0].shells[0]) + _signed_volume(
        found.points, found.bodies[0].shells[1]
    )
    assert vol == pytest.approx(56.0, rel=1e-9)


def test_two_separate_bodies():
    pts = _box_points(1.0, 2.0, 3.0, origin=(0.0, 0.0, 0.0)) + _box_points(1.0, 2.0, 3.0, origin=(5.0, 0.0, 0.0))
    faces = _BOX_QUADS + [[i + 8 for i in q] for q in _BOX_QUADS]
    found = closed_bodies(geo_su.PolygonalFaceSet(pts, faces, closed=True))
    assert found.why is None
    assert len(found.bodies) == 2
    for body in found.bodies:
        assert _signed_volume(found.points, body.shells[0]) == pytest.approx(6.0, rel=1e-9)


def test_empty_and_degenerate_inputs_do_not_crash():
    assert closed_bodies(geo_su.TriangulatedFaceSet([], [], [], closed=True)).why is not None
    assert closed_bodies(geo_su.PolygonalFaceSet([], [], closed=True)).why is not None
    assert closed_bodies(geo_su.PolygonalFaceSet([Point(0, 0, 0)], [[]], closed=True)).why is not None
    assert closed_bodies(geo_su.TriangulatedFaceSet([Point(0, 0, 0)], [], [1, 1, 1], closed=True)).why is not None
