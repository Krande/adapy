"""A round hole is round in the file the native writer writes: the surfaces and the volume ifcopenshell's geometry engine
makes of it. adapy's own reader alone would not do: it makes a cylinder again of the polygon of one."""

from __future__ import annotations

import logging
import math

import ifcopenshell
import ifcopenshell.geom
import numpy as np
import pytest

import ada
from ada.cadit.ifc.native_caps import writer_records_version
from ada.cadit.ngeom.deserialize import NgeomDecodeError
from ada.core.guid import create_guid
from ada.fem.formats import conversion_report
from ada.geom import Geometry
from ada.geom import curves as cu
from ada.geom import solids as so
from ada.geom import surfaces as su
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

pytestmark = [
    pytest.mark.adacpp,
    pytest.mark.skipif(writer_records_version() < 4, reason="the installed adacpp reads no exact bodies of openings"),
]

T = 0.1  # thickness of the plate, 1 x 1
DISC = math.pi * 0.05**2


@pytest.fixture
def warnings_logged(caplog):
    """What the library warns of: its logger does not propagate to the one caplog listens to"""
    logger = logging.getLogger("ada")
    logger.addHandler(caplog.handler)
    yield lambda: [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING]
    logger.removeHandler(caplog.handler)


def _plate(**placed) -> ada.Plate:
    return ada.Plate("host", [(0, 0), (1, 0), (1, 1), (0, 1)], T, **placed)


def _cylinder(r=0.05, x=0.5, y=0.5, name="hole") -> ada.PrimCyl:
    return ada.PrimCyl(name, (x, y, -1), (x, y, 2), r)


def _shape(name, solid, transforms=None) -> ada.Shape:
    return ada.Shape(name, Geometry(create_guid(), solid, transforms=transforms))


def _circle(r, x=0.0) -> cu.Circle:
    return cu.Circle(Axis2Placement3D(Point(x, 0, 0)), r)


def _extruded(outer, *inner) -> so.ExtrudedAreaSolid:
    area = su.ArbitraryProfileDef(su.ProfileType.AREA, outer, list(inner))
    return so.ExtrudedAreaSolid(area, Axis2Placement3D(Point(0.5, 0.5, -1)), 3.0, Direction(0, 0, 1))


def _rounded(w, h, r) -> list[tuple]:
    return [(0, 0, r), (w, 0, r), (w, h, r), (0, h, r)]


def _slot(name="hole") -> ada.PrimExtrude:
    return ada.PrimExtrude(name, _rounded(0.2, 0.08, 0.03), 3, (0, 0, 1), (0.4, 0.4, -1), (1, 0, 0))


SLOT = 0.2 * 0.08 - (4 - math.pi) * 0.03**2


def _cut(host, *holes):
    for hole in holes:
        host.add_boolean(hole)
    return host


def _assembly(*objects) -> ada.Assembly:
    return ada.Assembly("a") / (ada.Part("p") / list(objects))


def _scaled_mesh() -> None:
    """What a mesh with a model scale leaves behind on the thread: adacpp samples circles coarser after it"""
    import adacpp

    from ada.cadit.ngeom.serialize import serialize_geometries

    cylinder = ada.PrimCyl("m", (0, 0, 0), (0, 0, 1), 0.1).solid_geom()
    adacpp.cad.tessellate_stream(serialize_geometries([("m", cylinder)]), model_scale=1000.0)


def _surfaces(product) -> set:
    """The round surfaces that bound the shape of a product, read from its BRep: (kind, radius), a cone without one"""
    settings = ifcopenshell.geom.settings()
    settings.set("iterator-output", ifcopenshell.ifcopenshell_wrapper.SERIALIZED)
    brep = ifcopenshell.geom.create_shape(settings, product, geometry_library="opencascade").geometry.brep_data
    surfaces = brep[brep.index("\nSurfaces ") : brep.index("\nTriangulations ")].splitlines()[2:]
    found = set()
    for kind, *numbers in (line.split() for line in surfaces if line.strip()):
        if len(numbers) < 12:
            continue
        if kind in ("2", "4"):
            found.add(({"2": "cylinder", "4": "sphere"}[kind], round(float(numbers[-1]), 6)))
        elif kind in ("3", "5"):
            found.add({"3": "cone", "5": "torus"}[kind])
    return found


