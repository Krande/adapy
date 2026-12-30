"""Masses, loads and reactions of a Code_Aster result (``ada.fem.formats.code_aster.read.statics``).

No solver: adapy writes the deck, and ``_result`` makes a result of its mesh with the reactions worked out by hand, its
elements numbered anew as Code_Aster does. ``tests/fem/test_code_aster_statics.py`` has the same sums from a run.
"""

from __future__ import annotations

import json
import shutil

import h5py
import numpy as np
import pytest

import ada
from ada.fem import (
    Bc,
    Constraint,
    Elem,
    FemSection,
    FemSet,
    LineLoadSegment,
    LoadCase,
    LoadGravity,
    LoadLine,
    LoadPoint,
    LoadPressure,
    LoadRotation,
    LoadSurfaceTraction,
    Mass,
    Spring,
    StepEigen,
    StepImplicitStatic,
)
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.formats.code_aster.read.med_stream_reader import RmedStreamReader
from ada.fem.formats.code_aster.write.statics_sidecar import ranges
from ada.fem.results.artefacts import bake_fea_artefacts_from_source
from ada.fem.results.artefacts.statics import read_statics
from ada.fem.shapes.definitions import LineShapes, ShellShapes, SolidShapes
from ada.fem.surfaces import get_surface_from_nodes_on_solid_elements
from ada.materials.metals import CarbonSteel

RHO, G = 1000.0, 10.0
SIDE = 0.1  # of the beams' square section: 10 kg/m
THICK = 0.02  # of the plates: 20 kg/m2
ALL = [1, 2, 3, 4, 5, 6]


class _Model:
    def __init__(self, nodes, beams=(), plates=(), solids=()):
        self.mat = ada.Material("mat", CarbonSteel("S355", E=2.1e11, v=0.3, rho=RHO))
        self.part = ada.Part("P")
        self.part.add_material(self.mat)
        self.fem = self.part.fem
        self.nodes = {i: self.fem.nodes.add(ada.Node(p, i)) for i, p in enumerate(nodes, 1)}
        self.els = {}
        section = ada.Section("sec", from_str="FB100x100")
        for kind, cells in (("line", beams), ("shell", plates), ("solid", solids)):
            made = []
            for cell in cells:
                shape = {"line": LineShapes.LINE, "shell": ShellShapes.QUAD, "solid": SolidShapes.HEX8}[kind]
                shape = ShellShapes.TRI if kind == "shell" and len(cell) == 3 else shape
                i = len(self.els) + 101
                self.els[i] = self.fem.add_elem(Elem(i, [self.nodes[n] for n in cell], shape))
                made.append(self.els[i])
            if not made:
                continue
            elset = self.set(f"{kind}s", made, "elset")
            extra = {"line": dict(section=section, local_z=(0, 1, 0)), "shell": dict(thickness=THICK), "solid": {}}
            self.fem.add_section(FemSection(f"s_{kind}", kind, elset, self.mat, **extra[kind]))
        self.assembly = ada.Assembly("A") / self.part
        self.step = None

    def set(self, name, members, kind="nset"):
        members = [self.nodes[m] if isinstance(m, int) else m for m in members]
        return self.fem.add_set(FemSet(name, members, kind))

    def hold(self, *nodes, dofs=ALL):
        self.fem.add_bc(Bc("fix", self.set("held", nodes), dofs))

    def load(self, *loads):
        if self.step is None:
            self.step = self.assembly.fem.add_step(StepImplicitStatic("static"))
        for load in loads:
            self.step.add_load(load)

    def deck(self, tmp_path):
        self.assembly.to_fem("m", "code_aster", scratch_dir=tmp_path, overwrite=True)
        return tmp_path / "m" / "m.rmed"

    def statics(self, tmp_path, *reactions):
        """``reactions``: per order number ``{node: [fx, fy, fz, mx, my, mz]}``, what ``REAC_NODA`` holds."""
        rmed = self.deck(tmp_path)
        _result(rmed, {"result": dict(enumerate(reactions, 1))})
        return _baked(rmed, tmp_path / "bake")


