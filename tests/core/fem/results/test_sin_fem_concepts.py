"""The input concepts (supports, masses, load scenarios) a SIN's deck records give the viewer's Model tab."""

from __future__ import annotations

import numpy as np
import pytest

from ada.extension.fem_concepts_schema import FemConcepts
from ada.fem.formats.sesam.results.fem_concepts import read_fem_concepts
from ada.fem.formats.sesam.results.sin_reader import open_sin
from ada.fem.formats.sesam.results.sin_writer import SinDeck, write_sin

QUAD, BEAM = 24, 15


def _deck(path):
    """Two quads in the x-y plane (normals +z), a beam up the left edge and results for three cases.

    4---5---6        quad 1 = 1,2,5,4    quad 2 = 2,3,6,5    beam 3 = 1,4
    |   |   |
    1---2---3
    """
    deck = SinDeck()
    xyz = {1: (0, 0, 0), 2: (1, 0, 0), 3: (2, 0, 0), 4: (0, 1, 0), 5: (1, 1, 0), 6: (2, 1, 0)}
    for n, p in xyz.items():
        deck.add("GNODE", [10 * n, n, 6, 123456])  # external number 10 n
        deck.add("GCOORD", [n, *p])
    deck.add("GELMNT1", [1, 1, QUAD, 0, 1, 2, 5, 4])
    deck.add("GELMNT1", [2, 2, QUAD, 0, 2, 3, 6, 5])
    deck.add("GELMNT1", [3, 3, BEAM, 0, 1, 4])

    # supports: clamped, a translational one, a prescribed dof, and a retained one (not a support)
    deck.add("BNBCD", [1, 6, 1, 1, 1, 1, 1, 1])
    deck.add("BNBCD", [4, 6, 1, 1, 1, 0, 0, 0])
    deck.add("BNBCD", [2, 6, 2, 0, 0, 0, 0, 0])
    deck.add("BNBCD", [3, 6, 4, 4, 4, 4, 4, 4])
    deck.add("BNMASS", [5, 6, 2.0, 4.0, 6.0, 0, 0, 0])

    deck.add_text("TDLOAD", 1, "dead")
    deck.add_text("TDLOAD", 2, "gravity")
    # case 1: a force and moment, a beam line load, a shell edge load, two pressures
    deck.add("BNLOAD", [1, 0, 0, 0, 6, 6, 100, 0, 0, 0, 0, 50])
    deck.add("BELLO2", [1, 1, 0, 0, 3, 6, 0, 0, 0, 0, 0, -10, 0, 0, -30])
    deck.add("BELLO2", [1, 1, 0, 0, 1, 6, 0, 1, 0, 0, 5, 0, 0, 5, 0])
    deck.add("BEUSLO", [1, 1, 0, 0, 1, 4, 0, 2, -1000, -1000, -1000, -1000])
    deck.add("BEUSLO", [1, 1, 0, 0, 2, 4, 0, 1, 400, 500, 600, 500])
    # records that are not what the writer emits: counted and left out, never guessed
    deck.add("BNLOAD", [1, 1, 1, 0, 5, 6, 9, 9, 9, 9, 9, 9])  # COMPLX 1
    deck.add("BEUSLO", [1, 2, 0, 0, 1, 12, 0, 2, *[1.0] * 12])  # LOTYP 2, a traction
    # case 2: gravity; case 3 has no name
    deck.add("BGRAV", [2, 0, 0, 0, 0, 0, -9.81])
    deck.add("BNLOAD", [3, 0, 0, 0, 1, 6, 0, 7, 0, 0, 0, 0])

    # result cases 1-3 are load cases 1-3; result case 10 is 2 x case 1 + 0.5 x case 3
    for n in (1, 2, 3):
        deck.add("RDRESREF", [n, n, 1, 0, 0, 1, 10, 1, 0])
        deck.add("RBLODCMB", [n, 0, 1, n, 1, 0])
    deck.add("RDRESREF", [10, 10, 1, 100, 0, 1, 10, 1, 0])
    deck.add("RDRESCMB", [10, 0, 2, 1, 2.0, 0, 3, 0.5, 0])
    deck.add_text("TDRESREF", 10, "combo_a")
    write_sin(deck, path)
    return path


@pytest.fixture(scope="module")
def concepts(tmp_path_factory):
    path = _deck(tmp_path_factory.mktemp("sin_concepts") / "deck.SIN")
    with open_sin(str(path)) as sin:
        return read_fem_concepts(sin)


def _scenario(concepts, name):
    return next(s for s in concepts["scenarios"] if s["name"] == name)


def _of(scenario, kind):
    return [g for g in scenario["loads"] if g["type"] == kind]


def test_validates_against_the_schema(concepts):
    FemConcepts.model_validate(concepts)


