"""Regression tests for solid visualization face topology and outward winding.

Every solid shape's ``ElemShape.get_faces()`` triangulation must form a closed,
watertight, consistently outward-oriented 2-manifold over its corner vertices.
Previously ``_WEDGE_CORNER_FACES`` omitted the ``(1, 2, 5, 4)`` quad side face
(emitting 6 triangles instead of 8 and leaving an open hole on every WEDGE /
WEDGE15 element) and mixed inward and outward face windings across solid shapes.
"""

from __future__ import annotations

from collections import Counter

import numpy as np
import pytest

from ada.fem.formats.sesam.node_order import SESAM_ORDER
from ada.fem.results.common import CellBlockData, MeshData
from ada.fem.shapes.definitions import ElemShape, ShapeResolver, SolidShapes
from ada.visit.rendering.femviz import get_mesh_topology

# Right-handed unit solids in native (Abaqus) corner ordering.
_UNIT_HEX_CORNERS = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [1.0, 1.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 1.0],
        [1.0, 1.0, 1.0],
        [0.0, 1.0, 1.0],
    ],
    dtype=float,
)
_UNIT_TETRA_CORNERS = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ],
    dtype=float,
)
_UNIT_WEDGE_CORNERS = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
        [1.0, 0.0, 1.0],
        [0.0, 1.0, 1.0],
    ],
    dtype=float,
)
_UNIT_PYRAMID_CORNERS = np.array(
    [
        [0.0, 0.0, 0.0],
        [1.0, 0.0, 0.0],
        [1.0, 1.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.5, 0.5, 1.0],
    ],
    dtype=float,
)


def _signed_volume(coords: np.ndarray, tris: np.ndarray) -> float:
    a, b, c = coords[tris[:, 0]], coords[tris[:, 1]], coords[tris[:, 2]]
    return float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum() / 6.0)


@pytest.mark.parametrize(
    "shape_type, corners, expected_tris, expected_edges, expected_vol",
    [
        (SolidShapes.HEX8, _UNIT_HEX_CORNERS, 12, 12, 1.0),
        (SolidShapes.HEX20, _UNIT_HEX_CORNERS, 12, 12, 1.0),
        (SolidShapes.HEX27, _UNIT_HEX_CORNERS, 12, 12, 1.0),
        (SolidShapes.TETRA, _UNIT_TETRA_CORNERS, 4, 6, 1.0 / 6.0),
        (SolidShapes.TETRA10, _UNIT_TETRA_CORNERS, 4, 6, 1.0 / 6.0),
        (SolidShapes.WEDGE, _UNIT_WEDGE_CORNERS, 8, 9, 0.5),
        (SolidShapes.WEDGE15, _UNIT_WEDGE_CORNERS, 8, 9, 0.5),
        (SolidShapes.PYRAMID5, _UNIT_PYRAMID_CORNERS, 6, 8, 1.0 / 3.0),
        (SolidShapes.PYRAMID13, _UNIT_PYRAMID_CORNERS, 6, 8, 1.0 / 3.0),
    ],
)
def test_solid_viz_faces_form_closed_outward_manifold(shape_type, corners, expected_tris, expected_edges, expected_vol):
    n_nodes = ShapeResolver.get_el_nodes_from_type(shape_type)
    n_corners = len(corners)
    shape = ElemShape(shape_type, list(range(n_nodes)))

    faces = shape.get_faces()
    edges = shape.edges
    assert len(faces) == 3 * expected_tris
    assert len(edges) == 2 * expected_edges
    # Mid-side and center nodes never appear in straight-edge corner visualization.
    assert max(faces) < n_corners
    assert max(edges) < n_corners

    tris = np.asarray(faces, dtype=int).reshape(-1, 3)

    # Closed oriented 2-manifold: every directed half-edge appears once and is
    # paired with its reversed twin (no open boundary edges, no flipped faces).
    half_edges = Counter()
    for i0, i1, i2 in tris:
        half_edges[(int(i0), int(i1))] += 1
        half_edges[(int(i1), int(i2))] += 1
        half_edges[(int(i2), int(i0))] += 1
    assert all(count == 1 for count in half_edges.values()), f"duplicate half-edge in {shape_type}"
    for a, b in half_edges:
        assert half_edges.get((b, a)) == 1, f"open or misoriented edge {(a, b)} in {shape_type}"

    # Every triangle normal points strictly outward from the solid centroid.
    centroid = corners.mean(axis=0)
    for i0, i1, i2 in tris:
        p0, p1, p2 = corners[i0], corners[i1], corners[i2]
        normal = np.cross(p1 - p0, p2 - p0)
        tri_center = (p0 + p1 + p2) / 3.0
        assert float(np.dot(normal, tri_center - centroid)) > 0.0, f"inward face {(i0, i1, i2)} in {shape_type}"

    assert _signed_volume(corners, tris) == pytest.approx(expected_vol, rel=1e-12)


