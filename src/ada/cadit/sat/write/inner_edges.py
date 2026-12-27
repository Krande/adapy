"""Give a face the edges other plates have inside it.

A plate that stands on the middle of another meets it on a line that bounds the standing plate only.
Left at that, the other face knows nothing of the line: GeniE meshes the two without a common node
between them, no load passes, and its geometry check still says the body is good. In GeniE's own
bodies the line is an edge of both faces. The face it lies in runs it there and back: in a loop of
its own, or, where the line starts on the face's border, as part of the loop there.

The faces themselves are made by ``CadBackend.add_lines_to_face``, a B-spline face with the line in
the surface's own parameters. What it cannot be done to is reported, for the caller to name.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import TYPE_CHECKING

import numpy as np

from ada.cad import active_backend
from ada.cad.lines_on_face import (
    CURVE_POINTS,
    add_lines_to_face,
    is_line,
    segments_of,
    surface_map,
)
from ada.cadit.sat.write.split_edges import ON_EDGE_TOL, split_edges_at_corners
from ada.config import logger
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.bspline_surface import SplineMap
from ada.geom.inner_edges import (
    HalfEdge,
    LoopsNotFound,
    SurfaceMap,
    angle_about,
    curve_of,
    surrounds,
    trace_loops,
)
from ada.geom.points import Point
from ada.geom.trimmed_curve import TrimmedCurve

if TYPE_CHECKING:
    from ada.cad import PlanarImprint

#: How far an edge may lie off a B-spline surface and still be on it: surfaces are fits.
_ON_SPLINE_TOL = 1e-4
#: Where along an edge it is asked whether the edge lies on a surface.
_SAMPLED_AT = np.array([0.0, 0.2, 0.5, 0.7, 1.0])


# --- flat plates alone ------------------------------------------------------------------------------


def add_inner_edges_to_imprint(imprint: PlanarImprint, tol: float = 1e-5) -> PlanarImprint:
    """``imprint`` with every edge that lies inside a face in that face's loops.

    The imprint has split the edges where they meet, so each lies in a face altogether or not at
    all, and one that would cut a face has cut it. A beam's axis inside a plate is such an edge too,
    and stops being a free one.
    """
    if not imprint.edges:
        return imprint
    V = np.asarray(imprint.vertices, dtype=float)
    ends = np.array([(e.start, e.end) for e in imprint.edges], dtype=int)
    P, Q = V[ends[:, 0]], V[ends[:, 1]]
    lo, hi = np.minimum(P, Q), np.maximum(P, Q)

    faces, bound = [], set()
    for f in imprint.faces:
        faces.append(f)
        loops = [loop for loop in f.loops if loop]
        if not loops:
            continue
        own = np.array(sorted({e for loop in loops for e, _ in loop}), dtype=int)
        near = np.all((lo >= lo[own].min(axis=0) - tol) & (hi <= hi[own].max(axis=0) + tol), axis=1)
        near[own] = False
        idx = np.flatnonzero(near)
        if len(idx) == 0:
            continue
        surface = SurfaceMap(_plane_of(f))
        idx = idx[(surface.off(P[idx]) <= tol) & (surface.off(Q[idx]) <= tol)]
        if len(idx) == 0:
            continue
        border = surface.flat(np.stack([P[own], Q[own]], axis=1))
        middles = surface.flat(0.5 * (P[idx] + Q[idx]))
        inner = [int(i) for i, m in zip(idx, middles) if surrounds(border - m)]
        if not inner:
            continue
        sides = [side for loop in loops for side in loop] + [(i, fw) for i in inner for fw in (True, False)]
        halves = []
        for i, fw in sides:
            a, b = ends[i] if fw else ends[i][::-1]
            leaves = angle_about(surface.z, V[b] - V[a])
            halves.append(HalfEdge(i, fw, int(a), int(b), leaves, leaves + np.pi))
        try:
            traced = trace_loops(halves)
        except LoopsNotFound:
            continue
        outer = next(k for k, loop in enumerate(traced) if any((h.edge, h.forward) == loops[0][0] for h in loop))
        traced.insert(0, traced.pop(outer))
        faces[-1] = replace(f, loops=[[(h.edge, h.forward) for h in loop] for loop in traced])
        bound.update(inner)
    if not bound:
        return imprint
    return replace(imprint, faces=faces, free_edges=[i for i in imprint.free_edges if i not in bound])


def _plane_of(f) -> geo_su.Plane:
    return geo_su.Plane(geo_su.Axis2Placement3D(f.origin, f.normal, f.ref_direction))


# --- faces welded by position -----------------------------------------------------------------------


class _Edges:
    """Every edge of a set of faces once, however many run it, with the faces that do."""

    def __init__(self, faces: list):
        self.oriented: list[geo_cu.OrientedEdge] = []
        self.lone = {i for i, face in enumerate(faces) if isinstance(face, LoneLine)}
        self.curves: list = []
        self.faces: list[set[int]] = []
        self.of_face: list[list[list[int]]] = []  # per face, per bound: its edges, in order
        index: dict[tuple, int] = {}
        middles, boxes = [], []
        for i, face in enumerate(faces):
            bounds = []
            for fb in face.bounds if face is not None else ():
                loop = []
                for oe in getattr(fb.bound, "edge_list", None) or []:
                    curve = curve_of(oe)
                    if curve is None:
                        loop.append(-1)
                        continue
                    pts = curve.points([0.0, 0.5, 1.0] if is_line(curve) else np.linspace(0.0, 1.0, CURVE_POINTS))
                    middle = pts[len(pts) // 2]
                    ka, kb = (tuple(np.round(p, 5) + 0.0) for p in (curve.start, curve.end))
                    key = (min(ka, kb), max(ka, kb), tuple(np.round(middle, 4) + 0.0))
                    k = index.setdefault(key, len(self.oriented))
                    if k == len(self.oriented):
                        self.oriented.append(oe)
                        self.curves.append(curve)
                        self.faces.append(set())
                        middles.append(middle)
                        # between its points a curve bulges out by less than they bend there
                        bulge = np.abs(np.diff(pts, 2, axis=0)).max(axis=0) if not is_line(curve) else 0.0
                        boxes.append((pts.min(axis=0) - bulge, pts.max(axis=0) + bulge))
                    self.faces[k].add(i)
                    loop.append(k)
                bounds.append(loop)
            self.of_face.append(bounds)
        self.middles = np.array(middles, dtype=float).reshape(-1, 3)
        self.is_line = np.array([is_line(c) for c in self.curves], dtype=bool)
        self.ends = np.array([(c.start, c.end) for c in self.curves], dtype=float).reshape(-1, 2, 3)
        a, b = self.ends[:, 0, None], self.ends[:, 1, None]
        self.samples = a + _SAMPLED_AT[:, None] * (b - a)
        for k in np.flatnonzero(~self.is_line):
            self.samples[k] = self.curves[k].points(_SAMPLED_AT)
        self.lo = np.array([b[0] for b in boxes], dtype=float).reshape(-1, 3)
        self.hi = np.array([b[1] for b in boxes], dtype=float).reshape(-1, 3)


@dataclass
class LoneLine:
    """A line that bounds no plate and may lie in one: the axis of a beam. Stands among the faces."""

    bounds: list

    @classmethod
    def along(cls, c: TrimmedCurve) -> LoneLine:
        start, end = Point(*c.start), Point(*c.end)
        edge = geo_cu.OrientedEdge(start, end, geo_cu.EdgeCurve(start, end, c.curve, True), True, None, c.t0, c.t1)
        return cls([geo_su.FaceBound(geo_cu.EdgeLoop([edge]), True)])


def add_inner_edges(
    faces: list, extra_points=(), tol: float = ON_EDGE_TOL, lines: list[LoneLine] = ()
) -> tuple[list[list], dict[int, set[int]]]:
    """The faces each of ``faces`` becomes with the edges others have inside it, and what is left.

    Edges are split first, at each other's corners, at ``extra_points`` and where they cross. An
    edge from border to border parts the face in two. The second value holds, for each face that
    could not take an edge inside it, the faces that edge is of. ``None`` entries stay ``[None]``.
    ``lines`` are taken up like the edges of the others; one that is left counts as a face after ``faces``.
    """
    n_faces, faces = len(faces), [*faces, *lines]
    faces = split_edges_at_corners(faces, extra_points, tol)
    edges = _Edges(faces)
    maps = [_map_of(face) for face in faces]
    near = [_near(i, face, maps, edges, tol, in_part=True) for i, face in enumerate(faces)]
    crossings = _crossings(maps, near, edges, tol)
    if crossings:
        faces = split_edges_at_corners(faces, crossings, tol)
        edges = _Edges(faces)
    near = [
        _near(i, face, maps, edges, tol) if crossings or isinstance(maps[i], SplineMap) else near[i]
        for i, face in enumerate(faces)
    ]

    backend = active_backend() if any(isinstance(m, SplineMap) for m in maps) else None
    out: list[list] = [[face] for face in faces]
    left: dict[int, set[int]] = {}
    for i, face in enumerate(faces):
        inner = _edges_inside(i, near[i], maps[i], edges, tol)
        if not inner:
            continue
        lines = [edges.oriented[k] for k in inner]
        try:
            if isinstance(maps[i], SplineMap):
                out[i] = backend.add_lines_to_face(face, lines, tol).parts
            else:
                out[i] = add_lines_to_face(face, lines, tol, maps[i]).parts
        except (LoopsNotFound, NotImplementedError) as e:
            logger.debug(f"sat-write: a face without the lines inside it: {e}")
            left[i] = {j for k in inner for j in edges.faces[k]}
    if lines:
        out = [_with_points(i, parts, maps[i], edges, n_faces, tol) for i, parts in enumerate(out[:n_faces])]
    return out[:n_faces], left


def _with_points(i: int, parts: list, surface, edges: _Edges, n_faces: int, tol: float) -> list:
    """The parts of face ``i``, each with a loop of one vertex wherever a lone line meets it inside."""
    own = sorted({k for loop in edges.of_face[i] for k in loop})
    if surface is None or not own or own[0] < 0:
        return parts
    lo, hi = _box_of(parts[0].face_surface, surface, own, edges)
    lone = np.array([k for bounds in edges.of_face[n_faces:] for loop in bounds for k in loop], dtype=int)
    lone = lone[np.all((edges.lo[lone] <= hi + tol) & (edges.hi[lone] >= lo - tol), axis=1)]
    on = _on_tol(surface, tol)
    points = [p for k in lone for p in _meets(edges.curves[k], surface, on)]
    if not points:
        return parts
    _, first = np.unique(np.round(points, 4) + 0.0, axis=0, return_index=True)
    points = np.array(points)[np.sort(first)]
    out = []
    for part in parts:
        curves = [curve_of(oe) for fb in part.bounds for oe in fb.bound.edge_list]
        inside = points[surface.encloses_each(np.concatenate([segments_of(c) for c in curves]), points)]
        loops = [
            geo_su.FaceBound(geo_cu.VertexLoop(Point(*p)), True)
            for p in inside
            if not any(_is_on(c, p, 10 * on) for c in curves)
        ]
        out.append(replace(part, bounds=[*part.bounds, *loops]) if loops else part)
    return out


def _meets(curve: TrimmedCurve, surface, tol: float) -> list[np.ndarray]:
    """Where a line meets a surface it does not lie on."""

    def off(at):
        return surface.off(curve.points(at))

    at = np.linspace(0.0, 1.0, CURVE_POINTS)
    gap = off(at)
    if np.count_nonzero(gap <= tol) > 2:
        return []
    out = [p for p, g in ((curve.start, gap[0]), (curve.end, gap[-1])) if g <= tol]
    low = 1 + np.flatnonzero((gap[1:-1] <= gap[:-2]) & (gap[1:-1] <= gap[2:]))
    # a crossing between the end and the sample beside it
    lo, hi = np.concatenate([at[low - 1], at[[0, -2]]]), np.concatenate([at[low + 1], at[[1, -1]]])
    for _ in range(60):
        m0, m1 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        nearer = off(m0) <= off(m1)
        lo, hi = np.where(nearer, lo, m0), np.where(nearer, m1, hi)
    pts = curve.points(0.5 * (lo + hi))
    ends = np.array([curve.start, curve.end])
    clear = np.linalg.norm(pts[:, None] - ends[None], axis=2).min(axis=1) > 10 * tol
    return out + list(pts[(surface.off(pts) <= tol) & clear])


def _is_on(curve: TrimmedCurve, p: np.ndarray, tol: float) -> bool:
    along, gap = curve.locate(p[None])
    ends = min(np.linalg.norm(p - curve.start), np.linalg.norm(p - curve.end))
    return bool(ends <= tol or (gap[0] <= tol and 0.0 <= along[0] <= 1.0))


def _map_of(face) -> SurfaceMap | SplineMap | None:
    surface = getattr(face, "face_surface", None)
    return None if surface is None else surface_map(surface, face.same_sense)


def _on_tol(surface: SurfaceMap | SplineMap, tol: float) -> float:
    return _ON_SPLINE_TOL if isinstance(surface, SplineMap) else tol


def _near(i: int, face, maps: list, edges: _Edges, tol: float, in_part: bool = False) -> np.ndarray:
    """The edges of other faces on the surface of face ``i`` and in its box.

    An edge whose faces all lie on that surface themselves is not among them: those plates lie on
    each other, and none stands on the other. With ``in_part`` an edge that leaves a B-spline surface
    is among them too: the surface ends at a border the edge has yet to be split at.
    """
    own = sorted({k for loop in edges.of_face[i] for k in loop})
    if not own or own[0] < 0 or not hasattr(face, "face_surface"):
        return np.empty(0, dtype=int)
    lo, hi = _box_of(face.face_surface, maps[i], own, edges)
    lo, hi = lo - tol, hi + tol
    idx = np.flatnonzero((edges.lo[:, 0] <= hi[0]) & (edges.hi[:, 0] >= lo[0]))
    for axis in (1, 2):
        idx = idx[(edges.lo[idx, axis] <= hi[axis]) & (edges.hi[idx, axis] >= lo[axis])]
    idx = idx[~np.isin(idx, own)]
    surface = maps[i]
    if len(idx) == 0 or surface is None:
        return idx[:0]
    on = _on_tol(surface, tol)
    if in_part and isinstance(surface, SplineMap):
        pts = np.stack([edges.curves[k].points(np.linspace(0.0, 1.0, CURVE_POINTS)) for k in idx])
        idx = idx[surface.off(pts).min(axis=1) <= on]
    else:
        idx = idx[surface.off(edges.samples[idx]).max(axis=1) <= on]
    lies_on: dict[int, bool] = {}
    lone = edges.lone
    for j in {j for k in idx for j in edges.faces[k]}:
        if j in lone:
            lies_on[j] = False
            continue
        its = sorted({k for loop in edges.of_face[j] for k in loop if k >= 0})
        lies_on[j] = bool(surface.off(edges.samples[its]).max() <= 10 * on)
    return np.array([k for k in idx if not all(lies_on[j] for j in edges.faces[k])], dtype=int)


def _box_of(surface, unrolled: SurfaceMap | None, own: list[int], edges: _Edges) -> tuple[np.ndarray, np.ndarray]:
    """A box round a face. A curved one can reach outside the box of its border."""
    if unrolled is not None and unrolled.radius is not None:
        along = (edges.samples[own] - unrolled.origin) @ unrolled.z
        ends = unrolled.origin + np.array([[along.min()], [along.max()]]) * unrolled.z
        out = unrolled.radius * np.sqrt(np.maximum(1.0 - unrolled.z**2, 0.0))
        return ends.min(axis=0) - out, ends.max(axis=0) + out
    lo, hi = edges.lo[own].min(axis=0), edges.hi[own].max(axis=0)
    if hasattr(surface, "control_points_list"):
        poles = np.array([[float(c) for c in list(p)[:3]] for row in surface.control_points_list for p in row])
        return np.minimum(lo, poles.min(axis=0)), np.maximum(hi, poles.max(axis=0))
    return lo, hi


def _edges_inside(i: int, idx: np.ndarray, surface: SurfaceMap | SplineMap | None, edges: _Edges, tol: float) -> list:
    if len(idx) == 0 or surface is None:
        return []
    own = sorted({k for loop in edges.of_face[i] for k in loop})
    border = np.concatenate([segments_of(edges.curves[k]) for k in own])
    on = tol if isinstance(surface, SurfaceMap) else 10 * _ON_SPLINE_TOL
    inside = idx[surface.encloses_each(border, edges.middles[idx])]
    return [int(k) for k in inside if not _on_border(edges.middles[k], own, edges, on)]


def _on_border(p: np.ndarray, own: list[int], edges: _Edges, tol: float) -> bool:
    for k in own:
        if np.all((p >= edges.lo[k] - tol) & (p <= edges.hi[k] + tol)):
            along, gap = edges.curves[k].locate(p[None])
            if gap[0] <= tol and -1e-9 <= along[0] <= 1.0 + 1e-9:
                return True
    return False


def _crossings(maps: list, near: list[np.ndarray], edges: _Edges, tol: float) -> list:
    """Where edges cross on a face, both of them partway: no corner is there to split them at."""
    pairs: set[tuple[int, int]] = set()
    for i, on in enumerate(near):
        if maps[i] is None or len(on) == 0:
            continue
        everything = np.concatenate([sorted({k for loop in edges.of_face[i] for k in loop}), on]).astype(int)
        lo, hi = edges.lo[everything] - tol, edges.hi[everything] + tol
        for k in on:
            others = everything[np.all((edges.lo[k] <= hi) & (edges.hi[k] >= lo), axis=1)]
            pairs.update((int(min(k, other)), int(max(k, other))) for other in others if other != k)
    for k in (k for i in edges.lone for loop in edges.of_face[i] for k in loop):
        meet = np.all((edges.lo[k] - tol <= edges.hi) & (edges.hi[k] + tol >= edges.lo), axis=1)
        pairs.update((int(min(k, other)), int(max(k, other))) for other in np.flatnonzero(meet) if other != k)
    if not pairs:
        return []
    both = np.array(sorted(pairs), dtype=int)
    straight = edges.is_line[both].all(axis=1)
    found = _cross_lines(edges.ends[both[straight, 0]], edges.ends[both[straight, 1]], tol)
    for k, other in both[~straight]:
        found += curve_crossings(edges.curves[k], edges.curves[other], tol)
    return found


def _cross_lines(a: np.ndarray, b: np.ndarray, tol: float) -> list[np.ndarray]:
    """The points pairs of straight edges cross at, away from the ends of both."""
    da, db, w = a[:, 1] - a[:, 0], b[:, 1] - b[:, 0], b[:, 0] - a[:, 0]
    aa, ab, bb, aw, bw = (np.einsum("ni,ni->n", p, q) for p, q in ((da, da), (da, db), (db, db), (da, w), (db, w)))
    det = aa * bb - ab * ab
    ok = det > 1e-12 * aa * bb  # not parallel
    a, b, da, db = a[ok], b[ok], da[ok], db[ok]
    s, t = ((bb * aw - ab * bw)[ok] / det[ok], (ab * aw - aa * bw)[ok] / det[ok])
    p, q = a[:, 0] + s[:, None] * da, b[:, 0] + t[:, None] * db
    clear = np.linalg.norm(p[:, None] - np.concatenate([a, b], axis=1), axis=2).min(axis=1) > tol
    meet = (np.linalg.norm(p - q, axis=1) <= tol) & (s > 0) & (s < 1) & (t > 0) & (t < 1) & clear
    return list(p[meet])


def curve_crossings(a, b, tol: float) -> list[np.ndarray]:
    """The points two edges cross at, not both straight, away from the ends of both."""
    if is_line(a):
        a, b = b, a
    grid = np.linspace(0.0, 1.0, CURVE_POINTS)
    gap = _gap(a, b, grid)
    lowest = [n for n in range(1, len(grid) - 1) if gap[n] <= gap[n - 1] and gap[n] <= gap[n + 1]]
    if not lowest or np.count_nonzero(gap <= tol) > 2:  # apart, or one runs along the other
        return []
    lo, hi = grid[np.array(lowest) - 1], grid[np.array(lowest) + 1]
    for _ in range(60):
        m0, m1 = lo + (hi - lo) / 3, hi - (hi - lo) / 3
        nearer = _gap(a, b, m0) <= _gap(a, b, m1)
        lo, hi = np.where(nearer, lo, m0), np.where(nearer, m1, hi)
    at = 0.5 * (lo + hi)
    pts = a.points(at)
    along, gap = b.locate(pts)
    ends = np.array([a.start, a.end, b.start, b.end])
    clear = np.linalg.norm(pts[:, None] - ends[None], axis=2).min(axis=1) > tol
    ok = (gap <= tol) & (at > 0.0) & (at < 1.0) & (along > 0.0) & (along < 1.0) & clear
    return list(pts[ok])


def _gap(a, b, at: np.ndarray) -> np.ndarray:
    pts = a.points(at)
    along, gap = b.locate(pts)
    past = (along < 0.0) | (along > 1.0)
    if past.any():
        ends = np.linalg.norm(pts[:, None] - np.array([b.start, b.end])[None], axis=2).min(axis=1)
        gap = np.where(past, ends, gap)
    return gap