def _volume(product) -> float:
    settings = ifcopenshell.geom.settings()
    settings.set("mesher-linear-deflection", 1e-4)
    settings.set("mesher-angular-deflection", 0.05)
    mesh = ifcopenshell.geom.create_shape(settings, product, geometry_library="opencascade").geometry
    return _enclosed(np.array(mesh.verts).reshape(-1, 3), np.array(mesh.faces).reshape(-1, 3))


def _enclosed(points, faces) -> float:
    a, b, c = (points[faces[:, i]] for i in range(3))
    return float(np.einsum("ij,ij->", a, np.cross(b, c)) / 6)


def _write(model, tmp_path, writer=None):
    path = tmp_path / "model.ifc"
    model.to_ifc(path, writer=writer)
    return path, ifcopenshell.open(str(path))


def _read_volumes(path, reader, backend) -> list[float]:
    """The volume of each object of a file. An object that is read has the GlobalId of the one that was written, and a
    body is cached by that: without a clear cache this would be the volume of the model. A sweep the native reader has as
    its stations makes no body: that is the volume of the mesh adacpp makes of it."""
    import adacpp

    from ada.cad import shape_cache

    shape_cache.occ_solid_cache.clear()
    objects = ada.from_ifc(path, reader=reader).get_all_physical_objects(pipe_to_segments=True)
    volumes = []
    for obj in objects:
        try:
            volumes.append(backend.volume(obj.solid_occ()))
        except NgeomDecodeError:
            mesh = adacpp.cad.tessellate_stream(bytes(obj.ngeom_blob()))
            points = np.asarray(mesh.positions, dtype=float).reshape(-1, 3)
            volumes.append(_enclosed(points, np.asarray(mesh.indices, dtype=int).reshape(-1, 3)))
    return volumes


C5 = ("cylinder", 0.05)
FORMS = {
    # the opening, what it takes out of the plate, the round surfaces of its wall
    "cylinder": (_cylinder, DISC * T, {C5}),
    "oblique cylinder": (
        lambda: ada.PrimCyl("hole", (0.3, 0.5, 0.05 - 0.2 * math.sqrt(3)), (0.7, 0.5, 0.05 + 0.2 * math.sqrt(3)), 0.05),
        DISC * T / math.cos(math.radians(30)),
        {C5},
    ),
    "cone": (
        lambda: ada.PrimCone("hole", (0.5, 0.5, -0.1), (0.5, 0.5, 0.3), 0.1),
        math.pi / 3 * T * (0.075**2 + 0.075 * 0.05 + 0.05**2),
        {"cone"},
    ),
    "circle with a hole": (
        lambda: _shape("hole", _extruded(_circle(0.05), _circle(0.04))),
        math.pi * (0.05**2 - 0.04**2) * T,
        {C5, ("cylinder", 0.04)},
    ),
    "circles about two centres": (
        lambda: _shape("hole", _extruded(_circle(0.05), _circle(0.02, x=0.01))),
        math.pi * (0.05**2 - 0.02**2) * T,
        {C5, ("cylinder", 0.02)},
    ),
    "slot": (_slot, SLOT * T, {("cylinder", 0.03)}),
    "turned rounded rectangle": (
        lambda: ada.PrimRevolve("hole", _rounded(0.1, 2, 0.03), 360, (0.5, 0.5, -1), (1, 0, 0), (0, -1, 0)),
        math.pi * 0.1**2 * T,
        {("cylinder", 0.1)},
    ),
    "box with a round hole": (
        lambda: _cut(ada.PrimBox("hole", (0.3, 0.3, -1), (0.7, 0.7, 1)), _cylinder(name="inner")),
        (0.16 - DISC) * T,
        {C5},
    ),
}


