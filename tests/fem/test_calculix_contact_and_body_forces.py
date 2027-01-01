"""CalculiX decks solved and held against hand calculations: contact, a coupling under a moment, a rotating frame and
the weight of point masses.

The solid models are stacks of unit blocks (``C3D8``) on a clamped base, Poisson's ratio 0 where a stretch is compared.
ccx's nodal forces are the elements' (``RF``): a body force lumped on the base's own nodes, half a block's for a unit
block, is not in them, so ``reaction = RF - own share``.
"""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.api.nodes import Node
from ada.fem import (
    Bc,
    Constraint,
    Elem,
    FemSection,
    FemSet,
    Interaction,
    InteractionProperty,
    Load,
    LoadGravity,
    LoadPoint,
    LoadRotation,
    Mass,
    StepImplicitStatic,
    Surface,
)
from ada.fem.interactions import ContactTypes
from ada.fem.outputs import FieldOutput
from ada.materials.metals import CarbonSteel

E, RHO, G = 2.1e11, 7850.0, 9.81


@pytest.fixture(autouse=True)
def _ccx(require_solver):
    require_solver("calculix")


class Blocks:
    """Unit blocks on top of each other, block ``k`` in elements ``b<k>``; neighbours share their nodes unless there is a
    ``gap``. The base is clamped."""

    def __init__(self, n: int, gap: float = 0.0):
        self.a = ada.Assembly("a")
        self.part = ada.Part("P")
        self.a.add_part(self.part)
        self.fem = fem = self.part.fem
        mat = self.part.add_material(ada.Material("S355", CarbonSteel("S355", v=0.0)))
        self.low, self.top = [], []
        for k in range(n):
            layers = []
            for z in (0, 1):
                if z == 0 and k and not gap:
                    layers.append(self.top[-1])
                    continue
                first = len(fem.nodes) + 1
                at = [(x, y, k * (1 + gap) + z) for x, y in ((0, 0), (1, 0), (1, 1), (0, 1))]
                layers.append([fem.nodes.add(Node(p, first + i, parent=fem)) for i, p in enumerate(at)])
            self.low.append(layers[0])
            self.top.append(layers[1])
            el = fem.add_elem(Elem(k + 1, layers[0] + layers[1], "HEXAHEDRON", parent=fem))
            fem.add_section(FemSection(f"s{k}", "solid", fem.add_set(FemSet(f"b{k}", [el], "elset")), mat))
        fem.add_bc(Bc("fix", fem.add_set(FemSet("base", self.low[0], "nset")), [1, 2, 3]))
        fem.add_set(FemSet("none", [], "nset"))  # an empty set does not stop ccx
        self.step = self.a.fem.add_step(StepImplicitStatic("s", init_incr=1.0, total_incr=50, total_time=1.0))
        self.step.add_field_output(FieldOutput("u_rf", nodal=["U", "RF"]))

    def node(self, xyz) -> Node:
        return self.fem.nodes.add(Node(xyz, len(self.fem.nodes) + 1, parent=self.fem))

    def hang(self, name: str, ref: Node, onto: list[Node]) -> None:
        sets = [self.fem.add_set(FemSet(f"{name}_{k}", n, "nset")) for k, n in (("ref", [ref]), ("on", onto))]
        self.fem.add_constraint(Constraint(name, "coupling", *sets, [1, 2, 3, 4, 5, 6]))

    def solve(self, path):
        u, rf = _solve(self.a, path)
        return u, sum(rf[n.id] for n in self.low[0]), rf


def _solve(a, path):
    res = a.to_fem("m", "calculix", scratch_dir=path, overwrite=True, execute=True, lazy=True)
    ((_, fields),) = res.case_fields("nodal_displacement", "nodal_reaction").items()
    out = []
    for role in ("nodal_displacement", "nodal_reaction"):
        (f,) = [f for f in fields if getattr(f.role, "value", f.role) == role]
        out.append({int(r[0]): np.asarray(r[1:4], float) for r in np.asarray(f.values, float)})
    return out


