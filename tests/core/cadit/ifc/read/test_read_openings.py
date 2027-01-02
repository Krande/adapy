"""The openings of an element: cut where the file has them, wherever the element is, and of the shape the file states.

Each file is made here: a slab of 4 x 4 x 0.2 m, or a wall, with openings, placed by itself and by its storey. The
volume alone does not tell a hole that is somewhere else in the slab, so the centre of mass is compared too."""

from __future__ import annotations

import copy
import math

import ifcopenshell
import ifcopenshell.guid
import numpy as np
import pytest

import ada
from ada.cadit.ifc.read.read_openings import circle_read_for
from ada.config import logger
from ada.fem.formats import conversion_report

pytestmark = pytest.mark.adacpp
#: For the tests that measure a solid. Of the kernels only adacpp builds what is read here: pythonocc's builders take no
#: outline with 2D points, and sew no shell of the faceted bodies.
on_adacpp = pytest.mark.parametrize("backend", ["adacpp"], indirect=True)

SIDE, THICKNESS = 4.0, 0.2
#: What cuts all of the slab: from below its underside to above its top
THROUGH = (-0.1, 0.4)
HALF_PI = math.pi / 2


def _matrix(origin=(0, 0, 0), about_z=0.0, about_x=0.0) -> np.ndarray:
    c, s = math.cos(about_z), math.sin(about_z)
    z = np.array([[c, -s, 0], [s, c, 0], [0, 0, 1]])
    c, s = math.cos(about_x), math.sin(about_x)
    m = np.eye(4)
    m[:3, :3], m[:3, 3] = z @ np.array([[1, 0, 0], [0, c, -s], [0, s, c]]), origin
    return m


PLACES = {
    "at the origin": _matrix(),
    "beside it": _matrix((1, 0, 0)),
    "away": _matrix((20, 10, 3)),
    "turned": _matrix((3, 4, 5), 0.6, 0.9),
    "far away": _matrix((400000, 6000000, 100), 0.3),
}
STOREYS = {"no storey": None, "moved": _matrix((7, -3, 2)), "moved and turned": _matrix((7, -3, 2), 0.4)}


class _Model:
    """A file in metres or millimetres; every length here is given in metres."""

    def __init__(self, storey=None, mm=False):
        self.f = f = ifcopenshell.file(schema="IFC4")
        self.k = 1000.0 if mm else 1.0
        self.context = f.createIfcGeometricRepresentationContext(None, "Model", 3, 1e-6, self.axes(np.eye(4)), None)
        units = [
            f.createIfcSIUnit(None, "LENGTHUNIT", "MILLI" if mm else None, "METRE"),
            f.createIfcSIUnit(None, "PLANEANGLEUNIT", None, "RADIAN"),
        ]
        project = self.rooted("IfcProject", Name="project")
        project.RepresentationContexts, project.UnitsInContext = [self.context], f.createIfcUnitAssignment(units)
        self.level = self.rooted("IfcSite", Name="site")
        self.rooted("IfcRelAggregates", RelatingObject=project, RelatedObjects=[self.level])
        if storey is not None:
            site, place = self.level, self.placed(storey)
            self.level = self.rooted("IfcBuildingStorey", Name="storey", ObjectPlacement=place)
            self.rooted("IfcRelAggregates", RelatingObject=site, RelatedObjects=[self.level])

    def rooted(self, kind, **attributes):
        return self.f.create_entity(kind, ifcopenshell.guid.new(), **attributes)

    def point(self, *c):
        return self.f.createIfcCartesianPoint([float(v) * self.k for v in c])

    def direction(self, *c):
        return self.f.createIfcDirection([float(v) for v in c])

    def axes(self, m):
        return self.f.createIfcAxis2Placement3D(
            self.point(*m[:3, 3]), self.direction(*m[:3, 2]), self.direction(*m[:3, 0])
        )

    def placed(self, m, by=None):
        return self.f.createIfcLocalPlacement(by, self.axes(m))

    def profile(self, kind, at=None, **lengths):
        position = at and self.f.createIfcAxis2Placement2D(self.point(*at), self.direction(0, 1))
        lengths = {name: float(v) * self.k for name, v in lengths.items()}
        return self.f.create_entity(kind, ProfileType="AREA", Position=position, **lengths)

    def outline(self, curve):
        return self.f.createIfcArbitraryClosedProfileDef("AREA", None, curve)

    def indexed(self, points, *parts):
        """An IfcIndexedPolyCurve: a part of three indices whose first is negative is an arc"""
        f = self.f
        coordinates = f.createIfcCartesianPointList2D([[float(v) * self.k for v in p] for p in points])
        segments = [
            f.createIfcArcIndex(tuple(abs(i) for i in p)) if p[0] < 0 else f.createIfcLineIndex(p) for p in parts
        ]
        return self.outline(f.createIfcIndexedPolyCurve(coordinates, segments, False))

    def extruded(self, profile, z0, depth, at=(0.0, 0.0), direction=1):
        place = self.axes(_matrix((*at, z0)))
        return self.f.createIfcExtrudedAreaSolid(profile, place, self.direction(0, 0, direction), depth * self.k)

    def product(self, kind, name, items, placement, representation="SweptSolid"):
        body = self.f.createIfcShapeRepresentation(self.context, "Body", representation, items)
        shape = self.f.createIfcProductDefinitionShape(None, None, [body])
        return self.rooted(kind, Name=name, ObjectPlacement=placement, Representation=shape)

    def element(self, kind, m, items, **kwargs):
        made = self.product(kind, "host", items, self.placed(m, self.level.ObjectPlacement), **kwargs)
        self.rooted("IfcRelContainedInSpatialStructure", RelatedElements=[made], RelatingStructure=self.level)
        return made

    def slab_body(self, polyline=True):
        corners = [(0, 0), (SIDE, 0), (SIDE, SIDE), (0, SIDE)]
        if polyline:
            profile = self.outline(self.f.createIfcPolyline([self.point(*c) for c in (*corners, corners[0])]))
        else:
            profile = self.indexed(corners, (1, 2, 3, 4, 1))
        return self.extruded(profile, 0.0, THICKNESS)

    def slab(self, m, kind="IfcSlab"):
        return self.element(kind, m, [self.slab_body()])

    def opening(self, host, item, name="hole"):
        place = self.placed(np.eye(4), host.ObjectPlacement)
        made = self.product("IfcOpeningElement", name, [item], place)
        self.rooted("IfcRelVoidsElement", RelatingBuildingElement=host, RelatedOpeningElement=made)
        return made

    def square(self, at=(1.0, 1.0), z=THROUGH, side=0.5):
        return self.extruded(self.profile("IfcRectangleProfileDef", XDim=side, YDim=side), *z, at=at)

    def write(self, path):
        self.f.write(str(path))
        return path


