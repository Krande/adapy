"""A three-node beam in an Usfos deck, whose beams have two nodes.

It was written as one beam from the first node to the second, which is the middle one: half the beam, and the third node
attached to nothing. It is two beams over the middle node now. By hand, for a 4 m box 200x200x10 of density 7850:
area 0.2^2 - 0.18^2 = 0.0076 m2, mass 0.0076 * 7850 * 4 = 238.64 kg.
"""

from __future__ import annotations

import re

import numpy as np
import pytest

import ada
from ada.api.mesh.containers import to_array_backed
from ada.fem import Bc, Elem, FemSection, FemSet, Mass
from ada.fem.elements import Eccentricity, EccPoint
from ada.fem.formats import conversion_report

MASS_PER_LENGTH = 0.0076 * 7850


class _Model:
    def __init__(self, points, beams, ecc=None):
        """``beams``: ``{element id: (1-based node numbers)}``; ``ecc``: the end offsets of every beam."""
        self.part = ada.Part("p")
        self.assembly = ada.Assembly("a") / self.part
        self.fem = fem = self.part.fem
        self.nodes = [fem.nodes.add(ada.Node(p, i)) for i, p in enumerate(points, start=1)]
        elements = []
        for el_id, numbers in beams.items():
            nodes = [self.nodes[n - 1] for n in numbers]
            el = fem.add_elem(Elem(el_id, nodes, "LINE3" if len(nodes) == 3 else "LINE", parent=fem))
            if ecc is not None:
                ends = [None if v is None else EccPoint(n, np.array(v)) for n, v in zip((nodes[0], nodes[-1]), ecc)]
                el.eccentricity = Eccentricity(*ends)
            elements.append(el)
        beam_set = fem.add_set(FemSet("beams", elements, "elset", metadata={"include": True}))
        section = ada.Section("box", from_str="BG200x200x10x10")
        fem.add_section(FemSection("sec", "line", beam_set, ada.Material("steel"), section, (0, 0, 1)))

    def write(self, path):
        with conversion_report.collect() as report:
            self.assembly.to_fem("deck", "usfos", scratch_dir=path, overwrite=True)
        (deck,) = path.rglob("ufo_bulk.fem")
        return deck.read_text(), report


def _beams(deck: str) -> dict[int, list[int]]:
    """``{id: [node 1, node 2, material, geometry, local axis, offset 1, offset 2]}``"""
    rows = [[int(v) for v in row.split()] for row in re.findall(r"(?m)^ BEAM(.*)$", deck)]
    assert len({row[0] for row in rows}) == len(rows), "each element id once"
    return {row[0]: row[1:] for row in rows}


def _points(deck: str) -> dict[int, np.ndarray]:
    rows = [row.split() for row in re.findall(r"(?m)^ NODE (.*)$", deck)]
    return {int(row[0]): np.array([float(v) for v in row[1:4]]) for row in rows}


def _offsets(deck: str) -> dict[int, list[float]]:
    rows = [row.split() for row in re.findall(r"(?m)^ECCENT(.*)$", deck)]
    return {int(row[0]): [float(v) for v in row[1:]] for row in rows}


def _length(deck: str) -> float:
    points = _points(deck)
    return sum(float(np.linalg.norm(points[b] - points[a])) for a, b, *_ in _beams(deck).values())


STRAIGHT = [(0, 0, 0), (2, 0, 0), (4, 0, 0)]


@pytest.mark.parametrize("array_backed", [False, True], ids=["objects", "arrays"])
def test_it_is_two_beams_over_the_middle_node(array_backed, tmp_path):
    model = _Model(STRAIGHT, {1: (1, 2, 3)})
    if array_backed:
        to_array_backed(model.fem)
    deck, report = model.write(tmp_path)
    beams = _beams(deck)
    assert {i: row[:2] for i, row in beams.items()} == {1: [1, 2], 2: [2, 3]}
    assert beams[1][2:] == beams[2][2:], "one material, section and local axis"
    assert _length(deck) == pytest.approx(4.0)
    assert _length(deck) * MASS_PER_LENGTH == pytest.approx(238.64)
    (finding,) = report.findings
    assert (finding.kind, finding.stage, finding.subject) == ("note", "usfos writer", "1")
    assert finding.details["second_ids"] == [[1, 2]]


