"""Synthetic unit tests for solid-to-plate alignment, acute-angle kinks, mesher guards, and STEP/publish exports."""

from __future__ import annotations

import math

import numpy as np
import pytest

from ada.cad import available_backends
from ada.fem.hexpipe import HexPipeConfig, PlateSpec, SolidSpec
from ada.fem.hexpipe.adjust.vcrevice import fill_vcrevices
from ada.fem.hexpipe.geom.facade import Kernel
from ada.fem.hexpipe.input.build import build_bodies
from ada.fem.hexpipe.input.reconstruct import reconstruct_input, reconstruct_specs
from ada.fem.hexpipe.input.solid_align import (
    _replace_planes,
    align_end_faces_to_neighbors,
    flush_boundary_plane_trim,
    snap_plate_arcs_to_solids,
    snap_plate_edges_to_solids,
    snap_plate_vertices_to_solids,
)
from ada.fem.hexpipe.mesh.sweep_mesher import (
    _has_crossing,
    _hot_scc_culprits,
    _q2,
    _q2_fast,
)
from ada.fem.hexpipe.report.step import (
    export_fused_manifold_step,
    export_nonmanifold_partition,
)

X, Y, Z = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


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


def _box_brep(kernel: Kernel, lo: tuple[float, float, float], hi: tuple[float, float, float]) -> str:
    bk = kernel.backend
    dims = [hi[i] - lo[i] for i in range(3)]
    mat = np.eye(4)
    mat[:3, 3] = [0.5 * (lo[i] + hi[i]) for i in range(3)]
    return bk.serialize(bk.transform(bk.make_box(*dims), mat))


def test_snap_plate_edges_to_solids(kernel):
    """A straight plate outline edge tilted slightly within 2 mm of a solid face snaps flush onto that face."""
    solid_breps = {"block": _box_brep(kernel, (0.0, 0.0, 0.0), (1.0, 0.2, 0.5))}
    # Plate on y=[0.20, 0.24] with normal=-Y (so y_local = +Z) and bottom edge at z=0.5012..0.5000
    plate = PlateSpec(
        name="flange",
        origin=(0.0, 0.24, 0.0),
        xdir=X,
        normal=(0.0, -1.0, 0.0),
        thickness=0.04,
        corners=((0.1, 0.5012), (0.9, 0.5000), (0.9, 0.9), (0.1, 0.9)),
    )
    recs: list[dict] = []
    out = snap_plate_edges_to_solids(kernel, [plate], solid_breps, HexPipeConfig(), recs)
    assert any(r["kind"] == "solid_edge_snap" for r in recs)
    from ada.fem.hexpipe.input.snaps import PlateFrame

    fa = PlateFrame(out[0])
    pts_w = [fa.w(c[0], c[1], 0.0) for c in out[0].corners]
    snapped_z = sorted(abs(p[2] - 0.5) for p in pts_w)[:2]
    assert max(snapped_z) < 1e-6


def test_snap_plate_arcs_to_solids(kernel):
    """A negative-radius plate arc snaps onto a matching coaxial cylindrical face of a solid."""
    bk = kernel.backend
    from ada.geom import Geometry
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.solids import Cylinder

    geom = Geometry(
        "cyl",
        Cylinder(Axis2Placement3D((0.5, 0.0, 0.5), axis=Y, ref_direction=X), radius=0.3005, height=0.4),
    )
    cyl_shape = bk.build(geom)
    solid_breps = {"pin": bk.serialize(cyl_shape)}

    # Plate in XZ plane (normal=-Y so xdir=X, ydir=+Z) with quarter arc R=0.3000 centered at (0.5, 0.5)
    plate = PlateSpec(
        name="cheek",
        origin=(0.0, 0.42, 0.0),
        xdir=X,
        normal=(0.0, -1.0, 0.0),
        thickness=0.02,
        corners=(
            (0.0, 0.0),
            (0.8, 0.0),
            (0.8, 0.5),
            (0.5, 0.5, -0.3000),
            (0.5, 0.8),
            (0.0, 0.8),
        ),
    )
    recs: list[dict] = []
    out = snap_plate_arcs_to_solids(kernel, [plate], solid_breps, recs)
    assert any(r["kind"] == "coaxial_arc_snap" for r in recs)
    arc_c = [c for c in out[0].corners if len(c) > 2 and c[2] < 0][0]
    assert abs(arc_c[2]) == pytest.approx(0.3005, abs=1e-6)


