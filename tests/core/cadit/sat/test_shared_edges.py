"""Plates that meet partway along an edge share that edge in the SAT body, whatever kind they are.

GeniE stops on a body where one plate holds a long edge and its neighbours two short ones on top of
it (``ACIS error: 21013``), and on a body without a face (3015). Every pattern here was opened in
GeniE V9.3-00, written and made by GeniE itself; these tests ask of the written body what GeniE's
own bodies have.
"""

from __future__ import annotations

import itertools

import numpy as np
import pytest
from tests.core.cadit.sat.curved_faces import SAG, cylinder_face, spline_face

import ada
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.split_edges import split_edges_at_corners
from ada.cadit.sat.write.writer import part_to_sat_writer
from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.points import Point
from ada.visit.colors import Color

GREY = Color(0.5, 0.5, 0.5)
Y = 3**0.5 - 2  # where the cylinder patch's straight sides are


@pytest.fixture(params=["adacpp", "occ"])
def kernel(request, monkeypatch):
    """The model written with each kernel, where it is installed."""
    import ada.cad as cad

    try:
        be = cad.select_backend(prefer=request.param)
    except Exception as e:  # noqa: BLE001 - whatever says it is not there
        pytest.skip(f"no {request.param}: {e}")
    if be.name != {"adacpp": "adacpp", "occ": "pythonocc-core"}[request.param]:
        pytest.skip(f"no {request.param}")
    monkeypatch.setattr(cad, "active_backend", lambda: be)
    monkeypatch.setattr(cad, "select_backend", lambda prefer=None: be)
    return be


def _curved(name, i, face):
    return ada.PlateCurved(name, Geometry(i, face, GREY), t=0.01)


def _cylinder(z=0.0, i=1):
    return _curved(f"pc{i}", i, cylinder_face((0.0, 0.0, z)))


def _arched(offset=(0.0, 0.0, 0.0), i=1):
    """A B-spline plate whose two arched edges are B-splines on its surface."""
    ox, oy, oz = offset
    face = spline_face(offset)

    def arch(y, back):
        poles = [Point(ox, oy + y, oz), Point(ox + 0.5, oy + y, oz + SAG), Point(ox + 1.0, oy + y, oz)]
        uv = [(0.0, y), (1.0, y)]
        if back:
            poles, uv = poles[::-1], uv[::-1]
        form, spec = geo_cu.BSplineCurveFormEnum.UNSPECIFIED, geo_cu.KnotType.UNSPECIFIED
        curve = geo_cu.BSplineCurveWithKnots(2, poles, form, False, False, [3, 3], [0.0, 1.0], spec)
        ec = geo_cu.EdgeCurve(poles[0], poles[2], curve, True)
        pcurve = geo_cu.Pcurve2dBSpline(1, uv, [0.0, 1.0], [2, 2])
        return geo_cu.OrientedEdge(poles[0], poles[2], ec, True, pcurve=pcurve, t_start=0.0, t_end=1.0)

    edges = face.bounds[0].bound.edge_list
    edges[0], edges[2] = arch(0.0, False), arch(1.0, True)
    return _curved(f"ps{i}", i, face)


def _rect(name, x0, y0, x1, y1):
    return ada.Plate.from_3d_points(name, [(x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0)], 0.01)


def _deck(height):
    """A flat plate standing on the cylinder patch's straight side."""
    return ada.Plate.from_3d_points("deck", [(1, Y, 0), (2, Y, 0), (2, Y, height), (1, Y, height)], 0.01)


def _holed(pl, x, y):
    pl.add_boolean(ada.PrimCyl(f"{pl.name}_hole", (x, y, -1), (x, y, 1), 0.25))
    return pl


def _beam(name, p, q):
    return ada.Beam(name, p, q, "HP200x10")


def _partway(*other):
    """Two flat plates meeting partway along the longer one's edge, a beam on the shorter one."""
    return [*other, _rect("a", 10, 0, 12, 5), _rect("b", 12, 2, 14, 5), _beam("e", (12, 2, 0), (13, 2, 0))]


def _write(objects):
    return part_to_sat_writer(ada.Assembly("A") / (ada.Part("P") / objects))


def _uses(sw) -> dict[int, tuple[se.Edge, list[se.CoEdge]]]:
    out: dict = {}
    for ce in sw.get_entities_by_type(se.CoEdge):
        out.setdefault(id(ce.edge), (ce.edge, []))[1].append(ce)
    return out


