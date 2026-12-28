"""Members in a mirrored part are written where they are, by every IFC writer, as the same kind of solid.

An ``IfcAxis2Placement3D`` is right-handed. The placement of a mirrored part is therefore stated with its y reversed
and its members as their mirror images. The files are measured as another tool reads them: the bodies ifcopenshell
makes in world coordinates.
"""

from __future__ import annotations

import logging

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.element
import ifcopenshell.util.placement
import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.api.curves import CurveOpen3d, CurvePoly2d, SplineEdge
from ada.api.systems.ports import Port
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

pytestmark = pytest.mark.adacpp

WRITERS = {
    "ifcopenshell": {"writer": "ifcopenshell"},
    "native": {"writer": "native"},
    "streaming": {"streaming": True},
}
L_OUTLINE = [(0, 0), (0.3, 0), (0.3, 0.1), (0.1, 0.1), (0.1, 0.4), (0, 0.4)]


def _mirrored() -> ada.Placement:
    """Puts (x, y, z) at (10 - x, y, z)"""
    return ada.Placement((10, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1))


def _write(part, path, writer="ifcopenshell"):
    (ada.Assembly("a") / part).to_ifc(path, **WRITERS[writer])
    return ifcopenshell.open(str(path))


def _part(member, placement=None) -> ada.Part:
    part = ada.Part("p", placement=placement or ada.Placement())
    return part.add_wall(member) and part if isinstance(member, ada.Wall) else part / member


def _mesh(product):
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    settings.set("mesher-linear-deflection", 0.001)
    geometry = ifcopenshell.geom.create_shape(settings, product).geometry
    return np.array(geometry.verts).reshape(-1, 3), np.array(geometry.faces).reshape(-1, 3)


def _bodies(f) -> list:
    return [
        _mesh(p)
        for p in f.by_type("IfcProduct")
        if p.Representation is not None and not p.is_a("IfcOpeningElement") and not p.is_a("IfcSpatialElement")
    ]


def _box(f) -> np.ndarray:
    points = np.concatenate([points for points, _ in _bodies(f)])
    return np.array([points.min(axis=0), points.max(axis=0)])


def _solid(f) -> tuple[float, np.ndarray]:
    """The signed volume and the centre of mass of the one body"""
    ((points, faces),) = _bodies(f)
    a, b, c = (points[faces[:, i]] for i in range(3))
    volumes = np.einsum("ij,ij->i", a, np.cross(b, c)) / 6
    return volumes.sum(), (volumes[:, None] * (a + b + c) / 4).sum(axis=0) / volumes.sum()


# -- by hand ---------------------------------------------------------------------------------------------------------- #
@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_an_l_shaped_extrusion(tmp_path, writer):
    f = _write(
        _part(ada.PrimExtrude("s", L_OUTLINE, 0.5, (0, 0, 1), (0, 0, 0), (1, 0, 0)), _mirrored()),
        tmp_path / "f.ifc",
        writer,
    )

    # Two legs of 0.03 m2 with their centres at (0.15, 0.05) and (0.05, 0.25), 0.5 m high
    volume, centre = _solid(f)
    assert abs(volume) == pytest.approx(0.03, abs=1e-6)
    assert centre == pytest.approx((10 - 0.1, 0.15, 0.25), abs=1e-5)
    assert _box(f) == pytest.approx(np.array([(9.7, 0, 0), (10, 0.4, 0.5)]), abs=1e-6)
    assert len(f.by_type("IfcExtrudedAreaSolid")) == 1


@pytest.mark.parametrize("writer", WRITERS)
def test_a_triangular_plate(tmp_path, writer):
    plate = ada.Plate("s", [(0, 0), (0.9, 0), (0, 0.6)], 0.1)
    low, high = _box(_write(_part(plate), tmp_path / "plain.ifc", writer))[:, 2]
    plate = ada.Plate("s", [(0, 0), (0.9, 0), (0, 0.6)], 0.1)
    f = _write(_part(plate, _mirrored()), tmp_path / "f.ifc", writer)

    volume, centre = _solid(f)
    assert abs(volume) == pytest.approx(0.9 * 0.6 / 2 * 0.1, abs=1e-6)
    assert centre == pytest.approx((10 - 0.3, 0.2, (low + high) / 2), abs=1e-5)
    # The thickness stays on its side of the plane
    assert _box(f) == pytest.approx(np.array([(9.1, 0, low), (10, 0.6, high)]), abs=1e-6)
    assert high - low == pytest.approx(0.1)
    assert len(f.by_type("IfcExtrudedAreaSolid")) == 1


