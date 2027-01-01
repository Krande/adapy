"""A faceted B-rep with a face that has holes: the rim of an open container, or the ends of a tube."""

import numpy as np
import pytest

from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point


def _square(half, z):
    return [(-half, -half, z), (half, -half, z), (half, half, z), (-half, half, z)]


def _walls(low, high, outward):
    """Two triangles a side between two rings"""
    faces = []
    for i in range(len(low)):
        j = (i + 1) % len(low)
        for loop in ([low[i], low[j], high[j]], [low[i], high[j], high[i]]):
            faces.append([loop if outward else loop[::-1]])
    return faces


def _solid(name, faces) -> Geometry:
    def face(loops):
        bounds = [geo_su.FaceBound(geo_cu.PolyLoop([Point(*p) for p in loop]), True) for loop in loops]
        return geo_su.Face(bounds)

    return Geometry(name, geo_so.FacetedBrep(geo_su.ClosedShell([face(loops) for loops in faces])))


def _frustum(a, b, h):
    """Between a square of 2a and one of 2b"""
    return 4 * h * (a * a + a * b + b * b) / 3


@pytest.mark.parametrize("hole_turned", [False, True])
def test_an_open_container_is_not_filled(pinned_backend, hole_turned):
    top, bottom, inner_top, inner_bottom = _square(1.0, 0), _square(0.7, -0.5), _square(0.9, 0), _square(0.6, -0.4)
    rim = [top, inner_top if hole_turned else inner_top[::-1]]
    faces = _walls(bottom, top, True) + _walls(inner_bottom, inner_top, False)
    faces += [rim, [bottom[::-1]], [inner_bottom]]

    shape = pinned_backend.build(_solid("container", faces))

    assert pinned_backend.volume(shape) == pytest.approx(_frustum(1.0, 0.7, 0.5) - _frustum(0.9, 0.6, 0.4), rel=1e-6)
    assert len(pinned_backend.solids(shape)) == 1
    assert np.asarray(pinned_backend.bbox(shape)) == pytest.approx([-1, -1, -0.5, 1, 1, 0], abs=1e-6)


def test_a_block_with_two_holes_through_it(pinned_backend):
    def moved(loop, dx):
        return [(x + dx, y, z) for x, y, z in loop]

    top, bottom = _square(1.0, 1.0), _square(1.0, 0.0)
    faces = _walls(bottom, top, True)
    above, below = [top], [bottom[::-1]]
    for dx in (-0.5, 0.5):
        low, high = moved(_square(0.2, 0.0), dx), moved(_square(0.2, 1.0), dx)
        faces += _walls(low, high, False)
        above.append(high[::-1])
        below.append(low)

    shape = pinned_backend.build(_solid("block", [*faces, above, below]))

    assert pinned_backend.volume(shape) == pytest.approx(4.0 - 2 * 0.16, rel=1e-6)
    assert len(pinned_backend.solids(shape)) == 1


def _tube(hole_top, hole_bottom, top=None):
    """A block of 2 x 2 x 1 with a hole through it; ``hole_top`` and ``hole_bottom`` run the same way"""
    top, bottom = top or _square(1.0, 1.0), _square(1.0, 0.0)
    return [
        *_walls(bottom, top, True),
        *_walls(hole_bottom, hole_top, False),
        [top, hole_top[::-1]],
        [bottom[::-1], hole_bottom],
    ]


def _one_valid_solid(backend, faces, volume, rel=1e-6):
    shape = backend.build(_solid("block", faces))
    assert backend.volume(shape) == pytest.approx(volume, rel=rel)
    assert len(backend.solids(shape)) == 1
    assert backend.is_valid(shape)


def test_the_outline_need_not_be_the_first_bound(pinned_backend):
    faces = _tube(_square(0.3, 1.0), _square(0.3, 0.0))
    _one_valid_solid(pinned_backend, [loops[::-1] for loops in faces], 3.64)


