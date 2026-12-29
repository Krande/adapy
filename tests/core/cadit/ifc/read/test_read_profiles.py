"""The profile of a swept solid read as what it is: with its void, its radii and its place.

Each file has one element that is no beam, so that its solid is read and not a section. The CAD backends build a plain
extrusion along the z axis of its position whatever its direction is, so where the direction matters the geometry that
was read is compared, not only the solid built from it."""

from __future__ import annotations

import logging
import math
import tracemalloc

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest

import ada
from ada.base.ifc_types import IFC_ENTITY_KEY
from ada.cad import active_backend
from ada.cadit.ifc.read.geom.surfaces import get_surface
from ada.cadit.ifc.read.read_plates import _plate_outline
from ada.config import Config, logger
from ada.geom import curves as geo_cu
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.solids import ExtrudedAreaSolid
from ada.geom.surfaces import ArbitraryProfileDef, ProfileType

pytestmark = pytest.mark.adacpp

LENGTH = 3.0
#: What a rounded corner of radius 1 takes from a sharp one.
CORNER = 1.0 - math.pi / 4.0

#: name -> (class, dimensions, area, arcs or circles in the outlines)
PROFILES = {
    "tube": ("IfcCircleHollowProfileDef", {"Radius": 0.1, "WallThickness": 0.01}, math.pi * (0.1**2 - 0.09**2), 2),
    "box": ("IfcRectangleHollowProfileDef", {"XDim": 0.3, "YDim": 0.2, "WallThickness": 0.01}, 0.06 - 0.28 * 0.18, 0),
    "round box": (
        "IfcRectangleHollowProfileDef",
        {"XDim": 0.3, "YDim": 0.2, "WallThickness": 0.01, "InnerFilletRadius": 0.01, "OuterFilletRadius": 0.02},
        0.06 - 0.28 * 0.18 + 4 * CORNER * (0.01**2 - 0.02**2),
        8,
    ),
    "box round outside": (
        "IfcRectangleHollowProfileDef",
        {"XDim": 0.3, "YDim": 0.2, "WallThickness": 0.01, "OuterFilletRadius": 0.02},
        0.06 - 0.28 * 0.18 - 4 * CORNER * 0.02**2,
        4,
    ),
    "round bar": (
        "IfcRoundedRectangleProfileDef",
        {"XDim": 0.3, "YDim": 0.2, "RoundingRadius": 0.1},  # half its height: no straight side is left there
        0.06 - 4 * CORNER * 0.1**2,
        4,
    ),
    "I": (
        "IfcIShapeProfileDef",
        {"OverallWidth": 0.1, "OverallDepth": 0.2, "WebThickness": 0.006, "FlangeThickness": 0.01}
        | {"FilletRadius": 0.012},
        2 * 0.001 + 0.18 * 0.006 + 4 * CORNER * 0.012**2,
        4,
    ),
    "I of two flanges": (
        "IfcAsymmetricIShapeProfileDef",
        {"BottomFlangeWidth": 0.1, "OverallDepth": 0.2, "WebThickness": 0.006, "BottomFlangeThickness": 0.01}
        | {"BottomFlangeFilletRadius": 0.012, "TopFlangeWidth": 0.08, "TopFlangeThickness": 0.008},
        0.001 + 0.08 * 0.008 + 0.182 * 0.006 + 2 * CORNER * 0.012**2,
        2,
    ),
    "T": (
        "IfcTShapeProfileDef",
        {"Depth": 0.2, "FlangeWidth": 0.1, "WebThickness": 0.006, "FlangeThickness": 0.01}
        | {"FilletRadius": 0.012, "FlangeEdgeRadius": 0.004, "WebEdgeRadius": 0.002},
        0.001 + 0.19 * 0.006 + 2 * CORNER * (0.012**2 - 0.004**2 - 0.002**2),
        6,
    ),
    "U": (
        "IfcUShapeProfileDef",
        {"Depth": 0.2, "FlangeWidth": 0.08, "WebThickness": 0.006, "FlangeThickness": 0.01}
        | {"FilletRadius": 0.012, "EdgeRadius": 0.004},
        2 * 0.0008 + 0.18 * 0.006 + 2 * CORNER * (0.012**2 - 0.004**2),
        4,
    ),
}