def _read(path, **kwargs):
    (obj,) = ada.from_ifc(path, **kwargs).get_all_physical_objects()
    return obj


def _measured(backend, solid) -> tuple[float, np.ndarray]:
    return backend.volume(solid), np.asarray(backend.center_of_mass(solid), dtype=float)


def _round_faces(backend, solid) -> int:
    return sum(backend.face_surface_type(f).lower().startswith("cyl") for f in backend.faces(solid))


def _slab_without(*holes, slab=(SIDE * SIDE * THICKNESS, (SIDE / 2, SIDE / 2, THICKNESS / 2))):
    """The volume and centre of mass of the slab without the ``holes``, each a volume and its centre"""
    volume = slab[0] - sum(v for v, _ in holes)
    centre = slab[0] * np.array(slab[1], dtype=float) - sum(v * np.array(c, dtype=float) for v, c in holes)
    return volume, centre / volume


def _cut_by(tmp_path, model, profile, at=(1.5, 1.5)):
    """The slab read with an opening of ``profile`` all through it, and the findings on it"""
    model.opening(model.slab(PLACES["away"]), model.extruded(profile, *THROUGH, at=at))
    with conversion_report.collect() as report:
        return _read(model.write(tmp_path / "a.ifc")), report.findings


def _assert_is(backend, solid, expected, m=None, storey=None, tol=1e-5):
    volume, centre = _measured(backend, solid)
    world = (np.eye(4) if storey is None else storey) @ (np.eye(4) if m is None else m)
    assert volume == pytest.approx(expected[0], abs=tol)
    np.testing.assert_allclose(centre, world[:3, :3] @ expected[1] + world[:3, 3], atol=tol * 10)


SQUARE = (0.25 * THICKNESS, (1.0, 1.0, THICKNESS / 2))


# ---- where the opening is ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("storey", STOREYS)
@pytest.mark.parametrize("place", [p for p in PLACES if p != "far away"])
@pytest.mark.parametrize("kind", ["IfcSlab", "IfcBuildingElementProxy", "IfcPlate", "IfcBeam"])
@on_adacpp
def test_an_opening_is_where_the_file_has_it(tmp_path, kind, place, storey, pinned_backend):
    model = _Model(STOREYS[storey])
    model.opening(model.slab(PLACES[place], kind), model.square())
    obj = _read(model.write(tmp_path / "a.ifc"))

    assert isinstance(obj, ada.Shape)
    _assert_is(pinned_backend, obj.shape_global(), _slab_without(SQUARE), PLACES[place], STOREYS[storey])


@on_adacpp
def test_an_opening_far_from_the_origin_is_exact(tmp_path, pinned_backend):
    model = _Model()
    model.opening(model.slab(PLACES["far away"]), model.square())
    _assert_is(pinned_backend, _read(model.write(tmp_path / "a.ifc")).solid_occ(), _slab_without(SQUARE))