def test_loops_that_repeat_their_first_point(pinned_backend):
    faces = _tube(_square(0.3, 1.0), _square(0.3, 0.0))
    closed = [[[*loop, loop[0]] for loop in loops] if len(loops) > 1 else loops for loops in faces]
    _one_valid_solid(pinned_backend, closed, 3.64)


@pytest.mark.parametrize(
    "hole",
    [
        pytest.param([(0, 0, 1), (0.5, 0, 1), (0.2, 0, 1)], id="on a line"),
        pytest.param([(0, 0, 1), (0.5, 0, 1)], id="two points"),
        pytest.param([(0, 0, 1)] * 3, id="one point"),
        pytest.param([(0, 0, 1), (0.5, 0, 1), (0.5, 1e-9, 1)], id="a sliver"),
    ],
)
def test_a_hole_without_area_takes_nothing_away(pinned_backend, hole):
    top, bottom = _square(1.0, 1.0), _square(1.0, 0.0)
    _one_valid_solid(pinned_backend, [*_walls(bottom, top, True), [top, hole], [bottom[::-1]]], 4.0)


def test_a_hole_that_touches_the_outline_in_a_point(pinned_backend):
    def ring(loop, z):
        return [(x, y, z) for x, y in loop]

    outline = [(-1, -1), (1, -1), (1, 0), (1, 1), (-1, 1)]
    hole = [(1, 0), (0.5, 0.5), (0, 0), (0.5, -0.5)]
    top, bottom, hole_top, hole_bottom = ring(outline, 1), ring(outline, 0), ring(hole, 1), ring(hole, 0)
    faces = _walls(bottom, top, True) + _walls(hole_bottom, hole_top, False)
    _one_valid_solid(pinned_backend, [*faces, [top, hole_top[::-1]], [bottom[::-1], hole_bottom]], 3.5)


@pytest.mark.parametrize("dy", [0.0, -0.7], ids=["a side", "a corner"])
def test_a_hole_along_the_outline_is_a_notch(pinned_backend, dy):
    """Two walls lie on each other there, which sewing whole edges makes an invalid solid of"""

    def moved(z):
        return [(x - 0.7, y + dy, z) for x, y, z in _square(0.3, z)]

    _one_valid_solid(pinned_backend, _tube(moved(1.0), moved(0.0)), 3.64)


@pytest.mark.parametrize("off", [1e-6, 1e-5, 1e-3])
@pytest.mark.parametrize("bent", ["outline", "hole"])
def test_a_face_with_a_hole_that_is_not_quite_flat(pinned_backend, bent, off):
    top, hole = _square(1.0, 1.0), _square(0.3, 1.0)
    ring = top if bent == "outline" else hole
    ring[2] = (*ring[2][:2], 1.0 + off)
    # What the corner adds depends on how the bent face is filled: less than a prism of its height
    _one_valid_solid(pinned_backend, _tube(hole, _square(0.3, 0.0), top), 3.64, rel=2 * off)


def test_polygon_faces_that_state_their_plane(pinned_backend):
    """As the native IFC reader gives a faceted B-rep: FaceSurface on a Plane, its bounds still PolyLoops"""
    faces = []
    for loops in _tube(_square(0.3, 1.0), _square(0.3, 0.0)):
        points = np.array(loops[0], dtype=float)
        normal = np.cross(points[1] - points[0], points[2] - points[1])
        place = Axis2Placement3D(Point(*points[0]), Direction(*normal), Direction(*(points[1] - points[0])))
        bounds = [geo_su.FaceBound(geo_cu.PolyLoop([Point(*p) for p in loop]), True) for loop in loops]
        faces.append(geo_su.FaceSurface(bounds, geo_su.Plane(place), True))

    shape = pinned_backend.build(Geometry("block", geo_so.FacetedBrep(geo_su.ClosedShell(faces))))

    assert pinned_backend.volume(shape) == pytest.approx(3.64, rel=1e-6)
    assert len(pinned_backend.solids(shape)) == 1
