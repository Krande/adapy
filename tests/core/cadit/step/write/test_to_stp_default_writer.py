"""Default Part.to_stp() routing: streaming AP242 first with B-rep ("occ") fallback,
linear-to-sRGB colour parity, inner profile holes, geom_repr gating, FEM-only parts,
atomic file permissions/symlink handling, and self-intersecting closed-shell detection."""

from __future__ import annotations

import json
import math
import os
import re
import stat
import struct

import pytest

import ada
import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.base.types import GeomRepr
from ada.cadit.step.write.ap242_stream import Ap242StreamWriter
from ada.cadit.step.write.stream_step_to_step import stream_step_to_step
from ada.config import logger
from ada.geom import Geometry
from ada.geom.placement import Axis2Placement3D, Direction
from ada.geom.points import Point

pytestmark = pytest.mark.adacpp


@pytest.fixture
def warnings_visible(monkeypatch, caplog):
    monkeypatch.setattr(logger, "propagate", True)
    with caplog.at_level("WARNING", logger=logger.name):
        yield caplog


def _read_solids(be, path):
    items = be.read_step_shapes(path.read_bytes(), "M")
    shapes = [r.shape for r in items]
    compounds = [sh for sh in shapes if len(be.solids(sh)) > 1]
    sols = [s for sh in (compounds[:1] or shapes) for s in be.solids(sh)]
    return items, sols


def _plate_with_hole(name: str, inner, color=(0.8, 0.2, 0.1)) -> ada.Shape:
    outer = cu.IndexedPolyCurve(
        [
            cu.Edge((0.0, 0.0), (2.0, 0.0)),
            cu.Edge((2.0, 0.0), (2.0, 2.0)),
            cu.Edge((2.0, 2.0), (0.0, 2.0)),
            cu.Edge((0.0, 2.0), (0.0, 0.0)),
        ]
    )
    prof = su.ArbitraryProfileDef(su.ProfileType.AREA, outer, [inner])
    solid = so.ExtrudedAreaSolid(prof, Axis2Placement3D(), 1.0, Direction(0.0, 0.0, 1.0))
    return ada.Shape(name, geom=Geometry(name, solid), color=color)


# ---------------------------------------------------------------------------
# Default writer selection and fallback contract
# ---------------------------------------------------------------------------


def test_default_to_stp_uses_stream_ap242_and_keeps_explicit_writers_unchanged(tmp_path, pinned_backend):
    sub = ada.Part("sub") / [
        ada.Beam("bm", (0, 0, 0), (3, 0, 0), "IPE300"),
        ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02),
    ]
    model = ada.Assembly("root") / sub

    out_auto = tmp_path / "auto.stp"
    stats_auto = model.to_stp(out_auto)
    assert stats_auto == {"emitted": 2, "skipped": 0, "writer": "stream"}
    txt = out_auto.read_text()
    assert "AP242_MANAGED_MODEL_BASED_3D_ENGINEERING" in txt
    assert "PRODUCT('sub'" in txt

    _, sols = _read_solids(pinned_backend, out_auto)
    assert len(sols) == 2 and all(pinned_backend.is_valid(s) for s in sols)

    # Explicit schema="AP214" is honoured by the default streaming route.
    out_214 = tmp_path / "ap214.stp"
    stats_214 = model.to_stp(out_214, schema="AP214")
    assert stats_214 == {"emitted": 2, "skipped": 0, "writer": "stream"}
    assert "AUTOMOTIVE_DESIGN" in out_214.read_text()

    # Explicit schema="AP203" falls through directly to the B-rep writer.
    out_203 = tmp_path / "ap203.stp"
    stats_203 = model.to_stp(out_203, schema="AP203")
    assert stats_203 == {"emitted": 2, "skipped": 0, "writer": "occ"}

    # Explicit writer="stream" and writer="occ" keep their original dict contract.
    assert model.to_stp(tmp_path / "exp_stream.stp", writer="stream") == {"emitted": 2, "skipped": 0}
    assert model.to_stp(tmp_path / "exp_occ.stp", writer="occ") == {"emitted": 2, "skipped": 0}


