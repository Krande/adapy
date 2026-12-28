"""What has a placement or a transform of its own is written where that puts it, by every IFC writer."""

from __future__ import annotations

import ifcopenshell
import ifcopenshell.geom
import ifcopenshell.util.placement
import numpy as np
import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.api.beams import BeamCurved
from ada.api.curves import CurveOpen3d
from ada.api.systems.ports import Port
from ada.fem import Elem, FemSection, FemSet
from ada.geom import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

pytestmark = pytest.mark.adacpp

both_writers = pytest.mark.parametrize("writer", ["ifcopenshell", "native"])


def _box(path, name=None) -> np.ndarray:
    """The box round the bodies of the file (or of the product called ``name``), in world coordinates"""
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    f = ifcopenshell.open(str(path))
    points = [
        np.array(ifcopenshell.geom.create_shape(settings, p).geometry.verts).reshape(-1, 3)
        for p in f.by_type("IfcProduct")
        if p.Representation is not None and not p.is_a("IfcOpeningElement") and name in (None, p.Name)
    ]
    points = np.concatenate(points)
    return np.array([points.min(axis=0), points.max(axis=0)])


def _block(transforms=None, name="s") -> ada.Shape:
    """1 x 2 x 3, extruded, with its corner in the origin"""
    corners = [Point(0, 0), Point(1, 0), Point(1, 2), Point(0, 2)]
    outline = cu.IndexedPolyCurve([cu.Edge(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
    profile = su.ArbitraryProfileDef(su.ProfileType.AREA, outline, [])
    solid = so.ExtrudedAreaSolid(profile, Axis2Placement3D(Point(0, 0, 0)), 3.0, Direction(0, 0, 1))
    return ada.Shape(name, Geometry("g", solid, transforms=transforms))


def _quarter_turn(at) -> ada.Placement:
    """Puts (x, y, z) at (-y, x, z) + at"""
    return ada.Placement(at, xdir=(0, 1, 0), ydir=(-1, 0, 0), zdir=(0, 0, 1))


@both_writers
def test_instances_have_a_body(tmp_path, writer):
    part = ada.Part("p")
    box = part.add_shape(ada.PrimBox("s", (0, 0, 0), (1, 2, 3)))
    part.add_instance(box, _quarter_turn((20, 0, 0)))
    (ada.Assembly("a") / part).to_ifc(tmp_path / "f.ifc", writer=writer)

    assert _box(tmp_path / "f.ifc", "s_instances") == pytest.approx(np.array([(18, 0, 0), (20, 1, 3)]), abs=1e-6)


@both_writers
def test_the_transform_of_a_geometry_in_a_placed_part(tmp_path, writer):
    moved = np.eye(4)
    moved[:3, 3] = (5, 0, 0)
    part = ada.Part("p", placement=_quarter_turn((0, 0, 1))) / _block([moved])
    (ada.Assembly("a") / part).to_ifc(tmp_path / "f.ifc", writer=writer)

    # x 5..6, y 0..2 in the part
    assert _box(tmp_path / "f.ifc") == pytest.approx(np.array([(-2, 5, 1), (0, 6, 4)]), abs=1e-5)


@both_writers
def test_a_mirroring_transform_of_a_geometry(tmp_path, writer):
    part = ada.Part("p") / _block([np.diag([-1.0, 1.0, 1.0, 1.0])])
    (ada.Assembly("a") / part).to_ifc(tmp_path / "f.ifc", writer=writer)

    assert _box(tmp_path / "f.ifc") == pytest.approx(np.array([(-1, 0, 0), (0, 2, 3)]), abs=1e-6)


@both_writers
def test_a_shape_read_from_a_file_in_millimetres_keeps_its_size(tmp_path, writer):
    a = ada.Assembly("a") / (ada.Part("p", placement=ada.Placement((10, 0, 0))) / _block())
    a.units = "mm"
    a.to_ifc(tmp_path / "mm.ifc", writer="native")
    assert _box(tmp_path / "mm.ifc") == pytest.approx(np.array([(10, 0, 0), (11, 2, 3)]), abs=1e-5)

    ada.from_ifc(tmp_path / "mm.ifc", reader="native").to_ifc(tmp_path / "again.ifc", writer=writer)

    assert _box(tmp_path / "again.ifc") == pytest.approx(np.array([(10, 0, 0), (11, 2, 3)]), abs=1e-5)


@both_writers
def test_the_placement_of_the_assembly(tmp_path, writer):
    a = ada.Assembly("a")
    a.placement = _quarter_turn((10, 0, 0))
    a.placement.parent = a
    (a / (ada.Part("p") / ada.PrimBox("s", (0, 0, 0), (1, 2, 3)))).to_ifc(tmp_path / "f.ifc", writer=writer)

    assert _box(tmp_path / "f.ifc") == pytest.approx(np.array([(8, 0, 0), (10, 1, 3)]), abs=1e-6)


@both_writers
def test_a_hole_with_a_placement_of_its_own(tmp_path, writer):
    box = ada.PrimBox("s", (0, 0, 0), (1, 1, 1))
    # Takes away x 0.6..1: what it cuts lies at x 0..1 in its own system
    box.add_boolean(ada.PrimBox("h", (0, -1, -1), (1, 2, 2), placement=ada.Placement((0.6, 0, 0))))
    (ada.Assembly("a") / (ada.Part("p") / box)).to_ifc(tmp_path / "f.ifc", writer=writer)

    assert _box(tmp_path / "f.ifc") == pytest.approx(np.array([(0, 0, 0), (0.6, 1, 1)]), abs=1e-6)


@both_writers
@pytest.mark.parametrize("kind", ["swept_beam", "wall", "weld"])
def test_a_member_in_a_moved_part(tmp_path, kind, writer):
    def model(placement):
        part = ada.Part("p", placement=placement)
        if kind == "swept_beam":
            path = CurveOpen3d([(0, 0, 0), (1, 0, 0, 0.4), (2, 0.8, 0)])
            part.add_beam(ada.BeamSweep("s", curve=path, sec="IPE200"))
        elif kind == "wall":
            part.add_wall(ada.Wall("s", [(0, 0, 0), (5, 0, 0)], 3, 0.15))
        else:
            profile = [(0, 0), (-0.1, 0), (0, 0.05)]
            part.add_weld(ada.Weld("s", (0, 0, 0), (1, 0, 0), "FILLET", profile=profile, xdir=(0, 0, 1)))
        return ada.Assembly("a") / part

    model(ada.Placement()).to_ifc(tmp_path / "plain.ifc", writer=writer)
    model(_quarter_turn((10, 0, 1))).to_ifc(tmp_path / "f.ifc", writer=writer)

    (x0, y0, z0), (x1, y1, z1) = _box(tmp_path / "plain.ifc")
    expected = [(10 - y1, x0, z0 + 1), (10 - y0, x1, z1 + 1)]
    assert _box(tmp_path / "f.ifc") == pytest.approx(np.array(expected), abs=2e-3)


@both_writers
def test_a_wall_with_its_z_reversed(tmp_path, writer):
    down = ada.Placement((0, 0, 4), xdir=(1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, -1))
    part = ada.Part("p")
    part.add_wall(ada.Wall("s", [(0, 0, 0), (5, 0, 0)], 3, 0.2, placement=down))
    (ada.Assembly("a") / part).to_ifc(tmp_path / "f.ifc", writer=writer)

    assert _box(tmp_path / "f.ifc") == pytest.approx(np.array([(0, -0.1, 1), (5, 0.1, 4)]), abs=1e-6)


@both_writers
def test_a_port_of_equipment_in_a_moved_part(tmp_path, writer):
    equipment = ada.Equipment("e", mass=1.0, cog=(0, 0, 0), origin=(0, 0, 0), lx=1, ly=1, lz=1)
    equipment.add_port(Port("n", (0.5, 0.2, 0.1), (0, 0, 1)))
    (ada.Assembly("a") / (ada.Part("p", placement=_quarter_turn((10, 0, 0))) / equipment)).to_ifc(
        tmp_path / "f.ifc", writer=writer
    )

    (port,) = ifcopenshell.open(str(tmp_path / "f.ifc")).by_type("IfcDistributionPort")
    at = ifcopenshell.util.placement.get_local_placement(port.ObjectPlacement)[:3, 3]
    assert at == pytest.approx((9.8, 0.5, 0.1))


# -- members that were placed as their part, whatever their own placement ---------------------------------------------- #
OWN = {
    "moved": lambda: ada.Placement((10, 0, 0)),
    "turned": lambda: ada.Placement((10, 0, 0), xdir=(0, 1, 0), ydir=(-1, 0, 0), zdir=(0, 0, 1)),
    "mirrored": lambda: ada.Placement((10, 0, 0), xdir=(-1, 0, 0), ydir=(0, 1, 0), zdir=(0, 0, 1)),
}


@pytest.mark.parametrize("where", OWN)
@pytest.mark.parametrize("writer", ["ifcopenshell", "native"])
def test_a_curved_beam_with_a_placement_of_its_own(tmp_path, writer, where):
    """An arc from x 0 to 2 that rises 0.4 in y, with a section 0.1 wide and 0.2 high"""
    arc = cu.IndexedPolyCurve([cu.ArcLine(Point(0, 0, 0), Point(1, 0.4, 0), Point(2, 0, 0))])
    beam = BeamCurved("s", (0, 0, 0), (2, 0, 0), arc, "IPE200", up=(0, 0, 1), placement=OWN[where]())
    (ada.Assembly("a") / (ada.Part("p") / beam)).to_ifc(tmp_path / "f.ifc", writer=writer)
    f = ifcopenshell.open(str(tmp_path / "f.ifc"))

    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    shape = ifcopenshell.geom.create_shape(settings, f.by_type("IfcBeam")[0])
    points = np.array(shape.geometry.verts).reshape(-1, 3)
    middle = (points.min(axis=0) + points.max(axis=0)) / 2
    expected = {"moved": (11, 0.2, 0), "turned": (9.8, 1, 0), "mirrored": (9, 0.2, 0)}[where]
    assert middle == pytest.approx(expected, abs=0.03)

    if writer == "native":
        return  # states no axis for a curved beam
    axis = f.by_type("IfcBeam")[0].Representation.Representations[0]
    assert axis.RepresentationIdentifier == "Axis"
    matrix = ifcopenshell.util.placement.get_local_placement(f.by_type("IfcBeam")[0].ObjectPlacement)
    end = matrix @ np.append(axis.Items[0].Points[-1].Coordinates, 1.0)
    assert end[:3] == pytest.approx({"moved": (12, 0, 0), "turned": (10, 2, 0), "mirrored": (8, 0, 0)}[where])


def _tube_mesh(placement) -> ada.Part:
    """A tube of radius 0.5 about z, 2 high, as a mesh of 8 x 16 shell elements"""
    part = ada.Part("p", placement=placement)
    fem, around, rows, nodes = part.fem, 16, 8, {}
    for r in range(rows + 1):
        for i in range(around):
            angle = 2 * np.pi * i / around
            node = ada.Node((0.5 * np.cos(angle), 0.5 * np.sin(angle), 0.25 * r), r * around + i + 1)
            nodes[r, i] = fem.nodes.add(node)
    elements = []
    for r in range(rows):
        for i in range(around):
            j = (i + 1) % around
            corners = [nodes[r, i], nodes[r, j], nodes[r + 1, j], nodes[r + 1, i]]
            elements.append(fem.add_elem(Elem(r * around + i + 1, corners, "QUAD")))
    fem_set = fem.add_set(FemSet("all", elements, FemSet.TYPES.ELSET))
    fem.add_section(FemSection("s", "shell", fem_set, ada.Material("S355"), thickness=0.02, local_z=(0, 0, 1)))
    return part


@pytest.mark.parametrize("where", OWN)
@pytest.mark.parametrize("strategy", ["surface", "cylinder"])
def test_the_curved_faces_of_a_mesh_are_placed_as_its_part(tmp_path, strategy, where):
    (ada.Assembly("a") / _tube_mesh(OWN[where]())).to_ifc(tmp_path / "f.ifc", streaming=True, merge_strategy=strategy)
    f = ifcopenshell.open(str(tmp_path / "f.ifc"))

    (product,) = f.by_type("IfcPlate" if strategy == "surface" else "IfcBuildingElementProxy")
    assert f.by_type("IfcCylindricalSurface")
    matrix = ifcopenshell.util.placement.get_local_placement(product.ObjectPlacement)
    corners = np.array([matrix @ np.append(v.VertexGeometry.Coordinates, 1.0) for v in f.by_type("IfcVertexPoint")])
    # About the vertical through (10, 0): every corner is on the tube
    assert np.hypot(corners[:, 0] - 10, corners[:, 1]) == pytest.approx(0.5, abs=0.02)
    assert (corners[:, 2].min(), corners[:, 2].max()) == pytest.approx((0, 2), abs=1e-6)
