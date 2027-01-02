"""Contact in the CalculiX deck: surfaces, interaction property and pair as model data, or refused by name."""

import pytest

import ada
from ada.api.nodes import Node
from ada.fem import (
    Constraint,
    Elem,
    FemSection,
    FemSet,
    Interaction,
    InteractionProperty,
    StepImplicitStatic,
    Surface,
)
from ada.fem.exceptions import IncompatibleElements
from ada.fem.formats import conversion_report
from ada.fem.formats.abaqus.read.lexer import tokenize
from ada.fem.formats.calculix.write.write_constraints import constraint_str
from ada.fem.interactions import ContactTypes
from ada.materials.metals import CarbonSteel

UNIT = [(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (0, 0, 1), (1, 0, 1), (1, 1, 1), (0, 1, 1)]


def _blocks(n: int = 2) -> ada.Assembly:
    """``n`` unit blocks on top of each other, 1 mm apart, each a set ``b<k>``; surface ``top0`` (S2 of block 0) and
    ``low1`` (S1 of block 1)."""
    a = ada.Assembly("a")
    p = ada.Part("P")
    a.add_part(p)
    mat = p.add_material(ada.Material("S355", CarbonSteel("S355")))
    for k in range(n):
        nodes = [
            p.fem.nodes.add(Node((x, y, z + 1.001 * k), 10 * k + i, parent=p.fem))
            for i, (x, y, z) in enumerate(UNIT, start=1)
        ]
        el = p.fem.add_elem(Elem(k + 1, nodes, "HEXAHEDRON", parent=p.fem))
        es = p.fem.add_set(FemSet(f"b{k}", [el], "elset"))
        p.fem.add_section(FemSection(f"s{k}", "solid", es, mat))
    _surface(p, "top0", "b0", 1)
    _surface(p, "low1", "b1", 0)
    return a


def _surface(p, name, elset, face) -> Surface:
    return p.fem.add_surface(Surface(name, "ELEMENT", p.fem.elsets[elset], el_face_index=face))


def _pair(a, name="c", s1="low1", s2="top0", prop=None, **kw) -> Interaction:
    surfaces = a.get_part("P").fem.surfaces
    prop = prop or InteractionProperty(f"ip_{name}")
    return Interaction(name, ContactTypes.SURFACE, surfaces[s1], surfaces[s2], prop, **kw)


def _deck(a, path):
    """The deck's contact keywords with their parameters and data, and the findings about contact."""
    with conversion_report.collect() as report:
        a.to_fem("m", "calculix", scratch_dir=path, overwrite=True, write_input_files_only=True)
    blocks = tokenize((path / "m" / "m.inp").read_text())
    names = [b.keyword for b in blocks]
    contact = [
        (b.keyword, {k: v for k, v in b.params.items()}, [[x.strip() for x in ln.split(",")] for ln in b.data_lines])
        for b in blocks
        if b.keyword in ("SURFACE", "SURFACE INTERACTION", "SURFACE BEHAVIOR", "FRICTION", "CONTACT PAIR")
    ]
    if contact and "STEP" in names:
        assert max(i for i, n in enumerate(names) if n == "CONTACT PAIR") < names.index("STEP")
    return contact, [f for f in report.findings if f.keyword in ("*SURFACE BEHAVIOR", "*CONTACT PAIR", "Interaction")]


@pytest.mark.parametrize("held_by", ["assembly", "part", "step"])
def test_a_contact_pair_is_written_with_its_surfaces_and_property(tmp_path, held_by):
    a = _blocks()
    step = a.fem.add_step(StepImplicitStatic("s"))
    {"assembly": a.fem, "part": a.get_part("P").fem, "step": step}[held_by].add_interaction(
        _pair(a, prop=InteractionProperty("ip", friction=0.3))
    )
    contact, findings = _deck(a, tmp_path)
    assert contact == [
        ("SURFACE", {"NAME": "low1", "TYPE": "ELEMENT"}, [["b1", "S1"]]),
        ("SURFACE", {"NAME": "top0", "TYPE": "ELEMENT"}, [["b0", "S2"]]),
        ("SURFACE INTERACTION", {"NAME": "ip"}, []),
        ("SURFACE BEHAVIOR", {"PRESSURE-OVERCLOSURE": "LINEAR"}, [["1.0500000000000E+13"]]),  # 50 E
        ("FRICTION", {}, [["3.0000000000000E-01", "1.0500000000000E+11"]]),
        ("CONTACT PAIR", {"INTERACTION": "ip", "TYPE": "SURFACE TO SURFACE"}, [["low1", "top0"]]),
    ]
    (finding,) = findings
    assert finding.kind == "approximated" and finding.details["slope"] == 50 * 2.1e11


def test_no_friction_has_no_card_and_a_table_is_written_as_given(tmp_path):
    a = _blocks()
    prop = InteractionProperty("ip", pressure_overclosure="TABULAR", tabular=[(0.0, 0.0), (1e6, 1e-5)])
    a.fem.add_interaction(_pair(a, prop=prop, metadata=dict(adjust=1e-3)))
    a.fem.add_step(StepImplicitStatic("s"))
    contact, (finding,) = _deck(a, tmp_path)
    by_keyword = {k: (params, data) for k, params, data in contact}
    assert "FRICTION" not in by_keyword
    params, rows = by_keyword["SURFACE BEHAVIOR"]
    assert params == {"PRESSURE-OVERCLOSURE": "TABULAR"}
    assert [[float(x) for x in row] for row in rows] == [[0, 0], [1e6, 1e-5]]
    assert float(by_keyword["CONTACT PAIR"][0]["ADJUST"]) == 1e-3
    assert finding.kind == "note"


def test_pairs_that_share_a_surface_and_a_property_write_them_once(tmp_path):
    a = _blocks(3)
    p = a.get_part("P")
    _surface(p, "top1", "b1", 1)
    _surface(p, "low2", "b2", 0)
    prop = a.fem.add_interaction_property(InteractionProperty("ip"))
    a.fem.add_interaction(_pair(a, "c1", prop=prop))
    a.fem.add_interaction(_pair(a, "c2", "low2", "top1", prop=prop))
    a.fem.add_interaction(_pair(a, "c3", "low2", "top0", prop=prop))
    a.fem.add_step(StepImplicitStatic("s"))
    contact, _ = _deck(a, tmp_path)
    keywords = [k for k, *_ in contact]
    assert (keywords.count("SURFACE"), keywords.count("SURFACE INTERACTION"), keywords.count("CONTACT PAIR")) == (
        4,
        1,
        3,
    )


def test_two_properties_of_one_name_are_refused(tmp_path):
    a = _blocks()
    a.fem.add_interaction(_pair(a, "c1", prop=InteractionProperty("ip", friction=0.1)))
    a.get_part("P").fem.add_interaction(_pair(a, "c2", "top0", "low1", prop=InteractionProperty("IP", friction=0.2)))
    a.fem.add_step(StepImplicitStatic("s"))
    with pytest.raises(ValueError, match="two different contact properties are named 'IP'"):
        _deck(a, tmp_path)


def _general(a):
    return Interaction("c", ContactTypes.GENERAL, None, None, InteractionProperty("ip"))


def _on_nodes(a):
    fem = a.get_part("P").fem
    nodes = fem.add_set(FemSet("n", list(fem.nodes)[:4], "nset"))
    fem.add_surface(Surface("nodal", "NODE", nodes, 1.0))
    return _pair(a, s1="nodal")


@pytest.mark.parametrize("make, match", [(_general, "GENERAL"), (_on_nodes, '"nodal" is made of nodes')])
def test_contact_without_a_calculix_form_is_refused_in_an_analysis_and_reported_in_a_model(tmp_path, make, match):
    a = _blocks()
    a.fem.add_interaction(make(a))
    contact, (finding,) = _deck(a, tmp_path / "model")
    assert contact == [] and (finding.kind, finding.subject) == ("omitted", "c")
    a.fem.add_step(StepImplicitStatic("s"))
    with pytest.raises(IncompatibleElements, match=match):
        _deck(a, tmp_path / "analysis")


def test_contact_that_begins_in_a_later_step_is_refused(tmp_path):
    a = _blocks()
    a.fem.add_step(StepImplicitStatic("one"))
    a.fem.add_step(StepImplicitStatic("two")).add_interaction(_pair(a))
    with pytest.raises(IncompatibleElements, match='"c" begins in step "two"'):
        _deck(a, tmp_path)


def test_a_solid_surface_without_a_face_is_its_free_faces(tmp_path):
    a = _blocks()
    _surface(a.get_part("P"), "all0", "b0", "")
    a.fem.add_interaction(_pair(a, s2="all0"))
    a.fem.add_step(StepImplicitStatic("s"))
    contact, _ = _deck(a, tmp_path)
    assert contact[1] == ("SURFACE", {"NAME": "all0", "TYPE": "ELEMENT"}, [["1", f"S{i}"] for i in range(1, 7)])


def test_what_a_pair_asks_for_beyond_calculix_is_reported(tmp_path):
    a = _blocks()
    a.fem.add_interaction(_pair(a, constraint="KINEMATIC", metadata=dict(geometric_correction="smooth1")))
    a.fem.add_step(StepImplicitStatic("s"))
    _, findings = _deck(a, tmp_path)
    assert sorted(f.kind for f in findings if f.keyword == "*CONTACT PAIR") == ["approximated", "omitted"]


@pytest.mark.parametrize("dofs", [[4, 5, 6], [(4, 6)], [5]])
def test_a_coupling_of_rotations_only_is_refused(dofs):
    a = _blocks()
    fem = a.get_part("P").fem
    n = list(fem.nodes)
    con = Constraint(
        "cpl", "coupling", FemSet("m", n[:1], "nset", parent=fem), FemSet("s", n[1:], "nset", parent=fem), dofs
    )
    with pytest.raises(IncompatibleElements, match='"cpl" couples rotations only'):
        constraint_str(con)