@pytest.mark.parametrize("writer", WRITERS)
def test_a_hole_is_cut_where_it_is(tmp_path, writer):
    plate = ada.Plate("s", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.1)
    plate.add_boolean(ada.PrimBox("h", (0.1, 0.2, -1), (0.3, 0.6, 1)))
    f = _write(_part(plate, _mirrored()), tmp_path / "f.ifc", writer)

    volume, centre = _solid(f)
    assert abs(volume) == pytest.approx(0.1 - 0.008, abs=1e-6)
    x, y = (0.1 * 0.5 - 0.008 * 0.2) / 0.092, (0.1 * 0.5 - 0.008 * 0.4) / 0.092
    assert centre[:2] == pytest.approx((10 - x, y), abs=1e-5)
    assert len(f.by_type("IfcOpeningElement")) == 1


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_a_half_space_cuts_the_same_end(tmp_path, writer):
    beam = ada.Beam("s", (0, 0, 0), (0, 2, 0), "FB200x20")
    beam.add_boolean(ada.BoolHalfSpace((0, 1.5, 0), (0, 1, 0)))
    f = _write(_part(beam, _mirrored()), tmp_path / "f.ifc", writer)

    assert _box(f)[:, 1] == pytest.approx((0, 1.5), abs=1e-6)
    assert len(f.by_type("IfcHalfSpaceSolid")) == 1


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_a_half_space_with_a_placement_of_its_own(tmp_path, writer):
    """Mirrored about x = 0.4, a cut at 0.3 that keeps what is below it keeps what is above 0.5"""
    own = ada.Placement((0.8, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1))
    beam = ada.Beam("s", (0, 0, 0), (1, 0, 0), "FB200x20")
    beam.add_boolean(ada.BoolHalfSpace((0.3, 0, 0), (1, 0, 0), placement=own))
    f = _write(_part(beam, _mirrored()), tmp_path / "f.ifc", writer)

    assert _box(f)[:, 0] == pytest.approx((9, 9.5), abs=1e-6)


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_the_chain_of_placements(tmp_path, writer):
    """A quarter turn about z in a mirrored part, and a mirrored part in a mirrored one"""

    def box():
        return ada.PrimBox("s", (0, 0, 0), (1, 2, 3))

    turned = ada.Part("q", placement=ada.Placement((1, 2, 0), xdir=(0, 1, 0), ydir=(-1, 0, 0), zdir=(0, 0, 1))) / box()
    f = _write(ada.Part("p", placement=_mirrored()) / turned, tmp_path / "turned.ifc", writer)
    # The box is at x -1..1, y 2..3 in the mirrored part
    assert _box(f) == pytest.approx(np.array([(9, 2, 0), (11, 3, 3)]), abs=1e-6)

    again = ada.Part("q", placement=ada.Placement((1, 2, 0), xdir=(1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, -1))) / box()
    f = _write(ada.Part("p", placement=_mirrored()) / again, tmp_path / "twice.ifc", writer)
    assert _box(f) == pytest.approx(np.array([(8, 2, -3), (9, 4, 0)]), abs=1e-6)


# -- every other member: the reflection of what the same writer writes in a plain part -------------------------------- #
def _spline_plate():
    form, spec = cu.BSplineCurveFormEnum.UNSPECIFIED, cu.KnotType.UNSPECIFIED
    ends = (1, 0, 0), (1, 1, 0)
    bulge = cu.BSplineCurveWithKnots(2, [ends[0], (1.3, 0.5, 0), ends[1]], form, False, False, [3, 3], [0.0, 1.0], spec)
    edge = SplineEdge(a=ends[0], b=ends[1], curve=bulge)
    return ada.Plate.from_segments(
        "s", CurvePoly2d.build_edge_segments([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)], [edge]), 0.05
    )


def _block():
    position = Axis2Placement3D(Point(0.1, 0.2, 0.3), Direction(0, 0.6, 0.8), Direction(1, 0, 0))
    return ada.Shape("s", Geometry("g", so.Box(position, 1.0, 0.5, 0.3)))


