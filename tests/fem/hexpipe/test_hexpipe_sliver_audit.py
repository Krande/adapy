"""hexpipe.report.sliver_audit: the sliver features of a partition and their origin, on synthetic blocks."""

from __future__ import annotations

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.report.sliver_audit import (
    attribute,
    audit_cells,
    near,
    origin_table,
    seg_dist,
)


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:
        k.backend.edge_infos(k.backend.make_box(1, 1, 1))
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


def _box(bk, dx, dy, dz, at=(0.0, 0.0, 0.0)):
    m = np.eye(4)
    m[:3, 3] = [at[0] + dx / 2, at[1] + dy / 2, at[2] + dz / 2]
    return bk.transform(bk.make_box(dx, dy, dz), m)


def _strip_cells(bk, z=0.0, gap=0.008):
    """A plate in three cells: two halves with a strip ``gap`` wide between them."""
    return [
        _box(bk, 0.5, 1.0, 0.1, at=(0.0, 0.0, z)),
        _box(bk, gap, 1.0, 0.1, at=(0.5, 0.0, z)),
        _box(bk, 0.5, 1.0, 0.1, at=(0.5 + gap, 0.0, z)),
    ]


def _kinds(fs):
    return sorted({f.kind for f in fs})


def test_a_plain_plate_has_no_findings(kernel):
    bk = kernel.backend
    cells = {"plate": [_box(bk, 1.0, 1.0, 0.01)]}
    # (the side faces are 10 mm high: the plate's thickness, not a sliver)
    assert audit_cells(kernel, cells, {"plate": (0, 0, 1)}) == []
    # without a sweep direction the faces are audited whole: the four thin side faces count
    assert _kinds(audit_cells(kernel, cells)) == ["narrow_face", "near_parallel"]


def test_a_strip_between_two_cuts_is_found_once(kernel):
    bk = kernel.backend
    cells = {"lower": _strip_cells(bk), "upper": _strip_cells(bk, z=0.1)}
    dirs = {"lower": (0, 0, 1), "upper": (0, 0, 1)}
    fs = audit_cells(kernel, cells, dirs)
    strips = [f for f in fs if f.kind == "near_parallel" and f.where == "cap"]
    # three cap levels (z = 0, 0.1, 0.2); the middle one is seen from both bodies and counted once
    assert len(strips) == 3
    assert all(f.size == pytest.approx(0.008, abs=1e-9) and f.length == pytest.approx(1.0, abs=1e-9) for f in strips)
    shared = [f for f in strips if abs(f.mid[2] - 0.1) < 1e-9]
    assert len(shared) == 1 and shared[0].bodies == ("lower", "upper")
    assert shared[0].mid == pytest.approx([0.504, 0.5, 0.1], abs=1e-9)
    narrow = [f for f in fs if f.kind == "narrow_face" and f.where == "cap"]
    assert len(narrow) == 3 and all(f.size == pytest.approx(0.008, abs=1e-9) for f in narrow)
    # a strip wider than the tolerance is none
    wide = {"lower": _strip_cells(bk, gap=0.02)}
    assert audit_cells(kernel, wide, {"lower": (0, 0, 1)}) == []
    assert len(audit_cells(kernel, wide, {"lower": (0, 0, 1)}, tol=0.025)) > 0


