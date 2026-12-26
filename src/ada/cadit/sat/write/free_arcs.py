"""Curved beams that lie on no plate edge, as wires of the body.

A ``<curved_beam>`` in a Genie XML holds its two ends and names an edge of the ACIS body; the curve
is that edge's. A beam on the edge of a curved plate has one there. One on its own got none and was
written as its chord: too short, and lighter than it is. GeniE gives such a beam an edge that bounds
no face, in a wire, parted where something else meets it, and so does this.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

import ada
from ada.cad.lines_on_face import CURVE_POINTS
from ada.cadit.sat.utils import make_ints_if_possible
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.inner_edges import curve_crossings
from ada.geom import curves as geo_cu
from ada.geom.curve_box import edge_box_points
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.geom.trimmed_curve import TrimmedCurve

if TYPE_CHECKING:
    from ada.cadit.sat.write.write_curved_plate import TopologyWeld
    from ada.cadit.sat.write.writer import SatWriter

#: How far a point may lie off a beam's curve and still be on it: ends come from separate reads.
_ON_CURVE = 1e-4


def curved_beams(part) -> list:
    from ada.api.beams import BeamCurved, BeamRevolve, BeamSweep

    return list(part.get_all_physical_objects(by_type=(BeamRevolve, BeamCurved, BeamSweep)))


def beam_curve(bm) -> TrimmedCurve | None:
    """The axis of a curved beam where the model has it, its parameter ascending. None where it is not
    known, or on a curve there is no record for."""
    from ada.api.beams import BeamRevolve
    from ada.api.transforms import to_global_points

    p1, p2 = (np.asarray(n.p, dtype=float) for n in (bm.n1, bm.n2))
    if isinstance(bm, BeamRevolve):
        axis, origin = (np.asarray(v, dtype=float) for v in (bm.curve.rot_axis, bm.curve.rot_origin))
        turn = np.deg2rad(float(bm.curve.angle))
        axis = axis / np.linalg.norm(axis) * (-1.0 if turn < 0.0 else 1.0)
        centre = origin + axis * float((p1 - origin) @ axis)
        curve, t0, t1 = _circle(bm, centre, p1, axis), 0.0, abs(turn)
    elif isinstance(bm.curve3d, geo_cu.BSplineCurveWithKnots):
        from copy import copy

        curve = copy(bm.curve3d)
        poles = np.array([[float(v) for v in list(p)[:3]] for p in curve.control_points_list])
        whole = TrimmedCurve(curve, poles[0], poles[-1], float(curve.knots[0]), float(curve.knots[-1]))
        ends = np.array([p1, p2])
        along = np.array([0.0, 1.0])
        if not np.allclose(ends, poles[[0, -1]], atol=1e-6):
            along = along[::-1] if np.allclose(ends, poles[[-1, 0]], atol=1e-6) else whole.locate(ends)[0]
        t0, t1 = (float(whole.t0 + a * (whole.t1 - whole.t0)) for a in along)
        curve.control_points_list = [Point(*p) for p in to_global_points(bm, poles)]
    else:
        return None
    if t0 == t1:
        return None
    ends = np.asarray(to_global_points(bm, np.array([p1, p2])), dtype=float)
    if t0 > t1:
        t0, t1, ends = t1, t0, ends[::-1]
    out = TrimmedCurve.of(curve, *ends, t0, t1)
    on = np.linalg.norm(out.points([0.0, 1.0]) - ends, axis=1).max()
    return out if on <= max(_ON_CURVE, 1e-3 * np.linalg.norm(ends[1] - ends[0])) else None


def _circle(bm, centre, start, axis) -> geo_cu.Circle:
    """The circle about ``axis`` from ``start``, given in the beam's own frame, where the model has it."""
    from ada.api.transforms import to_global_points

    c, x, z = np.asarray(to_global_points(bm, np.array([centre, start, centre + axis])), dtype=float)
    radius = float(np.linalg.norm(x - c))
    return geo_cu.Circle(Axis2Placement3D(Point(*c), Direction(*(z - c)), Direction(*((x - c) / radius))), radius)


