"""A face with the lines other plates meet it on as edges of its own (``CadBackend.add_lines_to_face``).

A line that ends inside a face does not cut it, so the kernels' split of a face along curves gives
nothing back for it. What is wanted is the face with the line as an inner edge: run there and back,
in a loop of its own or as part of the loop it starts from. That is geometry on the face's surface
and needs no kernel, so the backends share this one and cannot drift apart on it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.bspline_surface import SplineMap
from ada.geom.direction import Direction
from ada.geom.inner_edges import (
    HalfEdge,
    LoopsNotFound,
    SurfaceMap,
    angle_about,
    curve_of,
    is_there_and_back,
    run_back,
    trace_loops,
)
from ada.geom.points import Point

#: Points along a curved edge that stand for it where an area or a side is asked for.
CURVE_POINTS = 33


@dataclass
class FaceWithLines:
    """The parts a face became, and per part, per bound and per edge the line it is, or None."""

    parts: list[geo_su.AdvancedFace]
    lines: list[list[list[int | None]]]


def surface_map(surface, same_sense: bool = True) -> SurfaceMap | SplineMap | None:
    """The surface laid out flat, or None for one this has no form for. On a closed B-spline surface it
    tells what lies on it, and no more: a loop over the seam is not laid out right."""
    if isinstance(surface, (geo_su.Plane, geo_su.CylindricalSurface)):
        return SurfaceMap(surface, same_sense)
    if isinstance(surface, geo_su.BSplineSurfaceWithKnots):
        try:
            return SplineMap(surface, same_sense)
        except ValueError:
            return None
    return None


def is_line(curve) -> bool:
    return isinstance(curve.curve, geo_cu.Line)


def segments_of(curve) -> np.ndarray:
    pts = curve.points([0.0, 1.0] if is_line(curve) else np.linspace(0.0, 1.0, CURVE_POINTS))
    return np.stack([pts[:-1], pts[1:]], axis=1)


def add_lines_to_face(face, lines: list, tol: float = 1e-5, surface=None) -> FaceWithLines:
    """``face`` with ``lines`` (OrientedEdges that lie inside it) as edges of its loops.

    The lines end at each other's ends, at corners of the face or free, and cross nowhere else.
    Lines that lead from border to border part the face, and each part comes back on its own. On a
    B-spline surface every line has its pcurve. Raises :class:`~ada.geom.inner_edges.LoopsNotFound`,
    saying why, for a face this cannot be done to.
    """
    surface = surface or surface_map(face.face_surface, face.same_sense)
    if surface is None:
        raise LoopsNotFound(f"no lines on a {type(face.face_surface).__name__}")
    if getattr(face.face_surface, "u_closed", False) or getattr(face.face_surface, "v_closed", False):
        raise LoopsNotFound("no lines on a closed B-spline surface")
    on_spline = isinstance(surface, SplineMap)
    corners: list[np.ndarray] = []
    normals: list[np.ndarray] = []

    def corner(p: np.ndarray) -> int:
        for n, q in enumerate(corners):
            if np.abs(p - q).max() <= tol:
                return n
        corners.append(p)
        normals.append(surface.normal(p))
        return len(corners) - 1

    halves: list[HalfEdge] = []
    runs: dict[int, geo_cu.OrientedEdge] = {}
    line_of: dict[int, int | None] = {}
    curves: list = []
    between: dict[tuple[int, int], list[int]] = {}  # the curves between two corners

    def add(oe, line: int | None) -> None:
        curve = curve_of(oe)
        if curve is None:
            raise LoopsNotFound("an edge on a curve this cannot evaluate")
        a, b = corner(curve.start), corner(curve.end)
        same_ends, middle = between.setdefault((min(a, b), max(a, b)), []), curve.points([0.5])[0]
        k = next((n for n in same_ends if np.abs(curves[n].points([0.5])[0] - middle).max() <= 10 * tol), len(curves))
        if k == len(curves):
            curves.append(curve)
            same_ends.append(k)
        same_way = np.abs(curve.start - curves[k].start).max() <= tol
        step = 0.5 if is_line(curve) else 1e-4
        near_a, near_b = curve.points([step, 1.0 - step])
        leaves, back = angle_about(normals[a], near_a - curve.start), angle_about(normals[b], near_b - curve.end)
        halves.append(HalfEdge(k, bool(same_way), a, b, leaves, back))
        runs[id(halves[-1])] = oe
        line_of[id(halves[-1])] = line

    for fb in face.bounds:
        for oe in fb.bound.edge_list:
            add(oe, None)
    for n, oe in enumerate(lines):
        oe = _on_spline(oe, surface) if on_spline else replace(oe, pcurve=None)
        add(oe, n)
        add(_back(oe), n)
    first = halves[0]
    loops = trace_loops(halves)

    def segments(loop) -> np.ndarray:
        return np.concatenate(
            [segments_of(curves[h.edge]) if h.forward else segments_of(curves[h.edge])[::-1, ::-1] for h in loop]
        )

    empty = [loop for loop in loops if is_there_and_back(loop)]
    real = [loop for loop in loops if not is_there_and_back(loop)]
    areas = [surface.area(segments(loop)) for loop in real]
    if None in areas:  # a loop round the cylinder: no telling which side of it is which
        if len(real) != len(face.bounds):
            raise LoopsNotFound("the edges part a face that goes round its cylinder")
        outers = [next(loop for loop in real if any(h is first for h in loop))]
    else:
        outers = [loop for loop, area in zip(real, areas) if area > 0.0]
    if not outers:
        raise LoopsNotFound("no loop goes round the face")
    others = [loop for loop in (*real, *empty) if not any(loop is outer for outer in outers)]

    within: list[list] = [[] for _ in outers]
    if len(outers) == 1:
        within = [others]
    else:
        sized = sorted((surface.area(segments(outer)), n) for n, outer in enumerate(outers))
        for loop in others:
            p = curves[loop[0].edge].points([0.5])[0]
            home = next((n for _, n in sized if surface.encloses(segments(outers[n]), p)), None)
            if home is None:
                raise LoopsNotFound("a loop lies in none of the parts")
            within[home].append(loop)

    out = FaceWithLines([], [])
    for outer, inside in zip(outers, within):
        bounds = [
            geo_su.FaceBound(bound=geo_cu.EdgeLoop([runs[id(h)] for h in loop]), orientation=True)
            for loop in (outer, *inside)
        ]
        out.parts.append(replace(face, bounds=bounds))
        out.lines.append([[line_of[id(h)] for h in loop] for loop in (outer, *inside)])
    return out


def _on_spline(oe: geo_cu.OrientedEdge, surface: SplineMap) -> geo_cu.OrientedEdge:
    """The edge with its pcurve, over the range of its curve. A line without a range gets its length."""
    if oe.t_start is None or oe.t_end is None:
        a, b = (np.asarray(p, dtype=float) for p in (oe.start, oe.end))
        length = float(np.linalg.norm(b - a))
        curve = oe.edge_element.edge_geometry
        if not isinstance(curve, geo_cu.Line):
            raise LoopsNotFound(f"a {type(curve).__name__} edge without its range")
        line = geo_cu.Line(Point(*a), Direction(*((b - a) / length)))
        oe = geo_cu.OrientedEdge(oe.start, oe.end, geo_cu.EdgeCurve(oe.start, oe.end, line, True), True)
        oe.t_start, oe.t_end = 0.0, length
    forward = oe.t_start < oe.t_end
    lo, hi = sorted((oe.t_start, oe.t_end))
    curve = curve_of(oe)
    pcurve = surface.pcurve(lambda s: curve.points(s if forward else 1.0 - s), lo, hi)
    if pcurve is None:
        raise LoopsNotFound("a line whose pcurve cannot be fitted")
    return replace(oe, pcurve=pcurve if forward else replace(pcurve, same_sense=False))


def _back(oe: geo_cu.OrientedEdge) -> geo_cu.OrientedEdge:
    """The edge run back. Its pcurve is the same one, recorded the other way: see ``curved_imprint._run``."""
    other = run_back(oe)
    return (
        other if oe.pcurve is None else replace(other, pcurve=replace(oe.pcurve, same_sense=not oe.pcurve.same_sense))
    )