def test_flush_boundary_plane_trim(kernel):
    """An exterior cluster of slightly misaligned end faces plus an overhanging tilted plate end are trimmed flush."""
    bk = kernel.backend
    b1 = _box_brep(kernel, (0.0, 0.0, 0.0), (1.0002, 0.04, 0.5))
    b2 = _box_brep(kernel, (0.0, 0.30, 0.0), (1.0005, 0.34, 0.5))
    # Tilted plate spanning y=[0.04, 0.30] and overhanging x=1.0002..1.0040 at ~9 deg
    ang = math.radians(9.0)
    tilted = PlateSpec(
        name="brace",
        origin=(0.5, 0.04, 0.45),
        xdir=(math.cos(ang), 0.0, math.sin(ang)),
        normal=(-math.sin(ang), 0.0, math.cos(ang)),
        thickness=0.02,
        corners=((0.0, 0.0), (0.511, 0.0), (0.511, 0.26), (0.0, 0.26)),
    )
    from ada.fem.hexpipe.input.build import build_bodies

    b3 = build_bodies(kernel, [tilted], []).breps["brace"]
    bodies_map = {"wall_a": b1, "wall_b": b2, "brace": b3}
    recs: list[dict] = []
    flush_boundary_plane_trim(kernel, bodies_map, recs)
    assert any(r["kind"] == "boundary_plane_trim" for r in recs)
    # All three bodies must now share the exact same max x coordinate within 1e-6
    xmax = [float(bk.bbox(bk.deserialize_brep(bodies_map[k]))[3]) for k in ("wall_a", "wall_b", "brace")]
    assert max(xmax) - min(xmax) < 1e-5


def test_acute_kink_touching_inner_corner_exceeding_angled_tol():
    """Two thick plates touching at their inner corner at ~23 deg extend cleanly even when miter slide > angled_tol."""
    # Plate A: t=0.025, horizontal x in [0, 0.6], inner face at z=0.025, outer face at z=0.0
    # Plate B: t=0.030, tilted 23 deg, inner corner touching A's inner corner at (0.6, y, 0.025)
    ang = math.radians(23.0)
    p_a = PlateSpec("plate_a", (0.0, 0.0, 0.0), X, Z, 0.025, ((0.0, 0.0), (0.6, 0.0), (0.6, 0.4), (0.0, 0.4)))
    # Place plate_b so its z=t face (inner face) starts at (0.6, 0, 0.025) and runs at +23 deg
    nb = (-math.sin(ang), 0.0, math.cos(ang))
    xb = (math.cos(ang), 0.0, math.sin(ang))
    # Origin at outer face corner so origin + t * nb = (0.6, 0.0, 0.025)
    orig_b = (0.6 - 0.030 * nb[0], 0.0, 0.025 - 0.030 * nb[2])
    p_b = PlateSpec("plate_b", orig_b, xb, nb, 0.030, ((0.0, 0.0), (0.6, 0.0), (0.6, 0.4), (0.0, 0.4)))
    cfg = HexPipeConfig().replace(reconstruct={"angled_tol": 0.015})
    new_p, adj, _ = reconstruct_specs([p_a, p_b], cfg)
    assert any(a["kind"] == "kink_extension" and not a.get("status") for a in adj)
    by = {p.name: p for p in new_p}
    # Plate A's outer corner extended past x=0.6 to meet plate B's outer plane
    assert max(c[0] for c in by["plate_a"].corners) > 0.610


def test_sweep_mesher_crossing_q2_fast_and_scc():
    """Verify 2D crossing guard, fast planar quality parity, and SCC feedback-cycle culprit isolation."""
    square = np.array([[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]])
    bowtie = np.array([[0.0, 0.0], [1.0, 1.0], [1.0, 0.0], [0.0, 1.0]])
    assert _has_crossing([square]) is False
    assert _has_crossing([bowtie]) is True

    for poly in (
        np.array([[0.0, 0.0], [2.0, 0.1], [1.8, 1.5], [0.2, 1.2]]),
        np.array([[0.0, 0.0], [0.2, 1.2], [1.8, 1.5], [2.0, 0.1]]),  # CW
        np.array([[0.0, 0.0], [1.0, 0.0], [0.4, 0.9]]),
    ):
        assert _q2_fast(poly[:, 0].tolist(), poly[:, 1].tolist()) == pytest.approx(_q2(poly), abs=1e-12)

    # Feedback cycle e1 -> e2 -> e3 -> e1 amplified by cell 10 (al=2), feeding downstream cell 20 (al=2, e3 -> e4)
    links = [
        (1, 2, 10, 2),
        (2, 3, 11, 0),
        (3, 1, 12, 0),
        (3, 4, 20, 2),  # downstream amplifier NOT in the cycle!
        (4, 5, 21, 0),
    ]
    hot = {1, 2, 3, 4, 5}
    assert _hot_scc_culprits(links, hot) == [10]


