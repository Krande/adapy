"""Imprinting beam axes onto plate faces through the CAD backends.

A plane-surfaced and a B-spline-surfaced face, each crossed by one straight
axis lying on it, must come back split in two, with the axis reported as the
one face-bounding edge it became. A backend may refuse (``NotImplementedError``)
and leave the export to fall back to another; it may not fail on a valid face
with anything else -- an argument error from a binding used to be logged as a
warning and every plate went out un-imprinted.
"""

from __future__ import annotations

import numpy as np
import pytest

from ada.cad import CadBackendName, backend_available
from ada.cadit.sat.write import imprint_faces
from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

CORNERS = [(0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (1.0, 1.0, 0.0), (0.0, 1.0, 0.0)]
UV = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
SAG = 0.2  # middle control row of the spline face, so the face is curved across x


def _pcurve(uv0, uv1):
    return geo_cu.Pcurve2dBSpline(
        degree=1, control_points_2d=[list(uv0), list(uv1)], knots=[0.0, 1.0], knot_multiplicities=[2, 2]
    )


def _line_edge(p1, p2, pcurve=None):
    d = np.asarray(p2, dtype=float) - np.asarray(p1, dtype=float)
    length = float(np.linalg.norm(d))
    line = geo_cu.Line(Point(*p1), tuple(d / length))
    ec = geo_cu.EdgeCurve(start=Point(*p1), end=Point(*p2), edge_geometry=line, same_sense=True)
    return geo_cu.OrientedEdge(
        start=Point(*p1), end=Point(*p2), edge_element=ec, orientation=True, pcurve=pcurve, t_start=0.0, t_end=length
    )


def _face(offset, surface, with_pcurves):
    pts = [tuple(c + o for c, o in zip(p, offset)) for p in CORNERS]
    edges = [
        _line_edge(pts[i], pts[(i + 1) % 4], _pcurve(UV[i], UV[(i + 1) % 4]) if with_pcurves else None)
        for i in range(4)
    ]
    return geo_su.AdvancedFace(
        bounds=[geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges), orientation=True)],
        face_surface=surface,
        same_sense=True,
    )


def plane_face(offset=(0.0, 0.0, 0.0)):
    plane = geo_su.Plane(
        position=Axis2Placement3D(location=Point(*offset), axis=(0.0, 0.0, 1.0), ref_direction=(1.0, 0.0, 0.0))
    )
    return _face(offset, plane, with_pcurves=False)


def spline_face(offset=(0.0, 0.0, 0.0)):
    """Quadratic across x (z rises to SAG / 2 at x = 0.5), straight along y."""
    ox, oy, oz = offset
    pts = [[Point(ox + 0.5 * iu, oy + iv / 3.0, oz + (SAG if iu == 1 else 0.0)) for iv in range(4)] for iu in range(3)]
    surface = geo_su.BSplineSurfaceWithKnots(
        u_degree=2,
        v_degree=3,
        control_points_list=pts,
        surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
        u_closed=False,
        v_closed=False,
        self_intersect=False,
        u_multiplicities=[3, 3],
        v_multiplicities=[4, 4],
        u_knots=[0.0, 1.0],
        v_knots=[0.0, 1.0],
        knot_spec=geo_cu.KnotType.UNSPECIFIED,
    )
    return _face(offset, surface, with_pcurves=True)


def axis_across(offset, z):
    """A straight axis along y at x = 0.5, overhanging the face at both ends."""
    ox, oy, oz = offset
    return [(ox + 0.5, oy - 0.25, oz + z), (ox + 0.5, oy + 1.25, oz + z)]


PLANE_AT = (0.0, 0.0, 0.0)
SPLINE_AT = (3.0, 0.0, 0.0)
CASES = {
    "plane": (plane_face(PLANE_AT), axis_across(PLANE_AT, 0.0), PLANE_AT, 0.0),
    "spline": (spline_face(SPLINE_AT), axis_across(SPLINE_AT, SAG / 2), SPLINE_AT, SAG / 2),
}


def _key(p):
    return tuple(round(float(c), 6) for c in p)


def _edge_set(pairs):
    return {frozenset((_key(a), _key(b))) for a, b in pairs}


def _imprint_or_xfail(be, faces, curves):
    try:
        return be.imprint_advanced_faces(faces, curves, 1e-6)
    except NotImplementedError as e:
        pytest.xfail(f"{be.name} refuses the curved-face imprint: {e}")


