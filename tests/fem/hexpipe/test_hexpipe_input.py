"""Unit and integration tests for Stage 7: outlines, solid/plate builders, input reconstruction
rules, faceted arc refit, conditioning, contact check, and body-level adjustments.

All fixtures are synthetic geometry with generic names. Runs on every available CAD backend.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe.adjust.geomops import apply_geom_ops
from ada.fem.hexpipe.adjust.vcrevice import fill_vcrevices
from ada.fem.hexpipe.adjust.weld import angled_pairs, kink_split, weld_grind
from ada.fem.hexpipe.config import HexPipeConfig
from ada.fem.hexpipe.fixtures import GATE_CASES, gate_case, rect
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.geom.outline import (
    Loop,
    OutlineReport,
    Seg,
    clean_loop,
    corners_to_loop,
)
from ada.fem.hexpipe.input import (
    DefeatureOptions,
    build_bodies,
    condition_inputs,
    contact_check,
    faceted,
    fit_exact,
    reconstruct_input,
    reconstruct_specs,
)
from ada.fem.hexpipe.models import PlateSpec, SolidSpec
from ada.geom.booleans import BoolOpEnum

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
    except NotImplementedError as exc:
        pytest.skip(f"{request.param}: {str(exc)[:80]}")
    return k


# --- outline -------------------------------------------------------------------------------------


def test_outline_fillets_short_edges_and_center_arcs():
    rep = OutlineReport()
    # short edge (0.005) merged, tiny fillet (0.002) removed, large fillet (0.05) kept
    corners = [(0.0, 0.0), (0.005, 0.0), (1.0, 0.0, 0.002), (1.0, 0.5, 0.05), (0.0, 0.5)]
    lp = corners_to_loop(corners, fillet_min=0.01, edge_min=0.02, report=rep)
    assert len(rep.short_edges_merged) == 1
    assert rep.fillets_removed == [0.002]
    assert any(s.is_arc for s in lp.segs)
    assert abs(lp.signed_area()) == pytest.approx(0.5 - 0.0025 * 0.5 / 2.0 - (1.0 - math.pi / 4.0) * 0.05**2, rel=1e-3)

    # center-arc circle
    r = 0.04
    c = (0.2, 0.3, -r)
    circ = corners_to_loop(
        [(0.2 + r, 0.3), c, (0.2, 0.3 + r), c, (0.2 - r, 0.3), c, (0.2, 0.3 - r), c],
        negative_radius="center",
    )
    assert len(circ.segs) == 4 and all(s.is_arc for s in circ.segs)
    assert abs(circ.signed_area()) == pytest.approx(math.pi * r * r, rel=1e-2)


def test_outline_clean_loop_drops_zero_length_and_keeps_points():
    lp = Loop(
        [
            Seg((0.0, 0.0), (1.0, 0.0)),
            Seg((1.0, 0.0), (1.0, 1e-6)),
            Seg((1.0, 1e-6), (1.0, 1.0)),
            Seg((1.0, 1.0), (0.0, 1.0)),
            Seg((0.0, 1.0), (0.0, 0.0)),
        ]
    )
    fixes = []
    out = clean_loop(lp, tol=1e-4, gap_min=5e-3, fixes=fixes)
    assert len(out) == 1 and len(out[0].segs) == 4
    assert any(f.kind == "zero-length edge dropped" for f in fixes)

    # keep_points preserves a collinear vertex
    keep = {(0.5, 0.0)}
    lp2 = corners_to_loop([(0.0, 0.0), (0.5, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)], keep_points=keep)
    assert len(lp2.segs) == 5


# --- spec-level reconstruction rules -------------------------------------------------------------


def test_plane_snap_closes_parallel_lap_gap():
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.6))
    # doubler 1 mm above deck top (z = 0.021 instead of 0.020)
    doubler = PlateSpec("doubler", (0.2, 0.1, 0.021), X, Z, 0.010, rect(0.3, 0.2))
    new, adj, _ = reconstruct_specs([deck, doubler])
    by = {p.name: p for p in new}
    assert any(a["kind"] == "plane_snap" and a["bodies"] == ["doubler", "deck"] for a in adj)
    assert by["doubler"].origin[2] + by["doubler"].z_offset == pytest.approx(0.020, abs=1e-9)

    # veto keeps the plate unmoved
    new_v, adj_v, _ = reconstruct_specs([deck, doubler], vetoes=[("plane_snap", "doubler", "deck")])
    by_v = {p.name: p for p in new_v}
    assert by_v["doubler"].z_offset == 0.0
    assert any(a["kind"] == "plane_snap" and a.get("status") == "vetoed" for a in adj_v)


def test_orientation_snap_rotates_nearly_perpendicular_web():
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.6), z_offset=-0.020)
    ang = 1e-3  # within RC_PERP=2e-3
    n_web = (0.0, -math.cos(ang), math.sin(ang))
    web = PlateSpec("web", (0.2, 0.3, 0.0), X, n_web, 0.012, rect(0.4, 0.2))
    new, adj, _ = reconstruct_specs([deck, web])
    by = {p.name: p for p in new}
    assert any(a["kind"] == "orientation_snap" and not a.get("status") for a in adj)
    assert abs(float(np.dot(by["web"].normal, Z))) < 1e-12


def test_tee_projection_closes_gap_and_trims_overlap():
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.6), z_offset=-0.020)
    # web hovering 1.5 mm above deck (gap closure)
    web_gap = PlateSpec(
        "web_gap", (0.1, 0.3, 0.0), X, NY, 0.012, ((0.0, 0.0015), (0.3, 0.0015), (0.3, 0.2), (0.0, 0.2))
    )
    # web penetrating 3 mm into deck (overlap trim)
    web_ovl = PlateSpec(
        "web_ovl", (0.5, 0.3, 0.0), X, NY, 0.012, ((0.0, -0.003), (0.3, -0.003), (0.3, 0.2), (0.0, 0.2))
    )
    new, adj, _ = reconstruct_specs([deck, web_gap, web_ovl])
    by = {p.name: p for p in new}
    kinds = {a["kind"] for a in adj if not a.get("status")}
    assert "gap_closure" in kinds
    assert "overlap_trim" in kinds
    assert by["web_gap"].corners[0][1] == pytest.approx(0.0, abs=1e-9)
    assert by["web_ovl"].corners[0][1] == pytest.approx(0.0, abs=1e-9)


def test_vertex_snap_slides_footprint_corner_onto_partner_corner():
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.6), z_offset=-0.020)
    # web stands flush with deck's y=0 edge, its x-start is 1 mm short of deck's (0, 0) corner
    web = PlateSpec("web", (0.001, 0.006, 0.0), X, NY, 0.012, ((0.0, 0.0), (0.5, 0.0), (0.5, 0.2), (0.0, 0.2)))
    new, adj, _ = reconstruct_specs([deck, web])
    by = {p.name: p for p in new}
    assert any(a["kind"] == "vertex_snap" and not a.get("status") for a in adj)
    assert by["web"].to_world(*by["web"].corners[0][:2])[0] == pytest.approx(0.0, abs=1e-9)


def test_edge_align_snaps_outline_edge_to_larger_plate_corner_edge():
    wall = PlateSpec("wall", (0.0, 0.0, 0.0), X, Y, 0.020, ((0.0, 0.0), (1.0, 0.0), (1.0, -0.8), (0.0, -0.8)))
    # smaller horizontal plate at z=0 whose x-edge is 0.8 mm off wall's x=1.0 through-thickness corner edge
    shelf = PlateSpec("shelf", (0.5, -0.2, 0.0), X, Z, 0.010, rect(0.4992, 0.4))
    cfg = HexPipeConfig().replace(reconstruct={"align_tol": 1.5e-3})
    new, adj, _ = reconstruct_specs([wall, shelf], cfg)
    by = {p.name: p for p in new}
    assert any(a["kind"] == "edge_align" and not a.get("status") for a in adj)
    assert max(c[0] for c in by["shelf"].corners) == pytest.approx(0.5, abs=1e-7)


def test_angled_projection_and_kink_extension(kernel):
    # 1) 45-degree brace landing on a horizontal deck
    deck = PlateSpec("deck", (0.0, 0.0, 0.0), X, Z, 0.030, rect(1.2, 0.6), z_offset=-0.030)
    s45 = math.sqrt(0.5)
    # brace plane tilted 45 deg around Y: xdir=(s45,0,s45), normal=(-s45,0,s45) -> local y = +Y
    # bottom face corner at z=0.001 (within tol=3mm of deck z=0), top face corner at z=0.001+0.012*s45=0.0095
    brace = PlateSpec(
        "brace",
        (0.4, 0.1, 0.001),
        (s45, 0.0, s45),
        (-s45, 0.0, s45),
        0.012,
        rect(0.4, 0.2),
    )
    res = reconstruct_input([deck, brace], [], kernel)
    kinds = {a["kind"] for a in res.adjustments if not a.get("status")}
    assert "angled_projection" in kinds
    assert res.checks["open_shells"] == []
    assert res.checks["invalid_cells"] == []

    # 2) two plates meeting at a 20-degree kink with a 5 mm gap
    ang = math.radians(20.0)
    p1 = PlateSpec("plate_a", (0.0, 0.0, 0.0), X, Z, 0.016, rect(0.5, 0.4))
    p2 = PlateSpec(
        "plate_b",
        (0.505, 0.0, 0.0),
        (math.cos(ang), 0.0, math.sin(ang)),
        (-math.sin(ang), 0.0, math.cos(ang)),
        0.016,
        rect(0.5, 0.4),
    )
    res2 = reconstruct_input([p1, p2], [], kernel)
    kinds2 = {a["kind"] for a in res2.adjustments if not a.get("status")}
    assert "kink_extension" in kinds2
    assert res2.checks["open_shells"] == []
    assert res2.checks["invalid_cells"] == []


def test_kink_miter_plane():
    from ada.fem.hexpipe.input.overlaps import kink_miter_plane

    t, ang = 0.02, math.radians(40.0)
    na, nb = np.array([0.0, 0.0, 1.0]), np.array([-math.sin(ang), 0.0, math.cos(ang)])
    ma, mb = (na, t, 0.0), (nb, t, 0.0)  # (two 20 mm plates through the origin line, 40 deg apart)

    def line(sa, sb, y):  # (a point of the line where a face of A meets a face of B)
        al, be = np.linalg.solve(np.array([[1.0, na @ nb], [na @ nb, 1.0]]), np.array([sa * t / 2, sb * t / 2]))
        return al * na + be * nb + np.array([0.0, y, 0.0])

    outer, inner = [line(1, 1, y) for y in (0.0, 0.3)], [line(-1, -1, y) for y in (0.0, 0.3)]
    square_end = [inner[0] + 0.004 * np.array([1.0, 0.0, 0.0]), inner[1] + 0.004 * np.array([1.0, 0.0, 0.0])]
    p0, m, ta, tb = kink_miter_plane(ma, mb, outer + inner + square_end, 24.0)
    assert ta == pytest.approx(20.0, abs=1e-9) and tb == pytest.approx(20.0, abs=1e-9)
    assert all(abs(float((q - p0) @ m)) < 1e-12 for q in outer + inner)  # (through both lines)
    assert abs(float(m @ np.array([0.0, 1.0, 0.0]))) < 1e-12
    assert kink_miter_plane(ma, mb, outer + inner, 19.0) is None  # (the ends would lean too far)
    crossing = outer + inner + [line(1, -1, 0.0), line(-1, 1, 0.0)]
    assert kink_miter_plane(ma, mb, crossing, 24.0) is None  # (two plates that cross: no kink)
    assert kink_miter_plane(ma, (na, t, 0.01), outer, 24.0) is None  # (parallel plates)


def test_kink_overlap_is_mitred(kernel):
    """Two plates at a 20 deg kink: with ``kink_miter_deg`` 0 the overlap goes to one plate and the
    other is notched around its square end (a strip a few millimetres wide on the first plate's face);
    with a limit above the lean both end at the mitre plane."""
    from ada.fem.hexpipe.report.sliver_audit import audit_cells

    ang = math.radians(20.0)
    p1 = PlateSpec("plate_a", (0.0, 0.0, 0.0), X, Z, 0.016, rect(0.5, 0.4))
    p2 = PlateSpec(
        "plate_b",
        (0.505, 0.0, 0.0),
        (math.cos(ang), 0.0, math.sin(ang)),
        (-math.sin(ang), 0.0, math.cos(ang)),
        0.016,
        rect(0.5, 0.4),
    )
    out = {}
    for deg in (0.0, 24.0, 5.0):
        cfg = HexPipeConfig().replace(reconstruct={"kink_miter_deg": deg})
        res = reconstruct_input([p1, p2], [], kernel, cfg)
        assert res.checks["open_shells"] == [] and res.checks["invalid_cells"] == []
        kinds = [a["kind"] for a in res.adjustments if not a.get("status")]
        cells = {n: kernel.cells_from_brep(b) for n, b in res.cell_breps.items()}
        vol = sum(float(kernel.backend.volume(c)) for s in cells.values() for c in s)
        fs = audit_cells(kernel, cells)
        lap = [f for f in fs if f.kind == "narrow_face" and 1e-3 < f.size < 0.01 and f.length > 0.3]
        out[deg] = (kinds.count("kink_miter"), len(lap), vol, sum(len(s) for s in cells.values()))
    assert out[0.0][0] == 0 and out[0.0][1] >= 1  # (the notch's lap face)
    assert out[24.0][0] == 1 and out[24.0][1] == 0
    assert out[5.0][0] == 0  # (the ends would lean 10 deg: past the limit, the overlap goes to one plate)
    assert out[24.0][2] == pytest.approx(out[0.0][2], rel=1e-9) and out[24.0][3] == out[0.0][3] == 2


def test_kink_miter_gives_the_end_between_two_partners_to_the_web(kernel):
    """A wide plate kinks into two narrower ones with a web between them: the wide plate's end is one
    plane over its whole width; what it had beyond the mitre plane at the web goes to the web."""
    from ada.fem.hexpipe.input.overlaps import resolve_overlaps

    bk = kernel.backend
    t, th, length = 0.02, math.radians(30.0), 0.5
    nb = np.array([math.sin(th), 0.0, math.cos(th)])
    db = np.array([math.cos(th), 0.0, -math.sin(th)])
    p1 = np.array([0.0, 0.0, t])  # (the outer line: the top faces meet)
    p2 = p1 + length * db
    p3, p4 = p2 - t * nb, p1 - t * nb
    inner = np.array([-t * math.tan(th / 2), 0.0, 0.0])  # (the inner line: the bottom faces meet)

    def prism(pts, y0, y1):
        face = bk.polygon_face([(float(p[0]), y0, float(p[2])) for p in pts])
        return bk.extrude(face, (0.0, y1 - y0, 0.0))

    wide = prism([np.array(p, float) for p in ((-0.5, 0, 0), (0, 0, 0), (0, 0, t), (-0.5, 0, t))], 0.0, 0.4)
    shp = [
        wide,
        prism([p1, p2, p3, p4], 0.0, 0.19),
        prism([p1, p2, p3, p4], 0.21, 0.4),
        prism([p1, p2, p3, inner, np.zeros(3)], 0.19, 0.21),  # (the web, around the wide plate's square end)
    ]
    argn = ["wide", "left", "right", "web"]
    mid_b = float(nb @ p1) - t / 2
    meta = {"wide": ((0.0, 0.0, 1.0), t, t / 2), "left": (nb, t, mid_b), "right": (nb, t, mid_b)}
    v_in = {n: float(bk.volume(s)) for n, s in zip(argn, shp)}
    fr = bk.fragment(shp, 0.0)
    cells, per_arg = list(fr.pieces), [fr.image_ids(i) for i in range(len(shp))]
    res = {}
    for deg in (0.0, 24.0):
        cfg = HexPipeConfig().replace(reconstruct={"kink_miter_deg": deg})
        adj: list = []
        out, names, changed = resolve_overlaps(
            kernel, list(shp), list(argn), cells, per_arg, v_in, meta, cfg, None, adj
        )
        assert changed and names == argn and all(bk.is_valid(s) for s in out)
        res[deg] = (dict(zip(names, out)), [a for a in adj if not a.get("status")])
        assert sum(float(bk.volume(s)) for s in out) == pytest.approx(sum(v_in.values()) - 2 * 2.036e-5, rel=1e-4)
    assert [a["kind"] for a in res[0.0][1]] == ["overlap_cut", "overlap_cut"]
    by, adj = res[24.0]
    assert [a["kind"] for a in adj] == ["kink_miter"] * 3 and adj[2]["bodies"] == ["wide", "web"]
    m = np.cross([0.0, 1.0, 0.0], (inner - p1) / np.linalg.norm(inner - p1))  # (the mitre plane's normal)
    for name, side in (("wide", 1.0), ("left", -1.0), ("right", -1.0), ("web", -1.0)):
        sd = (np.asarray(bk.vertex_points(by[name]), float) - p1) @ m
        assert float((side * sd).min()) > -1e-9, name  # (every body on its side of the mitre plane)
    # the web's faces across the kink are whole (no seam where the wide plate's end was)
    y_faces = [f for f in bk.face_infos(by["web"]) if f.kind == "plane" and abs(f.normal[1]) > 0.99]
    assert len(y_faces) == 2
    assert float(bk.volume(by["web"])) == pytest.approx(v_in["web"] + 0.02 * 0.5 * t * t * math.tan(th / 2), rel=1e-6)


def test_layer_split_and_overlap_cut(kernel):
    # two centred parallel touching plates of unequal thickness: 20 mm and 10 mm
    thick = PlateSpec("thick", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.5, 0.4), z_offset=-0.010)
    thin = PlateSpec("thin", (0.5, 0.0, 0.0), X, Z, 0.010, rect(0.5, 0.4), z_offset=-0.005)
    res = reconstruct_input([thick, thin], [], kernel)
    assert any(a["kind"] == "layer_split" and not a.get("status") for a in res.adjustments)
    assert res.checks["by_plate"]["thick"][0] == 3  # 3 layers
    assert res.checks["open_shells"] == []
    assert res.checks["invalid_cells"] == []

    # design overlap: two crossing plates penetrating by 0.05 m
    big = PlateSpec("big", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.6))
    small = PlateSpec("small", (0.4, 0.3, -0.05), X, NY, 0.012, rect(0.2, 0.25))
    res_ov = reconstruct_input([big, small], [], kernel)
    assert any(a["kind"] == "overlap_cut" and not a.get("status") for a in res_ov.adjustments)
    assert res_ov.checks["overlap_pieces"] == []


def test_journal_spec_make_coplanar_and_trim_by_plane():
    a = PlateSpec("plate_a", (0.0, 0.0, 0.0), X, Z, 0.020, rect(1.0, 0.5))
    # plate_b shifted 5 mm up (> auto RC_TOL=3mm, <= journal_move=20mm)
    b = PlateSpec("plate_b", (0.2, 0.1, 0.005), X, Z, 0.020, rect(0.4, 0.3))
    op = {
        "id": "mc1",
        "op": "make_coplanar",
        "enabled": True,
        "params": {
            "control": {"body": "plate_a", "locator": [0.1, 0.1, 0.020], "normal": [0, 0, 1]},
            "targets": [{"body": "plate_b", "locator": [0.3, 0.2, 0.025]}],
        },
    }
    new, adj, _ = reconstruct_specs([a, b], geom_ops=[op])
    by = {p.name: p for p in new}
    assert by["plate_b"].origin[2] + by["plate_b"].z_offset == pytest.approx(0.0, abs=1e-9)
    assert any(r["kind"] == "make_coplanar" and r.get("source") == "journal" for r in adj)


# --- faceted arc refit, conditioning, contact check ----------------------------------------------


def test_faceted_arc_refit_on_layered_prism(kernel):
    bk = kernel.backend
    # build a 12-segment faceted quarter-ring plate (inner r=0.2, outer r=0.4, thickness=0.02)
    n_seg = 12
    angles = np.linspace(0.0, math.pi / 2.0, n_seg + 1)
    outer = [(0.4 * math.cos(a), 0.4 * math.sin(a), 0.0) for a in angles]
    inner = [(0.2 * math.cos(a), 0.2 * math.sin(a), 0.0) for a in reversed(angles)]
    pts = outer + inner
    loop = [(pts[i], pts[(i + 1) % len(pts)]) for i in range(len(pts))]
    face = bk.face_from_loops([loop])
    solid = bk.extrude(face, (0.0, 0.0, 0.02))
    brep = bk.serialize(solid)

    fm = faceted(kernel, brep)
    assert fm["faceted"] is True
    assert fm["facet_chain"] >= 3

    out_brep, rec = fit_exact(kernel, brep, "curved_band")
    assert out_brep is not None, rec
    assert rec["arcs"] >= 2
    assert len(rec["radii"]) == 2
    assert rec["faces"][1] < rec["faces"][0]
    assert faceted(kernel, out_brep)["faceted"] is False


def test_condition_inputs_and_contact_check(kernel):
    bk = kernel.backend
    m1 = np.eye(4)
    m1[:3, 3] = [0.5, 0.5, 0.05]
    b1 = bk.transform(bk.make_box(1.0, 1.0, 0.1), m1)
    m2 = np.eye(4)
    m2[:3, 3] = [0.5, 0.5, 0.15]
    b2 = bk.transform(bk.make_box(0.2, 0.2, 0.1), m2)
    m2_far = np.eye(4)
    m2_far[:3, 3] = [0.5, 0.5, 0.155]  # opened 5 mm gap
    b2_far = bk.transform(bk.make_box(0.2, 0.2, 0.1), m2_far)

    breps_in = {"base": bk.serialize(b1), "top": bk.serialize(b2)}
    cond_out, _ = condition_inputs(kernel, breps_in)
    assert set(cond_out) == {"base", "top"}

    # moved top away -> contact_check flags lost contact
    breps_moved = {"base": bk.serialize(b1), "top": bk.serialize(b2_far)}
    lost, _still = contact_check(
        kernel,
        breps_in,
        breps_moved,
        [{"kind": "plane_snap", "bodies": ["top", "base"]}],
    )
    assert len(lost) == 1 and lost[0]["gap_after"] == pytest.approx(0.005, abs=1e-4)


# --- body-level adjust modules: geomops, weld, vcrevice ------------------------------------------


def test_weld_grind_kink_split_and_angled_pairs(kernel):
    ang = math.radians(30.0)
    p1 = PlateSpec("plate_a", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.4, 0.3))
    p2 = PlateSpec(
        "plate_b",
        (0.402, 0.0, 0.0),
        (math.cos(ang), 0.0, math.sin(ang)),
        (-math.sin(ang), 0.0, math.cos(ang)),
        0.020,
        rect(0.4, 0.3),
    )
    built = build_bodies(kernel, [p1, p2], opts=DefeatureOptions())
    ba, bb = built.breps["plate_a"], built.breps["plate_b"]
    da, db = (0.0, 0.0, 1.0), (-math.sin(ang), 0.0, math.cos(ang))

    pairs = angled_pairs(
        kernel, {"plate_a": {"brep": ba, "sweep_dir": da}, "plate_b": {"brep": bb, "sweep_dir": db}}, gap=0.01
    )
    assert len(pairs) == 1 and pairs[0]["angle_deg"] == pytest.approx(30.0, abs=0.1)

    welded, rec = weld_grind(kernel, ba, da, bb, db)
    assert rec["bodies"] == 1 and rec["volume_after"] > 0
    parts = kink_split(kernel, welded, da, db, (0.2, 0.15, 0.01), (0.6, 0.15, 0.10))
    assert len(parts) == 3


def test_body_level_geomops_trim_and_vcrevice(kernel):
    bk = kernel.backend
    # trim_by_plane on body level: body_b overhangs x=0.502 past body_a's x=0.5 face
    p_a = PlateSpec("ctl", (0.0, 0.0, 0.0), X, Z, 0.020, rect(0.5, 0.4))
    p_b = PlateSpec("tgt", (0.0, 0.0, 0.020), X, Z, 0.020, rect(0.502, 0.4))
    built = build_bodies(kernel, [p_a, p_b], opts=DefeatureOptions())
    op = {
        "id": "tr1",
        "op": "trim_by_plane",
        "params": {
            "control": {"body": "ctl", "locator": [0.5, 0.2, 0.010], "normal": [1, 0, 0]},
            "bodies": ["tgt"],
            "remove_side": {"cells": [{"body": "tgt", "locator": [0.501, 0.2, 0.030]}]},
        },
    }
    out_b, recs, _ = apply_geom_ops(kernel, built.breps, [op])
    assert any(r["status"] == "applied" for r in recs)
    bb_after = bk.bbox(bk.deserialize_brep(out_b["tgt"]))
    assert bb_after[3] == pytest.approx(0.5, abs=1e-5)

    # V-crevice: two blocks touching along (x=0, z=0), opening by 10 deg to ~5 mm mouth
    ang = math.radians(10.0)
    m_flat = np.eye(4)
    m_flat[:3, 3] = [0.015, 0.1, -0.01]
    s_flat = bk.transform(bk.make_box(0.03, 0.2, 0.02), m_flat)
    # tilted plate resting on z=0 at x=0 and rising at 10 deg
    pts = [
        (0.0, 0.0, 0.0),
        (0.03 * math.cos(ang), 0.0, 0.03 * math.sin(ang)),
        (0.03 * math.cos(ang) - 0.01 * math.sin(ang), 0.0, 0.03 * math.sin(ang) + 0.01 * math.cos(ang)),
        (-0.01 * math.sin(ang), 0.0, 0.01 * math.cos(ang)),
    ]
    face_t = bk.face_from_loops([[(pts[i], pts[(i + 1) % 4]) for i in range(4)]])
    s_tilt = bk.extrude(face_t, (0.0, 0.2, 0.0))
    breps_v = {"base": bk.serialize(s_flat), "flange": bk.serialize(s_tilt)}
    out_v, v_recs = fill_vcrevices(kernel, breps_v)
    assert any(r["status"] == "filled" for r in v_recs)
    assert bk.volume(bk.deserialize_brep(out_v["flange"])) > bk.volume(s_tilt)


# --- integration: synthetic gate cases -----------------------------------------------------------


@pytest.mark.parametrize("case", GATE_CASES)
def test_reconstruct_input_on_synthetic_gate_cases(kernel, case):
    plates = gate_case(case, kernel)
    res = reconstruct_input(plates, [], kernel)
    assert len(res.bodies) == len(plates)
    assert res.checks["open_shells"] == []
    assert res.checks["invalid_cells"] == []
    assert res.checks.get("contacts_lost", []) == []
    assert abs(res.checks["volume_error"]) < 1e-6
    assert res.checks["compound_valid"] is True


@pytest.mark.parametrize("at", [(0.0, 0.0, 0.0), (270.0, 90.0, 520.0)])
def test_reconstruct_joins_the_seams_booleans_left_wherever_the_model_lies(kernel, at):
    """A body that came as the union of two flush blocks partitions as one block: its seam would put a
    ring of nodes on it that its neighbours know nothing of. The kernel's own unify loses such seams
    only near the origin."""
    bk = kernel.backend
    if not callable(getattr(bk, "unify_same_domain", None)):
        pytest.skip("no unify_same_domain in this backend")
    c, s = math.cos(0.7), math.sin(0.7)
    turn = np.array([[c, 0.0, -s, at[0]], [0.0, 1.0, 0.0, at[1]], [s, 0.0, c, at[2]], [0.0, 0.0, 0.0, 1.0]])

    def block(x0, x1):
        m = np.eye(4)
        m[0, 3] = 0.5 * (x0 + x1)
        return bk.transform(bk.make_box(x1 - x0, 0.3, 0.04), turn @ m)

    union = bk.solids(bk.boolean(BoolOpEnum.UNION, block(0.0, 0.4), block(0.4, 0.45)))[0]
    assert len(bk.faces(union)) > 6
    try:
        bk.unify_same_domain(union)
    except NotImplementedError as exc:
        pytest.skip(str(exc)[:80])
    res = reconstruct_input([], [SolidSpec(name="BLOCK", brep=bk.serialize(union))], kernel, HexPipeConfig())
    cells = bk.solids(bk.deserialize_brep(res.cell_breps["BLOCK"]))
    assert [(len(bk.faces(x)), len(bk.edges(x))) for x in cells] == [(6, 12)]
    assert bk.volume(cells[0]) == pytest.approx(0.45 * 0.3 * 0.04, rel=1e-6)
