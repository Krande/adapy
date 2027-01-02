"""An IfcWall without the properties adapy's writer attaches: a Wall where one states its body exactly, else a shape.

Each file is made here, with a wall of 4 m along x and 3 m high unless the test says otherwise. Volume and extent are
compared with those of the body in the file: of what is read, and of the STEP file written from it."""

from __future__ import annotations

import logging
import math
from dataclasses import replace

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest

import ada
from ada.cad.shape_cache import occ_solid_cache
from ada.config import Config, logger
from ada.fem.formats import conversion_report

ALONG_X = ((0, 0), (4, 0))
CENTRED = [(0, -0.1), (4, -0.1), (4, 0.1), (0, 0.1)]
BESIDE = [(0, 0), (4, 0), (4, 0.3), (0, 0.3)]
MITRED = [(0, 0), (4, 0), (3.7, 0.3), (0.3, 0.3)]
HEIGHT = 3.0
#: Of a hole of 1 x 1 m through the wall, on the axis from x = 1 to 2, from 1 m above the floor
HOLE = [(1, -1), (2, -1), (2, 1), (1, 1)]


class _File:
    """A file of one storey, in metres or millimetres. Every length here is given in metres."""

    def __init__(self, mm=False):
        self.f = f = ifcopenshell.file(schema="IFC4")
        self.k = 1000.0 if mm else 1.0
        self.context = f.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-6, self.axes(), None)
        units = [
            f.createIfcSIUnit(None, "LENGTHUNIT", "MILLI" if mm else None, "METRE"),
            f.createIfcSIUnit(None, "PLANEANGLEUNIT", None, "RADIAN"),
        ]
        project = self.rooted("IfcProject", Name="project")
        project.RepresentationContexts, project.UnitsInContext = [self.context], f.createIfcUnitAssignment(units)
        self.storey = self.rooted("IfcBuildingStorey", Name="storey", ObjectPlacement=self.placed())
        self.rooted("IfcRelAggregates", RelatingObject=project, RelatedObjects=[self.storey])

    def rooted(self, kind, **attributes):
        return self.f.create_entity(kind, ifcopenshell.guid.new(), **attributes)

    def point(self, *c):
        return self.f.createIfcCartesianPoint([float(v) * self.k for v in c])

    def direction(self, *c):
        return self.f.createIfcDirection([float(v) for v in c])

    def axes(self, origin=(0, 0, 0), z=(0, 0, 1), x=(1, 0, 0)):
        return self.f.createIfcAxis2Placement3D(self.point(*origin), self.direction(*z), self.direction(*x))

    def placed(self, *args, by=None, **kwargs):
        return self.f.createIfcLocalPlacement(by, self.axes(*args, **kwargs))

    def polyline(self, *points):
        return self.f.createIfcPolyline([self.point(*p) for p in points])

    def polygon(self, points):
        return self.f.createIfcArbitraryClosedProfileDef("AREA", None, self.polyline(*points, points[0]))

    def extruded(self, profile, height=HEIGHT, at=None, along=(0, 0, 1)):
        profile = self.polygon(profile) if isinstance(profile, list) else profile
        return self.f.createIfcExtrudedAreaSolid(
            profile, at or self.axes(), self.direction(*along), float(height) * self.k
        )

    def product(self, kind, items, placement, axis=None):
        f = self.f
        shown = [f.createIfcShapeRepresentation(self.context, "Body", "SweptSolid", items)]
        if axis is not None:
            shown.insert(0, f.createIfcShapeRepresentation(self.context, "Axis", "Curve2D", [axis]))
        shape = f.createIfcProductDefinitionShape(None, None, shown)
        return self.rooted(kind, Name="wall", ObjectPlacement=placement, Representation=shape)

    def wall(self, *items, axis=ALONG_X, placement=None):
        axis = self.polyline(*axis) if isinstance(axis, tuple) else axis
        made = self.product("IfcWall", list(items), placement or self.placed(), axis)
        self.rooted("IfcRelContainedInSpatialStructure", RelatedElements=[made], RelatingStructure=self.storey)
        return made

    def opening(self, wall, item):
        made = self.product("IfcOpeningElement", [item], self.placed(by=wall.ObjectPlacement))
        self.rooted("IfcRelVoidsElement", RelatingBuildingElement=wall, RelatedOpeningElement=made)

    def window(self, wall):
        self.opening(wall, self.extruded(HOLE, 1, self.axes((0, 0, 1))))

    def properties(self, wall, name="Properties", **reals):
        made = [
            self.f.createIfcPropertySingleValue(n, None, self.f.create_entity("IfcReal", v), None)
            for n, v in reals.items()
        ]
        made = self.rooted("IfcPropertySet", Name=name, HasProperties=made)
        self.rooted("IfcRelDefinesByProperties", RelatedObjects=[wall], RelatingPropertyDefinition=made)

    def material(self, product, *names, layers=False):
        materials = [self.f.create_entity("IfcMaterial", Name=n) for n in names]
        stated = materials[0]
        if layers:
            some = [
                self.f.create_entity("IfcMaterialLayer", Material=m, LayerThickness=0.1 * self.k) for m in materials
            ]
            stated = self.f.create_entity("IfcMaterialLayerSet", MaterialLayers=some)
            stated = self.f.create_entity(
                "IfcMaterialLayerSetUsage",
                ForLayerSet=stated,
                LayerSetDirection="AXIS2",
                DirectionSense="POSITIVE",
                OffsetFromReferenceLine=0.0,
            )
        self.rooted("IfcRelAssociatesMaterial", RelatedObjects=[product], RelatingMaterial=stated)

    def colour(self, item, *rgb):
        rgb = self.f.createIfcColourRgb(None, *rgb)
        rendering = self.f.create_entity("IfcSurfaceStyleRendering", SurfaceColour=rgb, ReflectanceMethod="NOTDEFINED")
        self.f.createIfcStyledItem(item, [self.f.createIfcSurfaceStyle(None, "BOTH", [rendering])], None)

    def write(self, tmp_path):
        path = tmp_path / "wall.ifc"
        self.f.write(str(path))
        return path