def _baked(rmed, out):
    bake_fea_artefacts_from_source(rmed, out)
    return read_statics(out / "fea.statics.bin")


def _result(rmed, results, suffix="REAC_NODA", point_cell=None):
    """A ``.rmed`` of the deck's mesh with nodal reactions, ``{result: {order: {node: [6]}}}``. ``point_cell``: the
    node of a point cell the solver adds after the deck's, as it does for a coupling's reference point."""
    shutil.copy(rmed.with_suffix(".med"), rmed)
    with h5py.File(rmed, "r+") as f:
        mesh = next(iter(f["ENS_MAA"].values()))
        mesh = mesh if "NOE" in mesh else next(iter(mesh.values()))
        n_nodes, at = int(mesh["NOE/COO"].attrs["NBR"]), 1
        if point_cell is not None:
            points = mesh.require_group("MAI/PO1")
            nodes = [*(points["NOD"][()] if "NOD" in points else []), point_cell]
            for name in set(points) & {"NOD", "NUM", "FAM"}:
                del points[name]
            points["NOD"] = np.array(nodes, dtype=np.int64)
            points["NOD"].attrs["NBR"] = len(nodes)
            points["NUM"] = np.zeros(len(nodes), dtype=np.int64)
        for block in mesh["MAI"].values():
            count = len(block["NUM"])
            block["NUM"][...] = np.arange(at, at + count)
            at += count
        for result, orders in results.items():
            field = f.create_group(f"CHA/{result.ljust(8, '_')}{suffix}")
            field.attrs["NOM"] = np.bytes_("".join(f"{c:<16}" for c in ("DX", "DY", "DZ", "DRX", "DRY", "DRZ")))
            for order, reactions in orders.items():
                values = np.zeros((n_nodes, 6))
                for node, value in reactions.items():
                    values[node - 1, : len(value)] = value
                step = field.create_group(f"{order:020d}{order:020d}")
                step.attrs.update({"NDT": order, "NOR": order, "PDT": 999.999})
                profile = "MED_NO_PROFILE_INTERNAL"
                step.create_group("NOE").attrs["PFL"] = np.bytes_(profile)
                data = step["NOE"].create_group(profile)
                data.attrs["NBR"] = n_nodes
                data["CO"] = values.flatten(order="F")


def _left(items):
    return {item.kind: item.count for item in items}


def _column():
    """Three 1 m beams of 10 kg/m on top of one another."""
    return _Model([(0, 0, z) for z in range(4)], beams=[(1, 2), (2, 3), (3, 4)])


def _gravity(a=-G):
    return LoadGravity("grav", a)


def test_ranges():
    assert ranges([4, 1, 2, 3, 9, 9]) == "1-4,9" and ranges([]) == "" and ranges([7]) == "7"


def test_a_columns_own_weight(tmp_path):
    m = _column()
    m.hold(1)
    m.load(_gravity())
    statics = m.statics(tmp_path, {1: [0, 0, 300]})
    np.testing.assert_allclose(statics.element_mass, [10, 10, 10])
    assert statics.units["force"] == "N" and statics.n_axes == 3
    (case,) = statics.cases
    assert (case.n, case.name, case.acceleration) == (1, "static", (0, 0, -G))
    assert case.check["inertia"][2] == pytest.approx(-300) and case.check["reactions"][2] == pytest.approx(300)
    assert case.check["complete"], case.check


def test_a_column_held_at_both_ends(tmp_path):
    m = _column()
    m.hold(1, 4)
    m.load(_gravity())
    (case,) = m.statics(tmp_path, {1: [0, 0, 150], 4: [0, 0, 150]}).cases
    assert case.reaction_nodes.tolist() == [0, 3] and case.check["complete"]


