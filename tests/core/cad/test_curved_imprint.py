"""``CadBackend.imprint_advanced_faces``: plate faces split along the beams lying on them.

Every case runs on each installed kernel against the same expected pieces, edges and area, taken
from the geometry and not from a kernel: that is what holds the two to one answer, whichever
environment each is installed in.
"""

from __future__ import annotations

import math
import re
from types import SimpleNamespace

import numpy as np
import pytest
from tests.core.cadit.sat.curved_faces import (
    CYL_RADIUS,
    SAG,
    axis_across,
    cylinder_face,
    plane_face,
    spline_face,
)

from ada.cad.curved_imprint import UnmappedFace, check_built, imprint_faces
from ada.cad.decomposed_face import advanced_face_from_decomposed
from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su

AT = (3.0, 1.0, 0.5)
_S = 2 * SAG  # the slope of z = 2 SAG x (1 - x) at x = 0
_ARC = math.sqrt(1 + _S**2) / 2 + math.asinh(_S) / (2 * _S)


def _at(x, y, z):
    return (AT[0] + x, AT[1] + y, AT[2] + z)


_CYL_CORNER = (CYL_RADIUS / 2, CYL_RADIUS * (math.sqrt(3) / 2 - 1))  # x, y at 60 degrees
#: kind: (face, area, the axis across it, the edge that becomes, an axis ending inside, a border edge or None)
KINDS = {
    "plane": (
        plane_face,
        1.0,
        axis_across(AT, 0.0),
        (_at(0.5, 0, 0), _at(0.5, 1, 0)),
        [_at(0.75, -0.25, 0), _at(0.75, 0.4, 0)],
        (_at(1, 0, 0), _at(1, 1, 0)),
    ),
    "cylinder": (
        cylinder_face,
        CYL_RADIUS * math.pi / 3,
        [_at(0, 0, -0.25), _at(0, 0, 1.25)],
        (_at(0, 0, 0), _at(0, 0, 1)),
        [
            _at(CYL_RADIUS * math.cos(1.3), CYL_RADIUS * (math.sin(1.3) - 1), -0.25),
            _at(CYL_RADIUS * math.cos(1.3), CYL_RADIUS * (math.sin(1.3) - 1), 0.4),
        ],
        (_at(*_CYL_CORNER, 0), _at(*_CYL_CORNER, 1)),
    ),
    "spline": (
        spline_face,
        _ARC,
        axis_across(AT, SAG / 2),
        (_at(0.5, 0, SAG / 2), _at(0.5, 1, SAG / 2)),
        [_at(0.75, -0.25, 0.375 * SAG), _at(0.75, 0.4, 0.375 * SAG)],
        (_at(1, 0, 0), _at(1, 1, 0)),
    ),
}


def _imprint(be, faces, curves):
    """The backend's answer, or None from an ada-cpp without ``decompose_face`` once it has said so.

    The cross-kernel environment holds ada-cpp at the last build that shares pythonocc's occt."""
    if be.name == "adacpp" and not hasattr(be._cad, "decompose_face"):
        with pytest.raises(NotImplementedError, match="ada-cpp >= 0.62.0"):
            be.imprint_advanced_faces(faces, curves, 1e-6)
        return None
    return be.imprint_advanced_faces(faces, curves, 1e-6)


def _edges(pairs):
    return sorted(sorted(tuple(round(float(c), 5) + 0.0 for c in p) for p in pair) for pair in pairs)


def _on_curve(curve, t):
    if isinstance(curve, geo_cu.Line):
        d = np.asarray(curve.dir, dtype=float)
        return np.asarray(curve.pnt, dtype=float) + t * d / np.linalg.norm(d)
    if isinstance(curve, geo_cu.Circle):
        x, z = (np.asarray(v, dtype=float) for v in (curve.position.ref_direction, curve.position.axis))
        centre = np.asarray(curve.position.location, dtype=float)
        return centre + curve.radius * (math.cos(t) * x + math.sin(t) * np.cross(z, x))
    return _de_boor(curve.control_points_list, curve.knots, curve.knot_multiplicities, curve.degree, t)


def _de_boor(poles, knots, mults, degree, t):
    flat = [k for k, m in zip(knots, mults) for _ in range(m)]
    k = max(i for i in range(degree, len(poles)) if flat[i] <= t or i == degree)
    d = [np.asarray(poles[j + k - degree], dtype=float) for j in range(degree + 1)]
    for r in range(1, degree + 1):
        for j in range(degree, r - 1, -1):
            i = j + k - degree
            a = (t - flat[i]) / (flat[i + degree - r + 1] - flat[i])
            d[j] = (1 - a) * d[j - 1] + a * d[j]
    return d[degree]


