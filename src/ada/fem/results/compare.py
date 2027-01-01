"""Compare two FEA results computed on the same mesh (e.g. different loads or boundary conditions).

Fields are paired by name, step and element type; rows are paired by their key columns
(node id for nodal fields, element id + integration point for element fields), so the two
files need not list them in the same order.

A step is a load case, a mode or an increment (a whole number) or a time (any number), and is
paired by its value: see :func:`_pair_steps` for two files that write one time with different
last digits. What has no counterpart is listed in the comparison, never dropped.

NaN is "no value here". Where both results have none they are equal; a value that only one of
them has cannot be compared, and its field counts as differing. Equal infinities are equal.
"""

from __future__ import annotations

import bisect
import dataclasses
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable, Iterator, Protocol

import numpy as np

from ada.fem.results import sin_native
from ada.fem.results.field_data import ElementFieldData, NodalFieldData, step_key

if TYPE_CHECKING:
    from ada.fem.results.common import FEAResult, Mesh

FieldKey = tuple[str, float, str]  # (name, step as step_key has it, element type)

# Sesam stores results as float32, so two runs of the same case can differ in the last bits
# (~1e-7 relative). Differences below this are reported as noise, not as differences.
DEFAULT_RTOL = 1e-5

# Two files can write one time with different last digits: in single precision (6e-8 relative)
# or double, as 3 * 0.1 or as 0.1 added up three times. See _pair_steps.
STEP_RTOL = 1e-6
STEP_GAP_FRACTION = 0.1


@dataclass
class ValueGaps:
    """Where the values of a field's shared rows are not plain numbers in both results, per component."""

    in_both: np.ndarray  # number of values both have, infinities included
    only_in_base: np.ndarray  # number of values only base has (NaN in other)
    only_in_other: np.ndarray
    only_in_base_at: list[tuple]  # the first row that has one, as FieldDiff.max_diff_at; () for none
    only_in_other_at: list[tuple]
    max_abs_finite: np.ndarray | None  # the largest finite magnitude in either; None without an infinity


@dataclass
class FieldDiff:
    """The difference ``other - base`` for one field in one step, summarised per component."""

    name: str
    step: float  # an int when it is a whole number
    other_step: float
    elem_type: str
    components: list[str]
    num_points: int  # rows present in both results
    num_unmatched: int  # rows present in only one of them
    max_abs_base: np.ndarray  # per component, max |base|
    max_abs_other: np.ndarray  # per component, max |other|
    max_abs_diff: np.ndarray  # per component, max |other - base|
    max_diff_at: list[tuple]  # per component, the row key (node id / (elem id, int point)) of max_abs_diff
    #: Set when a value of the shared rows is infinite, or NaN in one result only; else None.
    gaps: ValueGaps | None = None

    @property
    def num_only_in_base(self) -> int:
        """Values of the shared rows that only base has: NaN in other."""
        return 0 if self.gaps is None else int(self.gaps.only_in_base.sum())

    @property
    def num_only_in_other(self) -> int:
        return 0 if self.gaps is None else int(self.gaps.only_in_other.sum())

    @property
    def is_compared(self) -> bool:
        """Whether anything was compared: there is a shared row, and not every value is in one result only.
        A field without a row in either result was not."""
        if self.num_points == 0:
            return False
        return not (self.num_only_in_base + self.num_only_in_other) or bool(self.gaps.in_both.any())

    @property
    def rel_diff(self) -> np.ndarray:
        """Per component, ``max |other - base|`` relative to the larger of the two fields' max (finite)
        magnitudes; infinite where an infinity is in one of them only."""
        ref = None if self.gaps is None else self.gaps.max_abs_finite
        if ref is None:
            ref = np.fmax(self.max_abs_base, self.max_abs_other)
        with np.errstate(invalid="ignore", divide="ignore"):
            return np.where(ref > 0, self.max_abs_diff / ref, np.where(self.max_abs_diff > 0, np.inf, 0.0))

    @property
    def worst_component(self) -> int:
        """Index of the component with the largest relative difference (NaN-safe)."""
        rel = np.nan_to_num(self.rel_diff, nan=-1.0, posinf=np.finfo(float).max)
        return int(np.argmax(rel)) if len(rel) else 0

    @property
    def is_identical(self) -> bool:
        if not self.is_compared or self.num_unmatched or self.num_only_in_base or self.num_only_in_other:
            return False
        return bool(np.all(np.nan_to_num(self.max_abs_diff) == 0))

    def exceeds(self, rtol: float) -> bool:
        """Whether a value in both differs by more than ``rtol`` (relative)."""
        return self.is_compared and not self.is_identical and float(self.rel_diff[self.worst_component]) > rtol