def _body(obj):
    """The body of ``obj``, made now: the cache goes by the GlobalId, which an object read back shares with the one it
    was written from"""
    occ_solid_cache.clear()
    return obj.shape_global()


@pytest.fixture
def said(caplog, monkeypatch):
    """What the reader logs at info level"""
    monkeypatch.setattr(logger, "propagate", True)
    caplog.set_level(logging.INFO, logger="ada")
    return lambda: [r.getMessage() for r in caplog.records]


@pytest.fixture
def read_as(pinned_backend, tmp_path):
    """Read the file and compare the wall in it, and in the STEP file written from it, with the body stated here"""

    def extent(shape):
        corners = np.asarray(pinned_backend.tessellate(shape, 0.001).positions, dtype=float).reshape(-1, 3)
        return [*corners.min(axis=0), *corners.max(axis=0)]

    def read(file, kind, volume, low, high, solids=1, units="m"):
        with conversion_report.collect() as report:
            assembly = ada.from_ifc(file.write(tmp_path), units=units)
            (obj,) = assembly.get_all_physical_objects()
        assert not report.findings
        assert type(obj) is ada.Wall if kind is ada.Wall else isinstance(obj, kind)
        k = 1000.0 if units == "mm" else 1.0
        shape = _body(obj)
        assert pinned_backend.volume(shape) == pytest.approx(volume * k**3, rel=1e-6)
        assert extent(shape) == pytest.approx([v * k for v in (*low, *high)], abs=1e-4 * k)

        assembly.to_stp(tmp_path / "wall.stp")
        read = pinned_backend.read_step_shapes((tmp_path / "wall.stp").read_bytes(), "M")
        compounds = [r.shape for r in read if len(pinned_backend.solids(r.shape)) > 1]
        step_solids = [s for sh in (compounds[:1] or [r.shape for r in read]) for s in pinned_backend.solids(sh)]
        assert len(step_solids) == solids
        assert sum(pinned_backend.volume(s) for s in step_solids) == pytest.approx(volume, rel=1e-6)
        boxes = [extent(s) for s in step_solids]
        combined_box = [min(b[i] for b in boxes) for i in range(3)] + [max(b[i] for b in boxes) for i in range(3, 6)]
        assert combined_box == pytest.approx([*low, *high], abs=1e-4)
        return obj

    return read


