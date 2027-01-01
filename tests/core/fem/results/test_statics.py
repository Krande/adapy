"""The statics artefact: what it holds, and the check of the whole model."""

from __future__ import annotations

import importlib.util
import json
import pathlib

import numpy as np
import pytest

from ada.fem.results.artefacts import bake_artefacts
from ada.fem.results.artefacts.specs import CellBlockData, MeshGeometry
from ada.fem.results.artefacts.statics import (
    LeftOut,
    StaticCase,
    StaticCombination,
    Statics,
    check_model,
    corner_pressures,
    element_geometry,
    read_statics,
    write_statics,
)

SQUARE = np.array([[0, 0, 0], [2, 0, 0], [2, 2, 0], [0, 2, 0]], dtype=float)


def _geom(points, cell_type: str, *cells) -> MeshGeometry:
    cells = np.array(cells)
    return MeshGeometry(np.asarray(points, float), [CellBlockData(cell_type, cells, np.arange(1, len(cells) + 1))])


def _reaction(case: StaticCase, *rows) -> StaticCase:
    case.reaction_nodes = np.array([r[0] for r in rows], dtype=np.uint32)
    case.reaction_values = np.array([r[1:] for r in rows], dtype=np.float32).reshape(-1, 6)
    return case


def _pressed_square(corner_values, order=(0, 1, 2, 3)):
    """A 2 x 2 m square in the x-y plane under a pressure, its nodes in ``order``; no weight."""
    n = len(corner_values)
    nodes = [*order, order[-1]][:4]
    case = StaticCase(1, "p", pressure_faces=np.array([0]), pressure_values=corner_pressures([corner_values]))
    statics = Statics(
        element_mass=np.zeros(1), face_elements=np.array([0]), face_nodes=np.array([nodes], np.uint32), cases=[case]
    )
    return statics, _geom(SQUARE, "quad" if n == 4 else "triangle", order), case


@pytest.mark.source_check
def test_the_viewers_fixture_is_current(tmp_path):
    root = pathlib.Path(__file__).resolve().parents[4]
    script = root / "scripts" / "codegen" / "gen_statics_fixture.py"
    committed = root / "src/frontend/src/__tests__/fixtures/statics"
    spec = importlib.util.spec_from_file_location("gen_statics_fixture", script)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.write(tmp_path)
    for name in (module.BIN_NAME, module.JSON_NAME):
        assert (tmp_path / name).read_bytes() == (committed / name).read_bytes(), f"re-run {script.name}"


def test_what_is_written_reads_back(tmp_path):
    case = StaticCase(
        7,
        "all",
        acceleration=(0.0, 1.0, -9.81),
        load_nodes=np.array([3]),
        load_values=np.arange(6.0)[None],
        line_rows=np.array([0]),
        line_values=np.arange(6.0)[None],
        pressure_faces=np.array([0, 1]),
        pressure_values=np.array([[5, 5, 5, 5], [1, 2, 3, 4]]),
        traction_faces=np.array([1]),
        traction_values=np.arange(12.0).reshape(1, 4, 3),
        left_out=[LeftOut("X", 2, "why")],
        spring_nodes=np.array([2, 2]),
        spring_values=np.arange(12.0).reshape(2, 6),
        solver_loads=(1.0, 2.0, 3.0, 4.0, 5.0, 6.0),
    )
    statics = Statics(
        element_mass=np.array([1.0, np.nan]),
        line_elements=np.array([1]),
        line_ends=np.arange(6.0)[None],
        face_elements=np.array([0, 0]),
        face_nodes=np.array([[0, 1, 2, 3], [0, 1, 2, 2]]),
        cases=[_reaction(case, (0, 1, 2, 3, 4, 5, 6))],
        combinations=[StaticCombination(9, "c", [(7, 1.3)])],
        refused=[{"n": 8, "name": "m", "reason": "r"}],
    )
    entry = write_statics(statics, tmp_path / "s.bin")
    assert entry == {"url": "s.bin", "bytes": (tmp_path / "s.bin").stat().st_size, "version": 2, "covered": True}
    back = read_statics(tmp_path / "s.bin")
    np.testing.assert_array_equal(back.element_mass, [1.0, np.nan])
    np.testing.assert_array_equal(back.face_nodes, statics.face_nodes)
    np.testing.assert_array_equal(back.line_ends, statics.line_ends)
    got = back.cases[0]
    assert got.acceleration == case.acceleration and got.left_out == case.left_out
    assert got.solver_loads == case.solver_loads and got.solver_reactions is None
    for name in ("load", "line", "pressure", "traction", "reaction", "spring"):
        np.testing.assert_array_equal(getattr(got, f"{name}_values"), getattr(case, f"{name}_values"))
    np.testing.assert_array_equal(got.pressure_faces, [0, 1])
    assert back.combinations == statics.combinations and back.refused == statics.refused