def test_manifold_and_nonmanifold_exports_on_hollow_box(kernel, tmp_path):
    """Fused manifold export preserves an enclosed cavity and produces a valid closed solid; non-manifold preserves shared faces."""
    # Build a 6-plate closed hollow box (outer 1x1x1, wall 0.05 -> enclosed air cavity 0.9x0.9x0.9 = 0.729 m3)
    bodies = {
        "bot": _box_brep(kernel, (0.0, 0.0, 0.0), (1.0, 1.0, 0.05)),
        "top": _box_brep(kernel, (0.0, 0.0, 0.95), (1.0, 1.0, 1.0)),
        "xm": _box_brep(kernel, (0.0, 0.0, 0.05), (0.05, 1.0, 0.95)),
        "xp": _box_brep(kernel, (0.95, 0.0, 0.05), (1.0, 1.0, 0.95)),
        "ym": _box_brep(kernel, (0.05, 0.0, 0.05), (0.95, 0.05, 0.95)),
        "yp": _box_brep(kernel, (0.05, 0.95, 0.05), (0.95, 1.0, 0.95)),
    }
    vol_expected = 1.0 - 0.9**3  # 0.271 m3
    man = export_fused_manifold_step(kernel, bodies, tmp_path / "hollow.step", unit="mm")
    assert man["ok"] is True
    assert man["components"] == 1
    assert man["volume_out"] == pytest.approx(vol_expected, rel=1e-3)

    nm = export_nonmanifold_partition(
        kernel,
        bodies,
        brep_path=tmp_path / "hollow_nm.brep",
        step_path=tmp_path / "hollow_nm.step",
    )
    assert nm["ok"] is True
    assert nm["solids_out"] == 6
    assert nm["shared_internal_faces"] >= 12


def test_project_plates_to_cylindrical_solid(kernel):
    """A radial stiffener whose flat end grazes a cylinder extends through its thickness and trims flush."""
    bk = kernel.backend
    from ada.geom import Geometry
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.solids import Cylinder

    r_cyl = 0.34
    geom = Geometry(
        "drum",
        Cylinder(Axis2Placement3D((0.0, 0.0, 0.0), axis=Y, ref_direction=X), radius=r_cyl, height=0.4),
    )
    solid_breps = {"drum": bk.serialize(bk.build(geom))}
    # Radial plate along +X, normal=+Z, centered vertically around z=0 (z in [-0.015, +0.015]),
    # flat inner end tangent to cylinder at x = r_cyl (so its top/bottom corners sit ~0.33 mm off the cylinder).
    plate = PlateSpec(
        name="fin",
        origin=(0.0, 0.0, -0.015),
        xdir=X,
        normal=Z,
        thickness=0.03,
        corners=((r_cyl, 0.05), (0.60, 0.05), (0.60, 0.35), (r_cyl, 0.35)),
    )
    rc = reconstruct_input([plate], [SolidSpec("drum", solid_breps["drum"])], kernel, HexPipeConfig())
    assert any(r["kind"] == "angled_projection" for r in rc.adjustments)
    assert any(r["kind"] == "solid_end_trim" for r in rc.adjustments)
    fin_sh = bk.deserialize_brep(rc.body_breps["fin"])
    assert bk.is_valid(fin_sh) and bk.shell_closed(fin_sh)
    assert any(fi.kind == "cylinder" for fi in bk.face_infos(fin_sh))
    pts = np.asarray(bk.vertex_points(fin_sh), float).reshape(-1, 3)
    assert float(np.hypot(pts[:, 0], pts[:, 2]).min()) == pytest.approx(r_cyl, abs=1e-4)