@pytest.mark.parametrize(
    "prop, slope",
    [
        (dict(), 50 * E),
        (dict(friction=0.3), 50 * E),
        (dict(pressure_overclosure="TABULAR", tabular=[(0.0, 0.0), (1e9, 1e-3)]), 1e12),
    ],
    ids=["hard", "friction", "tabular"],
)
def test_a_block_pressed_on_another_settles_by_both_and_the_contact(tmp_path, prop, slope):
    """Pressure ``p`` over a closed gap: ``u = gap + 2 p / E + p / slope``; the base carries it through the contact."""
    gap, p = 1e-2, 1e6
    m = Blocks(2, gap)
    fem = m.fem
    fem.add_bc(Bc("guide", fem.add_set(FemSet("rest", [n for n in fem.nodes if n not in m.low[0]], "nset")), [1, 2]))
    s0 = fem.add_surface(Surface("s0", "ELEMENT", fem.elsets["b0"], el_face_index=1))
    s1 = fem.add_surface(Surface("s1", "ELEMENT", fem.elsets["b1"], el_face_index=0))
    # ADJUST closes the gap in the undeformed mesh, so it is not part of the displacement
    md = dict(adjust=2 * gap)
    m.a.fem.add_interaction(
        Interaction("c", ContactTypes.SURFACE, s1, s0, InteractionProperty("ip", **prop), metadata=md)
    )
    m.step.add_load(LoadPoint("press", -p / 4, fem.add_set(FemSet("top", m.top[1], "nset")), 3))
    u, reaction, _ = m.solve(tmp_path)
    assert reaction[2] == pytest.approx(p, rel=1e-4)
    assert [u[n.id][2] for n in m.top[0]] == pytest.approx([-p / E] * 4, rel=1e-4)
    # the adjusted face of the upper block moved down by the gap, which makes that block longer by it
    assert [u[n.id][2] for n in m.top[1]] == pytest.approx([-p / E * (2 + gap) - p / slope] * 4, rel=1e-4)


def test_a_moment_on_a_coupled_reference_node_reaches_the_base(tmp_path):
    """Dofs 1 to 6 coupled, a moment and a force at a node 1 m above two blocks: the base's nodes hold them."""
    m = Blocks(2)
    ref = m.node((0.5, 0.5, 3.0))
    m.hang("cpl", ref, m.top[1])
    my, fx = 2000.0, 300.0
    at = m.fem.nsets["cpl_ref"]
    m.step.add_load(LoadPoint("my", my, at, 5))
    m.step.add_load(LoadPoint("fx", fx, at, 1))
    _, reaction, rf = m.solve(tmp_path)
    assert reaction == pytest.approx([-fx, 0, 0], abs=1e-2)
    about = np.array([0.5, 0.5, 0.0])
    moment = sum(np.cross(n.p - about, rf[n.id]) for n in m.low[0])
    assert moment == pytest.approx([0, -(my + fx * 3.0), 0], abs=0.1)


def _masses(m: Blocks) -> list[tuple[float, np.ndarray]]:
    """A mass on a node of the top, one on two nodes (each has it), one hanging on a coupling and one of the assembly's;
    returned as (kg, position)."""
    a, b, c, d = m.top[-1]
    ref = m.node((0.5, 0.5, len(m.top) + 1.0))
    m.hang("cpl", ref, m.top[-1])
    m.fem.add_mass(Mass("on_node", [a], 100.0, mass_id=901, parent=m.fem))
    m.fem.add_mass(Mass("on_two", [b, c], 30.0, mass_id=902, parent=m.fem))
    m.fem.add_mass(Mass("hung", [ref], 1000.0, mass_id=903, parent=m.fem))
    m.a.fem.add_mass(Mass("of_assembly", [d], 7.0, mass_id=904, parent=m.a.fem))
    return [(100.0, a.p), (30.0, b.p), (30.0, c.p), (1000.0, ref.p), (7.0, d.p)]