@pytest.mark.parametrize("storey", STOREYS)
@pytest.mark.parametrize("place", ["at the origin", "away", "turned"])
@on_adacpp
def test_a_plate_keeps_its_opening(tmp_path, place, storey, pinned_backend):
    model = _Model(STOREYS[storey])
    plate = model.element("IfcPlate", PLACES[place], [model.slab_body(polyline=False)])
    material = model.f.create_entity("IfcMaterial", Name="S355")
    model.rooted("IfcRelAssociatesMaterial", RelatedObjects=[plate], RelatingMaterial=material)
    model.opening(plate, model.square())
    obj = _read(model.write(tmp_path / "a.ifc"))

    assert isinstance(obj, ada.Plate)
    _assert_is(pinned_backend, obj.shape_global(), _slab_without(SQUARE), PLACES[place], STOREYS[storey])


@pytest.mark.parametrize("storey", STOREYS)
@pytest.mark.parametrize("place", ["at the origin", "away", "turned"])
@on_adacpp
def test_a_wall_and_its_opening_are_placed_by_the_storey_too(tmp_path, place, storey, pinned_backend):
    model = _Model(STOREYS[storey])
    body = model.extruded(model.profile("IfcRectangleProfileDef", XDim=4, YDim=0.2), 0, 3, at=(2, 0))
    wall = model.element("IfcWall", PLACES[place], [body])
    line = model.f.createIfcPolyline([model.point(0, 0), model.point(4, 0)])
    axis = model.f.createIfcShapeRepresentation(model.context, "Axis", "Curve2D", [line])
    wall.Representation.Representations = [axis, *wall.Representation.Representations]
    thickness = model.f.createIfcPropertySingleValue("thickness", None, model.f.createIfcReal(0.2), None)
    properties = model.rooted("IfcPropertySet", Name="Properties", HasProperties=[thickness])
    model.rooted("IfcRelDefinesByProperties", RelatedObjects=[wall], RelatingPropertyDefinition=properties)
    model.opening(wall, model.square(at=(1.5, 0), z=(1, 1), side=1))
    obj = _read(model.write(tmp_path / "a.ifc"))

    assert isinstance(obj, ada.Wall)
    expected = _slab_without((0.2, (1.5, 0, 1.5)), slab=(2.4, (2, 0, 1.5)))
    _assert_is(pinned_backend, obj.shape_global(), expected, PLACES[place], STOREYS[storey])


def _two_boxes(model, m, gap):
    """A slab of two IfcFacetedBrep items, 2 x 4 x 0.2 m each, that touch or stand ``gap`` apart"""
    f = model.f
    items = []
    for x in (0, 2 + gap):
        corners = [model.point(x + a, b, c) for c in (0, 0.2) for a, b in ((0, 0), (2, 0), (2, 4), (0, 4))]
        sides = [(3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)]
        bounds = [f.createIfcFaceOuterBound(f.createIfcPolyLoop([corners[i] for i in s]), True) for s in sides]
        items.append(f.createIfcFacetedBrep(f.createIfcClosedShell([f.createIfcFace([b]) for b in bounds])))
    return model.element("IfcSlab", m, items, representation="Brep")


@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("gap", [0, 1], ids=["touching", "apart"])
@pytest.mark.parametrize("place", ["at the origin", "away", "turned"])
@on_adacpp
def test_a_body_of_several_items_is_cut_once(tmp_path, place, gap, mm, pinned_backend):
    """Each opening is one boolean of the object, which cuts the union of the items."""
    m = PLACES[place]
    model = _Model(mm=mm)
    slab = _two_boxes(model, m, gap)
    model.opening(slab, model.square())
    model.opening(slab, model.square(at=(1.0, 3.0), z=(0.1, 1.0)), "one that ends inside")
    path = model.write(tmp_path / "a.ifc")
    with conversion_report.collect() as report:
        assembly = ada.from_ifc(path)
    (obj,) = assembly.get_all_physical_objects()
    assert not report.findings
    assert len(obj.booleans) == 2

    blind = (0.25 * 0.1, (1.0, 3.0, 0.15))
    whole = (SIDE * SIDE * THICKNESS, (2 + gap / 2, 2, 0.1))
    expected = _slab_without(SQUARE, blind, slab=whole)
    _assert_is(pinned_backend, obj.shape_global(), expected, m)

    # Read back every solid of the written STEP file (OCC wraps multi-solid objects in a leading
    # compound followed by each solid; the streaming writer emits each solid directly).
    assembly.to_stp(tmp_path / "a.stp")
    data = (tmp_path / "a.stp").read_bytes()
    assert data.count(b"MANIFOLD_SOLID_BREP(") == 1 + gap
    read = pinned_backend.read_step_shapes(data, "M")
    compounds = [r.shape for r in read if len(pinned_backend.solids(r.shape)) > 1]
    solids = [s for sh in (compounds[:1] or [r.shape for r in read]) for s in pinned_backend.solids(sh)]
    assert len(solids) == 1 + gap
    parts = [_measured(pinned_backend, s) for s in solids]
    total_vol = sum(v for v, _ in parts)
    centre = sum(v * c for v, c in parts) / total_vol
    assert total_vol == pytest.approx(expected[0], abs=1e-5)
    np.testing.assert_allclose(centre, m[:3, :3] @ expected[1] + m[:3, 3], atol=1e-4)


