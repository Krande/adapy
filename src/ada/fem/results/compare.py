"""Compare two FEA results computed on the same mesh (e.g. different loads or boundary conditions).

Fields are paired by name, step and element type; rows are paired by their key columns
(node id for nodal fields, element id + integration point for element fields), so the two
files need not list them in the same order.

A step is a load case, a mode or an increment (a whole number) or a time (any number), and is
paired by its value: see :func:`_pair_steps` for two files that write one time with different
last digits. What has no counterpart is listed in the comparison, never dropped.
"""

from __future__ import annotations

import bisect
import dataclasses
import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Iterable, Iterator, Protocol

import numpy as np

from ada.fem.results import sin_native
from ada.fem.results.field_data import ElementFieldData, NodalFieldData

if TYPE_CHECKING:
    from ada.fem.results.common import FEAResult, Mesh

FieldKey = tuple[str, float, str]  # (name, step as _step_key has it, element type)

# Sesam stores results as float32, so two runs of the same case can differ in the last bits
# (~1e-7 relative). Differences below this are reported as noise, not as differences.
DEFAULT_RTOL = 1e-5

# Two files can write one time with different last digits: in single precision (6e-8 relative)
# or double, as 3 * 0.1 or as 0.1 added up three times. See _pair_steps.
STEP_RTOL = 1e-6
STEP_GAP_FRACTION = 0.1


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

    @property
    def rel_diff(self) -> np.ndarray:
        """Per component, ``max |other - base|`` relative to the larger of the two fields' max magnitudes."""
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
        return self.num_unmatched == 0 and bool(np.all(np.nan_to_num(self.max_abs_diff) == 0))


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

    def without_shared_rows(self) -> list[FieldDiff]:
        """The fields both have whose rows (node or element ids) are all different: no value of them was compared."""
        return [d for d in self.diffs if d.num_points == 0 and d.num_unmatched > 0]

    def why_nothing_compared(self) -> str:
        """Why not a single value of the two results was compared, or ``""`` when some were.

        Without one, no difference was found because none was looked for."""
        if any(d.num_points for d in self.diffs):
            return ""
        if not self.step_map:
            return "no step of base is paired with a step of other"
        if not self.diffs:
            return "no field is in both at the steps they share"
        return "no row (node or element id) of a field is in both"

    def differing(self, rtol: float = DEFAULT_RTOL) -> list[FieldDiff]:
        """The compared fields whose largest relative difference exceeds ``rtol``, worst first."""
        out = [d for d in self.diffs if not d.is_identical and float(d.rel_diff[d.worst_component]) > rtol]
        return sorted(out, key=lambda d: -float(np.nan_to_num(d.rel_diff[d.worst_component], posinf=np.inf)))

    def __repr__(self):
        differing = self.differing()
        worst = ""
        if differing:
            d = differing[0]
            c = d.worst_component
            worst = (
                f", largest: {d.name} step {_step_text(d.step)} {d.components[c]} "
                f"|diff|={d.max_abs_diff[c]:.4g} (rel {d.rel_diff[c]:.2%})"
            )
        no_rows = len(self.without_shared_rows())
        missing = ""
        if self.steps_only_in_base or self.steps_only_in_other:
            missing = (
                f", steps only in base={len(self.steps_only_in_base)}, "
                f"steps only in other={len(self.steps_only_in_other)}"
            )
        nothing = self.why_nothing_compared()
        if nothing:
            missing += f", NOTHING COMPARED: {nothing}"
        return (
            f"FEAResultComparison(base={self.base.name!r}, other={self.other.name!r}, "
            f"steps={len(self.step_map)}, compared={len(self.diffs) - no_rows}, differing={len(differing)}, "
            f"unmatched={len(self.only_in_base) + len(self.only_in_other) + no_rows}{missing}{worst})"
        )

    def stats(self, rtol: float = DEFAULT_RTOL, max_rows: int | None = 50) -> str:
        """A table of the fields that differ by more than ``rtol`` (relative), worst first.

        One row per field and step, reporting its worst component. ``max_rows=None`` lists all.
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
        no_rows = self.without_shared_rows()
        num_compared = len(self.diffs) - len(no_rows)
        num_identical = sum(d.is_identical for d in self.diffs)
        lines.append(f"  fields compared:  {num_compared}")
        lines.append(f"  identical:        {num_identical}")
        lines.append(f"  within rtol:      {num_compared - num_identical - len(differing)} (rel <= {rtol:g})")
        lines.append(f"  differing:        {len(differing)}")
        if self.only_in_base:
            lines.append(f"  only in base:     {_summarise_keys(self.only_in_base)}")
        if self.only_in_other:
            lines.append(f"  only in other:    {_summarise_keys(self.only_in_other)}")
        if no_rows:
            keys = [(d.name, d.step, d.elem_type) for d in no_rows]
            lines.append(f"  no shared rows:   {_summarise_keys(keys)}")
        if self.fields_not_found:
            lines.append(f"  in neither:       {', '.join(self.fields_not_found)}")
        if not differing:
            return "\n".join(lines)

        lines.append("")
        rows = [("field", "step", "elem type", "component", "max|base|", "max|other|", "max|diff|", "rel", "at")]
        shown = differing if max_rows is None else differing[:max_rows]
        for d in shown:
            c = d.worst_component
            step = _step_text(d.step)
            if d.step != d.other_step:
                step += f"<->{_step_text(d.other_step)}"
            at = d.max_diff_at[c]
            rows.append(
                (
                    d.name,
                    step,
                    d.elem_type,
                    d.components[c],
                    f"{d.max_abs_base[c]:.4g}",
                    f"{d.max_abs_other[c]:.4g}",
                    f"{d.max_abs_diff[c]:.4g}",
                    f"{d.rel_diff[c]:.2%}",
                    ",".join(str(x) for x in at) if at else "",
                )
            )
        widths = [max(len(r[i]) for r in rows) for i in range(len(rows[0]))]
        for row in rows:
            lines.append("  " + "  ".join(c.ljust(w) for c, w in zip(row, widths)).rstrip())
        if len(shown) < len(differing):
            lines.append(f"  ... {len(differing) - len(shown)} more (stats(max_rows=None) lists all)")
        return "\n".join(lines)

    def to_fea_result(self) -> FEAResult:
        """The difference ``other - base`` as an FEAResult on the shared mesh (e.g. to ``.show()`` it).

        One difference field per compared field and step: every load case and every load
        combination the base has (a Sesam read materialises the combinations a deck does
        not store, so they are steps like the others). Each component is diffed as it is
        stored, derived ones included: a von Mises difference is the change in von Mises.

        Steps carry the base's numbering and names. Rows present in only one result are
        left out. The model-property fields (``props.*``: material, section, thickness)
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
            keys, diff = _aligned_diff(base_field, other_field)[:2]
            results.append(_difference_field(base_field, keys, diff))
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

    base_steps = {_step_key(s): s for s in base.get_steps()}
    other_steps = {_step_key(s): s for s in other.get_steps()}
    if step_map is None:
        pairs = _pair_steps(base_steps, other_steps)
    else:
        # A step is given as it is written in a table or added up by the caller: found like any other.
        in_base, in_other = _pair_steps(step_map, base_steps), _pair_steps(step_map.values(), other_steps)
        missing = [s for s in step_map if _step_key(s) not in in_base]
        missing += [s for s in step_map.values() if _step_key(s) not in in_other]
        if missing:
            raise ValueError(f"step_map refers to steps that do not exist: {missing}")
        pairs = {in_base[_step_key(b)]: in_other[_step_key(o)] for b, o in step_map.items()}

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
        comparison.diffs.append(_field_diff(base_field, other_field))
    mapped_other_steps = set(pairs.values())
    comparison.only_in_other = [k for k in other_fields if k[1] in mapped_other_steps and k not in paired_other]
    if step_map is None:
        comparison.steps_only_in_base = sorted(s for s in base_steps if s not in pairs)
        comparison.steps_only_in_other = sorted(s for s in other_steps if s not in mapped_other_steps)
    comparison.fields_not_found = _not_found(fields, {k[0] for k in (*base_fields, *other_fields)})
    return comparison


