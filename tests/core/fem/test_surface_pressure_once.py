"""A pressure on a shell surface picked by its nodes loads each element once.

An element was collected once for each of its nodes, so a 1000 Pa pressure on one 4-node shell went out as
``PRES=4000`` (Code_Aster), as four BEUSLO records (Sesam) and on the element set ``1, 1, 1, 1`` (Abaqus, CalculiX).
One 1 x 1 m element (a triangle is half of it) under 1000 Pa: 1000 N on the quads, 500 N on the triangle.
"""

from __future__ import annotations

import re

import numpy as np
import pytest

import ada
from ada.api.mesh.containers import to_array_backed
from ada.fem import Bc, Elem, FemSection, FemSet, LoadPressure, Mass, StepImplicitStatic
from ada.fem.surfaces import create_surface_from_nodes

CORNERS = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)]
MIDS = [(0.5, 0, 0), (1, 0.5, 0), (0.5, 1, 0), (0, 0.5, 0)]
KINDS = {"QUAD": (CORNERS, 1000.0), "TRIANGLE": (CORNERS[:3], 500.0), "QUAD8": (CORNERS + MIDS, 1000.0)}


def _model(kind: str, array_backed: bool):
    points, _ = KINDS[kind]
    p = ada.Part("p")
    a = ada.Assembly("a") / p
    fem = p.fem
    nodes = [fem.nodes.add(ada.Node(x, i)) for i, x in enumerate(points, start=1)]
    el = fem.add_elem(Elem(7, nodes, kind, parent=fem))
    elset = fem.add_set(FemSet("shells", [el], "elset"))
    fem.add_section(FemSection("sec", "shell", elset, ada.Material("steel"), thickness=0.01))
    fem.add_bc(Bc("fix", fem.add_set(FemSet("held", nodes[:1], "nset")), [1, 2, 3, 4, 5, 6]))
    if array_backed:
        to_array_backed(fem)
    surface = fem.add_surface(create_surface_from_nodes("top", list(fem.nodes), fem))
    a.fem.add_step(StepImplicitStatic("s1")).add_load(LoadPressure("pr", 1000.0, surface))
    return a, surface


def _set_members(deck: str, name: str) -> list[int]:
    (rows,) = re.findall(rf"(?im)^\*Elset, *elset={re.escape(name)}\b.*\n((?:[ \d,]+\n)+)", deck)
    return [int(i) for i in re.findall(r"\d+", rows)]


@pytest.mark.parametrize("array_backed", [False, True], ids=["objects", "arrays"])
@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("fmt", ["code_aster", "sesam", "abaqus", "calculix"])
def test_a_pressure_on_a_surface_from_nodes_is_written_once(fmt, kind, array_backed, tmp_path):
    a, surface = _model(kind, array_backed)
    assert surface.fem_set.member_ids == [7]
    a.to_fem("deck", fmt, scratch_dir=tmp_path, overwrite=True)
    files = [f for f in tmp_path.rglob("*") if f.suffix.lower() in (".comm", ".fem", ".inp")]
    deck = "\n".join(f.read_text() for f in files)
    area = KINDS[kind][1] / 1000.0

    if fmt == "code_aster":
        (pressure,) = [float(v) for v in re.findall(r"PRES=([-+.\deE]+)", deck)]
        assert pressure * area == KINDS[kind][1]
    elif fmt == "sesam":
        # LLC LOTYP COMPLX LAYER / ELNO NDOF INTNO SIDE / one intensity per node
        (record,) = re.findall(r"(?m)^BEUSLO(.*\n(?: .*\n?)*)", deck)
        values = [float(v) for v in record.split()][8:]
        intensities = [abs(v) for v in values if v != 0.0]
        assert intensities == [1000.0] * len(KINDS[kind][0])
    else:
        assert _set_members(deck, "_top_1") == [7]
        magnitudes = [abs(float(v)) for v in re.findall(r"(?m)^\S+, *P, *([-+.\deE]+)", deck)]
        assert magnitudes == [1000.0]


@pytest.mark.parametrize("array_backed", [False, True], ids=["objects", "arrays"])
def test_elements_sharing_nodes_come_once_each_in_the_order_found(array_backed):
    """A strip of three quads, ids 30, 10, 20 along x; the first node's element comes first. A point mass on a loaded
    node is no face and is passed over."""
    fem = ada.Part("p").fem
    n = [[fem.nodes.add(ada.Node((i, j, 0), 1 + i + 4 * j)) for i in range(4)] for j in range(2)]
    for i, el_id in enumerate((30, 10, 20)):
        fem.add_elem(Elem(el_id, [n[0][i], n[0][i + 1], n[1][i + 1], n[1][i]], "QUAD", parent=fem))
    fem.add_mass(Mass("m", [n[0][0]], 5.0))
    if array_backed:
        to_array_backed(fem)
    picked = [fem.nodes.from_id(i) for i in (1, 2, 3, 4, 5, 6, 7, 8)]
    assert create_surface_from_nodes("s", picked, fem).fem_set.member_ids == [30, 10, 20]
    two = [fem.nodes.from_id(i) for i in (7, 6, 5, 3, 2, 1)]
    assert sorted(create_surface_from_nodes("t", two, fem).fem_set.member_ids) == [10, 30]


def test_a_solid_surface_made_twice_holds_its_element_once():
    fem = ada.Part("p").fem
    nodes = [fem.nodes.add(ada.Node((x, y, z), 0)) for z in (0, 1) for x, y, _ in CORNERS]
    fem.add_elem(Elem(1, nodes, "HEXAHEDRON", parent=fem))
    for _ in range(2):
        (face,) = create_surface_from_nodes("bottom", nodes[:4], fem).fem_set
        assert face.member_ids == [1]


def test_the_side_of_a_plate_s_bounding_box_loads_its_area_once():
    """2 x 1 m plate, 1000 Pa: 2000 N, summed over the surface's own members."""
    pl = ada.Plate.from_3d_points("pl", [(0, 0, 0), (2, 0, 0), (2, 1, 0), (0, 1, 0)], 0.01)
    p = ada.Part("p") / pl
    p.fem = p.to_fem_obj(0.5, use_quads=True)
    members = pl.bbox().sides.top(tol=0.02, return_surface=True, surface_name="top").fem_set.members
    assert len({el.id for el in members}) == len(members) == len(p.fem.elements)

    def area(el):
        a, b, c, d = (np.asarray(n.p, dtype=float) for n in el.nodes)
        return 0.5 * np.linalg.norm(np.cross(c - a, d - b))

    assert 1000.0 * sum(area(el) for el in members) == pytest.approx(2000.0)
