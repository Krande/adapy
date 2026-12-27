"""A plate standing on the middle of another shares the line they meet on.

GeniE meshes the two without a common node where the line is an edge of the standing plate only, and
its geometry check says nothing. In its own bodies the line is an edge of the other face too, run
there and back; these tests ask the same of the written body, and that it reads back as it was.
"""

from __future__ import annotations

import numpy as np
import pytest
from tests.core.cadit.sat.curved_faces import (
    SAG,
    arched_face,
    arched_upright,
    cylinder_face,
    spline_face,
)
from tests.core.cadit.sat.sat_topology import parse, partner_rings

import ada
from ada.cadit.sat.write.writer import part_to_sat_writer
from ada.geom import Geometry
from ada.visit.colors import Color

GREY = Color(0.5, 0.5, 0.5)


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


def _flat(name, *corners):
    return ada.Plate.from_3d_points(name, list(corners), 0.01)


def _deck(x0=10, y0=0, x1=14, y1=4):
    return _flat("deck", (x0, y0, 0), (x1, y0, 0), (x1, y1, 0), (x0, y1, 0))


def _along_y(name, x, y0, y1, z0=0, z1=1):
    return _flat(name, (x, y0, z0), (x, y1, z0), (x, y1, z1), (x, y0, z1))


def _along_x(name, y, x0, x1):
    return _flat(name, (x0, y, 0), (x1, y, 0), (x1, y, 1), (x0, y, 1))


def _curved(name, face, i=1):
    return ada.PlateCurved(name, Geometry(i, face, GREY), t=0.01)


def _shell(offset=(0.0, 0.0, 0.0)):
    return _curved("shell", cylinder_face(offset))


def _holed():
    deck = _deck()
    deck.add_boolean(ada.PrimBox("hole", (11.5, 1.5, -1), (12.5, 2.5, 1)))
    return deck


def _assembly(objects):
    return ada.Assembly("A") / (ada.Part("P") / objects)


def _faces_on(text: str, p, q) -> list[int]:
    """How often each face runs the edges between two points, most first."""
    ents = parse(text)

    def ref(token):
        return int(token.lstrip("$"))

    def at(vertex):
        return tuple(np.round([float(c) for c in ents[ref(ents[ref(vertex)][1][5])][1][4:7]], 5) + 0.0)

    want = {tuple(np.round(np.asarray(x, dtype=float), 5) + 0.0) for x in (p, q)}
    uses: dict[int, int] = {}
    for etype, f in ents.values():
        if etype != "coedge" or ents[ref(f[9])][0] != "loop":
            continue
        edge = ents[ref(f[7])][1]
        if {at(edge[4]), at(edge[6])} == want:
            face = ref(ents[ref(f[9])][1][6])
            uses[face] = uses.get(face, 0) + 1
    return sorted(uses.values(), reverse=True)


CROSSING = [((12, 1, 0), (12, 2, 0)), ((12, 2, 0), (12, 3, 0)), ((11, 2, 0), (12, 2, 0)), ((12, 2, 0), (13, 2, 0))]
FLAT = [
    pytest.param(lambda: [_deck(), _along_y("v", 12, 1, 3)], [((12, 1, 0), (12, 3, 0))], id="inside"),
    pytest.param(lambda: [_deck(), _along_y("v", 12, 0, 2)], [((12, 0, 0), (12, 2, 0))], id="from the border"),
    pytest.param(lambda: [_deck(), _along_y("v", 12, 1, 3), _along_x("w", 2, 11, 13)], CROSSING, id="crossing"),
    pytest.param(
        lambda: [_deck(), _along_y("v", 12, 1, 3), ada.Beam("b", (12, 1, 0), (12, 3, 0), "HP200x10")],
        [((12, 1, 0), (12, 3, 0))],
        id="with a beam on it",
    ),
    pytest.param(lambda: [_holed(), _along_y("v", 12, 0, 1.5)], [((12, 0, 0), (12, 1.5, 0))], id="border to hole"),
]
CURVED = [
    pytest.param(lambda: [_shell(), _along_y("v", 0, 0, 1, 0.25, 0.75)], [((0, 0, 0.25), (0, 0, 0.75))], id="inside"),
    pytest.param(
        lambda: [_shell(), _along_y("v", 0, 0, 1, -0.5, 0.5)], [((0, 0, 0), (0, 0, 0.5))], id="over the border"
    ),
]


@pytest.mark.parametrize("beside", [False, True], ids=["flat plates alone", "beside a curved plate"])
@pytest.mark.parametrize("objects, lines", FLAT)
def test_a_flat_plate_has_the_line_another_stands_on(kernel, objects, lines, beside):
    text = part_to_sat_writer(_assembly([*objects(), *([_shell()] if beside else [])])).to_str()
    got = [_faces_on(text, p, q) for p, q in lines]
    assert got == [[2, 1]] * len(lines)
    if not beside:  # the helper reads planes and straight edges
        rings = partner_rings(text)[3]
        assert set(rings) == {"sorted_ccw"}