def test_default_to_stp_falls_back_when_stream_skips(tmp_path, pinned_backend, warnings_visible):
    # A tube cut by a cylinder is skipped by the streaming writer and written by the B-rep writer.
    tub = ada.Beam("tub_cut", (0, 0, 0), (3, 0, 0), "TUB300x20")
    tub.add_boolean(ada.PrimCyl("c", (1.5, -1, 0), (1.5, 1, 0), 0.08))
    model = ada.Assembly("a") / (ada.Part("p") / tub)

    out_dir = tmp_path / "out"
    out = out_dir / "cut.stp"
    stats = model.to_stp(out)

    assert stats["writer"] == "occ"
    assert (stats["emitted"], stats["skipped"]) == (1, 0)
    assert "falling back to B-rep writer" in warnings_visible.text
    # No temporary/partial stream file left beside the destination.
    assert [p.name for p in out_dir.iterdir()] == ["cut.stp"]

    _, sols = _read_solids(pinned_backend, out)
    assert len(sols) == 1 and pinned_backend.is_valid(sols[0])
    occ_ref = tmp_path / "ref.stp"
    model.to_stp(occ_ref, writer="occ")
    _, ref_sols = _read_solids(pinned_backend, occ_ref)
    assert pinned_backend.volume(sols[0]) == pytest.approx(pinned_backend.volume(ref_sols[0]), rel=1e-6)


def test_default_to_stp_falls_back_when_stream_facets(tmp_path, pinned_backend, monkeypatch, warnings_visible):
    import ada.cadit.step.write.ap242_stream as stream_mod

    def fake_faceted(part, destination_file, **kwargs):
        with open(destination_file, "w") as fh:
            fh.write("PARTIAL")
        return {"emitted": 1, "skipped": 0, "faceted": 1, "faceted_names": ["bx"]}

    monkeypatch.setattr(stream_mod, "write_step_stream", fake_faceted)
    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 1, 1)))

    out_dir = tmp_path / "out"
    out = out_dir / "bx.stp"
    stats = model.to_stp(out)

    assert stats == {"emitted": 1, "skipped": 0, "writer": "occ"}
    assert "wrote 1 solid(s) as facets" in warnings_visible.text
    assert [p.name for p in out_dir.iterdir()] == ["bx.stp"]
    _, sols = _read_solids(pinned_backend, out)
    assert len(sols) == 1 and pinned_backend.volume(sols[0]) == pytest.approx(1.0, rel=1e-6)


def test_default_to_stp_falls_back_when_stream_raises_without_leaving_partial_file(
    tmp_path, pinned_backend, monkeypatch, warnings_visible
):
    import ada.cadit.step.write.ap242_stream as stream_mod

    def exploding(part, destination_file, **kwargs):
        with open(destination_file, "w") as fh:
            fh.write("PARTIAL_CORRUPT")
        raise RuntimeError("boom")

    monkeypatch.setattr(stream_mod, "write_step_stream", exploding)
    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 2, 3)))

    out_dir = tmp_path / "out"
    out = out_dir / "bx.stp"
    stats = model.to_stp(out)

    assert stats == {"emitted": 1, "skipped": 0, "writer": "occ"}
    assert "RuntimeError (boom)" in warnings_visible.text
    assert [p.name for p in out_dir.iterdir()] == ["bx.stp"]
    _, sols = _read_solids(pinned_backend, out)
    assert len(sols) == 1 and pinned_backend.volume(sols[0]) == pytest.approx(6.0, rel=1e-6)


# ---------------------------------------------------------------------------
# Permissions and symlink destinations
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions and symlinks")
def test_default_to_stp_respects_umask_and_preserves_existing_mode(tmp_path):
    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 1, 1)))

    # New file mode matches a plain file created under the current umask (never 0o600).
    probe = tmp_path / "probe.txt"
    probe.write_text("x")
    expected_mode = stat.S_IMODE(probe.stat().st_mode)

    fresh = tmp_path / "fresh.stp"
    assert model.to_stp(fresh)["writer"] == "stream"
    assert stat.S_IMODE(fresh.stat().st_mode) == expected_mode
    assert stat.S_IMODE(fresh.stat().st_mode) != 0o600

    # Overwriting an existing file preserves its mode (e.g. 0o664).
    existing = tmp_path / "existing.stp"
    existing.write_text("old")
    os.chmod(existing, 0o664)
    assert model.to_stp(existing)["writer"] == "stream"
    assert stat.S_IMODE(existing.stat().st_mode) == 0o664


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_default_to_stp_writes_through_existing_and_dangling_symlinks(tmp_path, pinned_backend):
    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 2, 3)))

    # Existing target behind symlink: link stays a symlink, target is updated and keeps its mode.
    target = tmp_path / "targets" / "real.stp"
    target.parent.mkdir()
    target.write_text("stale")
    os.chmod(target, 0o664)
    link = tmp_path / "link.stp"
    link.symlink_to(target)

    assert model.to_stp(link)["writer"] == "stream"
    assert link.is_symlink()
    assert link.resolve() == target.resolve()
    assert stat.S_IMODE(target.stat().st_mode) == 0o664
    _, sols = _read_solids(pinned_backend, target)
    assert len(sols) == 1 and pinned_backend.volume(sols[0]) == pytest.approx(6.0, rel=1e-6)

    # Dangling symlink (target and its parent directory do not exist yet): link stays intact, target created.
    dangling_target = tmp_path / "missing_dir" / "created.stp"
    dangling_link = tmp_path / "dangling.stp"
    dangling_link.symlink_to(dangling_target)

    assert model.to_stp(dangling_link)["writer"] == "stream"
    assert dangling_link.is_symlink()
    assert dangling_target.exists()
    _, sols2 = _read_solids(pinned_backend, dangling_target)
    assert len(sols2) == 1 and pinned_backend.volume(sols2[0]) == pytest.approx(6.0, rel=1e-6)


