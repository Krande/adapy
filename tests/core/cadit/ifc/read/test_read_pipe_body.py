"""Pipe segments read from their bodies, in files laid out otherwise than this package writes them: no "Axis"
representation, angles in degrees, a placement for each segment, no system, a zone for each pipe."""

from __future__ import annotations

import ifcopenshell
import ifcopenshell.api
import numpy as np
import pytest

import ada
from ada.cad import active_backend
from ada.config import logger
from ada.core.guid import create_guid


class PipeFile:
    def __init__(self, degrees=False):
        run = ifcopenshell.api.run
        self.f = f = ifcopenshell.file(schema="IFC4")
        project = f.create_entity("IfcProject", create_guid(), Name="project")
        units = [run("unit.add_si_unit", f, unit_type="LENGTHUNIT")]
        if degrees:
            units.append(run("unit.add_conversion_based_unit", f, name="degree"))
        else:
            units.append(run("unit.add_si_unit", f, unit_type="PLANEANGLEUNIT"))
        run("unit.assign_unit", f, units=units)
        self.context = run("context.add_context", f, context_type="Model")
        self.material = f.create_entity("IfcMaterial", "steel")
        self.site = f.create_entity("IfcSite", create_guid(), Name="site")
        self.storey = f.create_entity("IfcBuildingStorey", create_guid(), Name="storey")
        self.aggregate(project, self.site)
        self.aggregate(self.site, self.storey)

    def aggregate(self, parent, child):
        self.f.create_entity("IfcRelAggregates", create_guid(), RelatingObject=parent, RelatedObjects=[child])

    def contain(self, spatial, elements):
        rel = "IfcRelContainedInSpatialStructure"
        self.f.create_entity(rel, create_guid(), RelatedElements=elements, RelatingStructure=spatial)

    def group(self, elements, name="run", ifc_class="IfcDistributionSystem"):
        system = self.f.create_entity(ifc_class, create_guid(), Name=name)
        self.f.create_entity("IfcRelAssignsToGroup", create_guid(), RelatedObjects=elements, RelatingGroup=system)

    def position(self, origin=(0, 0, 0), axis=(0, 0, 1), ref=(1, 0, 0)):
        f = self.f
        direction = [f.create_entity("IfcDirection", [float(c) for c in d]) for d in (axis, ref)]
        return f.create_entity("IfcAxis2Placement3D", self.point(origin), *direction)

    def point(self, coordinates):
        return self.f.create_entity("IfcCartesianPoint", [float(c) for c in coordinates])

    def tube(self, offset=None):
        position = offset and self.f.create_entity("IfcAxis2Placement2D", self.point(offset))
        return self.f.create_entity("IfcCircleHollowProfileDef", "AREA", "tube", position, 0.05, 0.005)

    def extrusion(self, position, depth, direction=(0.0, 0.0, 1.0), profile=None):
        direction = self.f.create_entity("IfcDirection", direction)
        return self.f.create_entity("IfcExtrudedAreaSolid", profile or self.tube(), position, direction, depth)

    def revolution(self, position, about, axis, angle, profile=None):
        axis = self.f.create_entity(
            "IfcAxis1Placement", self.point(about), self.f.create_entity("IfcDirection", [float(c) for c in axis])
        )
        return self.f.create_entity("IfcRevolvedAreaSolid", profile or self.tube(), position, axis, angle)

    def product(self, name, body, placement=None, ifc_class="IfcPipeSegment"):
        f = self.f
        shape = f.create_entity("IfcShapeRepresentation", self.context, "Body", "SweptSolid", [body])
        product = f.create_entity(
            ifc_class,
            create_guid(),
            Name=name,
            ObjectPlacement=f.create_entity("IfcLocalPlacement", None, placement or self.position()),
            Representation=f.create_entity("IfcProductDefinitionShape", None, None, [shape]),
        )
        f.create_entity(
            "IfcRelAssociatesMaterial", create_guid(), RelatedObjects=[product], RelatingMaterial=self.material
        )
        return product

    def read(self, tmp_path, **kwargs):
        path = tmp_path / "pipe.ifc"
        self.f.write(str(path))
        return ada.from_ifc(path, **kwargs)


def _approx(point, **kwargs):
    return pytest.approx(np.asarray(point, dtype=float), abs=1e-9, **kwargs)


# Along x to the start of a bend of 60 degrees with a radius of 0.3, turning towards y
_ANGLE = np.deg2rad(60)
_BEND_END = (1 + 0.3 * np.sin(_ANGLE), 0.3 * (1 - np.cos(_ANGLE)), 0)
_BEND_MID = (1 + 0.3 * np.sin(_ANGLE / 2), 0.3 * (1 - np.cos(_ANGLE / 2)), 0)
_CORNER = (1 + 0.3 * np.tan(_ANGLE / 2), 0, 0)


