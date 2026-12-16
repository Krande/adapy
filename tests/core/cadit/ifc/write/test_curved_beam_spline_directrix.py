"""A curved beam whose axis is a B-spline -- an arc stored as a degree-2 rational B-spline -- is written to IFC as a
sweep along the exact curve, weights and all, and reads back with the volume and position it was built with."""

import math

import numpy as np
import pytest

import ada
from ada import BeamCurved
from ada.geom import curves as gc

ifcopenshell = pytest.importorskip("ifcopenshell")

RADIUS = 2.0
# BG200x100x10x10: 200 tall, 100 wide, 10 thick walls
SECTION = "BG200x100x10x10"
AREA = 0.2 * 0.1 - 0.18 * 0.08


def _quarter_circle() -> gc.RationalBSplineCurveWithKnots:
    """A quarter circle of RADIUS about the origin in the XY plane, from (R, 0, 0) to (0, R, 0)."""
    return gc.RationalBSplineCurveWithKnots(
        degree=2,
        control_points_list=[(RADIUS, 0.0, 0.0), (RADIUS, RADIUS, 0.0), (0.0, RADIUS, 0.0)],
        curve_form=gc.BSplineCurveFormEnum.CIRCULAR_ARC,
        closed_curve=False,
        self_intersect=False,
        knots=[0.0, 1.0],
        knot_multiplicities=[3, 3],
        knot_spec=gc.KnotType.UNSPECIFIED,
        weights_data=[1.0, math.sqrt(0.5), 1.0],
    )


def _model() -> ada.Assembly:
    bm = BeamCurved("bm", (RADIUS, 0, 0), (0, RADIUS, 0), _quarter_circle(), SECTION, up=(0, 0, 1))
    return ada.Assembly("t") / (ada.Part("p") / bm)


def _read_back(ifc_path):
    """The beam read back by adapy, and its body tessellated in world coordinates. (ifcopenshell's own geometry
    kernel builds no IfcFixedReferenceSweptAreaSolid on a B-spline directrix.)"""
    import trimesh

    back = ada.from_ifc(ifc_path)
    (beam,) = list(back.get_all_physical_objects())
    glb = ifc_path.with_suffix(".glb")
    back.to_gltf(glb)
    mesh = trimesh.util.concatenate(list(trimesh.load(glb).dump()))
    return beam, np.asarray(mesh.vertices), np.asarray(mesh.faces)


def _volume(verts, faces) -> float:
    a, b, c = verts[faces[:, 0]], verts[faces[:, 1]], verts[faces[:, 2]]
    return abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum()) / 6.0)


@pytest.mark.parametrize("writer", [None, "ifcopenshell"])
def test_a_beam_along_a_rational_b_spline_is_written_and_read_back(tmp_path, writer):
    dest = tmp_path / "curved.ifc"
    _model().to_ifc(dest, writer=writer)

    f = ifcopenshell.open(str(dest))
    (rbs,) = f.by_type("IfcRationalBSplineCurveWithKnots")
    assert list(rbs.WeightsData) == pytest.approx([1.0, math.sqrt(0.5), 1.0])
    (sweep,) = f.by_type("IfcFixedReferenceSweptAreaSolid")
    assert sweep.Directrix == rbs

    beam, verts, faces = _read_back(dest)
    assert beam.name == "bm"
    directrix = beam.solid_geom().geometry.directrix
    assert isinstance(directrix, gc.RationalBSplineCurveWithKnots)
    # same volume: the section swept along a quarter circle (its centroid on the directrix)
    assert _volume(verts, faces) == pytest.approx(AREA * math.pi / 2 * RADIUS, rel=0.01)
    # same position: every vertex within the section's half-width of the circle about the origin, and its
    # half-height of z = 0 (a B-spline written without its weights is a parabola, which leaves that band)
    r = np.hypot(verts[:, 0], verts[:, 1])
    assert r.min() == pytest.approx(RADIUS - 0.05, abs=1e-4)
    assert r.max() == pytest.approx(RADIUS + 0.05, abs=1e-4)
    assert np.abs(verts[:, 2]).max() == pytest.approx(0.1, abs=1e-6)
    assert verts[:, 0].min() > -0.01 and verts[:, 1].min() > -0.01


def test_a_b_spline_sweep_keeps_the_native_writer_off_by_default():
    from ada.cadit.ifc.plan.model import native_writer_gaps

    assert "a sweep along a B-spline" in native_writer_gaps(_model())


def test_ifc2x3_gets_a_polyline_through_the_curve_and_says_so(monkeypatch):
    from ada.cadit.ifc.write.geom import solids
    from ada.cadit.ifc.write.geom.solids import SPLINE_DIRECTRIX_SAMPLES, _directrix

    warned = []
    monkeypatch.setattr(solids.logger, "warning", lambda msg, *a: warned.append(msg % a if a else msg))
    f = ifcopenshell.file(schema="IFC2X3")
    ent = _directrix(_quarter_circle(), f)
    assert ent.is_a("IfcPolyline")
    pts = np.array([p.Coordinates for p in ent.Points], dtype=float)
    assert len(pts) == SPLINE_DIRECTRIX_SAMPLES
    np.testing.assert_allclose(np.hypot(pts[:, 0], pts[:, 1]), RADIUS, atol=1e-9)
    assert any("IFC2X3 has no RationalBSplineCurveWithKnots" in w for w in warned)


def test_write_curve_keeps_the_weights_of_a_rational_b_spline():
    from ada.cadit.ifc.write.geom.curves import write_curve

    f = ifcopenshell.file(schema="IFC4")
    assert write_curve(_quarter_circle(), f).is_a("IfcRationalBSplineCurveWithKnots")