def test_a_face_move_the_kernel_refuses_is_made_on_a_step_copy(kernel, monkeypatch):
    """A refused move is tried again on the body read back from STEP, and the moved faces are named in it."""
    bk = kernel.backend
    if not hasattr(bk, "replace_face_planes"):
        pytest.skip("backend has no replace_face_planes")
    box = bk.deserialize_brep(_box_brep(kernel, (0.0, 0.0, 0.0), (0.4, 0.2, 0.1)))
    top = next(i for i, f in enumerate(bk.face_infos(box)) if f.centroid[2] > 0.099)
    side = next(i for i, f in enumerate(bk.face_infos(box)) if f.centroid[0] > 0.399)
    moves = [(top, ((0.2, 0.1, 0.101), Z)), (side, ((0.401, 0.1, 0.05), X))]
    real, tried = bk.replace_face_planes, []
    try:
        real(box, moves, 1e-7)
    except NotImplementedError:
        pytest.skip(f"{kernel.name}: replace_face_planes not implemented in this backend build")

    def refuse_the_body(shape, planes, tolerance):
        tried.append(shape is box)
        if shape is box:
            raise ValueError("the rebuilt solid is not valid")
        return real(shape, planes, tolerance)

    monkeypatch.setattr(bk, "replace_face_planes", refuse_the_body)
    moved, found = _replace_planes(bk, box, moves)
    assert tried == [True, False]
    assert float(bk.volume(moved)) == pytest.approx(0.401 * 0.2 * 0.101, rel=1e-6)
    infos = bk.face_infos(moved)
    assert infos[found[0]].centroid[2] == pytest.approx(0.101) and infos[found[1]].centroid[0] == pytest.approx(0.401)

    def refuse(shape, planes, tolerance):
        raise ValueError("the rebuilt solid is not valid")

    monkeypatch.setattr(bk, "replace_face_planes", refuse)
    with pytest.raises(ValueError, match="not valid"):
        _replace_planes(bk, box, moves)


def test_align_end_faces_to_neighbors_same_sense_and_micro_gap(kernel):
    """End faces align flush onto a larger neighbour face and tiny opposing micro-gaps close cleanly."""
    bk = kernel.backend
    if not hasattr(bk, "replace_face_planes"):
        pytest.skip("backend has no replace_face_planes")
    try:
        bk.replace_face_planes(bk.make_box(0.1, 0.1, 0.1), [(0, ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)))], 1e-7)
    except NotImplementedError:
        pytest.skip(f"{kernel.name}: replace_face_planes not implemented in this backend build")
    except Exception:  # noqa: BLE001
        pass
    # 1. Governing wall tilted by 2 deg around Z, spanning x in [0, 0.5], z in [0, 0.5]
    ang = math.radians(2.0)
    n_gov = (-math.sin(ang), math.cos(ang), 0.0)
    x_gov = (math.cos(ang), math.sin(ang), 0.0)
    wall = PlateSpec(
        name="wall",
        origin=(0.0, 0.0, 0.0),
        xdir=x_gov,
        normal=n_gov,
        thickness=0.02,
        corners=((0.0, 0.0), (0.5, 0.0), (0.5, 0.5), (0.0, 0.5)),
    )
    # Small touching tab whose top face (area 0.009 < 0.35 * max_area 0.04) is horizontal near wall's tilted outer face
    # Note: ydir = n_gov x x_gov = -Z, so wall spans z in [-0.5, 0.0].
    y_at_mid = 0.02 * math.cos(ang) + 0.05 * math.sin(ang)
    tab_brep = _box_brep(kernel, (0.02, -0.25, -0.25), (0.08, y_at_mid, -0.10))
    # 2. Separate plate butt-joint pair with a 0.02 mm opposing micro-gap on x=1.0 vs x=1.00002
    bigblk = _box_brep(kernel, (1.00002, 0.0, 0.0), (1.50, 0.2, 0.03))
    smallblk = _box_brep(kernel, (0.60, 0.0, 0.0), (1.0, 0.2, 0.03))

    b_map = {
        "wall": build_bodies(kernel, [wall], []).breps["wall"],
        "tab": tab_brep,
        "bigblk": bigblk,
        "smallblk": smallblk,
    }
    recs: list[dict] = []
    align_end_faces_to_neighbors(kernel, b_map, recs)
    assert any(r["kind"] == "neighbor_face_align" and "tab" in r["bodies"] for r in recs)
    assert any(r["kind"] == "neighbor_face_align" and "smallblk" in r["bodies"] for r in recs)
    # Opposing micro-gap between smallblk and bigblk is now closed to < 1e-6 m
    sb_sh = bk.deserialize_brep(b_map["smallblk"])
    bb_sh = bk.deserialize_brep(b_map["bigblk"])
    assert float(bk.distance(sb_sh, bb_sh)) < 1e-6


