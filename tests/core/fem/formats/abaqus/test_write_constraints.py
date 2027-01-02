"""Constraints in the Abaqus deck: every slave of an MPC, a tie's surfaces by instance, each node surface once."""

import pytest

import ada
from ada.api.nodes import Node
from ada.fem import Constraint, FemSet, Surface
from ada.fem.formats.abaqus.read.lexer import iter_keywords
from ada.fem.formats.abaqus.write.write_constraints import (
    constraint_str,
    constraints_str,
)
from ada.fem.formats.abaqus.write.writer import to_fem as write_abaqus


def _part(name: str, n: int = 4) -> tuple[ada.Part, list[Node]]:
    p = ada.Part(name)
    return p, [p.fem.nodes.add(Node((i, 0, 0), i, parent=p.fem)) for i in range(1, n + 1)]


def _set(part, name, nodes) -> FemSet:
    return part.fem.add_set(FemSet(name, nodes, "nset"))


def _mpc(part, master, slave) -> Constraint:
    con = Constraint("c", "mpc", _set(part, "m", master), _set(part, "s", slave), mpc_type="BEAM")
    return part.fem.add_constraint(con)


def _rows(text: str, keyword: str) -> list[list[str]]:
    return [[x.strip() for x in line.split(",")] for b in iter_keywords(text, keyword) for line in b.data_lines]


def _assembly(*parts) -> ada.Assembly:
    a = ada.Assembly("a")
    for p in parts:
        a.add_part(p)
    return a


def test_one_master_is_written_with_every_slave_and_the_slave_first():
    """Abaqus eliminates the first node of a line, each node once."""
    p, n = _part("p")
    text = constraint_str(_mpc(p, n[:1], n[1:]), False)
    assert _rows(text, "MPC") == [["BEAM", "2", "1"], ["BEAM", "3", "1"], ["BEAM", "4", "1"]]


def test_pairs_of_nodes_are_written_as_pairs():
    p, n = _part("p")
    assert _rows(constraint_str(_mpc(p, n[:2], n[2:]), False), "MPC") == [["BEAM", "1", "3"], ["BEAM", "2", "4"]]


@pytest.mark.parametrize("masters, slaves", [(2, 1), (1, 0), (0, 1), (3, 1)])
def test_lengths_that_pair_no_nodes_are_refused(masters, slaves):
    p, n = _part("p")
    con = _mpc(p, n[:masters], n[masters : masters + slaves])
    with pytest.raises(ValueError, match=f"'c' has {masters} master and {slaves} slave nodes"):
        constraint_str(con, False)


def test_every_slave_of_an_assembly_level_mpc_reads_back(tmp_path):
    (pa, na), (pb, nb) = _part("A"), _part("B")
    a = _assembly(pa, pb)
    a.fem.add_constraint(Constraint("c", "mpc", _set(pa, "m", na[:1]), _set(pb, "s", nb), mpc_type="BEAM"))
    write_abaqus(a, "m", tmp_path)
    con = ada.from_fem(tmp_path / "m.inp", "abaqus").fem.constraints["c"]
    pairs = {((x.parent.instance_name, x.id), (y.parent.instance_name, y.id)) for x, y in zip(con.m_set, con.s_set)}
    assert pairs == {(("B-1", i), ("A-1", 1)) for i in (1, 2, 3, 4)}


def test_an_assembly_level_tie_names_its_surfaces_by_instance(tmp_path):
    (pa, na), (pb, nb) = _part("A"), _part("B")
    a = _assembly(pa, pb)
    sa = pa.fem.add_surface(Surface("sa", "NODE", _set(pa, "na", na), 1.0))
    sb = pb.fem.add_surface(Surface("sb", "NODE", _set(pb, "nb", nb), 1.0))
    a.fem.add_constraint(Constraint("t", "tie", sa, sb))
    write_abaqus(a, "m", tmp_path)
    assert _rows((tmp_path / "m.inp").read_text(), "TIE") == [["B-1.sb", "A-1.sa"]]
    back = ada.from_fem(tmp_path / "m.inp", "abaqus")
    tie = back.fem.constraints["t"]
    assert (tie.m_set.parent.instance_name, tie.m_set.name) == ("A-1", "sa")
    assert (tie.s_set.parent.instance_name, tie.s_set.name) == ("B-1", "sb")


