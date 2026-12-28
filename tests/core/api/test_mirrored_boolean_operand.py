"""A boolean's primitive in a placement of its own cuts where that placement puts it."""

import numpy as np
import pytest

import ada
from ada.cad import active_backend


def test_a_mirrored_wedge_cuts_its_own_side():
    box = ada.PrimBox("s", (0, 0, 0), (1, 1, 1))
    # A right triangle of 0.6 x 0.6 with its corner in the origin, mirrored to x 1..0.4
    mirrored = ada.Placement((1, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1))
    box.add_boolean(
        ada.PrimExtrude("h", [(0, 0), (0.6, 0), (0, 0.6)], 1, (0, 0, 1), (0, 0, 0), (1, 0, 0), placement=mirrored)
    )
    backend = active_backend()
    solid = box.solid_occ()

    assert backend.volume(solid) == pytest.approx(1 - 0.18, abs=1e-6)
    x, y = (0.5 - 0.18 * (1 - 0.2)) / 0.82, (0.5 - 0.18 * 0.2) / 0.82
    assert tuple(backend.center_of_mass(solid)) == pytest.approx((x, y, 0.5), abs=1e-6)


BAR = [(0, 0), (0.2, 0), (0.2, 0.1), (0, 0.3)]
PRIMITIVES = {
    "box": lambda: ada.PrimBox("h", (0, 0, 0), (0.2, 0.3, 0.4)),
    "cylinder": lambda: ada.PrimCyl("h", (0, 0, 0), (0.1, 0.2, 0.5), 0.1),
    "cone": lambda: ada.PrimCone("h", (0, 0, 0), (0.1, 0.2, 0.5), 0.1),
    "sphere": lambda: ada.PrimSphere("h", (0.3, 0.2, 0.1), 0.2),
    "extrusion": lambda: ada.PrimExtrude("h", [(0, 0), (0.6, 0), (0, 0.6)], 1, (0, 0, 1), (0, 0, 0), (1, 0, 0)),
    "revolution": lambda: ada.PrimRevolve(
        "h", [(0.2, 0), (0.5, 0), (0.2, 0.3)], 120, origin=(0, 0, 0), xdir=(1, 0, 0), normal=(0, 0, 1)
    ),
    "sweep": lambda: ada.PrimSweep("h", [(0, 0, 0), (1, 0, 0, 0.4), (1, 1, 0)], BAR),
}
PLACEMENTS = {
    "moved": lambda: ada.Placement((1, 0, 0)),
    "turned": lambda: ada.Placement((1, 0, 0), xdir=(0, 1, 0), ydir=(0, 0, 1), zdir=(1, 0, 0)),
    "mirrored": lambda: ada.Placement((1, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1)),
}


def _hole(primitive) -> tuple[float, np.ndarray]:
    """The volume and the centre of mass of what the primitive takes from a cube of 6 x 6 x 6 about the origin"""
    box = ada.PrimBox("s", (-3, -3, -3), (3, 3, 3))
    box.add_boolean(primitive)
    solid = box.solid_occ()
    left = active_backend().volume(solid)
    return 216 - left, -np.asarray(active_backend().center_of_mass(solid)) * left / (216 - left)


@pytest.mark.parametrize("where", PLACEMENTS)
@pytest.mark.parametrize("name", PRIMITIVES)
def test_a_primitive_with_a_placement_of_its_own_cuts_where_it_is(name, where):
    backend = active_backend()
    alone = PRIMITIVES[name]()
    solid, matrix = alone.solid_occ(), PLACEMENTS[where]().get_matrix4x4()
    centre = (matrix @ np.append(backend.center_of_mass(solid), 1.0))[:3]

    primitive = PRIMITIVES[name]()
    primitive.placement = PLACEMENTS[where]()
    volume, middle = _hole(primitive)

    assert volume == pytest.approx(backend.volume(solid), abs=1e-6)
    assert middle == pytest.approx(centre, abs=1e-4)


def test_the_hole_of_a_revolution_by_hand():
    primitive = PRIMITIVES["revolution"]()
    primitive.placement = PLACEMENTS["moved"]()

    # A triangle of 0.045 m2 with its centre of area 0.3 from the axis, a third of a turn (Pappus)
    assert _hole(primitive)[0] == pytest.approx(0.045 * 0.3 * 2 * np.pi / 3, abs=1e-6)


def test_a_half_space_with_a_placement_of_its_own():
    box = ada.PrimBox("s", (0, 0, 0), (1, 1, 1))
    box.add_boolean(ada.BoolHalfSpace((0.3, 0, 0), (1, 0, 0), placement=ada.Placement((0.4, 0, 0))))

    assert active_backend().volume(box.solid_occ()) == pytest.approx(0.7, abs=1e-6)
