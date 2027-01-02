"""Values that are NaN (no value) or infinite in one of two results, or in both."""

from __future__ import annotations

import numpy as np
import pytest

from ada.fem.results import sin_native
from ada.fem.results.field_data import NodalFieldData

from .comparing import compare_every_way, make_result

NAN, INF = np.nan, np.inf


@pytest.fixture(autouse=True, params=["kernels", "numpy"])
def statistics_by(request, monkeypatch):
    monkeypatch.setenv("ADA_SIN_NATIVE", "1" if request.param == "kernels" else "0")
    if request.param == "kernels" and not sin_native.available():
        pytest.skip("the installed adacpp has no comparison kernels")


def _result(name, *columns, step=1):
    """Nodes 1, 2, ... with the given columns as components A, B, ..."""
    values = np.column_stack((np.arange(1.0, len(columns[0]) + 1), *columns))
    return make_result(name, [NodalFieldData("U", step, list("ABC"[: len(columns)]), values)])


def _table(comparison, first_column="field"):
    """The rows of the last table of ``stats()``, split at the spaces."""
    lines = comparison.stats().splitlines()
    start = max(i for i, line in enumerate(lines) if line.split()[:1] == [first_column])
    return [line.split() for line in lines[start:]]


@pytest.mark.parametrize("swapped", [False, True])
def test_a_value_only_one_side_has_is_a_difference(swapped):
    full, gap = _result("a", [1, 2, 3], step=0.25), _result("b", [1, NAN, 3], step=0.25)
    comparison = compare_every_way(gap, full) if swapped else compare_every_way(full, gap)
    (d,) = comparison.diffs

    assert not d.is_identical
    assert d.is_compared
    assert comparison.differing() == [d]
    assert comparison.num_one_sided_values() == ((0, 1) if swapped else (1, 0))
    assert comparison.why_nothing_compared() == ""
    counts = "values only in base=0, values only in other=1" if swapped else None
    assert (counts or "values only in base=1, values only in other=0") in repr(comparison)
    assert "compared=1, differing=1, unmatched=0" in repr(comparison)
    # Node 2 is the place.
    assert _table(comparison)[1:] == [["U", "0.25", "A", "other" if swapped else "base", "1", "2"]]
    np.testing.assert_array_equal(comparison.to_fea_result().results[0].values, [[1, 0], [2, NAN], [3, 0]])


@pytest.mark.parametrize("base,other,sides", [([1, 2, 3], [NAN] * 3, (3, 0)), ([1, NAN, NAN], [NAN, 2, 3], (1, 2))])
def test_a_field_without_a_value_in_both_is_not_compared(base, other, sides):
    comparison = compare_every_way(_result("a", base), _result("b", other))

    assert comparison.num_one_sided_values() == sides
    assert len(comparison.differing()) == 1
    assert "compared=0, differing=1, unmatched=1" in repr(comparison)
    reason = "no value is in both: where one has a value, the other has none (NaN)"
    assert comparison.why_nothing_compared() == reason
    lines = comparison.stats().splitlines()
    assert lines[1] == f"  NOTHING COMPARED: {reason}"
    assert "  within rtol:      0 (rel <= 1e-05)" in lines
    assert "  no shared values: 1 field/step(s): U" in lines


def test_each_component_and_side_is_listed():
    base = _result("a", [NAN, 1, 1, 1], [1, 1, 1, 1])
    other = _result("b", [1, 1, NAN, NAN], [1, 1, 1, 1.5])
    comparison = compare_every_way(base, other)

    # B differs by 0.5 of 1.5, A has one value only in other and two only in base.
    assert comparison.num_one_sided_values() == (2, 1)
    assert "largest: U step 1 B |diff|=0.5 (rel 33.33%)" in repr(comparison)
    assert ["U", "1", "B", "1", "1.5", "0.5", "33.33%", "4"] in [x.split() for x in comparison.stats().splitlines()]
    assert _table(comparison)[1:] == [["U", "1", "A", "base", "2", "3"], ["U", "1", "A", "other", "1", "1"]]