def _uses_between(sw, p, q) -> list[int]:
    """How many times each edge between two points is used."""
    want = {tuple(np.round(np.asarray(x, dtype=float), 5) + 0.0) for x in (p, q)}
    return [
        len(coedges)
        for edge, coedges in _uses(sw).values()
        if {tuple(np.round(np.asarray(x, dtype=float), 5) + 0.0) for x in (edge.start_pt, edge.end_pt)} == want
    ]


def _corners_on_edges(sw) -> list:
    """The corners lying partway along a straight edge, which nothing may."""
    corners = [np.asarray(v.point.point, dtype=float) for v in sw.get_entities_by_type(se.Vertex)]
    out = []
    for edge, _ in _uses(sw).values():
        if not isinstance(edge.straight_curve, se.StraightCurve):
            continue
        a, b = np.asarray(edge.start_pt, dtype=float), np.asarray(edge.end_pt, dtype=float)
        d = b - a
        for c in corners:
            along = float((c - a) @ d / (d @ d))
            if 1e-4 < along < 1 - 1e-4 and np.linalg.norm(a + along * d - c) < 1e-5:
                out.append((tuple(a), tuple(b), tuple(c)))
    return out


@pytest.mark.parametrize(
    "objects",
    [
        pytest.param(lambda: _partway(), id="flat plates alone"),
        pytest.param(lambda: _partway(_cylinder()), id="beside a curved plate"),
        pytest.param(lambda: _partway(_holed(_rect("h", 0, 0, 2, 2), 1, 1)), id="beside a plate with a hole"),
    ],
)
def test_flat_plates_meeting_partway_share_the_edge(kernel, objects):
    sw = _write(objects())
    got = _corners_on_edges(sw)
    assert got == []
    got = _uses_between(sw, (12, 2, 0), (12, 5, 0))
    assert got == [2]
    got = _uses_between(sw, (12, 0, 0), (12, 2, 0))
    assert got == [1]


def test_a_plate_with_a_hole_shares_its_edge_too(kernel):
    a, b = _holed(_rect("a", 10, 0, 12, 5), 11, 2.5), _rect("b", 12, 2, 14, 5)
    sw = _write([a, b])
    got = _corners_on_edges(sw)
    assert got == []
    got = _uses_between(sw, (12, 2, 0), (12, 5, 0))
    assert got == [2]


def test_a_beam_splitting_one_side_of_an_edge_splits_the_other(kernel):
    """A beam across the deck splits the deck's side; it only touches the curved plate's, at a point."""
    beams = [_beam("on", (1, Y, 0.5), (2, Y, 0.5)), _beam("off", (1, Y, 0.5), (2, Y - 1, 0.5))]
    sw = _write([_cylinder(), _deck(1), *beams])
    got = _corners_on_edges(sw)
    assert got == []
    got = _uses_between(sw, (1, Y, 0), (1, Y, 0.5))
    assert got == [2]
    got = _uses_between(sw, (1, Y, 0.5), (1, Y, 1))
    assert got == [2]


def test_two_curved_plates_beside_one_flat_plate_split_it(kernel):
    sw = _write([_cylinder(), _cylinder(1.0, 2), _deck(2)])
    got = _corners_on_edges(sw)
    assert got == []
    got = _uses_between(sw, (1, Y, 0), (1, Y, 1))
    assert got == [2]
    got = _uses_between(sw, (1, Y, 1), (1, Y, 2))
    assert got == [2]


def test_a_beam_end_splits_the_edge_it_touches(kernel):
    sw = _write([_cylinder(), _beam("b", (1, Y, 0.5), (2, Y - 1, 0.5))])
    got = _corners_on_edges(sw)
    assert got == []
    got = _uses_between(sw, (1, Y, 0), (1, Y, 0.5))
    assert got == [1]


def _uv_at_corners(coedge: se.CoEdge) -> list[np.ndarray]:
    """Where a coedge's pcurve is at the start and at the end of its edge, as ACIS reads it."""
    edge, pc = coedge.edge, coedge.pcurve
    out = []
    for t in (edge.t_start, edge.t_end):
        s = t if coedge.orientation == "forward" else -t
        s = s if pc.sense == "forward" else -s
        curve = pc.pcurve
        cu = geo_cu.BSplineCurveWithKnots(
            curve.degree,
            [(*uv, 0.0) for uv in curve.control_points_2d],
            geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
            False,
            False,
            curve.knot_multiplicities,
            curve.knots,
            geo_cu.KnotType.UNSPECIFIED,
        )
        assert curve.knots[0] - 1e-9 <= s <= curve.knots[-1] + 1e-9, "the pcurve does not cover its edge"
        out.append(cu.points_at([s])[0][:2])
    return out