def sweep_curves(bm) -> list[TrimmedCurve]:
    """The straight legs and arcs of a swept beam's path, in order, where the model has them."""
    from ada.api.transforms import to_global_points
    from ada.geom.sweep_frames import arc_center_normal, directrix_segments

    out = []
    for seg in directrix_segments(bm.directrix):
        ends = np.array([[float(c) for c in list(p)[:3]] for p in (seg.start, seg.end)])
        placed = np.asarray(to_global_points(bm, ends), dtype=float)
        length = float(np.linalg.norm(placed[1] - placed[0]))
        if isinstance(seg, geo_cu.ArcLine):
            centre, axis, _, angle = arc_center_normal(seg.start, seg.midpoint, seg.end)
            out.append(TrimmedCurve(_circle(bm, centre, ends[0], axis), *placed, 0.0, angle))
        elif length > _ON_CURVE:
            line = geo_cu.Line(Point(*placed[0]), Direction(*((placed[1] - placed[0]) / length)))
            out.append(TrimmedCurve(line, *placed, 0.0, length))
    return out


def beam_curves(part) -> list[tuple]:
    """Each curved beam whose axis is known, with it: once for every leg of a swept beam."""
    from ada.api.beams import BeamSweep

    found = [(bm, sweep_curves(bm) if isinstance(bm, BeamSweep) else [beam_curve(bm)]) for bm in curved_beams(part)]
    return [(bm, curve) for bm, curves in found for curve in curves if curve is not None]


def add_free_arcs(sw: SatWriter, weld: TopologyWeld, arcs: list[tuple], axes: list) -> int:
    """Give each curved beam without an edge its own, in wires, and record beam -> edges.

    ``arcs`` are the :func:`beam_curves`, ``axes`` are the straight beams' axes: their ends, and where they cross a curve, part it.
    """
    from ada.api.beams import BeamSweep

    todo = [(bm, curve) for bm, curve in arcs if bm.guid not in sw.edge_map]
    if not todo:
        return 0
    lines = [
        TrimmedCurve(geo_cu.Line(Point(*a), Direction(*b)), *(np.asarray(p, float) for p in (a, b))) for a, b in axes
    ]
    lines = [c for c in lines if np.linalg.norm(c.end - c.start) > _ON_CURVE]
    others = [c for _, c in todo] + lines
    boxes = np.array([_box(c) for c in others])
    points = [*weld.corners(), *(p for c in others for p in (c.start, c.end))]
    points = np.array([[float(x) for x in p] for p in points], dtype=float)

    edges: list[se.Edge] = []
    for i, (bm, curve) in enumerate(todo):
        lo, hi = boxes[i]
        near = points[np.all((points >= lo) & (points <= hi), axis=1)]
        ends = np.array([curve.start, curve.end])
        near = near[np.linalg.norm(near[:, None] - ends, axis=2).min(axis=1) > _ON_CURVE]
        cuts = list(ends)
        if len(near):
            along, off = curve.locate(near)
            cuts += list(near[(off <= _ON_CURVE) & (along > 0.0) & (along < 1.0)])
        for k in np.flatnonzero(np.all((boxes[:, 0] <= hi) & (boxes[:, 1] >= lo), axis=1)):
            if k != i:
                cuts += curve_crossings(curve, others[k], _ON_CURVE)
        names = []
        for piece in _pieces(curve, np.array(cuts)):
            edge, is_new = _edge_of(sw, weld, piece)
            if is_new:
                edges.append(edge)
            if edge.attrib_name is None:
                edge.attrib_name = se.StringAttribName(sw.id_generator.next_id(), f"EDGE{sw.edge_name_id:08d}", edge)
                sw.edge_name_id += 1
                sw.add_entity(edge.attrib_name)
            names.append(edge.attrib_name.name)
        sw.edge_map.setdefault(bm.guid, []).extend(names)
        if isinstance(bm, BeamSweep):
            sw.leg_edges.setdefault(bm.guid, []).append(((curve.start, curve.end), names))
    for entity in wires_of(edges, sw):
        sw.add_entity(entity)
    return len(todo)


def _box(c: TrimmedCurve) -> np.ndarray:
    trim = (None, None) if c.t0 is None else sorted((c.t0, c.t1))
    around = np.asarray(edge_box_points(c.curve, c.start, c.end, *trim), dtype=float)
    return np.array([around.min(axis=0) - _ON_CURVE, around.max(axis=0) + _ON_CURVE])