def test_a_body_the_ifc_kernel_built_is_taken_as_it_is(tmp_path, monkeypatch):
    """The kernel cuts the openings out itself; a stand-in for it, as it is not in every environment."""
    from ada.cadit.ifc.read import read_shapes

    built = ada.PrimBox("built", (0, 0, 0), (4, 4, 0.2)).solid_occ()
    monkeypatch.setattr(read_shapes, "_read_shape_geometry", lambda *a, **k: (None, built, None))
    model = _Model()
    slab = model.slab(PLACES["at the origin"])
    model.opening(slab, model.square())
    ellipse = model.profile("IfcEllipseProfileDef", SemiAxis1=0.3, SemiAxis2=0.2)
    model.opening(slab, model.extruded(ellipse, *THROUGH, at=(3, 3)), "not read by adapy")
    with conversion_report.collect() as report:
        obj = _read(model.write(tmp_path / "a.ifc"))
    assert obj.solid_occ() is built
    assert not obj.booleans
    assert not report.findings


@pytest.mark.parametrize("own", [False, True], ids=["the part is moved", "the object is moved"])
@on_adacpp
def test_what_adapy_wrote_keeps_its_cuts(tmp_path, own, pinned_backend):
    def moved():
        return ada.Placement((3, 4, 5), xdir=(0, 1, 0), zdir=(0, 0, 1))

    place = {"placement": moved()} if own else {}
    plate = ada.Plate("plate", [(0, 0), (4, 0), (4, 4), (0, 4)], 0.2, **place)
    plate.add_boolean(ada.PrimBox("box", (1, 1, -1), (1.5, 1.5, 1)))
    beam = ada.Beam("beam", (0, 0, 0), (4, 0, 0), "IPE300", **({"placement": moved()} if own else {}))
    beam.add_boolean(ada.PrimCyl("cyl", (1, -1, 0), (1, 1, 0), 0.05))
    part = ada.Part("part", **({} if own else {"placement": moved()}))
    before = {o.name: o for o in (plate, beam)}
    model = ada.Assembly("a") / (part / [plate, beam])
    model.to_ifc(tmp_path / "a.ifc")

    read = {o.name: o for o in ada.from_ifc(tmp_path / "a.ifc").get_all_physical_objects()}
    for name, obj in before.items():
        assert type(read[name]) is type(obj)
        _assert_is(pinned_backend, read[name].shape_global(), _measured(pinned_backend, obj.shape_global()))


@pytest.mark.parametrize("target", [(5, 0, 0, 1.0), (5, 0, 0, 2.0), (0, 0, 0, -1.0)], ids=["moved", "scaled", "mirror"])
@pytest.mark.parametrize("cut", ["extrusion", "outline", "block", "slot"])
@on_adacpp
def test_an_opening_in_a_mapped_body(tmp_path, target, cut, pinned_backend):
    """The body is carried by a transform beside the placement: the cut is stated where that puts it back."""
    *origin, scale = target
    model = _Model()
    slab = model.slab(PLACES["away"])
    (body,) = slab.Representation.Representations
    source = model.f.createIfcRepresentationMap(model.axes(np.eye(4)), body)
    turn = {"Axis1": model.direction(-1, 0, 0)} if scale < 0 else {"Axis1": model.direction(1, 0, 0)}
    turn |= {"Axis2": model.direction(0, 1, 0), "Axis3": model.direction(0, 0, 1)}
    operator = model.f.create_entity(
        "IfcCartesianTransformationOperator3D", LocalOrigin=model.point(*origin), Scale=abs(scale), **turn
    )
    mapped = model.f.createIfcMappedItem(source, operator)
    slab.Representation.Representations = [
        model.f.createIfcShapeRepresentation(model.context, "Body", "MappedRepresentation", [mapped])
    ]
    # In the frame of the element: an outline with no symmetry, of which a mirror image is another one
    at = (origin[0] + (1.0 if scale > 0 else -1.0), 1.0, -0.1)
    area, middle = {
        "extrusion": (0.25, (0, 0)),
        "outline": (0.5 * 0.4 * 0.3, (0.4 / 3, 0.1)),
        "block": (0.4 * 0.3, (0.2, 0.15)),
        "slot": (HALF_PI * 0.04, (0.2, -0.8 / (3 * math.pi))),
    }[cut]
    if cut == "block":
        item = model.f.createIfcBlock(model.axes(_matrix(at)), 0.4, 0.3, 1.0)
    else:
        profile = {
            "extrusion": lambda: model.profile("IfcRectangleProfileDef", XDim=0.5, YDim=0.5),
            "outline": lambda: model.indexed([(0, 0), (0.4, 0), (0, 0.3)], (1, 2, 3, 1)),
            "slot": lambda: model.indexed([(0, 0), (0.2, -0.2), (0.4, 0)], (-1, 2, 3), (3, 1)),
        }[cut]()
        item = model.extruded(profile, at[2], 1.0, at=at[:2])
    model.opening(slab, item)
    obj = _read(model.write(tmp_path / "a.ifc"))

    # As the body has it, before its transform
    x, y = at[0] + middle[0], at[1] + middle[1]
    x = (x - origin[0]) / scale if scale > 0 else -x
    hole = (area / scale**2 * THICKNESS, (x, y / abs(scale), THICKNESS / 2))
    _assert_is(pinned_backend, obj.solid_occ(), _slab_without(hole))