def test_a_frame_with_a_point_mass_under_a_sloped_acceleration(tmp_path):
    m = _Model([(0, 0, 0), (0, 0, 2), (2, 0, 2), (2, 0, 0)], beams=[(1, 2), (2, 3), (3, 4)])
    m.fem.add_mass(Mass("m1", [m.nodes[2]], 50.0))
    m.hold(1, 4)
    a = np.array([1.0, 2.0, -G])
    m.load(*[_acceleration_along(f"a{k}", k, v) for k, v in enumerate(a, 1)])
    masses = [(20, (0, 0, 1)), (20, (1, 0, 2)), (20, (2, 0, 1)), (50, (0, 0, 2))]
    moment = sum(np.cross(at, f * a) for f, at in masses)
    statics = m.statics(tmp_path, {1: [*(-110 * a), *(-moment)]})
    assert statics.mass_nodes.tolist() == [1] and statics.mass_values.tolist() == [[50, 50, 50]]
    # the mass's own cell is an element of the result's mesh, and carries nothing beside the point mass
    assert sorted(statics.element_mass.tolist()) == pytest.approx([0, 20, 20, 20])
    assert statics.cases[0].acceleration == pytest.approx(tuple(a))
    assert statics.cases[0].check["complete"], statics.cases[0].check


def _acceleration_along(name, dof, value):
    """An acceleration along one axis."""
    from ada.fem import Load

    return Load(name, Load.TYPES.ACC, value, dof=[1.0 if k == dof else None for k in ALL])


PLATE = [(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)]


@pytest.mark.parametrize("order, up", [((1, 2, 3, 4), 1), ((1, 4, 3, 2), -1)])
@pytest.mark.parametrize("side, sign", [("SPOS", -1), ("SNEG", 1)])
def test_a_pressure_pushes_into_the_side_it_names(tmp_path, order, up, side, sign):
    from ada.fem import Surface

    m = _Model(PLATE, plates=[order])
    m.hold(1, 2, 3, 4)
    surface = m.fem.add_surface(Surface("s", Surface.TYPES.ELEMENT, m.fem.elsets["shells"], el_face_index=side))
    m.load(LoadPressure("p", 5.0, surface))
    fz = 20.0 * up * sign
    (case,) = m.statics(tmp_path, {n: [0, 0, -fz / 4] for n in (1, 2, 3, 4)}).cases
    assert case.check["loads"] == pytest.approx([0, 0, fz, 0, 0, 0])
    assert case.check["complete"], case.check


def test_a_line_load_and_a_point_load(tmp_path):
    m = _Model([(0, 0, 0), (2, 0, 0), (4, 0, 0)], beams=[(1, 2), (2, 3)])
    m.hold(1)
    (first, second) = m.els.values()
    q = (0.0, 0.0, -3.0)
    line = LoadLine("q", [LineLoadSegment(first, q, q), LineLoadSegment(second, q, (0.0, 0.0, -9.0))])
    m.load(line, LoadPoint("f", 7.0, m.set("tip", [3]), 2))
    # 6 N at 1 m, 12 N at 2 + 2 * 7 / 12 m, and 7 N along y at 4 m
    my = -(6 * 1 + 12 * (2 + 14 / 12))
    (case,) = m.statics(tmp_path, {1: [0, -7, 18, 0, my, -28]}).cases
    assert len(case.line_rows) == 1  # the uniform one; the other is written as nodal forces and moments
    assert case.check["loads"][:3] == pytest.approx([0, 7, -18])
    assert case.check["complete"], case.check


def _cube():
    m = _Model([(x, y, z) for z in (0, 2) for x, y in ((0, 0), (2, 0), (2, 2), (0, 2))], solids=[range(1, 9)])
    m.hold(1, 2, 3, 4, dofs=[1, 2, 3])
    top = [m.nodes[n] for n in (5, 6, 7, 8)]
    els = list(m.els.values())
    return m, m.fem.add_surface(get_surface_from_nodes_on_solid_elements("top", els, top, m.fem, True))