def _check_piece(piece, parent):
    """Loops closed end to start, every edge on its curve (and pcurve) at its range, the parent's side."""
    assert type(piece.face_surface) is type(parent.face_surface)
    assert piece.same_sense is parent.same_sense
    surface = piece.face_surface
    for fb in piece.bounds:
        loop = fb.bound.edge_list
        for oe, after in zip(loop, loop[1:] + loop[:1]):
            assert np.allclose(oe.end, after.start, atol=1e-7)
            curve = oe.edge_element.edge_geometry
            assert np.allclose(_on_curve(curve, oe.t_start), oe.start, atol=1e-6)
            assert np.allclose(_on_curve(curve, oe.t_end), oe.end, atol=1e-6)
            assert oe.orientation is (oe.t_start < oe.t_end)
            low, high = (oe.start, oe.end) if oe.orientation else (oe.end, oe.start)
            assert np.allclose(oe.edge_element.start, low) and np.allclose(oe.edge_element.end, high)
            if isinstance(surface, geo_su.BSplineSurfaceWithKnots):
                pc = oe.pcurve
                # stated in the direction the loop runs the edge, over the curve's own range
                assert pc.same_sense is oe.orientation
                assert (pc.knots[0], pc.knots[-1]) == pytest.approx(sorted((oe.t_start, oe.t_end)))
                for t, p in ((oe.t_start, oe.start), (oe.t_end, oe.end)):
                    u, v = _de_boor(pc.control_points_2d, pc.knots, pc.knot_multiplicities, pc.degree, t)
                    across = [
                        _de_boor(row, surface.v_knots, surface.v_multiplicities, surface.v_degree, v)
                        for row in surface.control_points_list
                    ]
                    on = _de_boor(across, surface.u_knots, surface.u_multiplicities, surface.u_degree, u)
                    assert np.allclose(on, p, atol=1e-6)


def _normal_turn(piece) -> float:
    """The outer loop's turn about the plane's normal, positive counter-clockwise."""
    pts = np.array([np.asarray(oe.start, dtype=float) for oe in piece.bounds[0].bound.edge_list])
    area = sum(np.cross(a, b) for a, b in zip(pts, np.roll(pts, -1, axis=0)))
    return float(area @ np.asarray(piece.face_surface.position.axis, dtype=float))


@pytest.mark.parametrize("beams", ["across", "across and one ending inside", "across and one on the border"])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_plate_is_split_along_the_beam_across_it(backend, kind, beams):
    make, area, axis, edge, inside, border = KINDS[kind]
    face = make(AT)
    curves, expected = [axis], [[edge]]
    if beams.endswith("inside"):
        curves.append(inside)
        expected.append([])  # the edge it leaves lies inside a piece and bounds nothing
    elif beams.endswith("border"):
        curves.append(list(border))
        expected.append([border])
    got = _imprint(backend, [face], curves)
    if got is None:
        return
    (pieces,), beam_edges = got

    assert len(pieces) == 2
    assert [_edges(e) for e in beam_edges] == [_edges(e) for e in expected]
    for piece in pieces:
        assert len(piece.bounds) == 1
        _check_piece(piece, face)
    areas = [backend.area(backend.build(Geometry(None, p))) for p in pieces]
    assert areas == pytest.approx([area / 2, area / 2], rel=1e-6)


@pytest.mark.parametrize("where", ["inside", "border", "away"])
@pytest.mark.parametrize("kind", sorted(KINDS))
def test_a_plate_no_beam_crosses_is_left_whole(backend, kind, where):
    make, _, axis, _, inside, border = KINDS[kind]
    curve = {"inside": inside, "border": list(border), "away": [tuple(c + 9.0 for c in p) for p in axis]}[where]
    got = _imprint(backend, [make(AT)], [curve])
    if got is not None:
        assert got == ([None], [[]])


def test_the_results_are_aligned_with_the_faces_and_the_curves(backend):
    faces = [make(AT) for make, *_ in KINDS.values()] + [plane_face((50.0, 0.0, 0.0))]
    # in the other order, with a curve of one point and one that meets nothing between them
    kinds = list(KINDS.values())
    curves = [kinds[2][2], [(0.0, 0.0, 0.0)], [(90.0, 0.0, 0.0), (91.0, 0.0, 0.0)]]
    got = _imprint(backend, faces, curves)
    if got is None:
        return
    pieces, beam_edges = got
    assert [None if p is None else len(p) for p in pieces] == [None, None, 2, None]
    assert [_edges(e) for e in beam_edges] == [_edges([kinds[2][3]]), [], []]


