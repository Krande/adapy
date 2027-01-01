"""A concept line load on beams meshed with three-node elements: the force and moment of a two-node mesh.

Only two-node elements were looked for under the load, so on a three-node mesh it became no load, or went to the edge
of a plate along the beam, where a part that ends inside an element edge was left out. By hand, a 4 m beam from the
origin, load down, moment about the origin: 1000 N/m gives 4000 N and 4000 * 2 = 8000 Nm; 1000 N/m over 1.3..2.9 m
1600 N and 1600 * 2.1 = 3360 Nm; 1000 to 3000 N/m 8000 N and 4^2 (1000 + 2 * 3000) / 6 = 56000/3 Nm.
"""

from __future__ import annotations

import re

import numpy as np
import pytest

import ada
from ada.fem import Elem, LoadLine
from ada.fem.concept.loads import LoadConceptCase, LoadConceptLine
from ada.fem.concept.loads_to_fem import add_load_concepts_to_fem
from ada.fem.formats import conversion_report
from ada.fem.meshing import GmshOptions
from ada.fem.shapes.definitions import LineShapes

CASES = {
    "uniform": (0.0, 4.0, 1000.0, 1000.0, 4000.0, 8000.0),
    "partial": (1.3, 2.9, 1000.0, 1000.0, 1600.0, 3360.0),
    "varying": (0.0, 4.0, 1000.0, 3000.0, 8000.0, 56000.0 / 3),
}


def _add_load(p: ada.Part, case: str, reverse: bool = False) -> None:
    x1, x2, q1, q2, _, _ = CASES[case]
    ends = [((x1, 0, 0), (0, 0, -q1)), ((x2, 0, 0), (0, 0, -q2))]
    (start, qa), (end, qb) = reversed(ends) if reverse else ends
    line = LoadConceptLine("line", start, end, qa, qb)
    p.concept_fem.loads.add_load_case(LoadConceptCase("LC", [line], fem_loadcase_number=1))


def _meshed(case: str, order: int, plate: bool, reverse: bool = False):
    objects = [ada.Beam("bm", (0, 0, 0), (4, 0, 0), "IPE300")]
    if plate:
        objects.append(ada.Plate.from_3d_points("pl", [(0, 0, 0), (4, 0, 0), (4, 1, 0), (0, 1, 0)], 0.01))
    p = ada.Part("p") / objects
    a = ada.Assembly("a") / p
    _add_load(p, case, reverse)
    with conversion_report.collect() as report:
        p.fem = p.to_fem_obj(0.5, "line", options=GmshOptions(Mesh_ElementOrder=order))
    return a, p, report


@pytest.mark.parametrize("reverse", [False, True], ids=["along", "against"])
@pytest.mark.parametrize("plate", [False, True], ids=["beam", "beam on a plate edge"])
@pytest.mark.parametrize("order", [1, 2], ids=["two-node", "three-node"])
@pytest.mark.parametrize("case", CASES)
def test_force_and_moment(case, order, plate, reverse):
    _, p, report = _meshed(case, order, plate, reverse)
    *_, force, moment = CASES[case]
    (load,) = p.fem.steps[0].load_cases["LC"].loads
    shape = LineShapes.LINE if order == 1 else LineShapes.LINE3
    assert len(load.segments) > 2 and {s.elem.type for s in load.segments} == {shape}, "the beam's, not the plate's"
    assert load.resultant() == pytest.approx([0, 0, -force], rel=1e-9)
    assert sum(s.moment() for s in load.segments) == pytest.approx([0, moment, 0], rel=1e-9)
    nodal = LoadLine.summed_nodal_loads(load.segments)
    assert sum(f[2] for _, f in nodal) == pytest.approx(-force, rel=1e-9)
    assert sum(-n.p[0] * f[2] for n, f in nodal) == pytest.approx(moment, rel=1e-9)
    assert not report.of_kind("omitted"), report.summary()


@pytest.mark.parametrize("case", ["partial", "varying"])
def test_the_abaqus_deck_carries_it(case, tmp_path):
    """The records summed: ``*Dload PZ`` per length of a 0.5 m element, ``*Cload`` in direction 3 as it is."""
    a, _, _ = _meshed(case, 2, plate=False)
    a.to_fem("deck", "abaqus", scratch_dir=tmp_path, overwrite=True)
    deck = "\n".join(f.read_text() for f in tmp_path.rglob("*.inp"))
    spread = [0.5 * float(q) for q in re.findall(r"(?m)^\S+\.\d+, *PZ, *(\S+)$", deck)]
    point = [float(f) for f in re.findall(r"(?m)^ *\S+\.\d+, *3, *(\S+)$", deck)]
    assert sum(spread) + sum(point) == pytest.approx(-CASES[case][4], rel=1e-6)


def test_an_element_bent_off_the_line_takes_none_of_it_and_is_named():
    """Two 2 m elements; the second one's middle node is 0.1 m off. 2000 N on the first, 2 m reported not covered."""
    p = ada.Part("p")
    fem = p.fem
    points = [(0, 0, 0), (1, 0, 0), (2, 0, 0), (3, 0.1, 0), (4, 0, 0)]
    nodes = [fem.nodes.add(ada.Node(x, i)) for i, x in enumerate(points, start=1)]
    fem.add_elem(Elem(1, nodes[:3], "LINE3", parent=fem))
    fem.add_elem(Elem(2, nodes[2:], "LINE3", parent=fem))
    _add_load(p, "uniform")
    with conversion_report.collect() as report:
        add_load_concepts_to_fem(p, fem)
    (load,) = fem.steps[0].load_cases["LC"].loads
    assert load.resultant() == pytest.approx(np.array([0, 0, -2000.0]))
    (finding,) = report.of_kind("omitted")
    assert finding.details["not_covered"] == pytest.approx(2.0)
    assert finding.details["elements_with_middle_node_not_halfway"] == [2]
