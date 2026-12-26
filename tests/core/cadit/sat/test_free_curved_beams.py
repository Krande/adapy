"""Curved beams on no plate edge are written to Genie XML on an edge of their own."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

import numpy as np
import pytest

import ada
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.writer import part_to_sat_writer
from ada.geom import curves as geo_cu
from ada.geom.trimmed_curve import TrimmedCurve

H = 2 * math.sqrt(0.5)


def _arc(name="arc", points=((2, 0, 0), (H, H, 0), (0, 2, 0)), **kwargs) -> ada.BeamRevolve:
    return ada.BeamRevolve(name, ada.CurveRevolve(points[0], points[2], point_on=points[1]), "IPE200", **kwargs)


def _spline(name="spline", backwards=False) -> ada.BeamCurved:
    poles = [ada.Point(0, 0, 5), ada.Point(1, 1, 5), ada.Point(2, 0, 5)]
    form, kind = geo_cu.BSplineCurveFormEnum.UNSPECIFIED, geo_cu.KnotType.UNSPECIFIED
    curve = geo_cu.BSplineCurveWithKnots(2, poles, form, False, False, [3, 3], [0.0, 1.0], kind)
    ends = (poles[2], poles[0]) if backwards else (poles[0], poles[2])
    return ada.BeamCurved(name, *ends, curve, "IPE200")


def _deck(name="deck") -> ada.Plate:
    return ada.Plate(name, [(5, 0), (8, 0), (8, 3), (5, 3)], 0.01)


def _body(*objects):
    part = ada.Part("p") / list(objects)
    return part_to_sat_writer(part)


def _edges(sw, beam) -> list[se.Edge]:
    by_name = {e.attrib_name.name: e for e in sw.get_entities_by_type(se.Edge) if e.attrib_name is not None}
    return [by_name[n] for n in sw.edge_map[beam.guid]]


def _corners(edges) -> list[tuple]:
    return [tuple(np.round([*e.start_pt, *e.end_pt], 5) + 0.0) for e in edges]


def _wires(sw) -> list[int]:
    """How many edges each wire has."""
    coedges = [c for c in sw.get_entities_by_type(se.CoEdge) if isinstance(c.loop, se.Wire)]
    return sorted(sum(c.loop is w for c in coedges) for w in sw.get_entities_by_type(se.Wire))


@pytest.mark.parametrize("beam", [_arc, _spline, lambda: _spline(backwards=True)], ids=["arc", "spline", "backwards"])
@pytest.mark.parametrize("beside", [[], [_deck]], ids=["alone", "beside a plate"])
def test_a_curved_beam_on_no_plate_comes_back_as_it_was(beam, beside, tmp_path):
    beam = beam()
    assembly = ada.Assembly("a") / (ada.Part("p") / [beam, *(make() for make in beside)])
    assembly.to_genie_xml(tmp_path / "a.xml", embed_sat=True)
    (el,) = [e for e in ET.parse(tmp_path / "a.xml").iter() if e.attrib.get("name") == beam.name]
    assert el.tag == "curved_beam" and len(el.findall(".//sat_reference/edge")) == 1

    kinds = (ada.BeamRevolve, ada.BeamCurved)
    (back,) = ada.from_genie_xml(tmp_path / "a.xml").get_all_physical_objects(by_type=kinds)
    np.testing.assert_allclose([back.n1.p, back.n2.p], [beam.n1.p, beam.n2.p], atol=1e-6)
    from ada.cadit.sat.write.free_arcs import beam_curve

    want, got = (beam_curve(b) for b in (beam, back))
    _, off = got.locate(want.points(np.linspace(0, 1, 9)))
    assert off.max() < 1e-5


def test_the_box_of_a_body_without_plates_is_that_of_its_arcs():
    arc = _arc(points=((12, 10, 3), (10 + H, 10 + H, 3), (10, 12, 3)))
    np.testing.assert_allclose(_body(arc).body.bbox, [10, 10, 3, 12, 12, 3], atol=1e-6)


def test_a_beam_in_a_moved_part_is_written_where_it_is():
    arc = _arc()
    part = ada.Part("p", placement=ada.Placement((10, 0, 0), xdir=(0, 1, 0), zdir=(0, 0, 1))) / [arc]
    (edge,) = _edges(part_to_sat_writer(part), arc)
    np.testing.assert_allclose([edge.start_pt, edge.end_pt], [(10, 2, 0), (8, 0, 0)], atol=1e-6)


def test_arcs_that_meet_share_a_vertex_and_a_wire():
    second = _arc("second", ((0, 2, 0), (-H, H, 0), (-2, 0, 0)))
    sw = _body(_arc(), second, _arc("away", ((2, 0, 9), (H, H, 9), (0, 2, 9))))
    assert _wires(sw) == [1, 2]
    assert len(sw.get_entities_by_type(se.Vertex)) == 5


@pytest.mark.parametrize("ends", [((H, H, 0), (3, 3, 0)), ((0, 0, 0), (3, 3, 0))], ids=["ends on it", "crosses it"])
def test_an_arc_is_parted_where_a_straight_beam_meets_it(ends):
    arc = _arc()
    edges = _edges(_body(arc, ada.Beam("b", *ends, "IPE200")), arc)
    assert _corners(edges) == [
        pytest.approx((2, 0, 0, H, H, 0), abs=1e-5),
        pytest.approx((H, H, 0, 0, 2, 0), abs=1e-5),
    ]


def test_two_arcs_that_cross_are_both_parted():
    arc, other = _arc(), _arc("other", ((H, H, -1), (H + 1, H, 0), (H, H, 1)))
    crossing = _arc("crossing", ((H - 1, H, -1), (H, H, 0), (H - 1, H, 1)))
    sw = _body(arc, crossing, other)
    assert len(_edges(sw, arc)) == len(_edges(sw, crossing)) == 2
    assert len(_edges(sw, other)) == 1


def _point_loops(sw) -> list[tuple]:
    edges = [e for e in sw.get_entities_by_type(se.Edge) if e.straight_curve is None]
    assert all(e.coedge.loop.face is not None and e.vertex_start is e.vertex_end for e in edges)
    return [tuple(np.round(e.start_pt, 5) + 0.0) for e in edges]


@pytest.mark.parametrize(
    "points, n_edges, at",
    [
        (((6, 1, 0), (6.5, 1, 0.5), (6, 1, 1)), 1, (6, 1, 0)),
        (((6, 1.5, -1), (7, 1.5, 0), (6, 1.5, 1)), 2, (7, 1.5, 0)),
    ],
    ids=["ends in it", "through it"],
)
def test_a_plate_has_a_point_where_an_arc_meets_it_inside(points, n_edges, at, tmp_path):
    arc = _arc(points=points)
    sw = _body(_deck(), arc)
    assert _point_loops(sw) == [pytest.approx(at, abs=1e-5)]
    assert len(_edges(sw, arc)) == n_edges
    (vertex,) = {
        id(e.vertex_start): e.vertex_start for e in sw.get_entities_by_type(se.Edge) if e.straight_curve is None
    }.values()
    assert vertex.edge is None and vertex.attrib is not None  # it joins the face and the wire

    (ada.Assembly("a") / (ada.Part("p") / [_deck(), _arc(points=points)])).to_genie_xml(
        tmp_path / "a.xml", embed_sat=True
    )
    assert len(list(ada.from_genie_xml(tmp_path / "a.xml").get_all_physical_objects(by_type=ada.Plate))) == 1


def test_an_arc_past_the_edge_of_a_plate_parts_that_edge():
    arc = _arc(points=((4.5, 1.5, -1), (5, 1.5, 0), (4.5, 1.5, 1)))
    sw = _body(_deck(), arc)
    assert _point_loops(sw) == []
    ends = {tuple(np.round(p, 5) + 0.0) for e in sw.get_entities_by_type(se.Edge) for p in (e.start_pt, e.end_pt)}
    assert (5, 1.5, 0) in {tuple(round(c, 4) for c in p) for p in ends}
    assert len(_edges(sw, arc)) == 2


@pytest.mark.parametrize(
    "points, n_faces",
    [(((6, 1, 0), (6.5, 1.5, 0), (7, 1, 0)), 1), (((5, 1, 0), (6.5, 2, 0), (8, 1, 0)), 2)],
    ids=["inside", "from border to border"],
)
def test_an_arc_in_a_flat_plate_is_an_edge_of_it(points, n_faces):
    arc, deck = _arc(points=points), _deck()
    sw = _body(deck, arc)
    assert _wires(sw) == [] and len(sw.face_map[deck.guid]) == n_faces
    (edge,) = _edges(sw, arc)
    assert sum(c.edge is edge for c in sw.get_entities_by_type(se.CoEdge)) == 2


def test_the_pieces_of_a_curve_leave_nothing_out():
    from ada.cadit.sat.write.free_arcs import _pieces, beam_curve

    curve = beam_curve(_arc())
    assert isinstance(curve, TrimmedCurve)
    cuts = np.array([curve.start, curve.end, *curve.points([0.3, 0.7, 0.3 + 1e-6, 1e-6])])
    pieces = _pieces(curve, cuts)
    assert [round(p.t1 - p.t0, 4) for p in pieces] == [round(q * math.pi / 2, 4) for q in (0.3, 0.4, 0.3)]
    assert all(np.array_equal(a.end, b.start) for a, b in zip(pieces, pieces[1:]))