def test_a_plate_facing_against_its_surface_keeps_its_side(backend):
    face = plane_face(AT)
    loop = face.bounds[0].bound
    loop.edge_list = [
        geo_cu.OrientedEdge(oe.end, oe.start, oe.edge_element, False, t_start=oe.t_end, t_end=oe.t_start)
        for oe in reversed(loop.edge_list)
    ]
    face.same_sense = False
    assert _normal_turn(face) < 0
    got = _imprint(backend, [face], [axis_across(AT, 0.0)])
    if got is None:
        return
    for piece in got[0][0]:
        _check_piece(piece, face)
        assert _normal_turn(piece) < 0


def test_a_hole_stays_with_the_piece_it_is_in(backend):
    face = plane_face(AT)
    hole = [_at(*p) for p in ((0.1, 0.4, 0), (0.1, 0.6, 0), (0.3, 0.6, 0), (0.3, 0.4, 0))]
    edges = []
    for a, b in zip(hole, hole[1:] + hole[:1]):
        length = math.dist(a, b)
        line = geo_cu.Line(a, tuple((q - p) / length for p, q in zip(a, b)))
        edges.append(geo_cu.OrientedEdge(a, b, geo_cu.EdgeCurve(a, b, line, True), True, t_start=0.0, t_end=length))
    face.bounds.append(geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges), orientation=True))
    got = _imprint(backend, [face], [axis_across(AT, 0.0)])
    if got is None:
        return
    pieces = sorted(got[0][0], key=lambda p: len(p.bounds))
    assert [len(p.bounds) for p in pieces] == [1, 2]
    for piece in pieces:
        _check_piece(piece, face)
    width = [np.ptp([oe.start[0] for oe in fb.bound.edge_list]) for fb in pieces[1].bounds]
    assert width == pytest.approx([0.5, 0.2]), "the outer loop comes first"


# -- the records of adacpp.cad.decompose_face ----------------------------------------------------


def _line_record(start, end, against=False, **changes):
    """An edge along x on a line, run with the curve or against it, with its pcurve."""
    x0, x1 = sorted((start[0], end[0]))
    record = dict(
        start=list(start),
        end=list(end),
        curve=SimpleNamespace(type="line", location=[0.0, start[1], 0.0], direction=[1.0, 0.0, 0.0]),
        t_start=x1 if against else x0,
        t_end=x0 if against else x1,
        same_sense=not against,
        degenerated=False,
        seam=False,
        has_pcurve=True,
        pcurve=SimpleNamespace(
            degree=1,
            poles=[[x0, start[1]], [x1, start[1]]],
            knots=[x0, x1],
            multiplicities=[2, 2],
            weights=[],
            closed=False,
            periodic=False,
        ),
        pcurve_same_sense=True,
    )
    return SimpleNamespace(**{**record, **changes})


def _spline_record(**changes):
    data = dict(
        type="bspline",
        converted=False,
        u_degree=1,
        v_degree=1,
        poles=[[[0, 0, 0], [0, 1, 0]], [[1, 0, 0], [1, 1, 0]]],
        weights=[],
        u_knots=[0, 1],
        v_knots=[0, 1],
        u_multiplicities=[2, 2],
        v_multiplicities=[2, 2],
        u_closed=False,
        v_closed=False,
        u_periodic=False,
        v_periodic=False,
    )
    return SimpleNamespace(**{**data, **changes})


def _face_record(edge, surface=None):
    return SimpleNamespace(surface=surface or _spline_record(), same_sense=True, wires=[[edge]])


def test_an_edge_that_runs_against_its_curve():
    face = advanced_face_from_decomposed(_face_record(_line_record((0.75, 0, 0), (0.25, 0, 0), against=True)))
    (oe,) = face.bounds[0].bound.edge_list
    assert (oe.t_start, oe.t_end, oe.orientation) == (0.75, 0.25, False)
    assert tuple(oe.start) == (0.75, 0, 0) and tuple(oe.end) == (0.25, 0, 0)
    # the pcurve still runs with the curve, over the same range
    assert oe.pcurve.same_sense is True and oe.pcurve.knots == [0.25, 0.75]


