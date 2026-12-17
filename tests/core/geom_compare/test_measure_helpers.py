from types import SimpleNamespace

import pytest

from ada.geom_compare.measure import (
    Measure,
    box_volume,
    is_open,
    judge,
    mesh_area,
    mesh_volume_bbox,
    tight_bbox_mm,
)


def _box_mesh(x, y, z):
    pts = [(a, b, c) for c in (0, z) for b in (0, y) for a in (0, x)]
    quads = [(0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3)]
    tris = []
    for a, b, c, d in quads:
        tris += [(a, b, c), (a, c, d)]
    return pts, tris


def _fix_winding(pts, tris):
    # outward normals: flip every triangle when the signed volume came out negative
    vol, _ = mesh_volume_bbox(pts, tris)
    return tris if vol >= 0 else [(a, c, b) for a, b, c in tris]


def test_box_volume_and_degenerate_box():
    assert box_volume(Measure((0, 0, 0), (2, 3, 4), 24.0)) == pytest.approx(24.0)
    # inverted extents never give a negative or positive-by-sign-cancellation volume
    assert box_volume(Measure((2, 0, 0), (0, 3, 4), 0.0)) == 0.0


def test_mesh_volume_area_bbox_of_closed_box():
    pts, tris = _box_mesh(2.0, 3.0, 4.0)
    tris = _fix_winding(pts, tris)
    vol, (lo, hi) = mesh_volume_bbox(pts, tris)
    assert vol == pytest.approx(24.0)
    assert lo == (0, 0, 0) and hi == (2, 3, 4)
    assert mesh_area(pts, tris) == pytest.approx(2 * (6 + 8 + 12))


def test_mesh_volume_far_from_origin_keeps_precision():
    pts, tris = _box_mesh(1.0, 1.0, 1.0)
    tris = _fix_winding(pts, tris)
    far = [(p[0] + 1e6, p[1] + 1e6, p[2] + 1e6) for p in pts]
    assert mesh_volume_bbox(far, tris)[0] == pytest.approx(1.0, rel=1e-9)


def test_empty_mesh_measures():
    assert mesh_volume_bbox([], []) == (0.0, ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0)))
    assert mesh_area([], []) == 0.0


def test_is_open():
    assert not is_open(Measure((0, 0, 0), (10, 10, 10), 1000.0))
    assert is_open(Measure((0, 0, 0), (10, 10, 10), 1000.0, closed=False))
    # a volume larger than its own box can only come from an unclosed mesh
    assert is_open(Measure((0, 0, 0), (10, 10, 10), 5000.0))


def test_judge_volume_and_box_verdicts():
    a = Measure((0, 0, 0), (10, 10, 10), 1000.0)
    assert judge("x", a, Measure((0, 0, 0), (10, 10, 10), 1002.0)).passed

    v = judge("x", a, Measure((0, 0, 0), (10, 10, 10), 900.0))
    assert not v.passed and "volume" in v.reason and v.vol_ratio == pytest.approx(1000 / 900)

    v = judge("x", a, Measure((5, 0, 0), (15, 10, 10), 1000.0))
    assert not v.passed and "box off" in v.reason and v.box_delta_mm == pytest.approx(5.0)

    assert judge("x", None, a).reason == "not exported"


def test_judge_open_reference_mesh_compares_box_only():
    a = Measure((0, 0, 0), (10, 10, 10), 1000.0)
    theirs = Measure((0, 0, 0), (10, 10, 10), 1.0, closed=False)
    v = judge("x", a, theirs)
    assert v.passed and v.vol_ratio is None and "box only" in v.reason


def test_tight_bbox_uses_tessellation_in_mm():
    mesh = SimpleNamespace(positions=[0.0, 0.0, 0.0, 1.0, 2.0, 3.0])
    backend = SimpleNamespace(tessellate=lambda shape, linear_deflection: mesh)
    assert tight_bbox_mm(backend, object()) == ((0.0, 0.0, 0.0), (1000.0, 2000.0, 3000.0))


def test_tight_bbox_falls_back_to_backend_box():
    def boom(shape, linear_deflection):
        raise RuntimeError("cannot tessellate")

    backend = SimpleNamespace(tessellate=boom, bbox=lambda shape: (0.0, 0.0, 0.0, 0.5, 1.0, 2.0))
    lo, hi = tight_bbox_mm(backend, object())
    assert lo == (0.0, 0.0, 0.0)
    assert hi == (pytest.approx(500.0), pytest.approx(1000.0), pytest.approx(2000.0))
