"""Placements whose RefDirection is not perpendicular to Axis, or not stated. ``Axis`` is z as it is given, x is the
``RefDirection`` projected onto the plane across it, and y is the default for x when z is along the global x."""

from __future__ import annotations

import ifcopenshell
import ifcopenshell.api
import numpy as np
import pytest

import ada
from ada.cad import active_backend
from ada.cad.shape_cache import occ_solid_cache
from ada.cadit.ifc.read.geom.placement import get_local_placement
from ada.cadit.ifc.read.read_pipe import world_matrix
from ada.core.guid import create_guid

WIDTH, HEIGHT, WEB, FLANGE, LENGTH = 0.1, 0.2, 0.006, 0.01, 2.0
VOLUME = (2 * WIDTH * FLANGE + (HEIGHT - 2 * FLANGE) * WEB) * LENGTH
ORIGIN = (3.0, 4.0, 5.0)
AXIS = (0.36, 0.48, 0.8)
SKEWED_REF = (0.8, -0.6, 0.000125)  # its component along AXIS is 1e-4


class _File:
    """A minimal file in metres with one extruded beam."""

    def __init__(self):
        run = ifcopenshell.api.run
        self.f = f = ifcopenshell.file(schema="IFC4")
        project = f.create_entity("IfcProject", create_guid(), Name="project")
        units = [run("unit.add_si_unit", f, unit_type=t) for t in ("LENGTHUNIT", "PLANEANGLEUNIT")]
        run("unit.assign_unit", f, units=units)
        self.context = run("context.add_context", f, context_type="Model")
        self.site = f.create_entity("IfcSite", create_guid(), Name="site")
        f.create_entity("IfcRelAggregates", create_guid(), RelatingObject=project, RelatedObjects=[self.site])

    def _numbers(self, ifc_class, values):
        return self.f.create_entity(ifc_class, [float(v) for v in values])

    def axes(self, origin=(0, 0, 0), axis=None, ref=None):
        directions = [d and self._numbers("IfcDirection", d) for d in (axis, ref)]
        return self.f.create_entity("IfcAxis2Placement3D", self._numbers("IfcCartesianPoint", origin), *directions)

    def product(self, ifc_class, placement, position, profile, depth):
        f = self.f
        up = self._numbers("IfcDirection", (0, 0, 1))
        solid = f.create_entity("IfcExtrudedAreaSolid", profile, position, up, depth)
        shape = f.create_entity("IfcShapeRepresentation", self.context, "Body", "SweptSolid", [solid])
        return f.create_entity(
            ifc_class,
            create_guid(),
            Name=ifc_class,
            ObjectPlacement=f.create_entity("IfcLocalPlacement", None, placement),
            Representation=f.create_entity("IfcProductDefinitionShape", None, None, [shape]),
        )

    def beam(self, placement):
        f = self.f
        profile = f.create_entity("IfcIShapeProfileDef", "AREA", "i_profile", None, WIDTH, HEIGHT, WEB, FLANGE)
        beam = self.product("IfcBeam", placement, self.axes(), profile, LENGTH)
        line = f.create_entity("IfcPolyline", [self._numbers("IfcCartesianPoint", (0, 0, z)) for z in (0, LENGTH)])
        axis = f.create_entity("IfcShapeRepresentation", self.context, "Axis", "Curve3D", [line])
        beam.Representation.Representations = [axis, *beam.Representation.Representations]
        steel = f.create_entity("IfcMaterial", "steel")
        f.create_entity("IfcRelAssociatesMaterial", create_guid(), RelatedObjects=[beam], RelatingMaterial=steel)
        rel = "IfcRelContainedInSpatialStructure"
        f.create_entity(rel, create_guid(), RelatedElements=[beam], RelatingStructure=self.site)
        return beam

    def read(self, path):
        occ_solid_cache.clear()
        self.f.write(str(path))
        return ada.from_ifc(path, reader="ifcopenshell")


def _projected_x():
    z = np.array(AXIS) / np.linalg.norm(AXIS)
    x = np.array(SKEWED_REF) - np.dot(SKEWED_REF, z) * z
    return x / np.linalg.norm(x)


