"""A plate's area, centre of gravity, copy and unit change count its fillets and arcs as arcs."""

import math

import pytest

from ada import ArcSegment, LineSegment, Plate
from ada.cad import active_backend


def _rounded(at=(0.0, 0.0)):
    x, y = at
    return Plate(
        "pl",
        [(x, y), (x + 2, y), (x + 2, y + 1, 0.6), (x, y + 1)],
        0.01,
        origin=(0, 0, 0),
        xdir=(1, 0, 0),
        normal=(0, 0, 1),
    )


def _concave():
    """A unit square with a quarter disc cut out of a corner, and a shallow arc on top."""
    p = [(0, 0, 0), (1, 0, 0), (1, 0.6, 0), (0.6, 1, 0), (0, 1, 0)]
    c = 1 - 0.4 * math.sqrt(0.5)
    arcs = {2: (c, c, 0), 3: (0.3, 1.05, 0)}
    segments = [
        ArcSegment(a, b, midpoint=arcs[i]) if i in arcs else LineSegment(a, b)
        for i, (a, b) in enumerate(zip(p, p[1:] + p[:1]))
    ]
    return Plate.from_segments("arc", segments, 0.01)


def _solid(plate):
    backend = active_backend()
    shape = plate.solid_occ()
    return backend.volume(shape), backend.center_of_mass(shape)


@pytest.mark.parametrize("make", [_rounded, _concave, lambda: _rounded((3000.0, -5000.0))])
def test_area_and_centre_of_gravity_are_the_solids(make):
    plate = make()
    volume, centre = _solid(plate)
    assert plate.get_volume() == pytest.approx(abs(volume), rel=1e-6)
    assert tuple(plate.get_cog())[:2] == pytest.approx(tuple(centre)[:2], abs=1e-6)


def test_the_rounded_corner_is_the_quarter_circle():
    assert _rounded().poly.get_area() == pytest.approx(2.0 - 0.36 * (1 - math.pi / 4), rel=1e-9)


def test_a_copy_and_a_unit_change_keep_the_fillet():
    plate = _rounded()
    area = plate.poly.get_area()
    assert plate.copy_to("copy").poly.get_area() == pytest.approx(area, rel=1e-9)
    plate.units = "mm"
    assert plate.poly.get_area() == pytest.approx(area * 1e6, rel=1e-9)
    assert sum(isinstance(s, ArcSegment) for s in plate.poly.segments) == 1