# ---- a body that a Wall states -------------------------------------------------------------------------------------
@pytest.mark.parametrize("window", [False, True], ids=["whole", "with a window"])
@pytest.mark.parametrize("units", ["m", "mm"])
@pytest.mark.parametrize("mm", [False, True], ids=["file in m", "file in mm"])
@pytest.mark.parametrize(
    "outline, kind, volume, low, high, window_volume",
    [
        (CENTRED, ada.Wall, 2.4, (0, -0.1, 0), (4, 0.1, 3), 0.2),
        (BESIDE, ada.Wall, 3.6, (0, 0, 0), (4, 0.3, 3), 0.3),
        (MITRED, ada.Shape, 3.33, (0, 0, 0), (4, 0.3, 3), 0.3),
    ],
    ids=["centred", "beside the axis", "mitred"],
)
def test_a_wall_has_the_body_of_the_file(read_as, outline, kind, volume, low, high, window_volume, mm, units, window):
    file = _File(mm)
    wall = file.wall(file.extruded(outline))
    if window:
        file.window(wall)
        volume -= window_volume
    obj = read_as(file, kind, volume, low, high, units=units)

    assert (obj.name, obj.guid) == ("wall", wall.GlobalId)
    assert len(obj.booleans) == window
    if kind is ada.Wall:
        k = 1000.0 if units == "mm" else 1.0
        assert (obj.thickness, obj.height) == pytest.approx((0.3 * k if low[1] == 0 else 0.2 * k, 3 * k))
        assert obj.offset == pytest.approx(0.15 * k if low[1] == 0 else 0.0)


@pytest.mark.parametrize("window", [False, True], ids=["whole", "with a window"])
@pytest.mark.parametrize(
    "outline, kind, volume, low, high",
    [
        (BESIDE, ada.Wall, 3.6, (9.76, 20, 3), (12.4, 23.38, 6)),
        (MITRED, ada.Shape, 3.33, (9.94, 20, 3), (12.4, 23.2, 6)),
    ],
    ids=["beside the axis", "mitred"],
)
def test_a_wall_that_is_moved_and_turned(read_as, outline, kind, volume, low, high, window):
    file = _File()
    wall = file.wall(file.extruded(outline), placement=file.placed((10, 20, 3), x=(3, 4, 0)))
    if window:
        file.window(wall)
    read_as(file, kind, volume - 0.3 * window, low, high)


def test_a_wall_whose_axis_runs_the_other_way(read_as):
    file = _File()
    file.window(file.wall(file.extruded(BESIDE), axis=((4, 0), (0, 0))))
    wall = read_as(file, ada.Wall, 3.3, (0, 0, 0), (4, 0.3, 3))
    assert wall.offset == pytest.approx(-0.15)
    assert wall.points == [(4, 0, 0), (0, 0, 0)]


def _upside_down(file):
    # The profile lies face down at 5 m, and is drawn mirrored
    return file.extruded([(x, -y) for x, y in BESIDE], at=file.axes((0, 0, 5), z=(0, 0, -1)))


@pytest.mark.parametrize(
    "body",
    [
        lambda file: file.extruded(BESIDE, at=file.axes((0, 0, 2))),
        lambda file: file.extruded(BESIDE, at=file.axes((0, 0, 5)), along=(0, 0, -1)),
        _upside_down,
        lambda file: file.extruded([(y, -x) for x, y in BESIDE], at=file.axes((0, 0, 2), x=(0, 1, 0))),
        lambda file: file.extruded(
            file.f.createIfcRectangleProfileDef(
                "AREA", None, file.f.createIfcAxis2Placement2D(file.point(2, 0.15), None), 4 * file.k, 0.3 * file.k
            ),
            at=file.axes((0, 0, 2)),
        ),
        lambda file: file.extruded([*BESIDE[:3], (2, 0.3), (1, 0.3), BESIDE[3]], at=file.axes((0, 0, 2))),
    ],
    ids=["raised", "extruded down", "upside down", "turned", "a rectangle", "corners on a side"],
)
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
def test_the_place_of_the_body_in_the_wall_counts(read_as, body, mm):
    file = _File(mm)
    file.opening(file.wall(body(file)), file.extruded(HOLE, 1, file.axes((0, 0, 3))))
    wall = read_as(file, ada.Wall, 3.3, (0, 0, 2), (4, 0.3, 5))
    assert (wall.thickness, wall.offset, wall.height) == pytest.approx((0.3, 0.15, 3))


def _indexed(file, points=((0, 0), (2, 0), (4, 0)), segments=None):
    kind = "IfcCartesianPointList2D" if len(points[0]) == 2 else "IfcCartesianPointList3D"
    points = file.f.create_entity(kind, [[float(c) for c in p] for p in points])
    segments = segments and [file.f.createIfcLineIndex(s) for s in segments]
    return file.f.createIfcIndexedPolyCurve(points, segments, False)


