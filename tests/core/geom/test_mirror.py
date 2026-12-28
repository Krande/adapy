"""The mirror image of a geometry tree in its local xz-plane: the CAD kernel's own reflection of the solid."""

import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.api.curves import CurveOpen3d
from ada.cad import active_backend
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.mirror import (
    MIRROR,
    MirrorNotSupported,
    mirror_geometry,
    mirror_item,
    right_handed,
)
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point

ANGLE = "HP140x8"  # not its own mirror image in any axis
CORNERS = [(0, 0), (0.3, 0), (0.3, 0.1), (0.1, 0.1), (0.1, 0.4), (0, 0.4)]
TILTED = Axis2Placement3D(Point(0.1, 0.2, 0.3), Direction(0, 0.6, 0.8), Direction(1, 0, 0))


def _l_profile() -> su.ArbitraryProfileDef:
    points = [Point(*c) for c in CORNERS]
    segments = [cu.Edge(a, b) for a, b in zip(points, points[1:] + points[:1])]
    return su.ArbitraryProfileDef(su.ProfileType.AREA, cu.IndexedPolyCurve(segments), [])


def _cut(obj, *primitives):
    for primitive in primitives:
        obj.add_boolean(primitive)
    return obj


GEOMETRIES = {
    "angle": lambda: ada.Beam("b", (0, 0, 0), (1, 0.4, 0.2), ANGLE).solid_geom(),
    "i_section": lambda: ada.Beam("b", (0, 0, 0), (1, 0.4, 0.2), "IPE300").solid_geom(),
    "tee": lambda: ada.Beam("b", (0, 0, 0), (1, 0.4, 0.2), "TG650x300x25x40").solid_geom(),
    "tapered": lambda: ada.BeamTapered("b", (0, 0, 0), (2, 0.3, 0), "IPE600", "IPE300").solid_geom(),
    "revolved": lambda: ada.BeamRevolve(
        "b", ada.CurveRevolve((0, 0, 0), (1, 1, 0), radius=1.0, rot_axis=(0, 0, 1)), ANGLE
    ).solid_geom(),
    "swept": lambda: ada.BeamSweep(
        "b", curve=CurveOpen3d([(0, 0, 0), (1, 0, 0, 0.4), (1, 1, 0)]), sec=ANGLE
    ).solid_geom(),
    "plate": lambda: ada.Plate("p", [(0, 0), (1.1, 0, 0.2), (1.0, 0.8), (0, 0.5)], 0.02).solid_geom(),
    "cuts": lambda: _cut(
        ada.Beam("b", (0, 0, 0), (2, 0, 0), ANGLE),
        ada.BoolHalfSpace((1.5, 0, 0), (1, 0, 1)),
        ada.PrimExtrude("h", [(0, 0), (0.3, 0), (0.1, 0.1)], 0.5, (0, 1, 0), (0.4, -0.2, -0.05), (1, 0, 0)),
    ).solid_geom(),
    "box": lambda: Geometry("g", so.Box(TILTED, 1.0, 0.5, 0.3), None),
    "cone": lambda: ada.PrimCone("c", (0, 0.1, 0.2), (1, 0.6, 0.5), 0.2).solid_geom(),
    "revolution": lambda: Geometry(
        "g",
        so.RevolvedAreaSolid(
            _l_profile(), TILTED, Axis1Placement(Point(-0.3, 0.2, 0.3), Direction(0, 0.8, -0.6)), 120.0
        ),
        None,
    ),
}


def _facts(shape):
    backend = active_backend()
    points = np.asarray(backend.tessellate(shape, 0.001).positions, dtype=float).reshape(-1, 3)
    return backend.volume(shape), np.asarray(backend.center_of_mass(shape)), points.min(axis=0), points.max(axis=0)


@pytest.mark.parametrize("keep_profile", [False, True])
@pytest.mark.parametrize("name", GEOMETRIES)
def test_a_mirrored_solid_is_the_reflection_of_the_solid(name, keep_profile):
    geometry = GEOMETRIES[name]()
    backend = active_backend()
    volume, centre, low, high = _facts(backend.build(geometry))

    mirrored = mirror_geometry(geometry, keep_profile)

    assert type(mirrored.geometry) is type(geometry.geometry)
    new_volume, new_centre, new_low, new_high = _facts(backend.build(mirrored))
    assert new_volume == pytest.approx(volume, rel=1e-6)
    assert new_centre == pytest.approx(centre * (1, -1, 1), abs=1e-5)
    # y runs the other way: the lowest is the opposite of the highest
    assert new_low == pytest.approx((low[0], -high[1], low[2]), abs=2e-3)
    assert new_high == pytest.approx((high[0], -low[1], high[2]), abs=2e-3)


def test_a_kept_profile_that_is_not_its_own_mirror_image_is_swept_from_the_other_end():
    solid = so.ExtrudedAreaSolid(_l_profile(), Axis2Placement3D(Point(0, 0, 0)), 2.0, Direction(0, 0, 1))

    kept = mirror_item(solid, keep_profile=True)

    assert kept.swept_area is solid.swept_area
    assert tuple(kept.position.location) == (0, 0, 2)
    assert tuple(kept.position.axis) == (0, 0, -1)
    assert tuple(kept.position.ref_direction) == (1, 0, 0)
    assert tuple(kept.extruded_direction) == (0, 0, 1)
    assert kept.depth == 2.0

    mapped = mirror_item(solid)
    assert tuple(mapped.position.location) == (0, 0, 0)
    assert tuple(mapped.position.ref_direction) == (-1, 0, 0)
    xs = [p[0] for p in mapped.swept_area.outer_curve.get_points()]
    assert (min(xs), max(xs)) == (-0.3, 0.0)


def test_mirroring_twice_gives_the_same_edges_shared_by_the_same_faces():
    a, b = Point(1, 2, 0), Point(3, 2, 0)
    edge = cu.EdgeCurve(a, b, cu.Line(a, Direction(1, 0, 0)), True)
    plane = su.Plane(Axis2Placement3D(Point(0, 2, 0)))

    def face(orientation):
        ends = (a, b) if orientation else (b, a)
        loop = cu.EdgeLoop([cu.OrientedEdge(*ends, edge, orientation, t_start=0.0, t_end=2.0)])
        return su.AdvancedFace([su.FaceBound(loop, True)], plane, True)

    shell = su.ClosedShell([face(True), face(False)])
    mirrored = mirror_item(shell)
    first, second = (f.bounds[0].bound.edge_list[0] for f in mirrored.cfs_faces)

    assert first.edge_element is second.edge_element
    assert tuple(first.edge_element.start) == (1, -2, 0)
    # Each loop runs the other way
    assert (first.orientation, tuple(first.start), first.t_start) == (False, (3, -2, 0), 2.0)
    again = mirror_item(mirrored).cfs_faces[0].bounds[0].bound.edge_list[0]
    assert (again.orientation, tuple(again.start), tuple(again.end)) == (True, (1, 2, 0), (3, 2, 0))


def test_an_unknown_kind_is_refused_by_name():
    with pytest.raises(MirrorNotSupported, match="object"):
        mirror_item(object())


def test_right_handed_changes_a_left_handed_matrix_only():
    turned = np.array([[0.0, -1, 0, 1], [1, 0, 0, 2], [0, 0, 1, 3], [0, 0, 0, 1]])
    assert right_handed(turned) is turned
    flipped = np.diag([-1.0, 1, 1, 1])
    assert np.array_equal(right_handed(flipped), np.diag([-1.0, -1, 1, 1]))
    assert np.array_equal(right_handed(flipped) @ MIRROR, flipped)
