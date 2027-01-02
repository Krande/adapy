"""The element set of a whole-model body force in the CalculiX deck: gravity, and a rotating frame."""

import pytest

import ada
from ada.api.nodes import Node
from ada.fem import (
    Elem,
    FemSection,
    FemSet,
    Load,
    LoadGravity,
    LoadRotation,
    Mass,
    StepImplicitStatic,
)
from ada.fem.exceptions.model_definition import UnsupportedLoadType
from ada.fem.formats.abaqus.read.lexer import iter_keywords
from ada.materials.metals import CarbonSteel

from .test_write_contact import UNIT


def _block(*loads) -> ada.Assembly:
    """One unit block, element 1 in set ``block``, and a static step with ``loads``."""
    a = ada.Assembly("a")
    p = ada.Part("P")
    a.add_part(p)
    mat = p.add_material(ada.Material("S355", CarbonSteel("S355")))
    nodes = [p.fem.nodes.add(Node(xyz, i, parent=p.fem)) for i, xyz in enumerate(UNIT, start=1)]
    el = p.fem.add_elem(Elem(1, nodes, "HEXAHEDRON", parent=p.fem))
    p.fem.add_section(FemSection("s", "solid", p.fem.add_set(FemSet("block", [el], "elset")), mat))
    step = a.fem.add_step(StepImplicitStatic("s"))
    for load in loads:
        step.add_load(load)
    return a


def _deck(a, path) -> tuple[dict[str, list[int]], list[list[str]]]:
    """The element sets by name, and the *DLOAD data lines."""
    a.to_fem("m", "calculix", scratch_dir=path, overwrite=True, write_input_files_only=True)
    text = (path / "m" / "m.inp").read_text()
    elsets = {
        b.params["ELSET"]: [int(x) for ln in b.data_lines for x in ln.split(",") if x.strip()]
        for b in iter_keywords(text, "ELSET")
    }
    return elsets, [[x.strip() for x in ln.split(",")] for b in iter_keywords(text, "DLOAD") for ln in b.data_lines]


def test_a_rotation_of_the_whole_model_names_a_set_of_its_elements(tmp_path):
    elsets, (row,) = _deck(_block(LoadRotation("r", (1, 0, 0), (0, 0, 2), angular_velocity=3.0)), tmp_path)
    assert elsets["ADA_GRAV"] == [1]
    assert row[:2] == ["ADA_GRAV", "CENTRIF"]
    assert [float(x) for x in row[2:]] == [9.0, 1.0, 0.0, 0.0, 0.0, 0.0, 1.0]  # w^2, a point on the axis, its direction


def test_a_rotation_of_a_set_names_that_set_and_adds_none(tmp_path):
    load = LoadRotation("r", (0, 0, 0), (0, 0, 1), angular_velocity=3.0)
    a = _block(load)
    load.fem_set = a.get_part("P").fem.elsets["block"]
    elsets, (row,) = _deck(a, tmp_path)
    assert "ADA_GRAV" not in elsets and row[:2] == ["block", "CENTRIF"]


def test_gravity_and_rotation_share_the_set(tmp_path):
    a = _block(LoadGravity("g"), LoadRotation("r", (0, 0, 0), (0, 0, 1), angular_velocity=3.0))
    elsets, rows = _deck(a, tmp_path)
    assert elsets["ADA_GRAV"] == [1]
    assert [row[:2] for row in rows] == [["ADA_GRAV", "GRAV"], ["ADA_GRAV", "CENTRIF"]]


def test_a_rotation_with_nothing_to_act_on_is_refused(tmp_path):
    a = _block(LoadRotation("r", (0, 0, 0), (0, 0, 1), angular_velocity=3.0))
    fem = a.get_part("P").fem
    fem.elements.remove(list(fem.elements))
    fem.sections.sections.clear()
    fem.sets.remove(fem.elsets["block"])
    with pytest.raises(UnsupportedLoadType, match="'r' has no element to act on"):
        _deck(a, tmp_path)


