"""Plate extraction round trips: PlateSpecs -> forward input reconstruction -> one fused solid ->
``extract_plates`` -> compared with the PlateSpecs (count, normals, thickness ranges, outline areas)
plus the fill check. Synthetic geometry with generic names; runs on every available CAD backend."""

from __future__ import annotations

import math

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.extract import extract_plates, fuse_solids
from ada.fem.hexpipe.extract.faces import ring_to_corners
from ada.fem.hexpipe.extract.guide import guide_refs
from ada.fem.hexpipe.fixtures import GATE_CASES, circle, gate_case, rect
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.input import reconstruct_input
from ada.fem.hexpipe.models import PlateSpec

X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)
NX, NY, NZ = (-1.0, 0.0, 0.0), (0.0, -1.0, 0.0), (0.0, 0.0, -1.0)


def _backends():
    return [b.value for b in available_backends() if b.value != "solidcore"]


@pytest.fixture(params=_backends() or [pytest.param(None, marks=pytest.mark.skip("no CAD backend"))])
def kernel(request):
    k = Kernel(request.param)
    try:
        box = k.backend.make_box(1, 1, 1)
        k.backend.edge_infos(box)
        k.backend.copy_shapes([box])
        k.backend.fragment([box], 0.0)
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


# --- synthetic cases -----------------------------------------------------------------------------


def single_plate():
    return [PlateSpec("plate", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.5))]


def l_corner():
    # the larger plate runs through the corner; equal thickness: the tie goes to the larger plate
    a = PlateSpec("floor", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.5))
    b = PlateSpec("wall", (0.0, 0.0, 0.020), Y, X, 0.020, ((0.0, 0.0), (0.5, 0.0), (0.5, 0.4), (0.0, 0.4)))
    return [a, b]


def t_joint():
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.2, 0.8), z_offset=-0.020)
    web = PlateSpec("web", (0.0, 0.4 + 0.006, 0.0), X, NY, 0.012, rect(1.2, 0.3))
    return [deck, web]


def cruciform():
    # a 25 mm through plate with 15 mm plates abutting on both sides
    v = PlateSpec("through", (-0.0125, 0.0, -0.3), Y, X, 0.025, rect(0.5, 0.6))
    h1 = PlateSpec("left", (-0.4, 0.0, 0.0), X, Z, 0.015, rect(0.4 - 0.0125, 0.5), z_offset=-0.0075)
    h2 = PlateSpec("right", (0.0125, 0.0, 0.0), X, Z, 0.015, rect(0.4 - 0.0125, 0.5), z_offset=-0.0075)
    return [v, h1, h2]


def flatbar_panel():
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.016, rect(2.0, 1.2), z_offset=-0.016)
    bars = [
        PlateSpec(f"bar_{i}", (0.0, y + 0.006, 0.0), X, NY, 0.012, rect(2.0, 0.15))
        for i, y in enumerate((0.3, 0.6, 0.9))
    ]
    return [deck, *bars]


def plate_with_hole():
    return [PlateSpec("plate", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.6), holes=(circle(0.5, 0.3, 0.1),))]


def butt_centred():
    thick = PlateSpec("thick", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.5, 0.4), z_offset=-0.010)
    thin = PlateSpec("thin", (0.5, 0.0, 0.0), X, Z, 0.010, rect(0.5, 0.4), z_offset=-0.005)
    return [thick, thin]


def butt_flush():
    thick = PlateSpec("thick", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.5, 0.4))
    thin = PlateSpec("thin", (0.5, 0.0, 0.0), X, Z, 0.010, rect(0.5, 0.4))
    return [thick, thin]


SYNTHETIC = {
    "single_plate": single_plate,
    "l_corner": l_corner,
    "t_joint": t_joint,
    "cruciform": cruciform,
    "flatbar_panel": flatbar_panel,
    "plate_with_hole": plate_with_hole,
    "butt_centred": butt_centred,
    "butt_flush": butt_flush,
}


def _forward(kernel, plates):
    res = reconstruct_input(plates, [], kernel)
    return fuse_solids(kernel, list(res.cell_breps.values()))


