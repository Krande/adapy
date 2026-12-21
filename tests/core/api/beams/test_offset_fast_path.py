"""The unrotated fast path of ``OffsetHelper._offset_frame_abs``.

A beam whose absolute placement does not rotate (no placement, the identity or a pure translation)
skips the reference placement and the matrix product. It must give the same offset endpoints and
absolute axes as the general path, and a rotated placement must still take the general path.
"""

from __future__ import annotations

import numpy as np
import pytest

import ada
from ada.api.beams import justification

BEAMS = {
    "plain": dict(n1=(0, 0, 0), n2=(3, 0, 0), sec="IPE300"),
    "sloped": dict(n1=(1.5, -2.0, 0.25), n2=(4.0, 1.0, 2.0), sec="HP220x10", up=(0, 0, 1)),
    "offset": dict(n1=(0, 0, 0), n2=(0, 2, 1), sec="IPE300", e1=(0.1, 0.0, 0.2), e2=(0.0, -0.05, 0.3)),
    "flush": dict(n1=(0, 0, 0), n2=(2, 0, 0), sec="L100x10", justification="flush_top"),
}


def _beam(name: str) -> ada.Beam:
    kw = dict(BEAMS[name])
    return ada.Beam(f"bm_{name}", kw.pop("n1"), kw.pop("n2"), kw.pop("sec"), **kw)


def _placed(name: str, layout: str) -> ada.Beam:
    bm = _beam(name)
    if layout == "unplaced":
        return bm
    if layout == "translated":
        ada.Assembly("a") / (ada.Part("p", placement=ada.Placement((10.0, -3.5, 2.25))) / bm)
    elif layout == "nested_translated":
        inner = ada.Part("inner", placement=ada.Placement((0.5, 0.25, -1.0))) / bm
        ada.Assembly("a") / (ada.Part("outer", placement=ada.Placement((10.0, -3.5, 2.25))) / inner)
    elif layout == "rotated":
        rot = ada.Placement.from_axis_angle([0, 0, 1], 35.0, origin=(1.0, 2.0, 0.0))
        ada.Assembly("a") / (ada.Part("p", placement=rot) / bm)
    elif layout == "nested_rotated":
        rot = ada.Placement.from_axis_angle([1, 1, 0], 20.0, origin=(1.0, 0.0, 3.0))
        inner = ada.Part("inner", placement=ada.Placement((0.5, 0.25, -1.0))) / bm
        ada.Assembly("a") / (ada.Part("outer", placement=rot) / inner)
    else:
        raise ValueError(layout)
    return bm


LAYOUTS = ("unplaced", "translated", "nested_translated", "rotated", "nested_rotated")


@pytest.mark.parametrize("layout", LAYOUTS)
@pytest.mark.parametrize("name", list(BEAMS))
def test_fast_path_matches_the_general_path(name, layout):
    bm = _placed(name, layout)
    helper = bm.offset_helper
    fast = helper._offset_frame_abs()
    general = helper._offset_frame_abs(general=True)

    np.testing.assert_array_equal(fast[0], general[0])
    np.testing.assert_array_equal(fast[1], general[1])
    for a, b in zip(fast[2], general[2]):
        np.testing.assert_array_equal(np.asarray(a, dtype=float), np.asarray(b, dtype=float))

    # And the public readers agree with the general path.
    cog, length = helper.get_cog_and_length()
    np.testing.assert_array_equal(np.asarray(cog), 0.5 * (general[0] + general[1]))
    assert length == float(np.linalg.norm(general[1] - general[0]))


@pytest.mark.parametrize("layout", LAYOUTS)
def test_only_a_rotated_placement_takes_the_general_path(layout, monkeypatch):
    bm = _placed("offset", layout)
    calls = []
    orig = justification.OffsetHelper._offset_frame_abs_general

    def spy(self, *args, **kwargs):
        calls.append(1)
        return orig(self, *args, **kwargs)

    monkeypatch.setattr(justification.OffsetHelper, "_offset_frame_abs_general", spy)
    allocations = []
    orig_init = ada.Placement.__init__

    def counting_init(self, *args, **kwargs):
        allocations.append(1)
        orig_init(self, *args, **kwargs)

    bm.offset_helper.get_cog_and_length()  # resolve and memoise the absolute placement first
    calls.clear()
    monkeypatch.setattr(ada.Placement, "__init__", counting_init)
    bm.offset_helper.get_cog_and_length()
    rotated = "rotated" in layout
    assert bool(calls) == rotated
    if not rotated:
        assert not allocations
