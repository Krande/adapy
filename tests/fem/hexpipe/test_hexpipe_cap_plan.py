"""hexpipe.partition.cap_plan: the 2D plan of a cell whose two caps both carry imprints."""

from __future__ import annotations

import numpy as np
import pytest

from ada.fem.hexpipe.partition.cap_plan import conflict, plan_base, plan_cell


def _seg(a, b):
    return np.array([a, b], float)


def _rect(x0, y0, x1, y1):
    return [_seg((x0, y0), (x1, y0)), _seg((x1, y0), (x1, y1)), _seg((x1, y1), (x0, y1)), _seg((x0, y1), (x0, y0))]


def _strips(xs, y0=0.0, y1=2.0):
    """The faces between the lines x = xs[i] over the plate's height."""
    return [_rect(a, y0, b, y1) for a, b in zip(xs[:-1], xs[1:])]


def _pad_cap(pad, outline=(0.0, 0.0, 4.0, 2.0)):
    """A cap with one pad inside the outline: the ground around it (the pad is its hole) and the pad."""
    return [_rect(*outline) + _rect(*pad), _rect(*pad)]


def _cut_edges(plan, cap):
    return sorted(tuple(np.round(cap[f][j], 6).ravel().tolist()) for f, j in plan.cuts)


def test_pad_under_long_ribs_is_boxed_in():
    """Two rib lines on the top, a small pad on the bottom: the pad is cut out along its own four
    edges and nothing else; following the top would cut the whole plate along a rib line."""
    bottom = _pad_cap((1.0, 0.5, 1.4, 0.8))
    top = _strips([0.0, 2.0, 3.0, 4.0])
    assert conflict(bottom, top)
    plan = plan_cell(bottom, top)
    assert plan.base == "b" and plan.groups == [[0], [1]]
    assert len(plan.cuts) == 4 and plan.length == pytest.approx(1.4)
    assert plan.between == [(0, 1)] * 4
    assert _cut_edges(plan, bottom) == sorted(tuple(np.round(e, 6).ravel().tolist()) for e in _rect(1.0, 0.5, 1.4, 0.8))
    # the top as base: the strip over the pad alone, the two others together (the bottom is one face there)
    other = plan_base(top, bottom, "t")
    assert other.groups == [[0], [1, 2]] and other.dirty == [0] and other.length == pytest.approx(2.0)


def test_faces_with_equal_caps_stay_together():
    """Left of x = 2 both caps have the same line (x = 1); right of it the bottom has a pad and the
    top a line through it: the two left faces stay one piece, the right side takes the bottom's faces."""
    bottom = _strips([0.0, 1.0, 2.0]) + [
        _rect(2.0, 0.0, 4.0, 2.0) + _rect(2.5, 0.5, 3.5, 1.0),
        _rect(2.5, 0.5, 3.5, 1.0),
    ]
    top = _strips([0.0, 1.0, 2.0, 3.0, 4.0])
    plan = plan_base(bottom, top, "b")
    assert plan.groups == [[0, 1], [2], [3]] and sorted(plan.dirty) == [2, 3]
    assert len(plan.cuts) == 5  # the line x = 2 and the pad's four edges; x = 1 is not cut


def test_an_edge_the_other_cap_has_in_two_parts_is_the_same_edge():
    """The top's line x = 1 has a vertex the bottom's does not (a rib ends on it): still one line."""
    bottom = _strips([0.0, 1.0, 2.0, 3.0]) + [
        _rect(3.0, 0.0, 4.0, 2.0) + _rect(3.2, 0.5, 3.6, 1.0),
        _rect(3.2, 0.5, 3.6, 1.0),
    ]
    left = [
        _seg((0, 0), (1, 0)),
        _seg((1, 0), (1, 1)),
        _seg((1, 1), (1, 2)),
        _seg((1, 2), (0, 2)),
        _seg((0, 2), (0, 0)),
    ]
    mid = [_seg((1, 0), (2, 0)), _seg((2, 0), (2, 2)), _seg((2, 2), (1, 2)), _seg((1, 2), (1, 1)), _seg((1, 1), (1, 0))]
    top = [left, mid] + _strips([2.0, 3.0, 3.4, 4.0])
    plan = plan_base(bottom, top, "b")
    assert plan.mixed == 0 and plan.groups[0] == [0, 1, 2]