def test_not_covered_is_a_file_with_the_reason(tmp_path):
    entry = write_statics(Statics(not_covered="a mode"), tmp_path / "s.bin")
    assert entry["covered"] is False and entry["reason"] == "a mode"
    assert read_statics(tmp_path / "s.bin").not_covered == "a mode"


def test_another_file_or_version_is_refused(tmp_path):
    path = tmp_path / "s.bin"
    path.write_bytes(b"AFBL" + bytes(12))
    with pytest.raises(ValueError, match="not a statics file"):
        read_statics(path)
    path.write_bytes(b"AFST" + (3).to_bytes(4, "little") + bytes(8))
    with pytest.raises(ValueError, match="version 3, expected 1 or 2"):
        read_statics(path)


def test_a_version_1_file_reads_as_one_without_spring_forces(tmp_path):
    path = tmp_path / "s.bin"
    case = _reaction(StaticCase(1, "a", left_out=[LeftOut("GSPR", 1, "a spring to ground")]))
    write_statics(Statics(element_mass=np.zeros(1), cases=[case]), path)
    data = path.read_bytes()
    assert b"springs" not in data  # a file without them differs from version 1 in its number alone
    path.write_bytes(data[:4] + (1).to_bytes(4, "little") + data[8:])
    back = read_statics(path).cases[0]
    assert not len(back.spring_nodes) and back.left_out == case.left_out


CUBE = [[0, 0, 0], [2, 0, 0], [2, 3, 0], [0, 3, 0], [0, 0, 4], [2, 0, 4], [2, 3, 4], [0, 3, 4]]


@pytest.mark.parametrize(
    "points, cell_type, cell, measure, centre, kind",
    [
        ([[0, 0, 0], [3, 4, 0]], "line", [0, 1], 5.0, [1.5, 2, 0], 1),
        ([[0, 0, 0], [1, 1, 0], [2, 0, 0]], "line3", [0, 1, 2], 2.0, [1, 0, 0], 1),
        (SQUARE, "triangle", [0, 1, 2], 2.0, [4 / 3, 2 / 3, 0], 2),
        # a trapezium: 4 wide below, 2 above, 3 high
        ([[0, 0, 0], [4, 0, 0], [2, 3, 0], [0, 3, 0]], "quad", [0, 1, 2, 3], 9.0, [14 / 9, 4 / 3, 0], 2),
        (CUBE, "hexahedron", list(range(8)), 24.0, [1, 1.5, 2], 3),
        ([CUBE[i] for i in (0, 1, 3, 4, 5, 7)], "wedge", list(range(6)), 12.0, [2 / 3, 1, 2], 3),
        ([CUBE[i] for i in (0, 1, 3, 4)], "tetra", list(range(4)), 4.0, [0.5, 0.75, 1], 3),
        ([*CUBE[:4], CUBE[4]], "pyramid", list(range(5)), 8.0, [0.75, 1.125, 1], 3),
    ],
)
def test_element_geometry(points, cell_type, cell, measure, centre, kind):
    got = element_geometry(_geom(points, cell_type, cell))
    assert got.measure[0] == pytest.approx(measure)
    np.testing.assert_allclose(got.centre[0], centre, atol=1e-12)
    assert got.kind[0] == kind


def test_a_cell_with_no_size_is_not_a_zero():
    got = element_geometry(_geom([[0, 0, 0]], "vertex", [0]))
    assert np.isnan(got.measure[0]) and np.isnan(got.centre).all() and got.kind[0] == 0


