"""Pipe segments read from their bodies, in files laid out otherwise than this package writes them: no "Axis"
representation, angles in degrees, a placement for each segment, no system, a zone for each pipe."""

from __future__ import annotations

import ifcopenshell
import ifcopenshell.api
import numpy as np
import pytest

import ada
from ada.cad import active_backend
from ada.cadit.ifc.read.geom.placement import axis2placement, axis3d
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
        direction = [d and f.create_entity("IfcDirection", [float(c) for c in d]) for d in (axis, ref)]
        return f.create_entity("IfcAxis2Placement3D", self.point(origin), *direction)

    def point(self, coordinates):
        return self.f.create_entity("IfcCartesianPoint", [float(c) for c in coordinates])

    def tube(self, offset=None, name="tube", radius=0.05, thickness=0.005):
        position = offset and self.f.create_entity("IfcAxis2Placement2D", self.point(offset))
        return self.f.create_entity("IfcCircleHollowProfileDef", "AREA", name, position, radius, thickness)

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


@pytest.mark.parametrize("sign", [1, -1], ids=["plus_x", "minus_x"])
def test_body_along_x_without_a_ref_direction(tmp_path, sign):
    pf = PipeFile()
    straight = pf.extrusion(pf.position((0, 0, 0), axis=(sign, 0, 0), ref=None), 1.0, direction=(0.0, 0.0, float(sign)))
    # The x axis of the profile is y then, so this is the bend towards y
    start = pf.position((1, 0, 0), axis=(sign, 0, 0), ref=None)
    bend = pf.revolution(start, (0.3, 0, 0), (0, sign, 0), float(_ANGLE))
    s1 = pf.product("s1", straight)
    s2 = pf.product("s2", bend, ifc_class="IfcPipeFitting")
    pf.contain(pf.storey, [s1, s2])
    pf.group([s1, s2])

    a = pf.read(tmp_path)

    assert list(a.get_all_physical_objects(by_type=ada.Shape)) == []
    seg, elbow = a.get_by_name("run").segments
    assert (type(seg), type(elbow)) == (ada.PipeSegStraight, ada.PipeSegElbow)
    assert (seg.p1.p, seg.p2.p) == (_approx((0, 0, 0)), _approx((1, 0, 0)))
    assert (elbow.p1.p, elbow.p3.p) == (_approx((1, 0, 0)), _approx(_BEND_END))
    assert elbow.arc_seg.intersection == _approx(_CORNER)
    assert elbow.bend_radius == pytest.approx(0.3)


@pytest.mark.parametrize("read", [axis3d, axis2placement])
@pytest.mark.parametrize(
    "axis, ref, expected",
    [
        ((1, 0, 0), None, (0, 1, 0)),
        ((-2, 0, 0), None, (0, 1, 0)),
        (None, None, (1, 0, 0)),
        ((0, 0, -1), None, (1, 0, 0)),
        ((0, 1, 0), None, (1, 0, 0)),
        ((1, 0.001, 0), None, (1, 0, 0)),
        ((1, 0, 0), (0, 0, 1), (0, 0, 1)),
    ],
)
def test_default_ref_direction_is_another_only_for_an_axis_along_x(read, axis, ref, expected):
    position = read(PipeFile().position(axis=axis, ref=ref))

    assert tuple(position.ref_direction) == expected
    assert tuple(position.axis) == (axis or (0, 0, 1))


def test_segments_with_unnamed_profiles(tmp_path):
    pf = PipeFile()
    s1 = pf.product("s1", pf.extrusion(pf.position(axis=(1, 0, 0), ref=(0, 1, 0)), 1.0, profile=pf.tube(name=None)))
    start = pf.position((1, 0, 0), axis=(1, 0, 0), ref=(0, 1, 0))
    bend = pf.revolution(start, (0.3, 0, 0), (0, 1, 0), float(_ANGLE), profile=pf.tube(name=None))
    s2 = pf.product("s2", bend, ifc_class="IfcPipeFitting")
    pf.contain(pf.storey, [s1, s2])
    pf.group([s1, s2])

    a = pf.read(tmp_path)

    assert list(a.get_all_physical_objects(by_type=ada.Shape)) == []
    segments = a.get_by_name("run").segments
    assert [type(s) for s in segments] == [ada.PipeSegStraight, ada.PipeSegElbow]
    assert [(s.section.r, s.section.wt) for s in segments] == [pytest.approx((0.05, 0.005))] * 2