def test_a_pcurve_against_its_curve_is_reversed_over_the_negated_range():
    edge = _line_record((0.25, 0, 0), (0.75, 0, 0), pcurve_same_sense=False)
    edge.pcurve.poles.reverse()
    (oe,) = advanced_face_from_decomposed(_face_record(edge)).bounds[0].bound.edge_list
    assert oe.pcurve.same_sense is False
    assert oe.pcurve.knots == pytest.approx([-0.75, -0.25])
    assert [tuple(uv) for uv in oe.pcurve.control_points_2d] == [(0.75, 0), (0.25, 0)]


_EDGE = _line_record((0, 0, 0), (1, 0, 0))
UNMAPPED = {
    "a cone surface": _face_record(_EDGE, _spline_record(type="cone")),
    "a bspline surface (converted)": _face_record(_EDGE, _spline_record(converted=True)),
    "a bspline surface (periodic)": _face_record(_EDGE, _spline_record(u_periodic=True)),
    "a cylinder in a left-handed frame": _face_record(_EDGE, _spline_record(type="cylinder", direct=False)),
    "an edge collapsed to a point": _face_record(_line_record((0, 0, 0), (0, 0, 0), degenerated=True)),
    "a seam edge": _face_record(_line_record((0, 0, 0), (1, 0, 0), seam=True)),
    "an edge with no pcurve": _face_record(_line_record((0, 0, 0), (1, 0, 0), has_pcurve=False)),
    "an edge on a bspline curve (approximated)": _face_record(
        _line_record((0, 0, 0), (1, 0, 0), curve=SimpleNamespace(type="bspline", approximated=True, periodic=False))
    ),
}


@pytest.mark.parametrize("what", sorted(UNMAPPED))
def test_what_cannot_be_mapped_is_refused_by_name(what):
    with pytest.raises(UnmappedFace, match=re.escape(what)):
        advanced_face_from_decomposed(UNMAPPED[what])


def test_a_refused_face_stays_whole_and_the_others_are_split(monkeypatch):
    from ada.cad import curved_imprint

    faces, axis = [plane_face(AT), spline_face(AT)], axis_across(AT, 0.0)

    def split(face, polylines):
        if face is faces[0]:
            raise UnmappedFace("a cone surface")
        return [face, face], [[(face.bounds[0].bound.edge_list[0].start, face.bounds[0].bound.edge_list[0].end)]]

    warnings: list[str] = []
    monkeypatch.setattr(curved_imprint.logger, "warning", warnings.append)
    sub_faces, beam_edges = imprint_faces(faces, [axis], 1e-6, split)
    assert sub_faces[0] is None and len(sub_faces[1]) == 2
    assert len(beam_edges[0]) == 1
    assert len(warnings) == 1 and "a cone surface (1)" in warnings[0]


def test_a_loop_that_does_not_close_is_refused(monkeypatch):
    face = plane_face(AT)
    broken = plane_face(AT)
    broken.bounds[0].bound.edge_list.pop()
    got = imprint_faces([face], [axis_across(AT, 0.0)], 1e-6, lambda f, c: ([face, broken], [[]]))
    assert got == ([None], [[]])


@pytest.mark.parametrize("width", [0.3, 3.0])
def test_a_face_built_smaller_or_larger_than_its_boundary_is_refused(width):
    face = plane_face(AT)
    check_built(face, [_at(x, y, 0) for x in (0, 1) for y in (0, 1)])
    with pytest.raises(UnmappedFace, match="other corners"):
        check_built(face, [_at(x, y, 0) for x in (0, 1, width)[-2:] for y in (0, 1)] + [_at(0, 0, 0)])
    with pytest.raises(UnmappedFace, match="other corners"):
        check_built(face, [_at(x, y, 0) for x in (0, 1, width) for y in (0, 1)])