@pytest.mark.parametrize("degrees", [False, True], ids=["radians", "degrees"])
@pytest.mark.parametrize("turn", [1, -1], ids=["turn_about_axis", "turn_about_opposite_axis"])
def test_elbow_is_read_from_the_revolution(tmp_path, degrees, turn):
    pf = PipeFile(degrees=degrees)
    # The profile's plane is normal to x, its x axis is y: about its own y (z) through (0.3, 0) towards y
    start = pf.position((1, 0, 0), axis=(1, 0, 0), ref=(0, 1, 0))
    angle = 60.0 if degrees else float(_ANGLE)
    body = pf.revolution(start, (0.3, 0, 0), (0, turn, 0), angle)
    if turn == -1:
        # The same sweep, with the profile facing the other way
        body.Position = pf.position((1, 0, 0), axis=(-1, 0, 0), ref=(0, 1, 0))
    elbow = pf.product("elbow", body, ifc_class="IfcPipeFitting")
    pf.contain(pf.storey, [elbow])
    pf.group([elbow])

    (seg,) = pf.read(tmp_path).get_by_name("run").segments

    assert isinstance(seg, ada.PipeSegElbow)
    assert seg.bend_radius == pytest.approx(0.3)
    assert seg.p1.p == _approx((1, 0, 0))
    assert seg.p3.p == _approx(_BEND_END)
    arc = seg.arc_seg
    assert arc.midpoint == _approx(_BEND_MID)
    assert arc.center == _approx((1, 0.3, 0))
    assert arc.intersection == _approx(_CORNER)
    assert arc.s_normal == _approx((1, 0, 0))
    assert arc.e_normal == _approx((-np.cos(_ANGLE), -np.sin(_ANGLE), 0))
    assert seg.solid_geom().geometry.angle == pytest.approx(60)


def test_segments_placed_one_by_one_meet_in_the_world(tmp_path):
    pf = PipeFile()
    s1 = pf.product("s1", pf.extrusion(None, 1.0), pf.position((5, 0, 0), axis=(1, 0, 0), ref=(0, 1, 0)))
    s2 = pf.product("s2", pf.extrusion(None, 2.0), pf.position((8, 0, 0), axis=(-1, 0, 0), ref=(0, 1, 0)))
    pf.contain(pf.storey, [s1, s2])
    pf.group([s1, s2])

    pipe = pf.read(tmp_path, units="mm").get_by_name("run")

    ends = [(s.p1.p, s.p2.p) for s in pipe.segments]
    assert np.asarray(ends) == _approx([[(5000, 0, 0), (6000, 0, 0)], [(8000, 0, 0), (6000, 0, 0)]])
    assert all(s.world_matrix() is None for s in pipe.segments)


def test_centreline_goes_through_the_centre_of_an_offset_profile(tmp_path):
    pf = PipeFile()
    at = pf.position((1, 2, 3), axis=(1, 0, 0), ref=(0, 1, 0))
    seg = pf.product("s1", pf.extrusion(at, 1.0, direction=(0.0, 0.0, -1.0), profile=pf.tube(offset=(0.2, 0.1))))
    pf.contain(pf.storey, [seg])
    pf.group([seg])

    (seg,) = pf.read(tmp_path).get_by_name("run").segments

    assert seg.p1.p == _approx((1, 2.2, 3.1))
    assert seg.p2.p == _approx((0, 2.2, 3.1))


def test_segments_in_no_system_leave_their_storey_and_its_elements(tmp_path):
    pf = PipeFile()
    s1 = pf.product("s1", pf.extrusion(None, 1.0), pf.position((5, 0, 0)))
    bend = pf.revolution(pf.position((1, 0, 0), axis=(1, 0, 0), ref=(0, 1, 0)), (0.3, 0, 0), (0, 1, 0), float(_ANGLE))
    s2 = pf.product("s2", bend, ifc_class="IfcPipeFitting")
    other = pf.product("other", pf.extrusion(None, 1.0), ifc_class="IfcBuildingElementProxy")
    pf.contain(pf.storey, [s1, s2, other])

    a = pf.read(tmp_path)

    storey = a.get_by_name("storey")
    assert isinstance(storey, ada.Part)
    assert [s.name for s in storey.shapes] == ["other"]
    pipes = {p.name: p.segments for p in storey.pipes}
    assert {name: [type(s) for s in segments] for name, segments in pipes.items()} == {
        "s1": [ada.PipeSegStraight],
        "s2": [ada.PipeSegElbow],
    }
    assert pipes["s1"][0].p2.p == _approx((5, 0, 1))


