"""A plain B-rep body read from an IFC file whose length unit is not the model's.

Every file holds one cube of 1 m placed at x = 2 m, stated in the file's own length unit.
"""

from __future__ import annotations

import pickle

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest

import ada
from ada.cad import active_backend
from ada.cad.shape_cache import occ_solid_cache
from ada.config import Config
from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su

METRES = {"m": 1.0, "mm": 0.001, "ft": 0.3048, "in": 0.0254}
CORNERS = [(x, y, z) for z in (0, 1) for y in (0, 1) for x in (0, 1)]
FACES = [(0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5)]


class _File:
    """The entities of a minimal IFC file in ``unit``; coordinates are given in metres."""

    def __init__(self, unit: str):
        self.f = ifcopenshell.file(schema="IFC4")
        self.new = self.f.create_entity
        self.per_metre = 1.0 / METRES[unit]
        self.context = self.new(
            "IfcGeometricRepresentationContext", None, "Model", 3, 1e-6, self.axes((0.0, 0.0, 0.0)), None
        )
        units = self.new("IfcUnitAssignment", [self._length_unit(unit), self._si("PLANEANGLEUNIT", "RADIAN")])
        project = self.new("IfcProject", self.guid(), Name="project")
        project.RepresentationContexts, project.UnitsInContext = [self.context], units
        self.site = self.new("IfcSite", self.guid(), Name="site")
        self.new("IfcRelAggregates", self.guid(), RelatingObject=project, RelatedObjects=[self.site])

    @staticmethod
    def guid() -> str:
        return ifcopenshell.guid.new()

    def _si(self, unit_type, name, prefix=None):
        return self.new("IfcSIUnit", UnitType=unit_type, Prefix=prefix, Name=name)

    def _length_unit(self, unit: str):
        if unit in ("m", "mm"):
            return self._si("LENGTHUNIT", "METRE", "MILLI" if unit == "mm" else None)
        size = self.new(
            "IfcMeasureWithUnit", self.new("IfcLengthMeasure", METRES[unit]), self._si("LENGTHUNIT", "METRE")
        )
        return self.new(
            "IfcConversionBasedUnit",
            self.new("IfcDimensionalExponents", 1, 0, 0, 0, 0, 0, 0),
            "LENGTHUNIT",
            {"ft": "FOOT", "in": "INCH"}[unit],
            size,
        )

    def point(self, xyz):
        return self.new("IfcCartesianPoint", [float(c) * self.per_metre for c in xyz])

    def direction(self, xyz):
        return self.new("IfcDirection", [float(c) for c in xyz])

    def axes(self, at, z=(0, 0, 1), x=(1, 0, 0)):
        return self.new("IfcAxis2Placement3D", self.point(at), self.direction(z), self.direction(x))

    def faceted(self, shift=0.0):
        points = [self.point((x + shift, y, z)) for x, y, z in CORNERS]
        faces = []
        for face in FACES:
            loop = self.new("IfcPolyLoop", [points[i] for i in face])
            faces.append(self.new("IfcFace", [self.new("IfcFaceOuterBound", loop, True)]))
        return self.new("IfcFacetedBrep", self.new("IfcClosedShell", faces))

    def advanced(self):
        points = [self.point(c) for c in CORNERS]
        vertices = [self.new("IfcVertexPoint", p) for p in points]
        curves = {}

        def edge(a, b):
            p, q = key = (min(a, b), max(a, b))
            if key not in curves:
                vector = self.new("IfcVector", self.direction(np.subtract(CORNERS[q], CORNERS[p])), 1.0)
                line = self.new("IfcLine", points[p], vector)
                curves[key] = self.new("IfcEdgeCurve", vertices[p], vertices[q], line, True)
            return self.new("IfcOrientedEdge", None, None, curves[key], (a, b) == key)

        faces = []
        for face in FACES:
            a, b, c = (np.array(CORNERS[i]) for i in face[:3])
            plane = self.new("IfcPlane", self.axes(a, np.cross(b - a, c - b), b - a))
            loop = self.new("IfcEdgeLoop", [edge(face[i], face[(i + 1) % 4]) for i in range(4)])
            faces.append(self.new("IfcAdvancedFace", [self.new("IfcFaceOuterBound", loop, True)], plane, True))
        return self.new("IfcAdvancedBrep", self.new("IfcClosedShell", faces))

    def mapped(self, count: int):
        source = self.new("IfcShapeRepresentation", self.context, "Body", "Brep", [self.faceted()])
        mapping = self.new("IfcRepresentationMap", self.axes((0, 0, 0)), source)
        return [
            self.new(
                "IfcMappedItem",
                mapping,
                self.new("IfcCartesianTransformationOperator3D", None, None, self.point((3 * i, 0, 0)), 1.0, None),
            )
            for i in range(count)
        ]

    def write(self, items, path, kind="Brep"):
        self.product(items, kind)
        self.f.write(str(path))
        return path

    def product(self, items, kind="Brep", name="cube"):
        body = self.new("IfcShapeRepresentation", self.context, "Body", kind, items)
        product = self.new("IfcBuildingElementProxy", self.guid(), Name=name)
        # a placement in a placement: 0.5 m and 1.5 m
        outer = self.new("IfcLocalPlacement", None, self.axes((0.5, 0, 0)))
        product.ObjectPlacement = self.new("IfcLocalPlacement", outer, self.axes((1.5, 0, 0)))
        product.Representation = self.new("IfcProductDefinitionShape", None, None, [body])
        self.new(
            "IfcRelContainedInSpatialStructure",
            self.guid(),
            RelatedElements=[product],
            RelatingStructure=self.site,
        )


