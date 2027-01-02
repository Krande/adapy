"""What acts on the model in a Sesam result: decks made from scratch, with values known by hand.

Beams have density 1000 and an area of 0.01 m2, 10 kg a metre; plates density 1000 and 0.02 m, 20 kg a square metre.
No solver ran: the reactions are the ones statics gives, and a test with a wrong or missing one says so.
"""

from __future__ import annotations

import itertools
import json

import numpy as np
import pytest

from ada.fem.formats.sesam.results.sin_reader import open_sin
from ada.fem.formats.sesam.results.sin_writer import SinDeck, write_sin
from ada.fem.results.artefacts import bake_fea_artefacts_from_source
from ada.fem.results.artefacts.manifest import read_manifest
from ada.fem.results.artefacts.readers import make_stream_reader
from ada.fem.results.artefacts.statics import read_statics

BEAM, BEAM3, QUAD, TRIANGLE, QUAD8, HEX = 15, 23, 24, 25, 28, 21
G = 10.0


class _Deck(SinDeck):
    """A deck of numbered nodes and elements, one material and one section of each kind."""

    def __init__(self, nodes, elements, cases=1):
        super().__init__()
        self.reactions: list[list[float]] = []
        for n, xyz in enumerate(nodes, 1):
            self.add("GNODE", [n, n, 6, 123456])
            self.add("GCOORD", [n, *xyz])
        self.nodes = [np.asarray(xyz, float) for xyz in nodes]
        for n, (kind, *conn) in enumerate(elements, 1):
            self.add("GELMNT1", [n, n, kind, 0, *conn])
            geono = 1 if kind in (BEAM, BEAM3) else 2
            self.add("GELREF1", [n, 1, 0, 0, 0, 0, 0, 0, geono, 0, 0, 0])
        self.add("MISOSEL", [1, 2.1e11, 0.3, 1000.0, 0, 0, 1, 1])
        self.add("GBEAMG", [1, 0, 0.01, *[1e-6] * 13])
        self.add("GELTH", [2, 0.02])
        self.add_text("TDSECT", 1, "sec")
        self.add_text("TDMATER", 1, "steel")
        self.add("UNITS", [1, 1, 1, 1])
        self.add("RDNODREA", [63, 6, 1, 2, 3, 4, 5, 6])
        for n in range(1, cases + 1):
            self.case(n)

    def case(self, n, icalty=0, complx=0):
        self.add("RDRESREF", [n, n, n, icalty, complx, 1, 10, 1, 0])
        if icalty == 0:
            self.add("RBLODCMB", [n, 0, 1, n, 1, 0])
        for node in range(1, len(self.nodes) + 1):
            self.add("RVNODDIS", [n, node, 63, 0, 0, 0, 0, 0, 0, 0])

    def hold(self, *nodes):
        for node in nodes:
            self.add("BNBCD", [node, 6, 1, 1, 1, 1, 1, 1])

    def react(self, node, *values, case=1, itrans=0):
        self.add("RVNODREA", [case, node, 63, 0, itrans, *values, *[0.0] * (6 - len(values))])

    def gravity(self, *accel, case=1):
        self.add("BGRAV", [case, 0, 0, 0, *accel])

    def pressure(self, element, *values, case=1, side=2):
        self.add("BEUSLO", [case, 1, 0, 0, element, len(values), 0, side, *values])


def _statics(deck, tmp_path):
    path = write_sin(deck, tmp_path / "deck.SIN")
    bake_fea_artefacts_from_source(path, tmp_path / "out")
    assert json.loads((tmp_path / "out" / "fea.manifest.json").read_text())["statics"]["url"] == "fea.statics.bin"
    return read_statics(tmp_path / "out" / "fea.statics.bin")


def _case(deck, tmp_path):
    statics = _statics(deck, tmp_path)
    assert statics.covered, statics.not_covered
    return statics.cases[0]


def _column(n=3, height=3.0, **kwargs):
    """A column of ``n`` elements, 30 kg."""
    nodes = [(0, 0, height * i / n) for i in range(n + 1)]
    return _Deck(nodes, [(BEAM, i, i + 1) for i in range(1, n + 1)], **kwargs)


def _left(items) -> dict[str, int]:
    return {item.kind: item.count for item in items}


def test_a_column_under_its_own_weight(tmp_path):
    deck = _column()
    deck.hold(1)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 300)
    statics = _statics(deck, tmp_path)
    np.testing.assert_allclose(statics.element_mass, [10, 10, 10])
    np.testing.assert_allclose(statics.line_ends[:, [2, 5]], [[0, 1], [1, 2], [2, 3]])
    assert statics.n_axes == 3 and statics.units["force"] == "N"
    check = statics.cases[0].check
    assert statics.cases[0].acceleration == (0, 0, -G)
    assert check["inertia"][2] == pytest.approx(-300) and check["reactions"][2] == pytest.approx(300)
    assert check["complete"] and check["reasons"] == []


def test_a_column_held_at_both_ends(tmp_path):
    deck = _column()
    deck.hold(1, 4)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 150)
    deck.react(4, 0, 0, 150)
    case = _case(deck, tmp_path)
    assert case.reaction_nodes.tolist() == [0, 3] and case.check["complete"]


def test_a_held_node_without_a_reaction_is_named(tmp_path):
    deck = _column()
    deck.hold(1, 4)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 300)  # adds up, but the other support's is not there
    case = _case(deck, tmp_path)
    assert _left(case.left_out) == {"reaction": 1} and not case.check["complete"]


def test_a_result_without_reactions_says_so(tmp_path):
    deck = _column()
    deck.hold(1)
    deck.gravity(0, 0, -G)
    case = _case(deck, tmp_path)
    assert case.reaction_nodes is None and case.check["reactions"] is None
    assert case.check["reasons"] == ["no reactions in the result"]


