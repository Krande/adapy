import pytest

from ada.api.primitives.box import PrimBox
from ada.api.transforms import Placement
from ada.base.units import Units
from ada.geom.points import Point


@pytest.fixture
def simple_box():
    """Create a simple box for testing"""
    return PrimBox("test_box", (0, 0, 0), (1, 1, 1))


def test_primbox_creation_with_tuples():
    """Test PrimBox creation with tuple coordinates"""
    box = PrimBox("test_box", (0, 0, 0), (1, 2, 3))

    assert box.name == "test_box"
    assert isinstance(box.p1, Point)
    assert isinstance(box.p2, Point)
    assert box.p1.x == 0 and box.p1.y == 0 and box.p1.z == 0
    assert box.p2.x == 1 and box.p2.y == 2 and box.p2.z == 3


def test_primbox_creation_with_origin():
    """Test PrimBox creation with origin"""
    origin = Point(1, 1, 1)
    box = PrimBox("test_box", (0, 0, 0), (1, 1, 1), origin=origin)

    assert box.placement.origin.is_equal(origin)


def test_primbox_creation_with_placement():
    """Test PrimBox creation with placement"""
    placement = Placement(origin=Point(1, 1, 1))
    box = PrimBox("test_box", (0, 0, 0), (1, 1, 1), placement=placement)

    assert box.placement == placement


def test_primbox_creation_with_origin_and_placement():
    """Test PrimBox creation with both origin and placement"""
    origin = Point(2, 2, 2)
    placement = Placement(origin=Point(1, 1, 1))
    box = PrimBox("test_box", (0, 0, 0), (1, 1, 1), origin=origin, placement=placement)

    # Origin should override placement origin
    assert box.placement.origin.is_equal(origin)

    # Material might be created as string or Material object depending on implementation


def test_solid_geom(simple_box):
    """Test solid_geom method"""
    geom = simple_box.solid_geom()

    assert geom is not None
    assert geom.id == simple_box.guid


def test_get_bottom_points(simple_box):
    """Test get_bottom_points method"""
    points = simple_box.get_bottom_points()

    assert len(points) == 4
    assert all(isinstance(p, Point) for p in points)
    # All bottom points should have the same z-coordinate (minimum z)
    z_coords = [p.z for p in points]
    assert all(z == z_coords[0] for z in z_coords)


def test_from_p_and_dims():
    """Test from_p_and_dims static method"""
    box = PrimBox.from_p_and_dims("test_box", (1, 2, 3), 2, 3, 4)

    assert box.name == "test_box"
    assert box.p1.x == 1 and box.p1.y == 2 and box.p1.z == 3
    assert box.p2.x == 3 and box.p2.y == 5 and box.p2.z == 7


def test_units_property_setter_units_object(simple_box):
    """Test units property setter with Units object"""
    new_units = Units.from_str("mm")
    simple_box.units = new_units
    assert simple_box.units == new_units


def test_units_property_setter_same_units(simple_box):
    """Test units property setter with same units (no change)"""
    current_units = simple_box.units
    # Set to same units - should not raise error
    simple_box.units = current_units
    assert simple_box.units == current_units


def test_copy_to_with_point_position(simple_box):
    """Test copy_to method with Point position"""
    new_position = Point(1, 2, 3)
    copied_box = simple_box.copy_to(position=new_position)

    assert copied_box.placement.origin.is_equal(new_position)


def test_copy_to_with_rotation(simple_box):
    """Test copy_to method with rotation"""
    rotation_axis = [0, 0, 1]  # Z-axis
    rotation_angle = 90  # degrees

    copied_box = simple_box.copy_to(rotation_axis=rotation_axis, rotation_angle=rotation_angle)

    # The box should be rotated (placement should be different)
    assert copied_box.placement != simple_box.placement


def test_copy_to_with_all_params(simple_box):
    """Test copy_to method with all parameters"""
    copied_box = simple_box.copy_to(name="rotated_box", position=[1, 2, 3], rotation_axis=[0, 0, 1], rotation_angle=45)

    assert copied_box.name == "rotated_box"
    assert copied_box.placement.origin.x == 1
    assert copied_box.placement.origin.y == 2
    assert copied_box.placement.origin.z == 3


def test_copy_to_rotation_without_axis(simple_box):
    """Test copy_to method with rotation angle but no axis"""
    # Should not rotate if only angle is provided
    copied_box = simple_box.copy_to(rotation_angle=45)

    assert copied_box.placement == simple_box.placement


def test_copy_to_rotation_without_angle(simple_box):
    """Test copy_to method with rotation axis but no angle"""
    # Should not rotate if only axis is provided
    copied_box = simple_box.copy_to(rotation_axis=[0, 0, 1])

    assert copied_box.placement == simple_box.placement


def test_repr(simple_box):
    """Test __repr__ method"""
    repr_str = repr(simple_box)

    assert "PrimBox" in repr_str
    assert "test_box" in repr_str
    assert "[0" in repr_str  # Part of p1 coordinates
    assert "[1" in repr_str  # Part of p2 coordinates