def test_a_pressure_pushes_along_the_normal_of_its_nodes():
    # 5 Pa on 4 m2, once on either side
    for order, force in (((0, 1, 2, 3), 20.0), ((3, 2, 1, 0), -20.0)):
        statics, geom, case = _pressed_square([5.0] * 4, order)
        _reaction(case, (0, 0, 0, -force, -force, force, 0))  # at a corner, so with the moment of its lever
        check_model(statics, geom)
        assert case.check["loads"] == pytest.approx([0, 0, force, 0, 0, 0])
        assert case.check["complete"], case.check


def test_a_varying_pressure_has_its_resultant_off_the_middle():
    # 0 at x = 0 to 6 at x = 2: 12 N, at x = 4/3
    statics, geom, case = _pressed_square([0.0, 6.0, 6.0, 0.0])
    check_model(statics, geom)
    assert case.check["loads"] == pytest.approx([0, 0, 12, 0, -12 * (4 / 3 - 1), 0])
    # and on the triangle 0-1-2: 2 m2 at a mean of 4
    statics, geom, case = _pressed_square([0.0, 6.0, 6.0], (0, 1, 2))
    check_model(statics, geom)
    assert case.check["loads"][2] == pytest.approx(8.0)


def test_a_line_load_that_varies():
    # 0 to 6 N/m down along a 2 m beam: 6 N at 4/3 m
    case = StaticCase(1, line_rows=np.array([0]), line_values=np.array([[0, 0, 0, 0, 0, -6.0]]))
    statics = Statics(
        element_mass=np.zeros(1), line_elements=np.array([0]), line_ends=np.array([[0, 0, 0, 2.0, 0, 0]]), n_axes=1
    )
    statics.cases = [case]
    check_model(statics, _geom(SQUARE[:2], "line", [0, 1]))
    assert case.check["loads"] == pytest.approx([0, 0, -6, 0, 6 / 3, 0])


def _held(force: float, reaction: float, **kwargs) -> dict:
    case = StaticCase(1, load_nodes=np.array([0]), load_values=np.array([[0, 0, force, 0, 0, 0]]), **kwargs)
    statics = Statics(element_mass=np.zeros(1), cases=[_reaction(case, (0, 0, 0, reaction, 0, 0, 0))])
    check_model(statics, _geom(SQUARE, "quad", [0, 1, 2, 3]))
    return case.check


def test_what_is_left_over_decides_at_a_thousandth():
    assert _held(-1000.0, 999.5)["complete"]
    check = _held(-1000.0, 998.0)
    assert not check["complete"] and check["left_over"][2] == pytest.approx(-2.0)
    assert any("force left over: 2" in r for r in check["reasons"])


def test_a_part_that_is_missing_makes_a_balanced_case_incomplete():
    check = _held(-10.0, 10.0, left_out=[LeftOut("BXLOAD", 2, "not read")])
    assert not check["complete"] and check["reasons"] == ["left out: 2 x BXLOAD: not read"]
    # an element without a mass matters to a case with an acceleration only
    left = [LeftOut("mass", 1, "no density", mass_only=True)]
    assert _held(-10.0, 10.0, left_out=left)["complete"]
    assert not _held(-10.0, 10.0, left_out=left, acceleration=(0.0, 0.0, -1.0))["complete"]


def test_the_solvers_own_sum_is_compared():
    # node 0 is the origin, where a solver's moments are about
    assert _held(-10.0, 10.0, solver_loads=(0, 0, -10, 0, 0, 0))["complete"]
    check = _held(-10.0, 10.0, solver_loads=(0, 0, -20, 0, 0, 0))
    assert check["reasons"] == ["the loads do not add up to the solver's own sum"]


@pytest.mark.parametrize("total, agrees", [(10.0, True), (4.0, False)])
def test_the_solvers_own_sum_of_reactions_holds_the_springs(total, agrees):
    springs = {"spring_nodes": np.array([0]), "spring_values": np.array([[0, 0, 6.0, 0, 0, 0]])}
    check = _held(-10.0, 4.0, solver_reactions=(0, 0, total, 0, 0, 0), **springs)
    assert check["reactions"][2] == 4.0 and check["springs"][2] == 6.0 and check["left_over"] == [0] * 6
    assert check["reasons"] == ([] if agrees else ["the reactions do not add up to the solver's own sum"])