def test_vcrevice_fills_with_micron_root_overlap(kernel):
    """A V-crevice whose root vertices overlap by a few microns (< ROOT_TOL) is still filled cleanly."""
    bk = kernel.backend
    # Plate A: horizontal block z in [0, 0.03], x in [0, 0.4]
    a_brep = _box_brep(kernel, (0.0, 0.0, 0.0), (0.4, 0.2, 0.03))
    # Plate B: angled by -10 deg so its x=0 end opens away from Plate A at z=0.03 (~5.2 mm mouth)
    # while its root at z=0 overlaps Plate A's x=0.4 face by 5e-6 m (< ROOT_TOL = 1e-4 m).
    ang = math.radians(-10.0)
    xb = (math.cos(ang), 0.0, math.sin(ang))
    nb = (-math.sin(ang), 0.0, math.cos(ang))
    b_plate = PlateSpec(
        name="angled",
        origin=(0.4 - 5e-6, 0.0, 0.0),
        xdir=xb,
        normal=nb,
        thickness=0.03,
        corners=((0.0, 0.0), (0.3, 0.0), (0.3, 0.2), (0.0, 0.2)),
    )
    b_brep = build_bodies(kernel, [b_plate], []).breps["angled"]
    out_breps, recs = fill_vcrevices(kernel, {"base": a_brep, "angled": b_brep})
    assert any(r["kind"] == "v_crevice" and r["status"] == "filled" for r in recs)
    for nm in ("base", "angled"):
        sh = bk.deserialize_brep(out_breps[nm])
        assert bk.is_valid(sh) and bk.shell_closed(sh)


def test_project_tilted_concave_arc_to_cylindrical_solid(kernel):
    """A tilted plate with a concave circular cutout extends into a vertical cylinder and trims onto it."""
    bk = kernel.backend
    from ada.geom import Geometry
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.solids import Cylinder

    r_cyl = 0.306
    geom = Geometry(
        "pipe",
        Cylinder(Axis2Placement3D((0.0, 0.0, 0.0), axis=Y, ref_direction=X), radius=r_cyl, height=0.5),
    )
    solid_breps = {"pipe": bk.serialize(bk.build(geom))}
    # Plate tilted 3.5 deg around Z (normal = (-sin 3.5, cos 3.5, 0)), with a 38-deg concave arc
    # wrapping around the X>0 side of the cylinder (angles -19 deg .. +19 deg in XZ).
    tilt = math.radians(3.5)
    n_p = (-math.sin(tilt), math.cos(tilt), 0.0)
    x_p = (math.cos(tilt), math.sin(tilt), 0.0)
    # y_p = n_p x x_p = (0, 0, -1), so local (u, v) maps roughly to (x, -z)
    half = math.radians(19.0)
    # Put outer z=t face tangent to R=r_cyl at endpoints (u = r_cyl * cos(half), v = +- r_cyl * sin(half));
    # because the plate is tilted 3.5 deg, its z=0 face pulls ~1.5 mm away from the cylinder.
    t_p = 0.025
    u_end = r_cyl * math.cos(half) + t_p * math.sin(tilt)
    v_end = r_cyl * math.sin(half)
    u_apex = r_cyl / math.cos(half) + t_p * math.sin(tilt)
    plate = PlateSpec(
        name="cheek",
        origin=(0.0, 0.15, 0.0),
        xdir=x_p,
        normal=n_p,
        thickness=t_p,
        corners=(
            (0.80, -0.25),
            (u_end, -v_end),
            (u_apex, 0.0, r_cyl),
            (u_end, v_end),
            (0.80, 0.25),
        ),
    )
    rc = reconstruct_input([plate], [SolidSpec("pipe", solid_breps["pipe"])], kernel, HexPipeConfig())
    assert any(r["kind"] == "angled_projection" for r in rc.adjustments)
    assert any(r["kind"] == "solid_end_trim" for r in rc.adjustments)
    sh = bk.deserialize_brep(rc.body_breps["cheek"])
    assert bk.is_valid(sh) and bk.shell_closed(sh)
    cyl_faces = [f for f, fi in zip(bk.faces(sh), bk.face_infos(sh)) if fi.kind == "cylinder"]
    assert cyl_faces
    # Every vertex on the trimmed cylindrical cutout must now lie on the vertical cylinder R=r_cyl
    pts = np.vstack([np.asarray(bk.vertex_points(f), float).reshape(-1, 3) for f in cyl_faces])
    rad = np.hypot(pts[:, 0], pts[:, 2])
    assert float(np.abs(rad - r_cyl).max()) < 1e-4