def test_a_tie_within_a_part_or_on_the_assemblys_own_surfaces_keeps_the_bare_names():
    p, n = _part("p")
    a = _assembly(p)
    for fem, at_assembly in ((p.fem, False), (a.fem, True)):
        ms, ss = (
            fem.add_surface(Surface(name, "NODE", fem.add_set(FemSet(f"{name}_n", nodes, "nset")), 1.0))
            for name, nodes in (("ms", n[:2]), ("ss", n[2:]))
        )
        con = fem.add_constraint(Constraint("t", "tie", ms, ss))
        assert _rows(constraint_str(con, at_assembly), "TIE") == [["ss", "ms"]]


def _coupling(fem, name, ref, slave) -> Constraint:
    return fem.add_constraint(Constraint(name, "coupling", ref, slave, [1, 2, 3]))


def _surfaces(text: str) -> dict[str, list[list[str]]]:
    blocks = list(iter_keywords(text, "SURFACE"))
    names = [b.params["NAME"].lower() for b in blocks]
    assert len(set(names)) == len(names), f"a surface is written twice: {names}"
    return {b.params["NAME"]: [line.strip() for line in b.data_lines] for b in blocks}


def _coupled(text: str) -> list[str]:
    return [b.params["SURFACE"] for b in iter_keywords(text, "COUPLING")]


def test_two_couplings_on_one_node_set_share_one_surface(tmp_path):
    p, n = _part("p")
    slave = _set(p, "slave", n[2:])
    _coupling(p.fem, "c1", _set(p, "r1", n[:1]), slave)
    _coupling(p.fem, "c2", _set(p, "r2", n[1:2]), slave)
    text = constraints_str(p.fem, False)
    assert _surfaces(text) == {"slave": ["slave"]}
    assert _coupled(text) == ["slave", "slave"]
    write_abaqus(_assembly(p), "m", tmp_path)
    (back,) = ada.from_fem(tmp_path / "m.inp", "abaqus").get_all_subparts()
    assert {k: [x.id for x in c.s_set.fem_set] for k, c in back.fem.constraints.items()} == {"c1": [3, 4], "c2": [3, 4]}


def test_couplings_on_two_parts_sets_of_one_name_have_a_surface_each():
    (pa, na), (pb, nb) = _part("A"), _part("B")
    a = _assembly(pa, pb)
    for p, n in ((pa, na), (pb, nb)):
        _coupling(a.fem, f"c{p.name}", _set(p, "ref", n[:1]), _set(p, "slave", n[1:]))
    text = constraints_str(a.fem, True)
    assert _surfaces(text) == {"slave": ["A-1.slave"], "cB_surf": ["B-1.slave"]}
    assert _coupled(text) == ["slave", "cB_surf"]


def test_a_coupling_surface_does_not_take_the_name_of_one_the_assembly_has():
    p, n = _part("p")
    a = _assembly(p)
    a.fem.add_surface(Surface("slave", "NODE", a.fem.add_set(FemSet("other", n[:1], "nset")), 1.0))
    _coupling(a.fem, "c", _set(p, "ref", n[:1]), _set(p, "slave", n[1:]))
    assert _surfaces(constraints_str(a.fem, True)) == {"c_surf": ["p-1.slave"]}


def test_writing_a_coupling_leaves_the_set_as_it_is():
    p, n = _part("p")
    slave = _set(p, "slave", n[1:])
    _coupling(p.fem, "c", _set(p, "ref", n[:1]), slave)
    before = list(slave.refs)
    constraints_str(p.fem, False)
    assert slave.refs == before