def test_what_is_on_the_middle_node_stays_attached(tmp_path):
    """A second beam, a point mass and a support on the middle node."""
    model = _Model([*STRAIGHT, (2, 3, 0)], {1: (1, 2, 3), 2: (2, 4)})
    model.fem.add_mass(Mass("m", [model.nodes[1]], 500.0))
    model.fem.add_bc(Bc("fix", model.fem.add_set(FemSet("held", [model.nodes[1]], "nset")), [1, 2, 3]))
    deck, _ = model.write(tmp_path)
    used = {n for row in _beams(deck).values() for n in row[:2]}
    assert used == set(_points(deck)) == {1, 2, 3, 4}
    assert re.findall(r"(?m)^ NODEMASS +(\d+) +(\S+)", deck) == [("2", "5.000E+02")]
    assert re.search(r"(?m)^ NODE +2 .* 1 1 1 0 0 0$", deck)
    assert _length(deck) == pytest.approx(7.0)


def test_new_ids_are_above_every_element_id_and_follow_it_into_its_groups(tmp_path):
    """Beams 30 and 10 of three nodes and 20 of two; a shell holds the highest id, 50."""
    points = [(x, 0, 0) for x in range(5)] + [(5, 0, 0), (5, 1, 0), (4, 1, 0)]
    model = _Model(points, {30: (1, 2, 3), 10: (3, 4, 5), 20: (5, 6)})
    fem = model.fem
    shell = fem.add_elem(Elem(50, [model.nodes[i] for i in (4, 5, 6, 7)], "QUAD", parent=fem))
    plates = fem.add_set(FemSet("plates", [shell], "elset"))
    fem.add_section(FemSection("pl", "shell", plates, model.fem.sections.lines[0].material, thickness=0.01))
    some = [fem.elements.from_id(30), fem.elements.from_id(20)]
    fem.add_set(FemSet("some", some, "elset", metadata={"include": True}))
    # node ids that are also ids of three-node beams are left as they are
    fem.nodes.add(ada.Node((9, 9, 9), 10))
    fem.add_set(FemSet("pts", [fem.nodes.from_id(10)], "nset", metadata={"include": True}))
    deck, report = model.write(tmp_path)
    beams = _beams(deck)
    assert {i: row[:2] for i, row in beams.items()} == {30: [1, 2], 52: [2, 3], 10: [3, 4], 51: [4, 5], 20: [5, 6]}
    groups = {name: ids.split() for name, ids in re.findall(r"Group +\d+  (\w+)\n GroupDef +\d+  Elem\n(.*)\n", deck)}
    assert groups == {"beams": ["30", "52", "10", "51", "20"], "some": ["30", "52", "20"]}
    assert re.findall(r"GroupNod  \d+  (.*)", deck) == ["10"]
    (finding,) = report.findings
    assert finding.count == 2 and finding.details["second_ids"] == [[10, 51], [30, 52]]