def test_a_varying_pressure_and_a_traction_on_a_solids_face(tmp_path):
    m, top = _cube()
    m.load(LoadPressure("p", 1.0, top, gradient=(3.0, 0.0, 0.0)), LoadSurfaceTraction("t", (2.0, 0.0, 0.0), top))
    statics = m.statics(tmp_path, {1: [0]})
    assert sorted(statics.element_mass.tolist()) == [0, 0, 8000]  # the loaded face's own cells have none
    (case,) = statics.cases
    # p = 1 + 3 x on 4 m2: 16 N down, 4 N m of it from the slope; 8 N along x at 1 m above the middle
    assert case.check["loads"] == pytest.approx([8, 0, -16, 0, 4 + 8, 0], rel=1e-6)
    assert not case.check["complete"]


def test_an_eccentric_beams_links_are_no_supports(tmp_path):
    m = _Model([(0, 0, 0), (4, 0, 0)], beams=[(1, 2)])
    offset = np.array([0.0, 1.0, 0.0])
    for el in m.els.values():
        el.eccentricity = Eccentricity(EccPoint(el.nodes[0], offset), EccPoint(el.nodes[1], offset))
    m.hold(1)
    m.load(_gravity())
    # 40 kg at (2, 1): the beam's nodes 3 and 4 hang on their links, and nothing is at node 1 itself
    statics = m.statics(tmp_path, {3: [0, 0, 400, 0, -800, 0], 1: [0] * 6})
    np.testing.assert_allclose(statics.line_ends, [[0, 1, 0, 4, 1, 0]])
    (case,) = statics.cases
    assert case.reaction_nodes.tolist() == [0]
    np.testing.assert_allclose(case.reaction_values, [[0, 0, 400, 400, -800, 0]])
    assert case.check["complete"], case.check


def _coupled(held):
    """A plate whose nodes 2 and 3 are coupled to a reference point beside it."""
    m = _Model([*PLATE, (3, 1, 0)], plates=[(1, 2, 3, 4)])
    m.fem.add_constraint(
        Constraint("c", Constraint.TYPES.COUPLING, m.set("ref", [5]), m.set("edge", [2, 3]), dofs=ALL, parent=m.fem)
    )
    m.hold(*held)
    m.load(_gravity())
    return m


def test_a_support_at_a_couplings_reference_point(tmp_path):
    # 80 kg: 800 N on the coupled edge, so with 1600 N m about the reference point 2 m from the plate's middle
    m = _coupled([5])
    (case,) = m.statics(tmp_path, {2: [0, 0, 400, 0, 400, 0], 3: [0, 0, 400, 0, 400, 0]}).cases
    assert case.reaction_nodes.tolist() == [4]
    np.testing.assert_allclose(case.reaction_values, [[0, 0, 800, 0, 1600, 0]])
    assert case.check["complete"], case.check


@pytest.mark.parametrize("mass", [0, 50])
def test_the_point_cell_code_aster_adds_for_a_coupling_weighs_nothing(tmp_path, mass):
    m = _coupled([5])
    if mass:
        m.fem.add_mass(Mass("m1", [m.nodes[1]], float(mass)))
    rmed = m.deck(tmp_path)
    fz = 800 + 10 * mass
    _result(rmed, {"result": {1: {2: [0, 0, fz]}}}, point_cell=5)
    statics = _baked(rmed, tmp_path / "bake")
    assert sorted(statics.element_mass.tolist()) == [0] * (2 if mass else 1) + [80]
    check = statics.cases[0].check
    assert not statics.left_out and "unknown mass" not in " ".join(check["reasons"])
    assert check["left_over"][:3] == pytest.approx([0, 0, 0])


def test_supports_that_a_coupling_ties_to_one_another_are_left_out(tmp_path):
    (case,) = _coupled([5, 2]).statics(tmp_path, {2: [0, 0, 400], 3: [0, 0, 400]}).cases
    assert _left(case.left_out) == {"reaction": 2} and not len(case.reaction_nodes)


