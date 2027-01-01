"""Which steps of two results are compared with each other, whole and a chunk at a time: times, load
cases, one time written with different last digits, and steps only one of the two has."""

from __future__ import annotations

import numpy as np
import pytest

from ada.fem.results.artefacts import FEAResultStreamAdapter
from ada.fem.results.common import FEAResult, FemNodes, Mesh
from ada.fem.results.compare import _pair_steps, compare_result_streams, compare_results
from ada.fem.results.field_data import NodalFieldData

NODES = np.arange(1.0, 4.0)


WHOLE_STEPS = [
    "Comparison: other='b' minus base='a'",
    "  steps compared:   2",
    "    1 (LC1)",
    "    2 (LC2)",
    "  fields compared:  2",
    "  identical:        0",
    "  within rtol:      0 (rel <= 1e-05)",
    "  differing:        2",
    "",
    "  field  step  elem type  component  max|base|  max|other|  max|diff|  rel     at",
    "  U      1                X          2          3           1          33.33%  3",
    "  U      2                X          2          3           1          33.33%  3",
]


def _field(step, value, name="U", nodes=NODES):
    """Node 1 holds 0, node 2 ``value`` and node 3 twice that."""
    return NodalFieldData(name, step, ["X"], np.column_stack((nodes, value * np.arange(3.0))))


def _result(name, fields, step_names=None):
    mesh = Mesh(elements=[], nodes=FemNodes(coords=np.zeros((3, 3)), identifiers=np.arange(1, 4)))
    return FEAResult(name, "test", list(fields), mesh, step_name_map=step_names)


class _Chunks:
    """A result as one chunk for each field; ``steps`` is left out, as a reader may."""

    def __init__(self, result):
        self.header = _result(result.name, [], result.step_name_map)
        self._fields = sorted(result.results, key=lambda f: f.step)

    def iter_chunks(self):
        for rank, f in enumerate(self._fields):
            yield (f.step, rank), [f]


class _ChunksWithSteps(_Chunks):
    """The same, read once only: its ``steps`` say what the pairing needs."""

    def __init__(self, result):
        super().__init__(result)
        self.steps = result.get_steps()
        self.reads = 0

    def iter_chunks(self):
        self.reads += 1
        assert self.reads == 1
        yield from super().iter_chunks()


def _compare(base, other, fields=None):
    """The comparison, after checking that every way of making it gives the same one."""
    whole = compare_results(base, other, fields=fields)
    for chunks in (_Chunks, _ChunksWithSteps):
        streamed = compare_result_streams(chunks(base), chunks(other), fields=fields, keep_difference=True)
        assert repr(streamed) == repr(whole)
        assert streamed.stats(max_rows=None) == whole.stats(max_rows=None)
        for attr in ("step_map", "only_in_base", "only_in_other", "steps_only_in_base", "steps_only_in_other"):
            assert getattr(streamed, attr) == getattr(whole, attr), attr
        kept, formed = (
            sorted((f.step, f.name, f.values.tolist()) for f in c.to_fea_result().results) for c in (streamed, whole)
        )
        assert kept == formed
    return whole


@pytest.mark.parametrize("steps", [[0.25, 0.5, 0.75], [0, 0.25, 0.5], [0.0, 0.5, 1.0, 1.5], [1, 2, 3]])
def test_every_step_is_compared_with_its_own(steps):
    base = _result("a", [_field(s, 10.0) for s in steps])
    # Node 3 differs by 2 * 1, 2 * 2, ... from one step to the next.
    other = _result("b", [_field(s, 10.0 + i) for i, s in enumerate(steps, start=1)])
    comparison = _compare(base, other)

    assert [(d.step, d.other_step, d.num_points) for d in comparison.diffs] == [(s, s, 3) for s in steps]
    assert [d.max_abs_diff.tolist() for d in comparison.diffs] == [[2.0 * i] for i in range(1, len(steps) + 1)]
    assert len(comparison.differing()) == len(steps)
    assert comparison.why_nothing_compared() == ""