@dataclass
class FEAResultComparison:
    base: FEAResult
    other: FEAResult
    step_map: dict[float, float]
    diffs: list[FieldDiff] = field(default_factory=list)
    #: Fields that only one of the two has, at a step of ``step_map``.
    only_in_base: list[FieldKey] = field(default_factory=list)
    only_in_other: list[FieldKey] = field(default_factory=list)
    #: The fields of :meth:`to_fea_result`, when the comparison built them as it went
    #: (:func:`compare_result_streams`): its ``base`` and ``other`` then hold no fields.
    difference_fields: list | None = field(default=None, repr=False)
    #: Steps with no counterpart, so that none of their fields was compared. Empty when the caller
    #: gave the ``step_map``: what it leaves out was not asked for.
    steps_only_in_base: list[float] = field(default_factory=list)
    steps_only_in_other: list[float] = field(default_factory=list)
    #: Field names that were asked for and are in neither result.
    fields_not_found: list[str] = field(default_factory=list)
    #: Fields both have whose values can't be matched, as it isn't known which elements they are of: the
    #: field's key in base, and why.
    not_comparable: list[tuple[FieldKey, str]] = field(default_factory=list)

    def not_compared(self) -> list[FieldDiff]:
        """The fields both have of which no value was compared: no row (node or element id) is in both,
        also when neither has any, or every value is missing (NaN) in one of the two."""
        return [d for d in self.diffs if not d.is_compared]

    def num_one_sided_values(self) -> tuple[int, int]:
        """How many values only base has, and only other: NaN in the one, a value in the other."""
        return sum(d.num_only_in_base for d in self.diffs), sum(d.num_only_in_other for d in self.diffs)

    def why_nothing_compared(self) -> str:
        """Why not a single value of the two results was compared, or ``""`` when some were.

        Without one, no difference was found because none was looked for."""
        if any(d.is_compared for d in self.diffs):
            return ""
        if not self.step_map:
            return "no step of base is paired with a step of other"
        if not self.diffs and self.not_comparable:
            return f"it isn't known which elements the values are of: {self.not_comparable[0][1]}"
        if not self.diffs:
            return "no field is in both at the steps they share"
        if any(d.num_points for d in self.diffs):
            return "no value is in both: where one has a value, the other has none (NaN)"
        if any(d.num_unmatched for d in self.diffs):
            return "no row (node or element id) of a field is in both"
        return "no rows in either"

    def differing(self, rtol: float = DEFAULT_RTOL) -> list[FieldDiff]:
        """The fields whose largest relative difference exceeds ``rtol``, worst first, then those that
        have a value only one result has (NaN in the other) and no such difference."""
        out = [d for d in self.diffs if d.exceeds(rtol)]
        out.sort(key=lambda d: -float(np.nan_to_num(d.rel_diff[d.worst_component], posinf=np.inf)))
        return out + [d for d in self.diffs if (d.num_only_in_base or d.num_only_in_other) and not d.exceeds(rtol)]

    def __repr__(self):
        differing = self.differing()
        worst = ""
        if differing and differing[0].exceeds(DEFAULT_RTOL):
            d = differing[0]
            c = d.worst_component
            worst = (
                f", largest: {d.name} step {_step_text(d.step)} {d.components[c]} "
                f"|diff|={d.max_abs_diff[c]:.4g} (rel {d.rel_diff[c]:.2%})"
            )
        not_compared = len(self.not_compared()) + len(self.not_comparable)
        missing = ""
        if self.steps_only_in_base or self.steps_only_in_other:
            missing = (
                f", steps only in base={len(self.steps_only_in_base)}, "
                f"steps only in other={len(self.steps_only_in_other)}"
            )
        in_base, in_other = self.num_one_sided_values()
        if in_base or in_other:
            missing += f", values only in base={in_base}, values only in other={in_other}"
        if self.not_comparable:
            (key, reason), n = self.not_comparable[0], len(self.not_comparable)
            missing += f", elements unknown={n}: {key[0]} step {_step_text(key[1])}: {reason}"
            missing += f" (and {n - 1} more)" if n > 1 else ""
        nothing = self.why_nothing_compared()
        if nothing:
            missing += f", NOTHING COMPARED: {nothing}"
        return (
            f"FEAResultComparison(base={self.base.name!r}, other={self.other.name!r}, "
            f"steps={len(self.step_map)}, compared={len(self.diffs) - len(self.not_compared())}, differing={len(differing)}, "
            f"unmatched={len(self.only_in_base) + len(self.only_in_other) + not_compared}{missing}{worst})"
        )

    def stats(self, rtol: float = DEFAULT_RTOL, max_rows: int | None = 50) -> str:
        """A table of the fields that differ by more than ``rtol`` (relative), worst first, and one of the
        values that only one of the two has (NaN in the other).

        The first has one row per field and step, reporting its worst component, the second one per
        field, step, component and side. ``max_rows=None`` lists all of both.
        """
        base_names = self.base.step_name_map or {}
        other_names = self.other.step_name_map or {}
        lines = [
            f"Comparison: other={self.other.name!r} minus base={self.base.name!r}",
        ]
        nothing = self.why_nothing_compared()
        if nothing:
            lines.append(f"  NOTHING COMPARED: {nothing}")
        lines.append(f"  steps compared:   {len(self.step_map)}")
        for b, o in self.step_map.items():
            label = _step_label(b, base_names)
            if o != b or other_names.get(o, "") != base_names.get(b, ""):
                label += f" <-> {_step_label(o, other_names)}"
            lines.append(f"    {label}")
        for side, steps, names in (
            ("base", self.steps_only_in_base, base_names),
            ("other", self.steps_only_in_other, other_names),
        ):
            if steps:
                listed = ", ".join(_step_label(s, names) for s in steps)
                lines.append(f"  {f'steps only in {side}:':<21}{len(steps)}, not compared: {listed}")
        differing = self.differing(rtol)
        not_compared = self.not_compared()
        num_compared = len(self.diffs) - len(not_compared)
        num_identical = sum(d.is_identical for d in self.diffs)
        lines.append(f"  fields compared:  {num_compared}")
        lines.append(f"  identical:        {num_identical}")
        num_within = num_compared - num_identical - sum(d.is_compared for d in differing)
        lines.append(f"  within rtol:      {num_within} (rel <= {rtol:g})")
        lines.append(f"  differing:        {len(differing)}")
        in_base, in_other = self.num_one_sided_values()
        if in_base or in_other:
            lines.append(f"  one-sided values: {in_base} only in base, {in_other} only in other (NaN in the other one)")
        if self.only_in_base:
            lines.append(f"  only in base:     {_summarise_keys(self.only_in_base)}")
        if self.only_in_other:
            lines.append(f"  only in other:    {_summarise_keys(self.only_in_other)}")
        for label, without in (
            ("no shared rows:", [d for d in not_compared if not d.num_points]),
            ("no shared values:", [d for d in not_compared if d.num_points]),
        ):
            if without:
                lines.append(f"  {label:<18}{_summarise_keys([(d.name, d.step, d.elem_type) for d in without])}")
        by_reason: dict[str, list[FieldKey]] = {}
        for key, reason in self.not_comparable:
            by_reason.setdefault(reason, []).append(key)
        for reason, keys in by_reason.items():
            lines.append(f"  elements unknown: {_summarise_keys(keys)}, not compared: {reason}")
        if self.fields_not_found:
            lines.append(f"  in neither:       {', '.join(self.fields_not_found)}")

        rows = []
        for d in differing:
            if not d.exceeds(rtol):
                continue
            c = d.worst_component
            rows.append(
                (
                    d.name,
                    _steps_text(d),
                    d.elem_type,
                    d.components[c],
                    f"{d.max_abs_base[c]:.4g}",
                    f"{d.max_abs_other[c]:.4g}",
                    f"{d.max_abs_diff[c]:.4g}",
                    f"{d.rel_diff[c]:.2%}",
                    _place_text(d.max_diff_at[c]),
                )
            )
        header = ("field", "step", "elem type", "component", "max|base|", "max|other|", "max|diff|", "rel", "at")
        lines += _table(header, rows, max_rows)

        rows = []
        for d in differing:
            if d.gaps is None:
                continue
            for c, component in enumerate(d.components):
                for side, counts, places in (
                    ("base", d.gaps.only_in_base, d.gaps.only_in_base_at),
                    ("other", d.gaps.only_in_other, d.gaps.only_in_other_at),
                ):
                    if counts[c]:
                        place = _place_text(places[c])
                        rows.append((d.name, _steps_text(d), d.elem_type, component, side, str(counts[c]), place))
        header = ("field", "step", "elem type", "component", "only in", "values", "first at")
        lines += _table(header, rows, max_rows)
        return "\n".join(lines)

    def to_fea_result(self) -> FEAResult:
        """The difference ``other - base`` as an FEAResult on the shared mesh (e.g. to ``.show()`` it).

        One difference field per compared field and step: every load case and every load
        combination the base has (a Sesam read materialises the combinations a deck does
        not store, so they are steps like the others). Each component is diffed as it is
        stored, derived ones included: a von Mises difference is the change in von Mises.

        Steps carry the base's numbering and names. Rows present in only one result are
        left out, and a value only one has is NaN ("no value"). The model-property fields (``props.*``: material, section, thickness)
        are the base's own, not differenced -- a difference of two material ids means
        nothing, and the meshes are the same -- so the difference can still be coloured
        by section or material. The deck's sets and case names come along too.
        """
        if self.difference_fields is not None:
            return self._difference_result(list(self.difference_fields))
        base_fields = _group_fields(self.base.results)
        other_fields = _group_fields(self.other.results)
        results = []
        for d in self.diffs:
            if _is_property_field(d.name):
                continue
            base_field = base_fields[(d.name, d.step, d.elem_type)]
            other_field = other_fields[(d.name, d.other_step, d.elem_type)]
            results.append(_difference_field(base_field, _aligned_diff(base_field, other_field)))
        results += [f for f in self.base.results if _is_property_field(f.name)]
        return self._difference_result(results)

    def _difference_result(self, results: list) -> FEAResult:
        from ada.fem.results.common import FEAResult

        out = FEAResult(
            name=f"{self.other.name} - {self.base.name}",
            software=self.base.software,
            results=results,
            mesh=self.base.mesh,
            step_name_map=self.base.step_name_map,
            description=f"Difference: {self.other.name} minus {self.base.name}",
            analysis_kind=self.base.analysis_kind,
        )
        # What the Sesam readers carry beside the fields (sets, case names, superelements):
        # the difference is on the base's mesh and steps, so the base's apply.
        for attr in (
            "sesam_groups",
            "sesam_case_names",
            "sesam_result_cases",
            "sesam_super_elements",
            "sesam_fem_concepts",
        ):
            if hasattr(self.base, attr):
                setattr(out, attr, getattr(self.base, attr))
        return out

    def show(self, **kwargs):
        """Show the difference ``other - base`` in the viewer: one field per compared field, for
        every step. Each field's colour scale is centred on zero, so an unchanged model is one
        colour. ``kwargs`` go to :meth:`FEAResult.show`."""
        return self.to_fea_result().show(**kwargs)