# ---------------------------------------------------------------------------
# Gap 1: linear RGB -> sRGB colours, and STEP -> STEP preservation
# ---------------------------------------------------------------------------


def test_stream_colour_matches_occ_and_preserves_step_to_step(tmp_path, pinned_backend):
    rgb = (0.8, 0.2, 0.1)
    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 1, 1), color=rgb))

    p_occ = tmp_path / "occ.stp"
    p_stream = tmp_path / "stream.stp"
    model.to_stp(p_occ, writer="occ")
    stats = model.to_stp(p_stream)
    assert stats["writer"] == "stream"

    col_re = re.compile(r"COLOUR_RGB\('[^']*',([^,]+),([^,]+),([^)]+)\)")
    occ_nums = tuple(float(x) for x in col_re.search(p_occ.read_text()).groups())
    stream_nums = tuple(float(x) for x in col_re.search(p_stream.read_text()).groups())
    assert stream_nums == pytest.approx(occ_nums, abs=1e-4)
    assert stream_nums == pytest.approx((0.906332, 0.484529, 0.349190), abs=1e-4)

    # Reading back through the CAD kernel recovers the original linear RGB.
    occ_items, _ = _read_solids(pinned_backend, p_occ)
    stream_items, _ = _read_solids(pinned_backend, p_stream)
    assert stream_items[0].color == pytest.approx(rgb, abs=1e-3)
    assert stream_items[0].color == pytest.approx(occ_items[0].color, abs=1e-3)

    # STEP -> GLB recovers the exact linear RGB matching the OCC writer's GLB.
    from ada.cadit.step.native_step_to_glb import native_step_to_glb

    def _glb_rgb(step_path, glb_path):
        native_step_to_glb(step_path, glb_path, deflection=1.0)
        raw = glb_path.read_bytes()
        jlen = struct.unpack_from("<I", raw, 12)[0]
        doc = json.loads(raw[20 : 20 + jlen])
        return tuple(doc["materials"][0]["pbrMetallicRoughness"]["baseColorFactor"][:3])

    glb_occ = _glb_rgb(p_occ, tmp_path / "occ.glb")
    glb_stream = _glb_rgb(p_stream, tmp_path / "stream.glb")
    assert glb_stream == pytest.approx(rgb, abs=1e-3)
    assert glb_stream == pytest.approx(glb_occ, abs=1e-3)

    # STEP -> STEP passes raw file numbers through _emit_color without re-converting.
    p_copy = tmp_path / "copy.stp"
    stream_step_to_step(p_stream, p_copy)
    copy_nums = tuple(float(x) for x in col_re.search(p_copy.read_text()).groups())
    assert copy_nums == pytest.approx(stream_nums, abs=1e-4)


# ---------------------------------------------------------------------------
# Gap 2: inner profile outlines (PolyLine, PolyLoop, B-spline, Ellipse)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "kind, inner, writers",
    [
        (
            "polyline_closed",
            cu.PolyLine(
                [Point(0.6, 0.6, 0), Point(1.4, 0.6, 0), Point(1.4, 1.4, 0), Point(0.6, 1.4, 0), Point(0.6, 0.6, 0)]
            ),
            ("auto", "stream", "occ"),
        ),
        (
            "polyline_unrepeated",
            cu.PolyLine([Point(0.6, 0.6, 0), Point(1.4, 0.6, 0), Point(1.4, 1.4, 0), Point(0.6, 1.4, 0)]),
            ("auto", "stream"),
        ),
        (
            "polyloop",
            cu.PolyLoop([Point(0.6, 0.6, 0), Point(1.4, 0.6, 0), Point(1.4, 1.4, 0), Point(0.6, 1.4, 0)]),
            ("auto", "stream", "occ"),
        ),
    ],
)
@pytest.mark.parametrize("rotated", [False, True])
def test_polyline_and_polyloop_holes_are_written_hollow(tmp_path, pinned_backend, kind, inner, writers, rotated):
    shape = _plate_with_hole(kind, inner)
    placement = ada.Placement(origin=(1, 2, 3), xdir=(0, 1, 0), zdir=(0, 0, 1)) if rotated else ada.Placement()
    model = ada.Assembly("a") / (ada.Part("p", placement=placement) / shape)

    for writer in writers:
        out = tmp_path / f"{kind}_{rotated}_{writer}.stp"
        stats = model.to_stp(out, writer=writer)
        assert stats["emitted"] == 1 and stats["skipped"] == 0
        if writer == "auto":
            assert stats["writer"] == "stream"
        _, sols = _read_solids(pinned_backend, out)
        assert len(sols) == 1 and pinned_backend.is_valid(sols[0])
        assert pinned_backend.volume(sols[0]) == pytest.approx(3.36, rel=1e-6)
        # Exact planar faces (2 caps + 4 outer + 4 inner = 10 faces), not faceted.
        assert len(pinned_backend.faces(sols[0])) == 10
        assert all(pinned_backend.face_surface_type(f) == "plane" for f in pinned_backend.faces(sols[0]))