def test_equal_results_at_times_are_compared_and_equal():
    steps = [0.25, 0.5, 0.75]
    comparison = _compare(*(_result(n, [_field(s, 1.0) for s in steps]) for n in "ab"))

    assert len(comparison.diffs) == 3
    assert all(d.is_identical for d in comparison.diffs)
    assert comparison.why_nothing_compared() == ""


def test_a_result_compared_with_itself_keeps_its_times():
    result = _result("a", [_field(s, 1.0) for s in (0.25, 0.5)])
    comparison = compare_result_streams(_Chunks(result))

    assert repr(comparison) == repr(result.compare(result))
    assert [d.step for d in comparison.diffs] == [0.25, 0.5]


def test_a_time_is_shown_as_one():
    times = [0.25, 0.1 + 0.1 + 0.1]
    comparison = _compare(*(_result(n, [_field(s, v) for s in times]) for n, v in (("a", 1.0), ("b", 2.0))))

    assert "step 0.25 X" in repr(comparison)
    rows = comparison.stats().splitlines()
    assert rows[2:4] == ["    0.25", "    0.3"]
    assert [row.split()[1] for row in rows[-2:]] == ["0.25", "0.3"]


def test_the_difference_has_the_times_of_base():
    a, b = (_result(n, [_field(s, v) for s in (0.0, 0.25, 0.5)]) for n, v in (("a", 1.0), ("b", 1.5)))
    diff = a.compare(b).to_fea_result()

    assert [(f.step, f.values[2, 1]) for f in diff.results] == [(0.0, 1.0), (0.25, 1.0), (0.5, 1.0)]
    (spec,) = FEAResultStreamAdapter(diff).field_specs()
    assert list(spec.step_values) == [0.0, 0.25, 0.5]


def test_whole_steps_are_shown_as_numbers_and_load_cases_by_name():
    names = {1: "LC1", 2: "LC2"}
    a, b = (_result(n, [_field(s, v) for s in (1, 2)], names) for n, v in (("a", 1.0), ("b", 1.5)))

    for comparison in (a.compare(b), compare_result_streams(_Chunks(a), _Chunks(b))):
        assert repr(comparison) == (
            "FEAResultComparison(base='a', other='b', steps=2, compared=2, differing=2, unmatched=0, "
            "largest: U step 1 X |diff|=1 (rel 33.33%))"
        )
        assert comparison.stats().splitlines() == WHOLE_STEPS


# ── one time, different last digits ───────────────────────────────────────


@pytest.mark.parametrize(
    "base,other",
    [
        ([0.1, 0.2, 0.1 + 0.1 + 0.1], [0.1, 0.2, 0.3]),
        ([0.1, 0.2, 0.3], [float(np.float32(t)) for t in (0.1, 0.2, 0.3)]),
        (np.cumsum([0.1] * 10).tolist()[-2:], [0.9, 1]),  # 0.9999999999999999 and the whole number 1
    ],
)
def test_one_time_with_other_last_digits_is_one_step(base, other):
    assert base != other
    a, b = _result("a", [_field(s, 1.0) for s in base]), _result("b", [_field(s, 1.5) for s in other])
    for x, y, x_steps, y_steps in ((a, b, base, other), (b, a, other, base)):
        comparison = _compare(x, y)
        assert comparison.step_map == dict(zip(x_steps, y_steps))
        assert [(d.step, d.other_step) for d in comparison.diffs] == list(zip(x_steps, y_steps))
        assert (comparison.steps_only_in_base, comparison.steps_only_in_other) == ([], [])


def test_times_further_apart_than_the_tolerance_are_two_steps():
    assert _pair_steps([1.5], [1.5 * (1 + 5e-7)])
    assert not _pair_steps([1.5], [1.5 * (1 + 2e-6)])