def compare_results(
    base: FEAResult,
    other: FEAResult,
    step_map: dict[float, float] | None = None,
    fields: list[str] | None = None,
    check_mesh: bool = True,
) -> FEAResultComparison:
    """Compare ``other`` against ``base``. See :meth:`FEAResult.compare`."""
    _check_meshes(base, other, check_mesh)

    base_steps = {step_key(s): s for s in base.get_steps()}
    other_steps = {step_key(s): s for s in other.get_steps()}
    if step_map is None:
        pairs = _pair_steps(base_steps, other_steps)
    else:
        # A step is given as it is written in a table or added up by the caller: found like any other.
        in_base, in_other = _pair_steps(step_map, base_steps), _pair_steps(step_map.values(), other_steps)
        missing = [s for s in step_map if step_key(s) not in in_base]
        missing += [s for s in step_map.values() if step_key(s) not in in_other]
        if missing:
            raise ValueError(f"step_map refers to steps that do not exist: {missing}")
        pairs = {in_base[step_key(b)]: in_other[step_key(o)] for b, o in step_map.items()}

    base_fields = _group_fields(base.results, fields)
    other_fields = _group_fields(other.results, fields)
    order = base_steps if step_map is None else pairs
    comparison = FEAResultComparison(
        base=base, other=other, step_map={base_steps[s]: other_steps[pairs[s]] for s in order if s in pairs}
    )
    paired_other: set[FieldKey] = set()
    for (name, step, elem_type), base_field in base_fields.items():
        if step not in pairs:
            continue
        other_key = (name, pairs[step], elem_type)
        other_field = other_fields.get(other_key)
        if other_field is None:
            comparison.only_in_base.append((name, step, elem_type))
            continue
        paired_other.add(other_key)
        reason = _why_not_comparable(base_field, other_field)
        if reason:
            comparison.not_comparable.append(((name, step, elem_type), reason))
            continue
        comparison.diffs.append(_field_diff(base_field, other_field))
    mapped_other_steps = set(pairs.values())
    comparison.only_in_other = [k for k in other_fields if k[1] in mapped_other_steps and k not in paired_other]
    if step_map is None:
        comparison.steps_only_in_base = sorted(s for s in base_steps if s not in pairs)
        comparison.steps_only_in_other = sorted(s for s in other_steps if s not in mapped_other_steps)
    comparison.fields_not_found = _not_found(fields, {k[0] for k in (*base_fields, *other_fields)})
    return comparison