def test_closed_bspline_hole_refused_by_stream_and_written_hollow_by_fallback(
    tmp_path, pinned_backend, warnings_visible
):
    pts = [
        Point(1.35, 1.0, 0),
        Point(1.25, 1.25, 0),
        Point(1.0, 1.35, 0),
        Point(0.75, 1.25, 0),
        Point(0.65, 1.0, 0),
        Point(0.75, 0.75, 0),
        Point(1.0, 0.65, 0),
        Point(1.25, 0.75, 0),
        Point(1.35, 1.0, 0),
    ]
    bs = cu.BSplineCurveWithKnots(
        degree=2,
        control_points_list=pts,
        curve_form=cu.BSplineCurveFormEnum.UNSPECIFIED,
        closed_curve=True,
        self_intersect=False,
        knot_multiplicities=[3, 1, 1, 1, 1, 1, 1, 3],
        knots=[0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0],
        knot_spec=cu.KnotType.UNSPECIFIED,
    )
    model = ada.Assembly("a") / (ada.Part("p") / _plate_with_hole("bs_hole", bs))

    # Explicit stream refuses the unsupported inner curve instead of silently filling the hole.
    st_stream = model.to_stp(tmp_path / "stream.stp", writer="stream")
    assert (st_stream["emitted"], st_stream["skipped"]) == (0, 1)

    # Default auto detects the skip and falls back to occ, which builds the hollow solid.
    out_auto = tmp_path / "auto.stp"
    st_auto = model.to_stp(out_auto)
    assert st_auto["writer"] == "occ"
    assert (st_auto["emitted"], st_auto["skipped"]) == (1, 0)
    assert "falling back to B-rep writer" in warnings_visible.text

    _, sols = _read_solids(pinned_backend, out_auto)
    assert len(sols) == 1 and pinned_backend.is_valid(sols[0])
    assert pinned_backend.volume(sols[0]) < 3.8  # genuinely hollow, not filled to 4.0


def test_ellipse_hole_is_never_silently_filled_by_either_writer(tmp_path, pinned_backend):
    ellipse = cu.Ellipse(Axis2Placement3D(Point(1.0, 1.0, 0.0)), 0.5, 0.3)
    model = ada.Assembly("a") / (ada.Part("p") / _plate_with_hole("el_hole", ellipse))
    hollow_vol = 4.0 - math.pi * 0.5 * 0.3

    st_stream = model.to_stp(tmp_path / "stream.stp", writer="stream")
    assert st_stream["emitted"] == 0 and st_stream["skipped"] == 1
    assert st_stream["skipped_names"] == ["el_hole"]
    _, sols_s = _read_solids(pinned_backend, tmp_path / "stream.stp")
    assert sols_s == []

    for writer in ("occ", "auto"):
        out = tmp_path / f"{writer}.stp"
        stats = model.to_stp(out, writer=writer)
        _, sols = _read_solids(pinned_backend, out)
        if stats["skipped"]:
            assert stats["emitted"] == 0 and stats["skipped_names"] == ["el_hole"]
            assert sols == []
        else:
            assert len(sols) == 1
            assert pinned_backend.volume(sols[0]) == pytest.approx(hollow_vol, rel=1e-4)


# ---------------------------------------------------------------------------
# Gap 3: geom_repr and geom_repr_override route straight to OCC
# ---------------------------------------------------------------------------