@pytest.mark.parametrize("after_a_scaled_mesh", [False, True])
@pytest.mark.parametrize("form", FORMS)
def test_an_opening_is_as_round_as_it_was(form, after_a_scaled_mesh, tmp_path, warnings_logged):
    hole, volume, surfaces = FORMS[form]
    if after_a_scaled_mesh:
        _scaled_mesh()
    _, f = _write(_assembly(_cut(_plate(), hole())), tmp_path)

    (host,) = f.by_type("IfcPlate")
    (opening,) = [rel.RelatedOpeningElement for rel in host.HasOpenings]
    assert opening.Name == "hole"
    assert _surfaces(host) == surfaces
    assert T - _volume(host) == pytest.approx(volume, rel=2e-3)
    assert not warnings_logged()


@pytest.mark.parametrize("turned", [False, True])
def test_a_round_hole_in_a_plate_is_read_back(turned, tmp_path, pinned_backend):
    at = dict(origin=(5, 6, 7), normal=(0, 0.6, 0.8), xdir=(1, 0, 0)) if turned else {}
    axis = np.array([0, 0.6, 0.8]) if turned else np.array([0, 0, 1.0])
    centre = np.array([5.5, 6.4, 6.7]) if turned else np.array([0.5, 0.5, 0])
    hole = ada.PrimCyl("hole", tuple(centre - axis), tuple(centre + axis), 0.05)
    path, f = _write(_assembly(_cut(_plate(**at), hole)), tmp_path)

    (host,) = f.by_type("IfcPlate")
    assert _surfaces(host) == {C5}
    assert _volume(host) == pytest.approx(T - DISC * T, rel=1e-4)
    (plate,) = ada.from_ifc(path).get_all_physical_objects()
    (boolean,) = plate.booleans
    assert isinstance(boolean.primitive, ada.PrimCyl)
    assert boolean.primitive.r == pytest.approx(0.05)
    assert _read_volumes(path, None, pinned_backend) == [pytest.approx(T - DISC * T, rel=1e-6)]


SMALL = math.pi * 0.01**2
HOSTS = {
    # the host, its volume without the hole, its round surfaces
    "box": (lambda: ada.PrimBox("host", (0, 0, 0), (1, 1, T)), T, set()),
    "cylinder": (
        lambda: ada.PrimCyl("host", (0.5, 0.5, 0), (0.5, 0.5, T), 0.3),
        math.pi * 0.09 * T,
        {("cylinder", 0.3)},
    ),
    "slot": (
        lambda: ada.PrimExtrude("host", _rounded(0.2, 0.2, 0.03), T, (0, 0, 1), (0.4, 0.4, 0), (1, 0, 0)),
        (0.04 - (4 - math.pi) * 0.03**2) * T,
        {("cylinder", 0.03)},
    ),
}


@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
@pytest.mark.parametrize("host", HOSTS)
def test_a_shape_with_a_round_hole(host, reader, tmp_path, pinned_backend, warnings_logged):
    make, volume, surfaces = HOSTS[host]
    path, f = _write(_assembly(_cut(make(), _cylinder(r=0.01))), tmp_path)
    assert not warnings_logged()
    (product,) = f.by_type("IfcBuildingElementProxy")
    assert _surfaces(product) == surfaces | {("cylinder", 0.01)}
    assert _volume(product) == pytest.approx(volume - SMALL * T, rel=1e-3)
    # the native reader cuts the body itself, with arcs as polygons
    assert _read_volumes(path, reader, pinned_backend) == [pytest.approx(volume - SMALL * T, rel=1e-4)]


def test_a_beam_with_a_round_hole(tmp_path, pinned_backend):
    beam = _cut(ada.Beam("host", (0, 0, 0), (1, 0, 0), "IPE300"), ada.PrimCyl("hole", (0.5, -1, 0), (0.5, 1, 0), 0.05))
    path, f = _write(_assembly(beam), tmp_path)
    (host,) = f.by_type("IfcBeam")
    s = beam.section
    whole = 2 * s.w_top * s.t_ftop + (s.h - 2 * s.t_ftop) * s.t_w
    assert _surfaces(host) == {C5}
    assert whole - _volume(host) == pytest.approx(DISC * s.t_w, rel=2e-3)
    assert _read_volumes(path, None, pinned_backend) == [pytest.approx(whole - DISC * s.t_w, rel=1e-6)]