def test_snap_plate_vertices_to_solids_preserves_arc_endpoints(kernel):
    """Sharp plate outline corners snap within tol onto a solid vertex, while circular-arc endpoints stay untouched."""
    solid_breps = {"block": _box_brep(kernel, (0.0, 0.0, 0.0), (0.5, 0.2, 0.5))}
    # Corner (0.50015, 0.50010) sits 0.18 mm from solid vertex (0.5, 0.2, 0.5) in XZ;
    # corner (0.50015, 0.00010) is adjacent to a negative-radius arc and MUST stay untouched.
    plate = PlateSpec(
        name="cheek",
        origin=(0.0, 0.20, 0.0),
        xdir=X,
        normal=(0.0, -1.0, 0.0),
        thickness=0.02,
        corners=(
            (0.50015, 0.50010),
            (0.9, 0.5),
            (0.9, 0.0),
            (0.7, 0.0, -0.2),
            (0.50015, 0.00010),
            (0.5, 0.25),
        ),
    )
    recs: list[dict] = []
    out = snap_plate_vertices_to_solids(kernel, [plate], solid_breps, HexPipeConfig(), recs)
    assert any(r["kind"] == "solid_vertex_snap" for r in recs)
    # Sharp corner 0 snapped onto (0.5, 0.5)
    assert out[0].corners[0][:2] == pytest.approx((0.5, 0.5), abs=1e-6)
    # Arc-adjacent corner 4 was NOT perturbed
    assert out[0].corners[4][:2] == pytest.approx((0.50015, 0.00010), abs=1e-9)


def test_flush_boundary_plane_trim_overhang_no_sliver(kernel):
    """Overhanging tilted end face with inner vertex < 1.5 mm inside d_cut aligns flush without creating a sliver."""
    bk = kernel.backend
    if not hasattr(bk, "replace_face_planes"):
        pytest.skip("backend has no replace_face_planes")
    b1 = _box_brep(kernel, (0.0, 0.0, 0.0), (1.0001, 0.04, 0.5))
    b2 = _box_brep(kernel, (0.0, 0.30, 0.0), (1.0003, 0.34, 0.5))
    # Tilted plate overhanging x=1.0001 by ~2 mm with its inner end vertex ~0.3 mm inside d_cut (~1.00008)
    ang = math.radians(7.0)
    tilted = PlateSpec(
        name="brace",
        origin=(0.5, 0.04, 0.45),
        xdir=(math.cos(ang), 0.0, math.sin(ang)),
        normal=(-math.sin(ang), 0.0, math.cos(ang)),
        thickness=0.02,
        corners=((0.0, 0.0), (0.5056, 0.0), (0.5056, 0.26), (0.0, 0.26)),
    )
    b3 = build_bodies(kernel, [tilted], []).breps["brace"]
    bodies_map = {"wall_a": b1, "wall_b": b2, "brace": b3}
    recs: list[dict] = []
    flush_boundary_plane_trim(kernel, bodies_map, recs)
    assert any(r["kind"] == "boundary_plane_trim" and "brace" in r["bodies"] for r in recs)
    sh3 = bk.deserialize_brep(bodies_map["brace"])
    assert bk.is_valid(sh3) and bk.shell_closed(sh3)
    assert len(bk.faces(sh3)) == 6
    assert min(float(ei.length) for ei in bk.edge_infos(sh3)) > 5e-3