@pytest.mark.parametrize(
    "objects",
    [
        pytest.param(lambda: [_arched(), _beam("st", (0.5, 0, SAG / 2), (0.5, 1, SAG / 2))], id="split by a beam"),
        pytest.param(lambda: [_arched(), _arched((0.0, 1.0, 0.0), 2)], id="edge stated both ways"),
        pytest.param(lambda: [_arched(), _rect("a", 1, 0.25, 2, 0.75)], id="split by a corner"),
    ],
)
def test_every_pcurve_runs_with_its_coedge(kernel, objects):
    """x and y are u and v on these plates (v from the plate's own y), so each end can be checked."""
    sw = _write(objects())
    spline = [ce for ce in sw.get_entities_by_type(se.CoEdge) if ce.pcurve is not None]
    for ce in spline:
        for uv, corner in zip(_uv_at_corners(ce), (ce.edge.start_pt, ce.edge.end_pt)):
            assert np.isclose(uv[0], float(corner[0]), atol=1e-5)
            assert np.isclose((uv[1] - float(corner[1])) % 1.0 % 1.0, 0.0, atol=1e-5) or np.isclose(
                (uv[1] - float(corner[1])) % 1.0, 1.0, atol=1e-5
            )


def test_a_shared_arch_stated_both_ways_is_one_edge(kernel):
    sw = _write([_arched(), _arched((0.0, 1.0, 0.0), 2)])
    got = _uses_between(sw, (0, 1, 0), (1, 1, 0))
    assert got == [2]


def test_a_straight_edge_stays_shared_when_a_kernel_made_it_a_b_spline(kernel):
    beam = _beam("st", (0.5, 0, SAG / 2), (0.5, 1, SAG / 2))
    sw = _write([_arched(), _rect("a", 1, 0, 2, 1), beam])
    got = _uses_between(sw, (1, 0, 0), (1, 1, 0))
    assert got == [2]


def _unwritable():
    """A curved plate on a surface the writer has no record for."""
    edges = cylinder_face().bounds[0].bound.edge_list
    return _curved("odd", 1, geo_su.WireFilledFace([geo_su.FaceBound(geo_cu.EdgeLoop(edges), True)]))


def test_no_body_without_a_face(kernel, monkeypatch, tmp_path):
    from ada.cadit.sat.write import writer

    warnings: list[str] = []
    monkeypatch.setattr(writer.logger, "warning", warnings.append)
    a = ada.Assembly("A") / (ada.Part("P") / [_unwritable()])
    sw = part_to_sat_writer(a)
    empty = sw.is_empty
    assert empty
    assert any("'odd'" in w for w in warnings), "the plate left out is not named"
    a.to_genie_xml(tmp_path / "odd.xml", embed_sat=True)
    assert "<sat_embedded" not in (tmp_path / "odd.xml").read_text()


def test_a_beam_touching_no_plate_has_its_own_lump(kernel):
    sw = _write([_rect("a", 0, 2, 4, 4), _beam("loose", (0, 0, 0), (4, 0, 0)), _beam("tied", (2, 2, 0), (2, 1, 0))])
    shells = sw.get_entities_by_type(se.Shell)
    got = sorted((sh.face is not None, sh.wire is not None) for sh in shells)
    assert got == [(False, True), (True, True)]
    lumps = len({id(sh.lump) for sh in shells})
    assert lumps == 2


def test_a_corner_two_plates_only_touch_at_names_an_edge_of_each(kernel):
    """GeniE's own body has it; without, the geometry check fails there."""
    upright = ada.Plate.from_3d_points("v", [(0, 0, 0), (0, 1, 0), (0, 1, -1), (0, 0, -1)], 0.01)
    sw = _write([_cylinder(), upright])
    # plain values: pytest would spell out the whole linked body to report on an entity
    got = [
        (np.round(a.vertex.point.point, 6).tolist(), a.vertex.edge is None, len(a.edges))
        for a in sw.get_entities_by_type(se.VertEdgeAttribute)
    ]
    assert got == [([0.0, 0.0, 0.0], True, 2)]


def test_an_arc_is_split_on_its_own_curve():
    face = cylinder_face()
    crown = (0.0, 0.0, 0.0)
    split = split_edges_at_corners([face], [crown])[0]
    edges = split.bounds[0].bound.edge_list
    assert len(edges) == 5
    for before, after in itertools.pairwise([*edges, edges[0]]):
        assert np.allclose(before.end, after.start)
    assert [round(float(oe.t_end - oe.t_start), 6) for oe in edges[:2]] == [round(np.pi / 6, 6)] * 2
    assert split_edges_at_corners([split], [crown])[0] is split