def _pieces(curve: TrimmedCurve, cuts: np.ndarray) -> list[TrimmedCurve]:
    """``curve`` parted at ``cuts``, points on it of which the first two are its ends."""
    along = np.array([0.0, 1.0])
    if len(cuts) > 2:
        along = np.concatenate([along, curve.locate(cuts[2:])[0]])
    length = float(np.linalg.norm(np.diff(curve.points(np.linspace(0.0, 1.0, CURVE_POINTS)), axis=0), axis=1).sum())
    least = 2 * _ON_CURVE / length
    stops = [0]
    for i in np.argsort(along, kind="stable"):
        if along[i] - along[stops[-1]] > least and 1.0 - along[i] > least:
            stops.append(i)
    stops.append(1)
    at = [float(curve.t0 + a * (curve.t1 - curve.t0)) for a in along]
    return [TrimmedCurve(curve.curve, cuts[a], cuts[b], at[a], at[b]) for a, b in zip(stops, stops[1:])]


def _edge_of(sw: SatWriter, weld: TopologyWeld, piece: TrimmedCurve) -> tuple[se.Edge, bool]:
    from ada.cadit.sat.write.write_curved_plate import _curve_entity

    ids = sw.id_generator
    key = weld.edge_key(piece.start, piece.end, piece.curve)
    shared = weld.shared_edge(key, piece, keep_range=False)
    if shared is not None:
        return shared[0], False
    curve = _curve_entity(ids, piece.curve, piece.t0, piece.t1)
    ends = [weld.vertex_at(p) for p in (piece.start, piece.end)]
    pts = [ada.Point(*p) for p in (piece.start, piece.end)]
    edge = se.Edge(ids.next_id(), *ends, None, curve, *pts, t_start=piece.t0, t_end=piece.t1)
    around = np.asarray(edge_box_points(piece.curve, piece.start, piece.end, piece.t0, piece.t1), dtype=float)
    edge.box = [float(x) for x in (*around.min(axis=0), *around.max(axis=0))]
    weld.add_edge(key, edge, curve, piece)
    for vertex in ends:
        if vertex.edge is None:
            vertex.edge = edge
    return edge, True


def wires_of(edges: list[se.Edge], sw: SatWriter) -> list[se.SATEntity]:
    """A wire for every connected set of ``edges``, and their coedges.

    ``next`` of a wire's coedge is the following one about its end vertex and ``prev`` about its start
    vertex, a ring at every vertex, so that a wire with branches can be walked.
    """
    at_vertex: dict[int, list[se.Edge]] = {}
    for edge in edges:
        for vertex in (edge.vertex_start, edge.vertex_end):
            at_vertex.setdefault(id(vertex), []).append(edge)
    ids, out, done = sw.id_generator, [], set()
    for first in edges:
        if id(first) in done:
            continue
        group, todo = [], [first]
        done.add(id(first))
        while todo:
            edge = todo.pop()
            group.append(edge)
            for vertex in (edge.vertex_start, edge.vertex_end):
                for other in at_vertex[id(vertex)]:
                    if id(other) not in done:
                        done.add(id(other))
                        todo.append(other)
        boxes = np.array([edge.box for edge in group], dtype=float)
        box = make_ints_if_possible([*boxes[:, :3].min(axis=0), *boxes[:, 3:].max(axis=0)])
        wire = se.Wire(ids.next_id(), None, sw.shell, box)
        fans: dict[int, list[tuple[se.CoEdge, bool]]] = {}
        for edge in group:
            coedge = se.CoEdge(ids.next_id(), None, None, edge, wire, "forward")
            edge.coedge = coedge
            out.append(coedge)
            fans.setdefault(id(edge.vertex_start), []).append((coedge, False))
            fans.setdefault(id(edge.vertex_end), []).append((coedge, True))
        for fan in fans.values():
            for i, (coedge, at_end) in enumerate(fan):
                around = fan[(i + 1) % len(fan)][0]
                if at_end:
                    coedge.next_coedge = around
                else:
                    coedge.prev_coedge = around
        wire.coedge = group[0].coedge
        out.append(wire)
    return out
