"""Imprinting beam axes onto plate faces, from the SAT writer down.

What happens when a backend refuses or fails, and what an imprint leaves in the written Genie XML
and .gnx: every beam lying on a plate names the SAT edge it lies on. How each kernel splits a face
is tests/core/cad/test_curved_imprint.py.
"""

from __future__ import annotations

import pytest
from tests.core.cadit.sat.curved_faces import (
    SAG,
    axis_across,
    cylinder_face,
    plane_face,
    spline_face,
)

from ada.cadit.sat.write import imprint_faces
from ada.geom import Geometry

PLANE_AT = (0.0, 0.0, 0.0)
SPLINE_AT = (3.0, 0.0, 0.0)
CYLINDER_AT = (6.0, 0.0, 0.0)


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
    # a plane-, a spline- and a cylinder-surfaced curved plate, each with a beam across its middle
    p.add_plate(ada.PlateCurved("pc_plane", Geometry(1, plane_face(PLANE_AT), grey), t=0.01))
    p.add_plate(ada.PlateCurved("pc_spline", Geometry(2, spline_face(SPLINE_AT), grey), t=0.01))
    for name, (ox, oy, oz), z in (("st_plane", PLANE_AT, 0.0), ("st_spline", SPLINE_AT, SAG / 2)):
        p.add_beam(ada.Beam(name, (ox + 0.5, oy, oz + z), (ox + 0.5, oy + 1.0, oz + z), "HP200x10"))
    p.add_plate(ada.PlateCurved("pc_cylinder", Geometry(3, cylinder_face(CYLINDER_AT), grey), t=0.01))
    ox, oy, oz = CYLINDER_AT
    p.add_beam(ada.Beam("st_cylinder", (ox, oy, oz), (ox, oy, oz + 1.0), "HP200x10"))
    # a free beam lying on no plate
    p.add_beam(ada.Beam("free", (0, 0, 3), (1, 0, 3), "IPE200"))
    p.add_mass(ada.MassPoint("m1", (1.0, 5.0, 0.0), 100.0))

    def dofs(fixed):
        return [Dof(d, "fixed" if d in fixed else "free") for d in ("dx", "dy", "dz", "rx", "ry", "rz")]

    c = p.concept_fem.constraints
    c.add_point_constraint(ConstraintConceptPoint("sp", (0, 4, 0), dofs({"dx", "dy", "dz"})))
    c.add_curve_constraint(ConstraintConceptCurve("sc", (2, 4, 0), (2, 6, 0), dofs({"dz"})))
    return ada.Assembly("A") / p


ON_PLATES = {"fr_0", "fr_1", "fr_2", "fr_3", "st_plane", "st_spline", "st_cylinder"}


def _edge_refs(xml_root) -> dict[str, list[str]]:
    return {
        sb.get("name"): [e.get("edge_ref") for e in sb.iter("edge")]
        for sb in xml_root.iter("straight_beam")
        if sb.get("name")
    }


def _sat_edge_names(sat_text: str) -> set[str]:
    import re

    return set(re.findall(r"EDGE\d{8}", sat_text))


def _without_pythonocc(monkeypatch):
    """Only the adacpp backend, as where pythonocc is not installed."""
    import ada.cad as cad

    real = cad.select_backend
    be = real(prefer="adacpp")

    def adacpp_only(prefer=None):
        if prefer == "occ":
            raise ImportError("no pythonocc")
        return be

    monkeypatch.setattr(cad, "active_backend", lambda: be)
    monkeypatch.setattr(cad, "select_backend", adacpp_only)
    return be


@pytest.mark.adacpp
def test_every_beam_on_a_curved_plate_names_an_edge_without_pythonocc(tmp_path, monkeypatch):
    be = _without_pythonocc(monkeypatch)
    if not hasattr(be._cad, "decompose_face"):  # the cross-kernel env's ada-cpp is held at an older one
        with pytest.raises(NotImplementedError, match="0.62.0"):
            be.imprint_advanced_faces([plane_face()], [axis_across(PLANE_AT, 0.0)])
        return
    _check_edge_refs(tmp_path)


def test_every_beam_on_a_curved_plate_names_an_edge_in_the_xml(tmp_path):
    _check_edge_refs(tmp_path)


def _check_edge_refs(tmp_path):
    import xml.etree.ElementTree as ET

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
    assert {pl.name for pl in part.plates} >= {"pl_flat", "pc_plane", "pc_spline", "pc_cylinder"}
    assert set(part.concept_fem.constraints.point_constraints) == {"sp"}
    assert set(part.concept_fem.constraints.curve_constraints) == {"sc"}

    refs = _edge_refs(ET.parse(genie_xml_from_gnx(gnx)).getroot())
    missing = sorted(n for n in ON_PLATES if not refs.get(n))
    assert not missing, f"beams lying on a plate without a <sat_reference> edge: {missing}"
    # every name points at an edge the SAT body names
    with zipfile.ZipFile(gnx) as z:
        sat = z.read("acisGeometry.sat").decode("latin-1")
    assert {r for n in ON_PLATES for r in refs[n]} <= _sat_edge_names(sat)


def test_every_loop_of_a_split_plate_runs_end_to_start():
    """Each coedge's end vertex is the next one's start: the ring ACIS walks."""
    from ada.cadit.sat.write import sat_entities as se
    from ada.cadit.sat.write.writer import part_to_sat_writer

    def ends(coedge):
        e = coedge.edge
        return (e.vertex_start, e.vertex_end) if coedge.orientation == "forward" else (e.vertex_end, e.vertex_start)

    loops = part_to_sat_writer(_model()).get_entities_by_type(se.Loop)
    assert len(loops) == 7  # the flat plate, and two pieces of each curved one
    for loop in loops:
        coedge = loop.coedge
        for _ in range(4):
            assert ends(coedge)[1] is ends(coedge.next_coedge)[0]
            coedge = coedge.next_coedge
        assert coedge is loop.coedge