def _indexed_by_lines(file):
    return _indexed(file, ((0, 0), (4, 0), (2, 0), (2, 0)), ((1, 3), (4, 2)))


def _trimmed(file, by="PARAMETER", start=(0, 0), end=(4, 0)):
    along = np.subtract(end, start)
    length = float(np.linalg.norm(along))
    line = file.f.createIfcLine(file.point(*start), file.f.createIfcVector(file.direction(*along / length), 1.0))
    if by == "PARAMETER":
        ends = [[file.f.create_entity("IfcParameterValue", v)] for v in (0.0, length)]
    else:
        ends = [[file.point(*start)], [file.point(*end)]]
    return file.f.createIfcTrimmedCurve(line, *ends, True, by)


def _trimmed_by_points(file):
    return _trimmed(file, "CARTESIAN")


def _trimmed_above(file):
    return _trimmed(file, start=(0, 0, 1), end=(4, 0, 1))


@pytest.mark.parametrize("axis", [_indexed, _indexed_by_lines, _trimmed, _trimmed_by_points, _trimmed_above])
def test_an_axis_of_another_kind(read_as, axis):
    file = _File()
    file.wall(file.extruded(BESIDE), axis=axis(file))
    assert read_as(file, ada.Wall, 3.6, (0, 0, 0), (4, 0.3, 3)).points == [(0, 0, 0), (4, 0, 0)]


def test_a_wall_ends_where_its_body_does(read_as, said):
    file = _File()
    file.wall(file.extruded(BESIDE), axis=((-0.2, 0), (4.5, 0)))
    wall = read_as(file, ada.Wall, 3.6, (0, 0, 0), (4, 0.3, 3))
    assert np.allclose(wall.points, [(0, 0, 0), (4, 0, 0)])
    assert any("ends where its body does, not its axis" in m for m in said())


def test_a_wall_round_a_corner(read_as):
    file = _File()
    file.wall(
        file.extruded([(0, -0.1), (4.1, -0.1), (4.1, 3), (3.9, 3), (3.9, 0.1), (0, 0.1)]),
        axis=((0, 0), (4, 0), (4, 3)),
    )
    wall = read_as(file, ada.Wall, 4.2, (0, -0.1, 0), (4.1, 3, 3))
    assert wall.points == [(0, 0, 0), (4, 0, 0), (4, 3, 0)]


# ---- a body that no Wall states ------------------------------------------------------------------------------------
def _round_end(file):
    points = [[0.0, 0.0], [4.0, 0.0], [4.15, 0.15], [4.0, 0.3], [0.0, 0.3]]
    f = file.f
    segments = [f.createIfcLineIndex((1, 2)), f.createIfcArcIndex((2, 3, 4)), f.createIfcLineIndex((4, 5, 1))]
    curve = f.createIfcIndexedPolyCurve(f.createIfcCartesianPointList2D(points), segments, False)
    return file.extruded(f.createIfcArbitraryClosedProfileDef("AREA", None, curve))


def _clipped(file):
    plane = file.f.createIfcPlane(file.axes((0, 0, 2)))
    return file.f.createIfcBooleanClippingResult(
        "DIFFERENCE", file.extruded(BESIDE), file.f.createIfcHalfSpaceSolid(plane, False)
    )


@pytest.mark.parametrize(
    "body, volume, high, why",
    [
        (_round_end, 3.6 + 1.5 * math.pi * 0.15**2, (4.15, 0.3, 3), "not of straight lines"),
        (_clipped, 2.4, (4, 0.3, 2), "IfcBooleanClippingResult"),
        (lambda file: file.extruded([(0, 0), (4, 0), (4, 0.3), (0, 0.4)]), 4.2, (4, 0.4, 3), "one thickness"),
        (lambda file: file.extruded([(0, 0), (4, 0), (4, 0.3)]), 1.8, (4, 0.3, 3), "3 corners"),
    ],
    ids=["round end", "clipped", "wedge", "triangle"],
)
def test_every_other_body_stays_as_it_is(read_as, said, body, volume, high, why):
    file = _File()
    file.wall(body(file))
    read_as(file, ada.Shape, volume, (0, 0, 0), high)
    assert any(m.startswith('wall "wall" stays a shape: ') and why in m for m in said())