@pytest.mark.parametrize("grouped", [True, False], ids=["in_one_system", "in_no_system"])
def test_unnamed_profiles_of_different_size_stay_different(tmp_path, grouped):
    pf = PipeFile()
    sizes = [(0.05, 0.005), (0.08, 0.01)]
    products = [
        pf.product(f"s{i}", pf.extrusion(pf.position((0, 0, i)), 1.0, profile=pf.tube(None, None, *size)))
        for i, size in enumerate(sizes)
    ]
    pf.contain(pf.storey, products)
    if grouped:
        pf.group(products)

    pipes = pf.read(tmp_path).get_all_physical_objects(by_type=ada.Pipe)

    sections = {s.name: s.section for p in pipes for s in p.segments}
    assert [(sections[n].r, sections[n].wt) for n in ("s0", "s1")] == [pytest.approx(size) for size in sizes]
    assert sections["s0"].name != sections["s1"].name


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


def _zone(pf, segments):
    zone = pf.f.create_entity("IfcSpatialZone", create_guid(), Name="run")
    pf.aggregate(pf.storey, zone)
    pf.contain(zone, segments)
    return zone


def _faceted(pf):
    corners = [pf.point(c) for c in ((0, 0, 0), (1, 0, 0), (0, 1, 0), (0, 0, 1))]
    faces = []
    for face in ((0, 2, 1), (0, 1, 3), (1, 2, 3), (0, 3, 2)):
        loop = pf.f.create_entity("IfcPolyLoop", [corners[i] for i in face])
        faces.append(pf.f.create_entity("IfcFace", [pf.f.create_entity("IfcFaceOuterBound", loop, True)]))
    return pf.f.create_entity("IfcFacetedBrep", pf.f.create_entity("IfcClosedShell", faces))


def _child_zone(pf, zone):
    """A zone in ``zone``, with one element that is no pipe segment"""
    child = pf.f.create_entity("IfcSpatialZone", create_guid(), Name="child")
    pf.aggregate(zone, child)
    box = pf.product("box", pf.extrusion(None, 1.0), ifc_class="IfcBuildingElementProxy")
    pf.contain(child, [box])
    return child, box


def _tree(part):
    """The names of what ``part`` holds, by kind, and the same of its child parts"""
    held = {kind: sorted(o.name for o in getattr(part, kind)) for kind in ("pipes", "shapes")}
    return {**{k: v for k, v in held.items() if v}, **{p.name: _tree(p) for p in part.parts.values()}}


def test_zone_with_another_zone_in_it_stays_a_part_with_the_pipe_in_it(tmp_path):
    pf = PipeFile()
    zone = _zone(pf, [pf.product("s1", pf.extrusion(None, 1.0))])
    child, box = _child_zone(pf, zone)
    expected = {"storey": {"run": {"pipes": ["run"], "child": {"shapes": ["box"]}}}}

    first = pf.read(tmp_path)

    assert _tree(first) == expected
    part = first.get_by_name("storey").parts["run"]
    assert (part.guid, part.parts["child"].guid) == (zone.GlobalId, child.GlobalId)
    assert part.parts["child"].shapes[0].guid == box.GlobalId
    (pipe,) = part.pipes
    assert pipe.guid != zone.GlobalId
    assert pf.read(tmp_path).get_by_name("storey").parts["run"].pipes[0].guid == pipe.guid

    first.to_ifc(tmp_path / "second.ifc")
    guids = [e.GlobalId for e in ifcopenshell.open(str(tmp_path / "second.ifc")).by_type("IfcRoot")]
    assert len(guids) == len(set(guids))
    second = ada.from_ifc(tmp_path / "second.ifc")
    assert _tree(second) == expected
    part = second.get_by_name("storey").parts["run"]
    assert (part.guid, part.pipes[0].guid) == (zone.GlobalId, pipe.guid)
    assert [s.name for s in part.pipes[0].segments] == ["s1"]


def test_pipes_of_nested_zones(tmp_path):
    pf = PipeFile()
    zone = _zone(pf, [pf.product("s1", pf.extrusion(None, 1.0))])
    inner = pf.f.create_entity("IfcSpatialZone", create_guid(), Name="inner")
    pf.aggregate(zone, inner)
    pf.contain(inner, [pf.product("s2", pf.extrusion(None, 1.0))])

    assert _tree(pf.read(tmp_path)) == {"storey": {"run": {"pipes": ["inner", "run"]}}}