def test_tiny_orientation_snap_and_resolved_breps_overlap_free(kernel):
    """A 0.07 deg tilted web with a small design overlap snaps perpendicular and yields overlap-free resolved_body_breps."""
    bk = kernel.backend
    # Vertical flange in YZ at x in [0.0, 0.03]
    flange = PlateSpec(
        name="flange",
        origin=(0.0, 0.0, 0.0),
        xdir=Y,
        normal=X,
        thickness=0.03,
        corners=((0.0, 0.0), (0.6, 0.0), (0.6, 0.6), (0.0, 0.6)),
    )
    # Web plate tilted 0.07 deg around Z, penetrating flange by 2 mm (overlap_cut removes the overlap)
    ang = math.radians(0.07)
    web = PlateSpec(
        name="web",
        origin=(0.028, 0.30, 0.0),
        xdir=(math.cos(ang), math.sin(ang), 0.0),
        normal=(-math.sin(ang), math.cos(ang), 0.0),
        thickness=0.02,
        corners=((0.0, 0.0), (0.5, 0.0), (0.5, 0.6), (0.0, 0.6)),
    )
    rc = reconstruct_input([flange, web], [], kernel, HexPipeConfig())
    assert rc.checks.get("contacts_lost", []) == []
    # Orientation snap rotated web to exact perpendicular (normal aligned with Y)
    by = {p.name: p for p in rc.plates}
    assert abs(float(np.dot(by["web"].normal, X))) < 1e-6
    # resolved_body_breps is populated and overlap-free
    assert set(rc.resolved_body_breps.keys()) == {"flange", "web"}
    sh_f = bk.deserialize_brep(rc.resolved_body_breps["flange"])
    sh_w = bk.deserialize_brep(rc.resolved_body_breps["web"])
    from ada.geom.booleans import BoolOpEnum

    inter = bk.boolean(BoolOpEnum.INTERSECTION, sh_f, sh_w)
    assert float(bk.volume(inter)) < 1e-8


def test_kink_seam_align_removes_micro_step(kernel):
    """Two tilted plates meeting along a coplanar horizontal seam snap onto their exact inner kink line."""
    bk = kernel.backend
    if not hasattr(bk, "replace_face_planes"):
        pytest.skip("backend has no replace_face_planes")
    # Build two XZ-profile prisms extruded along Y in [0.0, 0.4] meeting at z = 0.000020
    # while their inner faces intersect cleanly at (x = 0.0, z = 0.0):
    #   lower plate: inner face vertical x = 0, outer face x = 0.035, z in [-0.4, 0.000020]
    #   upper plate: inner face tilted 30 deg (x = -z * tan(30°)), z in [0.000020, 0.4]
    # At z = 0.000020, lower inner face is at x = 0.0 while upper inner face is at x = -11.5 um!
    z_seam = 2e-5
    tan30 = math.tan(math.radians(30.0))
    # Note: ydir = Y x X = -Z, so v = -z -> z = -v!
    lower = PlateSpec(
        name="lower",
        origin=(0.0, 0.0, 0.0),
        xdir=X,
        normal=Y,
        thickness=0.4,
        corners=((0.0, 0.4), (0.035, 0.4), (0.035, -z_seam), (0.0, -z_seam)),
    )
    upper = PlateSpec(
        name="upper",
        origin=(0.0, 0.0, 0.0),
        xdir=X,
        normal=Y,
        thickness=0.4,
        corners=(
            (-z_seam * tan30, -z_seam),
            (0.035, -z_seam),
            (0.035 - 0.4 * tan30, -0.4),
            (-0.4 * tan30, -0.4),
        ),
    )
    b_map = build_bodies(kernel, [lower, upper], []).breps
    recs: list[dict] = []
    align_end_faces_to_neighbors(kernel, b_map, recs)
    assert any(r["kind"] == "kink_seam_align" for r in recs)
    # Verify both bodies now meet at z == 0.0 (inner vertices identical to < 1e-6 m)
    pts_l = np.asarray(bk.vertex_points(bk.deserialize_brep(b_map["lower"])), float)
    pts_u = np.asarray(bk.vertex_points(bk.deserialize_brep(b_map["upper"])), float)
    near_l = pts_l[(np.abs(pts_l[:, 0]) < 1e-3) & (np.abs(pts_l[:, 2]) < 1e-3)]
    near_u = pts_u[(np.abs(pts_u[:, 0]) < 1e-3) & (np.abs(pts_u[:, 2]) < 1e-3)]
    assert len(near_l) >= 2 and len(near_u) >= 2
    assert float(np.abs(near_l[:, 0]).max()) < 1e-6
    assert float(np.abs(near_u[:, 0]).max()) < 1e-6
    assert float(np.abs(near_l[:, 2]).max()) < 1e-6
    assert float(np.abs(near_u[:, 2]).max()) < 1e-6