def test_non_solid_geom_repr_and_override_route_to_occ(tmp_path, pinned_backend):
    model = ada.Assembly("a") / (
        ada.Part("p")
        / [
            ada.Beam("bm", (0, 0, 0), (2, 0, 0), "IPE200"),
            ada.Plate("pl", [(0, 0), (1, 0), (1, 1), (0, 1)], 0.02),
        ]
    )

    out_shell = tmp_path / "shell.stp"
    st_shell = model.to_stp(out_shell, geom_repr=GeomRepr.SHELL)
    assert st_shell["writer"] == "occ"
    assert st_shell["emitted"] == 2 and st_shell["skipped"] == 0
    items, sols = _read_solids(pinned_backend, out_shell)
    assert sols == []  # written as shells, not solids
    assert sum(len(pinned_backend.faces(r.shape)) for r in items) > 0

    out_override = tmp_path / "override.stp"
    st_override = model.to_stp(out_override, geom_repr_override={"bm": GeomRepr.SHELL})
    assert st_override["writer"] == "occ"
    assert st_override["emitted"] == 2 and st_override["skipped"] == 0


# ---------------------------------------------------------------------------
# Gap 4: FEM-mesh-only Part does not silently fuse elements under default to_stp
# ---------------------------------------------------------------------------


def test_fem_only_part_does_not_fuse_elements_by_default(tmp_path, pinned_backend):
    part = ada.Part("pf")
    nodes = [
        part.fem.nodes.add(ada.Node(pt, i + 1)) for i, pt in enumerate([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
    ]
    elem = part.fem.add_elem(ada.fem.Elem(1, nodes, "QUAD"))
    elset = part.fem.add_set(ada.fem.FemSet("es1", [elem]))
    part.fem.add_section(
        ada.fem.FemSection("s1", "shell", elset, part.add_material(ada.Material("m1")), thickness=0.02)
    )
    model = ada.Assembly("a") / part

    # Default matches OCC: 0 solids emitted when there are no physical objects.
    out_auto = tmp_path / "auto.stp"
    st_auto = model.to_stp(out_auto)
    assert st_auto == {"emitted": 0, "skipped": 0, "writer": "stream"}
    _, sols_auto = _read_solids(pinned_backend, out_auto)
    assert sols_auto == []

    # Explicit writer="stream" keeps its fuse_fem=True default.
    out_stream = tmp_path / "stream.stp"
    st_stream = model.to_stp(out_stream, writer="stream")
    assert st_stream == {"emitted": 1, "skipped": 0}
    _, sols_stream = _read_solids(pinned_backend, out_stream)
    assert len(sols_stream) == 1

    # Explicit fuse_fem=True on default writer is also honoured.
    out_fused = tmp_path / "fused.stp"
    st_fused = model.to_stp(out_fused, fuse_fem=True)
    assert st_fused == {"emitted": 1, "skipped": 0, "writer": "stream"}


# ---------------------------------------------------------------------------
# Self-intersecting closed shell (bow-tie prism) STEP round-trip
# ---------------------------------------------------------------------------


def test_self_intersecting_closed_shell_is_written_as_shell_with_warning(tmp_path, pinned_backend, warnings_visible):
    # Bow-tie prism: crossed quad (0,0)->(1,1)->(1,0)->(0,1) extruded from z=0 to z=1.
    # Every edge belongs to two faces (topologically closed), yet the side faces self-intersect.
    pts_bot = [Point(0.0, 0.0, 0.0), Point(1.0, 1.0, 0.0), Point(1.0, 0.0, 0.0), Point(0.0, 1.0, 0.0)]
    pts_top = [Point(p.x, p.y, 1.0) for p in pts_bot]

    def _plane_face(pts, normal):
        p0, p1 = pts[0], pts[1]
        ref = Direction(p1.x - p0.x, p1.y - p0.y, p1.z - p0.z)
        pl = su.Plane(Axis2Placement3D(p0, Direction(*normal), ref))
        return su.FaceSurface([su.FaceBound(cu.PolyLoop(pts), True)], pl, True)

    faces = [_plane_face(list(reversed(pts_bot)), (0, 0, -1)), _plane_face(pts_top, (0, 0, 1))]
    for i in range(4):
        j = (i + 1) % 4
        a, b, c, d = pts_bot[i], pts_bot[j], pts_top[j], pts_top[i]
        faces.append(_plane_face([a, b, c, d], (b.y - a.y, -(b.x - a.x), 0)))

    src = tmp_path / "bowtie_in.stp"
    with open(src, "w") as fh:
        w = Ap242StreamWriter(fh)
        w.begin()
        w.add_brep(su.ClosedShell(faces), name="bowtie")
        w.end()

    out = tmp_path / "bowtie_out.stp"
    stats = ada.from_step(src).to_stp(out)

    assert stats["emitted"] == 1 and stats["skipped"] == 0
    assert stats["shells"] == 1 and stats["shell_names"] == ["bowtie"]
    assert "is written as a shell: its faces close, but bound no valid solid" in warnings_visible.text
    _, sols = _read_solids(pinned_backend, out)
    assert sols == []


# ---------------------------------------------------------------------------
# Item 1: writer="auto" + fuse_fem=True refuses fallback that would drop FEM
# ---------------------------------------------------------------------------


def test_fuse_fem_true_blocks_fallback_when_fem_elements_exist(tmp_path, pinned_backend):
    part = ada.Part("pf")
    nodes = [
        part.fem.nodes.add(ada.Node(pt, i + 1)) for i, pt in enumerate([(0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0)])
    ]
    elem = part.fem.add_elem(ada.fem.Elem(1, nodes, "QUAD"))
    elset = part.fem.add_set(ada.fem.FemSet("es1", [elem]))
    part.fem.add_section(
        ada.fem.FemSection("s1", "shell", elset, part.add_material(ada.Material("m1")), thickness=0.02)
    )
    tub = ada.Beam("tub_cut", (0, 5, 0), (3, 5, 0), "TUB300x20")
    tub.add_boolean(ada.PrimCyl("c", (1.5, 4, 0), (1.5, 6, 0), 0.08))
    part / tub
    model = ada.Assembly("a") / part

    out_dir = tmp_path / "out"
    out = out_dir / "fem_and_cut.stp"
    with pytest.raises(RuntimeError, match="fuse_fem=True"):
        model.to_stp(out, fuse_fem=True)
    assert not out.exists()
    assert not out_dir.exists() or list(out_dir.iterdir()) == []

    # Without FEM elements, fuse_fem=True still falls back to "occ" normally.
    tub2 = ada.Beam("tub_cut", (0, 5, 0), (3, 5, 0), "TUB300x20")
    tub2.add_boolean(ada.PrimCyl("c", (1.5, 4, 0), (1.5, 6, 0), 0.08))
    no_fem = ada.Assembly("b") / (ada.Part("p") / tub2)
    out2 = tmp_path / "no_fem.stp"
    stats = no_fem.to_stp(out2, fuse_fem=True)
    assert stats["writer"] == "occ" and stats["emitted"] == 1 and stats["skipped"] == 0
    _, sols = _read_solids(pinned_backend, out2)
    assert len(sols) == 1 and pinned_backend.is_valid(sols[0])


# ---------------------------------------------------------------------------
# Item 2: PlateCurved with has_own_body falls back to "occ" instead of zero-t
# ---------------------------------------------------------------------------


def _arched_bspline_face() -> su.FaceSurface:
    pts = [
        [Point(0.0, 0.0, 0.0), Point(1.0, 0.0, 0.25), Point(2.0, 0.0, 0.0)],
        [Point(0.0, 1.0, 0.0), Point(1.0, 1.0, 0.25), Point(2.0, 1.0, 0.0)],
    ]
    surf = su.BSplineSurfaceWithKnots(
        u_degree=1,
        v_degree=2,
        control_points_list=pts,
        surface_form=su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=[2, 2],
        v_multiplicities=[3, 3],
        u_knots=[0.0, 1.0],
        v_knots=[0.0, 1.0],
        knot_spec=cu.KnotType.UNSPECIFIED,
    )
    return su.FaceSurface(bounds=[], face_surface=surf, same_sense=True)


def _polyloop_planar_face() -> su.FaceSurface:
    loop = cu.PolyLoop([Point(0.0, 0.0, 0.0), Point(2.0, 0.0, 0.0), Point(2.0, 1.0, 0.0), Point(0.0, 1.0, 0.0)])
    plane = su.Plane(Axis2Placement3D(Point(0.0, 0.0, 0.0), Direction(0.0, 0.0, 1.0), Direction(1.0, 0.0, 0.0)))
    return su.FaceSurface(bounds=[su.FaceBound(loop, True)], face_surface=plane, same_sense=True)


def test_plate_curved_with_own_body_falls_back_to_occ(tmp_path, pinned_backend, monkeypatch):
    from ada.config import Config

    t = 0.02

    # 1) extrude_as_solid=True with geom_thicken_curved_shells=False
    cfg = Config()
    monkeypatch.setattr(cfg, "geom_thicken_curved_shells", False)
    pl_nothick = ada.PlateCurved(
        "arch_extruded", Geometry("arch_extruded", _arched_bspline_face()), t=t, extrude_as_solid=True
    )
    want_arch = pinned_backend.volume(pl_nothick.solid_occ())
    assert want_arch > 0.01

    model1 = ada.Assembly("a") / (ada.Part("p") / pl_nothick)
    st_s1 = model1.to_stp(tmp_path / "s1.stp", writer="stream")
    assert (st_s1["emitted"], st_s1["skipped"]) == (0, 1)
    out1 = tmp_path / "a1.stp"
    st1 = model1.to_stp(out1)
    assert st1 == {"emitted": 1, "skipped": 0, "writer": "occ"}
    _, sols1 = _read_solids(pinned_backend, out1)
    assert len(sols1) == 1 and pinned_backend.is_valid(sols1[0])
    assert pinned_backend.volume(sols1[0]) == pytest.approx(want_arch, rel=1e-5)

    # 2) extrude_as_solid=True with a non-thickenable PolyLoop face
    monkeypatch.setattr(cfg, "geom_thicken_curved_shells", True)
    pl_poly = ada.PlateCurved(
        "poly_extruded", Geometry("poly_extruded", _polyloop_planar_face()), t=t, extrude_as_solid=True
    )
    out2 = tmp_path / "a2.stp"
    st2 = (ada.Assembly("a") / (ada.Part("p") / pl_poly)).to_stp(out2)
    assert st2 == {"emitted": 1, "skipped": 0, "writer": "occ"}
    _, sols2 = _read_solids(pinned_backend, out2)
    assert len(sols2) == 1 and pinned_backend.is_valid(sols2[0])
    assert pinned_backend.volume(sols2[0]) == pytest.approx(2.0 * 1.0 * t, rel=1e-5)

    # 3) PlateCurved.from_occ_face(...)
    box = ada.PrimBox("b", (0, 0, 0), (1, 1, 0.5)).solid_occ()
    pl_occ = ada.PlateCurved.from_occ_face("given", box, t)
    out3 = tmp_path / "a3.stp"
    st3 = (ada.Assembly("a") / (ada.Part("p") / pl_occ)).to_stp(out3)
    assert st3 == {"emitted": 1, "skipped": 0, "writer": "occ"}
    _, sols3 = _read_solids(pinned_backend, out3)
    assert len(sols3) == 1 and pinned_backend.is_valid(sols3[0])
    assert pinned_backend.volume(sols3[0]) == pytest.approx(0.5, rel=1e-6)


# ---------------------------------------------------------------------------
# Item 3: progress_callback exceptions propagate without triggering fallback
# ---------------------------------------------------------------------------


def test_progress_callback_exception_propagates_without_fallback(tmp_path, monkeypatch):
    class Cancelled(Exception):
        pass

    calls = []

    def cancel_on_first(i, total):
        calls.append((i, total))
        raise Cancelled("user cancelled")

    monkeypatch.setattr(
        "ada.cad.doc.active_doc_backend",
        lambda: pytest.fail("B-rep fallback must not run when progress_callback raises"),
    )

    model = ada.Assembly("a") / (
        ada.Part("p") / [ada.PrimBox("b1", (0, 0, 0), (1, 1, 1)), ada.PrimBox("b2", (2, 0, 0), (3, 1, 1))]
    )
    out_dir = tmp_path / "out"
    out = out_dir / "cancelled.stp"
    with pytest.raises(Cancelled, match="user cancelled"):
        model.to_stp(out, progress_callback=cancel_on_first)

    assert len(calls) == 1
    assert not out.exists()
    assert list(out_dir.iterdir()) == []


# ---------------------------------------------------------------------------
# Item 4: read-only files (0444), hard links, /dev/null, and FIFOs
# ---------------------------------------------------------------------------


@pytest.mark.skipif(os.name == "nt", reason="POSIX permissions, hard links, /dev/null, and FIFOs")
def test_default_to_stp_respects_readonly_hardlink_devnull_and_fifo(tmp_path, pinned_backend):
    import threading

    model = ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 2, 3)))

    # 1) Read-only (0o444) file raises PermissionError without altering content or mode.
    ro = tmp_path / "readonly.stp"
    ro.write_text("KEEP_ME")
    os.chmod(ro, 0o444)
    try:
        with pytest.raises(PermissionError):
            model.to_stp(ro)
        assert ro.read_text() == "KEEP_ME"
        assert stat.S_IMODE(ro.stat().st_mode) == 0o444
    finally:
        os.chmod(ro, 0o644)

    # 2) Hard-linked file preserves inode, mode, and updates both directory entries.
    h1 = tmp_path / "hard1.stp"
    h2 = tmp_path / "hard2.stp"
    h1.write_text("old")
    os.chmod(h1, 0o664)
    os.link(h1, h2)
    ino_before = h1.stat().st_ino

    assert model.to_stp(h1)["writer"] == "stream"
    assert h1.stat().st_ino == ino_before
    assert h2.stat().st_ino == ino_before
    assert stat.S_IMODE(h1.stat().st_mode) == 0o664
    assert h2.read_bytes() == h1.read_bytes()
    _, sols = _read_solids(pinned_backend, h2)
    assert len(sols) == 1 and pinned_backend.volume(sols[0]) == pytest.approx(6.0, rel=1e-6)

    # 3) Writing to /dev/null succeeds and keeps /dev/null as a character device.
    assert model.to_stp("/dev/null")["writer"] == "stream"
    assert stat.S_ISCHR(os.stat("/dev/null").st_mode)

    # 4) Writing to a FIFO streams the STEP file to a reader and keeps the FIFO intact.
    fifo = tmp_path / "out.fifo"
    os.mkfifo(fifo)
    received: list[bytes] = []

    def _reader():
        with open(fifo, "rb") as fh:
            received.append(fh.read())

    t = threading.Thread(target=_reader, daemon=True)
    t.start()
    try:
        assert model.to_stp(fifo)["writer"] == "stream"
    finally:
        t.join(timeout=10)
    assert not t.is_alive()
    assert stat.S_ISFIFO(fifo.stat().st_mode)
    assert len(received) == 1 and b"MANIFOLD_SOLID_BREP" in received[0]
    tmp_read = tmp_path / "from_fifo.stp"
    tmp_read.write_bytes(received[0])
    _, sols_fifo = _read_solids(pinned_backend, tmp_read)
    assert len(sols_fifo) == 1 and pinned_backend.volume(sols_fifo[0]) == pytest.approx(6.0, rel=1e-6)