@pytest.mark.parametrize("kind", list(CASES))
def test_a_valid_face_is_split_along_the_axis_or_refused(backend, kind):
    """Anything but a result or NotImplementedError fails here (a TypeError from a binding included)."""
    face, axis, (ox, oy, oz), z = CASES[kind]
    sub_faces, beam_edges = _imprint_or_xfail(backend, [face], [axis])

    assert len(sub_faces) == 1 and sub_faces[0] is not None
    assert len(sub_faces[0]) == 2
    assert all(isinstance(sf, geo_su.AdvancedFace) for sf in sub_faces[0])
    assert _edge_set(beam_edges[0]) == _edge_set([((ox + 0.5, oy, oz + z), (ox + 0.5, oy + 1.0, oz + z))])


def test_both_kernels_split_the_same_way(both_backends):
    occ, adacpp = both_backends
    faces = [c[0] for c in CASES.values()]
    curves = [c[1] for c in CASES.values()]
    occ_subs, occ_edges = occ.imprint_advanced_faces(faces, curves, 1e-6)
    ada_subs, ada_edges = _imprint_or_xfail(adacpp, faces, curves)

    assert [None if s is None else len(s) for s in ada_subs] == [None if s is None else len(s) for s in occ_subs]
    assert [_edge_set(e) for e in ada_edges] == [_edge_set(e) for e in occ_edges]


@pytest.mark.adacpp
@pytest.mark.parametrize("kind", list(CASES))
def test_the_adacpp_binding_splits_shape_handles(kind):
    """The kernel half: faces built as ShapeHandles go in, two sub-faces and the axis edge come out."""
    if not backend_available(CadBackendName("adacpp")):
        pytest.skip("adacpp backend not installed")
    from ada.cad import select_backend

    be = select_backend(prefer="adacpp")
    fn = getattr(be._cad, "imprint_advanced_faces", None)
    if fn is None:
        pytest.skip("this ada-cpp build has no imprint_advanced_faces")
    face, axis, (ox, oy, oz), z = CASES[kind]
    handle = be.build(Geometry(1, face))
    raw = fn([handle], [[list(p) for p in axis]], 1e-6)

    assert raw.n_split == 1 and raw.n_errored == 0 and raw.n_invalid == 0
    assert len(raw.sub_faces[0]) == 2
    got = _edge_set([(e[:3], e[3:]) for e in raw.curve_edges[0]])
    assert got == _edge_set([((ox + 0.5, oy, oz + z), (ox + 0.5, oy + 1.0, oz + z))])


class _Raising:
    name = "fake"

    def __init__(self, exc):
        self.exc = exc

    def imprint_advanced_faces(self, *args):
        raise self.exc


def _only_backend(monkeypatch, be):
    import ada.cad as cad

    monkeypatch.setattr(cad, "active_backend", lambda: be)

    def no_occ(*args, **kwargs):
        raise ImportError("no pythonocc")

    monkeypatch.setattr(cad, "select_backend", no_occ)


def test_an_argument_error_from_the_backend_is_not_swallowed(monkeypatch):
    _only_backend(monkeypatch, _Raising(TypeError("incompatible function arguments")))
    with pytest.raises(TypeError, match="incompatible function arguments"):
        imprint_faces.imprint_advanced_faces([plane_face()], [axis_across(PLANE_AT, 0.0)])


def test_a_refusal_leaves_the_plates_whole_and_says_why(monkeypatch):
    _only_backend(monkeypatch, _Raising(NotImplementedError("cannot decompose")))
    warnings: list[str] = []
    monkeypatch.setattr(imprint_faces.logger, "warning", warnings.append)
    assert imprint_faces.imprint_advanced_faces([plane_face()], [axis_across(PLANE_AT, 0.0)]) is None
    assert any("fake: cannot decompose" in w for w in warnings)


def test_a_kernel_failure_on_a_face_leaves_the_plates_whole(monkeypatch):
    _only_backend(monkeypatch, _Raising(RuntimeError("fuse failed")))
    assert imprint_faces.imprint_advanced_faces([plane_face()], [axis_across(PLANE_AT, 0.0)]) is None


# -- through the Genie XML / .gnx writers -------------------------------------------------------


def _imprint_available() -> bool:
    """Whether an installed backend can split and hand back the faces, asked the way the SAT writer asks."""
    face, axis, *_ = CASES["spline"]
    return imprint_faces.imprint_advanced_faces([face], [axis]) is not None