def test_an_opening_of_a_body_in_several_places_is_reported(tmp_path):
    """One body is shared by all the places, and a cut in it would be in each of them. Places with unequal scales cannot
    be taken into the body, so they stay places."""
    model = _Model()
    slab = model.slab(PLACES["away"])
    (body,) = slab.Representation.Representations
    source = model.f.createIfcRepresentationMap(model.axes(np.eye(4)), body)
    items = [
        model.f.createIfcMappedItem(
            source,
            model.f.create_entity(
                "IfcCartesianTransformationOperator3DnonUniform",
                LocalOrigin=model.point(x, 0, 0),
                Scale=1.0,
                Scale2=2.0,
                Scale3=1.0,
            ),
        )
        for x in (0, 5)
    ]
    slab.Representation.Representations = [
        model.f.createIfcShapeRepresentation(model.context, "Body", "MappedRepresentation", items)
    ]
    model.opening(slab, model.square())
    with conversion_report.collect() as report:
        obj = _read(model.write(tmp_path / "a.ifc"))
    assert not obj.booleans
    assert [f.keyword for f in report.findings] == ["IfcMappedItem"]


# ---- what else is cut ----------------------------------------------------------------------------------------------
def _clipped_slab(model, m):
    """The slab clipped at x = 3"""
    across = np.eye(4)
    across[:3, :3], across[:3, 3] = [[0, 0, 1], [1, 0, 0], [0, 1, 0]], (3, 0, 0)
    half_space = model.f.createIfcHalfSpaceSolid(model.f.createIfcPlane(model.axes(across)), False)
    clipped = model.f.createIfcBooleanClippingResult("DIFFERENCE", model.slab_body(), half_space)
    return model.element("IfcSlab", m, [clipped], representation="Clipping")


CLIPPED = (3 * SIDE * THICKNESS, (1.5, 2.0, 0.1))
BLIND = (0.09 * 0.1, (2.5, 3.0, 0.15))


@on_adacpp
def test_a_clipped_body_keeps_its_clipping_beside_its_openings(tmp_path, pinned_backend):
    model = _Model(STOREYS["moved"])
    slab = _clipped_slab(model, PLACES["turned"])
    model.opening(slab, model.square())
    model.opening(slab, model.square(at=(2.5, 3.0), z=(0.1, 1.0), side=0.3), "one that ends inside")
    obj = _read(model.write(tmp_path / "a.ifc"))
    expected = _slab_without(SQUARE, BLIND, slab=CLIPPED)
    _assert_is(pinned_backend, obj.shape_global(), expected, PLACES["turned"], STOREYS["moved"])

    # Asked again it has each cut once, and the geometry it carries has its own only
    assert [len(obj.solid_geom().bool_operations) for _ in range(2)] == [3, 3]
    assert len(obj.geom.bool_operations) == 1


@pytest.mark.parametrize("writer", ["native", "ifcopenshell"])
@on_adacpp
def test_an_element_is_written_and_moved_with_its_openings(tmp_path, writer, pinned_backend):
    model = _Model(STOREYS["moved and turned"])
    slab = _clipped_slab(model, PLACES["turned"])
    model.opening(slab, model.square())
    model.opening(slab, model.square(at=(2.5, 3.0), z=(0.1, 1.0), side=0.3), "one that ends inside")
    assembly = ada.from_ifc(model.write(tmp_path / "a.ifc"))
    (obj,) = assembly.get_all_physical_objects()
    expected = _slab_without(SQUARE, BLIND, slab=CLIPPED)
    _assert_is(pinned_backend, copy.deepcopy(obj).solid_occ(), expected)

    assembly.to_ifc(tmp_path / "b.ifc", writer=writer)
    back = _read(tmp_path / "b.ifc")
    _assert_is(pinned_backend, back.shape_global(), expected, PLACES["turned"], STOREYS["moved and turned"])

    old = obj.placement
    obj.placement = ada.Placement(old.origin + np.array((10, 0, 0)), xdir=old.xdir, ydir=old.ydir, zdir=old.zdir)
    _assert_is(
        pinned_backend,
        obj.shape_global(),
        expected,
        PLACES["turned"],
        _matrix((10, 0, 0)) @ STOREYS["moved and turned"],
    )