# ---------------------------------------------------------------------------
# Item 5: REST mesh_step provenance matches the writer that produced the file
# ---------------------------------------------------------------------------


def test_via_ada_to_step_records_actual_writer_provenance(tmp_path, monkeypatch, capsys):
    from ada.comms.rest.converters import engine_record, mesh_step

    ifc_path = tmp_path / "model.ifc"
    (ada.Assembly("a") / (ada.Part("p") / ada.PrimBox("bx", (0, 0, 0), (1, 1, 1)))).to_ifc(ifc_path)

    # Normal IFC -> STEP via _via_ada_to_step uses "occ" and records "occ STEP writer".
    out1 = mesh_step._via_ada_to_step(ifc_path, ".ifc", lambda *a: None)
    try:
        rec1 = engine_record.parse(capsys.readouterr().err.encode())
        assert rec1 is not None and rec1["engine"] == "occ STEP writer"
        assert "AUTOMOTIVE_DESIGN" in out1.read_text()
    finally:
        out1.unlink(missing_ok=True)

    # When "occ" leaves zero solids and write_step_leaving_nothing_out falls back to "stream",
    # provenance records "python STEP writer".
    real_to_stp = ada.Part.to_stp

    def _occ_skips_all(self, dest, *args, **kwargs):
        if kwargs.get("writer") == "occ":
            with open(dest, "w") as fh:
                fh.write("ISO-10303-21;\nEND-ISO-10303-21;\n")
            return {"emitted": 0, "skipped": 1, "skipped_names": ["bx"]}
        return real_to_stp(self, dest, *args, **kwargs)

    monkeypatch.setattr(ada.Part, "to_stp", _occ_skips_all)
    out2 = mesh_step._via_ada_to_step(ifc_path, ".ifc", lambda *a: None)
    try:
        rec2 = engine_record.parse(capsys.readouterr().err.encode())
        assert rec2 is not None and rec2["engine"] == "python STEP writer"
        assert "AP242_MANAGED_MODEL_BASED_3D_ENGINEERING" in out2.read_text()
    finally:
        out2.unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Item 6: consistent AP242 schema on fallback under writer="auto"
# ---------------------------------------------------------------------------


def test_auto_fallback_emits_ap242_while_explicit_occ_keeps_ap214(tmp_path):
    tub = ada.Beam("tub_cut", (0, 0, 0), (3, 0, 0), "TUB300x20")
    tub.add_boolean(ada.PrimCyl("c", (1.5, -1, 0), (1.5, 1, 0), 0.08))
    model = ada.Assembly("a") / (ada.Part("p") / tub)

    out_auto = tmp_path / "auto_fb.stp"
    st_auto = model.to_stp(out_auto)
    assert st_auto["writer"] == "occ"
    assert "AP242_MANAGED_MODEL_BASED_3D_ENGINEERING" in out_auto.read_text()

    out_occ = tmp_path / "occ_explicit.stp"
    model.to_stp(out_occ, writer="occ")
    assert "AUTOMOTIVE_DESIGN" in out_occ.read_text()

    # Explicit schema="AP214" is still honoured on fallback.
    out_auto_214 = tmp_path / "auto_fb_214.stp"
    st_214 = model.to_stp(out_auto_214, schema="AP214")
    assert st_214["writer"] == "occ"
    assert "AUTOMOTIVE_DESIGN" in out_auto_214.read_text()