def _cube_file(kind: str, unit: str, path):
    f = _File(unit)
    return f.write([getattr(f, kind)()], path)


@pytest.fixture(params=[True, False], ids=["lazy", "eager"])
def lazy(request):
    before = Config().cad_lazy_shape_store
    Config().update_config_globally("cad_lazy_shape_store", request.param)
    yield request.param
    Config().update_config_globally("cad_lazy_shape_store", before)


@pytest.fixture
def lazy_store():
    before = Config().cad_lazy_shape_store
    Config().update_config_globally("cad_lazy_shape_store", True)
    yield
    Config().update_config_globally("cad_lazy_shape_store", before)


def _read(path, model_unit, reader="ifcopenshell"):
    occ_solid_cache.clear()  # bodies are cached by GUID, and one file is read more than once
    objects = list(ada.from_ifc(path, units=model_unit, reader=reader).get_all_physical_objects())
    assert len(objects) == 1
    assert objects[0].units.value == model_unit
    return objects[0]


def _world_bounds(shape) -> np.ndarray:
    from ada.visit.tessellate import BatchTessellator

    meshes = BatchTessellator().batch_tessellate([shape])
    points = np.vstack([np.asarray(m.position, dtype=float).reshape(-1, 3) for m in meshes])
    return np.array([points.min(axis=0), points.max(axis=0)])


def _assert_cube(shape, model_unit, length=1.0):
    per_metre = 1.0 / METRES[model_unit]
    expected = np.array([(2, 0, 0), (2 + length, 1, 1)]) * per_metre
    np.testing.assert_allclose(_world_bounds(shape), expected, atol=1e-5 * per_metre)


FILE_UNITS = pytest.mark.parametrize("file_unit", list(METRES))
MODEL_UNITS = pytest.mark.parametrize("model_unit", ["m", "mm"])
KINDS = pytest.mark.parametrize("kind", ["faceted", "advanced"])


@MODEL_UNITS
@FILE_UNITS
@KINDS
def test_brep_has_the_models_unit(kind, file_unit, model_unit, lazy, tmp_path):
    shape = _read(_cube_file(kind, file_unit, tmp_path / "cube.ifc"), model_unit)

    per_metre = 1.0 / METRES[model_unit]
    _assert_cube(shape, model_unit)
    np.testing.assert_allclose(np.asarray(shape.placement.origin, dtype=float), (2 * per_metre, 0, 0), atol=1e-9)
    assert active_backend().volume(shape.solid_occ()) == pytest.approx(per_metre**3, rel=1e-6)
    box = shape.bbox()
    np.testing.assert_allclose([box.p1, box.p2], [(0, 0, 0), (per_metre,) * 3], atol=1e-5 * per_metre)
    # the body it was: six faces, not triangles
    body = shape.geom.geometry
    assert isinstance(body, (geo_su.ClosedShell, geo_so.FacetedBrep))
    shell = body.outer if isinstance(body, geo_so.FacetedBrep) else body
    assert len(shell.cfs_faces) == 6