def test_loads_that_cancel_leave_their_rounding_not_a_fault():
    case = StaticCase(
        1, load_nodes=np.array([0, 0]), load_values=np.array([[1e6, 0, 0, 0, 0, 0], [-1e6, 0, 0, 0, 0, 0]])
    )
    _reaction(case, (0, 0.5, 0, 0, 0, 0, 0))
    statics = Statics(element_mass=np.zeros(1), cases=[case])
    check_model(statics, _geom(SQUARE, "quad", [0, 1, 2, 3]))
    assert case.check["complete"]


def test_a_combination_is_its_factors_and_no_better_than_its_cases():
    def case(n, force, reaction):
        c = StaticCase(n, load_nodes=np.array([0]), load_values=np.array([[0, 0, force, 0, 0, 0.0]]))
        return _reaction(c, (0, 0, 0, reaction, 0, 0, 0))

    good, bad = StaticCombination(10, terms=[(1, 1.5), (2, -2.0)]), StaticCombination(11, terms=[(1, 1.0), (3, 1.0)])
    statics = Statics(element_mass=np.zeros(1), cases=[case(1, -10, 10), case(2, -4, 4), case(3, -4, 0)])
    statics.combinations = [good, bad]
    check_model(statics, _geom(SQUARE, "quad", [0, 1, 2, 3]))
    assert good.check["complete"] and good.check["loads"][2] == pytest.approx(-7.0)
    assert not bad.check["complete"] and "case 3 is incomplete" in bad.check["reasons"]


class _Reader:
    """The least a bake needs, with or without ``try_statics``."""

    def __init__(self, statics=None):
        if statics is not None:
            self.try_statics = statics

    def read_mesh_geometry(self):
        return _geom(SQUARE, "quad", [0, 1, 2, 3])

    def field_specs(self):
        return []

    def element_field_specs(self):
        return []


def _entry(tmp_path, reader) -> dict:
    result = bake_artefacts(reader, tmp_path)
    return json.loads(result.manifest_path.read_text())["statics"]


def test_a_reader_without_them_bakes_a_file_that_says_so(tmp_path):
    entry = _entry(tmp_path, _Reader())
    assert entry["covered"] is False and entry["reason"] == "not read from this kind of result"
    assert (tmp_path / entry["url"]).stat().st_size == entry["bytes"]


def test_a_source_that_cannot_be_read_does_not_stop_the_bake(tmp_path):
    def broken(geom):
        raise ValueError("a bad record")

    entry = _entry(tmp_path, _Reader(broken))
    assert entry["covered"] is False and "a bad record" in entry["reason"]


def test_a_bake_of_one_more_case_does_not_write_it_again(tmp_path):
    result = bake_artefacts(_Reader(lambda geom: Statics()), tmp_path, mesh_artefacts=False)
    assert "statics" not in json.loads(result.manifest_path.read_text())
    assert not (tmp_path / "fea.statics.bin").exists()


def test_a_file_that_cannot_be_made_is_replaced_by_the_reason(tmp_path):
    case = _reaction(StaticCase(1, "x", acceleration=(0.0, 0.0, float("nan"))))
    entry = _entry(tmp_path, _Reader(Statics(element_mass=np.zeros(1), cases=[case])))
    assert not entry["covered"] and "could not be read" in entry["reason"]
    assert read_statics(tmp_path / "fea.statics.bin").not_covered == entry["reason"]
    assert not list(tmp_path.rglob("*.part"))


def test_an_unknown_mass_makes_a_case_with_an_acceleration_incomplete():
    geom = _geom(SQUARE, "quad", (0, 1, 2, 3))
    moved = _reaction(StaticCase(1, "a", acceleration=(0.0, 0.0, -1.0)))
    still = _reaction(StaticCase(2, "b"))
    check_model(Statics(element_mass=np.array([np.nan]), cases=[moved, still]), geom)
    assert moved.check["reasons"] == ["1 elements of unknown mass"] and still.check["complete"]
