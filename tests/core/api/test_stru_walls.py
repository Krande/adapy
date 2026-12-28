import logging

import ifcopenshell.validate
import numpy as np
import pytest

from ada import Assembly, Part, Placement, Wall
from ada.cad import active_backend
from ada.param_models.basic_structural_components import Door, Window


def test_wall_simple():
    points = [(0, 0, 0), (5, 0, 0), (5, 5, 0)]
    w = Wall("MyWall", points, 3, 0.15, offset="LEFT")
    wi = Window("MyWindow1", 1.5, 1, 0.15)
    wi2 = Window("MyWindow2", 2, 1, 0.15)
    door = Door("Door1", 1.5, 2, 0.2)
    w.add_insert(wi, 0, 1, 1.2)
    w.add_insert(wi2, 1, 1, 1.2)
    w.add_insert(door, 0, 3.25, 0)

    a = Assembly("MyAssembly")
    p = Part("MyPart")
    a.add_part(p)
    p.add_wall(w)
    f = a.to_ifc(file_obj_only=True)
    ifcopenshell.validate.validate(f, logging)


def test_a_wall_is_in_the_placement_of_its_part():
    p = Part("p", placement=Placement((1, 2, 3)))
    w = p.add_wall(Wall("w", [(0, 0, 0), (5, 0, 0)], 3, 0.15, placement=Placement((0, 0, 4))))

    assert w.world_matrix()[:3, 3].tolist() == [1, 2, 7]


@pytest.mark.parametrize(
    "points, low, high, volume",
    [
        ([(3, 1, 0), (8, 1, 0)], (3, 0.9, 0), (8, 1.1, 3), 3.0),
        ([(3, 5, 0), (3, 1, 0)], (2.9, 1, 0), (3.1, 5, 3), 2.4),
        # Turning left at (5, 0), and right at (3, 4): each leg to the middle of the corner
        ([(0, 0, 0), (5, 0, 0), (5, 5, 0)], (0, -0.1, 0), (5.1, 5, 3), 6.0),
        ([(3, 1, 0), (3, 4, 0), (8, 4, 0)], (2.9, 1, 0), (8, 4.1, 3), 4.8),
    ],
)
def test_the_solid_of_a_wall_stands_where_its_points_are(points, low, high, volume):
    backend = active_backend()
    solid = Wall("w", points, 3, 0.2).solid_occ()
    corners = np.asarray(backend.tessellate(solid, 0.01).positions, dtype=float).reshape(-1, 3)

    assert corners.min(axis=0) == pytest.approx(low, abs=1e-5)
    assert corners.max(axis=0) == pytest.approx(high, abs=1e-5)
    assert backend.volume(solid) == pytest.approx(volume, abs=1e-6)