def _step_key(step) -> float:
    """``step`` as the keys of a comparison have it: its value, as an int when it is a whole number."""
    whole = int(step)
    return whole if whole == step else float(step)


def _step_text(step) -> str:
    """``step`` as it is shown: a time without the digits that only its binary form has."""
    return str(step) if isinstance(_step_key(step), int) else f"{float(step):.12g}"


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
    base, other = (sorted({_step_key(s) for s in steps}) for steps in (base_steps, other_steps))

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
        key = _step_key(other_step)
        return self.to_base.get(key, key)

    def add(self, step: float, base_chunk: list, other_chunk: list) -> None:
        if self.step is not None and step != self.step:
            self._settle()
        self.step = step
        for f in base_chunk:
            self.base_steps.setdefault(_step_key(f.step), f.step)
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
        aligned = _aligned_diff(base_field, other_field, with_diff=self.keep_difference)
        self.diffs.append(_field_diff(base_field, other_field, aligned))
        if self.keep_difference and not _is_property_field(base_field.name):
            self.difference_fields.append(_difference_field(base_field, aligned[0], aligned[1]))

    def _settle(self) -> None:
        """Fields left unpaired once their step is past are in one result only."""
        self.only_in_base += list(self.pending_base)
        self.only_in_other += [(k[0], _step_key(f.step), k[2]) for k, f in self.pending_other.items()]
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
            _step_key(step) for key, step in self.other_steps.items() if key not in self.base_steps
        )
        comparison.fields_not_found = _not_found(self.names, self.found)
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
    t = getattr(f, "elem_type", None)
    return "" if t is None else str(getattr(t, "value", t))