def test_a_leaning_extrusion_is_kept_as_it_is_stated(tmp_path, said):
    file = _File()
    file.wall(file.extruded(BESIDE, along=(0, 0.6, 0.8)))
    (obj,) = ada.from_ifc(file.write(tmp_path)).get_all_physical_objects()
    assert isinstance(obj, ada.Shape)
    assert np.allclose(obj.geom.geometry.extruded_direction, (0, 0.6, 0.8))
    assert any("not upright" in m for m in said())


def test_a_round_face_stays_a_cylinder(read_as, pinned_backend):
    file = _File()
    file.wall(_round_end(file))
    solid = read_as(file, ada.Shape, 3.6 + 1.5 * math.pi * 0.15**2, (0, 0, 0), (4.15, 0.3, 3)).solid_occ()
    kinds = [pinned_backend.face_surface_type(f).lower()[:3] for f in pinned_backend.faces(solid)]
    assert sorted(kinds) == ["cyl", *["pla"] * 5]


@pytest.mark.parametrize("window", [False, True], ids=["whole", "with a window"])
@pytest.mark.parametrize("gap", [0, 1], ids=["touching", "apart"])
def test_a_body_of_two_solids_keeps_both(read_as, said, gap, window):
    file = _File()
    ends = [[(x, y) for x, y in ((a, 0), (b, 0), (b, 0.3), (a, 0.3))] for a, b in ((0, 2.5), (2.5 + gap, 4))]
    wall = file.wall(*(file.extruded(e) for e in ends))
    if window:
        file.window(wall)
    volume = 0.9 * (4 - gap) - 0.3 * window
    read_as(file, ada.Shape, volume, (0, 0, 0), (4, 0.3, 3), solids=1 + gap)
    assert any("a body of 2 items" in m for m in said())
    assert any("read as one body, their union" in m for m in said())


def test_a_wall_without_an_axis_or_with_a_curved_one(read_as, said):
    for axis, why in ((None, "no axis"), ("arc", "not of straight lines")):
        file = _File()
        if axis is not None:
            circle = file.f.createIfcCircle(file.f.createIfcAxis2Placement2D(file.point(0, 0), None), 4.0)
            ends = [[file.f.create_entity("IfcParameterValue", v)] for v in (0.0, 1.0)]
            axis = file.f.createIfcTrimmedCurve(circle, *ends, True, "PARAMETER")
        file.wall(file.extruded(BESIDE), axis=axis)
        read_as(file, ada.Shape, 3.6, (0, 0, 0), (4, 0.3, 3))
        assert any(why in m for m in said())


SLOPED = ((0, 0, 0), (4, 0, 1))


@pytest.mark.parametrize(
    "axis, why",
    [
        (lambda file: file.polyline(*SLOPED), "not level"),
        (lambda file: _trimmed(file, "PARAMETER", *SLOPED), "not level"),
        (lambda file: _trimmed(file, "CARTESIAN", *SLOPED), "not level"),
        (lambda file: _indexed(file, SLOPED), "not level"),
        (lambda file: _indexed(file, SLOPED, ((1, 2),)), "not level"),
        (lambda file: _indexed(file, ((0, 0), (1, 0), (3, 0), (4, 0)), ((1, 2), (3, 4))), "not connected"),
        (lambda file: file.f.createIfcPolyline([]), "no points"),
        (
            lambda file: file.f.createIfcIndexedPolyCurve(file.f.createIfcCartesianPointList2D([]), None, False),
            "no points",
        ),
    ],
    ids=[
        "sloped polyline",
        "sloped line trimmed by parameters",
        "sloped line trimmed by points",
        "sloped points",
        "sloped indexed line",
        "gap",
        "empty polyline",
        "empty indexed curve",
    ],
)
def test_an_axis_that_states_no_wall(read_as, said, axis, why):
    file = _File()
    file.wall(file.extruded(BESIDE), axis=axis(file))
    read_as(file, ada.Shape, 3.6, (0, 0, 0), (4, 0.3, 3))
    assert any(m.startswith('wall "wall" stays a shape: ') and why in m for m in said())