def _facets():
    points = [Point(*p) for p in [(0, 0, 0), (1, 0, 0), (0, 0.5, 0), (0, 0, 0.3)]]
    triangles = [1, 3, 2, 1, 2, 4, 2, 3, 4, 3, 1, 4]
    return ada.Shape("s", Geometry("g", su.TriangulatedFaceSet(points, [], triangles)))


MEMBERS = {
    "angle": lambda: ada.Beam("s", (0, 0, 0), (1, 0.4, 0.2), "HP140x8"),
    "tee": lambda: ada.Beam("s", (0, 0, 0), (1, 0.4, 0), "TG650x300x25x40"),
    "tapered": lambda: ada.BeamTapered("s", (0, 0, 0), (2, 0.3, 0), "IPE600", "IPE300"),
    "revolved": lambda: ada.BeamRevolve(
        "s", ada.CurveRevolve((0, 0, 0), (1, 1, 0), radius=1.0, rot_axis=(0, 0, 1)), "HP140x8"
    ),
    "swept": lambda: ada.BeamSweep("s", curve=CurveOpen3d([(0, 0, 0), (1, 0, 0, 0.4), (2, 0.8, 0)]), sec="IPE200"),
    "spline_plate": _spline_plate,
    "pipe": lambda: ada.Pipe(
        "s", [(0, 0, 0), (1, 0, 0), (1, 1, 0), (1, 1, 1)], ada.Section("t", "PIPE", r=0.1, wt=0.01)
    ),
    "wall": lambda: ada.Wall("s", [(0, 0, 0), (0, 3, 0), (5, 3, 0)], 3, 0.15, offset="LEFT"),
    "sphere": lambda: ada.PrimSphere("s", (0.1, 0.5, 0.7), 0.3),
    "revolution": lambda: ada.PrimRevolve(
        "s", [(0.2, 0), (0.6, 0), (0.4, 0.5)], 200, origin=(0.1, 0.2, 0.3), xdir=(1, 0, 0), normal=(0, 0, 1)
    ),
    "sweep": lambda: ada.PrimSweep(
        "s", [(0, 0, 0), (1, 0, 0, 0.4), (1, 1, 0)], [(0, 0), (0.2, 0), (0.2, 0.1), (0, 0.3)]
    ),
    "tessellated": _block,
    "facets": _facets,
}


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
@pytest.mark.parametrize("name", MEMBERS)
def test_a_member_is_the_reflection_of_the_plain_one(tmp_path, name, writer):
    if (name, writer) == ("swept", "ifcopenshell"):
        pytest.skip("a path in one plane is written another way in a plain part")
    (x0, y0, z0), (x1, y1, z1) = _box(_write(_part(MEMBERS[name]()), tmp_path / "plain.ifc", writer))

    f = _write(_part(MEMBERS[name](), _mirrored()), tmp_path / "f.ifc", writer)

    assert _box(f) == pytest.approx(np.array([(10 - x1, y0, z0), (10 - x0, y1, z1)]), abs=3e-3)
    if name in ("tessellated", "facets"):
        assert _solid(f)[0] > 0, "the triangles face inwards"


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_a_beam_reads_back_with_its_section_and_its_ends(tmp_path, writer):
    beam = ada.Beam("s", (0, 0, 0), (2, 1, 0), "HP140x8")
    _write(_part(beam, _mirrored()), tmp_path / "f.ifc", writer)

    (read,) = ada.from_ifc(tmp_path / "f.ifc").get_all_physical_objects()

    assert isinstance(read, ada.Beam)
    assert read.section.type == beam.section.type
    world = read.placement.get_absolute_placement(include_rotations=True).get_matrix4x4()
    ends = sorted(tuple(np.round((world @ np.append(n.p, 1.0))[:3], 5) + 0.0) for n in (read.n1, read.n2))
    assert ends == [(8, 1, 0), (10, 0, 0)]


