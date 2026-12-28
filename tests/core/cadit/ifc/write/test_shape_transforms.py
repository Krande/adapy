"""A shape whose geometry carries transforms (``Geometry.transforms``) is written as the library draws it: the cuts in the
system of the geometry, then each transform, then the placement of the shape."""

from __future__ import annotations

import logging

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import numpy as np
import pytest

import ada
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.api.shapes.proxies import ShapeProxy
from ada.api.shapes.store import ShapeStore
from ada.cadit.ngeom.export import NativeExportUnsupported
from ada.cadit.ngeom.serialize import _Encoder
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.visit.tessellate import BatchTessellator

pytestmark = pytest.mark.adacpp

both_writers = pytest.mark.parametrize("writer", ["ifcopenshell", "native"])


def _matrix(origin=(0, 0, 0), linear=None) -> np.ndarray:
    m = np.eye(4)
    m[:3, :3], m[:3, 3] = np.eye(3) if linear is None else linear, origin
    return m


MIRROR_X = np.diag([-1.0, 1, 1])
QUARTER = [[0, -1, 0], [1, 0, 0], [0, 0, 1]]
SHEAR = [[1, 0.6, 0], [0, 0.8, 0], [0, 0, 1]]  # its columns have the length 1
TRANSFORMS = {
    "identity": [_matrix()],
    "shifted": [_matrix((5, 0, 0))],
    "mirrored": [_matrix(linear=MIRROR_X)],
    "two": [_matrix((5, 0, 0)), _matrix((0, 4, 0), QUARTER)],
    "one_mirrored": [_matrix((5, 0, 0)), _matrix((0, 4, 0), MIRROR_X)],
    "overlapping": [_matrix(), _matrix((0.35, 0.1, 0.05))],
    "scaled": [_matrix((1, 0, 0), np.eye(3) * 2)],
}
PARTS = {
    "plain": lambda: ada.Placement(),
    "mirrored": lambda: ada.Placement((10, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1)),
}
CUTS = {
    "none": lambda: None,
    "half_space": lambda: ada.BoolHalfSpace((0.3, 0, 0), (1, 0, 0)),
    "wedge": lambda: ada.PrimExtrude("h", [(0, 0), (0.4, 0), (0, 0.2)], 1, (0, 0, 1), (0.3, 0.1, -0.5), (1, 0, 0)),
}


def _block():
    return so.Box(Axis2Placement3D(Point(0, 0, 0), Direction(0, 0, 1), Direction(1, 0, 0)), 1.0, 0.5, 0.2)


CORNERS = [(0, 0, 0), (1, 0, 0), (0, 0.5, 0), (0, 0, 0.3)]
MESHES = {
    "triangles": lambda: su.TriangulatedFaceSet([Point(*c) for c in CORNERS], [], [1, 3, 2, 1, 2, 4, 2, 3, 4, 3, 1, 4]),
    "polygons": lambda: su.PolygonalFaceSet([Point(*c) for c in CORNERS], [[1, 3, 2], [1, 2, 4], [2, 3, 4], [3, 1, 4]]),
}


def _model(geometry, transforms, cut=None, part="plain") -> ada.Assembly:
    shape = ada.Shape("s", Geometry("g", geometry, transforms=transforms), color="red", metadata={"set": {"k": 1}})
    if cut is not None:
        shape.add_boolean(cut)
    return ada.Assembly("a") / (ada.Part("p", placement=PARTS[part]()) / shape)


def _facts(meshes) -> tuple[float, np.ndarray, np.ndarray]:
    """The volume, the centre of mass and the box of meshes that each face outwards"""
    volume, moment, points = 0.0, np.zeros(3), []
    for vertices, faces in meshes:
        vertices = np.asarray(vertices, dtype=float).reshape(-1, 3)
        a, b, c = (vertices[np.asarray(faces, dtype=int).reshape(-1, 3)[:, i]] for i in range(3))
        volumes = np.einsum("ij,ij->i", a, np.cross(b, c)) / 6
        volume, moment = volume + abs(volumes.sum()), moment + np.sign(volumes.sum()) * (volumes @ (a + b + c) / 4)
        points.append(vertices)
    points = np.concatenate(points)
    return volume, moment / volume, np.array([points.min(axis=0), points.max(axis=0)])


def _drawn(assembly):
    return _facts(
        (m.position, m.indices) for m in BatchTessellator().batch_tessellate(assembly.get_all_physical_objects())
    )


def _bodies(f) -> list:
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    shapes = (ifcopenshell.geom.create_shape(settings, p).geometry for p in f.by_type("IfcBuildingElementProxy"))
    return [(np.array(s.verts).reshape(-1, 3), np.array(s.faces).reshape(-1, 3)) for s in shapes]


def _written(assembly, path, writer):
    assembly.to_ifc(path, writer=writer)
    return ifcopenshell.open(str(path))


def _assert_same(written, drawn):
    assert written[0] == pytest.approx(drawn[0], rel=1e-4)
    assert written[1] == pytest.approx(drawn[1], abs=1e-3)
    assert written[2] == pytest.approx(drawn[2], abs=1e-3)


@both_writers
@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("cut", CUTS)
@pytest.mark.parametrize("where", TRANSFORMS)
def test_a_cut_shape_is_written_as_it_is_drawn(tmp_path, where, cut, part, writer):
    def model():
        return _model(_block(), TRANSFORMS[where], CUTS[cut](), part)

    f = _written(model(), tmp_path / "f.ifc", writer)

    _assert_same(_facts(_bodies(f)), _drawn(model()))