def test_butt_seam_triple_align_and_corner_sliver_align(kernel):
    """Butt-seam triple alignment and corner-sliver alignment close sub-50 um planar offsets."""
    bk = kernel.backend
    if not hasattr(bk, "replace_face_planes"):
        pytest.skip("backend has no replace_face_planes")
    # 1. Two coplanar plates A & B meeting at butt seam x = 0.500015, while plate C's broad face
    # intersects their shared z = 0.03 face cleanly at x = 0.500000 (15 um offset).
    b_map = {
        "left": _box_brep(kernel, (0.0, 0.0, 0.0), (0.500015, 0.3, 0.03)),
        "right": _box_brep(kernel, (0.500015, 0.0, 0.0), (1.0, 0.3, 0.03)),
        "riser": _box_brep(kernel, (0.5, 0.0, 0.03), (0.53, 0.3, 0.40)),
    }
    recs: list[dict] = []
    align_end_faces_to_neighbors(kernel, b_map, recs)
    assert any(r["kind"] == "butt_seam_triple_align" for r in recs)
    xl_max = float(bk.bbox(bk.deserialize_brep(b_map["left"]))[3])
    xr_min = float(bk.bbox(bk.deserialize_brep(b_map["right"]))[0])
    assert xl_max == pytest.approx(0.5, abs=1e-6)
    assert xr_min == pytest.approx(0.5, abs=1e-6)

    # 2. Two plates mating on y = 0.0 where a rib end face (normal -X at x = 0.200025) grazes a
    # non-parallel 30-deg bevelled end of cross-plate (meeting y = 0.0 at x = 0.200000).
    cross_plate = PlateSpec(
        name="cross",
        origin=(0.0, 0.0, 0.0),
        xdir=X,
        normal=Z,
        thickness=0.40,
        corners=((0.0, -0.04), (0.22, -0.04), (0.20, 0.0), (0.0, 0.0)),
    )
    b_map2 = {
        "rib": _box_brep(kernel, (0.200025, 0.0, 0.0), (0.60, 0.03, 0.40)),
        "cross": build_bodies(kernel, [cross_plate], []).breps["cross"],
    }
    recs2: list[dict] = []
    align_end_faces_to_neighbors(kernel, b_map2, recs2)
    assert any(r["kind"] == "corner_sliver_align" for r in recs2)
    rib_xmin = float(bk.bbox(bk.deserialize_brep(b_map2["rib"]))[0])
    assert rib_xmin == pytest.approx(0.20, abs=1e-6)


def test_trim_tangent_micro_facets_removes_sliver_facet(kernel):
    """A 0.3 mm planar transition facet tilted 0.5 deg between a broad flat face and a cylinder is clipped cleanly."""
    from ada.fem.hexpipe.input.solid_align import trim_tangent_micro_facets

    bk = kernel.backend
    # Extruded 2D profile: broad flat face from x=0 to x=0.40 at y=0, then a segment tilted 0.3 deg
    # to a 90-deg corner filleted with r=0.05 so the fillet eats 0.0500 m and leaves an exact ~0.3 mm
    # planar transition micro-facet tilted 0.3 deg directly between the broad plane and the cylinder.
    ang = math.radians(1.0)
    L_seg = 0.0511
    cx = 0.40 + L_seg * math.cos(ang)
    cy = L_seg * math.sin(ang)
    plate = PlateSpec(
        name="bracket",
        origin=(0.0, 0.0, 0.0),
        xdir=X,
        normal=Y,
        thickness=0.10,
        corners=(
            (0.0, 0.0),
            (0.40, 0.0),
            (cx, cy, 0.05),
            (cx, -0.30),
            (0.0, -0.30),
        ),
    )
    brep0 = build_bodies(kernel, [plate], []).breps["bracket"]
    sh0 = bk.deserialize_brep(brep0)
    nf0 = len(bk.faces(sh0))
    v0 = float(bk.volume(sh0))
    solid_breps = {"bracket": brep0}
    recs: list[dict] = []
    trim_tangent_micro_facets(kernel, solid_breps, recs)
    assert any(r["kind"] == "tangent_micro_facet_trim" for r in recs)
    sh1 = bk.deserialize_brep(solid_breps["bracket"])
    assert bk.is_valid(sh1) and bk.shell_closed(sh1)
    assert len(bk.faces(sh1)) < nf0
    assert float(bk.volume(sh1)) == pytest.approx(v0, rel=1e-4)