def test_fields_that_differ_come_before_those_with_a_value_missing():
    def result(name, u, v):
        return make_result(name, [NodalFieldData(n, 1, ["X"], np.array([[1.0, x], [2.0, 1]])) for n, x in u + v])

    a, b = result("a", [("U", 1.0)], [("V", 1.0)]), result("b", [("U", NAN)], [("V", 2.0)])
    assert [d.name for d in compare_every_way(a, b).differing()] == ["V", "U"]


@pytest.mark.parametrize("values", [[NAN, 1, 2], [NAN, NAN, NAN], [INF, 1, 2], [-INF, -INF, -INF]])
def test_the_same_gaps_and_infinities_in_both_are_equal(values):
    comparison = compare_every_way(_result("a", values), _result("b", values))

    assert comparison.diffs[0].is_identical
    assert comparison.differing() == []
    assert comparison.why_nothing_compared() == ""
    assert "compared=1, differing=0, unmatched=0)" in repr(comparison)
    expected = [NAN if np.isnan(v) else 0 for v in values]
    np.testing.assert_array_equal(comparison.to_fea_result().results[0].values[:, 1], expected)


@pytest.mark.parametrize("other", [[-INF, 1, 1], [5, 1, 1]])
def test_an_infinity_in_one_side_differs_without_bound(other):
    comparison = compare_every_way(_result("a", [INF, 1, 1]), _result("b", other))

    (d,) = comparison.differing()
    assert (d.max_abs_diff[0], d.rel_diff[0], d.max_diff_at[0]) == (INF, INF, (1,))


def test_an_infinity_in_both_does_not_hide_another_difference():
    (d,) = compare_every_way(_result("a", [INF, 1, 1]), _result("b", [INF, 2, 1])).differing()

    assert (d.max_abs_diff[0], d.rel_diff[0], d.max_diff_at[0]) == (1.0, 0.5, (2,))
    assert d.max_abs_base[0] == INF


def test_an_infinity_only_one_side_has_is_a_missing_value():
    comparison = compare_every_way(_result("a", [INF, 1, 1]), _result("b", [NAN, 1, 1]))
    assert comparison.num_one_sided_values() == (1, 0)


def test_numbers_too_large_to_square_are_ordinary_values():
    comparison = compare_every_way(_result("a", [1e200, 1]), _result("b", [2e200, 1]))
    assert comparison.diffs[0].gaps is None
    assert comparison.diffs[0].rel_diff[0] == 0.5


@pytest.mark.parametrize("n_components", [0, 1])
def test_a_field_without_a_row_in_either_is_not_compared(n_components):
    a, b = (make_result(n, [NodalFieldData("E", 1, ["X"], np.empty((0, 1 + n_components)))]) for n in "ab")
    comparison = compare_every_way(a, b)

    assert comparison.differing() == []
    assert not comparison.diffs[0].is_identical
    assert "compared=0, differing=0, unmatched=1, NOTHING COMPARED: no rows in either)" in repr(comparison)
    assert comparison.stats().splitlines()[1:] == [
        "  NOTHING COMPARED: no rows in either",
        "  steps compared:   1",
        "    1",
        "  fields compared:  0",
        "  identical:        0",
        "  within rtol:      0 (rel <= 1e-05)",
        "  differing:        0",
        "  no shared rows:   1 field/step(s): E",
    ]


def test_an_empty_field_beside_an_equal_one_is_listed_and_no_difference():
    fields = [("E", np.empty((0, 2))), ("U", np.array([[1.0, 5.0]]))]
    a, b = (make_result(n, [NodalFieldData(name, 1, ["X"], v) for name, v in fields]) for n in "ab")
    comparison = compare_every_way(a, b)

    assert comparison.why_nothing_compared() == ""
    assert "compared=1, differing=0, unmatched=1)" in repr(comparison)
    lines = comparison.stats().splitlines()
    assert {"  fields compared:  1", "  identical:        1", "  no shared rows:   1 field/step(s): E"} <= set(lines)