@both_writers
def test_a_half_space_in_a_shifted_shape_by_hand(tmp_path, writer):
    f = _written(_model(_block(), TRANSFORMS["shifted"], CUTS["half_space"]()), tmp_path / "f.ifc", writer)
    assert _facts(_bodies(f))[2] == pytest.approx(np.array([(5, 0, 0), (5.3, 0.5, 0.2)]), abs=1e-6)

    f = _written(_model(_block(), TRANSFORMS["mirrored"], CUTS["half_space"]()), tmp_path / "m.ifc", writer)
    assert _facts(_bodies(f))[2] == pytest.approx(np.array([(-0.3, 0, 0), (0, 0.5, 0.2)]), abs=1e-6)


@both_writers
@pytest.mark.parametrize("part", PARTS)
@pytest.mark.parametrize("mesh", MESHES)
@pytest.mark.parametrize("where", TRANSFORMS)
def test_a_mesh_stays_a_mesh_that_faces_outwards(tmp_path, where, mesh, part, writer):
    f = _written(_model(MESHES[mesh](), TRANSFORMS[where], part=part), tmp_path / "f.ifc", writer)

    _assert_same(_facts(_bodies(f)), _drawn(_model(MESHES[mesh](), TRANSFORMS[where], part=part)))
    assert f.by_type("IfcTessellatedFaceSet")
    for vertices, faces in _bodies(f):
        a, b, c = (vertices[faces[:, i]] for i in range(3))
        assert np.einsum("ij,ij->i", a, np.cross(b, c)).sum() > 0


@pytest.mark.parametrize("transforms", [[_matrix(linear=SHEAR)], [_matrix(), _matrix((0, 3, 0), SHEAR)]])
def test_a_transform_that_shears_is_not_written_as_another(tmp_path, transforms):
    with pytest.raises(NativeExportUnsupported, match="s .*shears"):
        _model(_block(), transforms).to_ifc(tmp_path / "f.ifc", writer="native")

    warnings, handler, logger = [], logging.Handler(), logging.getLogger("ada")
    handler.emit = lambda record: warnings.append(record.getMessage())
    logger.addHandler(handler)
    try:
        f = _written(_model(_block(), transforms), tmp_path / "f.ifc", "ifcopenshell")
    finally:
        logger.removeHandler(handler)
    assert not f.by_type("IfcBuildingElementProxy")
    assert any('"s"' in w and "shears" in w for w in warnings)


@both_writers
def test_every_place_of_a_shape_has_its_opening_or_its_hole_and_its_description(tmp_path, writer):
    f = _written(_model(_block(), TRANSFORMS["two"], CUTS["wedge"]()), tmp_path / "f.ifc", writer)

    products = f.by_type("IfcBuildingElementProxy")
    assert [ifcopenshell.util.element.get_psets(p)["set"]["k"] for p in products] == [1, 1]
    assert {ifcopenshell.util.element.get_container(p).Name for p in products} == {"p"}
    assert len({p.GlobalId for p in products}) == 2
    assert len(products[0].HasOpenings) == 1


@pytest.mark.parametrize("cut", ["none", "wedge"])
def test_a_shape_in_two_places_on_a_layer(tmp_path, cut):
    assembly = _model(_block(), TRANSFORMS["two"], CUTS[cut]())
    (shape,) = assembly.get_all_physical_objects()
    assembly.presentation_layers.add_object(shape, "layer")

    f = _written(assembly, tmp_path / "f.ifc", "ifcopenshell")

    (layer,) = f.by_type("IfcPresentationLayerAssignment")
    assert len(layer.AssignedItems) == 2


@both_writers
@pytest.mark.parametrize("cut", ["half_space", "wedge"])
@pytest.mark.parametrize("where", ["identity", "mirrored", "two", "scaled"])
def test_a_shape_read_from_its_stored_buffer(tmp_path, where, cut, writer):
    def model():
        encoder, store = _Encoder(), ShapeStore()
        blob = bytes(encoder.finish([(encoder.root(Geometry("g", _block())), "s")]))
        shape = ShapeProxy("s", store, store.add_blob(blob, gid="g", transforms=TRANSFORMS[where]))
        shape.add_boolean(CUTS[cut]())
        return ada.Assembly("a") / (ada.Part("p", placement=PARTS["mirrored"]()) / shape)

    _assert_same(_facts(_bodies(_written(model(), tmp_path / "f.ifc", writer))), _drawn(model()))


@pytest.mark.parametrize("where", [None, "shifted"])
def test_a_stored_buffer_as_a_reader_leaves_it(tmp_path, where):
    """An array and not bytes, which goes into the file as it is when nothing cuts or scales it"""
    encoder, store = _Encoder(), ShapeStore()
    blob = np.frombuffer(encoder.finish([(encoder.root(Geometry("g", _block())), "s")]), dtype=np.uint8)
    shape = ShapeProxy("s", store, store.add_blob(blob, gid="g", transforms=where and TRANSFORMS[where]))
    f = _written(ada.Assembly("a") / (ada.Part("p") / shape), tmp_path / "f.ifc", "native")

    assert _facts(_bodies(f))[0] == pytest.approx(0.1)


def test_a_cut_with_a_sphere_is_an_opening_of_a_shifted_shape(tmp_path):
    """The native writer knows no sphere within a body, but it does as an opening"""
    shape = _model(_block(), TRANSFORMS["shifted"], ada.PrimSphere("h", (0.3, 0.2, 0.1), 0.08))
    f = _written(shape, tmp_path / "f.ifc", "native")

    (opening,) = f.by_type("IfcOpeningElement")
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    vertices = np.array(ifcopenshell.geom.create_shape(settings, opening).geometry.verts).reshape(-1, 3)
    assert (vertices.min(axis=0) + vertices.max(axis=0)) / 2 == pytest.approx((5.3, 0.2, 0.1), abs=2e-3)