def test_wedge15_topology_includes_all_three_quad_sides():
    """WEDGE15 through ``get_mesh_topology`` emits 8 triangles (2 caps + 3 quads)
    and 9 physical corner edges, covering the ``(1, 2, 5, 4)`` side face."""
    # 6 corners + 9 mid-side nodes in native order.
    edge_pairs = [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)]
    mids = np.array([0.5 * (_UNIT_WEDGE_CORNERS[a] + _UNIT_WEDGE_CORNERS[b]) for a, b in edge_pairs])
    pts = np.vstack([_UNIT_WEDGE_CORNERS, mids])

    conn = np.arange(15, dtype=np.int64).reshape(1, 15)
    mesh = MeshData(points=pts, cells=[CellBlockData(cell_type="wedge15", data=conn, identifiers=np.array([2256]))])

    topo = get_mesh_topology(mesh)
    assert len(topo.element_ranges) == 1
    er = topo.element_ranges[0]
    assert er.label == 2256
    assert er.tri_start == 0
    assert er.tri_count == 8
    assert len(topo.edges) == 18

    tris = np.asarray(topo.faces, dtype=int).reshape(-1, 3)
    # The (1, 2, 5, 4) quad side face must be triangulated (2 triangles using {1, 2, 4, 5}).
    side_1254_tris = [t for t in tris if set(t.tolist()).issubset({1, 2, 4, 5})]
    assert len(side_1254_tris) == 2
    assert set().union(*(t.tolist() for t in side_1254_tris)) == {1, 2, 4, 5}
    assert _signed_volume(pts, tris) == pytest.approx(0.5, rel=1e-12)


def test_sesam_ipri_reorder_yields_watertight_wedge15_topology():
    """Interleaved Sesam IPRI (30) connectivity reordered through ``SESAM_ORDER``
    produces a valid closed outward-wound 8-triangle wedge in ``get_mesh_topology``."""
    edge_pairs = [(0, 1), (1, 2), (2, 0), (3, 4), (4, 5), (5, 3), (0, 3), (1, 4), (2, 5)]
    mids = np.array([0.5 * (_UNIT_WEDGE_CORNERS[a] + _UNIT_WEDGE_CORNERS[b]) for a, b in edge_pairs])
    pts = np.vstack([_UNIT_WEDGE_CORNERS, mids])

    native_conn = np.arange(15, dtype=np.int64).reshape(1, 15)
    sesam_conn = SESAM_ORDER.conn_to_format(SolidShapes.WEDGE15, native_conn)
    roundtrip_conn = SESAM_ORDER.conn_from_format(SolidShapes.WEDGE15, sesam_conn)
    assert np.array_equal(roundtrip_conn, native_conn)

    mesh = MeshData(points=pts, cells=[CellBlockData(cell_type="wedge15", data=roundtrip_conn)])
    topo = get_mesh_topology(mesh)
    tris = np.asarray(topo.faces, dtype=int).reshape(-1, 3)
    assert len(tris) == 8
    assert _signed_volume(pts, tris) == pytest.approx(0.5, rel=1e-12)