def _model():
    import ada
    from ada import ConstraintConceptCurve
    from ada import ConstraintConceptDofType as Dof
    from ada import ConstraintConceptPoint
    from ada.visit.colors import Color

    grey = Color(0.5, 0.5, 0.5)
    p = ada.Part("P")
    # a flat plate framed by four beams on its edges
    p.add_plate(ada.Plate("pl_flat", [(0, 0), (2, 0), (2, 2), (0, 2)], 0.01, origin=(0, 4, 0)))
    frame = [((0, 4, 0), (2, 4, 0)), ((2, 4, 0), (2, 6, 0)), ((2, 6, 0), (0, 6, 0)), ((0, 6, 0), (0, 4, 0))]
    for i, (a, b) in enumerate(frame):
        p.add_beam(ada.Beam(f"fr_{i}", a, b, "IPE200"))
    # a plane-surfaced and a spline-surfaced curved plate, each with a beam across its middle
    p.add_plate(ada.PlateCurved("pc_plane", Geometry(1, plane_face(PLANE_AT), grey), t=0.01))
    p.add_plate(ada.PlateCurved("pc_spline", Geometry(2, spline_face(SPLINE_AT), grey), t=0.01))
    for name, (ox, oy, oz), z in (("st_plane", PLANE_AT, 0.0), ("st_spline", SPLINE_AT, SAG / 2)):
        p.add_beam(ada.Beam(name, (ox + 0.5, oy, oz + z), (ox + 0.5, oy + 1.0, oz + z), "HP200x10"))
    # a free beam lying on no plate
    p.add_beam(ada.Beam("free", (0, 0, 3), (1, 0, 3), "IPE200"))
    p.add_mass(ada.MassPoint("m1", (1.0, 5.0, 0.0), 100.0))

    def dofs(fixed):
        return [Dof(d, "fixed" if d in fixed else "free") for d in ("dx", "dy", "dz", "rx", "ry", "rz")]

    c = p.concept_fem.constraints
    c.add_point_constraint(ConstraintConceptPoint("sp", (0, 4, 0), dofs({"dx", "dy", "dz"})))
    c.add_curve_constraint(ConstraintConceptCurve("sc", (2, 4, 0), (2, 6, 0), dofs({"dz"})))
    return ada.Assembly("A") / p


ON_PLATES = {"fr_0", "fr_1", "fr_2", "fr_3", "st_plane", "st_spline"}


def _edge_refs(xml_root) -> dict[str, list[str]]:
    return {
        sb.get("name"): [e.get("edge_ref") for e in sb.iter("edge")]
        for sb in xml_root.iter("straight_beam")
        if sb.get("name")
    }


def _sat_edge_names(sat_text: str) -> set[str]:
    import re

    return set(re.findall(r"EDGE\d{8}", sat_text))


def test_every_beam_on_a_curved_plate_names_an_edge_in_the_xml(tmp_path):
    import xml.etree.ElementTree as ET

    if not _imprint_available():
        pytest.xfail("no installed CAD backend can hand back imprinted curved faces")
    out = _model().to_genie_xml(tmp_path / "m.xml")
    root = ET.parse(out).getroot()
    refs = _edge_refs(root)

    assert set(refs) >= ON_PLATES | {"free"}
    missing = sorted(n for n in ON_PLATES if not refs[n])
    assert not missing, f"beams lying on a plate without a <sat_reference> edge: {missing}"
    assert refs["free"] == []


def test_a_small_model_round_trips_through_gnx_with_its_plate_beams_referenced(tmp_path):
    import xml.etree.ElementTree as ET
    import zipfile

    import ada
    from ada.cadit.gxml.write.write_gnx import genie_xml_from_gnx

    gnx = tmp_path / "m.gnx"
    _model().to_gnx(gnx)

    back = ada.from_gnx(gnx)
    (part,) = back.get_all_subparts()
    assert {bm.name for bm in part.beams} == ON_PLATES | {"free"}
    assert {pl.name for pl in part.plates} >= {"pl_flat", "pc_plane", "pc_spline"}
    assert set(part.concept_fem.constraints.point_constraints) == {"sp"}
    assert set(part.concept_fem.constraints.curve_constraints) == {"sc"}

    if not _imprint_available():
        pytest.xfail("no installed CAD backend can hand back imprinted curved faces")
    refs = _edge_refs(ET.parse(genie_xml_from_gnx(gnx)).getroot())
    missing = sorted(n for n in ON_PLATES if not refs.get(n))
    assert not missing, f"beams lying on a plate without a <sat_reference> edge: {missing}"
    # every name points at an edge the SAT body names
    with zipfile.ZipFile(gnx) as z:
        sat = z.read("acisGeometry.sat").decode("latin-1")
    assert {r for n in ON_PLATES for r in refs[n]} <= _sat_edge_names(sat)