def test_a_coupling_with_no_support_must_balance(tmp_path):
    balanced = {1: [0, 0, 800, 0, -800, 0], 2: [0, 0, 9], 3: [0, 0, -9, 18, 0, 0]}
    (case,) = _coupled([1]).statics(tmp_path / "a", balanced).cases
    assert not case.left_out and case.reaction_nodes.tolist() == [0]
    (case,) = _coupled([1]).statics(tmp_path / "b", {**balanced, 3: [0, 0, 0]}).cases
    assert _left(case.left_out) == {"constraint": 1}


def test_what_the_file_cannot_hold_is_listed(tmp_path):
    m = _column()
    m.hold(1)
    m.load(LoadRotation("spin", (0, 0, 0), (0, 0, 1), angular_velocity=2.0))
    m.fem.add_spring(Spring("k", 900, "SPRING1", fem_set=m.set("top", [4]), stiff=np.eye(6) * 1e3))
    statics = m.statics(tmp_path, {1: [0] * 6})
    assert _left(statics.left_out) == {"spring to ground": 1}
    assert _left(statics.cases[0].left_out) == {"acc_rot load": 1}
    assert not statics.cases[0].check["complete"]


def test_a_non_structural_mass_is_added_to_its_elements(tmp_path):
    m = _column()
    m.hold(1)
    m.load(_gravity())
    m.fem.add_mass(Mass("ns", m.fem.elsets["lines"], 12.0, mass_type="NONSTRUCTURAL", units="TOTAL"))
    statics = m.statics(tmp_path, {1: [0, 0, 420]})
    assert sorted(statics.element_mass[statics.element_mass > 0].tolist()) == pytest.approx([14, 14, 14])
    assert statics.cases[0].check["complete"], statics.cases[0].check


def test_a_load_on_a_held_node_is_counted_once(tmp_path):
    m = _column()
    m.hold(1)
    m.load(LoadPoint("at", -40.0, m.fem.nsets["held"], 3), LoadPoint("top", -10.0, m.set("tip", [4]), 3))
    (case,) = m.statics(tmp_path, {1: [0, 0, 50]}).cases
    assert case.check["loads"][2] == pytest.approx(-50) and case.check["complete"], case.check


def _two_cases():
    m = _column()
    m.hold(1)
    weight, push = _gravity(), LoadPoint("push", 50.0, m.set("tip", [4]), 1)
    m.load(weight, push)
    for name, loads in (("weight", [weight]), ("push", [push]), ("both", [weight, push])):
        m.step.add_loadcase(LoadCase(name, "static", loads=loads))
    push = [-50, 0, 0, 0, -150, 0]
    return m, ({1: [0, 0, 300]}, {1: push}, {1: [-50, 0, 300, 0, -150, 0]})


def test_each_load_case_has_its_own_loads(tmp_path):
    m, reactions = _two_cases()
    statics = m.statics(tmp_path, *reactions)
    assert [(c.n, c.name) for c in statics.cases] == [(1, "weight"), (2, "push"), (3, "both")]
    assert [c.acceleration for c in statics.cases] == [(0, 0, -G), None, (0, 0, -G)]
    # every load case has the same step value in the manifest: which of its steps is the case's is said
    assert [c.step for c in statics.cases] == [{"fields": "result__", "value": 999.999, "k": k} for k in range(3)]
    assert all(c.check["complete"] for c in statics.cases)


def test_a_load_that_was_removed_makes_its_cases_incomplete(tmp_path):
    m, reactions = _two_cases()
    rmed = m.deck(tmp_path)
    _result(rmed, {"result": dict(enumerate(reactions, 1))})
    sidecar = rmed.with_suffix(".adapy_fem.json")
    data = json.loads(sidecar.read_text())
    del data["statics"]["cases"][1]["nodal"]
    sidecar.write_text(json.dumps(data))
    statics = _baked(rmed, tmp_path / "bake")
    assert [c.check["complete"] for c in statics.cases] == [True, False, True]
    assert statics.cases[1].check["left_over"][0] == pytest.approx(-50)