@pytest.mark.parametrize("reader", ["ifcopenshell", "native"])
def test_a_cut_straight_pipe(reader, tmp_path, pinned_backend, warnings_logged):
    pipe = ada.Pipe("pipe", [(0, 0, 0), (0, 0, 1)], "PIPE100x10")
    _cut(pipe.segments[0], ada.PrimBox("hole", (-0.2, -0.2, 0.4), (0.2, 0, 0.6)))
    path, f = _write(_assembly(pipe), tmp_path)
    assert not warnings_logged()
    (segment,) = f.by_type("IfcPipeSegment")
    volume = math.pi * (0.1**2 - 0.09**2) * 0.9
    assert _surfaces(segment) == {("cylinder", 0.1), ("cylinder", 0.09)}
    assert _volume(segment) == pytest.approx(volume, rel=2e-3)
    assert _read_volumes(path, reader, pinned_backend) == [pytest.approx(volume, rel=1e-6)]


MOVED, MIRRORED = np.eye(4), np.diag([-1.0, 1, 1, 1])
MOVED[0, 3] = 5
COPIES = {"moved": [np.eye(4), MOVED], "mirrored": [np.eye(4), MIRRORED]}


@pytest.mark.parametrize("copies", COPIES)
def test_every_copy_of_a_shape_has_the_round_hole(copies, tmp_path):
    square = cu.PolyLine([Point(*p) for p in [(-0.5, -0.5), (0.5, -0.5), (0.5, 0.5), (-0.5, 0.5), (-0.5, -0.5)]])
    block = _shape("host", _extruded(square), COPIES[copies])
    _, f = _write(_assembly(_cut(block, _cylinder(x=0.3))), tmp_path)
    products = f.by_type("IfcBuildingElementProxy")
    assert len(products) == 2
    for product in products:
        assert _surfaces(product) == {C5}
        assert 3 - _volume(product) == pytest.approx(3 * DISC, rel=2e-3)


def test_an_instance_keeps_the_round_hole_of_its_source(tmp_path):
    """An opening cuts its host alone, and an instance has the body of the host: the cut has to be in that"""
    part = ada.Part("p") / _cut(ada.PrimBox("host", (0, 0, 0), (1, 1, T)), _cylinder())
    part.add_instance(part.shapes[0], ada.Placement((5, 0, 0)))
    _, f = _write(ada.Assembly("a") / part, tmp_path)
    products = f.by_type("IfcBuildingElementProxy")
    assert len(products) == 2
    for product in products:
        assert _surfaces(product) == {C5}
        assert T - _volume(product) == pytest.approx(DISC * T, rel=2e-3)


def test_what_stays_a_polygon_is_reported(tmp_path, warnings_logged):
    """A cut elbow: a solid with cuts is written from a blob, and that has no form for a turned circle"""
    pipe = ada.Pipe("pipe", [(0, 0, 0), (1, 0, 0), (1, 0, 1)], "PIPE100x10")
    elbow = pipe.segments[1]
    x, _, z = elbow.arc_seg.midpoint
    _cut(elbow, ada.PrimCyl("hole", (x, -1, z), (x, 1, z), 0.01))
    with conversion_report.collect() as report:
        _, f = _write(_assembly(pipe), tmp_path)
    (finding,) = report.findings
    assert (finding.stage, finding.keyword) == ("ifc writer", "PipeSegElbow")
    assert any(elbow.name in message and "polygons" in message for message in warnings_logged())
    (opening,) = f.by_type("IfcOpeningElement")  # which is exact all the same
    assert _surfaces(opening) == {("cylinder", 0.01)}


