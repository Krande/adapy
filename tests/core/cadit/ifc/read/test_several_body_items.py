"""A product whose body has several items: one object that has them all, each as the file states it.

Each file is made here. What is read is compared with the solids stated, by either reader; what is written of it, to
STEP by the server's ways, to IFC and to a mesh, is read again and compared too."""

from __future__ import annotations

import math
import re

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest

import ada
from ada.api.shapes import ShapeStore
from ada.cad.shape_cache import occ_solid_cache
from ada.cadit.ifc.read import left_out_products, read_shapes
from ada.cadit.ifc.read.faceted_bodies import faceted_bodies
from ada.fem.formats import conversion_report
from ada.geom import solids as so
from ada.geom import surfaces as su
from ada.geom.booleans import BoolOpEnum

CUBE_FACES = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]
RED = (0.8, 0.1, 0.2)
ROUND = math.pi * 0.25**2


class _File:
    """A file with one storey, in metres or millimetres. Every length here is given in metres."""

    def __init__(self, mm=False):
        self.f = f = ifcopenshell.file(schema="IFC4")
        self.k = 1000.0 if mm else 1.0
        self.context = f.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-6, self.axes(), None)
        unit = f.createIfcSIUnit(None, "LENGTHUNIT", "MILLI" if mm else None, "METRE")
        project = self.rooted("IfcProject", Name="project")
        project.RepresentationContexts, project.UnitsInContext = [self.context], f.createIfcUnitAssignment([unit])
        self.storey = self.rooted("IfcBuildingStorey", Name="storey", ObjectPlacement=self.placed())
        self.rooted("IfcRelAggregates", RelatingObject=project, RelatedObjects=[self.storey])

    def rooted(self, kind, **attributes):
        return self.f.create_entity(kind, ifcopenshell.guid.new(), **attributes)

    def point(self, *c):
        return self.f.createIfcCartesianPoint([float(v) * self.k for v in c])

    def axes(self, *origin):
        return self.f.createIfcAxis2Placement3D(self.point(*(origin or (0, 0, 0))), None, None)

    def placed(self, *origin, by=None):
        return self.f.createIfcLocalPlacement(by, self.axes(*origin))

    # -- items ------------------------------------------------------------------------------------- #
    def extruded(self, profile, depth, at=(0, 0, 0)):
        up = self.f.createIfcDirection((0.0, 0.0, 1.0))
        return self.f.createIfcExtrudedAreaSolid(profile, self.axes(*at), up, float(depth) * self.k)

    def block(self, x, y, z, at=(0, 0, 0)):
        """An extruded rectangle, ``at`` its lowest corner"""
        profile = self.f.createIfcRectangleProfileDef("AREA", None, None, x * self.k, y * self.k)
        return self.extruded(profile, z, (at[0] + x / 2, at[1] + y / 2, at[2]))

    def rod(self, r, z, at=(0, 0, 0)):
        return self.extruded(self.f.createIfcCircleProfileDef("AREA", None, None, r * self.k), z, at)

    def outline(self, curve, depth, at=(0, 0, 0)):
        return self.extruded(self.f.createIfcArbitraryClosedProfileDef("AREA", None, curve), depth, at)

    def corners(self, x, y, z, at):
        return [(at[0] + i * x, at[1] + j * y, at[2] + k * z) for k in (0, 1) for j in (0, 1) for i in (0, 1)]

    def shell(self, x, y, z, at, faces=CUBE_FACES, kind="IfcClosedShell"):
        f, points = self.f, [self.point(*p) for p in self.corners(x, y, z, at)]
        loops = [f.createIfcPolyLoop([points[i] for i in face]) for face in faces]
        return f.create_entity(kind, [f.createIfcFace([f.createIfcFaceOuterBound(lp, True)]) for lp in loops])

    def brep(self, x, y, z, at=(0, 0, 0), cavity=None):
        outer = self.shell(x, y, z, at)
        if cavity is None:
            return self.f.createIfcFacetedBrep(outer)
        return self.f.createIfcFacetedBrepWithVoids(outer, [self.shell(*cavity)])

    def surface(self, x, y, z, at=(0, 0, 0)):
        return self.f.createIfcShellBasedSurfaceModel([self.shell(x, y, z, at, CUBE_FACES[:3], "IfcOpenShell")])

    def mesh(self, x, y, z, at=(0, 0, 0), polygons=False):
        f = self.f
        corners = [tuple(float(v) * self.k for v in p) for p in self.corners(x, y, z, at)]
        points = f.createIfcCartesianPointList3D(corners)
        faces = [[i + 1 for i in face] for face in CUBE_FACES]
        if polygons:
            return f.createIfcPolygonalFaceSet(points, True, [f.createIfcIndexedPolygonalFace(face) for face in faces])
        triangles = [t for a, b, c, d in faces for t in ((a, b, c), (a, c, d))]
        return f.create_entity("IfcTriangulatedFaceSet", Coordinates=points, Closed=True, CoordIndex=triangles)

    def source(self, *items):
        body = self.f.createIfcShapeRepresentation(self.context, "Body", "SolidModel", items)
        return self.f.createIfcRepresentationMap(self.axes(), body)

    def mapped(self, source, at, scale=1.0):
        f = self.f
        place = f.create_entity("IfcCartesianTransformationOperator3D", LocalOrigin=self.point(*at), Scale=float(scale))
        return f.createIfcMappedItem(source, place)

    # -- products ---------------------------------------------------------------------------------- #
    def product(self, *items, kind="IfcBuildingElementProxy", at=(0, 0, 0), by=None, name="element"):
        f = self.f
        body = f.createIfcShapeRepresentation(self.context, "Body", "SolidModel", items)
        shape = f.createIfcProductDefinitionShape(None, None, [body])
        made = self.rooted(kind, Name=name, ObjectPlacement=self.placed(*at, by=by), Representation=shape)
        if kind != "IfcOpeningElement":
            self.rooted("IfcRelContainedInSpatialStructure", RelatedElements=[made], RelatingStructure=self.storey)
        return made

    def opening(self, product, item):
        made = self.product(item, kind="IfcOpeningElement", by=product.ObjectPlacement, name="opening")
        self.rooted("IfcRelVoidsElement", RelatingBuildingElement=product, RelatedOpeningElement=made)

    def colour(self, *items):
        rgb = self.f.createIfcColourRgb(None, *RED)
        look = self.f.create_entity("IfcSurfaceStyleRendering", SurfaceColour=rgb, ReflectanceMethod="NOTDEFINED")
        for item in items:
            self.f.createIfcStyledItem(item, [self.f.createIfcSurfaceStyle(None, "BOTH", [look])], None)

    def write(self, tmp_path):
        path = tmp_path / "several.ifc"
        self.f.write(str(path))
        return path