def test_segment_in_no_spatial_element_is_a_pipe(tmp_path):
    pf = PipeFile()
    pf.product("s1", pf.extrusion(None, 1.0))

    a = pf.read(tmp_path)

    assert a.shapes == []
    (pipe,) = a.pipes
    assert [s.name for s in pipe.segments] == ["s1"]


def _full_circle(pf):
    return pf.f.create_entity("IfcCircleProfileDef", "AREA", "rod", None, 0.05)


def _slanted(pf):
    return pf.extrusion(None, 1.0, direction=(0.0, 0.6, 0.8), profile=_full_circle(pf))


def _half_turn(pf):
    return pf.revolution(pf.position(), (0.3, 0, 0), (0, 1, 0), float(np.pi), profile=_full_circle(pf))


def _rod(pf):
    return pf.f.create_entity("IfcRightCircularCylinder", pf.position(), 1.0, 0.05)


_AREA = np.pi * 0.05**2


@pytest.mark.parametrize(
    "body, volume",
    [(_slanted, None), (_half_turn, _AREA * np.pi * 0.3), (_rod, _AREA)],
    ids=["slanted_extrusion", "half_turn", "cylinder"],
)
@pytest.mark.parametrize("grouped", [True, False], ids=["in_a_system", "in_no_system"])
def test_segment_of_another_form_is_a_shape_and_the_others_a_pipe(tmp_path, monkeypatch, caplog, body, volume, grouped):
    monkeypatch.setattr(logger, "propagate", True)  # off by default, and caplog sees nothing
    pf = PipeFile()
    s1 = pf.product("s1", pf.extrusion(None, 1.0))
    odd = pf.product("odd", body(pf), pf.position((0, 0, 7)), ifc_class="IfcPipeFitting")
    s2 = pf.product("s2", pf.extrusion(pf.position((0, 0, 9)), 1.0))
    pf.contain(pf.storey, [s1, odd, s2])
    if grouped:
        pf.group([s1, odd, s2])

    with caplog.at_level("WARNING", logger=logger.name):
        a = pf.read(tmp_path)

    assert any('"odd"' in r.getMessage() and "generic shape" in r.getMessage() for r in caplog.records)
    (shape,) = [o for o in a.get_all_physical_objects() if isinstance(o, ada.Shape)]
    assert (shape.name, shape.guid) == ("odd", odd.GlobalId)
    assert shape.placement.origin == _approx((0, 0, 7))
    if volume is None:  # the CAD backend builds an extrusion along its normal, whatever its direction
        assert shape.solid_geom().geometry.extruded_direction == _approx((0, 0.6, 0.8))
    else:
        assert active_backend().volume(shape.solid_occ()) == pytest.approx(volume, rel=1e-6)
    pipes = [[s.name for s in o.segments] for o in a.get_all_physical_objects() if isinstance(o, ada.Pipe)]
    assert sorted(pipes) == ([["s1", "s2"]] if grouped else [["s1"], ["s2"]])


def test_system_without_a_readable_segment_is_shapes_only(tmp_path):
    pf = PipeFile()
    segments = [pf.product(name, _slanted(pf)) for name in ("s1", "s2")]
    pf.contain(pf.storey, segments)
    pf.group(segments)

    objects = list(pf.read(tmp_path).get_all_physical_objects())

    assert [(type(o).__name__.startswith("Shape"), o.name) for o in objects] == [(True, "s1"), (True, "s2")]


def test_segments_of_any_system_are_read_once(tmp_path):
    pf = PipeFile()
    s1, s2, s3 = (pf.product(f"s{i}", pf.extrusion(pf.position((0, 0, i)), 1.0)) for i in (1, 2, 3))
    pf.contain(pf.storey, [s1, s2, s3])
    pf.group([s1, s2], name="first", ifc_class="IfcSystem")
    pf.group([s2, s3], name="second")

    pipes = pf.read(tmp_path).get_all_physical_objects(by_type=ada.Pipe)

    assert {p.name: [s.name for s in p.segments] for p in pipes} == {"first": ["s1", "s2"], "second": ["s3"]}


def test_zone_of_pipe_segments_is_one_pipe(tmp_path):
    pf = PipeFile()
    zone = pf.f.create_entity("IfcSpatialZone", create_guid(), Name="run")
    pf.aggregate(pf.storey, zone)
    s1 = pf.product("s1", pf.extrusion(None, 1.0))
    s2 = pf.product("s2", pf.extrusion(pf.position((0, 0, 1)), 1.0))
    pf.contain(zone, [s1, s2])

    a = pf.read(tmp_path)

    storey = a.get_by_name("storey")
    assert list(storey.parts) == []
    (pipe,) = storey.pipes
    assert (pipe.name, pipe.guid) == ("run", zone.GlobalId)
    assert [s.name for s in pipe.segments] == ["s1", "s2"]
    assert pipe.segments[1].p2.p == _approx((0, 0, 2))