def _compare(originals, extracted, *, area_rtol=1e-3, tol=1e-6):
    """Match by direction, thickness range and outline overlap; assert one-to-one equality."""
    frames: list = []
    ro = guide_refs(list(originals), frames, 1e-4, 1e-9)
    rx = guide_refs(list(extracted), frames, 1e-4, 1e-9)
    assert len(rx) == len(ro), f"{len(rx)} plates extracted, {len(ro)} expected"
    used = set()
    for o in ro:
        cand = [
            (k, x)
            for k, x in enumerate(rx)
            if k not in used
            and x.frame == o.frame
            and abs(x.lo - o.lo) <= tol
            and abs(x.hi - o.hi) <= tol
            and x.footprint.intersection(o.footprint).area > 0.5 * o.footprint.area
        ]
        assert cand, f"no extracted plate matches {o.spec.name} (range {o.lo:.4f}..{o.hi:.4f})"
        k, x = max(cand, key=lambda c: c[1].footprint.intersection(o.footprint).area)
        used.add(k)
        assert x.spec.thickness == pytest.approx(o.spec.thickness, abs=tol)
        assert x.footprint.area == pytest.approx(o.footprint.area, rel=area_rtol), o.spec.name
        sd = x.footprint.symmetric_difference(o.footprint).area
        assert sd <= area_rtol * o.footprint.area, f"{o.spec.name}: outline differs by {sd:.3g} m2"


# --- round trips ---------------------------------------------------------------------------------


@pytest.mark.parametrize("case", list(SYNTHETIC))
def test_round_trip_synthetic(kernel, case):
    plates = SYNTHETIC[case]()
    solid = _forward(kernel, plates)
    res = extract_plates(solid, kernel=kernel)
    _compare(plates, res.specs)
    assert res.fill_ratio >= 0.999, res.fill_ratio
    assert res.excess_ratio <= 1e-6
    assert res.remainder == []
    assert all(p.snapped for p in res.plates)


@pytest.mark.parametrize("case", [c for c in GATE_CASES if c != "tapered_splice"])
def test_round_trip_gate_cases(kernel, case):
    plates = gate_case(case, kernel)
    res = extract_plates(_forward(kernel, plates), kernel=kernel)
    _compare(plates, res.specs)
    assert res.fill_ratio >= 0.999
    assert res.excess_ratio <= 1e-6
    assert res.remainder == []


def test_tapered_splice_leaves_the_taper_as_remainder(kernel):
    # a 1:4 taper is not a constant-thickness plate: 30 mm and 20 mm plates + the wedge as remainder
    plates = gate_case("tapered_splice", kernel)
    res = extract_plates(_forward(kernel, plates), kernel=kernel)
    th = sorted(round(p.spec.thickness, 6) for p in res.plates)
    assert th == [0.012, 0.02, 0.03]
    assert len(res.remainder) == 1
    assert res.fill_ratio >= 0.99
    assert res.fill_ratio + res.remainder_volume / res.input_volume == pytest.approx(1.0, abs=1e-6)
    assert res.excess_ratio <= 1e-6


def test_hole_keeps_exact_arcs(kernel):
    res = extract_plates(_forward(kernel, plate_with_hole()), kernel=kernel)
    (p,) = res.specs
    (hole,) = p.holes
    centres = [c for c in hole if len(c) == 3 and c[2] < 0]
    assert len(centres) == 4
    for cx, cy, r in centres:
        assert (cx, cy, -r) == pytest.approx((0.5, 0.3, 0.1), abs=1e-9)
    assert res.fill_ratio == pytest.approx(1.0, abs=1e-9)
    assert res.input_volume == pytest.approx((0.6 - math.pi * 0.01) * 0.020, rel=1e-9)


def test_junction_rules(kernel):
    # T-joint: the through deck takes the block under the web (continuity)
    res = extract_plates(_forward(kernel, t_joint()), kernel=kernel)
    assert any(j.get("continuity", 0) > 0.9 for j in res.junctions)
    # cruciform: both sides see two edges (a tie on continuity); the thicker plate wins
    res = extract_plates(_forward(kernel, cruciform()), kernel=kernel)
    by_t = {round(p.spec.thickness, 4): p for p in res.plates}
    assert len(res.plates) == 3
    assert by_t[0.025].junction_area == pytest.approx(0.5 * 0.015, rel=1e-6)


def test_non_plate_blob_ends_in_remainder(kernel):
    bk = kernel.backend
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.8), z_offset=-0.020)
    m = np.eye(4)
    m[:3, 3] = (0.4, 0.3, 0.1)  # (make_box is centred): a 0.2 m cube standing on the deck
    blob = bk.transform(bk.make_box(0.2, 0.2, 0.2), m)
    res0 = reconstruct_input([deck], [], kernel)
    solid = fuse_solids(kernel, list(res0.cell_breps.values()) + [blob])
    res = extract_plates(solid, kernel=kernel)
    _compare([deck], res.specs)
    assert len(res.remainder) == 1
    assert res.remainder_volume == pytest.approx(0.2**3, rel=1e-6)
    assert res.fill_ratio == pytest.approx(1.0 - 0.2**3 / res.input_volume, rel=1e-6)
    assert any("remainder" in w for w in res.warnings)