@pytest.mark.parametrize("mm", [False, True], ids=["file in m", "file in mm"])
@pytest.mark.parametrize("units", ["m", "mm"])
@on_adacpp
def test_the_cuts_follow_a_change_of_units(tmp_path, mm, units, pinned_backend):
    model = _Model(mm=mm)
    model.opening(model.slab(PLACES["away"]), model.square())
    assembly = ada.from_ifc(model.write(tmp_path / "a.ifc"), units=units)
    (obj,) = assembly.get_all_physical_objects()
    in_units = {"m": 1.0, "mm": 1000.0}
    assert pinned_backend.volume(obj.solid_occ()) == pytest.approx(3.15 * in_units[units] ** 3, rel=1e-6)

    other = "m" if units == "mm" else "mm"
    assembly.units = other
    assert pinned_backend.volume(obj.solid_occ()) == pytest.approx(3.15 * in_units[other] ** 3, rel=1e-6)


# ---- the outline of the opening ------------------------------------------------------------------------------------
def _composite_slot(model):
    f = model.f

    def end(x, *trims):
        circle = f.createIfcCircle(f.createIfcAxis2Placement2D(model.point(x, 0.1), None), 0.1 * model.k)
        return f.createIfcTrimmedCurve(circle, *([model.point(*t)] for t in trims), True, "CARTESIAN")

    curves = [
        (f.createIfcPolyline([model.point(0, 0), model.point(0.4, 0)]), True),
        (end(0.4, (0.4, 0), (0.4, 0.2)), True),
        (f.createIfcPolyline([model.point(0, 0.2), model.point(0.4, 0.2)]), False),
        (end(0, (0, 0.2), (0, 0)), True),
    ]
    segments = [f.createIfcCompositeCurveSegment("CONTINUOUS", same, curve) for curve, same in curves]
    return model.outline(f.createIfcCompositeCurve(segments, False))


def _composite_circle(model, trims=(0.0, 2 * math.pi), sense=True, radius=0.25):
    """A circle as the one segment of a composite curve: trimmed by angles, by points, or (None) not trimmed"""
    f = model.f
    curve = f.createIfcCircle(f.createIfcAxis2Placement2D(model.point(0, 0), None), radius * model.k)
    if trims is not None:
        by_points = isinstance(trims[0], tuple)
        ends = [[model.point(*t) if by_points else f.createIfcParameterValue(float(t))] for t in trims]
        curve = f.createIfcTrimmedCurve(curve, *ends, sense, "CARTESIAN" if by_points else "PARAMETER")
    segment = f.createIfcCompositeCurveSegment("CONTINUOUS", True, curve)
    return model.outline(f.createIfcCompositeCurve([segment], False))


ROUND = math.pi / 16
SLOT = 0.08 + math.pi * 0.01
SLOT_POINTS = [(0, 0), (0.4, 0), (0.5, 0.1), (0.4, 0.2), (0, 0.2), (-0.1, 0.1)]
#: name -> (the profile, its area, its centre, the round faces of the hole)
OUTLINES = {
    "circle": (lambda m: m.profile("IfcCircleProfileDef", Radius=0.25), ROUND, (0, 0), 1),
    "circle with a position": (
        lambda m: m.profile("IfcCircleProfileDef", at=(0.3, 0.2), Radius=0.25),
        ROUND,
        (0.3, 0.2),
        1,
    ),
    "circle as a curve": (
        lambda m: m.outline(
            m.f.createIfcCircle(m.f.createIfcAxis2Placement2D(m.point(0.1, 0), None), 0.25 * m.k),
        ),
        ROUND,
        (0.1, 0),
        1,
    ),
    "circle of two arcs": (
        lambda m: m.indexed([(-0.25, 0), (0, 0.25), (0.25, 0), (0, -0.25)], (-1, 2, 3), (-3, 4, 1)),
        ROUND,
        (0, 0),
        1,
    ),
    "circle as a composite curve": (_composite_circle, ROUND, (0, 0), 1),
    "slot": (
        lambda m: m.indexed(SLOT_POINTS, (1, 2), (-2, 3, 4), (4, 5), (-5, 6, 1)),
        SLOT,
        (0.2, 0.1),
        2,
    ),
    "slot as a composite curve": (_composite_slot, SLOT, (0.2, 0.1), 2),
    "I": (
        lambda m: m.profile(
            "IfcIShapeProfileDef", OverallWidth=0.4, OverallDepth=0.5, WebThickness=0.1, FlangeThickness=0.1
        ),
        0.11,
        (0, 0),
        0,
    ),
}