@pytest.mark.parametrize("objects, lines", CURVED)
def test_a_cylindrical_plate_has_the_line_another_stands_on(kernel, objects, lines):
    text = part_to_sat_writer(_assembly(objects())).to_str()
    got = [_faces_on(text, p, q) for p, q in lines]
    assert got == [[2, 1]] * len(lines)


def test_a_flat_plate_has_the_arc_a_curved_one_stands_on(kernel):
    text = part_to_sat_writer(_assembly([_deck(-2, -2, 2, 2), _shell()])).to_str()
    y = 3**0.5 - 2
    got = _faces_on(text, (1, y, 0), (-1, y, 0))
    assert got == [2, 1]


def test_a_beam_ending_inside_a_plate_is_an_edge_of_it_that_far(kernel):
    text = part_to_sat_writer(_assembly([_deck(0, 2, 4, 4), ada.Beam("b", (2, 3, 0), (2, 0, 0), "HP200x10")])).to_str()
    got = _faces_on(text, (2, 2, 0), (2, 3, 0))
    assert got == [2]
    got = _faces_on(text, (2, 0, 0), (2, 2, 0))
    assert got == []


def _outline(pl) -> set:
    return {tuple(np.round(np.asarray(p, dtype=float), 5) + 0.0) for p in pl.poly.points3d}


@pytest.mark.parametrize(
    "objects",
    [
        *(pytest.param(p.values[0], id=f"flat, {p.id}") for p in FLAT if "hole" not in p.id),
        *(pytest.param(p.values[0], id=f"cylinder, {p.id}") for p in CURVED),
        pytest.param(
            lambda: [_deck(), *(_along_y(f"v{i}", 10.05 + 0.1 * i, 1, 3) for i in range(39))], id="39 on a deck"
        ),
        pytest.param(
            lambda: [_deck(), *(_along_y(f"v{i}", 10.05 + 0.1 * i, 0, 3) for i in range(39))], id="39 at a side"
        ),
    ],
)
def test_a_plate_others_stand_on_reads_back_as_it_was(kernel, objects, tmp_path):
    a = _assembly(objects())
    a.to_genie_xml(tmp_path / "m.xml", embed_sat=True)
    back = ada.from_genie_xml(tmp_path / "m.xml")

    def plates(assembly):
        return {pl.name: pl for pl in assembly.get_all_physical_objects(by_type=(ada.Plate, ada.PlateCurved))}

    was, now = plates(a), plates(back)
    got = {name: type(pl).__name__ for name, pl in now.items()}
    assert got == {name: type(pl).__name__ for name, pl in was.items()}
    for name, pl in was.items():
        if type(pl) is ada.Plate:
            assert _outline(now[name]) == _outline(pl)


def _on_arch(name, y0, y1, x=0.5):
    z = 2 * SAG * x * (1 - x)
    return _flat(name, (x, y0, z), (x, y1, z), (x, y1, 1), (x, y0, 1))


def _arch():
    return _curved("arched", arched_face())


TOP = SAG / 2
QUARTER = 0.375 * SAG
SPLINE = [
    pytest.param(lambda: [_on_arch("v", 0.25, 0.75)], [((0.5, 0.25, TOP), (0.5, 0.75, TOP))], id="inside"),
    pytest.param(lambda: [_on_arch("v", 0, 0.5)], [((0.5, 0, TOP), (0.5, 0.5, TOP))], id="from the border"),
    pytest.param(lambda: [_on_arch("v", -0.5, 0.5)], [((0.5, 0, TOP), (0.5, 0.5, TOP))], id="over the border"),
    pytest.param(
        lambda: [_on_arch("v", 0.25, 0.75, 0.25), _on_arch("w", 0.25, 0.75, 0.75)],
        [((x, 0.25, QUARTER), (x, 0.75, QUARTER)) for x in (0.25, 0.75)],
        id="two",
    ),
    pytest.param(
        lambda: [_curved("w", arched_upright(0.25, 0.75), 2)],
        [((0.25, 0.5, QUARTER), (0.75, 0.5, QUARTER))],
        id="along the curve",
    ),
    pytest.param(
        lambda: [_on_arch("v", 0.25, 0.75), _curved("w", arched_upright(0.25, 0.75), 2)],
        [((0.5, 0.25, TOP), (0.5, 0.5, TOP)), ((0.25, 0.5, QUARTER), (0.5, 0.5, TOP))],
        id="crossing",
    ),
]