def test_a_model_with_nothing_round_has_the_records_it_had():
    from ada.cadit.ifc.write import native_ifc_writer as writer
    from ada.cadit.ngeom.serialize import serialize_geometries

    model = _assembly(
        _cut(_plate(), ada.PrimBox("hole", (0.4, 0.4, -1), (0.6, 0.6, 1))),
        _cut(ada.PrimBox("box", (2, 0, 0), (3, 1, 1)), ada.PrimBox("cut", (2.4, 0.4, -1), (2.6, 0.6, 2))),
    )
    records, skipped, _ = writer._shape_records(model)
    assert not skipped
    assert writer._void_relations(records) == []
    assert list(writer._with_round_openings(list(records))) == records
    hole = model.get_by_name("host").booleans[0].primitive
    assert records[0][5]["openings"][0]["blob"] == serialize_geometries([("hole", hole.solid_geom())])


def test_the_openings_of_a_member_are_described_once(monkeypatch):
    """Each description encodes the solids of all its openings: twice made up a quarter of the time of a write"""
    from ada.cadit.ifc.plan.model import ExportOpening
    from ada.cadit.ifc.write import native_ifc_writer as writer

    calls, geometry = [], ExportOpening.geometry
    monkeypatch.setattr(ExportOpening, "geometry", lambda self: calls.append(self.name) or geometry(self))
    writer._shape_records(_assembly(_cut(_plate(), _cylinder())))
    assert calls == ["hole"]


@pytest.mark.parametrize("units", ["m", "mm"])
def test_the_file_is_valid(units, tmp_path):
    from ifcopenshell.validate import json_logger, validate

    # Oblique to all axes, where the rounding of a direction shows
    c, d, e = np.array([1.1, -2.3, 0.7]), np.array([2, 3, 6]) / 7, np.array([6, 2, -3]) / 7

    def through(name, r, axis=d):
        return ada.PrimCyl(name, tuple(c - axis), tuple(c + axis), r)

    plate = ada.Plate("plate", [(-1, -1), (1, -1), (1, 1), (-1, 1)], T, origin=tuple(c), normal=tuple(d), xdir=tuple(e))
    _cut(plate, through("h1", 0.1), ada.PrimCone("h2", tuple(c + e * 0.5 - d), tuple(c + e * 0.5 + d), 0.1))
    pipe = ada.Pipe("pipe", [tuple(c - d), tuple(c)], "PIPE100x10")
    _cut(pipe.segments[0], ada.PrimCyl("h3", tuple(c - d / 2 - e), tuple(c - d / 2 + e), 0.02))
    model = _assembly(plate, pipe, _cut(through("cyl", 0.3), through("h4", 0.05, e)))
    if units != "m":
        model.units = units
    _, f = _write(model, tmp_path)
    log = json_logger()
    validate(f, log, express_rules=True)
    assert log.statements == []


def _disk(*points, r=0.05) -> so.SweptDiskSolid:
    return so.SweptDiskSolid(
        cu.IndexedPolyCurve([cu.Edge(Point(*a), Point(*b)) for a, b in zip(points, points[1:])]), r
    )


def _bent_sweep() -> ada.PrimSweep:
    """Down from above the host, round a bend inside it, and out of its side"""
    square = [(-0.02, -0.02), (0.02, -0.02), (0.02, 0.02), (-0.02, 0.02)]
    return ada.PrimSweep("hole", [(0.5, 0.5, 0.3), (0.5, 0.5, 0.05), (0.5, 1.2, 0.05)], square, radiis={1: 0.04})


def _turned(angle, corners=None) -> ada.PrimRevolve:
    corners = corners or _rounded(0.1, 0.3, 0.03)
    return ada.PrimRevolve("hole", corners, angle, (0.5, 0.5, -0.1), (1, 0, 0), (0, -1, 0))