def _with_masses(a) -> ada.Assembly:
    """A mass on node 5, one on nodes 6 and 7, and one of the assembly's on node 8."""
    fem = a.get_part("P").fem
    n = fem.nodes.from_id
    fem.add_mass(Mass("one", [n(5)], 10.0, mass_id=20, parent=fem))
    fem.add_mass(Mass("two", [n(6), n(7)], 3.0, mass_id=21, parent=fem))
    a.fem.add_mass(Mass("top", [n(8)], 5.0, mass_id=22, parent=a.fem))
    return a


@pytest.mark.parametrize(
    "load",
    [
        LoadGravity("g"),
        Load("g", Load.TYPES.ACC, 2.0, dof=[None, None, 1]),
        LoadRotation("r", (0, 0, 0), (0, 0, 1), angular_velocity=3.0),
    ],
    ids=["gravity", "acceleration", "rotation"],
)
def test_the_set_holds_every_mass_element_once(tmp_path, load):
    elsets, (row,) = _deck(_with_masses(_block(load)), tmp_path)
    assert elsets["ADA_GRAV"] == [1, 20, 21, 22, 23]  # 23: the second node of mass 21
    assert row[0] == "ADA_GRAV"


def test_a_load_on_a_set_names_the_elements_of_a_mass_the_set_does_not(tmp_path):
    load = Load("g", Load.TYPES.GRAVITY, -9.81, dof=[0, 0, 1])
    a = _with_masses(_block(load))
    fem = a.get_part("P").fem
    load.fem_set = fem.add_set(FemSet("some", [fem.elements.from_id(i) for i in (1, 21)], "elset"))
    elsets, rows = _deck(a, tmp_path)
    assert elsets["some"] == [1, 21]
    assert [row[:2] for row in rows] == [["some", "GRAV"], ["23", "GRAV"]]


@pytest.mark.parametrize("on", ["model", "mass", "beams_and_mass"])
def test_beside_u1_beams_a_mass_weighs_as_a_nodal_load(tmp_path, on):
    """ccx takes no body force at all in a model with U1 beams."""
    a = ada.Assembly("a")
    p = ada.Part("P")
    a.add_part(p)
    fem = p.fem
    nodes = [fem.nodes.add(Node((i, 0, 0), i + 1, parent=fem)) for i in range(2)]
    beam = fem.add_elem(Elem(1, nodes, "LINE", parent=fem))
    mat = p.add_material(ada.Material("S355", CarbonSteel("S355")))
    section = ada.Section("IPE300", from_str="IPE300")
    fem.add_section(FemSection("s", "line", fem.add_set(FemSet("beam", [beam], "elset")), mat, section, (0, 1, 0)))
    mass = fem.add_mass(Mass("m", [nodes[1]], 1000.0, mass_id=2, parent=fem))
    members = {"model": None, "mass": [mass], "beams_and_mass": [beam, mass]}[on]
    fem_set = None if members is None else fem.add_set(FemSet("some", members, "elset"))
    step = a.fem.add_step(StepImplicitStatic("s"))
    step.add_load(Load("g", Load.TYPES.GRAVITY, -10.0, fem_set=fem_set, dof=[0, 0, 1]))
    elsets, rows = _deck(a, tmp_path)
    assert "ADA_GRAV" not in elsets and rows == []
    text = (tmp_path / "m" / "m.inp").read_text()
    fz = {}
    for block in iter_keywords(text, "CLOAD"):
        for node, dof, value in (ln.split(",") for ln in block.data_lines):
            if int(dof) == 3:
                fz[int(node)] = float(value)
    half = mat.model.rho * section.properties.Ax * 10.0 / 2 if on != "mass" else 0.0
    assert fz == {n: pytest.approx(-f) for n, f in ((1, half), (2, half + 1e4)) if f}