@pytest.mark.parametrize("why", ["no axis", "another error"])
def test_every_wall_that_stays_a_shape_has_its_body(read_as, monkeypatch, why):
    from ada.cadit.ifc.read import read_physical_objects

    def fails(*_):
        raise RuntimeError("another error")

    monkeypatch.setattr(Config(), "ifc_import_shape_geom", False)
    if why == "another error":
        monkeypatch.setattr(read_physical_objects, "import_ifc_wall", fails)
    file = _File()
    file.wall(file.extruded(BESIDE), axis=None if why == "no axis" else ALONG_X)
    read_as(file, ada.Shape, 3.6, (0, 0, 0), (4, 0.3, 3))


def test_a_wall_that_stays_a_shape_has_its_body_also_where_shapes_are_read_without(read_as, monkeypatch):
    monkeypatch.setattr(Config(), "ifc_import_shape_geom", False)
    file = _File()
    file.wall(file.extruded(MITRED))
    read_as(file, ada.Shape, 3.33, (0, 0, 0), (4, 0.3, 3))


@pytest.mark.parametrize("window", [False, True], ids=["whole", "with a window"])
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("outline", [CENTRED, BESIDE, MITRED], ids=["centred", "beside the axis", "mitred"])
def test_both_readers_give_the_same_body(tmp_path, pinned_backend, outline, mm, window):
    file = _File(mm)
    wall = file.wall(file.extruded(outline), placement=file.placed((10, 20, 3), x=(3, 4, 0)))
    if window:
        file.window(wall)
    path, bodies = file.write(tmp_path), []
    for reader in (None, "native"):
        (obj,) = ada.from_ifc(path, reader=reader).get_all_physical_objects()
        # The native reader leaves the body as the file has it, and states its place and unit beside it
        geometry = obj.solid_geom()
        (m,) = geometry.transforms or [obj.world_matrix()]
        solid = pinned_backend.build(replace(geometry, transforms=None))
        centre = m @ (*pinned_backend.center_of_mass(solid), 1.0)
        bodies.append([pinned_backend.volume(solid) * np.linalg.det(m[:3, :3]), *centre[:3]])
    assert bodies[0] == pytest.approx(bodies[1], abs=1e-6)


# ---- what is not the body ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("outline, volume", [(BESIDE, 3.6), (MITRED, 3.33)], ids=["a wall", "a shape"])
def test_a_wall_keeps_its_colour_and_properties(read_as, outline, volume):
    file = _File()
    body = file.extruded(outline)
    file.colour(body, 1.0, 0.0, 0.0)
    file.properties(file.wall(body), "Of the wall", rating=0.5)
    obj = read_as(file, ada.Shape if outline is MITRED else ada.Wall, volume, (0, 0, 0), (4, 0.3, 3))

    assert obj.color.rgb == (1.0, 0.0, 0.0)
    assert obj.metadata == {"Of the wall": {"rating": 0.5}}


def test_a_thickness_without_an_offset_does_not_replace_the_body(read_as):
    file = _File()
    file.properties(file.wall(file.extruded(BESIDE)), thickness=0.1)
    read_as(file, ada.Wall, 3.6, (0, 0, 0), (4, 0.3, 3))


def test_a_wall_of_several_layers(read_as, said):
    file = _File()
    file.material(file.wall(file.extruded(MITRED)), "brick", "wool", "board", layers=True)
    shape = read_as(file, ada.Shape, 3.33, (0, 0, 0), (4, 0.3, 3))
    assert shape.material.name == "brick"
    assert any("'board', 'wool'" in m for m in said())

    file = _File()
    file.material(file.wall(file.extruded(BESIDE)), "brick", "wool", "board", layers=True)
    assert read_as(file, ada.Wall, 3.6, (0, 0, 0), (4, 0.3, 3)).thickness == pytest.approx(0.3)


def test_a_shape_has_the_material_of_its_wall_type(read_as):
    file = _File()
    wall = file.wall(file.extruded(MITRED))
    of_type = file.rooted("IfcWallType", Name="type", PredefinedType="SOLIDWALL")
    file.rooted("IfcRelDefinesByType", RelatedObjects=[wall], RelatingType=of_type)
    file.material(of_type, "brick")
    assert read_as(file, ada.Shape, 3.33, (0, 0, 0), (4, 0.3, 3)).material.name == "brick"


