"""A geometry tree carried by a rotation and a translation: the CAD kernel's own transform of the solid."""

import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.api.curves import CurveOpen3d
from ada.cad import active_backend
from ada.geom import Geometry
from ada.geom.booleans import BooleanOperation, BoolOpEnum
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point
from ada.geom.rigid import move_geometry


def _matrix(x, y, z, origin):
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, y, z, origin
    return m


MATRICES = {
    "moved": _matrix((1, 0, 0), (0, 1, 0), (0, 0, 1), (1, 2, 3)),
    "turned": _matrix((0, 1, 0), (0, 0, 1), (1, 0, 0), (1, 2, 3)),
    "skewed": _matrix((0.6, 0.8, 0), (-0.8, 0.6, 0), (0, 0, 1), (-1, 0, 0.5)),
    "mirrored": _matrix((0, 1, 0), (1, 0, 0), (0, 0, 1), (1, 2, 3)),
}
SQUARE = [(0, 0, 0), (0.4, 0, 0), (0.4, 0.3, 0), (0, 0.3, 0)]


def _faceted():
    bottom = [Point(*p) for p in SQUARE]
    top = [Point(x, y, 0.2) for x, y, _ in SQUARE]
    loops = [bottom[::-1], top] + [[bottom[i], bottom[i - 3], top[i - 3], top[i]] for i in range(4)]
    return so.FacetedBrep(su.ClosedShell([su.Face([su.FaceBound(cu.PolyLoop(loop), True)]) for loop in loops]))


def _swept(precomputed: bool):
    geometry = ada.BeamSweep("b", curve=CurveOpen3d([(0, 0, 0), (1, 0, 0, 0.4), (1, 1, 0)]), sec="HP140x8").solid_geom()
    assert (geometry.geometry.precomputed_frames is not None) or not precomputed
    return geometry


def _tilted_box():
    position = Axis2Placement3D(Point(0.1, 0.2, 0.3), Direction(0, 0.6, 0.8), Direction(1, 0, 0))
    return Geometry("g", so.Box(position, 1.0, 0.5, 0.3))


def _cut_box():
    geometry = _tilted_box()
    half_space = su.HalfSpaceSolid(su.Plane(Axis2Placement3D(Point(0.7, 0, 0), Direction(1, 0, 0), Direction(0, 1, 0))))
    geometry.bool_operations = [BooleanOperation(Geometry("h", half_space), BoolOpEnum.DIFFERENCE)]
    return geometry


GEOMETRIES = {
    "extrusion": lambda: ada.Beam("b", (0, 0, 0), (1, 0.4, 0.2), "HP140x8").solid_geom(),
    "tapered": lambda: ada.BeamTapered("b", (0, 0, 0), (2, 0.3, 0), "IPE600", "IPE300").solid_geom(),
    "revolution": lambda: ada.BeamRevolve(
        "b", ada.CurveRevolve((0, 0, 0), (1, 1, 0), radius=1.0, rot_axis=(0, 0, 1)), "HP140x8"
    ).solid_geom(),
    "frames": lambda: _swept(True),
    "placed_profile": lambda: ada.PrimSweep(
        "s", [(0, 0, 0), (1, 0, 0, 0.4), (1, 1, 0)], [(0, 0), (0.2, 0), (0.2, 0.1), (0, 0.3)]
    ).solid_geom(),
    "sphere": lambda: ada.PrimSphere("s", (0.1, 0.5, 0.7), 0.3).solid_geom(),
    "torus": lambda: Geometry("g", so.Torus(Axis1Placement(Point(0.1, 0, 0), Direction(0, 1, 0)), 0.5, 0.1)),
    "cone": lambda: ada.PrimCone("c", (0, 0.1, 0.2), (1, 0.6, 0.5), 0.2).solid_geom(),
    "box": _tilted_box,
    "facets": lambda: Geometry("g", _faceted()),
    "cut": _cut_box,
}


@pytest.mark.parametrize("where", MATRICES)
@pytest.mark.parametrize("name", GEOMETRIES)
def test_a_moved_solid_is_the_solid_moved(name, where):
    geometry, matrix = GEOMETRIES[name](), MATRICES[where]
    backend = active_backend()
    solid = backend.build(geometry)
    volume, centre = backend.volume(solid), np.append(backend.center_of_mass(solid), 1.0)

    moved = move_geometry(geometry, matrix)

    assert type(moved.geometry) is type(geometry.geometry)
    solid = backend.build(moved)
    assert backend.volume(solid) == pytest.approx(volume, rel=1e-6)
    assert tuple(backend.center_of_mass(solid)) == pytest.approx(tuple((matrix @ centre)[:3]), abs=1e-5)


def test_the_path_of_a_disk_moves():
    disk = Geometry("g", so.SweptDiskSolid(cu.PolyLine([Point(0, 0, 0), Point(1, 0.5, 0)]), 0.1))

    moved = move_geometry(disk, MATRICES["turned"]).geometry

    assert [tuple(p) for p in moved.directrix.points] == [(1, 2, 3), (1, 3, 3.5)]
    assert moved.radius == 0.1


def test_what_is_stated_in_a_frame_of_its_own_stays():
    solid = ada.PrimExtrude("s", [(0, 0), (1, 0), (0, 1)], 1, (0, 0, 1), (0, 0, 0), (1, 0, 0)).solid_geom()

    moved = move_geometry(solid, MATRICES["turned"])

    assert moved.geometry.swept_area is solid.geometry.swept_area
    assert tuple(moved.geometry.extruded_direction) == tuple(solid.geometry.extruded_direction)
    assert tuple(moved.geometry.position.location) == (1, 2, 3)
    assert tuple(solid.geometry.position.location) == (0, 0, 0)  # the given one is not changed


def test_faces_keep_the_edge_they_share_and_a_mesh_its_triangles():
    a, b = Point(1, 2, 0), Point(3, 2, 0)
    edge = cu.EdgeCurve(a, b, cu.Line(a, Direction(1, 0, 0)), True)
    plane = su.Plane(Axis2Placement3D(Point(0, 2, 0)))

    def face(start, end, orientation):
        loop = cu.EdgeLoop([cu.OrientedEdge(start, end, edge, orientation)])
        return su.AdvancedFace([su.FaceBound(loop, True)], plane, True)

    shell = Geometry("g", so.AdvancedBrep(su.ClosedShell([face(a, b, True), face(b, a, False)])))
    faces = move_geometry(shell, MATRICES["moved"]).geometry.outer.cfs_faces
    first, second = (f.bounds[0].bound.edge_list[0] for f in faces)
    assert first.edge_element is second.edge_element
    assert (tuple(first.start), tuple(first.edge_element.edge_geometry.pnt)) == ((2, 4, 3), (2, 4, 3))

    mesh = su.TriangulatedFaceSet([(0, 0, 0), (1, 0, 0), (0, 1, 0)], [Direction(0, 0, 1)] * 3, [1, 2, 3])
    moved = move_geometry(Geometry("g", mesh), MATRICES["turned"]).geometry
    assert [tuple(p) for p in moved.coordinates] == [(1, 2, 3), (1, 3, 3), (1, 2, 4)]
    assert tuple(moved.normals[0]) == (1, 0, 0)
    assert moved.indices == [1, 2, 3]