@pytest.mark.parametrize("objects, lines", SPLINE)
def test_a_b_spline_plate_has_the_line_another_stands_on(kernel, objects, lines):
    text = part_to_sat_writer(_assembly([_arch(), *objects()])).to_str()
    got = [_faces_on(text, p, q) for p, q in lines]
    assert got == [[2, 1]] * len(lines)


def test_a_line_from_border_to_border_parts_a_b_spline_plate(kernel):
    a = _assembly([_arch(), _on_arch("v", 0, 1)])
    sw = part_to_sat_writer(a)
    parts = {pl.name: len(sw.face_map[pl.guid]) for pl in a.get_all_physical_objects(by_type=ada.Plate)}
    parts |= {pl.name: len(sw.face_map[pl.guid]) for pl in a.get_all_physical_objects(by_type=ada.PlateCurved)}
    got = _faces_on(sw.to_str(), (0.5, 0, TOP), (0.5, 1, TOP))
    assert parts == {"arched": 2, "v": 1} and got == [1, 1, 1]


def test_a_b_spline_plate_another_stands_on_reads_back_as_one(kernel, tmp_path):
    _assembly([_arch(), _on_arch("v", 0.25, 0.75)]).to_genie_xml(tmp_path / "m.xml", embed_sat=True)
    back = list(ada.from_genie_xml(tmp_path / "m.xml").get_all_physical_objects(by_type=ada.PlateCurved))
    got = [[len(fb.bound.edge_list) for fb in pl.geom.geometry.bounds] for pl in back]
    assert got == [[4]]


@pytest.mark.parametrize("x0, x1", [(0.25, 0.75), (0.75, 0.25)], ids=["with its curve", "against it"])
def test_a_line_on_a_b_spline_face_has_its_pcurve_both_ways(kernel, x0, x1):
    from tests.core.cadit.sat.curved_faces import arched_edge

    from ada.geom.bspline_surface import BSplineSurfacePoints, _basis
    from ada.geom.inner_edges import curve_of

    face = arched_face()
    got = kernel.add_lines_to_face(face, [arched_edge(x0, x1, 0.5)])
    assert got.lines == [[[None] * 4, [0, 0]]]
    surface = BSplineSurfacePoints(face.face_surface)
    s = np.linspace(0, 1, 11)
    for oe in got.parts[0].bounds[1].bound.edge_list:
        p = oe.pcurve
        assert p.same_sense == (oe.t_start < oe.t_end) and p.fit_tolerance < 1e-6
        knots = np.repeat(p.knots, p.knot_multiplicities)
        uv = _basis(knots, p.degree, oe.t_start + s * (oe.t_end - oe.t_start))[0] @ np.array(p.control_points_2d)
        assert np.abs(surface.points(uv) - curve_of(oe).points(s)).max() < 1e-6


def test_a_face_a_line_cannot_be_added_to_says_so(kernel):
    from tests.core.cadit.sat.curved_faces import arched_edge

    from ada.geom.inner_edges import LoopsNotFound

    with pytest.raises(LoopsNotFound, match="closed"):
        kernel.add_lines_to_face(arched_face(u_closed=True), [arched_edge(0.25, 0.75, 0.5)])


def test_a_b_spline_plate_that_is_not_connected_is_named(kernel, monkeypatch):
    from ada.cadit.sat.write import writer

    warnings: list[str] = []
    monkeypatch.setattr(writer.logger, "warning", warnings.append)
    z = SAG / 2
    upright = _flat("upright", (0.5, 0.25, z), (0.5, 0.75, z), (0.5, 0.75, 1), (0.5, 0.25, 1))
    part_to_sat_writer(_assembly([_curved("arched", arched_face(u_closed=True)), upright]))
    got = [w for w in warnings if "'arched'" in w and "NOT CONNECTED" in w and "upright" in w]
    assert len(got) == 1

    warnings.clear()
    beside = _flat("beside", (1, 0, 0), (1, 1, 0), (1, 1, 1), (1, 0, 1))
    part_to_sat_writer(_assembly([_curved("arched", arched_face(u_closed=True)), beside]))
    assert [w for w in warnings if "NOT CONNECTED" in w] == []


def test_a_line_from_border_to_border_parts_a_cylinder_without_a_kernel():
    from ada.cadit.sat.write.inner_edges import add_inner_edges

    parts, left = add_inner_edges([cylinder_face(), _upright_face()])
    assert left == {}
    assert [len(some) for some in parts] == [2, 1]
    assert [len(part.bounds[0].bound.edge_list) for part in parts[0]] == [4, 4]


def _upright_face(z0=0.0, z1=1.0):
    """A flat face standing on the crown of the cylinder patch."""
    from tests.core.cadit.sat.curved_faces import _line_edge

    from ada.geom import curves as geo_cu
    from ada.geom import surfaces as geo_su
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.points import Point

    corners = [(0, 0, z0), (0, 1, z0), (0, 1, z1), (0, 0, z1)]
    edges = [_line_edge(corners[i], corners[(i + 1) % 4]) for i in range(4)]
    plane = geo_su.Plane(Axis2Placement3D(Point(0, 0, 0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)))
    return geo_su.AdvancedFace([geo_su.FaceBound(geo_cu.EdgeLoop(edges), True)], plane, True)