def test_a_wall_that_cannot_be_read_is_reported(tmp_path, monkeypatch):
    from ada.cadit.ifc.read import read_shapes

    def none(*_):
        raise RuntimeError("no kernel")

    monkeypatch.setattr(read_shapes, "_kernel_occ_shape", none)
    file = _File()
    line = file.f.createIfcPolyline([file.point(0, 0, 0), file.point(1, 0, 0)])
    beside = file.f.createIfcOffsetCurve3D(line, 1.0, False, file.direction(0, 0, 1))
    file.wall(file.f.create_entity("IfcSweptDiskSolid", Directrix=beside, Radius=0.1))
    with conversion_report.collect() as report:
        assembly = ada.from_ifc(file.write(tmp_path))
    assert not list(assembly.get_all_physical_objects())
    (finding,) = report.findings
    assert (finding.kind, finding.keyword, finding.subject) == ("omitted", "IfcWall", "wall")


# ---- a wall that stays a shape, written again ------------------------------------------------------------------------
def _of_polyline(file, a, b):
    return file.extruded([(a, 0), (b, 0), (b, 0.3), (a, 0.3)])


def _of_indexed(file, a, b):
    curve = _indexed(file, ((a, 0), (b, 0), (b, 0.3), (a, 0.3)), ((1, 2, 3, 4, 1),))
    return file.extruded(file.f.createIfcArbitraryClosedProfileDef("AREA", None, curve))


def _of_rectangle(file, a, b):
    place = file.f.createIfcAxis2Placement2D(file.point((a + b) / 2, 0.15), None)
    return file.extruded(file.f.createIfcRectangleProfileDef("AREA", None, place, float(b - a), 0.3))


def _clipped_at_1(file, body):
    half_space = file.f.createIfcHalfSpaceSolid(file.f.createIfcPlane(file.axes((0, 0, 1))), False)
    return file.f.createIfcBooleanClippingResult("DIFFERENCE", body, half_space)


#: From the outlines: the items of the body, and the volume of them together
BODIES = {
    "two solids": (lambda file, of: [of(file, 0, 2), of(file, 3, 4)], 2.7),
    "one of them clipped": (lambda file, of: [of(file, 0, 2), _clipped_at_1(file, of(file, 3, 4))], 2.1),
    "the first clipped": (lambda file, of: [_clipped_at_1(file, of(file, 0, 2)), of(file, 3, 4)], 1.5),
}
OUTLINES = {"polyline": _of_polyline, "indexed": _of_indexed, "rectangle": _of_rectangle}


def _extent(backend, shape):
    corners = np.asarray(backend.tessellate(shape, 0.001).positions, dtype=float).reshape(-1, 3)
    return [*corners.min(axis=0), *corners.max(axis=0)]


def _new_model(path, mirrored=False):
    """The wall of the file in a model that has nothing of the file"""
    (wall,) = ada.from_ifc(path).get_all_physical_objects()
    place = ada.Placement((0, 0, 0), xdir=(1, 0, 0), ydir=(0, -1 if mirrored else 1, 0), zdir=(0, 0, 1))
    return ada.Assembly("model") / (ada.Part("part", placement=place) / wall)


@pytest.mark.parametrize("window", [False, True], ids=["whole", "with a window"])
@pytest.mark.parametrize("place", ["at the origin", "turned", "mirrored"])
@pytest.mark.parametrize("outline", OUTLINES)
@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("writer", ["native", "ifcopenshell", "streaming"])
def test_a_wall_of_several_solids_is_written_whole(tmp_path, pinned_backend, writer, body, outline, place, window):
    file = _File()
    items, volume = BODIES[body]
    items = items(file, OUTLINES[outline])
    file.colour(items[0], 1.0, 0.0, 0.0)
    wall = file.wall(*items, placement=file.placed((10, 20, 3), x=(3, 4, 0)) if place == "turned" else None)
    if window:  # in what the clips leave
        file.opening(wall, file.extruded([(0.5, -1), (1, -1), (1, 1), (0.5, 1)], 0.5, file.axes((0, 0, 0.25))))
        volume -= 0.075
    model = _new_model(file.write(tmp_path), mirrored=place == "mirrored")
    (before,) = model.get_all_physical_objects()
    extent = _extent(pinned_backend, _body(before))

    options = {"streaming": True} if writer == "streaming" else {"writer": writer}
    model.to_ifc(tmp_path / "written.ifc", **options)
    (after,) = ada.from_ifc(tmp_path / "written.ifc").get_all_physical_objects()
    shape = _body(after)
    assert pinned_backend.volume(_body(before)) == pytest.approx(volume, rel=1e-6)
    assert pinned_backend.volume(shape) == pytest.approx(volume, rel=1e-6)
    assert _extent(pinned_backend, shape) == pytest.approx(extent, abs=1e-5)
    assert after.color.rgb == pytest.approx((1.0, 0.0, 0.0))

    if writer != "native":
        written = ifcopenshell.open(str(tmp_path / "written.ifc"))
        assert not written.by_type("IfcTessellatedItem")
        assert len(written.by_type("IfcExtrudedAreaSolid")) == 2 + window


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
def test_a_mapped_and_clipped_wall_with_a_window_keeps_its_clip(tmp_path, pinned_backend, writer):
    file = _File()
    body = file.f.createIfcShapeRepresentation(
        file.context, "Body", "Clipping", [_clipped_at_1(file, _of_polyline(file, 0, 2))]
    )
    source = file.f.createIfcRepresentationMap(file.axes(), body)
    moved = file.f.create_entity("IfcCartesianTransformationOperator3D", LocalOrigin=file.point(5, 0, 0), Scale=1.0)
    wall = file.wall(file.f.createIfcMappedItem(source, moved))
    file.opening(wall, file.extruded([(5.5, -1), (6, -1), (6, 1), (5.5, 1)], 0.5, file.axes((0, 0, 0.25))))
    _new_model(file.write(tmp_path)).to_ifc(tmp_path / "written.ifc", writer=writer)
    (after,) = ada.from_ifc(tmp_path / "written.ifc").get_all_physical_objects()
    assert pinned_backend.volume(_body(after)) == pytest.approx(0.6 - 0.075, rel=1e-6)