@pytest.mark.parametrize(
    "load, acc",
    [
        (LoadGravity("g", -G), (0, 0, -G)),
        (Load("g", Load.TYPES.GRAVITY, 2.0, dof=[1, 0, 0]), (2, 0, 0)),
        (Load("g", Load.TYPES.ACC, 2.0, dof=[None, 1, None]), (0, 2, 0)),
    ],
    ids=["gravity", "gravity_along_x", "acceleration"],
)
def test_point_masses_weigh_once(tmp_path, load, acc):
    m = Blocks(2)
    total = sum(kg for kg, _ in _masses(m)) + 1.5 * RHO  # less the half block on the base's own nodes
    m.step.add_load(load)
    _, reaction, _ = m.solve(tmp_path)
    assert reaction == pytest.approx(-total * np.array(acc, float), rel=1e-5, abs=0.5)


def test_gravity_on_a_set_weighs_what_is_in_the_set_once(tmp_path):
    """A mass on two nodes is one element of the set and two of the deck."""
    m = Blocks(2)
    _masses(m)
    els = [m.fem.elements.from_id(i) for i in (2, 901, 902)]
    some = m.fem.add_set(FemSet("some", els, "elset"))
    m.step.add_load(Load("g", Load.TYPES.GRAVITY, -G, fem_set=some, dof=[0, 0, 1]))
    _, reaction, _ = m.solve(tmp_path)
    assert reaction[2] == pytest.approx((RHO + 100 + 2 * 30) * G, rel=1e-5)


def test_a_spinning_stack_pulls_its_base_with_all_its_mass(tmp_path):
    """About the x axis through the base: each body is pulled out by ``w^2 m`` times its distance (y, z). Of the lower
    block the base's own nodes take half in y, and in z, where the pull grows from nothing at the base, ``1/6``."""
    m = Blocks(2)
    masses = sum(kg * p for kg, p in _masses(m))
    w = 3.0
    m.step.add_load(LoadRotation("spin", (0, 0, 0), (1, 0, 0), angular_velocity=w))
    _, reaction, _ = m.solve(tmp_path)
    blocks = RHO * np.array([0, 2 * 0.5 - 0.25, 0.5 + 1.5 - 1 / 6])
    want = -(w**2) * (masses + blocks) * (0, 1, 1)
    assert reaction == pytest.approx(want, rel=1e-5, abs=1.0)


@pytest.mark.parametrize("on_a_set", [False, True], ids=["whole_model", "on_a_set"])
def test_a_tip_mass_bends_a_u1_cantilever(tmp_path, on_a_set):
    """``rho A g L^4 / (8 E I) + M g L^3 / (3 E I)``: U1 beams take no body force, the mass on them does."""
    length, kg = 4.0, 500.0
    mat = ada.Material("S355", CarbonSteel("S355"))
    bm = ada.Beam("bm", (0, 0, 0), (length, 0, 0), "IPE300", mat, up=(0, 0, 1))
    p = ada.Part("P") / bm
    p.fem = bm.to_fem_obj(0.5, "line")
    (root,) = [n for n in p.fem.nodes if abs(n.x) < 1e-9]
    (tip,) = [n for n in p.fem.nodes if abs(n.x - length) < 1e-9]
    p.fem.add_bc(Bc("fix", p.fem.add_set(FemSet("root", [root], "nset")), [1, 2, 3, 4, 5, 6]))
    mass = p.fem.add_mass(Mass("tip", [tip], kg, mass_id=900, parent=p.fem))
    a = ada.Assembly("A") / p
    step = a.fem.add_step(StepImplicitStatic("s"))
    step.add_field_output(FieldOutput("u_rf", nodal=["U", "RF"]))
    some = p.fem.add_set(FemSet("all", [*p.fem.elements.lines, mass], "elset")) if on_a_set else None
    step.add_load(Load("g", Load.TYPES.GRAVITY, -G, fem_set=some, dof=[0, 0, 1]))
    u, _ = _solve(a, tmp_path)
    prop, ei = bm.section.properties, mat.model.E * bm.section.properties.Iy
    want = -G * (mat.model.rho * prop.Ax * length**4 / 8 + kg * length**3 / 3) / ei
    assert u[tip.id][2] == pytest.approx(want, rel=1e-4)