def test_a_frame_with_point_masses_under_a_sloped_acceleration(tmp_path):
    # Two 2 m columns and a 2 m beam, 20 kg each; 50 kg on node 2 (BNMASS) and 30 kg on node 3 (a mass element).
    nodes = [(0, 0, 0), (0, 0, 2), (2, 0, 2), (2, 0, 0)]
    deck = _Deck(nodes, [(BEAM, 1, 2), (BEAM, 2, 3), (BEAM, 3, 4)])
    deck.add("BNMASS", [2, 6, 50, 50, 50, 1, 1, 1])
    deck.add("GELMNT1", [4, 4, 11, 0, 3])
    deck.add("GELREF1", [4, 9, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    deck.add("MGMASS", [9, 6, 30, 0, 0, 0, 0, 0, 30, 0, 0, 0, 0, 30, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    deck.hold(1, 4)
    a = np.array([1.0, 2.0, -G])
    deck.gravity(*a)
    # All 140 kg: taken by node 1, with the moment of each mass about it.
    masses = [(20, (0, 0, 1)), (20, (1, 0, 2)), (20, (2, 0, 1)), (50, (0, 0, 2)), (30, (2, 0, 2))]
    moment = sum(np.cross(at, m * a) for m, at in masses)
    deck.react(1, *(-140 * a), *(-moment))
    deck.react(4)
    statics = _statics(deck, tmp_path)
    assert dict(zip(statics.mass_nodes.tolist(), statics.mass_values.tolist())) == {1: [50] * 3, 2: [30] * 3}
    check = statics.cases[0].check
    assert check["inertia"][:3] == pytest.approx([140, 280, -1400])
    assert check["complete"], check
    assert len(statics.element_mass) == 3  # the mass element is no element of the mesh that is drawn


def test_a_mass_that_couples_directions_is_left_out(tmp_path):
    deck = _column()
    deck.add("GELMNT1", [4, 4, 11, 0, 4])
    deck.add("GELREF1", [4, 9, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    deck.add("MGMASS", [9, 6, 30, 0, 0, 0, 7, 0, 30, 0, 0, 0, 0, 30, 0, 0, 0, 0, 0, 0, 0, 0, 0])
    statics = _statics(deck, tmp_path)
    assert _left(statics.left_out) == {"GMAS": 1} and not len(statics.mass_nodes)


@pytest.mark.parametrize("extra", [{"eccno": 5}, {"transno": 3}])
def test_a_mass_with_an_offset_or_axes_of_its_own_is_left_out(tmp_path, extra):
    deck = _column()
    deck.add("GELMNT1", [4, 4, 11, 0, 4])
    deck.add("GELREF1", [4, 9, 0, 0, 0, 0, 0, 0, 0, 0, extra.get("eccno", 0), extra.get("transno", 0)])
    deck.add("GECCEN", [5, 0, 1, 0.5])
    deck.add("BNTRCOS", [3, 0, -1, 0, 1, 0, 0, 0, 0, 1])
    deck.add("MGMASS", [9, 3, 30, 0, 0, 0, 0, 0])  # 30 kg along x only
    deck.gravity(0, 0, -G)
    statics = _statics(deck, tmp_path)
    assert _left(statics.left_out) == {"GMAS": 1} and not len(statics.mass_nodes)
    assert not statics.cases[0].check["complete"]


def test_a_mass_by_direction_is_kept_by_direction(tmp_path):
    deck = _column()
    deck.add("BNMASS", [4, 6, 30, 0, 0, 0, 0, 0])
    deck.gravity(2, 3, -G)
    statics = _statics(deck, tmp_path)
    assert statics.mass_values.tolist() == [[30, 0, 0]]
    assert statics.cases[0].check["inertia"][:3] == pytest.approx([120, 90, -300])


PLATE = [(0, 0, 0), (2, 0, 0), (2, 2, 0), (0, 2, 0)]


@pytest.mark.parametrize("order, up", [((1, 2, 3, 4), 1), ((1, 4, 3, 2), -1)])
@pytest.mark.parametrize("side", [1, 2])
def test_a_pressure_pushes_along_the_plates_normal_whatever_its_side(tmp_path, order, up, side):
    deck = _Deck(PLATE, [(QUAD, *order)])
    deck.hold(1, 2, 3, 4)
    deck.pressure(1, 5, 5, 5, 5, side=side)
    for node in (1, 2, 3, 4):
        deck.react(node, 0, 0, -5.0 * up)
    case = _case(deck, tmp_path)
    assert case.check["loads"] == pytest.approx([0, 0, 20 * up, 0, 0, 0])
    assert case.check["complete"]


def test_a_varying_pressure_and_a_triangle(tmp_path):
    deck = _Deck(PLATE, [(TRIANGLE, 1, 2, 3)])
    deck.pressure(1, 0, 6, 6)
    case = _case(deck, tmp_path)
    assert case.check["loads"][2] == pytest.approx(8)  # 2 m2 at a mean of 4


def test_a_second_order_plate_is_loaded_when_the_load_is_linear(tmp_path):
    nodes = [(0, 0, 0), (1, 0, 0), (2, 0, 0), (2, 1, 0), (2, 2, 0), (1, 2, 0), (0, 2, 0), (0, 1, 0)]
    deck = _Deck(nodes, [(QUAD8, *range(1, 9))], cases=2)
    deck.pressure(1, 0, 3, 6, 6, 6, 3, 0, 0)
    deck.pressure(1, 0, 6, 6, 6, 6, 6, 0, 0, case=2)
    statics = _statics(deck, tmp_path)
    np.testing.assert_allclose(statics.element_mass, [80])
    assert statics.cases[0].check["loads"][2] == pytest.approx(12)
    assert _left(statics.cases[1].left_out) == {"BEUSLO": 1} and not len(statics.cases[1].pressure_faces)


def test_a_traction_is_in_global_components(tmp_path):
    deck = _Deck(PLATE, [(QUAD, 1, 4, 3, 2)])
    deck.add("BEUSLO", [1, 2, 0, 0, 1, 12, 0, 2, *[1, 2, 3] * 4])
    assert _case(deck, tmp_path).check["loads"] == pytest.approx([4, 8, 12, 0, 0, 0])


def test_a_pressure_on_a_solids_side_pushes_into_it(tmp_path):
    cube = [(x, y, z) for z in (0, 2) for x, y in ((0, 0), (2, 0), (2, 2), (0, 2))]
    deck = _Deck(cube, [(HEX, *range(1, 9))], cases=2)
    deck.pressure(1, 5, 5, 5, 5, side=100000)  # side 1: nodes 5 6 7 8, the top
    deck.pressure(1, 5, 5, 5, 5, side=10, case=2)  # side 5: nodes 4 1 5 8, x = 0
    statics = _statics(deck, tmp_path)
    np.testing.assert_allclose(statics.element_mass, [8000])
    assert statics.cases[0].check["loads"][:3] == pytest.approx([0, 0, -20])
    assert statics.cases[1].check["loads"][:3] == pytest.approx([20, 0, 0])


def test_pressures_on_the_sides_of_several_solids(tmp_path):
    corners = [(x, y, z) for z in (0, 2, 4) for x, y in ((0, 0), (2, 0), (2, 2), (0, 2))]
    deck = _Deck(corners, [(HEX, *range(1, 9)), (HEX, *range(5, 13))], cases=2)
    deck.pressure(2, 5, 5, 5, 5, side=100000)  # the top of the upper one
    deck.pressure(1, 3, 3, 3, 3, side=1)  # the bottom of the lower one
    deck.pressure(1, 1, 1, 1, 1, side=10, case=2)  # x = 0
    deck.pressure(2, 1, 1, 1, 1, side=10, case=2)
    deck.pressure(2, 1, 1, 1, 1, side=10, case=2)  # once more: they add, on one face
    deck.pressure(2, 1, 1, 1, 1, side=11, case=2)  # no single side
    statics = _statics(deck, tmp_path)
    first, second = statics.cases
    assert first.check["loads"] == pytest.approx([0, 0, -20 + 12, 0, 0, 0])
    assert second.check["loads"][:3] == pytest.approx([12, 0, 0])
    assert second.check["loads"][4] == pytest.approx(4 * -1 + 8 * 1)  # about the middle, z = 2
    assert _left(second.left_out) == {"BEUSLO": 1} and len(statics.face_nodes) == 4


def test_line_loads_on_a_beam_a_part_of_it_and_a_plate_edge(tmp_path):
    deck = _Deck([(0, 0, 0), (4, 0, 0), (4, 2, 0), (0, 2, 0)], [(BEAM, 1, 2), (QUAD, 1, 2, 3, 4)], cases=3)
    q = [0, 0, -3, 0, 0, -9]
    deck.add("BELOAD1", [1, 1, 0, 1, 1, 0, 0, 6, 0, *q])
    deck.add("BELOAD1", [2, 1, 0, 1, 1, 1, 2, 6, 0, *[0, 0, -8] * 2])
    deck.add("BELLO2", [3, 1, 0, 0, 2, 6, 0, 2, 0, *[7, 0, 0] * 2])  # edge 2: node 2 to 3
    whole, part, edge = _statics(deck, tmp_path).cases
    # 24 N at 7/3 m, 1/3 past the middle
    assert whole.check["loads"] == pytest.approx([0, 0, -24, 24, 8, 0], rel=1e-6)
    # 8 N at 1.5 m, about (2, 1, 0)
    assert part.check["loads"] == pytest.approx([0, 0, -8, 8, -4, 0], rel=1e-6)
    assert edge.check["loads"] == pytest.approx([14, 0, 0, 0, 0, 0], rel=1e-6)


@pytest.mark.parametrize("line, length, middle", [(1, 5.0, (1.5, 2.0)), (2, 4.0, (0.0, 2.0)), (3, 3.0, (1.5, 0.0))])
def test_a_triangles_edge_has_the_number_of_the_node_opposite_it(tmp_path, line, length, middle):
    deck = _Deck([(0, 0, 0), (3, 0, 0), (0, 4, 0)], [(TRIANGLE, 1, 2, 3)])
    deck.add("BELLO2", [1, 1, 0, 0, 1, 6, 0, line, 0, *[0, 0, -10] * 2])
    x, y = np.array(middle) - (1.5, 2.0)  # the check's moments are about the middle of the box
    force = -10 * length
    check = _case(deck, tmp_path).check
    assert check["loads"] == pytest.approx([0, 0, force, y * force, -x * force, 0])


def test_the_two_values_of_an_edge_load_go_with_the_edges_direction(tmp_path):
    # Line 2 of a triangle runs from node 3 to node 1: 0 at (0, 4), 30 N/m at the origin; 60 N at a third of the way up
    deck = _Deck([(0, 0, 0), (3, 0, 0), (0, 4, 0)], [(TRIANGLE, 1, 2, 3)])
    deck.add("BELLO2", [1, 1, 0, 0, 1, 6, 0, 2, 0, 0, 0, 0, 0, 0, 30])
    loads = _case(deck, tmp_path).check["loads"]
    assert loads == pytest.approx([0, 0, 60, (4 / 3 - 2) * 60, 1.5 * 60, 0])


def test_a_three_node_beam_runs_from_end_to_end(tmp_path):
    deck = _Deck([(0, 0, 0), (2, 0, 0), (4, 0, 0)], [(BEAM3, 1, 2, 3)], cases=2)
    deck.add("BELLO2", [1, 1, 0, 0, 1, 9, 0, 0, 0, 0, 0, -1, 0, 0, -2, 0, 0, -3])
    deck.add("BELLO2", [2, 1, 0, 0, 1, 9, 0, 0, 0, 0, 0, -1, 0, 0, -9, 0, 0, -3])
    statics = _statics(deck, tmp_path)
    np.testing.assert_allclose(statics.element_mass, [40])
    assert statics.cases[0].check["loads"][2] == pytest.approx(-8)
    assert _left(statics.cases[1].left_out) == {"BELLO2": 1}


def test_an_eccentric_beam_weighs_where_it_is(tmp_path):
    deck = _Deck([(0, 0, 0), (4, 0, 0)], [])
    deck.add("GELMNT1", [1, 1, BEAM, 0, 1, 2])
    deck.add("GELREF1", [1, 1, 0, 0, 0, 0, 0, 0, 1, 0, 5, 0])
    deck.add("GECCEN", [5, 0, 1, 0.5])
    deck.gravity(0, 0, -G)
    statics = _statics(deck, tmp_path)
    np.testing.assert_allclose(statics.line_ends, [[0, 1, 0.5, 4, 1, 0.5]])
    assert statics.cases[0].check["inertia"] == pytest.approx([0, 0, -400, -400, 0, 0])


def test_a_nodes_own_frame_turns_its_load_and_reaction(tmp_path):
    deck = _column()
    deck.hold(1)
    # local x' = global y, y' = -x, z' = z at nodes 1 and 4: BNTRCOS lists the columns of global to local
    deck.add("BNTRCOS", [3, 0, -1, 0, 1, 0, 0, 0, 0, 1])
    deck.add("BNDOF", [1, 3, 3])
    deck.add("BNDOF", [4, 3, 3])
    deck.add("BNLOAD", [1, 0, 0, 0, 4, 6, 5, 0, 0, 0, 0, 0])  # 5 N along global y, at 3 m
    deck.react(1, -5, 0, 0, 0, 15, 0, itrans=3)  # global (0, -5, 0), moment (-15 .. 15) about x
    case = _case(deck, tmp_path)
    np.testing.assert_allclose(case.load_values, [[0, 5, 0, 0, 0, 0]], atol=1e-7)
    np.testing.assert_allclose(case.reaction_values, [[0, -5, 0, -15, 0, 0]], atol=1e-6)
    assert case.check["left_over"][:3] == pytest.approx([0, 0, 0], abs=1e-6)


def test_a_load_on_a_held_node_is_counted_once(tmp_path):
    deck = _column()
    deck.hold(1)
    deck.add("BNLOAD", [1, 0, 0, 0, 1, 6, 0, 0, -40, 0, 0, 0])
    deck.add("BNLOAD", [1, 0, 0, 0, 4, 6, 0, 0, -10, 0, 0, 0])
    deck.react(1, 0, 0, 50)  # the support takes both
    case = _case(deck, tmp_path)
    assert case.check["loads"][2] == pytest.approx(-50) and case.check["reactions"][2] == pytest.approx(50)
    assert case.check["complete"], case.check


@pytest.mark.parametrize("stored", [True, False])
def test_a_prescribed_displacement_without_its_reaction_is_named(tmp_path, stored):
    deck = _column()
    deck.hold(1)
    deck.add("BNBCD", [4, 6, 2, 0, 0, 0, 0, 0])
    deck.add("BNDISPL", [1, 1, 0, 0, 4, 6, 0.01, 0, 0, 0, 0, 0])
    deck.react(1, -5, 0, 0, 0, -15, 0)
    if stored:
        deck.react(4, 5)
    case = _case(deck, tmp_path)
    assert case.check["complete"] is stored
    assert _left(case.left_out) == ({} if stored else {"reaction": 1})


def _nodal_acceleration(deck, node, *values, case=1, lotyp=0, complx=0):
    deck.add("BNACCLO", [case, lotyp, complx, 0, node, len(values), *values])


def _turning(deck, point, angular, linear=(0, 0, 0), case=1):
    deck.add("BRIGAC", [case, 0, 0, 0, *point, 0, *linear, *angular, 0, 0])


@pytest.mark.parametrize("ndof", [3, 6])
def test_accelerations_at_the_nodes_push_the_other_way(tmp_path, ndof):
    # 0 at the foot to 3 m/s2 along x at 3 m, 10 kg a metre: 45 N along -x, two thirds up
    deck = _column()
    deck.hold(1)
    for node in (1, 2, 3, 4):
        _nodal_acceleration(deck, node, node - 1, *[0] * (ndof - 1))
    deck.react(1, 45, 0, 0, 0, 90, 0)
    deck.add("RSUMLOAD", [1, 0, -45, 0, 0, 0, -90, 0])
    case = _case(deck, tmp_path)
    # three of four nodes: every point has its values, which is shorter than with their numbers
    assert case.nodal_acceleration_nodes is None
    np.testing.assert_allclose(case.nodal_acceleration_values, [[0] * 3, [-1, 0, 0], [-2, 0, 0], [-3, 0, 0]])
    assert case.check["inertia"] == pytest.approx([-45, 0, 0, 0, -45 * (2 - 1.5), 0])
    assert case.check["complete"], case.check


def test_a_body_turning_about_a_point(tmp_path):
    # 2 rad/s2 about y through (0, 0, 1): 2 (z - 1) along x, and minus that for the force; 30 kg between 0 and 3 m
    deck = _column()
    deck.hold(1)
    _turning(deck, (0, 0, 1), (0, 2, 0))
    # 10 x integral of 2 (z - 1): 30 N; its moment about the foot 10 x integral of 2 z (z - 1): 90
    deck.react(1, 30, 0, 0, 0, 90, 0)
    case = _case(deck, tmp_path)
    assert case.rigid_acceleration == ((0, 0, 1), (0, 0, 0), (0, -2, 0)) and case.acceleration is None
    assert case.check["inertia"][:3] == pytest.approx([-30, 0, 0])
    assert case.check["complete"], case.check


def test_two_turns_about_different_points_are_one_field(tmp_path):
    deck = _column()
    deck.hold(1)
    _turning(deck, (0, 0, 1), (0, 2, 0))
    _turning(deck, (0, 0, 3), (0, -2, 0))
    # 2 (z - 1) - 2 (z - 3) = 4 m/s2 along x all over
    deck.react(1, 120, 0, 0, 0, 180, 0)
    check = _case(deck, tmp_path).check
    assert check["inertia"] == pytest.approx([-120, 0, 0, 0, 0, 0]) and check["complete"]


def test_all_three_accelerations_with_a_point_mass_and_a_combination(tmp_path):
    deck = _column(cases=2)
    deck.hold(1)
    deck.add("BNMASS", [4, 6, 5, 5, 5, 0, 0, 0])
    deck.gravity(0, 0, -G)
    _turning(deck, (0, 0, 0), (0, 1, 0))  # z along x
    _nodal_acceleration(deck, 4, 6, 0, 0)  # 6 at the top, 0 a metre below
    # along x: the turn 10 x 9 / 2 = 45 and 5 x 3 = 15, the node 10 x 6 / 2 = 30 and 5 x 6 = 30
    # about the foot: 10 x 27 / 3 = 90 and 45; 10 x 6 x (2/2 + 1/3) = 80 and 90
    deck.react(1, 120, 0, 350, 0, 305, 0)
    deck.add("BNLOAD", [2, 0, 0, 0, 4, 6, 50, 0, 0, 0, 0, 0])
    deck.react(1, -50, 0, 0, 0, -150, 0, case=2)
    deck.add("RDRESREF", [10, 10, 1, 100, 0, 1, 10, 1, 0])
    deck.add("RDRESCMB", [10, 0, 2, 1, 1.5, 0, 2, -2, 0])
    statics = _statics(deck, tmp_path)
    case = statics.cases[0]
    assert case.nodal_acceleration_nodes.tolist() == [3]
    assert case.check["inertia"][:3] == pytest.approx([-120, 0, -350]) and case.check["complete"], case.check
    ten = statics.combinations[0].check
    assert ten["inertia"][:3] == pytest.approx([-180, 0, -525]) and ten["complete"], ten


def test_an_acceleration_at_a_node_with_a_frame_of_its_own(tmp_path):
    deck = _column()
    deck.hold(1)
    # local x' = global y, y' = -x
    deck.add("BNTRCOS", [3, 0, -1, 0, 1, 0, 0, 0, 0, 1])
    deck.add("BNDOF", [4, 3, 3])
    _nodal_acceleration(deck, 4, 6, 0, 0)  # 6 m/s2 along global y at the top: 30 N at 2 2/3 m, along -y
    deck.react(1, 0, 30, 0, -80, 0, 0)
    case = _case(deck, tmp_path)
    np.testing.assert_allclose(case.nodal_acceleration_values, [[0, -6, 0]], atol=1e-6)
    assert case.check["complete"], case.check


@pytest.mark.parametrize("kind", ["BNACCLO", "BRIGAC"])
def test_an_eccentric_beam_takes_a_turn_at_its_ends_and_a_nodes_value_as_it_is(tmp_path, kind):
    # 4 m along x and 0.5 m above its nodes, 40 kg; about y at 1 rad/s2 through the origin: (z, 0, -x)
    deck = _Deck([(0, 0, 0), (4, 0, 0)], [(BEAM, 1, 2)])
    deck.numeric["GELREF1"][0][10] = 5
    deck.add("GECCEN", [5, 0, 0, 0.5])
    deck.hold(1)
    if kind == "BRIGAC":
        _turning(deck, (0, 0, 0), (0, 1, 0))
        push = 20  # 40 kg x 0.5
    else:
        _nodal_acceleration(deck, 2, 0, 0, -4)
        push = 0  # z is 0 at both nodes
    # Down at the end: 80 N the other way, up, at 8/3 m
    deck.react(1, push, 0, -80, 0, 80 * 8 / 3 + push / 2, 0)
    check = _case(deck, tmp_path).check
    assert check["inertia"][:3] == pytest.approx([-push, 0, 80]) and check["complete"], check


@pytest.mark.parametrize("why", ["a phase", "a type", "blank", "no such node", "short", "another number"])
def test_a_nodal_acceleration_that_cannot_be_read_is_counted(tmp_path, why):
    deck = _column()
    _nodal_acceleration(deck, 3, 1, 0, 0)
    record = {
        "a phase": [1, 0, 1, 0, 4, 6, 1, 0, 0, 0, 0, 0],
        "a type": [1, 7, 0, 0, 4, 6, 1, 0, 0, 0, 0, 0],
        "blank": [1, 0, 0, 0, 4, 6, float("nan"), 0, 0, 0, 0, 0],
        "no such node": [1, 0, 0, 0, 99, 6, 1, 0, 0, 0, 0, 0],
        "short": [1, 0, 0, 0, 4, 6, 1, 0],
        "another number": [1, 0, 0, 0, 4, 4, 1, 0, 0, 0],
    }[why]
    deck.add("BNACCLO", record)
    case = _case(deck, tmp_path)
    assert _left(case.left_out) == {"BNACCLO": 1} and case.nodal_acceleration_nodes.tolist() == [2]


@pytest.mark.parametrize("why", ["short", "a phase", "blank", "more words"])
def test_a_turn_that_cannot_be_read_is_counted(tmp_path, why):
    record = [1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2, 0]
    record = {"short": record[:12], "a phase": [1, 0, 1, *record[3:]], "more words": [*record, 0, 0, 0, 0, 3, 0]}.get(
        why, [*record[:12], float("nan"), 0]
    )
    deck = _column()
    deck.add("BRIGAC", record)
    case = _case(deck, tmp_path)
    assert _left(case.left_out) == {"BRIGAC": 1} and case.rigid_acceleration is None
    assert not case.check["complete"]


def test_the_parts_no_solver_was_compared_for_are_named_and_the_others_kept(tmp_path):
    deck = _column(cases=2)
    _nodal_acceleration(deck, 4, 1, 0, 0, 0, 0.5, 0)
    _turning(deck, (0, 0, 0), (0, 2, 0), linear=(0, 0, 3), case=2)
    first, second = _statics(deck, tmp_path).cases
    assert [(i.kind, i.count, "angular" in i.why) for i in first.left_out] == [("BNACCLO", 1, True)]
    assert first.nodal_acceleration_values.tolist() == [[-1, 0, 0]]
    assert [(i.kind, i.count, "linear" in i.why) for i in second.left_out] == [("BRIGAC", 1, True)]
    assert second.rigid_acceleration[2] == (0, -2, 0)


@pytest.mark.parametrize("factor, repeats", [(1.0, True), (1.01, False)])
def test_line_loads_that_repeat_an_inertia_that_varies_are_no_loads(tmp_path, factor, repeats):
    deck = _column()
    deck.hold(1)
    _turning(deck, (0, 0, 0), (0, 1, 0))
    _nodal_acceleration(deck, 4, 6, 0, 0)
    deck.react(1, 75, 0, 0, 0, 170, 0)
    for element, (low, high) in enumerate([(0, 1), (1, 2), (2, 3 + 6)], 1):
        deck.add("BELOAD1", [1, 1, 0, 0, element, 0, 0, 6, 0, -10 * low, 0, 0, -10 * high * factor, 0, 0])
    case = _case(deck, tmp_path)
    assert _left(case.left_out) == ({} if repeats else {"BELOAD1": 3}) and not len(case.line_rows)
    assert case.check["inertia"][0] == pytest.approx(-75) and case.check["complete"] is repeats


def test_a_plate_that_turns_and_a_warped_one(tmp_path):
    # 2 x 2 m at 20 kg/m2, 1 rad/s2 about x through the origin: y along z; 80 N up is 80 N down as the force
    flat = _Deck(PLATE, [(QUAD, 1, 2, 3, 4)])
    flat.hold(1)
    _turning(flat, (0, 0, 0), (1, 0, 0))
    flat.react(1, 0, 0, 80, 80 * 4 / 3, -80, 0)
    case = _case(flat, tmp_path)
    assert case.check["complete"], case.check
    warped = _Deck([(0, 0, 0), (2, 0, 0.3), (2, 2, 0), (0, 2, 0.3)], [(QUAD, 1, 2, 3, 4)])
    _turning(warped, (0, 0, 0), (1, 0, 0))
    (tmp_path / "warped").mkdir()
    assert _left(_case(warped, tmp_path / "warped").left_out) == {"inertia of an element": 1}


def test_a_text_result_gives_the_same_accelerations(tmp_path):
    from ada.fem.formats.sesam.results.sif_stream import SifStreamReader

    deck = _column()
    _turning(deck, (0, 0, 1), (0, 2, 0))
    _nodal_acceleration(deck, 4, 6, 1, 0)
    ours = _case(deck, tmp_path)
    _write_text(deck, tmp_path / "text.SIF")
    with SifStreamReader(tmp_path / "text.SIF") as reader:
        (theirs,) = reader.try_statics(reader.read_mesh_geometry()).cases
    assert theirs.rigid_acceleration == ours.rigid_acceleration and theirs.left_out == ours.left_out == []
    np.testing.assert_array_equal(theirs.nodal_acceleration_nodes, ours.nodal_acceleration_nodes)
    np.testing.assert_array_equal(theirs.nodal_acceleration_values, ours.nodal_acceleration_values)


def test_cases_are_numbered_and_named_as_in_the_manifest(tmp_path):
    deck = _two_cases_and_combinations()
    deck.add_text("TDRESREF", 1, "own weight")
    statics = _statics(deck, tmp_path)
    manifest = json.loads((tmp_path / "out" / "fea.manifest.json").read_text())
    listed = {c["n"]: c.get("name", "") for c in manifest["result_cases"]}
    ours = {c.n: c.name for c in [*statics.cases, *statics.combinations]}
    assert listed.items() <= ours.items()
    steps = {s["value"]: s.get("name", "") for s in read_manifest(tmp_path / "out")["fields"][0]["steps"]}
    assert set(ours) == set(listed) | set(steps) and {c.n for c in statics.cases} <= set(steps)
    assert listed[1] == "own weight" and listed[10] == "sum"
    assert all(c.step is None for c in statics.cases)


@pytest.mark.parametrize("fz, agrees", [(390, True), (300, False)])
def test_a_combinations_own_reactions_are_compared(tmp_path, fz, agrees):
    deck = _two_cases_and_combinations()
    deck.react(1, -35, 0, fz, 0, -105, 0, case=10)
    for node in range(1, 5):
        deck.add("RVNODDIS", [10, node, 63, 0, 0, 0, 0, 0, 0, 0])
    ten = _statics(deck, tmp_path).combinations[0]
    assert ten.stored_reactions == pytest.approx((-35, 0, fz, 0, -105, 0))
    assert ten.check["reactions"][2] == pytest.approx(390)
    assert ten.check["reasons"] == (
        [] if agrees else ["the reactions do not add up to the ones stored for the combination"]
    )


def _two_cases_and_combinations():
    """Case 1 the weight, case 2 50 N along x at the top; combinations 10 and 11 of them, and 12 of 10."""
    deck = _column(cases=2)
    deck.hold(1)
    deck.gravity(0, 0, -G)
    deck.add("BNLOAD", [2, 0, 0, 0, 4, 6, 50, 0, 0, 0, 0, 0])
    deck.react(1, 0, 0, 300)
    deck.react(1, -50, 0, 0, 0, -150, 0, case=2)
    for n, terms in ((10, [1, 1.3, 0, 2, 0.7, 0]), (11, [2, -1, 0]), (12, [10, 2, 0])):
        deck.add("RDRESREF", [n, n, 1, 100, 0, 1, 10, 1, 0])
        deck.add("RDRESCMB", [n, 0, len(terms) // 3, *terms])
    deck.add_text("TDRESREF", 10, "sum")
    return deck


def test_combinations_are_factors_of_the_basic_cases(tmp_path):
    statics = _statics(_two_cases_and_combinations(), tmp_path)
    assert [c.n for c in statics.cases] == [1, 2]
    ten, eleven, twelve = statics.combinations
    assert ten.name == "sum" and dict(ten.terms) == pytest.approx({1: 1.3, 2: 0.7})
    assert dict(twelve.terms) == pytest.approx({1: 2.6, 2: 1.4})  # of a combination: down to the basic cases
    assert ten.check["inertia"][2] == pytest.approx(-390) and ten.check["loads"][0] == pytest.approx(35)
    assert all(c.check["complete"] for c in statics.combinations)


def test_a_load_that_was_removed_makes_its_case_and_combinations_incomplete(tmp_path):
    deck = _two_cases_and_combinations()
    del deck.numeric["BNLOAD"]
    statics = _statics(deck, tmp_path)
    assert [c.check["complete"] for c in statics.cases] == [True, False]
    assert statics.cases[1].check["left_over"][0] == pytest.approx(-50)
    assert [c.check["complete"] for c in statics.combinations] == [False, False, False]


def test_what_is_not_read_is_listed_by_kind_and_number(tmp_path):
    deck = _column(cases=2)
    deck.hold(1)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 300)
    deck.react(1, case=2)
    deck.add("BRIGVE", [2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1])
    deck.add("BRIGVE", [2, 1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 2])
    deck.add("BNLOAD", [2, 1, 1, 0, 4, 6, 1, 0, 0, 0, 0, 0])  # a phase
    deck.add("BNLOAD", [2, 0, 0, 0, 99, 6, 1, 0, 0, 0, 0, 0])  # no such node
    deck.add("BELOAD1", [2, 1, 0, 0, 1, 0, 0, 6, 0, *[0, 0, -8] * 2])  # OPT 0
    deck.add("BEISTE", [2, 1, 0, 1, 1, 2, 0, 50, 50])  # a thermal strain has no resultant
    first, second = _statics(deck, tmp_path).cases
    assert first.check["complete"] and not first.left_out
    assert sorted((i.kind, i.count) for i in second.left_out) == [
        ("BELOAD1", 1),
        ("BNLOAD", 1),
        ("BNLOAD", 1),
        ("BRIGVE", 2),
    ]
    assert not second.check["complete"]


def _repeats(deck, elements, case=1, factor=1.0, spans=(0, 0)):
    """The own weight of beams of 10 kg a metre, once more as line loads with OPT 0."""
    for element in elements:
        deck.add("BELOAD1", [case, 1, 0, 0, element, *spans, 6, 0, *[0, 0, -10 * G * factor] * 2])


def test_line_loads_that_repeat_the_self_weight_are_no_loads(tmp_path):
    deck = _two_cases_and_combinations()
    _repeats(deck, [1, 2, 3])
    deck.add("BELOAD1", [2, 1, 0, 0, 1, 0, 0, 6, 0, *[0] * 6])  # all zeros is no load either
    statics = _statics(deck, tmp_path)
    assert not any(case.left_out or len(case.line_rows) for case in statics.cases)
    assert all(c.check["complete"] for c in [*statics.cases, *statics.combinations])


def test_only_the_line_loads_that_differ_from_the_self_weight_are_counted(tmp_path):
    deck = _column(n=6)
    deck.hold(1)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 300)
    _repeats(deck, [1, 2, 4, 5, 6])
    _repeats(deck, [3], factor=1.01)
    case = _case(deck, tmp_path)
    assert _left(case.left_out) == {"BELOAD1": 1}
    # What is left over is nothing: only the record itself tells
    assert case.check["left_over"] == pytest.approx([0] * 6, abs=1e-4) and not case.check["complete"]


@pytest.mark.parametrize("q", [(0, 0, -100, 0, 0, -101), (0, 0, -101, 0, 0, -100), (1, 0, -100, 1, 0, -100)])
def test_a_repeat_is_one_at_both_ends_and_by_component(tmp_path, q):
    deck = _column()
    deck.gravity(0, 0, -G)
    deck.add("BELOAD1", [1, 1, 0, 0, 1, 0, 0, 6, 0, *q])
    assert _left(_case(deck, tmp_path).left_out) == {"BELOAD1": 1}


def test_a_repeat_is_recognised_under_a_sloped_acceleration(tmp_path):
    deck = _column()
    deck.gravity(1, 0, -G)
    deck.gravity(0, 2, 0)  # the records of a case add
    deck.add("BELOAD1", [1, 1, 0, 0, 1, 0, 0, 6, 0, *[10, 20, -100] * 2])
    assert not _case(deck, tmp_path).left_out


@pytest.mark.parametrize("why", ["unknown mass", "no BGRAV", "no acceleration", "a part", "another OPT", "twice"])
def test_what_is_not_surely_a_repeat_is_counted(tmp_path, why):
    deck = _column()
    if why != "no BGRAV":
        deck.gravity(0, 0, 0 if why == "no acceleration" else -G)
    if why == "unknown mass":
        deck.numeric["GELREF1"][1][1] = 7  # a material the deck does not have
    _repeats(deck, [2], spans=(0.2, 0.2) if why == "a part" else (0, 0))
    if why == "twice":
        _repeats(deck, [2])
    if why == "another OPT":
        deck.numeric["BELOAD1"][0][3] = 2
    case = _case(deck, tmp_path)
    assert _left(case.left_out) == {"BELOAD1": 1} and not len(case.line_rows)


@pytest.mark.parametrize("kind, conn", [(QUAD, (1, 2, 3, 4)), (TRIANGLE, (1, 2, 3))])
def test_a_shell_with_an_eccentricity_is_counted_once_for_the_model(tmp_path, kind, conn):
    deck = _Deck(PLATE, [(kind, *conn)], cases=2)
    deck.numeric["GELREF1"][0][10] = 5
    deck.add("GECCEN", [5, 0, 0, 0.5])
    deck.pressure(1, *[5] * len(conn))
    statics = _statics(deck, tmp_path)
    assert [(i.kind, i.count, i.mass_only) for i in statics.left_out] == [("eccentricity", 1, False)]
    assert "nodes" in statics.left_out[0].why and not any(c.left_out for c in statics.cases)
    assert not any(c.check["complete"] for c in statics.cases)


@pytest.mark.parametrize("eccno, tail", [(6, []), (-1, [5]), (-1, [5, 6])])
def test_an_eccentricity_that_is_not_in_the_file_is_counted(tmp_path, eccno, tail):
    deck = _column()
    deck.numeric["GELREF1"][1][10:] = [eccno, 0, *tail]
    deck.add("GECCEN", [5, 0, 1, 0.5])
    statics = _statics(deck, tmp_path)
    assert [(i.kind, i.count, i.mass_only) for i in statics.left_out] == [("eccentricity", 1, False)]
    assert "GECCEN" in statics.left_out[0].why


@pytest.mark.parametrize("vectors", [False, True])
def test_an_eccentricity_without_any_record_is_counted_and_an_empty_list_is_none(tmp_path, vectors):
    deck = _Deck(PLATE, [(QUAD, 1, 2, 3, 4), (BEAM, 1, 2)])
    if vectors:
        deck.numeric["GELREF1"][0][10:] = [-1, 0, 0, 0, 0, 0]
        deck.numeric["GELREF1"][1][10:] = [-1, 0, 5, 0]
        deck.add("GECCEN", [5, 0, 1, 0.5])
    else:
        deck.numeric["GELREF1"][1][10] = 5
    statics = _statics(deck, tmp_path)
    assert _left(statics.left_out) == ({} if vectors else {"eccentricity": 1})


def test_a_nested_combination_is_worked_out_once(tmp_path):
    deck = _two_cases_and_combinations()
    for n in range(13, 60):  # each of the two before it: walked anew each time, this would never end
        deck.add("RDRESREF", [n, n, 1, 100, 0, 1, 10, 1, 0])
        deck.add("RDRESCMB", [n, 0, 2, n - 1, 0.5, 0, n - 2, 0.5, 0])
    last = _statics(deck, tmp_path).combinations[-1]
    # 11 is (0, -1) and 12 is (2.6, 1.4): the means of means settle at (11 + 2 x 12) / 3
    assert dict(last.terms) == pytest.approx({1: 5.2 / 3, 2: 1.8 / 3})


def _spring(deck, element, node, stiffness=(), matno=9, **ref):
    """A spring to ground; ``stiffness`` is ``{(row, column): value}`` from 1, on and below the diagonal."""
    deck.add("GELMNT1", [element, element, 18, 0, node])
    deck.add("GELREF1", [element, matno, 0, 0, 0, 0, 0, 0, 0, 0, ref.get("eccno", 0), ref.get("transno", 0)])
    if stiffness:
        triangle = [stiffness.get((i, j), 0) for j in range(1, 7) for i in range(j, 7)]  # K11 K21 .. K61 K22 ..
        deck.add("MGSPRNG", [matno, 6, *triangle])


def _move(deck, node, *values, case=1, itrans=0):
    """Replace the node's displacement in the case."""
    rows = deck.numeric["RVNODDIS"]
    rows[:] = [r for r in rows if r[:2] != [case, node]]
    deck.add("RVNODDIS", [case, node, 63, itrans, *values])


def test_springs_to_ground_hold_a_model_with_no_support(tmp_path):
    # 300 N shared by a spring at either end: 1000 N/m x 0.1 m and 500 N/m x 0.4 m
    deck = _column()
    deck.gravity(0, 0, -G)
    _spring(deck, 4, 1, {(3, 3): 1000})
    _spring(deck, 5, 4, {(3, 3): 500}, matno=10)
    for record in deck.numeric["MGSPRNG"]:
        record.append(0)  # padded to a whole line
    for node in (1, 4):
        deck.add("BNBCD", [node, 6, 0, 0, 0, 0, 0, 0])  # all free: no support
    _move(deck, 1, 0, 0, -0.1, 0, 0, 0)
    _move(deck, 4, 0, 0, -0.4, 0, 0, 0)
    deck.add("RSUMREAC", [1, 0, 0, 0, 300, 0, 0, 0])
    statics = _statics(deck, tmp_path)
    case = statics.cases[0]
    assert case.spring_nodes.tolist() == [0, 3] and not len(case.reaction_nodes)
    np.testing.assert_allclose(case.spring_values[:, 2], [100, 200], rtol=1e-6)
    assert case.check["springs"][2] == pytest.approx(300) and case.check["reactions"][2] == 0
    assert case.check["complete"] and not statics.left_out and not case.left_out


def test_a_coupled_stiffness_is_read_by_columns(tmp_path):
    # K51 couples a push along x with a turn about y: 0.01 m and -0.002 rad, by hand
    deck = _column()
    _spring(deck, 4, 1, {(1, 1): 5000, (5, 1): 600, (5, 5): 7000, (6, 2): 11, (2, 2): 13})
    _move(deck, 1, 0.01, 0, 0, 0, -0.002, 0)
    force, moment = 5000 * 0.01 - 600 * 0.002, 600 * 0.01 - 7000 * 0.002
    deck.add("BNLOAD", [1, 0, 0, 0, 1, 6, force, 0, 0, 0, moment, 0])
    case = _case(deck, tmp_path)
    np.testing.assert_allclose(case.spring_values, [[-force, 0, 0, 0, -moment, 0]], rtol=1e-5, atol=1e-9)
    assert case.check["complete"], case.check


def test_a_rotation_spring_beside_a_support_at_the_same_node(tmp_path):
    # The support holds node 1 but for its turn about y, which the spring does; 50 N at 3 m
    deck = _column()
    deck.add("BNBCD", [1, 6, 1, 1, 1, 1, 0, 1])
    deck.add("BNLOAD", [1, 0, 0, 0, 4, 6, 50, 0, 0, 0, 0, 0])
    deck.react(1, -50)
    _spring(deck, 4, 1, {(1, 1): 1e9, (5, 5): 30000})
    _move(deck, 1, 0, 0, 0, 0, 0.005, 0)
    case = _case(deck, tmp_path)
    np.testing.assert_allclose(case.spring_values, [[0, 0, 0, 0, -150, 0]], atol=1e-4)
    np.testing.assert_allclose(case.reaction_values, [[-50, 0, 0, 0, 0, 0]])
    assert case.check["complete"], case.check


def test_a_spring_at_a_node_with_a_prescribed_displacement_adds_to_its_reaction(tmp_path):
    # Node 1 is moved 0.01 m along z: the support pushes 40 N, against the spring's 30 N and a load of 10 N
    deck = _column()
    deck.add("BNBCD", [1, 6, 1, 1, 2, 1, 1, 1])
    deck.add("BNLOAD", [1, 0, 0, 0, 1, 6, 0, 0, -10, 0, 0, 0])
    deck.react(1, 0, 0, 40)
    _spring(deck, 4, 1, {(3, 3): 3000})
    _move(deck, 1, 0, 0, 0.01, 0, 0, 0)
    check = _case(deck, tmp_path).check
    assert check["reactions"][2] == 40 and check["springs"][2] == pytest.approx(-30) and check["complete"]


@pytest.mark.parametrize("itrans", [0, 3])
def test_a_spring_at_a_node_with_a_frame_of_its_own(tmp_path, itrans):
    # local x' = global y, y' = -x. K11' = 1000 and K61' = 200 N; 0.02 m along global y is 0.02 along x'.
    deck = _column()
    deck.add("BNTRCOS", [3, 0, -1, 0, 1, 0, 0, 0, 0, 1])
    deck.add("BNDOF", [1, 3, 3])
    _spring(deck, 4, 1, {(1, 1): 1000, (4, 1): 200, (2, 2): 7})
    _move(deck, 1, *((0.02, 0, 0) if itrans else (0, 0.02, 0)), 0, 0, 0, itrans=itrans)
    # 20 N along y', and 4 Nm about x' = global y
    deck.add("BNLOAD", [1, 0, 0, 0, 1, 6, 20, 0, 0, 4, 0, 0])  # in the node's frame
    case = _case(deck, tmp_path)
    np.testing.assert_allclose(case.spring_values, [[0, -20, 0, 0, -4, 0]], atol=1e-5)
    assert case.check["complete"], case.check


def test_a_spring_at_a_node_whose_turns_are_in_another_frame_than_its_moves(tmp_path):
    deck = _column()
    deck.add("BNTRCOS", [3, 0, -1, 0, 1, 0, 0, 0, 0, 1])
    deck.add("BNDOF", [1, 3, 0])
    _spring(deck, 4, 1, {(1, 1): 1000, (4, 1): 200})
    _move(deck, 1, 0.02, 0, 0, 0, 0, 0, itrans=3)
    case = _case(deck, tmp_path)
    np.testing.assert_allclose(case.spring_values, [[0, -20, 0, -4, 0, 0]], atol=1e-5)


@pytest.mark.parametrize("why", ["no record", "no table", "no component"])
def test_a_spring_without_its_displacement_is_left_out_of_that_case(tmp_path, why):
    deck = _column(cases=2)
    _spring(deck, 4, 4, {(3, 3): 1000, (5, 5): 10})
    _move(deck, 4, 0, 0, -0.1, 0, 0, 0)
    if why == "no component":
        _move(deck, 4, 0, 0, -0.1, case=2)  # no turn about y, which the spring resists
    else:
        _drop(deck, 4, case=2)
    if why == "no table":
        deck.numeric["RVNODDIS"] = [r for r in deck.numeric["RVNODDIS"] if r[0] == 1]
    first, second = _statics(deck, tmp_path).cases
    assert not first.left_out and first.check["springs"][2] == pytest.approx(100)
    assert [(i.kind, i.count) for i in second.left_out] == [("GSPR", 1)] and "displacement" in second.left_out[0].why
    assert not len(second.spring_nodes) and not second.check["complete"]


def _drop(deck, node, case):
    deck.numeric["RVNODDIS"] = [r for r in deck.numeric["RVNODDIS"] if r[:2] != [case, node]]


def test_a_node_of_three_components_has_all_a_translation_spring_needs(tmp_path):
    deck = _column()
    _spring(deck, 4, 4, {(3, 3): 1000})
    _move(deck, 4, 0, 0, -0.1)
    assert _case(deck, tmp_path).check["springs"][2] == pytest.approx(100)


@pytest.mark.parametrize("why", ["no matrix", "a full matrix", "an offset", "axes of its own", "a variant"])
def test_a_spring_that_cannot_be_read_is_counted_once_for_the_model(tmp_path, why):
    deck = _column(cases=2)
    ref = {"an offset": {"eccno": 5}, "axes of its own": {"transno": 3}}.get(why, {})
    _spring(deck, 4, 4, {} if why == "no matrix" else {(3, 3): 1000}, **ref)
    deck.add("GECCEN", [5, 0, 1, 0.5])
    if why == "a full matrix":
        deck.numeric["MGSPRNG"][0][2:] = np.eye(6).ravel().tolist()
    if why == "a variant":
        deck.numeric["GELMNT1"][3][3] = 1  # ELTYAD
    statics = _statics(deck, tmp_path)
    assert _left(statics.left_out) == {"GSPR": 1} and not any(c.left_out for c in statics.cases)
    assert not any(len(c.spring_nodes) or c.check["complete"] for c in statics.cases)


#: Why a spring is not read, in the order the reasons are given: the first that holds is the one named.
_UNREAD_SPRINGS = {
    "an offset": "offset or axes",
    "axes of its own": "offset or axes",
    "a variant": "ELTYAD",
    "no such node": "node is not in the mesh",
    "no matrix": "no MGSPRNG",
}


@pytest.mark.parametrize("first, second", itertools.combinations(_UNREAD_SPRINGS, 2))
def test_a_spring_with_two_reasons_is_counted_once_with_the_first(tmp_path, first, second):
    deck, both = _column(), {first, second}
    ref = {"eccno": 5 * ("an offset" in both), "transno": 3 * ("axes of its own" in both)}
    node = 99 if "no such node" in both else 4
    _spring(deck, 4, node, {} if "no matrix" in both else {(3, 3): 1000}, **ref)
    deck.add("GECCEN", [5, 0, 1, 0.5])
    if "a variant" in both:
        deck.numeric["GELMNT1"][3][3] = 1  # ELTYAD
    with make_stream_reader(write_sin(deck, tmp_path / "deck.SIN")) as reader:
        statics = reader.try_statics(reader.read_mesh_geometry())
    assert [(i.kind, i.count) for i in statics.left_out] == [("GSPR", 1)]
    assert _UNREAD_SPRINGS[first] in statics.left_out[0].why
    assert not len(statics.cases[0].spring_nodes) and not statics.cases[0].left_out


def test_a_combination_adds_up_the_springs_of_its_cases(tmp_path):
    deck = _two_cases_and_combinations()  # 10 is 1.3 times the first and 0.7 times the second
    _spring(deck, 4, 4, {(1, 1): 1000, (3, 3): 1000})
    deck.react(1, 0, 0, -100)  # beside the 300 N there: the spring takes 100 of them
    _move(deck, 4, 0, 0, -0.1, 0, 0, 0)
    statics = _statics(deck, tmp_path)
    assert statics.cases[1].check["springs"] == [0] * 6
    ten = statics.combinations[0]
    assert ten.check["springs"][2] == pytest.approx(130) and ten.check["reactions"][2] == pytest.approx(260)
    assert ten.check["complete"], ten.check


def test_only_the_spring_nodes_displacements_are_read(tmp_path, monkeypatch):
    from ada.fem.formats.sesam.results.sin_reader import SinFile

    read = []
    whole = SinFile.gather_ragged_records

    def gather(self, name, **filters):
        got = whole(self, name, **filters)
        if name == "RVNODDIS":
            read.append((filters["where_first_word"], len(got[0])))
        return got

    deck = _column(n=6, cases=3)
    _spring(deck, 7, 4, {(3, 3): 1000})
    path = write_sin(deck, tmp_path / "deck.SIN")
    monkeypatch.setattr(SinFile, "gather_ragged_records", gather)
    with make_stream_reader(path) as reader:
        reader.try_statics(reader.read_mesh_geometry())
    assert read == [(1, 1), (2, 1), (3, 1)]


def _write_text(deck, path):
    """The deck as a SIF: a result record (and UNITS) starts with its length, a result table with a control record."""

    def record(name, words):
        lines = [words[i : i + 4] for i in range(0, len(words), 4)]
        heads = [name, *[""] * (len(lines) - 1)]
        return "".join(f"{h:<8}" + "".join(f"{w:16.8E}" for w in line) + "\n" for h, line in zip(heads, lines))

    out = []
    for name, rows in deck.numeric.items():
        if name.startswith("RV"):
            out.append(record(name, [-2, 2, 1, len(rows)]))
        out += [record(name, [len(r) + 1, *r] if name.startswith(("R", "UNITS")) else r) for r in rows]
    for name, rows in deck.text.items():
        out += [record(name, [4, *prefix]) + " " * 8 + text + "\n" for prefix, text in rows]
    path.write_text("".join(out) + record("IEND", [0, 0, 0, 0]))


def _text_records(deck, tmp_path):
    from ada.fem.formats.sesam.results.sif_index import build_sif_index
    from ada.fem.formats.sesam.results.sif_records import SifRecords

    _write_text(deck, tmp_path / "text.SIF")
    return SifRecords(tmp_path / "text.SIF", build_sif_index(tmp_path / "text.SIF"))


@pytest.mark.parametrize("case", [None, 2, 7])
@pytest.mark.parametrize("nodes", [None, {2, 4}, {99}])
@pytest.mark.parametrize("name", ["RVNODDIS", "RVNODREA"])  # one the index of the text lists by case, one it does not
def test_a_text_file_gives_the_records_a_sin_does_whatever_the_filters(tmp_path, name, nodes, case):
    deck = _column(cases=3)
    for n in (1, 2, 3):
        for node in (1, 2, 4):
            deck.react(node, 10 * n + node, case=n)
        _move(deck, 2, n, 0, 0, case=n)  # a node of three components among nodes of six
    # Case by case, as a solver writes them: the text's index has one stretch for each run of a case
    deck.numeric["RVNODDIS"].sort(key=lambda r: r[:2])
    filters = {"where_first_word": case, "where_second_word": nodes}
    texts = _text_records(deck, tmp_path)
    with open_sin(str(write_sin(deck, tmp_path / "deck.SIN"))) as sin:
        theirs = sin.gather_ragged_records(name, **filters)
    ours = texts.gather_ragged_records(name, **filters)
    assert ours is not None
    found = [r for r in deck.numeric[name] if case in (None, r[0]) and (nodes is None or r[1] in nodes)]
    assert ours[0].tolist() == theirs[0].tolist() == [len(r) for r in found]
    np.testing.assert_allclose(ours[1], theirs[1], rtol=1e-6)


def test_a_table_of_a_text_file_that_is_not_kept_is_refused_not_missing(tmp_path):
    deck = _column()
    _spring(deck, 4, 1, {(3, 3): 1000})
    texts = _text_records(deck, tmp_path)
    assert texts.gather_ragged_records("BELLO2") is None  # not in the file
    with pytest.raises(ValueError, match="GCOORD"):
        texts.gather_ragged_records("GCOORD")
    # Of the elements the springs to ground only
    assert texts.gather_ragged_records("GELMNT1", where_second_word={4})[0].tolist() == [5]
    for wanted in (None, {3, 4}):
        with pytest.raises(ValueError, match="GELMNT1"):
            texts.gather_ragged_records("GELMNT1", where_second_word=wanted)


def test_a_text_result_gives_the_same_springs(tmp_path):
    from ada.fem.formats.sesam.results.sif_stream import SifStreamReader

    deck = _column(cases=2)
    deck.gravity(0, 0, -G)
    _spring(deck, 4, 1, {(3, 3): 1000, (5, 5): 10, (5, 3): 3})
    _spring(deck, 5, 4, {(3, 3): 500}, matno=10)
    _spring(deck, 6, 2, {(3, 3): 500}, matno=11)
    deck.numeric["GELMNT1"][5][3] = 1  # ELTYAD
    _move(deck, 1, 0, 0, -0.1, 0, 0.01, 0)
    _move(deck, 4, 0, 0, -0.4, 0, 0, 0)
    _drop(deck, 4, case=2)
    whole = _statics(deck, tmp_path)
    ours = whole.cases
    _write_text(deck, tmp_path / "text.SIF")
    with SifStreamReader(tmp_path / "text.SIF") as reader:
        text = reader.try_statics(reader.read_mesh_geometry())
    theirs = text.cases
    assert _left(whole.left_out) == {"GSPR": 1} and text.left_out == whole.left_out
    assert len(ours[0].spring_nodes) == 2 and _left(ours[1].left_out) == {"GSPR": 1}
    for a, b in zip(ours, theirs):
        np.testing.assert_array_equal(a.spring_nodes, b.spring_nodes)
        np.testing.assert_allclose(a.spring_values, b.spring_values, rtol=1e-6)
        assert a.left_out == b.left_out


def test_a_mass_that_is_not_known_is_not_a_zero(tmp_path):
    deck = _column(cases=2)
    deck.numeric["GELREF1"][1][1] = 7  # a material the deck does not have
    deck.hold(1)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 200)
    deck.react(1, case=2)
    statics = _statics(deck, tmp_path)
    np.testing.assert_array_equal(np.isnan(statics.element_mass), [False, True, False])
    # 200 N balance the two beams that are known: only the list says that one is missing
    assert [c.check["complete"] for c in statics.cases] == [False, True]


def test_cases_that_are_not_static_are_refused_by_name(tmp_path):
    deck = _column()
    deck.case(2, icalty=1)
    deck.case(3, icalty=6, complx=0)
    statics = _statics(deck, tmp_path)
    assert [c.n for c in statics.cases] == [1]
    reasons = {r["n"]: r["reason"] for r in statics.refused}
    assert "eigenvalue" in reasons[2] and "calculation type 6" in reasons[3]


def test_modes_alone_are_not_covered(tmp_path):
    deck = _column(cases=0)
    deck.case(1, icalty=1)
    statics = _statics(deck, tmp_path)
    assert not statics.covered and "eigenvalue" in statics.not_covered


def test_the_solvers_own_sum_is_kept_and_compared(tmp_path):
    deck = _column()
    deck.hold(1)
    deck.gravity(0, 0, -G)
    deck.react(1, 0, 0, 300)
    deck.add("RSUMLOAD", [1, 0, 0, 0, -350, 0, 0, 0])
    deck.add("RSUMREAC", [1, 0, 0, 0, 300, 0, 0, 0])
    case = _case(deck, tmp_path)
    assert case.solver_loads == (0, 0, -350, 0, 0, 0)
    assert case.check["reasons"] == ["the loads do not add up to the solver's own sum"]


def test_a_partial_bake_still_holds_every_case(tmp_path):
    path = write_sin(_two_cases_and_combinations(), tmp_path / "deck.SIN")
    bake_fea_artefacts_from_source(path, tmp_path / "one", steps=[2])
    statics = read_statics(tmp_path / "one" / "fea.statics.bin")
    assert [c.n for c in statics.cases] == [1, 2] and len(statics.combinations) == 3


def test_records_chained_behind_a_slot_come_as_arrays_too(tmp_path):
    """A solver's table by load case and element has one slot per key, and links a second record of the key behind the
    first: the word three before a record's data points at the next. Here that word is the first record's, made so."""
    deck = _Deck(PLATE, [(QUAD, 1, 2, 3, 4)])
    deck.pressure(1, 1, 2, 3, 4)
    deck.pressure(1, 5, 6, 7, 8)
    path = write_sin(deck, tmp_path / "deck.SIN")
    with open_sin(str(path)) as sin:
        first, second = (int(p) for p in sin.type_blocks["BEUSLO"].pointer_table if p)
    data = bytearray(path.read_bytes())
    assert data[(first - 3) * 4 : (first - 2) * 4] == bytes(4)
    data[(first - 3) * 4 : (first - 2) * 4] = second.to_bytes(4, "little")
    path.write_bytes(data)
    with open_sin(str(path)) as sin:
        block = sin.type_blocks["BEUSLO"]
        block.pointer_table, block.ndim = np.array([first], dtype=np.int64), 2
        one_by_one = [list(r) for r in sin.iter_keyed_records("BEUSLO", (0, 4))]
        n_data, words = sin.gather_keyed_records("BEUSLO", (0, 4))
        assert [r.tolist() for r in np.split(words, np.cumsum(n_data)[:-1])] == one_by_one
        assert [r[8:12] for r in one_by_one] == [[1, 2, 3, 4], [5, 6, 7, 8]]
        assert sin.gather_keyed_records("BELLO2", (0, 4)) is None


@pytest.mark.parametrize("back_to", [0, 1, 2])
def test_records_linked_in_a_ring_are_each_read_once(tmp_path, back_to):
    deck = _Deck(PLATE, [(QUAD, 1, 2, 3, 4)])
    for value in (1, 2, 3):
        deck.pressure(1, *[value] * 4, 0, 0, 0)  # the words before the next record are where its link goes
    path = write_sin(deck, tmp_path / "deck.SIN")
    with open_sin(str(path)) as sin:
        at = [int(p) for p in sin.type_blocks["BEUSLO"].pointer_table if p]
    data = bytearray(path.read_bytes())
    for record, link in zip(at, [at[1], at[2], at[back_to]]):
        data[(record - 3) * 4 : (record - 2) * 4] = link.to_bytes(4, "little")
    path.write_bytes(data)
    with open_sin(str(path)) as sin:
        block = sin.type_blocks["BEUSLO"]
        block.pointer_table, block.ndim = np.array([at[0]], dtype=np.int64), 2
        one_by_one = [r[8:12] for r in sin.iter_keyed_records("BEUSLO", (0, 4))]
        n_data, words = sin.gather_keyed_records("BEUSLO", (0, 4))
    assert one_by_one == [(1,) * 4, (2,) * 4, (3,) * 4]
    assert [tuple(r[8:12]) for r in np.split(words, np.cumsum(n_data)[:-1])] == one_by_one