@pytest.mark.parametrize("mm", [False, True], ids=["m", "mm"])
@pytest.mark.parametrize("name", OUTLINES)
@on_adacpp
def test_an_opening_has_the_outline_of_the_file(tmp_path, name, mm, pinned_backend):
    """Its round faces are cylinders, not facets, and still are when it is written to IFC and read again."""
    make, area, (x, y), round_faces = OUTLINES[name]
    storey, m = STOREYS["moved and turned"], PLACES["turned"]
    model = _Model(storey, mm)
    model.opening(model.slab(m), model.extruded(make(model), 0.1, 1.0, at=(1.5, 1.5)))  # it ends inside the slab
    expected = _slab_without((area * 0.1, (1.5 + x, 1.5 + y, 0.15)))

    assembly = ada.from_ifc(model.write(tmp_path / "a.ifc"))
    assembly.to_ifc(tmp_path / "b.ifc")
    for path in ("a.ifc", "b.ifc"):
        solid = _read(tmp_path / path).shape_global()
        _assert_is(pinned_backend, solid, expected, m, storey)
        assert _round_faces(pinned_backend, solid) == round_faces

    assembly.to_stp(tmp_path / "a.stp")
    written = [
        s
        for r in pinned_backend.read_step_shapes((tmp_path / "a.stp").read_bytes(), "M")
        for s in pinned_backend.solids(r.shape)
    ]
    assert len(written) == 1
    _assert_is(pinned_backend, written[0], expected, m, storey)
    assert _round_faces(pinned_backend, written[0]) == round_faces


TURN = 2 * math.pi


def _drawn_circle(model, sides=24):
    turns = [2 * math.pi * i / sides for i in range(sides + 1)]
    return model.outline(model.f.createIfcPolyline([model.point(math.cos(a) / 4, math.sin(a) / 4) for a in turns]))


@pytest.mark.parametrize("name", [*OUTLINES, "drawn circle", "coarse polygon", "ellipse"])
def test_the_circle_a_profile_is_read_for_is_the_one_that_is_cut(tmp_path, name):
    others = {
        "drawn circle": _drawn_circle,
        "coarse polygon": lambda m: _drawn_circle(m, 12),
        "ellipse": lambda m: m.profile("IfcEllipseProfileDef", SemiAxis1=0.3, SemiAxis2=0.2),
    }
    model = _Model()
    profile = others[name](model) if name in others else OUTLINES[name][0](model)
    circle = circle_read_for(profile)
    obj, _ = _cut_by(tmp_path, model, profile)

    cut = [b.primitive for b in obj.booleans if isinstance(b.primitive, ada.PrimCyl)]
    assert (circle is not None) == bool(cut) == ("circle" in name)
    if circle is not None:
        assert circle.radius == pytest.approx(cut[0].r)
        np.testing.assert_allclose(np.array(cut[0].p1)[:2], np.add(circle.centre, 1.5), atol=1e-9)


@pytest.mark.parametrize("sense", [True, False], ids=["with the angle", "against it"])
@pytest.mark.parametrize(
    "trims, degrees",
    [
        ((2.3, 2.3 + TURN), False),
        ((2.3 + TURN, 2.3), False),
        ((150, 510), True),
        ((510, 150), True),
        ((20, 20 + 360), True),
        ((20 + 360, 20), True),
        (((0.15, 0.2), (0.15, 0.2)), False),
    ],
)
@on_adacpp
def test_a_whole_turn_is_a_circle_however_its_trims_are_rounded(tmp_path, trims, degrees, sense, pinned_backend):
    """In radians a turn from 2.3, or from 20 degrees, comes out a little more than one: 9e-16 after the first."""
    model = _Model()
    if degrees:
        f = model.f
        size = f.createIfcMeasureWithUnit(f.createIfcPlaneAngleMeasure(math.pi / 180), f.by_type("IfcSIUnit")[1])
        exponents = f.createIfcDimensionalExponents(0, 0, 0, 0, 0, 0, 0)
        degree = f.createIfcConversionBasedUnit(exponents, "PLANEANGLEUNIT", "DEGREE", size)
        (units,) = f.by_type("IfcUnitAssignment")
        units.Units = [units.Units[0], degree]
    obj, findings = _cut_by(tmp_path, model, _composite_circle(model, trims, sense))
    assert not findings
    solid = obj.solid_occ()
    _assert_is(pinned_backend, solid, _slab_without((ROUND * THICKNESS, (1.5, 1.5, 0.1))))
    assert _round_faces(pinned_backend, solid) == 1


def test_two_points_beside_each_other_are_no_whole_turn():
    from ada.cadit.ifc.read.read_openings import _arcs
    from ada.geom import curves as geo_cu
    from ada.geom.direction import Direction
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.points import Point

    circle = geo_cu.Circle(Axis2Placement3D(Point(0, 0, 0), Direction(0, 0, 1), Direction(1, 0, 0)), 1.0)
    near = Point(math.cos(1e-7), math.sin(1e-7))
    ((start, _, end),) = _arcs(geo_cu.TrimmedCurve(circle, Point(1.0, 0.0), near))
    assert math.dist(start, end) == pytest.approx(1e-7, rel=1e-3)


#: The unit square, with its corners in another order than round it
SHUFFLED = [(0, 0), (1, 1), (1, 0), (0, 1)]


