"""Members that share one section and material, and elements added one at a time: no walk of all the earlier ones."""

import pytest

import ada
from ada import Node
from ada.fem import Elem


@pytest.mark.parametrize("kind", ["beam", "plate"])
def test_adding_the_object_a_container_holds_leaves_its_refs_alone(kind):
    sec, mat = ada.Section("IPE300", from_str="IPE300"), ada.Material("S355")
    part = ada.Part("P")
    members = []
    for i in range(20):
        if kind == "beam":
            members.append(part.add_beam(ada.Beam(f"m{i}", (i, 0, 0), (i, 0, 3), sec, mat)))
        else:
            members.append(part.add_plate(ada.Plate(f"m{i}", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.01, mat=mat)))

    held = [part.materials[0]] + ([part.sections[0]] if kind == "beam" else [])
    assert len(part.materials) == 1 and held[0] is mat
    for shared in held:
        assert [r.name for r in shared.refs] == [m.name for m in members]


def test_an_equal_but_other_section_is_still_merged():
    part = ada.Part("P")
    for i in range(3):
        part.add_beam(ada.Beam(f"b{i}", (i, 0, 0), (i, 0, 3), ada.Section("IPE300", from_str="IPE300"), "S355"))
    assert len(part.sections) == 1
    assert len(part.sections[0].refs) == 3
    assert all(bm.section is part.sections[0] for bm in part.beams)


def test_elements_added_one_at_a_time_are_grouped_when_asked_for():
    fem = ada.Part("P").fem
    nodes = [fem.nodes.add(Node((i, 0, 0), i + 1)) for i in range(5)]
    for i in range(3):
        fem.add_elem(Elem(i + 1, nodes[i : i + 2], "LINE"))
    assert [len(v) for v in fem.elements.by_types().values()] == [3]
    fem.add_elem(Elem(4, nodes[1:4], "TRIANGLE"))
    assert sorted(len(v) for v in fem.elements.by_types().values()) == [1, 3]