def test_thickness_snapping_and_custom_list(kernel):
    p = PlateSpec("plate", (0.0, 0.0, 0.0), X, Z, 0.0203, rect(1.0, 0.5))
    solid = _forward(kernel, [p])
    snapped = extract_plates(solid, kernel=kernel)
    assert snapped.plates[0].spec.thickness == pytest.approx(0.020)
    assert snapped.plates[0].snapped
    assert snapped.plates[0].measured_gap == pytest.approx(0.0203)
    # the plate keeps its mid-plane: the 0.15 mm skins on each side are reported as remainder
    assert snapped.fill_ratio == pytest.approx(0.020 / 0.0203, rel=1e-6)
    assert len(snapped.plates) == 1 and len(snapped.remainder) == 2
    assert snapped.remainder_volume == pytest.approx(0.0003 * 0.5, rel=1e-6)
    raw = extract_plates(solid, kernel=kernel, thicknesses=())
    assert raw.plates[0].spec.thickness == pytest.approx(0.0203)
    assert not raw.plates[0].snapped
    assert raw.plates[0].confidence == pytest.approx(0.5)
    assert raw.fill_ratio == pytest.approx(1.0, abs=1e-9)


# --- guided mode ---------------------------------------------------------------------------------


def test_guided_round_trip_keeps_identity(kernel):
    plates = gate_case("stiffened_panel", kernel)
    plates = [p.replace(metadata={"material": "S355", "id": i}) for i, p in enumerate(plates)]
    res = extract_plates(_forward(kernel, plates), kernel=kernel, guide=plates)
    by = res.by_name()
    assert set(by) == {p.name for p in plates}
    for p in plates:
        x = by[p.name]
        assert x.status == "kept", (p.name, x.changes)
        assert x.spec.normal == p.normal and x.spec.xdir == p.xdir and x.spec.origin == p.origin
        assert x.spec.thickness == p.thickness
        assert x.spec.z_offset == pytest.approx(p.z_offset, abs=1e-9)
        assert x.spec.metadata == p.metadata
    assert res.removed == []


def test_guided_external_edit(kernel):
    # the "external editor": the deck is made longer, the web is lowered, a stiffener is added and the
    # bracket removed; the guide is the original set
    original = gate_case("stiffened_panel", kernel)
    by = {p.name: p for p in original}
    edited = [
        by["deck"].replace(corners=rect(1.4, 0.8)),
        by["web"],
        by["flange"],
        PlateSpec("extra", (0.1, 0.2 + 0.006, 0.0), X, NY, 0.010, rect(0.9, 0.1)),
    ]
    res = extract_plates(_forward(kernel, edited), kernel=kernel, guide=original)
    got = res.by_name()
    assert got["deck"].status == "changed" and got["deck"].changes == ("outline",)
    assert got["web"].status == "kept"
    assert got["flange"].status == "kept"
    new = [p for p in res.plates if p.status == "new"]
    assert len(new) == 1 and new[0].spec.thickness == pytest.approx(0.010)
    assert res.removed == ["bracket"]
    assert res.fill_ratio >= 0.999


def test_guided_splits_butt_welded_coplanar_plates(kernel):
    # two coplanar 20 mm plates butt-welded: one plate in the fused solid, two again with the guide
    a = PlateSpec("a", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.6, 0.5))
    b = PlateSpec("b", (0.6, 0.0, 0.0), X, Z, 0.020, rect(0.4, 0.5))
    solid = _forward(kernel, [a, b])
    assert len(extract_plates(solid, kernel=kernel).plates) == 1
    res = extract_plates(solid, kernel=kernel, guide=[a, b])
    assert sorted(p.spec.name for p in res.plates) == ["a", "b"]
    assert all(p.status == "kept" for p in res.plates)


# --- 2D helpers ----------------------------------------------------------------------------------


def test_ring_to_corners_refits_arcs_and_drops_collinear_points():
    r = 0.1
    ang = np.linspace(0.0, math.pi / 2, 9)
    arc = [(0.5 + r * math.cos(a), 0.5 + r * math.sin(a)) for a in ang]  # a fillet-like quarter
    ring = [(0.6, 0.0), (0.6, 0.5)] + arc[1:] + [(0.0, 0.6), (0.0, 0.0), (0.3, 0.0)]
    corners = ring_to_corners(ring, [(0.5, 0.5, r)])
    assert (0.3, 0.0) not in corners  # collinear
    assert sum(1 for c in corners if len(c) == 3) == 1  # one centre marker, the quarter arc