#: The items of a body of cubes and rods, the volume of each solid that comes of them, the box round them all, and the
#: types they are read as
BODIES = {
    "two extrusions": (
        lambda f: [f.block(1, 1, 1), f.block(1, 2, 1, (5, 0, 0))],
        [1, 2],
        (6, 2, 1),
        [so.ExtrudedAreaSolid] * 2,
    ),
    "two faceted": (
        lambda f: [f.brep(1, 2, 3), f.brep(1, 1, 1, (5, 0, 0))],
        [6, 1],
        (6, 2, 3),
        [so.FacetedBrep] * 2,
    ),
    "an extrusion and a faceted one": (
        lambda f: [f.block(1, 1, 1), f.brep(1, 1, 1, (5, 0, 0))],
        [1, 1],
        (6, 1, 1),
        [so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
    "three of three kinds": (
        lambda f: [f.block(1, 1, 1), f.rod(0.25, 1, (3, 0.5, 0)), f.brep(1, 1, 1, (5, 0, 0))],
        [1, ROUND, 1],
        (6, 1, 1),
        [so.ExtrudedAreaSolid, so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
    "an extrusion and a mesh": (
        lambda f: [f.block(1, 1, 1), f.mesh(1, 1, 1, (5, 0, 0))],
        [1, 1],
        (6, 1, 1),
        [so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
    "one with a cavity": (
        lambda f: [f.block(1, 1, 1), f.brep(2, 2, 2, (5, 0, 0), cavity=(1, 1, 1, (5.5, 0.5, 0.5)))],
        [1, 7],
        (7, 2, 2),
        [so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
    "two that touch": (
        lambda f: [f.block(1, 1, 1), f.brep(1, 1, 1, (1, 0, 0))],
        [2],
        (2, 1, 1),
        [so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
    "two that share half": (
        lambda f: [f.brep(1, 1, 1), f.brep(1, 1, 1, (0.5, 0, 0))],
        [1.5],
        (1.5, 1, 1),
        [so.FacetedBrep] * 2,
    ),
    "a mapped source of two": (
        lambda f: [f.mapped(f.source(f.block(1, 1, 1), f.brep(1, 1, 1, (5, 0, 0))), (0, 0, 0))],
        [1, 1],
        (6, 1, 1),
        [so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
    "two mapped sources": (
        lambda f: [f.mapped(f.source(f.block(1, 1, 1)), (0, 0, 0)), f.mapped(f.source(f.brep(1, 1, 1)), (4, 0, 0), 2)],
        [1, 8],
        (6, 2, 2),
        [so.ExtrudedAreaSolid, so.FacetedBrep],
    ),
}
READERS = pytest.mark.parametrize("reader", [None, "native"])


def _read(path, reader=None):
    occ_solid_cache.clear()  # it goes by the GlobalId, which both readers give
    return ada.from_ifc(path, reader=reader)


def _only(model):
    (obj,) = model.get_all_physical_objects()
    return obj


def _solids(backend, shape):
    return sorted(backend.volume(s) for s in backend.solids(shape))


def _extent(backend, shape):
    box = np.array(backend.bbox(shape))
    return box[:3], box[3:] - box[:3]


def _types(obj):
    """The type of each solid that is united, in the order of the file"""
    geometry = obj.geom
    united = [op.second_operand for op in geometry.bool_operations if op.operator == BoolOpEnum.UNION]
    return [type(g.geometry) for g in (geometry, *united)]


def _count(path, entity):
    return len(re.findall(rf"\b{entity}\s*\(", path.read_text()))


def _to_step(path, out, way):
    from ada.comms.rest.converters.mesh_step import _write_ifc_model_as_step
    from ada.comms.rest.converters.step_stream import _via_ifc_to_step

    occ_solid_cache.clear()
    if way == "server":
        made = _via_ifc_to_step(path, lambda *a, **k: None)
        out.write_bytes(made.read_bytes())
    else:
        _write_ifc_model_as_step(path, lambda *a, **k: None, out)
    return out


@READERS
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("body", BODIES)
def test_one_object_has_every_item(tmp_path, pinned_backend, body, mm, reader):
    items, volumes, size, types = BODIES[body]
    f = _File(mm)
    product = f.product(*items(f), at=(10, 5, 2))
    obj = _only(_read(f.write(tmp_path), reader))

    assert (obj.name, obj.guid) == ("element", product.GlobalId)
    assert _types(obj) == types
    shape = obj.shape_global()
    assert _solids(pinned_backend, shape) == pytest.approx(sorted(volumes), rel=1e-6)
    at, extent = _extent(pinned_backend, shape)
    assert at == pytest.approx((10, 5, 2), abs=1e-5)
    assert extent == pytest.approx(size, abs=1e-5)


@pytest.mark.parametrize("way", ["server", "model"])
@pytest.mark.parametrize("body", [b for b in BODIES if b != "two that share half"])
def test_step_has_the_solids_of_every_item(tmp_path, pinned_backend, body, way):
    from ada.cadit.step.read_back import solids_of_step

    items, volumes, _, _ = BODIES[body]
    f = _File(mm=True)
    f.product(*items(f), at=(10, 5, 2))
    step = _to_step(f.write(tmp_path), tmp_path / "out.step", way)

    solids, others, _ = solids_of_step(step)
    assert sorted(s.volume for s in solids) == pytest.approx(sorted(volumes), rel=1e-6)
    assert not others and {s.name for s in solids} == {"element"}
    assert min(s.centre[0] for s in solids) > 10 and min(s.centre[2] for s in solids) > 2
    assert _count(step, "CYLINDRICAL_SURFACE") == ("three" in body)


def test_step_counts_what_two_items_share_once(tmp_path, pinned_backend):
    from ada.cadit.step.read_back import solids_of_step

    f = _File()
    f.product(f.brep(1, 1, 1), f.block(1, 1, 1, (0.5, 0, 0)))
    solids, _, _ = solids_of_step(_to_step(f.write(tmp_path), tmp_path / "out.step", "server"))
    assert [s.volume for s in solids] == pytest.approx([1.5])


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@pytest.mark.parametrize("body", BODIES)
def test_ifc_written_again_has_the_same_solids(tmp_path, pinned_backend, body, writer):
    items, volumes, _, types = BODIES[body]
    f = _File()
    f.product(*items(f), at=(10, 5, 2))
    again = tmp_path / "again.ifc"
    _read(f.write(tmp_path)).to_ifc(again, writer=writer)

    obj = _only(_read(again))
    # the native writer may draw a circle as a polygon where it is united with something
    near = 1e-2 if writer == "native" and "three" in body else 1e-6
    shape = obj.shape_global()
    assert _solids(pinned_backend, shape) == pytest.approx(sorted(volumes), rel=near, abs=near)
    assert _extent(pinned_backend, shape)[0] == pytest.approx((10, 5, 2), abs=1e-5)
    kinds = _types(obj)
    if writer == "native" and "three" in body and kinds[1] is so.RevolvedAreaSolid:
        kinds[1] = so.ExtrudedAreaSolid  # the rod, the second item, is as exact as a revolution
    assert [k is so.ExtrudedAreaSolid for k in kinds] == [k is so.ExtrudedAreaSolid for k in types]


@pytest.mark.parametrize("body", ["two faceted", "an extrusion and a faceted one", "two that share half"])
def test_a_mesh_has_every_item(tmp_path, pinned_backend, body):
    items, volumes, size, _ = BODIES[body]
    f = _File()
    f.product(*items(f))
    mesh = _read(f.write(tmp_path)).to_trimesh_scene().to_geometry()
    assert mesh.volume == pytest.approx(sum(volumes))
    assert mesh.extents == pytest.approx(size)


def test_the_server_leaves_no_product_out_of_a_glb(tmp_path, monkeypatch):
    """The native way draws the other product, and would be kept with that alone"""
    from ada.comms.rest.converters import step_stream

    f = _File()
    f.product(f.block(1, 1, 1), f.brep(1, 1, 1, (5, 0, 0)))
    f.product(f.block(1, 1, 1, (0, 9, 0)), name="ordinary")
    said = []
    monkeypatch.setattr(step_stream.engine_record, "fell_back", lambda *a: said.append(str(a[2])))
    monkeypatch.setattr(step_stream, "_via_ada", lambda *a, **k: b"by the model")
    assert step_stream._via_ifc_stream_to_glb(f.write(tmp_path), lambda *a, **k: None) == b"by the model"
    assert said and "element" in said[0] and "ordinary" not in said[0]


def test_the_server_keeps_a_complete_native_glb(tmp_path, monkeypatch):
    from ada.comms.rest.converters import step_stream

    f = _File()
    f.product(f.brep(1, 1, 1), f.brep(1, 1, 1, (5, 0, 0)))
    f.product(f.block(1, 1, 1, (0, 9, 0)), name="ordinary")
    monkeypatch.setattr(step_stream, "_via_ada", lambda *a, **k: pytest.fail("the native one was complete"))
    assert step_stream._via_ifc_stream_to_glb(f.write(tmp_path), lambda *a, **k: None).exists()


@READERS
def test_the_colour_is_kept(tmp_path, reader):
    f = _File()
    items = f.block(1, 1, 1), f.brep(1, 1, 1, (5, 0, 0))
    f.colour(*items)
    f.product(*items)
    assert _only(_read(f.write(tmp_path), reader)).color.rgb == pytest.approx(RED, abs=1e-6)


@READERS
@pytest.mark.parametrize("kind", ["IfcBeam", "IfcPlate", "IfcColumn", "IfcWall", "IfcPipeSegment"])
def test_a_typed_element_has_every_item_too(tmp_path, pinned_backend, kind, reader):
    f = _File()
    f.product(f.block(1, 1, 1), f.block(1, 2, 1, (5, 0, 0)), kind=kind)
    shape = _only(_read(f.write(tmp_path), reader)).shape_global()
    assert _solids(pinned_backend, shape) == pytest.approx([1, 2])


@pytest.mark.parametrize("polygons", [False, True])
def test_closed_meshes_apart_stay_a_mesh(tmp_path, pinned_backend, polygons):
    """To cut large meshes costs far more than to draw them"""
    f = _File()
    f.product(f.mesh(1, 1, 1, polygons=polygons), f.mesh(1, 1, 1, (5, 0, 0), polygons=polygons))
    obj = _only(_read(f.write(tmp_path)))
    assert type(obj.geom.geometry) is (su.PolygonalFaceSet if polygons else su.TriangulatedFaceSet)
    assert _solids(pinned_backend, obj.solid_occ()) == pytest.approx([1, 1])


# -- openings ---------------------------------------------------------------------------------------- #
def _slot(f):
    """0.6 m between the centres of its round ends of 0.2 m radius"""
    m = f.f

    def segment(curve):
        return m.createIfcCompositeCurveSegment("CONTINUOUS", True, curve)

    def line(*ends):
        return segment(m.createIfcPolyline([f.point(*p) for p in ends]))

    def arc(x, start, end):
        circle = m.createIfcCircle(m.createIfcAxis2Placement2D(f.point(x, 0), None), 0.2 * f.k)
        trims = [[m.create_entity("IfcParameterValue", a)] for a in (start, end)]
        return segment(m.createIfcTrimmedCurve(circle, *trims, True, "PARAMETER"))

    q = math.pi / 2
    sides = [line((-0.3, -0.2), (0.3, -0.2)), arc(0.3, -q, q), line((0.3, 0.2), (-0.3, 0.2)), arc(-0.3, q, 3 * q)]
    return m.createIfcCompositeCurve(sides, False)


def _circle(f):
    return f.f.createIfcCircle(f.f.createIfcAxis2Placement2D(f.point(0, 0), None), 0.25 * f.k)


SLOT = 0.6 * 0.4 + math.pi * 0.2**2
#: The opening, the area of its outline and the round faces it leaves
HOLES = {
    "round": (lambda f, at, d: f.rod(0.25, d, at), ROUND, 1),
    "a circle as the outline": (lambda f, at, d: f.outline(_circle(f), d, at), ROUND, 1),
    "a slot": (lambda f, at, d: f.outline(_slot(f), d, at), SLOT, 2),
}


@READERS
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("hole", HOLES)
@pytest.mark.parametrize("made", ["block", "brep"])
def test_an_opening_cuts_the_one_item_it_goes_through(tmp_path, pinned_backend, made, hole, mm, reader):
    opening, area, rounds = HOLES[hole]
    f = _File(mm)
    slab = getattr(f, made)
    product = f.product(slab(4, 4, 0.2), slab(4, 4, 0.2, (6, 0, 0)), kind="IfcSlab", at=(3, 2, 1))
    f.opening(product, opening(f, (1, 1, -0.2), 0.6))
    shape = _only(_read(f.write(tmp_path), reader)).solid_occ()
    assert _solids(pinned_backend, shape) == pytest.approx([3.2 - 0.2 * area, 3.2], rel=1e-6)
    assert [pinned_backend.face_surface_type(s) for s in pinned_backend.faces(shape)].count("cylinder") == rounds


def test_an_opening_cuts_every_item_it_goes_through(tmp_path, pinned_backend):
    f = _File()
    product = f.product(f.block(4, 4, 0.2), f.brep(4, 4, 0.2, (0, 0, 1)), kind="IfcSlab")
    f.opening(product, f.rod(0.25, 2, (1, 1, -0.2)))
    shape = _only(_read(f.write(tmp_path))).solid_occ()
    assert _solids(pinned_backend, shape) == pytest.approx([3.2 - 0.2 * ROUND] * 2)


def test_an_opening_through_one_of_two_places_of_a_mapped_item(tmp_path, pinned_backend):
    f = _File()
    source = f.source(f.block(4, 4, 0.2))
    product = f.product(f.mapped(source, (0, 0, 0)), f.mapped(source, (6, 0, 0)), kind="IfcSlab")
    f.opening(product, f.rod(0.25, 0.6, (1, 1, -0.2)))
    shape = _only(_read(f.write(tmp_path))).solid_occ()
    assert _solids(pinned_backend, shape) == pytest.approx([3.2 - 0.2 * ROUND, 3.2])


@READERS
@pytest.mark.parametrize("made", ["brep", "mesh"])
def test_an_opening_only_the_native_stream_can_state_is_still_cut(tmp_path, pinned_backend, made, reader):
    """A mapped opening: the reader has no primitive for it, and the stream cuts it out of a body of B-reps"""
    f = _File()
    slab = getattr(f, made)
    product = f.product(slab(4, 4, 0.2), slab(4, 4, 0.2, (6, 0, 0)), kind="IfcSlab", at=(3, 2, 1))
    f.opening(product, f.mapped(f.source(f.block(0.5, 0.5, 0.6)), (1, 1, -0.2)))
    with conversion_report.collect() as report:
        shape = _only(_read(f.write(tmp_path), reader)).solid_occ()
    assert _solids(pinned_backend, shape) == pytest.approx([3.2 - 0.05, 3.2])
    assert not any(finding.keyword == "IfcMappedItem" for finding in report.findings)


# -- what is not read as one body -------------------------------------------------------------------- #
@READERS
def test_a_body_with_an_item_that_is_no_solid_is_reported_not_made_smaller(tmp_path, reader):
    f = _File()
    f.product(f.block(1, 1, 1), f.surface(1, 1, 1, (5, 0, 0)))
    f.product(f.block(1, 1, 1, (0, 9, 0)), name="ordinary")
    path = f.write(tmp_path)
    with conversion_report.collect() as report:
        model = _read(path, reader)
        if reader is None:
            _to_step(path, tmp_path / "out.step", "model")
    assert [o.name for o in model.get_all_physical_objects() if o.geom is not None] == ["ordinary"]
    from ada.cadit.step.ifc_to_step_check import findings_as_lines

    lines = findings_as_lines(report)
    # By name, or, from the native reader, as it reports any product its stream leaves out: how many of the file
    assert any("element" in line or "several.ifc" in line for line in lines), lines


@pytest.mark.parametrize("gap", [True, False])
def test_faceted_items_that_do_not_close_are_drawn_as_before(tmp_path, gap):
    f = _File()
    second = f.brep(1, 1, 1, (5, 0, 0))
    if gap:
        second.Outer.CfsFaces = second.Outer.CfsFaces[:-1]
    f.product(f.brep(1, 1, 1), second)
    model = _read(f.write(tmp_path))
    assert _types(_only(model)) == ([su.ConnectedFaceSet] if gap else [so.FacetedBrep] * 2)
    assert len(model.to_trimesh_scene().to_geometry().faces) == 24 - 2 * gap


def test_instances_of_one_mapped_item_stay_instances(tmp_path):
    f = _File()
    source = f.source(f.block(1, 1, 1))
    f.product(f.mapped(source, (0, 0, 0)), f.mapped(source, (5, 0, 0)))
    geometry = _only(_read(f.write(tmp_path))).geom
    assert len(geometry.transforms) == 2 and not geometry.bool_operations


def test_instances_of_a_mapped_source_of_two_items(tmp_path, pinned_backend):
    f = _File()
    source = f.source(f.block(1, 1, 1), f.rod(0.25, 1, (3, 0.5, 0)))
    f.product(f.mapped(source, (0, 0, 0)), f.mapped(source, (0, 9, 0)))
    obj = _only(_read(f.write(tmp_path)))
    assert len(obj.geom.transforms) == 2
    assert _types(obj) == [so.ExtrudedAreaSolid] * 2
    assert _solids(pinned_backend, obj.solid_occ()) == pytest.approx([ROUND, 1])


@pytest.mark.parametrize("closing", [True, False])
def test_an_outline_that_does_not_list_its_first_point_again_is_closed(tmp_path, pinned_backend, closing):
    f = _File()
    corners = [(2, 1), (2, 0), (0, 0), (0, 1)]
    curve = f.f.createIfcPolyline([f.point(*p) for p in corners + corners[: int(closing)]])
    f.product(f.outline(curve, 1), f.block(1, 1, 1, (5, 0, 0)))
    shape = _only(_read(f.write(tmp_path))).solid_occ()
    assert _solids(pinned_backend, shape) == pytest.approx([1, 2])
    assert pinned_backend.is_valid(shape) and len(pinned_backend.faces(shape)) == 12


def test_many_items_do_not_take_the_square_of_their_number(tmp_path, pinned_backend, monkeypatch):
    """Solids apart take no union at all, and a row of n that touch one for each but the first"""
    unions = []
    boolean = type(pinned_backend).boolean
    monkeypatch.setattr(type(pinned_backend), "boolean", lambda *a: unions.append(1) or boolean(*a))
    for gap, made, needed in ((2, 40, 0), (1, 1, 39)):
        f = _File()
        f.product(*[f.block(1, 1, 1, (i * gap, 0, 0)) for i in range(40)])
        unions.clear()
        shape = _only(_read(f.write(tmp_path))).solid_occ()
        assert len(pinned_backend.solids(shape)) == made and pinned_backend.volume(shape) == pytest.approx(40)
        assert len(unions) == needed


# -- several faceted B-reps: kept as the stream's buffer, and parted into solids when asked for ---------- #
TWO_CUBES = (6, 6)


def _pair(f, at=(5, 0, 0), **kwargs):
    return f.product(f.brep(1, 1, 1), f.brep(1, 1, 1, at), at=(10, 5, 2), **kwargs)


@READERS
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize(
    "at, volumes",
    [((5, 0, 0), [1, 1]), ((1, 0, 0), [2]), ((1, 1, 0), [1, 1]), ((1, 1, 1), [1, 1]), ((0.5, 0, 0), [1.5])],
    ids=["apart", "a face shared", "an edge shared", "a corner shared", "overlapping"],
)
def test_its_solids_are_made_from_the_buffer(tmp_path, pinned_backend, monkeypatch, at, volumes, mm, reader):
    f = _File(mm)
    _pair(f, at)
    path = f.write(tmp_path)
    monkeypatch.setattr(read_shapes, "python_geometries", lambda *a: pytest.fail("read point by point"))
    if reader == "native":
        monkeypatch.setattr(left_out_products, "_store_of", lambda *a: pytest.fail("opened with ifcopenshell"))
    obj = _only(_read(path, reader))
    shape = obj.shape_global()
    assert _solids(pinned_backend, shape) == pytest.approx(volumes)
    assert pinned_backend.bbox(shape)[:3] == pytest.approx((10, 5, 2), abs=1e-5)
    (united,) = obj.geom.bool_operations
    assert type(obj.geom.geometry) is type(united.second_operand.geometry) is so.FacetedBrep
    assert type(obj.geom.geometry.outer.cfs_faces[0]) is su.Face
    assert obj.ngeom_blob() is None  # a consumer would take its one face set for one body


@READERS
def test_a_change_of_units_scales_every_solid(tmp_path, pinned_backend, reader):
    f = _File()
    _pair(f)
    obj = _only(_read(f.write(tmp_path), reader))
    obj.units = "mm"
    assert _solids(pinned_backend, obj.solid_occ()) == pytest.approx([1e9, 1e9])


def test_what_is_found_in_the_text(tmp_path):
    f = _File()
    guid = _pair(f, name="it's; = #12 'Body',(#1,#2)").GlobalId
    f.product(f.brep(1, 1, 1))
    assert faceted_bodies(f.write(tmp_path)) == ({guid: TWO_CUBES}, True)


def _with_an_opening(f):
    f.opening(_pair(f, name="a;b=#9'(x),"), f.rod(0.2, 3, (0.5, 0.5, -0.5)))


def _in_two_products(f):
    _pair(f).Representation = _pair(f).Representation


def _a_wall_with_an_axis(f):
    wall = _pair(f, kind="IfcWall")
    line = f.f.createIfcPolyline([f.point(0, 0, 0), f.point(1, 0, 0)])
    axis = f.f.createIfcShapeRepresentation(f.context, "Axis", "Curve3D", [line])
    wall.Representation.Representations = [axis, *wall.Representation.Representations]


@pytest.mark.parametrize(
    "other",
    [
        _with_an_opening,
        _in_two_products,
        _a_wall_with_an_axis,
        lambda f: f.product(f.brep(1, 1, 1), f.block(1, 1, 1, (5, 0, 0))),
        lambda f: f.product(f.brep(1, 1, 1), f.brep(3, 3, 3, (5, 0, 0), cavity=(1, 1, 1, (6, 1, 1)))),
        lambda f: f.product(f.mapped(f.source(f.brep(1, 1, 1), f.brep(1, 1, 1, (5, 0, 0))), (0, 0, 0))),
    ],
    ids=["an opening", "a shared shape", "an axis", "an extrusion", "a cavity", "a mapped source"],
)
def test_what_is_left_to_be_read_with_ifcopenshell(tmp_path, other):
    f = _File()
    guid = _pair(f).GlobalId
    other(f)
    assert faceted_bodies(f.write(tmp_path)) == ({guid: TWO_CUBES}, False)


@pytest.mark.parametrize(
    "change", [(b"IFCFACETEDBREP(", b"IFCFACETEDBREP ("), (b"IFCCLOSEDSHELL(", b"IFCCLOSEDSHELL (")]
)
def test_a_file_written_in_another_way_is_left_too(tmp_path, pinned_backend, change):
    f = _File()
    _pair(f)
    path = f.write(tmp_path)
    path.write_bytes(path.read_bytes().replace(*change))
    assert faceted_bodies(path) == ({}, False)
    assert _solids(pinned_backend, _only(_read(path, "native")).solid_occ()) == pytest.approx([1, 1])


def test_a_record_over_two_pieces_of_the_text_is_found(tmp_path, monkeypatch):
    from ada.cadit.ifc.read import faceted_bodies as module

    f = _File()
    guid = _pair(f).GlobalId
    path = f.write(tmp_path)
    monkeypatch.setattr(module, "_CHUNK", 97)
    assert faceted_bodies(path) == ({guid: TWO_CUBES}, True)


def _built_by_the_kernel(monkeypatch, backend):
    """The bodies the CAD backend is asked to build from here on"""
    built, build = [], type(backend).build
    monkeypatch.setattr(type(backend), "build", lambda self, g, *a, **k: built.append(g) or build(self, g, *a, **k))
    return built


def _drawn(model, tmp_path, way):
    import trimesh

    if way == "scene":
        return model.to_trimesh_scene().to_geometry()
    model.to_gltf(tmp_path / "out.glb", writer="native")
    return trimesh.load(tmp_path / "out.glb").to_geometry()


@READERS
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("way", ["scene", "glb"])
@pytest.mark.parametrize("at", [(5, 0, 0), (1, 0, 0), (1, 1, 1)], ids=["apart", "a side shared", "a corner shared"])
def test_solids_that_share_no_space_are_drawn_without_building_them(
    tmp_path, pinned_backend, monkeypatch, at, way, mm, reader
):
    f = _File(mm)
    _pair(f, at)
    model = _read(f.write(tmp_path), reader)
    built = _built_by_the_kernel(monkeypatch, pinned_backend)
    monkeypatch.setattr(ShapeStore, "geometry", lambda *a: pytest.fail("read from the buffer"))
    mesh = _drawn(model, tmp_path, way)
    assert not built
    assert len(mesh.faces) == 2 * 12
    assert mesh.volume == pytest.approx(2)
    size = np.sort(np.add(at, 1))  # a GLB has another axis up
    assert np.sort(mesh.extents) == pytest.approx(size, abs=1e-5)


@READERS
@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("way", ["scene", "glb"])
def test_what_overlapping_solids_share_is_drawn_once(tmp_path, pinned_backend, way, mm, reader):
    f = _File(mm)
    _pair(f, (0.5, 0, 0))
    mesh = _drawn(_read(f.write(tmp_path), reader), tmp_path, way)
    assert mesh.volume == pytest.approx(1.5)


def test_a_cut_made_after_reading_is_drawn(tmp_path, pinned_backend):
    f = _File()
    _pair(f)
    model = _read(f.write(tmp_path))
    _only(model).add_boolean(ada.PrimBox("cut", (0.25, 0.25, -1), (0.75, 0.75, 2)))
    assert _drawn(model, tmp_path, "scene").volume == pytest.approx(1.75)