def _group_fields(results, names: list[str] | None = None) -> dict[FieldKey, NodalFieldData | ElementFieldData]:
    """``{(name, step, elem type): field}``; fields sharing a key are stacked into one."""
    grouped: dict[FieldKey, list] = {}
    for f in results:
        if names is not None and f.name not in names:
            continue
        grouped.setdefault((f.name, _step_key(f.step), _elem_type_str(f)), []).append(f)
    out = {}
    for key, parts in grouped.items():
        if len(parts) == 1 or len({np.shape(p.values)[1] for p in parts}) != 1:
            out[key] = parts[0]
        else:
            out[key] = dataclasses.replace(parts[0], values=np.vstack([p.values for p in parts]))
    return out


def _num_key_cols(f) -> int:
    return len(getattr(f, "COLS", ["id"]))


def _row_keys(values: np.ndarray, num_key_cols: int) -> np.ndarray:
    """One int64 key per row from its key columns (node id, or element id + integration point)."""
    keys = np.asarray(values[:, 0], dtype=np.int64)
    for col in range(1, num_key_cols):
        keys = keys * 1_000_000 + np.asarray(values[:, col], dtype=np.int64)
    return keys


def _aligned_diff(base_field, other_field, with_diff: bool = True):
    """``(key columns, other - base, base values, other values, num unmatched)`` over the shared rows.
    Without ``with_diff`` the difference is None (:func:`_field_diff` forms only what it needs)."""
    n_keys = _num_key_cols(base_field)
    a, b = np.asarray(base_field.values, dtype=float), np.asarray(other_field.values, dtype=float)
    if a.shape == b.shape and np.array_equal(a[:, :n_keys], b[:, :n_keys]):
        a_vals, b_vals, keys, unmatched = a[:, n_keys:], b[:, n_keys:], a[:, :n_keys], 0
    else:
        ka, kb = _row_keys(a, n_keys), _row_keys(b, n_keys)
        _, ia, ib = np.intersect1d(ka, kb, assume_unique=False, return_indices=True)
        ia, ib = np.sort(ia), ib[np.argsort(ia)]
        a_vals, b_vals, keys = a[ia, n_keys:], b[ib, n_keys:], a[ia, :n_keys]
        unmatched = len(a) + len(b) - 2 * len(ia)
    n_comp = min(a_vals.shape[1], b_vals.shape[1])
    a_vals, b_vals = a_vals[:, :n_comp], b_vals[:, :n_comp]
    return keys, (b_vals - a_vals) if with_diff else None, a_vals, b_vals, unmatched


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


def _difference_field(base_field, keys: np.ndarray, diff: np.ndarray):
    return dataclasses.replace(base_field, values=np.column_stack((keys, diff)), difference=True)


def _field_diff(base_field, other_field, aligned=None) -> FieldDiff:
    keys, diff, a_vals, b_vals, unmatched = (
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
        return _make_field_diff(base_field, other_field, keys, unmatched, max_abs_base, max_abs_other, max_abs_diff, at)
    if diff is None:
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
        base_field, other_field, keys, unmatched, _nanmax_abs(a_vals), _nanmax_abs(b_vals), max_abs_diff, at
    )


def _make_field_diff(base_field, other_field, keys, unmatched, max_abs_base, max_abs_other, max_abs_diff, at):
    n_comp = len(max_abs_diff)
    components = list(base_field.components or [])[:n_comp]
    components += [str(i) for i in range(len(components), n_comp)]
    return FieldDiff(
        name=base_field.name,
        step=_step_key(base_field.step),
        other_step=_step_key(other_field.step),
        elem_type=_elem_type_str(base_field),
        components=components,
        num_points=len(keys),
        num_unmatched=unmatched,
        max_abs_base=max_abs_base,
        max_abs_other=max_abs_other,
        max_abs_diff=max_abs_diff,
        max_diff_at=at,
    )


def _summarise_keys(keys: list[FieldKey], limit: int = 5) -> str:
    names = sorted({k[0] for k in keys})
    shown = ", ".join(names[:limit]) + (", ..." if len(names) > limit else "")
    return f"{len(keys)} field/step(s): {shown}"
