"""Node and element sets in the Abaqus and the CalculiX deck: every member once, in any order of the parts."""

import pytest

import ada
from ada.api.nodes import Node
from ada.fem import Elem, FemSet
from ada.fem.formats.abaqus.read.lexer import iter_keywords
from ada.fem.formats.abaqus.write.write_sets import aba_set_str
from ada.fem.formats.abaqus.write.writer import to_fem as write_abaqus
from ada.fem.formats.calculix.write.writer import gen_set_str


def _nodes(part, n, start=1):
    return [part.fem.nodes.add(Node((i, 0, 0), i, parent=part.fem)) for i in range(start, start + n)]


def _two_parts(start_b=1):
    a = ada.Assembly("a")
    parts = [ada.Part("A"), ada.Part("B")]
    for p in parts:
        a.add_part(p)
    return a, parts, [_nodes(parts[0], 3), _nodes(parts[1], 3, start_b)]


def _written(text: str, keyword: str) -> list[tuple[str | None, int]]:
    return [
        (block.params.get("INSTANCE"), int(x))
        for block in iter_keywords(text, keyword)
        for line in block.data_lines
        for x in line.split(",")
        if x.strip()
    ]


@pytest.mark.parametrize("order", [(0, 1, 0, 1, 0, 1), (0, 0, 0, 1, 1, 1), (1, 0, 0, 1, 1, 0)])
def test_abaqus_writes_every_member_of_a_set_over_two_parts(order):
    a, parts, nodes = _two_parts()
    left = [list(nodes[0]), list(nodes[1])]
    members = [left[i].pop(0) for i in order]
    fs = a.fem.add_set(FemSet("mix", members, "nset"))
    written = _written(aba_set_str(fs, True), "NSET")
    assert sorted(written) == sorted((m.parent.instance_name, m.id) for m in members)


def test_abaqus_writes_an_element_set_over_two_parts():
    a, parts, nodes = _two_parts()
    els = [
        [p.fem.add_elem(Elem(i, n[i - 1 : i + 1], "LINE", parent=p.fem)) for i in (1, 2)] for p, n in zip(parts, nodes)
    ]
    members = [els[0][0], els[1][0], els[0][1], els[1][1]]
    fs = a.fem.add_set(FemSet("mix", members, "elset"))
    written = _written(aba_set_str(fs, True), "ELSET")
    assert sorted(written) == sorted((m.parent.instance_name, m.id) for m in members)


def test_an_alternating_set_reads_back_whole(tmp_path):
    a, _, (na, nb) = _two_parts()
    a.fem.add_set(FemSet("mix", [na[0], nb[0], na[1], nb[1], na[2]], "nset"))
    write_abaqus(a, "m", tmp_path)
    back = ada.from_fem(tmp_path / "m.inp", "abaqus")
    members = back.fem.nsets["mix"].members
    assert sorted((m.parent.instance_name, m.id) for m in members) == sorted(
        [(na[0].parent.instance_name, i) for i in (1, 2, 3)] + [(nb[0].parent.instance_name, i) for i in (1, 2)]
    )


def test_calculix_writes_every_member_in_one_set():
    """Two parts whose ids do not meet: one numbering, as the deck has."""
    a, _, (na, nb) = _two_parts(start_b=11)
    fs = a.fem.add_set(FemSet("mix", [na[0], nb[0], na[1], nb[1], na[2]], "nset"))
    assert gen_set_str(fs) == "*Nset, nset=mix\n 1, 11, 2, 12, 3"


def test_calculix_refuses_one_id_of_two_parts():
    a, _, (na, nb) = _two_parts()
    fs = a.fem.add_set(FemSet("mix", [na[0], nb[0]], "nset"))
    with pytest.raises(ValueError, match="'mix' holds id 1 of two parts"):
        gen_set_str(fs)


def test_calculix_gets_the_merged_ids_of_an_alternating_set(tmp_path):
    """Through ``Assembly.to_fem``: both parts number their nodes from 1, and the merged deck tells them apart."""
    a, parts, (na, nb) = _two_parts()
    a.fem.add_set(FemSet("mix", [na[0], nb[0], na[1], nb[1], na[2]], "nset"))
    a.to_fem("m", "calculix", scratch_dir=tmp_path, overwrite=True, write_input_files_only=True)
    written = _written((tmp_path / "m" / "m.inp").read_text(), "NSET")
    assert sorted(i for _, i in written) == [1, 2, 3, 4, 5]


@pytest.mark.parametrize("metadata", [None, {"generate": False}])
@pytest.mark.parametrize("set_type, keyword", [("nset", "*Nset, nset"), ("elset", "*Elset, elset")])
def test_calculix_writes_an_empty_set_as_its_keyword_line(set_type, keyword, metadata):
    p = ada.Part("p")
    fs = p.fem.add_set(FemSet("none", [], set_type, metadata=metadata))
    assert gen_set_str(fs) == f"{keyword}=none"


def test_a_generated_set_keeps_its_range():
    p = ada.Part("p")
    members = _nodes(p, 3)
    md = dict(generate=True, gen_mem=[1, 3, 1])
    for held in (members, []):
        fs = FemSet("gen", list(held), "nset", metadata=dict(md), parent=p.fem)
        for text in (gen_set_str(fs), aba_set_str(fs, False)):
            (block,) = iter_keywords(text, "NSET")
            assert "GENERATE" in block.params and [int(x) for x in block.data_lines[0].split(",")] == [1, 3, 1]