@pytest.mark.parametrize(
    "read", [lambda beam: get_local_placement(beam.ObjectPlacement), world_matrix], ids=["product", "pipe_segment"]
)
def test_x_is_the_ref_direction_projected_across_the_axis(read):
    file = _File()
    beam = file.beam(file.axes(ORIGIN, AXIS, SKEWED_REF))

    m = read(beam)

    np.testing.assert_allclose(m[:3, :3].T @ m[:3, :3], np.eye(3), rtol=0, atol=1e-14)
    np.testing.assert_allclose(m[:3, 2], AXIS, rtol=0, atol=1e-15)
    np.testing.assert_allclose(m[:3, 0], _projected_x(), rtol=0, atol=1e-14)
    np.testing.assert_array_equal(m[:3, 3], ORIGIN)


def test_beam_with_a_skewed_ref_direction_is_written_to_step(tmp_path):
    file = _File()
    file.beam(file.axes(ORIGIN, AXIS, SKEWED_REF))

    model = file.read(tmp_path / "beam.ifc")
    assert isinstance(model.get_by_name("IfcBeam"), ada.Beam)
    model.to_stp(tmp_path / "beam.stp")

    backend = active_backend()
    shapes = backend.read_step_shapes((tmp_path / "beam.stp").read_bytes(), "M")
    (solid,) = [s for d in shapes for s in backend.solids(d.shape)]
    assert backend.volume(solid) == pytest.approx(VOLUME, rel=1e-6)
    x, z = _projected_x(), np.array(AXIS)
    half = (np.abs(x) * WIDTH + np.abs(np.cross(z, x)) * HEIGHT + np.abs(z) * LENGTH) / 2
    centre = np.array(ORIGIN) + z * LENGTH / 2
    bounds = np.array(backend.bbox(solid), dtype=float).reshape(2, 3)
    np.testing.assert_allclose(bounds, [centre - half, centre + half], rtol=0, atol=1e-6)


@pytest.mark.parametrize("sign", [1, -1])
def test_x_is_the_global_y_for_an_axis_along_x_without_a_ref_direction(sign):
    file = _File()
    beam = file.beam(file.axes(ORIGIN, (sign, 0, 0)))

    m = get_local_placement(beam.ObjectPlacement)

    np.testing.assert_array_equal(m[:3, :3], np.column_stack([(0, 1, 0), (0, 0, sign), (sign, 0, 0)]))


@pytest.mark.parametrize("sign", [1, -1])
@pytest.mark.parametrize("stated_in", ["object_placement", "position"])
def test_opening_along_x_without_a_ref_direction(tmp_path, stated_in, sign):
    file = _File()
    beam = file.beam(file.axes())
    # 0.06 along y and 0.04 along z, through the web at the middle of the beam
    along_x, plain = file.axes((-0.2 * sign, 0, LENGTH / 2), (sign, 0, 0)), file.axes()
    placement, position = (along_x, plain) if stated_in == "object_placement" else (plain, along_x)
    profile = file.f.create_entity("IfcRectangleProfileDef", "AREA", "rectangle", None, 0.06, 0.04)
    opening = file.product("IfcOpeningElement", placement, position, profile, 0.4)
    file.f.create_entity(
        "IfcRelVoidsElement", create_guid(), RelatingBuildingElement=beam, RelatedOpeningElement=opening
    )

    beam = file.read(tmp_path / "beam.ifc").get_by_name("IfcBeam")

    assert isinstance(beam, ada.Beam)
    (cut,) = beam.booleans
    backend = active_backend()
    bounds = np.array(backend.bbox(cut.primitive.solid_occ()), dtype=float).reshape(2, 3)
    np.testing.assert_allclose(bounds, [(-0.2, -0.03, 0.98), (0.2, 0.03, 1.02)], rtol=0, atol=1e-6)
    assert backend.volume(beam.solid_occ()) == pytest.approx(VOLUME - WEB * 0.06 * 0.04, rel=1e-6)
