"""``IfcRevolvedAreaSolid`` read into ``ada.geom``: its angle in the file's plane angle unit and its axis in the
coordinate system of ``Position``, against ``RevolvedAreaSolid``'s degrees and global axis."""

import math

import ifcopenshell
import numpy as np
import pytest

from ada.cad import active_backend
from ada.cadit.ifc.read.geom.geom_reader import import_geometry_from_ifc_geom
from ada.cadit.ifc.write.geom.solids import revolved_area_solid
from ada.geom import Geometry

W, H, R, ANGLE = 0.2, 0.3, 1.0, 1.2  # section width and height, its inner edge's distance to the axis, radians
VOLUME = W * H * (R + W / 2) * ANGLE  # Pappus


def _file(degrees: bool):
    f = ifcopenshell.file(schema="IFC4X3_ADD2")
    unit = f.createIfcSIUnit(None, "PLANEANGLEUNIT", None, "RADIAN")
    if degrees:
        dims = f.createIfcDimensionalExponents(0, 0, 0, 0, 0, 0, 0)
        factor = f.createIfcMeasureWithUnit(f.createIfcPlaneAngleMeasure(math.pi / 180.0), unit)
        unit = f.createIfcConversionBasedUnit(dims, "PLANEANGLEUNIT", "DEGREE", factor)
    length = f.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE")
    f.createIfcProject(ifcopenshell.guid.new(), UnitsInContext=f.createIfcUnitAssignment([length, unit]))
    return f


def _revolve(f, angle, location=(0.0, 0.0, 0.0), axis=(0.0, 0.0, 1.0), ref=(1.0, 0.0, 0.0)):
    """A W x H rectangle revolved about the line x = -R of its own plane, along y."""
    point, direction = f.createIfcCartesianPoint, f.createIfcDirection
    pts = f.createIfcCartesianPointList2D([(0.0, 0.0), (W, 0.0), (W, H), (0.0, H)])
    lines = [f.createIfcLineIndex(ij) for ij in ((1, 2), (2, 3), (3, 4), (4, 1))]
    profile = f.createIfcArbitraryClosedProfileDef("AREA", None, f.createIfcIndexedPolyCurve(pts, lines, False))
    position = f.createIfcAxis2Placement3D(point(location), direction(axis), direction(ref))
    rev_axis = f.createIfcAxis1Placement(point((-R, 0.0, 0.0)), direction((0.0, 1.0, 0.0)))
    return f.createIfcRevolvedAreaSolid(profile, position, rev_axis, angle)


@pytest.mark.parametrize("degrees", [False, True], ids=["radian-file", "degree-file"])
@pytest.mark.parametrize(
    "place",
    [
        {},
        dict(location=(10.0, -4.0, 2.0)),
        dict(location=(10.0, -4.0, 2.0), axis=(1.0, 2.0, 0.5), ref=(0.0, 1.0, 0.0)),
    ],
    ids=["identity", "moved", "moved-and-rotated"],
)
def test_a_revolve_has_its_angle_axis_and_volume(degrees, place):
    f = _file(degrees)
    entity = _revolve(f, math.degrees(ANGLE) if degrees else ANGLE, **place)
    solid = import_geometry_from_ifc_geom(entity)

    assert solid.angle == pytest.approx(math.degrees(ANGLE), rel=1e-12)
    # The axis is a line of the section's plane, R from its origin.
    origin = np.asarray(solid.position.location, dtype=float)
    normal = np.asarray(solid.position.axis, dtype=float)
    along = np.asarray(solid.axis.axis, dtype=float)
    offset = np.asarray(solid.axis.location, dtype=float) - origin
    assert np.linalg.norm(offset) == pytest.approx(R, rel=1e-12)
    assert abs(normal @ along) < 1e-12 and abs(normal @ offset) < 1e-12

    be = active_backend()
    assert be.volume(be.build(Geometry("rev", solid))) == pytest.approx(VOLUME, rel=1e-9)


def test_a_revolve_keeps_its_attributes_through_read_and_write():
    f = _file(degrees=False)
    source = _revolve(f, ANGLE, location=(10.0, -4.0, 2.0), axis=(0.0, 1.0, 0.0), ref=(0.0, 0.0, 1.0))
    out = _file(degrees=False)
    written = revolved_area_solid(import_geometry_from_ifc_geom(source), out)

    assert written.Angle == pytest.approx(ANGLE, rel=1e-12)
    for got, want in (
        (written.Axis.Location.Coordinates, source.Axis.Location.Coordinates),
        (written.Axis.Axis.DirectionRatios, source.Axis.Axis.DirectionRatios),
        (written.Position.Location.Coordinates, source.Position.Location.Coordinates),
        (written.Position.Axis.DirectionRatios, source.Position.Axis.DirectionRatios),
        (written.Position.RefDirection.DirectionRatios, source.Position.RefDirection.DirectionRatios),
    ):
        assert np.allclose(got, want, atol=1e-12)