class _File:
    def __init__(self, schema="IFC4X3_ADD2"):
        self.f = ifcopenshell.file(schema=schema)

    def point(self, *c):
        return self.f.createIfcCartesianPoint([float(v) for v in c])

    def direction(self, *c):
        return self.f.createIfcDirection([float(v) for v in c])

    def place(self):
        return self.f.createIfcAxis2Placement3D(self.point(0, 0, 0), self.direction(0, 0, 1), self.direction(1, 0, 0))

    def profile(self, name, at=None, turned=(1, 0)):
        kind, dimensions, *_ = PROFILES[name]
        position = at and self.f.createIfcAxis2Placement2D(self.point(*at), self.direction(*turned))
        return self.f.create_entity(kind, ProfileType="AREA", Position=position, **dimensions)

    def extruded(self, profile, length=LENGTH):
        return self.f.createIfcExtrudedAreaSolid(profile, self.place(), self.direction(0, 0, 1), length)

    def write(self, path, solid, opening=None, kind="IfcBuildingElementProxy"):
        f, new = self.f, ifcopenshell.guid.new
        context = f.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-6, self.place(), None)
        units = [f.createIfcSIUnit(None, "LENGTHUNIT", None, "METRE"), f.createIfcSIUnit(None, "PLANEANGLEUNIT", None, "RADIAN")]  # fmt: skip
        project = f.create_entity("IfcProject", new(), Name="p")
        project.RepresentationContexts, project.UnitsInContext = [context], f.createIfcUnitAssignment(units)
        site = f.create_entity("IfcSite", new(), Name="s")
        f.create_entity("IfcRelAggregates", new(), RelatingObject=project, RelatedObjects=[site])

        def product(cls, name, item):
            body = f.createIfcShapeRepresentation(context, "Body", "SweptSolid", [item])
            shape = f.createIfcProductDefinitionShape(None, None, [body])
            at = f.createIfcLocalPlacement(None, self.place())
            return f.create_entity(cls, new(), Name=name, ObjectPlacement=at, Representation=shape)

        made = product(kind, "solid", solid)
        f.create_entity("IfcRelContainedInSpatialStructure", new(), RelatedElements=[made], RelatingStructure=site)
        if opening is not None:
            hole = product("IfcOpeningElement", "hole", opening)
            f.create_entity("IfcRelVoidsElement", new(), RelatingBuildingElement=made, RelatedOpeningElement=hole)
        f.write(str(path))
        return path


def _solid(path, reader=None):
    model = ada.from_ifc(path, reader=reader)
    (read,) = model.get_all_physical_objects()
    return active_backend(), read.solid_occ()


def _volume(path, reader=None) -> float:
    backend, solid = _solid(path, reader)
    return backend.volume(solid)


def _curved(profile) -> int:
    curves = [profile.outer_curve, *profile.inner_curves]
    whole = sum(isinstance(c, geo_cu.Circle) for c in curves)
    return whole + sum(isinstance(s, geo_cu.ArcLine) for c in curves for s in getattr(c, "segments", ()))


@pytest.mark.parametrize("name", PROFILES)
def test_the_solid_has_the_volume_of_its_profile_and_exact_arcs(tmp_path, name):
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile(name)))

    _, _, area, curved = PROFILES[name]
    assert _volume(path) == pytest.approx(area * LENGTH, rel=1e-6)
    assert _curved(get_surface(made.f.by_type("IfcParameterizedProfileDef")[0])) == curved


@pytest.mark.parametrize("name", ["tube", "box"])
def test_the_native_reader_keeps_the_void_too(tmp_path, name):
    """It states a round profile by a polygon."""
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile(name)))
    assert _volume(path, "native") == pytest.approx(PROFILES[name][2] * LENGTH, rel=0.02 if name == "tube" else 1e-6)


def test_the_asymmetric_profile_of_ifc2x3_keeps_its_top_flange(tmp_path):
    """There it is a subtype of the symmetric one, and gives the top flange no thickness of its own."""
    made = _File("IFC2X3")
    dimensions = dict(OverallWidth=0.1, OverallDepth=0.2, WebThickness=0.006, FlangeThickness=0.01, TopFlangeWidth=0.06)
    profile = made.f.create_entity("IfcAsymmetricIShapeProfileDef", ProfileType="AREA", **dimensions)
    path = made.write(tmp_path / "a.ifc", made.extruded(profile))
    assert _volume(path) == pytest.approx((0.001 + 0.0006 + 0.18 * 0.006) * LENGTH, rel=1e-6)


def test_the_symmetric_profile_of_ifc2x3_is_read(tmp_path):
    """It has no radius and no slope for the edge of the flange."""
    made = _File("IFC2X3")
    dimensions = dict(OverallWidth=0.1, OverallDepth=0.2, WebThickness=0.006, FlangeThickness=0.01)
    path = made.write(
        tmp_path / "a.ifc", made.extruded(made.f.create_entity("IfcIShapeProfileDef", ProfileType="AREA", **dimensions))
    )
    assert _volume(path) == pytest.approx((2 * 0.001 + 0.18 * 0.006) * LENGTH, rel=1e-6)