@pytest.mark.parametrize(
    "points, lines",
    [
        (SHUFFLED, [(1, 3, 2, 4, 1)]),
        ([*SHUFFLED[:2], (3, 0.5), *SHUFFLED[2:]], [(1, 4, 2, 5, 1)]),
        (SHUFFLED, [(1, 3), (3, 2, 4), (4, 1)]),
        ([(0, 0), (1, 0), (1, 1), (0, 1)], []),
    ],
    ids=["another order", "a point not used", "several parts", "no segments"],
)
@on_adacpp
def test_an_outline_goes_the_way_of_its_segments(tmp_path, points, lines, pinned_backend):
    model = _Model()
    profile = model.indexed(points, *lines)
    if not lines:
        profile.OuterCurve.Segments = None
    obj, findings = _cut_by(tmp_path, model, profile, at=(1, 1))
    assert not findings
    _assert_is(pinned_backend, obj.solid_occ(), _slab_without((THICKNESS, (1.5, 1.5, 0.1))))


@on_adacpp
def test_an_outline_of_parts_that_do_not_join_is_reported(tmp_path, pinned_backend):
    model = _Model()
    obj, findings = _cut_by(tmp_path, model, model.indexed(SHUFFLED, (1, 3), (2, 4, 1)))
    assert [f.keyword for f in findings] == ["IfcArbitraryClosedProfileDef"]
    _assert_is(pinned_backend, obj.solid_occ(), _slab_without())


@pytest.mark.parametrize("trims", [None, (0.0, 2 * math.pi)], ids=["plain", "trimmed"])
@pytest.mark.parametrize("radius", [0.0, -0.25])
@on_adacpp
def test_a_circle_without_a_radius_in_a_composite_curve_is_reported(tmp_path, radius, trims, pinned_backend):
    model = _Model()
    obj, findings = _cut_by(tmp_path, model, _composite_circle(model, trims, radius=radius))
    assert ["without a Radius" in f.reason for f in findings] == [True]
    _assert_is(pinned_backend, obj.solid_occ(), _slab_without())


@on_adacpp
def test_an_opening_extruded_against_its_normal(tmp_path, pinned_backend):
    model = _Model()
    profile = model.profile("IfcCircleProfileDef", Radius=0.25)
    model.opening(model.slab(PLACES["away"]), model.extruded(profile, 0.3, 0.2, at=(1, 1), direction=-1))
    expected = _slab_without((ROUND * 0.1, (1, 1, 0.15)))
    _assert_is(pinned_backend, _read(model.write(tmp_path / "a.ifc")).solid_occ(), expected)


# ---- what is not read ----------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    "kind, lengths",
    [
        ("IfcEllipseProfileDef", {"SemiAxis1": 0.3, "SemiAxis2": 0.2}),
        ("IfcCircleHollowProfileDef", {"Radius": 0.3, "WallThickness": 0.1}),
        ("IfcCircleProfileDef", {"Radius": 0.0}),
    ],
)
@on_adacpp
def test_an_opening_that_is_left_out_is_in_the_report(tmp_path, monkeypatch, kind, lengths, pinned_backend):
    said = []
    monkeypatch.setattr(logger, "warning", lambda text, *a: said.append(str(text)))
    model = _Model()
    slab = model.slab(PLACES["away"])
    model.opening(slab, model.extruded(model.profile(kind, **lengths), *THROUGH, at=(1, 1)), "unread")
    model.opening(slab, model.square())
    with conversion_report.collect() as report:
        obj = _read(model.write(tmp_path / "a.ifc"))

    _assert_is(pinned_backend, obj.solid_occ(), _slab_without(SQUARE))  # the other one is cut
    (finding,) = report.findings
    assert (finding.kind, finding.keyword) == (conversion_report.OMITTED, kind)
    assert "unread" in finding.subject and "host" in finding.subject
    assert kind in finding.reason
    assert [t for t in said if '"unread" of "host"' in t]


@on_adacpp
def test_a_conversion_to_step_cuts_and_reports(tmp_path, capsys, pinned_backend):
    """The way a worker converts: the native writer refuses a cut, and the B-rep writer makes the file."""
    from ada.comms.rest.converters import engine_record
    from ada.comms.rest.converters.step_stream import _via_ifc_to_step

    storey, m = STOREYS["moved and turned"], PLACES["turned"]
    model = _Model(storey)
    slab = model.slab(m)
    model.opening(slab, model.extruded(model.profile("IfcCircleProfileDef", Radius=0.25), *THROUGH, at=(1, 1)))
    ellipse = model.profile("IfcEllipseProfileDef", SemiAxis1=0.3, SemiAxis2=0.2)
    model.opening(slab, model.extruded(ellipse, *THROUGH, at=(3, 3)), "unread")
    path = model.write(tmp_path / "a.ifc")
    capsys.readouterr()
    out = _via_ifc_to_step(path, lambda *a, **k: None)
    data = out.read_bytes()
    out.unlink()

    (solid,) = [s for r in pinned_backend.read_step_shapes(data, "M") for s in pinned_backend.solids(r.shape)]
    _assert_is(pinned_backend, solid, _slab_without((ROUND * THICKNESS, (1, 1, 0.1))), m, storey)
    assert _round_faces(pinned_backend, solid) == 1
    said = str(engine_record.parse(capsys.readouterr().err))
    assert "unread" in said and "host" in said and "IfcEllipseProfileDef" in said