@MODEL_UNITS
@FILE_UNITS
@KINDS
def test_native_reader_places_a_brep_in_the_models_unit(kind, file_unit, model_unit, lazy, tmp_path):
    from ada.cadit.ifc.read.native_reader import native_adacpp_ifc_available

    if not native_adacpp_ifc_available():
        pytest.skip("the installed adacpp has no native IFC reader")
    _assert_cube(_read(_cube_file(kind, file_unit, tmp_path / "cube.ifc"), model_unit, reader="native"), model_unit)


@MODEL_UNITS
@FILE_UNITS
def test_mapped_breps_have_the_models_unit(file_unit, model_unit, lazy, tmp_path):
    f = _File(file_unit)
    path = f.write(f.mapped(2), tmp_path / "mapped.ifc", "MappedRepresentation")

    _assert_cube(_read(path, model_unit), model_unit, length=4.0)


@MODEL_UNITS
@FILE_UNITS
def test_body_of_two_breps_has_the_models_unit(file_unit, model_unit, lazy, tmp_path):
    if not lazy:
        pytest.importorskip("OCC.Core.TopoDS", reason="without the lazy store the IfcOpenShell kernel builds it")
    f = _File(file_unit)
    path = f.write([f.faceted(), f.faceted(shift=3.0)], tmp_path / "two.ifc")

    _assert_cube(_read(path, model_unit), model_unit, length=4.0)


def test_brep_in_the_models_unit_keeps_its_stored_buffer(lazy_store, tmp_path):
    """No scale to carry: the buffer the reader received is what a tessellator gets, undecoded."""
    shape = _read(_cube_file("advanced", "mm", tmp_path / "cube.ifc"), "mm")

    assert shape.ngeom_blob() is not None
    assert len(shape._shape_store) == 1


def test_scaled_breps_are_stored_once_each(lazy_store, tmp_path):
    f = _File("mm")
    for i in range(3):
        f.product([f.faceted()], name=f"cube{i}")
    f.f.write(str(tmp_path / "cubes.ifc"))

    def read(unit):
        shapes = list(
            ada.from_ifc(tmp_path / "cubes.ifc", units=unit, reader="ifcopenshell").get_all_physical_objects()
        )
        assert len({id(s._shape_store) for s in shapes}) == 1
        return shapes, shapes[0]._shape_store

    _, unscaled = read("mm")
    shapes, store = read("m")

    assert len(store) == len(unscaled) == 3
    assert store.nbytes == unscaled.nbytes
    for shape in shapes:
        _assert_cube(shape, "m")
    copy = pickle.loads(pickle.dumps(store))
    assert (len(copy), copy.nbytes) == (3, store.nbytes)
    for i in range(3):
        body = active_backend().build(copy.geometry(i))
        assert active_backend().volume(body) == pytest.approx(1.0, rel=1e-6)


@MODEL_UNITS
def test_scaled_brep_is_exported_in_the_models_unit(model_unit, lazy_store, tmp_path):
    import trimesh

    path = _cube_file("advanced", "mm", tmp_path / "cube.ifc")
    occ_solid_cache.clear()
    a = ada.from_ifc(path, units=model_unit, reader="ifcopenshell")
    a.to_gltf(tmp_path / "cube.glb")
    a.to_ifc(tmp_path / "again.ifc")

    np.testing.assert_allclose(trimesh.load(tmp_path / "cube.glb").bounds, [(2, 0, 0), (3, 1, 1)], atol=1e-5)
    for unit in ("m", "mm"):
        _assert_cube(_read(tmp_path / "again.ifc", unit), unit)


@MODEL_UNITS
def test_brep_of_the_native_step_to_ifc_writer_has_the_models_unit(model_unit, lazy, tmp_path):
    adacpp = pytest.importorskip("adacpp")
    if not hasattr(getattr(adacpp, "cad", None), "stream_step_to_ifc"):
        pytest.skip("the installed adacpp cannot write IFC from STEP")
    cube = ada.PrimBox("cube", (2000, 0, 0), (3000, 1000, 1000), units="mm")
    (ada.Assembly(units="mm") / (ada.Part("P", units="mm") / cube)).to_stp(tmp_path / "cube.stp")
    adacpp.cad.stream_step_to_ifc(str(tmp_path / "cube.stp"), str(tmp_path / "cube.ifc"))
    assert ".MILLI." in (tmp_path / "cube.ifc").read_text()

    _assert_cube(_read(tmp_path / "cube.ifc", model_unit), model_unit)