@pytest.mark.parametrize(
    "middle, ends, expected",
    [
        (2, [(0, 0, 0.2), (0, 0, 0.4)], [[0, 0, 0.2], [0, 0, 0.3], [0, 0, 0.4]]),
        (1, [(0, 0, 0.2), (0, 0, 0.4)], [[0, 0, 0.2], [0, 0, 0.25], [0, 0, 0.4]]),
        (2, [(0, 0.1, 0), None], [[0, 0.1, 0], [0, 0.05, 0], [0, 0, 0]]),
        (2, [None, (0, 0.1, 0)], [[0, 0, 0], [0, 0.05, 0], [0, 0.1, 0]]),
    ],
    ids=["both ends", "middle node at a quarter", "end 1 only", "end 2 only"],
)
def test_offsets_keep_the_axis_straight_between_the_offset_ends(middle, ends, expected, tmp_path):
    deck, _ = _Model([(0, 0, 0), (middle, 0, 0), (4, 0, 0)], {1: (1, 2, 3)}, ends).write(tmp_path)
    offsets = {0: [0.0, 0.0, 0.0], **_offsets(deck)}
    first, second = _beams(deck)[1], _beams(deck)[2]
    assert [offsets[i] for i in first[5:]] == expected[:2]
    assert [offsets[i] for i in second[5:]] == expected[1:]


def test_a_bent_one_follows_its_three_nodes_and_says_so(tmp_path):
    """Middle node 0.5 m off the line: two beams of sqrt(4.25) m, where end to end would be 4 m."""
    deck, report = _Model([(0, 0, 0), (2, 0.5, 0), (4, 0, 0)], {1: (1, 2, 3)}).write(tmp_path)
    assert _length(deck) == pytest.approx(2 * 4.25**0.5)
    (finding,) = report.of_kind("approximated")
    assert finding.subject == "1"
    assert finding.details["largest_offset_from_line"] == pytest.approx(0.5)


def test_the_reported_offset_from_the_line_is_of_a_bent_beam(tmp_path):
    """Beam 1, 1000 m with its middle node 0.0005 m off, is straight within the tolerance (1e-6 of the length); beam 2,
    1 m with 0.0001 m, is not."""
    points = [(0, 0, 0), (500, 0.0005, 0), (1000, 0, 0), (0, 5, 0), (0.5, 5.0001, 0), (1, 5, 0)]
    _, report = _Model(points, {1: (1, 2, 3), 2: (4, 5, 6)}).write(tmp_path)
    (finding,) = report.of_kind("approximated")
    assert (finding.subject, finding.count) == ("2", 1)
    assert finding.details["largest_offset_from_line"] == pytest.approx(0.0001)


def test_one_of_no_length_takes_the_mean_offset_at_its_middle_node(tmp_path):
    """Written like a two-node beam of no length, which the writer does not stop at either."""

    def write(numbers, name):
        # coincident nodes are merged as they are added, so they are moved together afterwards
        model = _Model(STRAIGHT, {1: numbers}, [(0, 0, 0.2), (0, 0, 0.4)])
        for node in model.nodes:
            node.p = ada.Point(1, 1, 1)
        deck, report = model.write(tmp_path / name)
        (finding,) = [f for f in report.findings if f.keyword == "BEAM"]
        return deck, finding.details["beam_ids"]

    deck, no_length = write((1, 2, 3), "three")
    assert no_length == [1, 2]
    offsets, beams = _offsets(deck), _beams(deck)
    assert {i: row[:2] for i, row in beams.items()} == {1: [1, 2], 2: [2, 3]}
    assert [offsets[i] for i in beams[1][5:]] == [[0, 0, 0.2], [0, 0, 0.3]]
    assert [offsets[i] for i in beams[2][5:]] == [[0, 0, 0.3], [0, 0, 0.4]]
    deck, no_length = write((1, 3), "two")
    assert _beams(deck)[1][:2] == [1, 3] and no_length == [1]


def test_a_two_node_beam_is_written_as_it_was(tmp_path):
    model = _Model(STRAIGHT, {7: (1, 3)}, [(0, 0, 0.2), None])
    deck, report = model.write(tmp_path)
    section = model.fem.sections.lines[0]
    (row,) = re.findall(r"(?m)^ BEAM.*$", deck)
    assert row == f" BEAM              7       1        3{section.material.id:>11}{section.id:>7}        1 1 0"
    assert re.findall(r"(?m)^ECCENT.*$", deck) == ["ECCENT           1        0.000        0.000        0.200"]
    assert not report.findings