@pytest.mark.parametrize("name", PROFILES)
def test_a_profile_is_where_its_position_puts_it(tmp_path, name):
    """Moved by (0.5, 0.25) and turned a quarter: what was along x is along y."""
    made = _File()
    path = made.write(tmp_path / "a.ifc", made.extruded(made.profile(name, at=(0.5, 0.25), turned=(0, 1))))
    given = PROFILES[name][1]
    width = given.get("XDim") or 2 * given.get("Radius", 0) or max(v for k, v in given.items() if "Width" in k)
    depth = given.get("YDim") or 2 * given.get("Radius", 0) or given.get("Depth") or given["OverallDepth"]

    backend, solid = _solid(path)
    low, high = np.reshape(backend.bbox(solid), (2, 3))
    assert (low + high)[:2] / 2 == pytest.approx([0.5, 0.25], abs=1e-6)
    assert (high - low)[:2] == pytest.approx([depth, width], abs=1e-6)


def test_a_derived_profile_keeps_the_void_of_its_parent(tmp_path):
    """Twice as large, and moved."""
    made = _File()
    operator = made.f.createIfcCartesianTransformationOperator2D(None, None, made.point(0.5, 0), 2.0)
    profile = made.f.createIfcDerivedProfileDef("AREA", None, made.profile("tube"), operator)
    path = made.write(tmp_path / "a.ifc", made.extruded(profile))

    backend, solid = _solid(path)
    assert backend.volume(solid) == pytest.approx(4 * PROFILES["tube"][2] * LENGTH, rel=1e-6)
    assert _curved(get_surface(profile)) == 2
    assert backend.bbox(solid)[0] == pytest.approx(0.3, abs=1e-6)


def test_a_mirrored_profile_is_turned_over(tmp_path):
    """Its operator is not in the file. The parent has all of its area at x > 0."""
    made = _File()
    line = made.f.createIfcPolyline([made.point(*p) for p in ((0, 0), (0.2, 0), (0, 0.1), (0, 0))])
    parent = made.f.createIfcArbitraryClosedProfileDef("AREA", None, line)
    path = made.write(tmp_path / "a.ifc", made.extruded(made.f.createIfcMirroredProfileDef("AREA", None, parent)))

    backend, solid = _solid(path)
    assert backend.volume(solid) == pytest.approx(0.01 * LENGTH, rel=1e-6)
    box = backend.bbox(solid)
    assert (box[0], box[3]) == pytest.approx((-0.2, 0.0), abs=1e-6)


# -- the same in an opening ------------------------------------------------------------------------- #
def _with_opening(tmp_path, profile_of):
    made = _File()
    plate = made.f.createIfcRectangleProfileDef("AREA", None, None, 1.0, 1.0)
    return made.write(tmp_path / "a.ifc", made.extruded(plate, 0.1), made.extruded(profile_of(made), 0.1))


def test_an_opening_with_rounded_corners_is_cut_with_them(tmp_path):
    path = _with_opening(tmp_path, lambda made: made.profile("round bar"))
    assert _volume(path) == pytest.approx(0.1 * (1.0 - PROFILES["round bar"][2]), rel=1e-6)


def test_an_opening_of_edges_and_arcs_is_cut_with_its_arcs(tmp_path):
    def profile(made):
        r, k = 0.1, 0.1 * (1 - math.sqrt(0.5))
        points = [(0, 0), (0.4 - r, 0), (0.4 - k, k), (0.4, r), (0.4, 0.3), (0, 0.3)]
        parts = [made.f.createIfcLineIndex((1, 2)), made.f.createIfcArcIndex((2, 3, 4))]
        parts.append(made.f.createIfcLineIndex((4, 5, 6, 1)))
        points = made.f.createIfcCartesianPointList2D([tuple(map(float, p)) for p in points])
        return made.f.createIfcArbitraryClosedProfileDef("AREA", None, made.f.createIfcIndexedPolyCurve(points, parts))

    path = _with_opening(tmp_path, profile)
    assert _volume(path) == pytest.approx(0.1 * (1.0 - 0.12 + CORNER * 0.01), rel=1e-6)


@pytest.mark.parametrize("outline", ["box", "polygon with a void"])
def test_an_opening_round_a_core_does_not_take_the_core_away(tmp_path, monkeypatch, outline):
    """No cut of adapy's leaves a core standing: the opening is left out, and that is said."""
    from ada.cadit.ifc.read import read_openings

    said = []
    monkeypatch.setattr(read_openings.logger, "warning", said.append)

    def polygon(made):
        outer, inner = (
            made.f.createIfcPolyline([made.point(x * s, y * s) for x, y in ((0, 0), (1, 0), (0, 1), (0, 0))])
            for s in (0.4, 0.1)
        )
        return made.f.createIfcArbitraryProfileDefWithVoids("AREA", None, outer, [inner])

    path = _with_opening(tmp_path, polygon if outline != "box" else lambda made: made.profile("box"))
    assert _volume(path) == pytest.approx(0.1, rel=1e-6)
    assert any("not read; left out" in text for text in said)