def _step_text(step) -> str:
    """``step`` as it is shown: a time without the digits that only its binary form has."""
    return str(step) if isinstance(step_key(step), int) else f"{float(step):.12g}"


def _steps_text(d: FieldDiff) -> str:
    step = _step_text(d.step)
    return step if d.step == d.other_step else f"{step}<->{_step_text(d.other_step)}"


def _place_text(at: tuple) -> str:
    return ",".join(str(x) for x in at)


def _table(header: tuple, rows: list[tuple], max_rows: int | None) -> list[str]:
    """The lines of a table after an empty one, its first ``max_rows`` rows; none without rows."""
    if not rows:
        return []
    shown = [header, *(rows if max_rows is None else rows[:max_rows])]
    widths = [max(len(row[i]) for row in shown) for i in range(len(header))]
    lines = ["", *("  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip() for row in shown)]
    if len(shown) - 1 < len(rows):
        lines.append(f"  ... {len(rows) - len(shown) + 1} more (stats(max_rows=None) lists all)")
    return lines


def _step_label(step, names: dict) -> str:
    name = names.get(step, "")
    return f"{_step_text(step)} ({name})" if name else _step_text(step)


def _pair_steps(base_steps: Iterable, other_steps: Iterable) -> dict[float, float]:
    """``{step of base: the same step of other}``, for the steps both have.

    Two whole numbers are the same step only when they are equal: load cases and modes are numbers,
    not measurements. Otherwise two values are one step when they differ by at most ``STEP_RTOL``
    (1e-6) of the larger one, and by at most ``STEP_GAP_FRACTION`` (a tenth) of the distance from
    either one to the next step in its own result. The second limit is what keeps neighbours apart,
    however close together a result writes them: a step then has at most one counterpart, and pairs
    are in the same order in both. Any other step is left unpaired.
    """
    base, other = (sorted({step_key(s) for s in steps}) for steps in (base_steps, other_steps))

    def gap(steps: list, i: int) -> float:
        return min((abs(steps[j] - steps[i]) for j in (i - 1, i + 1) if 0 <= j < len(steps)), default=math.inf)

    pairs = {}
    for i, step in enumerate(base):
        at = bisect.bisect_left(other, step)
        near = [j for j in (at - 1, at) if 0 <= j < len(other)]
        if not near:
            continue
        j = min(near, key=lambda j: abs(other[j] - step))
        found = other[j]
        if found != step:
            if isinstance(found, int) and isinstance(step, int):
                continue
            limit = min(STEP_RTOL * max(abs(step), abs(found)), STEP_GAP_FRACTION * min(gap(base, i), gap(other, j)))
            if abs(found - step) > limit:
                continue
        pairs[step] = found
    return pairs


def _not_found(asked: list[str] | None, present: set[str]) -> list[str]:
    return [name for name in dict.fromkeys(asked or ()) if name not in present]


class ResultChunks(Protocol):
    """A result read a part at a time: ``header`` is the result without its fields, and
    :meth:`iter_chunks` yields ``(key, fields)`` in ascending key order, a key's first item
    being the step of every field in that chunk.

    ``steps``, the steps of the chunks, may be left out: two results are then read through once more
    to find them, since which steps are the same depends on the ones next to them."""

    header: FEAResult

    def iter_chunks(self) -> Iterator[tuple[tuple, list]]: ...


def compare_result_streams(
    base: ResultChunks,
    other: ResultChunks | None = None,
    fields: list[str] | None = None,
    check_mesh: bool = True,
    keep_difference: bool = False,
) -> FEAResultComparison:
    """:func:`compare_results` over results read a chunk at a time, every step paired as it does.

    Only the chunk at hand and the per-field statistics are held, so the memory is that of
    the largest chunk of each result rather than of both results. ``other=None`` compares
    ``base`` with itself, reading it once. ``keep_difference`` keeps the difference fields
    for :meth:`FEAResultComparison.to_fea_result`, which is as large as one result.
    """
    base_head = base.header
    other_head = base_head if other is None else other.header
    _check_meshes(base_head, other_head, check_mesh)
    if other is None:
        acc = _StreamComparison(fields, keep_difference)
        for key, chunk in base.iter_chunks():
            acc.add(key[0], chunk, chunk)
    else:
        pairs = _pair_steps(_steps_of(base), _steps_of(other))
        acc = _StreamComparison(fields, keep_difference, pairs)
        b_iter, o_iter = iter(base.iter_chunks()), acc.at_base_steps(other.iter_chunks())
        b, o = next(b_iter, None), next(o_iter, None)
        while b is not None or o is not None:
            if o is None or (b is not None and b[0] < o[0]):
                acc.add(b[0][0], b[1], [])
                b = next(b_iter, None)
            elif b is None or o[0] < b[0]:
                acc.add(o[0][0], [], o[1])
                o = next(o_iter, None)
            else:
                acc.add(b[0][0], b[1], o[1])
                b, o = next(b_iter, None), next(o_iter, None)
    return acc.finish(base_head, other_head)


def _steps_of(chunks: ResultChunks) -> Iterable:
    steps = getattr(chunks, "steps", None)
    return [key[0] for key, _ in chunks.iter_chunks()] if steps is None else steps


class _StreamComparison:
    """:func:`compare_results`' bookkeeping, fed one chunk of each result at a time.

    A field whose counterpart is not in the other result's chunk waits until its step is
    past: chunks of one step may split the fields differently in the two results.

    ``pairs`` is :func:`_pair_steps` of the two, None for a result compared with itself. Steps
    are base's throughout: a step of the other result that is paired goes by its counterpart."""

    def __init__(self, names: list[str] | None, keep_difference: bool, pairs: dict[float, float] | None = None):
        self.to_base = {o: b for b, o in (pairs or {}).items()}
        self.names = names
        self.keep_difference = keep_difference
        self.base_steps: dict[float, object] = {}  # as the keys have it: as the result has it
        self.other_steps: dict[float, object] = {}
        self.found: set[str] = set()
        self.diffs: list[FieldDiff] = []
        self.only_in_base: list[FieldKey] = []
        self.only_in_other: list[FieldKey] = []
        self.not_comparable: list[tuple[FieldKey, str]] = []
        self.pending_base: dict[FieldKey, object] = {}
        self.pending_other: dict[FieldKey, object] = {}
        self.difference_fields: list = []
        self.property_fields: list = []
        self.step = None

    def at_base_steps(self, chunks: Iterable) -> Iterator[tuple[tuple, list]]:
        """The other result's chunks with base's steps in their keys; their order stays ascending."""
        for key, chunk in chunks:
            yield (self._base_step(key[0]), *key[1:]), chunk

    def _base_step(self, other_step) -> float:
        key = step_key(other_step)
        return self.to_base.get(key, key)

    def add(self, step: float, base_chunk: list, other_chunk: list) -> None:
        if self.step is not None and step != self.step:
            self._settle()
        self.step = step
        for f in base_chunk:
            self.base_steps.setdefault(step_key(f.step), f.step)
        for f in other_chunk:
            self.other_steps.setdefault(self._base_step(f.step), f.step)
        if self.keep_difference:
            self.property_fields += [f for f in base_chunk if _is_property_field(f.name)]

        base_fields = _group_fields(base_chunk, self.names)
        other_fields = _group_fields(other_chunk, self.names) if other_chunk is not base_chunk else base_fields
        self.found.update(k[0] for k in (*base_fields, *other_fields))
        for (name, other_step, elem_type), other_field in other_fields.items():
            self.pending_other[(name, self._base_step(other_step), elem_type)] = other_field
        for key, base_field in base_fields.items():
            other_field = self.pending_other.pop(key, None)
            if other_field is None:
                self.pending_base[key] = base_field
            else:
                self._pair(base_field, other_field)
        for key in [k for k in self.pending_base if k in self.pending_other]:
            self._pair(self.pending_base.pop(key), self.pending_other.pop(key))

    def _pair(self, base_field, other_field) -> None:
        reason = _why_not_comparable(base_field, other_field)
        if reason:
            key = (base_field.name, step_key(base_field.step), _elem_type_str(base_field))
            self.not_comparable.append((key, reason))
            return
        aligned = _aligned_diff(base_field, other_field, with_diff=self.keep_difference)
        self.diffs.append(_field_diff(base_field, other_field, aligned))
        if self.keep_difference and not _is_property_field(base_field.name):
            self.difference_fields.append(_difference_field(base_field, aligned))

    def _settle(self) -> None:
        """Fields left unpaired once their step is past are in one result only."""
        self.only_in_base += list(self.pending_base)
        self.only_in_other += [(k[0], step_key(f.step), k[2]) for k, f in self.pending_other.items()]
        self.pending_base.clear()
        self.pending_other.clear()

    def finish(self, base: FEAResult, other: FEAResult) -> FEAResultComparison:
        self._settle()
        step_map = {s: self.other_steps[key] for key, s in self.base_steps.items() if key in self.other_steps}
        comparison = FEAResultComparison(base=base, other=other, step_map=step_map, diffs=self.diffs)
        comparison.only_in_base = [k for k in self.only_in_base if k[1] in step_map]
        comparison.only_in_other = [k for k in self.only_in_other if self._base_step(k[1]) in step_map]
        comparison.steps_only_in_base = sorted(s for s in self.base_steps if s not in self.other_steps)
        comparison.steps_only_in_other = sorted(
            step_key(step) for key, step in self.other_steps.items() if key not in self.base_steps
        )
        comparison.fields_not_found = _not_found(self.names, self.found)
        comparison.not_comparable = self.not_comparable
        if self.keep_difference:
            comparison.difference_fields = self.difference_fields + self.property_fields
        return comparison


def _check_meshes(base: FEAResult, other: FEAResult, check_mesh: bool) -> None:
    if not check_mesh:
        return
    problem = mesh_difference(base.mesh, other.mesh)
    if problem:
        raise ValueError(
            f"Cannot compare {base.name!r} and {other.name!r}: the meshes differ ({problem}). "
            "compare() is for results on the same mesh; pass check_mesh=False to compare anyway."
        )


def mesh_difference(a: Mesh, b: Mesh) -> str | None:
    """A short description of how meshes ``a`` and ``b`` differ, or ``None`` if they are the same."""
    a_ids, b_ids = np.asarray(a.nodes.identifiers), np.asarray(b.nodes.identifiers)
    if len(a_ids) != len(b_ids):
        return f"{len(a_ids)} vs {len(b_ids)} nodes"
    a_order, b_order = np.argsort(a_ids, kind="stable"), np.argsort(b_ids, kind="stable")
    if not np.array_equal(a_ids[a_order], b_ids[b_order]):
        return "different node ids"
    a_xyz, b_xyz = np.asarray(a.nodes.coords)[a_order], np.asarray(b.nodes.coords)[b_order]
    scale = max(float(np.nanmax(np.abs(a_xyz))) if a_xyz.size else 0.0, 1.0)
    moved = np.flatnonzero(np.any(np.abs(a_xyz - b_xyz) > 1e-6 * scale, axis=1))
    if len(moved):
        return f"{len(moved)} node(s) at different coordinates, e.g. node {int(a_ids[a_order][moved[0]])}"

    a_conn, b_conn = _Connectivity.of(a), _Connectivity.of(b)
    if len(a_conn.labels) != len(b_conn.labels):
        return f"{len(a_conn.labels)} vs {len(b_conn.labels)} elements"
    if not np.array_equal(a_conn.labels, b_conn.labels):
        return "different element ids"
    differing = a_conn.differs_from(b_conn)
    if differing.any():
        # The first in a's element order, as a walk over its elements would report it.
        order = np.where(differing, a_conn.first_seen, np.iinfo(np.int64).max)
        return f"element {int(a_conn.labels[np.argmin(order)])} has different nodes"
    return None


@dataclass
class _Connectivity:
    """A mesh's element -> node ids, one entry per element id (a repeated id keeps its last
    definition), sorted by id: ``refs[offsets[k]:offsets[k] + lengths[k]]`` are element ``labels[k]``'s
    node ids, ``first_seen[k]`` where the id first appears in the mesh's element order."""

    labels: np.ndarray
    lengths: np.ndarray
    offsets: np.ndarray
    refs: np.ndarray
    first_seen: np.ndarray

    @classmethod
    def of(cls, mesh: Mesh) -> "_Connectivity":
        labels, lengths, refs = [], [], []
        for block in mesh.elements or []:
            ids = np.asarray(mesh.nodes.identifiers) if block.node_refs_are_indices else None
            block_labels = np.asarray(block.identifiers).astype(np.int64)
            block_refs = block.node_refs
            n = min(len(block_labels), len(block_refs))
            if isinstance(block_refs, np.ndarray) and block_refs.ndim >= 2:
                rows = block_refs[:n].reshape(n, -1)
                # Back to node ids, so two meshes with different node order still compare equal.
                rows = ids[rows.astype(int)] if ids is not None else rows
                lengths.append(np.full(n, rows.shape[1], dtype=np.int64))
                refs.append(np.asarray(rows).astype(np.int64).ravel())
            else:
                per = [np.asarray(r).ravel() for r in list(block_refs)[:n]]
                if ids is not None:
                    per = [ids[np.asarray(r, dtype=int)] for r in per]
                lengths.append(np.fromiter((r.size for r in per), dtype=np.int64, count=n))
                refs.append(np.concatenate(per).astype(np.int64) if per else np.empty(0, np.int64))
            labels.append(block_labels[:n])
        labels = np.concatenate(labels) if labels else np.empty(0, np.int64)
        lengths = np.concatenate(lengths) if lengths else np.empty(0, np.int64)
        refs = np.concatenate(refs) if refs else np.empty(0, np.int64)
        starts = np.cumsum(lengths) - lengths
        uniq, first_seen = np.unique(labels, return_index=True)
        _, last_rev = np.unique(labels[::-1], return_index=True)
        last = len(labels) - 1 - last_rev
        return cls(uniq, lengths[last], starts[last], refs, first_seen)

    def differs_from(self, other: "_Connectivity") -> np.ndarray:
        """Per element (both sorted by the same ids): whether its node ids differ."""
        differ = self.lengths != other.lengths
        same = ~differ
        n = self.lengths[same]
        total = int(n.sum())
        if total:
            within = np.arange(total, dtype=np.int64) - np.repeat(np.cumsum(n) - n, n)
            mine = self.refs[np.repeat(self.offsets[same], n) + within]
            theirs = other.refs[np.repeat(other.offsets[same], n) + within]
            bad = np.concatenate(([0], np.cumsum(mine != theirs)))
            ends = np.cumsum(n)
            differ[same] = (bad[ends] - bad[ends - n]) > 0
        return differ


def _is_property_field(name: str) -> bool:
    """A model-property field (material, section, thickness, superelement): model data
    painted like a result, the same in both results of a comparison."""
    return str(name).startswith("props.")


def _elem_type_str(f) -> str:
    """The cell type of an element field, and what its points belong to where a type has several sets of them."""
    t = getattr(f, "elem_type", None)
    cell_type = "" if t is None else str(getattr(t, "value", t))
    return " ".join(x for x in (cell_type, getattr(f, "point_set", None)) if x)


def _why_not_comparable(base_field, other_field) -> str | None:
    """Why the values of two fields can't be matched, or None when they can."""
    for side, f in (("base", base_field), ("other", other_field)):
        problem = f.why_no_rows() if isinstance(f, ElementFieldData) else None
        if problem:
            return f"in {side}, {problem}"
    return None


def _group_fields(results, names: list[str] | None = None) -> dict[FieldKey, NodalFieldData | ElementFieldData]:
    """``{(name, step, elem type): field}``; fields sharing a key are stacked into one."""
    grouped: dict[FieldKey, list] = {}
    for f in results:
        if names is not None and f.name not in names:
            continue
        grouped.setdefault((f.name, step_key(f.step), _elem_type_str(f)), []).append(f)
    out = {}
    for key, parts in grouped.items():
        if len(parts) > 1:
            parts = [p if getattr(p, "elem_labels", None) is None else _with_keyed_rows(p) for p in parts]
        if len(parts) == 1 or len({np.shape(p.values)[1] for p in parts}) != 1:
            out[key] = parts[0]
        else:
            out[key] = dataclasses.replace(parts[0], values=np.vstack([p.values for p in parts]))
    return out


def _num_key_cols(f) -> int:
    return len(getattr(f, "COLS", ["id"]))


def _rows(f) -> np.ndarray:
    """The values of ``f`` as rows of key columns, then components, whichever way the field holds them."""
    return np.asarray(f.keyed_rows() if isinstance(f, ElementFieldData) else f.values, dtype=float)


def _with_keyed_rows(f: ElementFieldData) -> ElementFieldData:
    return dataclasses.replace(f, values=f.keyed_rows(), elem_labels=None)


def _row_keys(values: np.ndarray, num_key_cols: int) -> np.ndarray:
    """One int64 key per row from its key columns (node id, or element id + integration point)."""
    keys = np.asarray(values[:, 0], dtype=np.int64)
    for col in range(1, num_key_cols):
        keys = keys * 1_000_000 + np.asarray(values[:, col], dtype=np.int64)
    return keys


def _aligned_diff(base_field, other_field, with_diff: bool = True):
    """``(key columns, other - base, base values, other values, num unmatched, gaps)`` over the shared rows.
    Without ``with_diff`` the difference is None (:func:`_field_diff` forms only what it needs)."""
    n_keys = _num_key_cols(base_field)
    a, b = _rows(base_field), _rows(other_field)
    unmatched = 0
    if a.shape != b.shape or not np.array_equal(a[:, :n_keys], b[:, :n_keys]):
        ka, kb = _row_keys(a, n_keys), _row_keys(b, n_keys)
        _, ia, ib = np.intersect1d(ka, kb, assume_unique=False, return_indices=True)
        ia, ib = np.sort(ia), ib[np.argsort(ia)]
        unmatched = len(a) + len(b) - 2 * len(ia)
        a, b = a[ia], b[ib]
    n_cols = min(a.shape[1], b.shape[1])
    a_vals, b_vals, keys = a[:, n_keys:n_cols], b[:, n_keys:n_cols], a[:, :n_keys]
    diff = None
    if with_diff:
        with np.errstate(invalid="ignore"):  # inf - inf
            diff = b_vals - a_vals
    return keys, diff, a_vals, b_vals, unmatched, _value_gaps(a, b, n_keys, n_cols)


def _all_finite(x: np.ndarray) -> bool:
    """Whether ``x`` has neither NaN nor infinity. False for numbers whose squares overflow too, which
    only costs the caller its closer look."""
    flat = x.ravel(order="K")
    with np.errstate(all="ignore"):
        return bool(np.isfinite(np.dot(flat, flat)))  # several times faster than isfinite(x).all()


def _value_gaps(a: np.ndarray, b: np.ndarray, n_keys: int, n_cols: int) -> ValueGaps | None:
    """The gaps in columns ``n_keys`` to ``n_cols`` of base's rows ``a`` and other's ``b``; None when
    there is no infinity and no value is missing (NaN) in one of them only."""
    if _all_finite(a) and _all_finite(b):
        return None
    # Masks of whole rows, which lie in one piece, and only then the columns: several times faster.
    nan_a, nan_b = np.isnan(a), np.isnan(b)
    infinite = any(
        np.count_nonzero(nan) + np.count_nonzero(np.isfinite(x)) < x.size for nan, x in ((nan_a, a), (nan_b, b))
    )
    nan_a, nan_b = nan_a[:, n_keys:n_cols], nan_b[:, n_keys:n_cols]
    if not infinite and np.array_equal(nan_a, nan_b):
        return None

    def one_sided(mask: np.ndarray) -> tuple[np.ndarray, list[tuple]]:
        counts = np.count_nonzero(mask, axis=0)
        places = [tuple(int(x) for x in a[mask[:, c].argmax(), :n_keys]) if n else () for c, n in enumerate(counts)]
        return counts, places

    only_a, only_a_at = one_sided(nan_b & ~nan_a)
    only_b, only_b_at = one_sided(nan_a & ~nan_b)
    in_both = np.count_nonzero(~(nan_a | nan_b), axis=0)
    max_abs_finite = None
    if infinite:
        values = (x[:, n_keys:n_cols] for x in (a, b))
        max_abs_finite = np.maximum(*(np.abs(x).max(axis=0, initial=0.0, where=np.isfinite(x)) for x in values))
    return ValueGaps(in_both, only_a, only_b, only_a_at, only_b_at, max_abs_finite)


def _nanmax_abs(x: np.ndarray) -> np.ndarray:
    """Per column, the largest magnitude ignoring NaN; NaN where a column is all NaN."""
    if x.shape[0] == 0:
        return np.full(x.shape[1], np.nan)
    with np.errstate(invalid="ignore"):
        # max |x| = max(max x, -min x), without an |x| copy; abs() turns a -0.0 into 0.0.
        out = np.abs(np.maximum(x.max(axis=0), -x.min(axis=0)))
        nan = np.isnan(out)
        if nan.any():
            # fmax skips NaN unless both operands are NaN.
            out[nan] = np.fmax.reduce(np.abs(x[:, nan]), axis=0)
    return out


def _difference_field(base_field, aligned):
    """``aligned`` (:func:`_aligned_diff`) as a field like base's. Its difference is changed in place."""
    keys, diff, a_vals, b_vals, _, gaps = aligned
    if gaps is not None:
        diff[a_vals == b_vals] = 0.0  # equal infinities, whose difference is NaN
    rows = np.column_stack((keys, diff))
    if isinstance(base_field, ElementFieldData):
        rows = base_field.with_keyed_rows(rows)
    return dataclasses.replace(base_field, values=rows, difference=True)


def _field_diff(base_field, other_field, aligned=None) -> FieldDiff:
    keys, diff, a_vals, b_vals, unmatched, gaps = (
        aligned if aligned is not None else _aligned_diff(base_field, other_field, with_diff=False)
    )
    native = sin_native.kernels()
    if native is not None and a_vals.ndim == 2 and a_vals.shape[0] and a_vals.dtype == b_vals.dtype == np.float64:
        # One pass over both tables instead of numpy's several per statistic; the same values.
        max_abs_base, max_abs_other, max_abs_diff, first_max = native.field_stats(a_vals, b_vals)
        at = [
            () if np.isnan(max_abs_diff[c]) else tuple(int(x) for x in keys[first_max[c]])
            for c in range(len(first_max))
        ]
        return _make_field_diff(
            base_field, other_field, keys, unmatched, max_abs_base, max_abs_other, max_abs_diff, at, gaps
        )
    if diff is None:
        with np.errstate(invalid="ignore"):
            diff = b_vals - a_vals
    max_abs_diff = _nanmax_abs(diff)
    at = []
    if diff.ndim == 2 and diff.shape[0]:
        # The first row holding each column's largest magnitude, as nanargmax finds it.
        first_max = np.argmax((diff == max_abs_diff) | (diff == -max_abs_diff), axis=0)
        for c in range(diff.shape[1]):
            at.append(() if np.isnan(max_abs_diff[c]) else tuple(int(x) for x in keys[first_max[c]]))
    else:
        for c in range(diff.shape[1]):
            col = np.abs(diff[:, c])
            if col.size == 0 or np.all(np.isnan(col)):
                at.append(())
                continue
            at.append(tuple(int(x) for x in keys[int(np.nanargmax(col))]))
    return _make_field_diff(
        base_field, other_field, keys, unmatched, _nanmax_abs(a_vals), _nanmax_abs(b_vals), max_abs_diff, at, gaps
    )


def _make_field_diff(base_field, other_field, keys, unmatched, max_abs_base, max_abs_other, max_abs_diff, at, gaps):
    n_comp = len(max_abs_diff)
    components = list(base_field.components or [])[:n_comp]
    components += [str(i) for i in range(len(components), n_comp)]
    return FieldDiff(
        name=base_field.name,
        step=step_key(base_field.step),
        other_step=step_key(other_field.step),
        elem_type=_elem_type_str(base_field),
        components=components,
        num_points=len(keys),
        num_unmatched=unmatched,
        max_abs_base=max_abs_base,
        max_abs_other=max_abs_other,
        max_abs_diff=max_abs_diff,
        max_diff_at=at,
        gaps=gaps,
    )


def _summarise_keys(keys: list[FieldKey], limit: int = 5) -> str:
    names = sorted({k[0] for k in keys})
    shown = ", ".join(names[:limit]) + (", ..." if len(names) > limit else "")
    return f"{len(keys)} field/step(s): {shown}"