def test_all_writers_keep_what_describes_the_members(tmp_path):
    def model(placement):
        part = ada.Part("p", placement=placement)
        beam = part.add_beam(ada.Beam("beam", (0, 0, 0), (1, 0, 0), "HP140x8", color="red", metadata={"set": {"k": 1}}))
        plate = part.add_plate(ada.Plate("plate", [(0, 0), (1, 0), (0, 1)], 0.1, color="blue"))
        plate.add_boolean(ada.PrimBox("hole", (0.1, 0.1, -1), (0.2, 0.2, 1)))
        part.add_part(ada.Part("child")).add_shape(ada.PrimBox("box", (0, 0, 0), (1, 1, 1)))
        part.add_group("group", [beam, plate])
        return part

    def described(f):
        styled = [i.Item.is_a() for i in f.by_type("IfcStyledItem")]
        colours = sorted((round(c.Red, 3), round(c.Green, 3), round(c.Blue, 3)) for c in f.by_type("IfcColourRgb"))
        products = {
            p.Name: (p.is_a(), {k: v.get("k") for k, v in ifcopenshell.util.element.get_psets(p).items() if k == "set"})
            for p in f.by_type("IfcProduct")
            if not p.is_a("IfcOpeningElement")
        }
        groups = [
            (g.Name, sorted(o.Name for r in g.IsGroupedBy for o in r.RelatedObjects)) for g in f.by_type("IfcGroup")
        ]
        tree = {
            c.Name: ifcopenshell.util.element.get_parent(c).Name
            for c in f.by_type("IfcProduct")
            if ifcopenshell.util.element.get_parent(c) is not None and not c.is_a("IfcOpeningElement")
        }
        return products, groups, tree, sorted(styled), colours, len(f.by_type("IfcOpeningElement"))

    for writer in ("ifcopenshell", "native"):
        plain = described(_write(model(ada.Placement()), tmp_path / f"plain_{writer}.ifc", writer))
        mirrored = described(_write(model(_mirrored()), tmp_path / f"mirrored_{writer}.ifc", writer))
        assert mirrored == plain
        assert plain[1] == [("group", ["beam", "plate"])]


@pytest.mark.parametrize("hole", [False, True])
def test_a_member_that_cannot_be_mirrored_is_left_out_by_name(tmp_path, monkeypatch, hole):
    """The member itself, or what cuts it. A group keeps its other members."""
    warnings = []
    handler = logging.Handler()
    handler.emit = lambda record: warnings.append(record.getMessage())
    logger = logging.getLogger("ada")
    logger.addHandler(handler)
    known = {so.Box} if hole else {so.Cone}
    monkeypatch.setattr("ada.geom.mirror._KINDS", {"_solid": known, "_surface": set(), "_curve": set()})
    try:
        lost, kept = (ada.PrimBox(name, (0, 0, 0), (1, 1, 1)) for name in ("lost", "kept"))
        if hole:
            lost.add_boolean(ada.PrimCone("h", (0.5, 0.5, 0), (0.5, 0.5, 1), 0.2))
        both = ada.Part("both") / [ada.Part("p", placement=_mirrored()) / lost, ada.Part("q") / kept]
        both.add_group("group", [lost, kept])
        f = _write(both, tmp_path / "f.ifc")
    finally:
        logger.removeHandler(handler)

    assert [p.Name for p in f.by_type("IfcBuildingElementProxy")] == ["kept"]
    assert [o.Name for o in f.by_type("IfcGroup")[0].IsGroupedBy[0].RelatedObjects] == ["kept"]
    assert any('"lost"' in w and ("a Cone" if hole else "a Box") in w for w in warnings)


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_a_port_of_mirrored_equipment(tmp_path, writer):
    equipment = ada.Equipment("e", mass=1.0, cog=(0, 0, 0), origin=(0, 0, 0), lx=1, ly=1, lz=1)
    equipment.add_port(Port("n", (0.5, 0.2, 0.1), (0, 0, 1)))
    f = _write(ada.Part("p", placement=_mirrored()) / equipment, tmp_path / "f.ifc", writer)

    (port,) = f.by_type("IfcDistributionPort")
    assert ifcopenshell.util.placement.get_local_placement(port.ObjectPlacement)[:3, 3] == pytest.approx(
        (9.5, 0.2, 0.1)
    )


@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_an_instance_of_a_member_in_a_mirrored_part(tmp_path, writer):
    part = ada.Part("p", placement=_mirrored())
    box = part.add_shape(ada.PrimBox("s", (0, 0, 0), (1, 2, 3)))
    part.add_instance(box, ada.Placement((20, 0, 0)))
    f = _write(part, tmp_path / "f.ifc", writer)

    (instances,) = (p for p in f.by_type("IfcBuildingElementProxy") if p.Name == "s_instances")
    points, _ = _mesh(instances)
    assert points.min(axis=0) == pytest.approx((20, 0, 0), abs=1e-6)
    assert points.max(axis=0) == pytest.approx((21, 2, 3), abs=1e-6)