RECTANGLE = [(0.0, 0.0), (0.4, 0.0), (0.4, 0.2), (0.0, 0.2)]
SMALL = [(0.1, 0.05), (0.3, 0.05), (0.3, 0.15), (0.1, 0.15)]


@pytest.fixture
def warnings(caplog):
    """The messages logged as warnings: adapy's logger hands nothing on to the root logger by itself."""
    logger.addHandler(caplog.handler)
    caplog.set_level(logging.WARNING, logger=logger.name)
    yield lambda: [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    logger.removeHandler(caplog.handler)


@pytest.fixture(params=[True, False], ids=["geometry of shapes read", "geometry of shapes left out"])
def import_shape_geom(request):
    before = Config().ifc_import_shape_geom
    Config().ifc_import_shape_geom = request.param
    yield request.param
    Config().ifc_import_shape_geom = before


class _Outlines(_File):
    def line(self, points):
        return self.f.createIfcPolyline([self.point(*p) for p in [*points, points[0]]])

    def straight(self, points):
        """The same as :meth:`line`, as the class that adapy writes."""
        after = [*range(2, len(points) + 1), 1]
        return self.arcs(points, *zip(range(1, len(points) + 1), after))

    def arcs(self, points, *segments):
        parts = [self.f.create_entity("IfcArcIndex" if len(s) == 3 else "IfcLineIndex", s) for s in segments]
        return self.f.createIfcIndexedPolyCurve(self.f.createIfcCartesianPointList2D(points), parts, False)

    def outline(self, curve, voids=()):
        if voids:
            return self.f.createIfcArbitraryProfileDefWithVoids("AREA", None, curve, list(voids))
        return self.f.createIfcArbitraryClosedProfileDef("AREA", None, curve)

    def at(self, x, y):
        return self.f.createIfcAxis2Placement2D(self.point(x, y))

    def along(self, profile, depth, *direction):
        solid = self.extruded(profile, depth)
        solid.ExtrudedDirection = self.direction(*direction)
        return solid

    def plate(self, path, solid, material=True):
        """A file with the solid as an IfcPlate. One without a material is no Plate of adapy's."""
        self.write(path, solid, kind="IfcPlate")
        if material:
            relation = self.f.create_entity("IfcRelAssociatesMaterial", ifcopenshell.guid.new())
            relation.RelatedObjects, relation.RelatingMaterial = self.f.by_type("IfcPlate"), self.f.createIfcMaterial(
                "S355"
            )
            self.f.write(str(path))
        return path

    def slot(self):
        """0.2 between the middles of two half circles of radius 0.05."""
        points = [(-0.1, -0.05), (0.1, -0.05), (0.15, 0.0), (0.1, 0.05), (-0.1, 0.05), (-0.15, 0.0)]
        return self.arcs(points, (1, 2), (2, 3, 4), (4, 5), (5, 6, 1))

    def rounded(self):
        """0.4 x 0.2 with one corner of radius 0.05."""
        s = 0.05 * math.sqrt(0.5)
        points = [(0.0, 0.0), (0.4, 0.0), (0.4, 0.15), (0.35 + s, 0.15 + s), (0.35, 0.2), (0.0, 0.2)]
        return self.arcs(points, (1, 2), (2, 3), (3, 4, 5), (5, 6), (6, 1))


def _read(path):
    (element,) = ada.from_ifc(path).get_all_physical_objects()
    return element


def _box(element):
    backend = active_backend()
    return np.array(backend.bbox(element.solid_occ())).round(5).tolist()


# ---- elements of the class IfcPlate --------------------------------------------------------------------------------


@pytest.mark.parametrize("direction", [(0, 0, -1), (0.6, 0, 0.8), (0, 0.6, -0.8)], ids=["reversed", "oblique", "both"])
@pytest.mark.parametrize("profile", ["outline", "rectangle with a position"])
def test_a_plate_not_extruded_along_its_normal_keeps_its_direction(tmp_path, profile, direction):
    f = _Outlines()
    if profile == "outline":
        area = f.outline(f.straight(RECTANGLE))
    else:
        area = f.f.createIfcRectangleProfileDef("AREA", None, f.at(0.2, 0.1), 0.4, 0.2)
    solid = f.along(area, 0.02, *direction)
    solid.Position.Location = f.point(1, 2, 3)

    read = _read(f.plate(tmp_path / "p.ifc", solid))

    assert not isinstance(read, ada.Plate)  # it has no direction of its own
    body = read.geom.geometry
    assert type(body) is ExtrudedAreaSolid
    assert list(body.extruded_direction) == pytest.approx(direction)
    assert list(body.position.location) == pytest.approx([1, 2, 3])
    assert body.depth == pytest.approx(0.02)
    corners = np.array([s.start for s in body.swept_area.outer_curve.segments])[:, :2]
    assert [*corners.min(axis=0), *corners.max(axis=0)] == pytest.approx([0, 0, 0.4, 0.2])


@pytest.mark.parametrize("outline", ["straight", "rounded"])
def test_a_plate_extruded_along_its_normal_is_a_plate(tmp_path, outline):
    f = _Outlines()
    curve = f.straight(RECTANGLE) if outline == "straight" else f.rounded()
    read = _read(f.plate(tmp_path / "p.ifc", f.extruded(f.outline(curve), 0.02)))

    assert isinstance(read, ada.Plate)
    area = 0.08 - (0.05**2 * (1 - math.pi / 4) if outline == "rounded" else 0.0)
    assert active_backend().volume(read.solid_occ()) == pytest.approx(area * 0.02, rel=1e-6)
    assert _box(read) == [0, 0, 0, 0.4, 0.2, 0.02]


def _comb(teeth: int, rounded: bool = False) -> geo_cu.IndexedPolyCurve:
    """Four corners and four more for each tooth, all right angles, one of them with a radius of 0.25 if ``rounded``."""
    points = [(0.0, 0.0)]
    for x in range(teeth):
        points += [(x, 1.0), (x, 1.5), (x + 0.5, 1.5), (x + 0.5, 1.0)]
    points = [tuple(map(float, p)) for p in [*points, (teeth, 1.0), (teeth, 0.0)]]
    edges = [geo_cu.Edge(a, b) for a, b in zip(points, points[1:] + points[:1])]
    if rounded:
        x, s = float(teeth), 0.25 * math.sqrt(0.5)
        arc = geo_cu.ArcLine((x, 0.25), (x - 0.25 + s, 0.25 - s), (x - 0.25, 0.0))
        edges[-2:] = [geo_cu.Edge((x, 1.0), arc.start), arc, geo_cu.Edge(arc.end, points[0])]
    return geo_cu.IndexedPolyCurve(edges)


def _extruded(outline) -> ExtrudedAreaSolid:
    profile = ArbitraryProfileDef(ProfileType.AREA, outline)
    return ExtrudedAreaSolid(profile, Axis2Placement3D(), 0.02, Direction(0, 0, 1))


@pytest.mark.parametrize("rounded", [False, True], ids=["straight", "one rounded corner"])
def test_the_memory_for_a_plate_outline_does_not_grow_with_the_square_of_its_corners(rounded):
    """A table of the distances between all corners takes about 400 MB here, and 16 times that for 6000 corners."""
    solid = _extruded(_comb(375, rounded))
    tracemalloc.start()
    try:
        points = _plate_outline(solid)
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert len(points) == 1503
    assert [p[2] for p in points if len(p) == 3] == pytest.approx([0.25] if rounded else [])
    assert peak < 20e6


def test_a_half_circle_among_many_corners_is_no_plate_outline():
    outline = _comb(375)
    outline.segments[-2] = geo_cu.ArcLine((375.0, 1.0), (375.5, 0.5), (375.0, 0.0))
    assert _plate_outline(_extruded(outline)) is None


@pytest.mark.parametrize("value", [math.nan, math.inf])
def test_a_coordinate_that_is_no_number_is_no_plate_outline(value):
    corners = [(0.0, 0.0), (1.0, 0.0), (value, 1.0), (0.0, 1.0)]
    outline = geo_cu.IndexedPolyCurve([geo_cu.Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
    assert _plate_outline(_extruded(outline)) is None


def test_an_outline_that_is_not_closed_is_no_plate_outline():
    """The corners are the starts of its edges, so the last point would be lost."""
    corners = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    outline = geo_cu.IndexedPolyCurve([geo_cu.Edge(a, b) for a, b in zip(corners, corners[1:])])
    assert _plate_outline(_extruded(outline)) is None


@pytest.mark.parametrize("extra", [[(0.0, 0.0)], [(0.0, 0.5)], [(0.0, 1.0)]], ids=["closing", "collinear", "repeated"])
def test_a_repeated_or_a_collinear_point_makes_no_other_outline(extra):
    corners = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), *extra]
    outline = geo_cu.IndexedPolyCurve([geo_cu.Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
    points = _plate_outline(_extruded(outline))
    assert [tuple(p)[:2] for p in points] == corners


#: name -> (profile, area) of elements of the class IfcPlate that adapy's Plate can't be
NO_PLATES = {
    "hollow rectangle": (lambda f: f.f.createIfcRectangleHollowProfileDef("AREA", None, None, 0.4, 0.2, 0.02), 0.0224),
    "outline with a void": (lambda f: f.outline(f.straight(RECTANGLE), [f.straight(SMALL)]), 0.06),
    "tube": (lambda f: f.f.createIfcCircleHollowProfileDef("AREA", None, None, 0.1, 0.02), math.pi * 0.0036),
    "circle off the middle": (
        lambda f: f.f.createIfcCircleProfileDef("AREA", None, f.at(1, 0), 0.1),
        math.pi * 0.01,
    ),
    "slot": (lambda f: f.outline(f.slot()), 0.02 + math.pi * 0.0025),
}


@pytest.mark.parametrize("material", [True, False], ids=["with a material", "without"])
@pytest.mark.parametrize("name", NO_PLATES)
def test_a_plate_with_a_void_or_a_round_outline_keeps_it(tmp_path, name, material, import_shape_geom, warnings):
    make, area = NO_PLATES[name]
    f = _Outlines()
    path = f.plate(tmp_path / "p.ifc", f.extruded(make(f), 1.0), material)

    assert _volume(path) == pytest.approx(area, rel=1e-6)
    assert not [w for w in warnings() if "failed" in w]


def test_a_plate_that_can_not_be_read_as_one_keeps_its_geometry(tmp_path, monkeypatch, import_shape_geom, warnings):
    """Without its shape there would be an element of no size, and nothing to show that."""
    from ada.cadit.ifc.read import read_physical_objects

    def broken(*args, **kwargs):
        raise ValueError("no plate")

    monkeypatch.setattr(read_physical_objects, "import_ifc_plate", broken)
    f = _Outlines()
    path = f.plate(tmp_path / "p.ifc", f.extruded(f.outline(f.line(RECTANGLE)), 0.02))

    assert _volume(path) == pytest.approx(0.0016)
    assert [w for w in warnings() if "no plate" in w]


# ---- derived profiles ----------------------------------------------------------------------------------------------


def _operator(f, scale=None, scale2=None, axis1=None, axis2=None, at=(0, 0)):
    values = [axis1 and f.direction(*axis1), axis2 and f.direction(*axis2), f.point(*at), scale]
    if scale2 is None:
        return f.f.create_entity("IfcCartesianTransformationOperator2D", *values)
    return f.f.create_entity("IfcCartesianTransformationOperator2DnonUniform", *values, scale2)


def _parent(f, name):
    if name == "rectangle":
        return f.f.createIfcRectangleProfileDef("AREA", None, None, 0.4, 0.2)
    if name == "circle":
        return f.f.createIfcCircleProfileDef("AREA", None, None, 0.1)
    corners = np.array(RECTANGLE) - (0.2, 0.1)
    return f.outline(f.line(corners.tolist()))


#: name -> (operator, the box of a rectangle of 0.4 x 0.2 about the origin under it)
OPERATORS = {
    "second scale": ({"scale": 1.0, "scale2": 3.0}, (-0.2, -0.3, 0.2, 0.3)),
    "both scales": ({"scale": 2.0, "scale2": 0.5}, (-0.4, -0.05, 0.4, 0.05)),
    "scales, turned": ({"scale": 1.0, "scale2": 3.0, "axis1": (0, 1)}, (-0.3, -0.2, 0.3, 0.2)),
    "second scale only": ({"scale2": 3.0}, (-0.2, -0.3, 0.2, 0.3)),
    "axes not at right angles": ({"axis1": (1, 0), "axis2": (1, 1)}, (-0.2, -0.1, 0.2, 0.1)),
    "second axis only": ({"axis2": (1, 0)}, (-0.1, -0.2, 0.1, 0.2)),
}


@pytest.mark.parametrize("parent", ["rectangle", "outline"])
@pytest.mark.parametrize("name", OPERATORS)
def test_a_derived_profile_has_both_scales_and_right_angles(tmp_path, name, parent):
    operator, (x0, y0, x1, y1) = OPERATORS[name]
    f = _Outlines()
    derived = f.f.createIfcDerivedProfileDef("AREA", None, _parent(f, parent), _operator(f, **operator, at=(1, 2)))
    read = _read(f.write(tmp_path / "d.ifc", f.extruded(derived, 1.0)))

    assert active_backend().volume(read.solid_occ()) == pytest.approx((x1 - x0) * (y1 - y0))
    assert _box(read) == pytest.approx([1 + x0, 2 + y0, 0, 1 + x1, 2 + y1, 1])


def test_an_axis_on_the_other_side_mirrors():
    """An L-shaped outline tells a mirrored one from a turned one."""
    f = _Outlines()
    corners = [(0, 0), (3, 0), (3, 1), (1, 1), (1, 2), (0, 2)]
    operator = _operator(f, 1.0, 2.0, axis1=(1, 0), axis2=(0.5, -1))
    parent = f.outline(f.line([tuple(map(float, c)) for c in corners]))
    read = get_surface(f.f.createIfcDerivedProfileDef("AREA", None, parent, operator))

    points = np.array([list(p)[:2] for p in read.outer_curve.points])
    assert {tuple(p) for p in points.round(9).tolist()} == {(x, -2.0 * y if y else 0.0) for x, y in corners}


def test_a_circle_under_two_scales_is_not_read_as_a_circle(tmp_path):
    """It is an ellipse: the reader refuses it, and what builds the solid instead gives it both its widths."""
    f = _Outlines()
    derived = f.f.createIfcDerivedProfileDef("AREA", None, _parent(f, "circle"), _operator(f, 1.0, 3.0))
    with pytest.raises(NotImplementedError, match="ellipse"):
        get_surface(derived)
    read = _read(f.write(tmp_path / "d.ifc", f.extruded(derived, 1.0)))

    assert active_backend().volume(read.solid_occ()) == pytest.approx(math.pi * 0.03, rel=0.02)
    assert _box(read) == pytest.approx([-0.1, -0.3, 0, 0.1, 0.3, 1], abs=0.01)


def test_a_circle_under_one_scale_stays_a_circle():
    f = _Outlines()
    operator = _operator(f, 3.0, 3.0, axis1=(0, 1), axis2=(1, 0))
    read = get_surface(f.f.createIfcDerivedProfileDef("AREA", None, _parent(f, "circle"), operator))
    assert isinstance(read.outer_curve, geo_cu.Circle)
    assert read.outer_curve.radius == pytest.approx(0.3)


# ---- openings ------------------------------------------------------------------------------------------------------


def _round_outline(f, corners: int):
    """Corners evenly round a circle of radius 0.1, the first of them rounded by an arc."""
    ring = [(0.1 * math.cos(a), 0.1 * math.sin(a)) for a in 2 * math.pi * np.arange(corners) / corners]
    (x, y), after, before = ring[0], np.array(ring[1]), np.array(ring[-1])
    corner = np.array((x, y))
    start, end = corner + 0.3 * (before - corner), corner + 0.3 * (after - corner)
    half = math.pi / corners  # between the edge and the line across the corner
    radius = 0.3 * float(np.linalg.norm(after - corner)) / math.tan(half)
    middle = (x - radius * (1 / math.cos(half) - 1), 0.0)
    points = [tuple(start.tolist()), middle, tuple(end.tolist()), *ring[1:]]
    lines = (*range(3, len(points) + 1), 1)
    area = corners / 2 * 0.01 * math.sin(2 * math.pi / corners)
    return f.arcs(points, (1, 2, 3), lines), area - radius**2 * (math.tan(half) - half)


def test_an_opening_of_many_corners_with_a_rounded_one_is_cut(tmp_path):
    f = _Outlines()
    curve, area = _round_outline(f, 22)
    host = f.extruded(f.f.createIfcRectangleProfileDef("AREA", None, None, 1.0, 1.0), 1.0)
    path = f.write(tmp_path / "o.ifc", host, opening=f.extruded(f.outline(curve), 1.0))

    assert _volume(path) == pytest.approx(1.0 - area, abs=1e-6)


@pytest.mark.parametrize("fault", ["no body", "no height", "an error of the reader"])
def test_an_opening_that_can_not_be_read_does_not_lose_its_element(tmp_path, monkeypatch, fault, warnings):
    from ada.cadit.ifc.read import read_openings

    f = _Outlines()
    host = f.extruded(f.f.createIfcRectangleProfileDef("AREA", None, None, 1.0, 1.0), 1.0)
    hole = f.extruded(f.outline(f.line(RECTANGLE)), 1.0)
    path = f.write(tmp_path / "o.ifc", host, opening=hole)
    (opening,) = f.f.by_type("IfcOpeningElement")
    if fault == "no body":
        opening.Representation = None
    elif fault == "no height":
        hole.Depth = 0.0
    else:
        monkeypatch.setattr(read_openings, "_circle", lambda pts: 1 / 0)
    f.f.write(str(path))

    read = _read(path)
    assert active_backend().volume(read.solid_occ()) == pytest.approx(1.0)
    assert [w for w in warnings() if '"hole"' in w and "left out" in w]


# ---- U profiles ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("name", [None, "UNP200"])
@pytest.mark.parametrize("at", [None, (0.5, 0.25)])
def test_a_u_profile_is_about_the_middle_of_its_box(tmp_path, name, at):
    f = _Outlines()
    position = at and f.at(*at)
    profile = f.f.createIfcUShapeProfileDef("AREA", name, position, 0.2, 0.08, 0.006, 0.01)
    read = _read(f.write(tmp_path / "u.ifc", f.extruded(profile, 1.0)))

    x, y = at or (0.0, 0.0)
    assert _box(read) == pytest.approx([x - 0.04, y - 0.1, 0, x + 0.04, y + 0.1, 1])


@pytest.mark.parametrize("kind", ["IfcBeam", "IfcColumn", "IfcMember"])
@pytest.mark.parametrize("writer", ["ifcopenshell", "native", "streaming"])
def test_a_channel_comes_back_where_it_was(tmp_path, kind, writer):
    """adapy's section has its origin on the back of the web, also in a file where the profile has no Position."""
    part = ada.Part("part")
    ends = {"x": ((0, 0, 0), (3, 0, 0)), "y": ((0, 1, 0), (0, 4, 0)), "z": ((0, 0, 1), (0, 0, 4)), "skew": ((1, 1, 1), (2, 3, 2))}  # fmt: skip
    for name, (a, b) in ends.items():
        beam = part.add_beam(ada.Beam(name, a, b, "UNP200"))
        if kind != "IfcBeam":
            beam.metadata[IFC_ENTITY_KEY] = {"entity": kind}
    model = ada.Assembly("model") / part
    path = tmp_path / "u.ifc"
    model.to_ifc(path, **({"streaming": True} if writer == "streaming" else {"writer": writer}))

    read = {o.name: o for o in ada.from_ifc(path).get_all_physical_objects()}
    assert set(read) == set(ends)
    for beam in part.beams:
        assert _box(read[beam.name]) == pytest.approx(_box(beam), abs=2e-4), beam.name


# ---- radii ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, dimensions, area",
    [
        ("IfcIShapeProfileDef", (0.1, 0.2, 0.006, 0.01, 0.2), 0.002 + 0.18 * 0.006),
        ("IfcTShapeProfileDef", (0.2, 0.1, 0.006, 0.01, 0.012, 0.02), 0.001 + 0.19 * 0.006),
        ("IfcUShapeProfileDef", (0.2, 0.08, 0.006, 0.01, 0.012, 0.3), 0.0016 + 0.18 * 0.006),
    ],
)
def test_radii_with_no_room_leave_the_corners_sharp(tmp_path, kind, dimensions, area, warnings):
    """Arcs longer than the edges they join would give an outline that crosses itself."""
    f = _Outlines()
    path = f.write(tmp_path / "r.ifc", f.extruded(f.f.create_entity(kind, "AREA", None, None, *dimensions), 1.0))

    assert _volume(path) == pytest.approx(area, rel=1e-6)
    assert [w for w in warnings() if "radii do not fit" in w]


def test_radii_that_just_fit_are_kept(tmp_path):
    f = _Outlines()
    profile = f.f.createIfcTShapeProfileDef("AREA", None, None, 0.2, 0.1, 0.006, 0.01, 0.037, 0.01, 0.003)
    path = f.write(tmp_path / "r.ifc", f.extruded(profile, 1.0))
    corner = 1 - math.pi / 4
    area = 0.001 + 0.19 * 0.006 + 2 * corner * (0.037**2 - 0.01**2 - 0.003**2)
    assert _volume(path) == pytest.approx(area, rel=1e-6)


@pytest.mark.parametrize(
    "profile",
    [
        lambda f: f.f.createIfcRectangleHollowProfileDef("AREA", None, None, 0.3, 0.2, 0.01),
        lambda f: f.outline(f.line(RECTANGLE), [f.line(SMALL)]),
        lambda f: f.outline(f.slot()),
    ],
    ids=["hollow", "void", "arcs"],
)
def test_a_sectioned_solid_is_not_read_without_its_void_or_arcs(profile):
    """Along a plain line the reader sweeps one polygon: what that does not hold is left to the geometry kernel."""
    from ada.cadit.ifc.read.geom.solids import sectioned_solid_horizontal

    f = _Outlines()
    line = f.f.createIfcPolyline([f.point(0, 0, 0), f.point(5, 0, 0)])
    places = [
        f.f.createIfcAxis2PlacementLinear(
            f.f.createIfcPointByDistanceExpression(f.f.createIfcLengthMeasure(d), None, None, None, line)
        )
        for d in (0.0, 5.0)
    ]
    area = profile(f)
    with pytest.raises(NotImplementedError, match="one polygon"):
        sectioned_solid_horizontal(f.f.createIfcSectionedSolidHorizontal(line, [area, area], places))
