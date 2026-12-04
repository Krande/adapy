"""ada.geom_compare.surfaces: the exact solids and their viewer tessellation, compared face by face."""

from __future__ import annotations

import numpy as np
import pytest

pytest.importorskip("adacpp")

import ada  # noqa: E402
from ada.cad import active_backend  # noqa: E402
from ada.cad import brep_text as bt  # noqa: E402
from ada.geom_compare import surfaces as sc  # noqa: E402

pytestmark = pytest.mark.adacpp

NATIVE = sc.TessProfile("adacpp", "adacpp", None, 0.5)
LIBTESS2 = sc.TessProfile("adacpp:libtess2", "adacpp", "libtess2", 0.27)


def _run(obj, profile=NATIVE):
    with sc.use_profile(profile):
        return sc.compare_object(obj, profile)


def _errors(res):
    return [f for f in res.findings if f["severity"] == "error"]


def test_read_face_surface_reads_every_analytic_kind():
    be = active_backend()
    kinds = {}
    for obj in (ada.PrimCyl("c", (1, 0, 0), (1, 0, 2), 0.5), ada.PrimCone("k", (0, 0, 0), (0, 0, 1), 0.3)):
        for f in be.faces(obj.solid_occ()):
            fs = bt.read_face_surface(be.serialize(f))
            kinds.setdefault(bt.surface_kind(fs.surface), fs)
    cyl = kinds["cylinder"].surface
    assert cyl.radius == pytest.approx(0.5)
    np.testing.assert_allclose(cyl.location, (1, 0, 0), atol=1e-12)
    assert kinds["cone"].surface.radius == pytest.approx(0.3)
    assert "plane" in kinds and kinds["plane"].curved_edges


def test_surface_distance_and_normal_of_a_cylinder():
    cyl = bt.Cylinder(np.zeros(3), np.array([0, 0, 1.0]), np.array([1.0, 0, 0]), np.array([0, 1.0, 0]), 2.0)
    d, n = sc.surface_distance_normal(cyl, np.array([[3.0, 0, 5], [0, 1.0, 0]]))
    np.testing.assert_allclose(d, [1.0, -1.0])
    np.testing.assert_allclose(n, [[1, 0, 0], [0, 1, 0]], atol=1e-12)


@pytest.mark.parametrize(
    "make",
    [
        lambda: ada.PrimBox("box", (0.2, 0.2, 0.2), (1.2, 1.7, 2.2)),
        lambda: ada.PrimCyl("cyl", (1, 1, 0), (1.5, 2, 2), 0.25),
        lambda: ada.PrimSphere("sph", (1, 2, 3), 0.5),
        lambda: ada.Beam("bm", (1, 2, 3), (4, 0, 5), "IPE300"),
    ],
    ids=["box", "cyl", "sphere", "beam"],
)
def test_native_tessellation_agrees_with_the_solid(make):
    res = _run(make())
    assert res.status == "ok", _errors(res)
    assert res.watertight
    assert all(f.n_tris > 0 for f in res.faces)


def test_a_flipped_mesh_is_reported(monkeypatch):
    real = sc.viewer_mesh

    def flipped(obj):
        p, t, e = real(obj)
        return p, t[:, ::-1], e

    monkeypatch.setattr(sc, "viewer_mesh", flipped)
    res = _run(ada.PrimBox("box", (0, 0, 0), (1, 2, 3)))
    assert {f["check"] for f in _errors(res)} >= {"flipped_face"}
    assert sum(f["check"] == "flipped_face" for f in res.findings) == 6


def test_a_missing_face_is_reported(monkeypatch):
    real = sc.viewer_mesh

    def without_top(obj):
        p, t, e = real(obj)
        keep = ~np.all(np.isclose(p[t][:, :, 2], 3.0), axis=1)
        return p, t[keep], e

    monkeypatch.setattr(sc, "viewer_mesh", without_top)
    res = _run(ada.PrimBox("box", (0, 0, 0), (1, 2, 3)))
    assert [f["check"] for f in _errors(res) if f["face"] is not None] == ["missing_face"]
    assert not res.watertight


@pytest.mark.parametrize("sec", ["BG400x200x8x10", "OD300x10"])
def test_stream_tessellation_keeps_a_hollow_section_hollow(sec):
    """A void wound like the outline came out of libtess2 inside-out (walls facing the material,
    ten times the volume): the serializer now runs every void against its outline."""
    res = _run(ada.Beam("bm", (0, 0, 0), (3, 0, 0), sec), LIBTESS2)
    assert res.status == "ok", _errors(res)
    assert res.volume_rel == pytest.approx(0.0, abs=0.01)
    assert res.misoriented_edges == 0


def test_prim_sweep_solid_stays_centred_on_its_path():
    """The B-rep of a PrimSweep (what STEP gets) swept a profile centred on its path half a width
    off it; it now matches the viewer's stream mesh."""
    sq = [(-0.05, -0.05), (0.05, -0.05), (0.05, 0.05), (-0.05, 0.05)]
    ps = ada.PrimSweep("ps", [(0, 0, 0), (1.3, 0, 0, 0.3), (1.3, 0, 1.3)], sq)
    be = active_backend()
    shape = be.build(ps.solid_geom())
    np.testing.assert_allclose(be.bbox(shape), (0, -0.05, -0.05, 1.35, 0.05, 1.3), atol=1e-6)
    assert be.volume(shape) == pytest.approx(0.01 * (2 * 1.0 + np.pi * 0.3 / 2), rel=1e-3)  # the bend is lofted
    res = _run(ps, LIBTESS2)
    assert res.status == "ok", _errors(res)


def test_step_export_of_a_lone_object_reports_the_build_error(monkeypatch):
    from ada.cad.exceptions import UnableToCreateSolidOCCGeom
    from ada.config import Config
    from ada.occ.store import OCCStore

    bm = ada.Beam("bm", (0, 0, 0), (1, 0, 0), "IPE300")

    def boom():
        raise RuntimeError("no solid")

    monkeypatch.setattr(bm, "solid_occ", boom)
    monkeypatch.setattr(Config(), "general_occ_silent_fail", False, raising=False)
    with pytest.raises(UnableToCreateSolidOCCGeom, match="no solid"):
        next(iter(OCCStore.shape_iterator(bm)))


def test_quick_synthetic_set_passes_and_reports(tmp_path):
    res = sc.compare_objects(sc.synthetic_cases(include_slow=False), [NATIVE])
    assert res and all(r.status == "ok" for r in res), [(r.name, _errors(r)) for r in res if r.status != "ok"]
    paths = sc.write_report(res, tmp_path)
    assert "worst_vertex_dev" in open(paths["summary"], encoding="utf-8").readline()
    assert sc.format_summary(res).count("\n") >= len({r.kind for r in res}) + 1