def _spline_over_part_of_its_pcurves():
    """The half x < 0.5 of the spline face, its two edges along x on pcurves that run on to x = 1."""
    whole = spline_face(AT).bounds[0].bound.edge_list
    half = spline_face(AT)
    a, b, c, d = (_at(0, 0, 0), _at(0.5, 0, SAG / 2), _at(0.5, 1, SAG / 2), _at(0, 1, 0))
    curves = [
        geo_cu.BSplineCurveWithKnots(
            degree=2,
            control_points_list=[_at(x, y, z) for x, z in ((0, 0), (0.5, SAG), (1, 0))],
            curve_form=geo_cu.BSplineCurveFormEnum.UNSPECIFIED,
            closed_curve=False,
            self_intersect=False,
            knot_multiplicities=[3, 3],
            knots=[0.0, 1.0],
            knot_spec=geo_cu.KnotType.UNSPECIFIED,
        )
        for y in (0, 1)
    ]

    def edge(p, q, curve, t0, t1, pcurve):
        ec = geo_cu.EdgeCurve(*((p, q) if t0 < t1 else (q, p)), curve, True)
        return geo_cu.OrientedEdge(p, q, ec, t0 < t1, pcurve=pcurve, t_start=t0, t_end=t1)

    def along(u0, v0, u1, v1):
        return geo_cu.Pcurve2dBSpline(1, [(u0, v0), (u1, v1)], [0.0, 1.0], [2, 2])

    half.bounds[0].bound.edge_list = [
        edge(a, b, curves[0], 0.0, 0.5, along(0, 0, 1, 0)),
        edge(b, c, geo_cu.Line(b, (0, 1, 0)), 0.0, 1.0, along(0.5, 0, 0.5, 1)),
        edge(c, d, curves[1], 0.5, 0.0, along(0, 1, 1, 1)),
        whole[3],
    ]
    return half


def test_a_face_on_part_of_longer_pcurves_is_split_as_authored_or_left_whole(backend):
    """Its edges run half of the pcurves they name. Built over all of them it is twice the plate."""
    face, x = _spline_over_part_of_its_pcurves(), 0.25
    z = 2 * SAG * x * (1 - x)
    got = _imprint(backend, [face], [[_at(x, -0.25, z), _at(x, 1.25, z)]])
    if got is None:
        return
    (pieces,), _ = got
    if pieces is not None:
        ends = [oe.start[0] for p in pieces for oe in p.bounds[0].bound.edge_list]
        assert len(pieces) == 2 and max(ends) == pytest.approx(AT[0] + 0.5, abs=1e-6)
    else:
        assert backend.name != "adacpp", "ada-cpp builds this face to its own corners"


def test_a_beam_a_few_micrometres_off_the_surface_still_splits_it(backend):
    """A fitted surface and the beam on it come from separate records and differ by that much."""
    got = _imprint(backend, [spline_face(AT)], [axis_across(AT, SAG / 2 + 5e-6)])
    if got is not None:
        assert len(got[0][0]) == 2 and len(got[1][0]) == 1


def _raise_once(monkeypatch, owner, name, error):
    """``owner.name`` raises ``error`` the first time it is called, and works from then on."""
    real, errors = getattr(owner, name), [error]

    def call(*args, **kwargs):
        if errors:
            raise errors.pop()
        return real(*args, **kwargs)

    monkeypatch.setattr(owner, name, call)
    return errors


@pytest.mark.parametrize("step", ["the split", "reading a piece back"])
def test_a_kernel_error_on_one_plate_leaves_the_other_split(backend, step, monkeypatch):
    from ada.cad import curved_imprint

    other = (AT[0] + 10.0, AT[1], AT[2])
    faces, curves = [spline_face(AT), spline_face(other)], [axis_across(at, SAG / 2) for at in (AT, other)]
    if _imprint(backend, faces, curves) is None:
        return
    if backend.name == "adacpp":
        owner, name = backend._cad, "imprint_advanced_faces" if step == "the split" else "decompose_face"
    elif step == "the split":
        from OCC.Core.BOPAlgo import BOPAlgo_Builder as owner

        name = "Perform"
    else:
        from ada.occ.step.geom import surfaces as owner

        name = "occ_face_to_ada_face"
    unraised = _raise_once(monkeypatch, owner, name, RuntimeError("Standard_Failure: no result"))
    warnings: list[str] = []
    monkeypatch.setattr(curved_imprint.logger, "warning", warnings.append)

    sub_faces, beam_edges = backend.imprint_advanced_faces(faces, curves, 1e-6)

    assert not unraised
    assert sub_faces[0] is None and len(sub_faces[1]) == 2
    assert [len(e) for e in beam_edges] == [0, 1]
    assert len(warnings) == 1
    assert "1 plate(s)" in warnings[0] and "Standard_Failure: no result (1)" in warnings[0]


@pytest.mark.parametrize("error", [TypeError, NotImplementedError])
def test_an_error_that_is_not_the_kernels_is_not_swallowed(error):
    def split(face, polylines):
        raise error("incompatible function arguments")

    with pytest.raises(error, match="incompatible"):
        imprint_faces([plane_face(AT)], [axis_across(AT, 0.0)], 1e-6, split)