def test_a_line_inside_a_cylinder_is_a_loop_of_its_own_without_a_kernel():
    from ada.cadit.sat.write.inner_edges import add_inner_edges

    parts, left = add_inner_edges([cylinder_face(), _upright_face(0.25, 0.75)])
    assert left == {} and len(parts[0]) == 1
    assert [len(b.bound.edge_list) for b in parts[0][0].bounds] == [4, 2]


def test_the_loops_of_a_face_run_its_inner_edges_there_and_back():
    from ada.geom.inner_edges import HalfEdge, is_there_and_back, trace_loops

    # a unit square, a spike from its first corner and a line touching nothing
    at = np.array([(0, 0), (1, 0), (1, 1), (0, 1), (0.3, 0.3), (0.5, 0.6), (0.7, 0.6)], dtype=float)
    ends = [(0, 1), (1, 2), (2, 3), (3, 0), (0, 4), (5, 6)]

    def half(edge, forward):
        a, b = ends[edge] if forward else ends[edge][::-1]
        d = at[b] - at[a]
        return HalfEdge(edge, forward, a, b, float(np.arctan2(d[1], d[0])), float(np.arctan2(-d[1], -d[0])))

    loops = trace_loops([half(e, True) for e in range(6)] + [half(4, False), half(5, False)])
    got = [[(h.edge, h.forward) for h in loop] for loop in loops]
    assert got == [[(0, True), (1, True), (2, True), (3, True), (4, True), (4, False)], [(5, True), (5, False)]]
    assert [is_there_and_back(loop) for loop in loops] == [False, True]


def test_points_on_a_b_spline_surface_are_found_again():
    from ada.geom.bspline_surface import BSplineSurfacePoints

    surface = BSplineSurfacePoints(spline_face().face_surface)
    uv = np.random.default_rng(0).random((50, 2))
    pts = surface.points(uv)
    assert np.allclose(pts[:, 0], uv[:, 0]) and np.allclose(pts[:, 2], 2 * SAG * uv[:, 0] * (1 - uv[:, 0]))
    found, off = surface.nearest(pts)
    assert np.allclose(found, uv, atol=1e-6) and off.max() < 1e-9
    assert surface.nearest(pts + [0, 0, 0.1])[1].min() > 0.09


@pytest.mark.parametrize(
    "weights", [None, [[1, 1, 1, 1], [0.5, 0.7, 0.9, 1.2], [1, 1, 1, 1]]], ids=["plain", "rational"]
)
def test_the_derivatives_of_a_b_spline_surface_are_those_of_its_points(weights):
    from types import SimpleNamespace

    from ada.geom.bspline_surface import BSplineSurfacePoints

    s = spline_face().face_surface
    names = "control_points_list u_degree v_degree u_knots v_knots u_multiplicities v_multiplicities".split()
    surface = BSplineSurfacePoints(SimpleNamespace(weights_data=weights, **{name: getattr(s, name) for name in names}))
    uv, h = 0.1 + 0.8 * np.random.default_rng(1).random((20, 2)), 1e-5
    pts, *slopes = surface.derivatives(uv)
    assert np.allclose(pts, surface.points(uv))
    for slope, d in zip(slopes, ([h, 0], [0, h])):
        assert np.allclose(slope, (surface.points(uv + d) - surface.points(uv - d)) / (2 * h), atol=1e-7)


@pytest.mark.parametrize("off", [2e-7, -2e-7])
@pytest.mark.parametrize("ends, middle", [(True, False), (False, True)], ids=["ends", "middle"])
def test_two_copies_of_an_edge_are_one_where_rounding_tells_them_apart(ends, middle, off):
    """An inner edge whose way back is a hair beside its way there, either side of a rounding border."""
    from tests.core.cadit.sat.curved_faces import _line_edge

    from ada.cad.lines_on_face import add_lines_to_face

    y0, y1 = (0.250005, 0.750005) if ends else (0.25, 0.7501)
    a = [(0.0, y - off / 2, 0.5) for y in (y0, y1)]
    b = [(0.0, y + off / 2, 0.5) for y in (y1, y0)]
    face = _upright_face()
    face.bounds.append(
        type(face.bounds[0])(bound=type(face.bounds[0].bound)([_line_edge(*a), _line_edge(*b)]), orientation=True)
    )
    got = add_lines_to_face(face, [_line_edge((0.0, 0.25, 0.8), (0.0, 0.75, 0.8))])
    assert got.lines == [[[None] * 4, [None, None], [0, 0]]]