def test_a_case_whose_reactions_were_not_printed(tmp_path):
    m, reactions = _two_cases()
    statics = m.statics(tmp_path, *reactions[:2])
    assert statics.cases[2].reaction_nodes is None
    assert statics.cases[2].check["reasons"] == ["no reactions in the result"]


def test_two_steps_are_two_results(tmp_path):
    m = _column()
    m.hold(1)
    m.load(_gravity())
    m.assembly.fem.add_step(StepImplicitStatic("push")).add_load(LoadPoint("f", 50.0, m.set("tip", [4]), 1))
    rmed = m.deck(tmp_path)
    # the second step carries the first one's load on
    _result(rmed, {"result": {1: {1: [0, 0, 300]}}, "result2": {1: {1: [-50, 0, 300, 0, -150, 0]}}})
    statics = _baked(rmed, tmp_path / "bake")
    assert [(c.n, c.name) for c in statics.cases] == [(1, "static"), (2, "push")]
    assert all(c.check["complete"] for c in statics.cases)


@pytest.mark.parametrize("sidecar", ["none", "older"])
def test_without_the_model_beside_it_the_missing_parts_are_named(tmp_path, sidecar):
    m, reactions = _two_cases()
    rmed = m.deck(tmp_path)
    _result(rmed, {"result": dict(enumerate(reactions, 1))})
    path = rmed.with_suffix(".adapy_fem.json")
    if sidecar == "none":
        path.unlink()
    else:
        data = json.loads(path.read_text())
        del data["statics"]
        path.write_text(json.dumps(data))
    statics = _baked(rmed, tmp_path / "bake")
    assert np.isnan(statics.element_mass).all() and len(statics.element_mass) == 3
    assert _left(statics.left_out) == {"masses": 1, "applied loads": 1, "held nodes": 1}
    assert [c.check["reactions"][2] for c in statics.cases] == [300, 0, 300]
    assert not any(c.check["complete"] for c in statics.cases)


def test_a_sidecar_of_another_mesh_is_not_used(tmp_path):
    m, reactions = _two_cases()
    rmed = m.deck(tmp_path)
    _result(rmed, {"result": dict(enumerate(reactions, 1))})
    with h5py.File(rmed, "r+") as f:
        next(iter(next(iter(f["ENS_MAA"].values())).values()))["MAI/SE2/NOD"][0] = 3
    with RmedStreamReader(rmed) as reader, pytest.raises(ValueError, match="another mesh"):
        reader.try_statics(reader.read_mesh_geometry())
    assert "another mesh" in _baked(rmed, tmp_path / "bake").not_covered


def test_an_eigenvalue_step_and_a_nonlinear_one_are_not_covered(tmp_path):
    m = _column()
    m.hold(1)
    m.assembly.fem.add_step(StepEigen("modes", 3))
    rmed = m.deck(tmp_path)
    _result(rmed, {"modes": {1: {1: [1]}}})
    assert "eigenfrequency" in _baked(rmed, tmp_path / "eigen").not_covered
    # and with nothing beside the result, from the result's own name
    for beside in (".adapy_fem.json", ".comm"):
        rmed.with_suffix(beside).unlink()
    assert "eigenvalue" in _baked(rmed, tmp_path / "alone").not_covered

    m = _column()
    m.hold(1)
    m.assembly.fem.add_step(StepImplicitStatic("large", nl_geom=True)).add_load(_gravity())
    rmed = m.deck(tmp_path / "nl")
    _result(rmed, {"result": {1: {1: [0, 0, 300]}}})
    assert "nonlinear" in _baked(rmed, tmp_path / "nl" / "bake").not_covered


def test_the_deck_is_written_when_the_loads_cannot_be_described(tmp_path, monkeypatch):
    from ada.fem.formats.code_aster.write import statics_sidecar

    def broken(*_):
        raise RuntimeError("no such luck")

    monkeypatch.setattr(statics_sidecar, "_ties", broken)
    m, reactions = _two_cases()
    statics = m.statics(tmp_path, *reactions)
    assert (tmp_path / "m" / "m.comm").is_file()
    assert "no such luck" in statics.left_out[0].why