@pytest.mark.parametrize("body", BODIES)
def test_a_wall_of_several_solids_in_glb_and_step(tmp_path, pinned_backend, body):
    trimesh = pytest.importorskip("trimesh")
    file = _File()
    items, volume = BODIES[body]
    file.wall(*items(file, _of_polyline))
    path = file.write(tmp_path)

    occ_solid_cache.clear()
    ada.from_ifc(path).to_gltf(tmp_path / "wall.glb")
    mesh = trimesh.load(tmp_path / "wall.glb", force="mesh")
    assert abs(mesh.volume) == pytest.approx(volume, rel=1e-5)

    occ_solid_cache.clear()
    ada.from_ifc(path).to_stp(tmp_path / "wall.stp")
    read = pinned_backend.read_step_shapes((tmp_path / "wall.stp").read_bytes(), "M")
    compounds = [r.shape for r in read if len(pinned_backend.solids(r.shape)) > 1]
    step_solids = [s for sh in (compounds[:1] or [r.shape for r in read]) for s in pinned_backend.solids(sh)]
    assert len(step_solids) == 2
    assert sum(pinned_backend.volume(s) for s in step_solids) == pytest.approx(volume, rel=1e-6)


# ---- what adapy wrote ----------------------------------------------------------------------------------------------
def _matrix(obj):
    m = obj.world_matrix()
    return np.eye(4) if m is None else m


@pytest.mark.parametrize(
    "points, thickness, offset, placement",
    [
        ([(0, 0, 0), (4, 0, 0)], 0.2, 0.0, None),
        ([(0, 0, 0), (5, 0, 0), (5, 5, 0)], 0.15, -0.075, None),
        ([(1, 1, 0), (1, 5, 0), (6, 5, 0)], 0.2, 0.07, ((3, 4, 5), (0, 1, 0), (0, 0, 1))),
        ([(0, 0, 0), (4, 0, 0), (6, 3, 0)], 0.3, 0.15, ((3, 4, 5), (0, 1, 0), (0, 0, 1))),
    ],
)
def test_a_wall_adapy_wrote_is_read_by_its_properties(tmp_path, points, thickness, offset, placement):
    place = {} if placement is None else {"placement": ada.Placement(placement[0], placement[1], zdir=placement[2])}
    wall = ada.Wall("wall", points, 3.0, thickness, offset=offset, color="red", **place)
    (ada.Assembly() / (ada.Part("part") / wall)).to_ifc(tmp_path / "wall.ifc", writer="ifcopenshell")
    (read,) = ada.from_ifc(tmp_path / "wall.ifc").get_all_physical_objects()

    assert type(read) is ada.Wall
    assert (read.name, read.guid, read.height, read.thickness, read.offset) == ("wall", wall.guid, 3, thickness, offset)
    assert np.allclose(read.points, points)
    assert np.allclose(_matrix(read), _matrix(wall))
