"""A lazy-case planner is found whatever spelling of the suffix it was registered under."""

import pytest

from ada.fem.results.artefacts import readers


@pytest.fixture
def planners(monkeypatch):
    monkeypatch.setattr(readers, "_LAZY_PLANNERS", dict(readers._LAZY_PLANNERS))
    return readers._LAZY_PLANNERS


@pytest.mark.parametrize("spelling", ["sin", ".SIN", "SIN", " .Sin "])
def test_planner_registered_under_any_spelling_is_found(planners, spelling, tmp_path):
    readers.register_lazy_case_planner(spelling, lambda path: [7, 8])

    assert set(planners) == {".sin"}
    assert readers.lazy_base_steps(tmp_path / "results.sin") == [7, 8]
    assert readers.lazy_base_steps(tmp_path / "RESULTS.SIN") == [7, 8]


@pytest.mark.parametrize("spelling", ["xyz", ".XYZ"])
def test_new_suffix_is_registered_normalised(planners, spelling, tmp_path):
    readers.register_lazy_case_planner(spelling, lambda path: [1])

    assert ".xyz" in planners
    assert readers.lazy_base_steps(tmp_path / "a.XYZ") == [1]


@pytest.mark.parametrize("empty", ["", ".", "  "])
def test_empty_suffix_is_refused(planners, empty):
    with pytest.raises(ValueError):
        readers.register_lazy_case_planner(empty, lambda path: None)
    with pytest.raises(ValueError):
        readers.register_stream_reader(empty, lambda path: None)