def test_a_piece_with_equal_caps_has_a_face_limit():
    xs = np.linspace(0.0, 3.0, 13).tolist()
    bottom = _strips(xs) + [_rect(3.0, 0.0, 4.0, 2.0) + _rect(3.2, 0.5, 3.6, 1.0), _rect(3.2, 0.5, 3.6, 1.0)]
    top = _strips(xs + [3.4, 4.0])
    whole = plan_base(bottom, top, "b", max_group=0)
    assert [len(g) for g in whole.groups] == [12, 1, 1]
    parts = plan_base(bottom, top, "b", max_group=8)
    assert sorted(len(g) for g in parts.groups) == [1, 1, 4, 8]
    assert plan_base(bottom, top, "b", max_group=1).groups == [[i] for i in range(14)]


def test_no_plan_without_a_conflict():
    plate = [_rect(0.0, 0.0, 4.0, 2.0)]
    assert plan_cell(plate, _strips([0.0, 2.0, 4.0])) is None  # one cap is plain
    assert plan_cell(_strips([0.0, 2.0, 4.0]), _strips([0.0, 2.0, 4.0])) is None  # equal caps
    assert plan_cell(_pad_cap((1.0, 0.5, 1.4, 0.8)), _strips([0.0, 2.0, 4.0]), bases="") is None


def test_too_many_faces_on_one_base_face():
    bottom = _pad_cap((0.2, 0.5, 0.4, 0.8))
    top = _strips(np.linspace(0.0, 4.0, 11).tolist())
    assert plan_base(bottom, top, "b", max_faces=4) is None
    assert plan_base(bottom, top, "b", max_faces=64) is not None


def test_curved_pad_edges_are_cut_edges():
    """A round pad (two half circles, sampled) under a rib line: its two arcs are the cuts."""
    t = np.linspace(0.0, np.pi, 17)
    upper = np.c_[1.0 + 0.3 * np.cos(t), 1.0 + 0.3 * np.sin(t)]
    lower = np.c_[1.0 + 0.3 * np.cos(-t), 1.0 + 0.3 * np.sin(-t)]
    bottom = [_rect(0.0, 0.0, 4.0, 2.0) + [upper, lower], [upper[::-1], lower]]
    plan = plan_cell(bottom, _strips([0.0, 1.0, 4.0]))
    assert plan.base == "b" and len(plan.groups) == 2 and len(plan.cuts) == 2
    assert plan.length == pytest.approx(2 * np.pi * 0.3, rel=1e-2)


def test_a_mirrored_cap_gets_the_mirrored_plan():
    """The two of a mirrored pair of cells are planned alike, whatever the order of their faces: the
    large group is split in the same parts, and the cuts are each other's mirror image."""
    xs = np.linspace(0.0, 3.0, 13).tolist()
    bottom = _strips(xs) + [_rect(3.0, 0.0, 4.0, 2.0) + _rect(3.2, 0.5, 3.6, 1.0), _rect(3.2, 0.5, 3.6, 1.0)]
    top = _strips(xs + [3.4, 4.0])

    def mirrored(cap):
        return [[np.c_[4.0 - p[::-1, 0], p[::-1, 1]] for p in es] for es in cap][::-1]

    def cuts(plan, cap, flip):
        out = []
        for f, j in plan.cuts:
            p = np.array(cap[f][j], float)
            if flip:
                p[:, 0] = 4.0 - p[:, 0]
            out.append(tuple(np.round(sorted(p.tolist()), 6).ravel().tolist()))
        return sorted(out)

    one = plan_base(bottom, top, "b")
    two = plan_base(mirrored(bottom), mirrored(top), "b")
    assert sorted(len(g) for g in one.groups) == sorted(len(g) for g in two.groups) == [1, 1, 4, 8]
    assert cuts(one, bottom, False) == cuts(two, mirrored(bottom), True)
