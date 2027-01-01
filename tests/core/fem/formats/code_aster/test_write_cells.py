"""The cells of a deck's MED file, and that the block about them beside the deck is made of the same ones."""

from __future__ import annotations

import json

import h5py
import numpy as np
import pytest

import ada
from ada.fem import (
    Bc,
    Elem,
    FemSection,
    FemSet,
    LoadGravity,
    LoadPressure,
    Mass,
    Spring,
    StepImplicitStatic,
)
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.formats.code_aster.write import statics_sidecar, write_med
from ada.fem.formats.code_aster.write.statics_sidecar import cell_checksum
from ada.fem.shapes.definitions import (
    LineShapes,
    MassTypes,
    ShellShapes,
    SolidShapes,
    SpringTypes,
)
from ada.fem.surfaces import get_surface_from_nodes_on_solid_elements


def _model(eccentric=False, discretes=False, solid=False) -> ada.Assembly:
    """Two beams, a quad and two triangles, and what is asked for beside them."""
    part = ada.Part("P")
    fem = part.fem
    mat = part.add_material(ada.Material("mat"))
    points = [(0, 0, 0), (1, 0, 0), (2, 0, 0), (0, 1, 0), (1, 1, 0), (2, 1, 0)]
    points += [(x, y, z) for z in (5, 6) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))] if solid else []
    nodes = {i: fem.nodes.add(ada.Node(p, i)) for i, p in enumerate(points, 1)}

    def cells(first, shape, *of):
        return [fem.add_elem(Elem(i, [nodes[n] for n in c], shape)) for i, c in enumerate(of, first)]

    def section(name, kind, elements, **kwargs):
        fem.add_section(FemSection(f"s_{name}", kind, fem.add_set(FemSet(name, elements, "elset")), mat, **kwargs))

    beams = cells(20, LineShapes.LINE, (1, 2), (2, 3))
    section("beams", "line", beams, section=ada.Section("sec", from_str="FB100x100"), local_z=(0, 0, 1))
    plates = cells(10, ShellShapes.QUAD, (1, 2, 5, 4)) + cells(30, ShellShapes.TRI, (2, 3, 6), (2, 6, 5))
    section("plates", "shell", plates, thickness=0.01)
    if eccentric:
        for el in beams:
            el.eccentricity = Eccentricity(*(EccPoint(n, np.array([0.0, 0.0, 0.2])) for n in el.nodes))
    if discretes:
        stiff = np.eye(6) * 1e3
        fem.add_mass(Mass("point", [nodes[3]], 5.0))
        fem.add_spring(Spring("ground", 900, "SPRING1", fem_set=fem.add_set(FemSet("one", [nodes[6]])), stiff=stiff))
        pair = fem.add_set(FemSet("pair", [nodes[5], nodes[3]]))
        fem.add_spring(Spring("between", 901, "SPRING2", fem_set=pair, stiff=stiff))
    fem.add_bc(Bc("fix", fem.add_set(FemSet("held", [nodes[1], nodes[4]])), [1, 2, 3, 4, 5, 6]))

    assembly = ada.Assembly("A") / part
    step = assembly.fem.add_step(StepImplicitStatic("static"))
    step.add_load(LoadGravity("g", -9.81))
    if solid:
        cube = cells(40, SolidShapes.HEX8, range(7, 15))
        section("cube", "solid", cube)
        fem.add_bc(Bc("fix2", fem.add_set(FemSet("held2", [nodes[n] for n in (7, 8, 9, 10)])), [1, 2, 3]))
        top = get_surface_from_nodes_on_solid_elements("top", cube, [nodes[n] for n in range(11, 15)], fem, True)
        step.add_load(LoadPressure("p", 1.0, fem.add_surface(top)))
    return assembly


EVERYTHING = dict(eccentric=True, discretes=True, solid=True)
MODELS = pytest.mark.parametrize(
    "options",
    [{}, dict(eccentric=True), dict(discretes=True), dict(solid=True), EVERYTHING],
    ids=["plain", "eccentric beams", "masses and springs", "pressure on a solid", "everything"],
)


def _write(tmp_path, **options) -> dict[str, tuple[np.ndarray, list[int]]]:
    """``{MED type: (nodes of each cell, element ids)}`` of the MED file written."""
    _model(**options).to_fem("m", "code_aster", scratch_dir=tmp_path, overwrite=True)
    out = {}
    with h5py.File(tmp_path / "m" / "m.med", "r") as f:
        (mesh,) = f["ENS_MAA"].values()
        (step,) = mesh.values()
        for med_type, block in step["MAI"].items():
            count = int(block["NOD"].attrs["NBR"])
            out[med_type] = block["NOD"][()].reshape(count, -1, order="F"), block["NUM"][()].tolist()
    return out


@MODELS
def test_the_block_beside_the_deck_has_the_cells_of_the_med_file(tmp_path, options):
    written = _write(tmp_path, **options)
    statics = json.loads((tmp_path / "m" / "m.adapy_fem.json").read_text())["statics"]
    assert statics["cells"] == {t: [len(nodes), cell_checksum(nodes)] for t, (nodes, _) in written.items()}

    _, ids = written["SE2"]
    rows = statics_sidecar.ranges([ids.index(20), ids.index(21)])
    assert [["SE2", rows]] in [mass["on"] for mass in statics["mass"]]


@MODELS
def test_the_nodes_of_each_cell_are_worked_out_once(tmp_path, monkeypatch, options):
    cells = []
    original, payload = write_med.cells_node_ids, statics_sidecar.statics_payload
    monkeypatch.setattr(write_med, "cells_node_ids", lambda els, ecc=None: cells.extend(els) or original(els, ecc))

    asked = []
    nodes = Elem.nodes

    def without_the_mesh(*args, **kwargs):
        with monkeypatch.context() as m:
            m.setattr(Elem, "nodes", property(lambda self: asked.append(self.id) or nodes.fget(self)))
            return payload(*args, **kwargs)

    monkeypatch.setattr(statics_sidecar, "statics_payload", without_the_mesh)
    written = _write(tmp_path, **options)
    assert len(cells) == sum(len(ids) for _, ids in written.values())
    assert not set(asked) & {10, 20, 21, 30, 31}, "the cells it is given have their nodes"


def test_neighbours_of_different_types_have_their_own_nodes():
    nodes = [ada.Node((i, 0, 0), i) for i in range(1, 5)]
    offset = Elem(8, nodes[:2], LineShapes.LINE)
    elements = [
        Elem(1, nodes[:1], MassTypes.MASS),
        Elem(2, nodes[:2], LineShapes.LINE),
        Elem(3, nodes[:3], LineShapes.LINE3),
        Elem(4, nodes[1:4], LineShapes.LINE3),
        Elem(5, nodes[2:3], SpringTypes.SPRING1),
        Elem(6, [nodes[3], nodes[0]], SpringTypes.SPRING2),
        Elem(7, nodes[:3], ShellShapes.TRI),
        offset,
    ]
    ids = [[1], [1, 2], [1, 3, 2], [2, 4, 3], [3], [4, 1], [1, 2, 3], [1, 2]]
    assert write_med.cells_node_ids(elements) == ids

    class Offsets:
        def element_nodes(self, el_id, node_ids):
            return [n + 100 for n in node_ids] if el_id == 8 else node_ids

    assert write_med.cells_node_ids(elements, Offsets()) == [*ids[:-1], [101, 102]]
