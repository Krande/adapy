"""Members known by their mesh alone, as in a viewer GLB: a short piece of a beam has two ends as the long beam
has, and a plate is told by how thin it is, not by how long."""

from __future__ import annotations

import math

import numpy as np
import pytest

from ada.clash import mesh_contacts
from ada.clash.contact_criteria import mesh_shape
from ada.clash.contacts import mesh_anchors

needs_engine = pytest.mark.skipif(
    not mesh_contacts.available(), reason="needs an adacpp that measures meshes (adacpp.clash.find_convex_contacts)"
)


def _box(length: float, width: float = 0.3, height: float = 0.3, at=(0.0, 0.0, 0.0)) -> np.ndarray:
    """A box of ``length`` along x, from ``at``, centred on it across."""
    corners = [[x, y, z] for x in (0, length) for y in (-width / 2, width / 2) for z in (-height / 2, height / 2)]
    return np.array(corners, dtype=float) + np.asarray(at, dtype=float)


def _standing_on_its_edge(points: np.ndarray, degrees: float) -> np.ndarray:
    """``points`` turned up about y by ``degrees``, its lowest edge in the plane z = 0."""
    c, s = math.cos(math.radians(degrees)), math.sin(math.radians(degrees))
    turned = points @ np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]]).T
    turned[:, 2] -= turned[:, 2].min()
    return turned


PLATE = _box(4, 4, 0.02, at=(-2, 0, -0.01))


@needs_engine
@pytest.mark.parametrize("length", [0.4, 0.5, 0.8, 0.95, 2.0])
def test_a_stub_on_a_plate_by_its_end_edge_is_a_contact_whatever_its_length(length):
    found = mesh_contacts.find_mesh_contacts([PLATE, _standing_on_its_edge(_box(length), 45)])
    assert len(found.contacts) == 1 and found.below_min_width == 0


@needs_engine
def test_two_stubs_side_by_side_along_an_edge_are_still_a_graze():
    found = mesh_contacts.find_mesh_contacts([_box(0.5), _box(0.5, at=(0, 0.3, 0.3))])
    assert found.contacts == () and found.below_min_width == 1


@needs_engine
def test_a_plate_on_its_edge_along_another_is_still_a_graze():
    tilted = _standing_on_its_edge(_box(1.0, 1.0, 0.02), 45)
    found = mesh_contacts.find_mesh_contacts([PLATE, tilted])
    assert found.contacts == () and found.below_min_width == 1


@pytest.mark.parametrize("length", [0.5, 0.95, 3.0])
def test_a_body_has_its_two_ends_and_no_known_wall(length):
    points = _box(length)
    shape = mesh_shape(points)
    assert shape.thickness is None
    assert sorted(x for x, _, _ in shape.ends) == pytest.approx([0.0, length])
    assert [end for _, end in mesh_anchors(points)] == ["start", "end"]


@pytest.mark.parametrize("size", [(1, 1, 0.02), (0.2, 0.15, 0.02), (6, 1, 0.01)])
def test_a_plate_is_told_by_its_thinness_and_has_no_ends(size):
    shape = mesh_shape(_box(*size))
    assert shape.thickness == pytest.approx(size[2]) and shape.ends == ()
    assert [end for _, end in mesh_anchors(_box(*size))] == [None, None]


def test_a_flat_bar_has_ends_and_a_cube_has_none():
    assert len(mesh_shape(_box(1.0, 0.1, 0.01)).ends) == 2
    cube = mesh_shape(_box(0.3))
    # About as long as wide: no axis to have ends on, and not 300 mm thick either.
    assert cube.ends == () and cube.thickness is None