def test_supports_are_grouped_by_kind_and_held_dofs(concepts):
    bcs = {(b["bc_type"], tuple(b["dofs"])): b for b in concepts["bcs"]}
    # retained (FIX 4) is not a support; the others are one glyph per (kind, dofs)
    assert set(bcs) == {("fixed", (1, 2, 3)), ("fixed", (1, 2, 3, 4, 5, 6)), ("prescribed", (1,))}
    assert bcs[("fixed", (1, 2, 3, 4, 5, 6))]["positions"] == [[0.0, 0.0, 0.0]]
    assert bcs[("fixed", (1, 2, 3))]["positions"] == [[0.0, 1.0, 0.0]]
    assert bcs[("prescribed", (1,))]["positions"] == [[1.0, 0.0, 0.0]]


def test_point_mass_is_the_mean_translational_mass(concepts):
    assert concepts["masses"] == [{"name": "node 50", "position": [1.0, 1.0, 0.0], "mass": 4.0}]


def test_scenarios_are_named_per_case_then_combination(concepts):
    assert [(s["name"], s["kind"]) for s in concepts["scenarios"]] == [
        ("dead", "case"),
        ("gravity", "case"),
        ("LC3", "case"),
        ("combo_a", "combination"),
    ]


def test_point_load_has_direction_magnitude_and_moment(concepts):
    (point,) = _of(_scenario(concepts, "dead"), "point")
    assert point["position"] == [2.0, 1.0, 0.0]
    assert point["direction"] == [1.0, 0.0, 0.0]
    assert point["magnitude"] == 100.0
    assert point["moment"] == [0.0, 0.0, 50.0]
    assert point["name"] == "node 60"


def test_gravity_is_an_acceleration_glyph(concepts):
    (accel,) = _scenario(concepts, "gravity")["loads"]
    assert accel["type"] == "accel"
    assert accel["direction"] == [0.0, 0.0, -1.0]
    assert accel["magnitude"] == pytest.approx(9.81)


def test_line_loads_of_a_beam_and_a_shell_edge(concepts):
    lines = {g["name"]: g for g in _of(_scenario(concepts, "dead"), "line")}
    beam = lines["element 3"]
    assert beam["position"] == [0.0, 0.0, 0.0] and beam["end_position"] == [0.0, 1.0, 0.0]
    assert beam["direction"] == [0.0, 0.0, -1.0]
    assert beam["magnitude"] == 10.0 and beam["end_magnitude"] == 30.0
    edge = lines["element 1"]  # edge 1 of quad 1 runs corner 1 -> corner 2
    assert edge["position"] == [0.0, 0.0, 0.0] and edge["end_position"] == [1.0, 0.0, 0.0]
    assert edge["direction"] == [0.0, 1.0, 0.0] and edge["magnitude"] == 5.0
    assert "end_magnitude" not in edge


def test_pressure_pushes_along_the_normal_by_its_sign(concepts):
    surfaces = {g["name"]: g for g in _of(_scenario(concepts, "dead"), "surface")}
    down, up = surfaces["element 1"], surfaces["element 2"]
    # quad 1 is counter-clockwise seen from +z: its positive normal is +z and -1000 pushes the other way
    assert down["direction"] == [0.0, 0.0, -1.0] and down["magnitude"] == 1000.0
    assert down["points"] == [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [1.0, 1.0, 0.0], [0.0, 1.0, 0.0]]
    # the mean of 400, 500, 600, 500, pushing along +z
    assert up["direction"] == [0.0, 0.0, 1.0] and up["magnitude"] == 500.0


def test_combination_superposes_its_cases(concepts):
    combo = _scenario(concepts, "combo_a")
    by_name = {g["name"]: g for g in combo["loads"]}
    assert by_name["node 60"]["magnitude"] == 200.0  # 2 x 100 N
    assert by_name["node 60"]["moment"] == [0.0, 0.0, 100.0]
    assert by_name["node 10"]["magnitude"] == 3.5  # 0.5 x the 7 N of case 3
    assert by_name["element 1"]["type"] in ("surface", "line")
    pressures = {g["name"]: g["magnitude"] for g in _of(combo, "surface")}
    assert pressures == {"element 1": 2000.0, "element 2": 1000.0}


def test_a_deck_without_these_records_has_no_concepts(tmp_path):
    deck = SinDeck()
    deck.add("GNODE", [1, 1, 6, 123456])
    deck.add("GCOORD", [1, 0, 0, 0])
    write_sin(deck, tmp_path / "bare.SIN")
    with open_sin(str(tmp_path / "bare.SIN")) as sin:
        assert read_fem_concepts(sin) is None


def test_glyph_budget_drops_combinations_not_cases(tmp_path):
    path = _deck(tmp_path / "deck.SIN")
    with open_sin(str(path)) as sin:
        got = read_fem_concepts(sin, max_combination_glyphs=0)
        none = read_fem_concepts(sin, combinations=False)
    assert [s["kind"] for s in got["scenarios"]] == ["case"] * 3
    assert got == none


def test_positions_are_json_plain_numbers(concepts):
    import json

    assert json.loads(json.dumps(concepts)) == concepts
    assert not any(np.isnan(v) for b in concepts["bcs"] for p in b["positions"] for v in p)