#: Openings of a shape, and whether adapy's readers make a boolean of each again. They have to come back all the same.
READ_BACK = {
    "turned rounded rectangle": (lambda: [_turned(360)], False),
    "half turned rounded rectangle": (lambda: [_turned(180)], False),
    "circles about two centres": (lambda: [_shape("hole", _extruded(_circle(0.05), _circle(0.02, x=0.01)))], False),
    "straight swept disk": (lambda: [_shape("hole", _disk((0.5, 0.5, -0.1), (0.5, 0.5, 0.2)))], False),
    "bent sweep": (lambda: [_bent_sweep()], False),
    "turned rectangle": (lambda: [_turned(360, [(0.03, 0), (0.05, 0), (0.05, 0.3), (0.03, 0.3)])], False),
    "circle with a hole": (lambda: [_shape("hole", _extruded(_circle(0.05), _circle(0.04)))], False),
    "cone": (lambda: [ada.PrimCone("hole", (0.5, 0.5, -0.1), (0.5, 0.5, 0.3), 0.1)], False),
    "sphere": (lambda: [ada.PrimSphere("hole", (0.5, 0.5, 0.05), 0.04)], False),
    "cylinder": (lambda: [_cylinder()], True),
    "slot": (lambda: [_slot()], True),
    "box": (lambda: [ada.PrimBox("hole", (0.45, 0.45, -1), (0.55, 0.55, 1))], True),
    "a slot and a half turned rounded rectangle": (
        lambda: [
            ada.PrimExtrude("slot", _rounded(0.1, 0.08, 0.03), 3, (0, 0, 1), (0.25, 0.45, -1), (1, 0, 0)),
            _turned(180),
        ],
        False,
    ),
}
ROUND_HOSTS = {
    "box": lambda: ada.PrimBox("host", (0, 0, 0), (1, 1, T)),
    "cylinder": lambda: ada.PrimCyl("host", (0.5, 0.5, 0), (0.5, 0.5, T), 0.4),
    "rounded": lambda: ada.PrimExtrude("host", _rounded(0.8, 0.8, 0.1), T, (0, 0, 1), (0.1, 0.1, 0), (1, 0, 0)),
}


@pytest.mark.parametrize("host", ROUND_HOSTS)
@pytest.mark.parametrize("holes", READ_BACK)
def test_no_hole_of_a_shape_is_lost_on_reading(holes, host, tmp_path, pinned_backend):
    """Where the readers do not make a boolean of an opening again, its hole is in the body of the host"""
    make, read = READ_BACK[holes]
    whole = pinned_backend.volume(ROUND_HOSTS[host]().solid_occ())
    shape = _cut(ROUND_HOSTS[host](), *make())
    taken = whole - pinned_backend.volume(shape.solid_occ())
    assert taken > 1e-4
    path, _ = _write(_assembly(shape), tmp_path)
    # Where the cut is in the body its arcs are polygons: a circle of it may have ten corners, and 6.5 % less area.
    # Where it is not, the native reader cuts the host itself, and makes a polygon of a round one.
    allowed = 0.07 * taken + (0.02 if read and host == "cylinder" else 1e-4) * whole
    # A mesh of a round host is further off than a hole is large: no native reading of a sweep in one of those
    swept = holes in ("straight swept disk", "bent sweep")
    for reader in ("ifcopenshell",) if swept and host != "box" else ("ifcopenshell", "native"):
        (volume,) = _read_volumes(path, reader, pinned_backend)
        assert whole - volume == pytest.approx(taken, abs=allowed), reader


@pytest.mark.parametrize("holes", READ_BACK)
def test_which_openings_are_read_as_a_boolean(holes, tmp_path):
    """The rule the writer goes by is what the reader does, seen on a plate: there a hole is in its opening alone"""
    from ada.cadit.ifc.write.exact_bodies import reads_as_boolean

    make, read = READ_BACK[holes]
    path, _ = _write(_assembly(_cut(_plate(), *make())), tmp_path)
    (plate,) = ada.from_ifc(path).get_all_physical_objects()
    assert (len(plate.booleans) == len(make())) is read
    assert all(reads_as_boolean(hole.solid_geom()) for hole in make()) is read


def test_a_polygon_kept_for_the_readers_is_reported(tmp_path, warnings_logged):
    shape = _cut(ada.PrimBox("host", (0, 0, 0), (1, 1, T)), _turned(360))
    with conversion_report.collect() as report:
        _, f = _write(_assembly(shape), tmp_path)
    (finding,) = report.findings
    assert (finding.stage, finding.keyword) == ("ifc writer", "PrimBox")
    assert any("host" in message for message in warnings_logged())
    (opening,) = f.by_type("IfcOpeningElement")
    assert ("cylinder", 0.1) in _surfaces(opening) and "torus" in _surfaces(opening)
