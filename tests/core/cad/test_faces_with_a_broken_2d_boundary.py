"""Faces whose 2D boundary is missing or runs back on itself: meshed right, or told.

A kernel triangulates a face inside its boundary in the two parameters of the surface. The faces here
are one patch of a cylinder, as the BREP text both kernels read, so that no builder can complete or
mend the boundary on the way."""

from __future__ import annotations

import math

import numpy as np
import pytest

import ada
from ada.visit.colors import Color
from ada.visit.gltf.meshes import MeshType
from ada.visit.tessellate import BatchTessellator, collect_tessellation_failures

RADIUS, ANGLE, HEIGHT, THICKNESS = 2.0, 1.0, 3.0, 0.01
FACE_AREA = RADIUS * ANGLE * HEIGHT
CHORD = 2 * RADIUS * math.sin(ANGLE / 2)
#: The patch moved along its normal in the middle: two faces, two straight sides, two arched ones.
PLATE_AREA = 2 * FACE_AREA + 2 * (HEIGHT + CHORD) * THICKNESS
CORNERS = [
    (RADIUS * math.cos(a), RADIUS * math.sin(a), z) for a, z in ((0, 0), (ANGLE, 0), (ANGLE, HEIGHT), (0, HEIGHT))
]

#: The 2D curves of the bottom, the far, the top and the near edge, each as the corners of a polyline.
SOUND = [
    [(0, 0), (ANGLE, 0)],
    [(ANGLE, 0), (ANGLE, HEIGHT)],
    [(0, HEIGHT), (ANGLE, HEIGHT)],
    [(0, 0), (0, HEIGHT)],
]
#: The far edge cuts across to the near corner, and the top edge goes out and back along one line: the
#: boundary encloses half of the patch, but still reaches all of its parameters.
RUNS_BACK = [SOUND[0], [(ANGLE, 0), (0, HEIGHT)], [(0, HEIGHT), (ANGLE, HEIGHT), (0, HEIGHT)], SOUND[3]]
MISSING = []


def _text(*values) -> str:
    return " ".join(f"{v:.17g}" for v in values)


def _brep(curves_2d) -> str:
    """The patch as BREP text, its edges with the given 2D curves, or with 3D ones only."""
    lengths = [ANGLE, HEIGHT, ANGLE, HEIGHT]
    polylines = []
    for points, length in zip(curves_2d, lengths):
        n = len(points)
        knots = " ".join(f"{_text(k)} {2 if i in (0, n - 1) else 1}" for i, k in enumerate(np.linspace(0, length, n)))
        polylines.append(f"7 0 0 1 {n} {n} {' '.join(_text(*p) for p in points)} {knots}")
    frame = (0, 0, 1, 1, 0, 0, 0, 1, 0)
    curves = [
        f"2 {_text(0, 0, 0, *frame, RADIUS)}",
        f"1 {_text(*CORNERS[1], 0, 0, 1)}",
        f"2 {_text(0, 0, HEIGHT, *frame, RADIUS)}",
        f"1 {_text(*CORNERS[0], 0, 0, 1)}",
    ]
    # Shapes are numbered from the last one back: the vertices are 10 to 7, the edges 6 to 3.
    shapes = [f"Ve\n1e-07\n{_text(*corner)}\n0 0\n\n0101101\n*" for corner in CORNERS]
    for i, (start, end) in enumerate([(10, 9), (9, 8), (7, 8), (10, 7)]):
        records = f"1  {i + 1} 0 0 {_text(lengths[i])}\n"
        if polylines:
            records += f"2  {i + 1} 1 0 0 {_text(lengths[i])}\n"
        shapes.append(f"Ed\n 1e-07 1 1 0\n{records}0\n\n0101000\n+{start} 0 -{end} 0 *")
    shapes += ["Wi\n\n0101100\n+6 0 +5 0 -4 0 -3 0 *", "Fa\n0  1e-07 1 0\n\n1101000\n+2 0 *"]
    lines = ["", "CASCADE Topology V3, (c) Open Cascade", "Locations 0"]
    lines += [f"Curve2ds {len(polylines)}", *polylines, "Curves 4", *curves]
    lines += ["Polygon3D 0", "PolygonOnTriangulations 0", "Surfaces 1", f"2 {_text(0, 0, 0, *frame, RADIUS)}"]
    lines += ["Triangulations 0", "", f"TShapes {len(shapes)}", *shapes, "", "+1 0 ", ""]
    return "\n".join(lines)


@pytest.fixture
def face_of(pinned_backend):
    if not _is_occ(pinned_backend) and not hasattr(pinned_backend._cad, "shape_from_brep"):
        pytest.skip("this ada-cpp build cannot read BREP text")
    return lambda curves_2d: pinned_backend.deserialize_brep(_brep(curves_2d))