def test_neighbouring_times_are_never_joined():
    """Steps 1e-6 apart at time 10 are closer together than 1e-6 of their value."""
    steps = [10 + i * 1e-6 for i in range(1, 6)]
    assert _pair_steps(steps, steps) == {s: s for s in steps}
    assert _pair_steps(steps[::2], steps[1::2]) == {}
    # Only the rounding of the same step, far below the distance between two, is taken as the same.
    assert _pair_steps(steps, [s + 1e-9 for s in steps]) == {s: s + 1e-9 for s in steps}
    assert _pair_steps(steps, [s + 4e-7 for s in steps]) == {}


def test_whole_numbers_are_the_same_step_only_when_equal():
    assert _pair_steps([10_000_001], [10_000_002]) == {}
    assert _pair_steps([1, 2.0], [1.0, 3]) == {1: 1}


def test_a_given_step_map_finds_times_and_keeps_to_the_steps_it_names():
    a = _result("a", [_field(s, 1.0) for s in (0.1, 0.2, 0.1 + 0.1 + 0.1)])
    b = _result("b", [_field(s, 1.5) for s in (1, 2, 3)])
    comparison = a.compare(b, step_map={0.3: 2})

    assert [(d.step, d.other_step) for d in comparison.diffs] == [(0.1 + 0.1 + 0.1, 2)]
    assert comparison.steps_only_in_base == comparison.steps_only_in_other == []
    with pytest.raises(ValueError, match=r"steps that do not exist: \[0.4\]"):
        a.compare(b, step_map={0.4: 2})


# ── what could not be compared is said ────────────────────────────────────


@pytest.mark.parametrize(
    "base,other,only_base,only_other",
    [([0.25, 0.5], [0.5, 0.75], "0.25", "0.75"), ([1, 2, 3], [1, 2, 4], "3", "4")],
)
def test_a_step_only_one_side_has_is_listed_there(base, other, only_base, only_other):
    comparison = _compare(_result("a", [_field(s, 1.0) for s in base]), _result("b", [_field(s, 1.0) for s in other]))

    assert comparison.steps_only_in_base == [float(only_base)]
    assert comparison.steps_only_in_other == [float(only_other)]
    assert "steps only in base=1, steps only in other=1" in repr(comparison)
    assert f"  steps only in base:  1, not compared: {only_base}" in comparison.stats().splitlines()
    assert f"  steps only in other: 1, not compared: {only_other}" in comparison.stats().splitlines()


def test_a_field_only_one_side_has_at_a_time_is_listed_with_it():
    other_time = float(np.float32(0.3))
    a = _result("a", [_field(0.3, 1.0), _field(0.3, 1.0, name="V")])
    b = _result("b", [_field(other_time, 1.0), _field(other_time, 1.0, name="W")])
    comparison = _compare(a, b)

    assert comparison.only_in_base == [("V", 0.3, "")]
    assert comparison.only_in_other == [("W", other_time, "")]


@pytest.mark.parametrize(
    "other,fields,reason",
    [
        ([_field(0.5, 1.0)], None, "no step of base is paired with a step of other"),
        ([], None, "no step of base is paired with a step of other"),
        ([_field(0.25, 1.0, name="V")], None, "no field is in both at the steps they share"),
        ([_field(0.25, 1.0)], ["V"], "no field is in both at the steps they share"),
        ([_field(0.25, 1.0, nodes=NODES + 10)], None, "no row (node or element id) of a field is in both"),
    ],
)
def test_nothing_compared_is_not_reported_as_no_difference(other, fields, reason):
    comparison = _compare(_result("a", [_field(0.25, 1.0)]), _result("b", other), fields)

    assert comparison.why_nothing_compared() == reason
    assert f"NOTHING COMPARED: {reason}" in repr(comparison)
    assert "compared=0, differing=0" in repr(comparison)
    assert f"  NOTHING COMPARED: {reason}" in comparison.stats().splitlines()


def test_a_field_name_in_neither_result_is_named():
    a, b = (_result(n, [_field(0.25, 1.0)]) for n in "ab")
    comparison = _compare(a, b, ["U", "typo"])

    assert comparison.fields_not_found == ["typo"]
    assert "  in neither:       typo" in comparison.stats().splitlines()
    assert comparison.why_nothing_compared() == ""