def test_short_edges_and_sharp_corners(kernel):
    bk = kernel.backend
    notch = bk.extrude(
        bk.polygon_face([(0, 0, 0), (1, 0, 0), (1, 0.5, 0), (0.5, 0.5, 0), (0.5, 0.5004, 0), (0, 0.5004, 0)]),
        (0, 0, 0.1),
    )
    fs = audit_cells(kernel, {"p": [notch]}, {"p": (0, 0, 1)})
    short = [f for f in fs if f.kind == "short_edge"]
    assert len(short) == 2 and all(f.size == pytest.approx(4e-4, abs=1e-9) for f in short)  # (one per cap)
    tip = (1.0, float(np.tan(np.radians(5.0))), 0.0)
    wedge = bk.extrude(bk.polygon_face([(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), tip]), (0.0, 0.0, 0.1))
    fs = audit_cells(kernel, {"w": [wedge]}, {"w": (0, 0, 1)})
    sharp = [f for f in fs if f.kind == "sharp_angle"]
    assert len(sharp) == 2 and all(f.size == pytest.approx(5.0, abs=1e-6) for f in sharp)
    assert all(np.allclose(f.a[:2], (0.0, 0.0), atol=1e-9) for f in sharp)
    # the two edges of the corner are a corner, not a strip as well
    assert not [f for f in fs if f.kind == "near_parallel"]
    assert audit_cells(kernel, {"w": [wedge]}, {"w": (0, 0, 1)}, angle_deg=4.0, tol=1e-3) == []


def test_findings_are_attributed_to_the_state_and_cut_that_made_them(kernel):
    bk = kernel.backend
    dirs = {"plate": (0, 0, 1)}
    before = audit_cells(kernel, {"plate": [_box(bk, 1.008, 1.0, 0.1)]}, dirs)
    first = audit_cells(kernel, {"plate": [_box(bk, 0.5, 1.0, 0.1), _box(bk, 0.508, 1.0, 0.1, at=(0.5, 0, 0))]}, dirs)
    after = audit_cells(kernel, {"plate": _strip_cells(bk)}, dirs)
    assert before == [] and first == [] and after

    def cut(x, algorithm):
        return {
            "plate": "plate",
            "algorithm": algorithm,
            "plane": {"point": [x, 0.0, 0.0], "normal": [1.0, 0.0, 0.0]},
            "section_points": [[x, 0.25, 0.05], [x, 0.75, 0.05]],
        }

    cuts = {"first": [cut(0.5, "partition.plate_envelope")], "second": [cut(0.508, "partition.sweep_loop.cap_defect")]}
    rows = attribute([("input", before), ("first", first), ("second", after)], cuts)
    assert {r["origin"] for r in rows} == {"second"}
    assert {r["algorithm"] for r in rows} == {"partition.sweep_loop.cap_defect"}
    # a later cut divides the strip: its parts are still the strip of the state that made it
    halves = []
    for c in _strip_cells(bk):
        mp = kernel.mass_props([c])
        b = np.asarray(mp.bboxes[0], float)
        for y0 in (0.0, 0.4):
            halves.append(_box(bk, b[3] - b[0], 0.4 if y0 == 0.0 else 0.6, 0.1, at=(b[0], y0, 0.0)))
    later = audit_cells(kernel, {"plate": halves}, dirs)
    rows = attribute([("input", before), ("first", first), ("second", after), ("third", later)], cuts)
    strips = [r for r in rows if r["finding"].kind == "near_parallel" and r["finding"].where == "cap"]
    assert len(strips) == 4 and {r["origin"] for r in strips} == {"second"}
    # the table: per origin the findings, their length and the bad elements near them
    bad = [[0.504, 0.2, 0.02], [0.504, 0.9, 0.1], [0.1, 0.1, 0.05]]
    tab = origin_table(rows, bad, radius=0.03, by=("origin", "algorithm"))
    by = {(t["origin"], t["algorithm"]): t for t in tab}
    made = by[("second", "partition.sweep_loop.cap_defect")]
    assert made["bad_near"] == 2 and made["by_kind"]["near_parallel"] >= 4
    assert made["length"] >= 2.0
    assert by[("none", "none")]["bad_near"] == 1
    assert near([r["finding"] for r in rows], bad).tolist() == [True, True, False]


def test_seg_dist():
    assert seg_dist((0.5, 1.0, 0.0), (0, 0, 0), (1, 0, 0)) == pytest.approx(1.0)
    assert seg_dist((2.0, 0.0, 0.0), (0, 0, 0), (1, 0, 0)) == pytest.approx(1.0)
    assert seg_dist((1.0, 1.0, 0.0), (0, 0, 0), (0, 0, 0)) == pytest.approx(np.sqrt(2.0))
