"""Prescribed displacements of two parts whose sets share a name: each part's own, in model data and in the steps."""

import pytest

import ada
from ada.api.nodes import Node
from ada.fem import Bc, FemSet, StepEigen, StepImplicitStatic
from ada.fem.constraints import BC_LOAD_CASE
from ada.fem.formats import conversion_report
from ada.fem.formats.abaqus.read.lexer import iter_keywords
from ada.fem.formats.abaqus.write.writer import to_fem as write_abaqus
from ada.fem.loads import LoadCase


def _model(values, step, cases=(None, None)) -> ada.Assembly:
    """One node in each of two parts, in a set "edge" of each; dof 3 supported (None) or prescribed."""
    a = ada.Assembly("a")
    for name, value, case in zip("AB", values, cases):
        p = ada.Part(name)
        a.add_part(p)
        node = p.fem.nodes.add(Node((0, 0, 0), 1, parent=p.fem))
        fs = p.fem.add_set(FemSet("edge", [node], "nset"))
        md = None if case is None else {BC_LOAD_CASE: case}
        p.fem.add_bc(Bc(f"bc{name}", fs, [3], magnitudes=[value], metadata=md))
    a.fem.add_step(step)
    return a


def _boundaries(a, tmp_path) -> tuple[list[str], list[str], list]:
    """The *Boundary data lines of the model data and of the steps, and the findings."""
    with conversion_report.collect() as report:
        write_abaqus(a, "m", tmp_path)
    text = (tmp_path / "m.inp").read_text()
    at = text.index("*Step")
    lines = [
        ["".join(line.split()) for block in iter_keywords(part, "BOUNDARY") for line in block.data_lines]
        for part in (text[:at], text[at:])
    ]
    return *lines, [f for f in report.findings if f.keyword == "*Boundary"]


def test_both_parts_are_held_and_both_get_their_value(tmp_path):
    model, step, findings = _boundaries(_model((0.02, 0.05), StepImplicitStatic("s")), tmp_path)
    assert model == ["A-1.edge,3,3", "B-1.edge,3,3"]
    assert step == ["A-1.edge,3,3,0.02", "B-1.edge,3,3,0.05"]
    assert not findings


def test_a_support_on_one_part_does_not_stand_for_the_other_parts(tmp_path):
    """No static step: the value is written nowhere, and the finding says the dof is held at zero. It is."""
    model, step, (finding,) = _boundaries(_model((None, 0.05), StepEigen("eig", num_eigen_modes=2)), tmp_path)
    assert model == ["A-1.edge,3,3", "B-1.edge,3,3"]
    assert step == []
    assert finding.subject == "bcB" and "held at zero" in finding.reason


def test_a_support_on_one_part_and_a_value_on_the_other_in_a_static_step(tmp_path):
    model, step, findings = _boundaries(_model((None, 0.05), StepImplicitStatic("s")), tmp_path)
    assert model == ["A-1.edge,3,3", "B-1.edge,3,3"]
    assert step == ["B-1.edge,3,3,0.05"]
    assert not findings


def test_another_cases_value_is_set_back_to_zero_on_its_own_part(tmp_path):
    a = _model((0.02, 0.05), StepImplicitStatic("one"), cases=("one", "two"))
    a.fem.add_step(StepImplicitStatic("two"))
    _, steps, findings = _boundaries(a, tmp_path)
    assert steps == ["A-1.edge,3,3,0.02", "B-1.edge,3,3,0.", "B-1.edge,3,3,0.05", "A-1.edge,3,3,0."]
    assert not findings


def test_both_values_are_in_a_load_case(tmp_path):
    step = StepImplicitStatic("s")
    step.add_loadcase(LoadCase("lc", "", []))
    _, written, findings = _boundaries(_model((0.02, 0.05), step), tmp_path)
    assert written == ["A-1.edge,3,3,0.02", "B-1.edge,3,3,0.05"]
    assert not findings


@pytest.mark.parametrize("second", [0.05, 0.02])
def test_two_values_on_one_set_are_still_reported(tmp_path, second):
    a = _model((0.02, 0.03), StepImplicitStatic("s"))
    fem = a.get_part("A").fem
    fem.add_bc(Bc("again", fem.nsets["edge"], [3], magnitudes=[second]))
    _, step, (finding,) = _boundaries(a, tmp_path)
    assert step == ["A-1.edge,3,3,0.02", "B-1.edge,3,3,0.03"]
    assert finding.subject == "again" and "load case" not in finding.reason