def _is_occ(backend) -> bool:
    return backend.name == "pythonocc-core"


def _area(positions, indices) -> float:
    corners = np.asarray(positions, dtype=float).reshape(-1, 3)[np.asarray(indices, dtype=int).reshape(-1, 3)]
    return (
        float(np.linalg.norm(np.cross(corners[:, 1] - corners[:, 0], corners[:, 2] - corners[:, 0]), axis=1).sum()) / 2
    )


def _mesh_area(mesh) -> float:
    return _area(mesh.positions, mesh.indices)


def _plate(face, thickness=THICKNESS):
    plate = ada.PlateCurved.from_occ_face("plate", face, t=thickness)
    plate._flat_fallback_pts = CORNERS
    return plate


def _drawn(plate):
    with collect_tessellation_failures() as failures:
        (store,) = BatchTessellator().batch_tessellate([plate])
    return _area(store.position, store.indices), failures


@pytest.mark.parametrize("deflection", [-1.0, 0.01])
def test_a_face_with_3d_curves_only_is_meshed_whole(pinned_backend, face_of, deflection):
    mesh = pinned_backend.tessellate(face_of(MISSING), deflection)
    assert _mesh_area(mesh) == pytest.approx(FACE_AREA, rel=0.01)
    if _is_occ(pinned_backend):
        assert "2D" in mesh.repaired
        assert pinned_backend.tessellate(face_of(SOUND), deflection).repaired is None


def test_a_face_with_3d_curves_only_is_drawn_as_triangles(face_of):
    store = BatchTessellator().tessellate_occ_geom(face_of(MISSING), "ref", Color(1, 0, 0))
    assert store.type == MeshType.TRIANGLES
    assert _area(store.position, store.indices) == pytest.approx(FACE_AREA, rel=0.01)


def test_pythonocc_gives_no_triangle_without_the_2d_curves(occ_backend):
    from ada.occ.meshing import tessellate_default

    assert len(tessellate_default(occ_backend.deserialize_brep(_brep(MISSING))).faces) == 0


def test_a_sound_plate_is_drawn_curved(face_of):
    area, failures = _drawn(_plate(face_of(SOUND)))
    assert area == pytest.approx(PLATE_AREA, rel=0.01)
    assert failures == []


def test_a_plate_whose_boundary_runs_back_is_drawn_whole_or_told(pinned_backend, face_of):
    assert _mesh_area(pinned_backend.tessellate(face_of(RUNS_BACK))) < 0.9 * FACE_AREA
    area, failures = _drawn(_plate(face_of(RUNS_BACK)))
    if _is_occ(pinned_backend):
        assert area == pytest.approx(PLATE_AREA, rel=0.01)
        assert failures == []
        return
    # Flat, between the corners: the curve is lost, so it is told.
    assert area == pytest.approx(2 * CHORD * HEIGHT + 2 * (HEIGHT + CHORD) * THICKNESS, rel=1e-5)
    (failure,) = failures
    assert (failure.name, failure.stage) == ("plate", "tessellate")
    assert "runs back on itself" in failure.error and "face_over_parameter_box" in failure.error


@pytest.mark.parametrize("outcome", ["too large", "raises"])
def test_a_plate_that_cannot_be_rebuilt_is_told(pinned_backend, face_of, monkeypatch, outcome):
    def rebuilt(self, face, thickness):
        if outcome == "raises":
            raise RuntimeError("no such face")
        return self.make_box(10.0, 10.0, 10.0)

    monkeypatch.setattr(type(pinned_backend), "face_over_parameter_box", rebuilt)
    area, failures = _drawn(_plate(face_of(RUNS_BACK)))
    assert area == pytest.approx(2 * CHORD * HEIGHT + 2 * (HEIGHT + CHORD) * THICKNESS, rel=1e-5)
    (failure,) = failures
    assert ("no such face" if outcome == "raises" else "600 m^2") in failure.error


def test_the_face_over_its_parameter_box(pinned_backend, face_of):
    if not _is_occ(pinned_backend):
        with pytest.raises(NotImplementedError, match="surface and its parameter bounds"):
            pinned_backend.face_over_parameter_box(face_of(RUNS_BACK), THICKNESS)
        return
    bare = pinned_backend.face_over_parameter_box(face_of(RUNS_BACK))
    solid = pinned_backend.face_over_parameter_box(face_of(RUNS_BACK), THICKNESS)
    assert pinned_backend.area(bare) == pytest.approx(FACE_AREA, rel=1e-6)
    assert pinned_backend.area(solid) == pytest.approx(PLATE_AREA, rel=1e-6)
    with pytest.raises(RuntimeError, match="no face"):
        pinned_backend.face_over_parameter_box(pinned_backend.edges(bare)[0])
