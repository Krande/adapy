"""A line load on a three-node beam element, whose nodes are listed end, middle, end.

The second node was taken as the far end: 1000 N/m over a 4 m element gave 2000 N, on the first two nodes. By hand,
about the first node, for ``q`` down and ``L`` = 4: uniform 1000 N/m, 4000 N at 2 m: 8000 Nm; 1000 -> 3000 N/m,
8000 N and ``L^2 (q_a + 2 q_b) / 6`` = 56000/3 Nm; 1000 N/m over 1 m..2.5 m, 1500 N at 1.75 m: 2625 Nm.
"""

from __future__ import annotations

import re

import pytest

import ada
from ada.fem import (
    Bc,
    Elem,
    FemSection,
    FemSet,
    LineLoadSegment,
    LoadLine,
    StepImplicitStatic,
)
from ada.fem.formats import conversion_report

CASES = {
    "uniform": ((1000.0, 1000.0, 0.0, 0.0), 4000.0, 8000.0),
    "varying": ((1000.0, 3000.0, 0.0, 0.0), 8000.0, 56000.0 / 3),
    "partial": ((1000.0, 1000.0, 1.0, 1.5), 1500.0, 2625.0),
}


def _elem(kind: str, middle=(2, 0, 0)) -> Elem:
    first, mid, last = (ada.Node(p, i) for i, p in enumerate([(0, 0, 0), middle, (4, 0, 0)], start=1))
    return Elem(1, [first, mid, last] if kind == "LINE3" else [first, last], kind)


def _segment(el: Elem, case: str) -> LineLoadSegment:
    q1, q2, l1, l2 = CASES[case][0]
    return LineLoadSegment(el, (0, 0, -q1), (0, 0, -q2), l1, l2)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("kind", ["LINE", "LINE3"])
def test_resultant_and_moment(kind, case):
    _, force, moment = CASES[case]
    seg = _segment(_elem(kind), case)
    assert seg.resultant() == pytest.approx([0, 0, -force], rel=1e-12)
    assert seg.moment() == pytest.approx([0, moment, 0], rel=1e-12)
    pairs = LoadLine.nodal_loads(seg)
    assert [n.id for n, _ in pairs] == ([1, 3] if kind == "LINE" else [1, 2, 3])
    assert sum(f[2] for _, f in pairs) == pytest.approx(-force, rel=1e-12)
    assert sum(-n.p[0] * f[2] for n, f in pairs) == pytest.approx(moment, rel=1e-12)


def test_the_node_forces_follow_the_quadratic_shape_functions():
    """Uniform: 1/6, 2/3, 1/6 of 4000 N. Linear: ``L q_a / 6``, ``L (q_a + q_b) / 3``, ``L q_b / 6``."""
    uniform = [f[2] for _, f in LoadLine.nodal_loads(_segment(_elem("LINE3"), "uniform"))]
    assert uniform == pytest.approx([-4000 / 6, -4000 * 2 / 3, -4000 / 6], rel=1e-12)
    varying = [f[2] for _, f in LoadLine.nodal_loads(_segment(_elem("LINE3"), "varying"))]
    assert varying == pytest.approx([-4000 / 6, -16000 / 3, -2000], rel=1e-12)


def test_end_moments_are_refused_on_a_three_node_beam_and_its_forces_taken_instead():
    seg = _segment(_elem("LINE3"), "uniform")
    with pytest.raises(ValueError, match="element 1: .* two-node beam, and it has a middle node"):
        LoadLine.hermite_nodal_loads(seg)
    summed = LoadLine.summed_beam_nodal_loads([seg], lambda el: True)
    assert [n.id for n, _ in summed] == [1, 2, 3]
    assert sum(f for _, f in summed) == pytest.approx([0, 0, -4000, 0, 0, 0])
    # q L / 2 and q L^2 / 12 at the ends of the two-node beam, as before
    (_, a), (_, b) = LoadLine.summed_beam_nodal_loads([_segment(_elem("LINE"), "uniform")], lambda el: True)
    assert a == pytest.approx([0, 0, -2000, 0, 4000 / 3, 0])
    assert b == pytest.approx([0, 0, -2000, 0, -4000 / 3, 0])


def test_a_beam_whose_middle_node_is_not_halfway_is_refused():
    with pytest.raises(ValueError, match="beam element 1: its middle node 2 is 0.1 from halfway"):
        LoadLine.nodal_loads(_segment(_elem("LINE3", middle=(2, 0.1, 0)), "uniform"))


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("fmt", ["abaqus", "calculix", "code_aster"])
def test_the_deck_s_node_forces_sum_to_the_load(fmt, case, tmp_path):
    """Abaqus takes a uniform load as its own ``*Dload`` (the element spreads it); everything else is node forces.
    Code_Aster's deck refuses three-node beams, so its load command is read by itself."""
    p = ada.Part("p")
    a = ada.Assembly("a") / p
    fem = p.fem
    nodes = [fem.nodes.add(ada.Node((x, 0, 0), i)) for i, x in enumerate((0, 2, 4), start=1)]
    el = fem.add_elem(Elem(1, nodes, "LINE3", parent=fem))
    elset = fem.add_set(FemSet("beams", [el], "elset"))
    fem.add_section(
        FemSection(
            "sec", "line", elset, ada.Material("steel"), ada.Section("box", from_str="BG200x200x10x10"), (0, 0, 1)
        )
    )
    fem.add_bc(Bc("fix", fem.add_set(FemSet("held", nodes[:1], "nset")), [1, 2, 3, 4, 5, 6]))
    load = LoadLine("ll", [_segment(el, case)])
    _, force, moment = CASES[case]

    with conversion_report.collect() as report:
        if fmt == "code_aster":
            from ada.fem.formats.code_aster.write.write_loads import (
                _line_load_groups,
                line_load_str,
            )

            elsets, nsets = _line_load_groups(load)
            text = line_load_str(load)
            if case == "uniform":  # FORCE_POUTRE: a force per length on the whole element
                assert re.findall(r"FZ=([-.\deE]+)", text) == ["-1000.0"] and not nsets
                assert [e.id for e in elsets[0][1]] == [1]
                return
            value = {g: float(v) for g, v in re.findall(r"GROUP_NO='(\w+)'.*?FZ=([-.\deE+]+)", text)}
            forces = [(n.p[0], value[name]) for name, members, _ in nsets for n in members]
        else:
            a.fem.add_step(StepImplicitStatic("s1")).add_load(load)
            a.to_fem("deck", fmt, scratch_dir=tmp_path, overwrite=True)
            deck = "\n".join(f.read_text() for f in tmp_path.rglob("*.inp"))
            if fmt == "abaqus" and case == "uniform":
                assert re.findall(r"(?m)^\S+\.1, *PZ, *(\S+)", deck) == ["-1000.0"]
                return
            rows = re.findall(r"(?m)^ *(?:\S+\.)?(\d+), *3, *(-?[.\d]+(?:[eE][-+]?\d+)?) *$", deck)
            forces = [(nodes[int(n) - 1].p[0], float(v)) for n, v in rows]
    assert len(forces) == 3
    assert sum(f for _, f in forces) == pytest.approx(-force, rel=1e-6)
    assert sum(-x * f for x, f in forces) == pytest.approx(moment, rel=1e-6)
    assert [f.keyword for f in report.findings].count("LoadLine") == 1, "written as node forces, and said so"