def test_element_aggregated_by_a_zone_of_segments_is_kept(tmp_path):
    pf = PipeFile()
    zone = _zone(pf, [pf.product("s1", pf.extrusion(None, 1.0))])
    pf.aggregate(zone, pf.product("box", pf.extrusion(None, 1.0), ifc_class="IfcBuildingElementProxy"))

    assert _tree(pf.read(tmp_path)) == {"storey": {"run": {"pipes": ["run"], "shapes": ["box"]}}}


@pytest.mark.parametrize("with_child", [False, True], ids=["alone", "with_a_child_zone"])
@pytest.mark.parametrize("with_pipe", [False, True], ids=["no_pipe", "with_a_pipe"])
def test_segments_of_a_zone_that_are_shapes(tmp_path, with_pipe, with_child):
    pf = PipeFile()
    segments = [pf.product(name, _faceted(pf), ifc_class="IfcPipeFitting") for name in ("f1", "f2")]
    if with_pipe:
        segments.append(pf.product("s1", pf.extrusion(None, 1.0)))
    zone = _zone(pf, segments)
    if with_child:
        _child_zone(pf, zone)

    a = pf.read(tmp_path)

    read = {"shapes": ["f1", "f2"], **({"pipes": ["run"]} if with_pipe else {})}
    if with_child:
        read["child"] = {"shapes": ["box"]}
    # Only a pipe with nothing else in its zone takes the place of the zone
    assert _tree(a) == {"storey": read if with_pipe and not with_child else {"run": read}}


def _local_placement(pf, origin, relative_to=None):
    return pf.f.create_entity("IfcLocalPlacement", relative_to, pf.position(origin))


def _world_ends(pipe):
    """The ends of each segment, with the placement of the pipe"""
    matrix = np.asarray(pipe.placement.get_matrix4x4())
    return [[matrix[:3, :3] @ p.p + matrix[:3, 3] for p in (s.p1, s.p2)] for s in pipe.segments]


_TWO_ABOVE_EACH_OTHER = [[(5, 0, 0), (5, 0, 1)], [(5, 0, 1), (5, 0, 2)]]


@pytest.mark.parametrize("group", [_zone, PipeFile.group], ids=["zone", "system"])
def test_grouped_segments_have_the_placement_of_each(tmp_path, group):
    pf = PipeFile()
    segments = [pf.product(f"s{z}", pf.extrusion(None, 1.0), pf.position((5, 0, z))) for z in (0, 1)]
    group(pf, segments)

    pipe = pf.read(tmp_path).get_by_name("run")

    assert np.asarray(_world_ends(pipe)) == _approx(_TWO_ABOVE_EACH_OTHER)


@pytest.mark.parametrize("group", [_zone, PipeFile.group], ids=["zone", "system"])
def test_grouped_segments_have_the_placement_of_their_storey(tmp_path, group):
    pf = PipeFile()
    pf.storey.ObjectPlacement = _local_placement(pf, (5, 0, 0))
    segments = [pf.product(f"s{z}", pf.extrusion(pf.position((0, 0, z)), 1.0)) for z in (0, 1)]
    for segment in segments:
        segment.ObjectPlacement.PlacementRelTo = pf.storey.ObjectPlacement
    group(pf, segments)

    pipe = pf.read(tmp_path).get_by_name("run")

    assert np.asarray(_world_ends(pipe)) == _approx(_TWO_ABOVE_EACH_OTHER)
    assert pipe.placement.origin == _approx((5, 0, 0))
    assert pipe.segments[0].p1.p == _approx((0, 0, 0))


@pytest.mark.parametrize("relative", [False, True], ids=["segments_in_the_world", "segments_in_the_zone"])
def test_placement_of_a_zone_counts_only_for_segments_that_refer_to_it(tmp_path, relative):
    """Earlier versions placed the zone at the start of the pipe, and its segments, with their coordinates in the
    world, not relative to it."""
    pf = PipeFile()
    x = 0 if relative else 5
    segments = [pf.product(f"s{z}", pf.extrusion(pf.position((x, 0, z)), 1.0)) for z in (0, 1)]
    zone = _zone(pf, segments)
    zone.ObjectPlacement = _local_placement(pf, (5, 0, 0))
    if relative:
        for segment in segments:
            segment.ObjectPlacement.PlacementRelTo = zone.ObjectPlacement

    pipe = pf.read(tmp_path).get_by_name("run")

    assert np.asarray(_world_ends(pipe)) == _approx(_TWO_ABOVE_EACH_OTHER)
