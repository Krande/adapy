from __future__ import annotations

from collections import defaultdict
from dataclasses import replace
from typing import TYPE_CHECKING, Callable

import numpy as np

import ada
from ada.cad.lines_on_face import surface_map
from ada.cadit.sat.utils import make_ints_if_possible
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.nearest_key import NearestKeyIndex, nearest_key_in
from ada.config import logger
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.curve_box import edge_box_points
from ada.geom.inner_edges import SurfaceMap, curve_of
from ada.geom.trimmed_curve import TrimmedCurve

if TYPE_CHECKING:
    from ada.api.plates import PlateCurved
    from ada.cadit.sat.write.writer import SatWriter


class UnsupportedCurvedFace(NotImplementedError):
    """The face uses geometry this writer cannot author yet.

    Raised rather than approximated: a curved plate silently degraded to
    something else is worse than one the caller can log and fall back on.
    """


def _vkey(p, nd: int) -> tuple:
    return tuple(round(float(c), nd) for c in p)


def _curve_key(curve, nd: int) -> tuple:
    """A fingerprint that tells two curves between the same points apart.

    Position alone is not enough to call two edges the same edge: two faces can
    meet at a pair of vertices and still be bounded by different curves between
    them (two arcs of a circle, most obviously).
    """
    if isinstance(curve, geo_cu.Line):
        return ("line",)
    if isinstance(curve, geo_cu.Circle):
        return (
            "circle",
            round(float(curve.radius), nd),
            _vkey(curve.position.location, nd),
            _vkey(curve.position.axis, nd),
        )
    if isinstance(curve, geo_cu.Ellipse):
        return (
            "ellipse",
            round(float(curve.semi_axis1), nd),
            round(float(curve.semi_axis2), nd),
            _vkey(curve.position.location, nd),
            _vkey(curve.position.axis, nd),
        )
    if isinstance(curve, geo_cu.BSplineCurveWithKnots):
        return ("bspline", curve.degree, tuple(_vkey(p, nd) for p in curve.control_points_list))
    return ("?", type(curve).__name__, id(curve))


#: How far two curves between the same corners may part and still be one edge.
_SAME_CURVE_TOL = 2e-5
#: Where two such curves are compared. Uneven, so that it also tells how their parameters relate.
_COMPARE_AT = np.array([0.2, 0.45, 0.8])


class TopologyWeld:
    """The vertices and edges shared by every curved face in the body.

    A face built in isolation mints its own vertex at each corner, so two faces
    meeting along an edge leave two coincident vertices and two coincident
    edges in the same shell — which ACIS rejects as "duplicate vertex", once per
    pair. Genie's own export shares them: 6159 vertices and 11627 edges for the
    5470 faces where one-face-at-a-time produces 23186 of each.

    The sharing is recoverable from what the reader hands over — welding by
    position and curve gives 6111 vertices and 11573 edges, the difference being
    the faces the reader could not convert. Faces are keyed on rounded
    coordinates: two faces carry the same corner through separate reads and need
    not agree in the last bit. 1e-5 m (0.01 mm) — measured against the imported
    ground truth, 811 of a hull's shared corners disagree between 1e-7 and 1e-5
    through separate reads, so the old 1e-7 key split them into duplicate
    vertices; 0.01 mm still sits far below any real vertex spacing.
    """

    def __init__(self, id_gen, nd: int = 5):
        self.id_gen = id_gen
        self.nd = nd
        self.entities: list[se.SATEntity] = []
        self._vertices: dict[tuple, se.Vertex] = {}
        self._edges: dict[tuple, se.Edge] = {}
        # the two corners -> the edges between them, with the curve each was built on
        self._between: dict[frozenset, list[tuple[se.Edge, tuple, TrimmedCurve | None]]] = defaultdict(list)
        # edge -> the coedges lying on it, with a vector pointing from the edge
        # into each one's face (for the radial ordering ACIS wants)
        self.coedges_on_edge: dict[int, list[tuple[se.CoEdge, np.ndarray]]] = defaultdict(list)
        # vertex-key -> axis-candidate edges incident to it, built lazily for the
        # beam-edge naming walk (see find_axis_edges_on). Valid only once no more
        # edges are added, which is the case by the time beams are named.
        self._straight_adj: dict[tuple, list[se.Edge]] | None = None
        # vertex-key -> incident curved (ellipse/intcurve) edges, for arc-beam
        # naming (see find_arc_edge). Same lazy-build lifetime as _straight_adj.
        self._curved_adj: dict[tuple, list[se.Edge]] | None = None
        # Coarser rounding for beam-walk connectivity only (not vertex identity):
        # two sub-faces meeting at a bay boundary come from separate reads and
        # their shared corner can disagree at the 6th-7th decimal, which breaks an
        # exact-key chain walk. 1e-5 m (0.01 mm) merges that noise while staying
        # far below any real vertex spacing. Geometry checks still use full precision.
        self._conn_nd: int = 5
        # id(adjacency) -> grid over its keys for _nearest_key's tolerance search
        self._key_indexes: dict[int, NearestKeyIndex] = {}

    def vertex_at(self, p) -> se.Vertex:
        key = _vkey(p, self.nd)
        vertex = self._vertices.get(key)
        if vertex is None:
            sat_point = se.SatPoint(self.id_gen.next_id(), ada.Point(*p))
            vertex = se.Vertex(self.id_gen.next_id(), None, sat_point)
            self._vertices[key] = vertex
            self.entities.extend([sat_point, vertex])
        return vertex

    def corners(self) -> list:
        """Where the vertices built so far are."""
        return [v.point.point for v in self._vertices.values()]

    def edge_key(self, p_lo, p_hi, curve_geom) -> tuple:
        ka, kb = _vkey(p_lo, self.nd), _vkey(p_hi, self.nd)
        return (min(ka, kb), max(ka, kb), _curve_key(curve_geom, self.nd))

    def shared_edge(self, key: tuple, own: TrimmedCurve | None, keep_range: bool) -> tuple[se.Edge, tuple] | None:
        """The edge already built where ``own`` runs, and ``(a, b)``: its parameter is ``a * t + b``.

        Two plates need not state the edge they share alike. One runs it the other way, or a kernel
        has turned a straight edge into a B-spline: the same points under another record. Taken for
        two edges they lie on top of each other and share nothing, so they are compared as curves.
        ``keep_range`` asks for one whose parameter does run linearly with ``own``'s, which a pcurve
        needs to be stated on it.
        """
        for edge, edge_key, trimmed in self._between.get(frozenset(key[:2]), ()):
            if own is None or trimmed is None:
                if edge_key == key:
                    return edge, (1.0, 0.0)
                continue
            ranges = (own.t0, own.t1, trimmed.t0, trimmed.t1)
            if edge_key == key and _same_numbers(ranges[:2], ranges[2:]):
                # the two halves of a circle may each run from 0 to pi, from their own start
                if np.linalg.norm(own.points([0.5]) - trimmed.points([0.5])) <= _SAME_CURVE_TOL:
                    return edge, (1.0, 0.0)
                continue
            if ranges[2:] == (None, None) and isinstance(trimmed.curve, geo_cu.Line):
                # written without a range, which a straight edge has from 0 to its length
                ranges = (*ranges[:2], 0.0, float(np.linalg.norm(trimmed.end - trimmed.start)))
            along, gap = trimmed.locate(own.points(_COMPARE_AT))
            if gap.max() > _SAME_CURVE_TOL or along.min() < 0.0 or along.max() > 1.0:
                continue
            forward = along[0] < along[-1]
            if None in ranges:
                if keep_range:
                    continue
                return edge, (1.0 if forward else -1.0, 0.0)
            t0, t1, e0, e1 = ranges
            if keep_range:
                linear = _COMPARE_AT if forward else 1.0 - _COMPARE_AT
                if np.abs(along - linear).max() > 1e-4:
                    continue
            a = (e1 - e0) / (t1 - t0) * (1.0 if forward else -1.0)
            return edge, (a, (e0 if forward else e1) - a * t0)
        return None

    def add_edge(self, key: tuple, edge: se.Edge, curve: se.SATEntity, trimmed: TrimmedCurve | None = None) -> None:
        self._between[frozenset(key[:2])].append((edge, key, trimmed))
        while key in self._edges:  # the other arc of one circle
            key = (*key, "other")
        self._edges[key] = edge
        self.entities.extend([curve, edge])

    @property
    def n_vertices(self) -> int:
        return len(self._vertices)

    @property
    def n_edges(self) -> int:
        return len(self._edges)

    def _curved_adjacency(self) -> dict[tuple, list[se.Edge]]:
        """Vertex-key -> incident curved edges (ellipse or intcurve), cached.

        A curved beam's arc is authored as an ellipse-curve when the reader read a
        Circle/Ellipse, but as an intcurve-curve when it bounds a spline sub-face —
        the source names both kinds for its curved beams (verified). Straight edges
        are excluded so the arc is not confused with a chord between the same
        corners.
        """
        if self._curved_adj is None:
            adj: dict[tuple, list[se.Edge]] = defaultdict(list)
            for edge in self._edges.values():
                if not isinstance(edge.straight_curve, (se.EllipseCurve, se.IntCurve)):
                    continue
                adj[_vkey(edge.start_pt, self._conn_nd)].append(edge)
                adj[_vkey(edge.end_pt, self._conn_nd)].append(edge)
            self._curved_adj = adj
        return self._curved_adj

    def find_arc_edge(
        self, p1, p2, tol: float = 1e-4, on_axis: Callable[[se.Edge], bool] | None = None
    ) -> se.Edge | None:
        """An already-built curved edge running between ``p1`` and ``p2``, or None.

        A curved beam's axis is not a standalone wire in a Genie export — it is a
        face edge of the curved plate the beam lies along, which Genie names and
        the beam references (its own SAT is one body / one lump / one shell). So
        instead of authoring a separate wire body (which leaves a vertex shared
        between a face edge and a wire edge — ACIS rejects the non-manifold
        relink with error 21013 on import), find the existing shared edge and let
        the caller name it. Matched on endpoints (a beam endpoint and the plate
        corner it sits on round independently, so within ``tol``, not exact); the
        curve being an ellipse or intcurve — not straight — keeps a chord between
        the same corners from being mistaken for the beam. ``on_axis`` says of an
        edge whether it lies on the beam's axis, which tells the two halves of a
        ring apart: they have the same ends.
        """
        adj = self._curved_adjacency()
        k1 = self._nearest_key(adj, p1, tol)
        if k1 is None:
            return None
        k2 = self._nearest_key(adj, p2, tol)
        if k2 is None:
            return None
        want = {k1, k2}
        for edge in adj.get(k1, ()):
            if {_vkey(edge.start_pt, self._conn_nd), _vkey(edge.end_pt, self._conn_nd)} == want:
                if on_axis is None or on_axis(edge):
                    return edge
        return None

    def find_arc_edges_on(
        self, p1, p2, tol: float = 1e-4, max_depth: int = 8, on_axis: Callable[[se.Edge], bool] | None = None
    ) -> list[se.Edge]:
        """The already-built curved edges tiling the arc between ``p1`` and ``p2``.

        A curved stiffener the reader read as a straight chord (it builds a
        ``BeamRevolve`` only from a circular arc; a spline arc comes back as a
        straight :class:`~ada.Beam`) still lies on a chain of curved face edges.
        Genie's export splits such a stiffener into a short arc chain — typically
        two ``intcurve`` edges meeting at a mid-span vertex — and names every one.
        A straight-line walk (:meth:`find_axis_edges_on`) cannot follow the bulge
        and :meth:`find_arc_edge` only matches a *single* edge spanning the ends,
        so neither catches the two-edge case. This walks the curved adjacency
        breadth-first and returns the shortest chain of curved edges whose ends
        are ``p1`` and ``p2``.

        The walk is confined to a corridor around the chord so it cannot wander
        the whole skin; the true stiffener chain is the shortest path between the
        two corners, so BFS returns it even where several arcs pass nearby.
        With ``on_axis`` (does this edge lie on the beam's axis?) the walk keeps
        to the axis instead, however many edges it is in.
        """
        from collections import deque

        adj = self._curved_adjacency()
        k1 = self._nearest_key(adj, p1, tol)
        if k1 is None:
            return []
        k2 = self._nearest_key(adj, p2, tol)
        if k2 is None or k1 == k2:
            return []
        a = np.asarray(p1, dtype=float)
        b = np.asarray(p2, dtype=float)
        d = b - a
        length = float(np.linalg.norm(d))
        if length < 1e-9:
            return []
        u = d / length
        # An arc's mid-span vertex sits a sagitta off the chord; allow a corridor
        # that grows with span so a genuine chain is never clipped, while still
        # bounding the search to the beam's neighbourhood.
        corridor = max(0.5, 0.5 * length)

        # BFS for the fewest-edge chain; prev maps a vertex-key to the (parent,
        # edge) it was reached through, which reconstructs the chain at the end.
        prev: dict[tuple, tuple] = {k1: (None, None)}
        q = deque([(k1, 0)])
        while q:
            cur, depth = q.popleft()
            if cur == k2:
                break
            if on_axis is None and depth >= max_depth:
                continue
            for edge in adj.get(cur, ()):
                sk = _vkey(edge.start_pt, self._conn_nd)
                nk = _vkey(edge.end_pt, self._conn_nd) if sk == cur else sk
                if nk in prev:
                    continue
                if on_axis is not None:
                    if on_axis(edge):
                        prev[nk] = (cur, edge)
                        q.append((nk, depth + 1))
                    continue
                o = np.asarray(nk, dtype=float)
                t = float(np.dot(o - a, u))
                lat = float(np.linalg.norm((o - a) - t * u))
                if t < -corridor or t > length + corridor or lat > corridor:
                    continue
                prev[nk] = (cur, edge)
                q.append((nk, depth + 1))
        if k2 not in prev:
            return []
        chain: list[se.Edge] = []
        cur = k2
        while prev[cur][1] is not None:
            parent, edge = prev[cur]
            chain.append(edge)
            cur = parent
        chain.reverse()
        return chain

    def _axis_adjacency(self) -> dict[tuple, list[se.Edge]]:
        """Vertex-key -> incident axis-candidate edges, built once and cached.

        Includes straight *and* intcurve edges, because a stiffener's edge is not
        always a straight-curve: where it bounds a spline sub-face Genie authors
        it as an ``intcurve-curve`` (curve-on-surface), and its own export names
        exactly those for the beam (verified against the source — a straight beam
        can reference an intcurve edge). Ellipse arcs are excluded; those are the
        curved beams, named separately via :meth:`find_arc_edge`.

        Lets the beam walk in :meth:`find_axis_edges_on` step vertex to vertex in
        O(chain) instead of rescanning every weld edge per beam (O(beams x edges)
        is minutes on a hull frame).
        """
        if self._straight_adj is None:
            adj: dict[tuple, list[se.Edge]] = defaultdict(list)
            for edge in self._edges.values():
                if not isinstance(edge.straight_curve, (se.StraightCurve, se.IntCurve)):
                    continue
                adj[_vkey(edge.start_pt, self._conn_nd)].append(edge)
                adj[_vkey(edge.end_pt, self._conn_nd)].append(edge)
            self._straight_adj = adj
        return self._straight_adj

    def _nearest_key(self, adj: dict, p, tol: float) -> tuple | None:
        """An adjacency vertex-key within ``tol`` of ``p`` (exact first).

        A beam endpoint and the plate corner it sits on come from separate reads
        and can disagree in the last rounded digit, so an exact ``_vkey`` lookup
        misses a small tail of genuine matches. On a miss the closest key within
        ``tol`` wins (the last in ``adj``'s order on a tie), found through a grid
        over ``adj``'s keys instead of a scan of all of them (see
        :mod:`~ada.cadit.sat.write.nearest_key`).
        """
        k = _vkey(p, self._conn_nd)
        if k in adj:
            return k
        return nearest_key_in(adj, p, tol, self._key_indexes)

    def find_axis_edges_on(self, p1, p2, tol: float = 1e-4) -> list[se.Edge]:
        """The already-built edges tiling the straight segment ``p1``–``p2``.

        A stiffener on a plate is not a separate wire — its axis coincides with
        the face edges the plate was split into along it (Genie's export is
        pre-split, and the reader hands those sub-faces back, so the edges already
        exist in the weld once the neighbouring faces are authored). So rather
        than imprinting the beam (re-cutting an already-cut panel), find the weld
        edges lying on the beam's axis and let the caller name them — no new
        topology, no relink on import.

        Walks vertex to vertex from ``p1`` toward ``p2``: at each vertex it takes
        the incident edge whose far end stays on the line (laterally within
        ``tol``) and advances along it, so a long stiffener crossing several bays
        resolves to the chain of edges tiling its axis. Every intermediate vertex
        must lie on the straight line, which is what keeps a curved boundary
        (whose vertices leave the line) from being mistaken for the beam. The
        beam's endpoints are panel corners, hence weld vertices; a beam whose ends
        are not weld vertices (lies mid-face, off the split) yields nothing and is
        left to fall back.
        """
        a = np.asarray(p1, dtype=float)
        b = np.asarray(p2, dtype=float)
        d = b - a
        length = float(np.linalg.norm(d))
        if length < 1e-9:
            return []
        u = d / length

        adj = self._axis_adjacency()
        # Walk from whichever endpoint is a weld vertex; both are panel corners,
        # but round independently, so one may miss. If p1 misses, walk from p2
        # toward p1 and the chain is the same set of edges.
        start_key = self._nearest_key(adj, p1, tol)
        if start_key is None:
            start_key = self._nearest_key(adj, p2, tol)
            if start_key is None:
                return []
            a, b = b, a
            u = -u

        chain: list[se.Edge] = []
        visited: set[int] = set()
        cur = a
        cur_key = start_key
        while float(np.linalg.norm(cur - b)) > tol:
            t_cur = float(np.dot(cur - a, u))
            best = None
            best_off = tol
            for edge in adj.get(cur_key, ()):
                if id(edge) in visited:
                    continue
                other = edge.end_pt if _vkey(edge.start_pt, self._conn_nd) == cur_key else edge.start_pt
                o = np.asarray(other, dtype=float)
                w = o - a
                t = float(np.dot(w, u))
                # must advance toward b and stay within the segment
                if t <= t_cur + 1e-9 or t > length + tol:
                    continue
                off = float(np.linalg.norm(w - t * u))
                # among the edges leaving this vertex, take the one that hugs the
                # beam line most tightly — with a loose tol two edges can both be
                # "near" the axis and only the straightest is the stiffener's.
                if off < best_off:
                    best = (edge, o, _vkey(other, self._conn_nd))
                    best_off = off
            if best is None:
                break
            edge, o, o_key = best
            visited.add(id(edge))
            chain.append(edge)
            cur = o
            cur_key = o_key
        return chain


def _surface_entity(id_gen, surface, same_sense: bool) -> tuple[se.SATEntity, str]:
    """The ACIS surface record for an AdvancedFace's ``face_surface``.

    Both kinds occur under a Genie ``curved_shell``: the B-spline patch of a
    genuinely curved plate, and a plain :class:`~ada.geom.surfaces.Plane` for
    the flat faces whose *edges* curve (924 of 5453 in a hull export — a flat
    plate with a spline boundary is not a polygon, so it reads as an advanced
    face even though its surface is planar).

    Returns the record and the sense the *face* should carry, because ACIS
    splits the normal across the two and Genie puts it on whichever record can
    hold it: a spline-surface has a sense of its own, so the face stays forward
    and the surface flips; a plane-surface has none, so the face flips instead.
    Either way the composition is ``same_sense``, which is what IFC models and
    the rest of adapy already consumes.
    """
    if isinstance(surface, geo_su.BSplineSurfaceWithKnots):
        sense = "forward" if same_sense else "reversed"
        return se.SplineSurface(id_gen.next_id(), surface, sense=sense), "forward"
    if isinstance(surface, geo_su.Plane):
        pos = surface.position
        record = se.PlaneSurface(id_gen.next_id(), pos.location, pos.axis, pos.ref_direction)
        return record, ("forward" if same_sense else "reversed")
    if isinstance(surface, geo_su.CylindricalSurface):
        # a cone-surface has a sense of its own (the cosine's sign), as a spline does
        sense = "forward" if same_sense else "reversed"
        return se.ConeSurface(id_gen.next_id(), surface, sense=sense), "forward"
    raise UnsupportedCurvedFace(f"no ACIS surface record for {type(surface).__name__}")


def _curve_entity(id_gen, curve, t_lo: float, t_hi: float) -> se.SATEntity:
    """The ACIS curve record for an edge's ``edge_geometry``.

    ``t_lo``/``t_hi`` are the edge's parameter range, already ascending; only
    an ellipse needs them (its record carries the range, the other two do not).
    """
    if isinstance(curve, geo_cu.Line):
        return se.StraightCurve(id_gen.next_id(), curve.pnt, curve.dir)
    if isinstance(curve, (geo_cu.Circle, geo_cu.Ellipse)):
        return se.EllipseCurve(id_gen.next_id(), curve, t_lo, t_hi)
    if isinstance(curve, geo_cu.BSplineCurveWithKnots):
        # Covers RationalBSplineCurveWithKnots too — IntCurve picks nurbs off
        # the weights.
        return se.IntCurve(id_gen.next_id(), curve)
    if isinstance(curve, geo_cu.SurfaceCurve):
        # a curve-on-surface writes its exact 3D spline; the per-surface UV
        # images travel on the coedges as pcurve records, which is the pairing
        # ACIS validates ("coedge on spline surface has no PCURVE").
        return se.IntCurve(id_gen.next_id(), curve.curve_3d)
    raise UnsupportedCurvedFace(f"no ACIS curve record for {type(curve).__name__}")


def _same_numbers(a, b) -> bool:
    return all(x is y or (x is not None and y is not None and abs(x - y) <= 1e-9) for x, y in zip(a, b))


def _pcurve_on(pcurve: geo_cu.Pcurve2dBSpline, relation: tuple, was_backwards: bool, is_backwards: bool):
    """``pcurve`` stated in the parameter of the edge it is written on.

    A coedge runs with its edge's parameter ``e``, or with ``-e`` against it, and its pcurve is read
    in that parameter; a pcurve recorded as reversed holds the negated one. ``relation`` is ``(a, b)``
    with ``e = a * t + b`` for the parameter ``t`` the pcurve was authored in.
    """
    a, b = relation
    if relation == (1.0, 0.0) and was_backwards == is_backwards:
        return pcurve
    was, now, sense = (
        -1.0 if was_backwards else 1.0,
        -1.0 if is_backwards else 1.0,
        1.0 if pcurve.same_sense else -1.0,
    )
    knots = [now * was * a * k + sense * now * b for k in pcurve.knots]
    return replace(pcurve, knots=knots)


def flat_plate_to_advanced_face(pl) -> geo_su.AdvancedFace:
    """An :class:`~ada.Plate` as the advanced face it already is.

    A flat plate is a plane face bounded by straight edges, which is what a
    curved plate with a planar surface is too — Genie writes them identically,
    down to sharing all four edges with the neighbours (2 coedges each). Putting
    it through the same builder is what lets it share vertices and edges with
    the curved faces around it; built on its own it leaves a coincident copy of
    every corner, which ACIS rejects as "duplicate vertex".

    The outline is wound counter-clockwise about the plate's normal, as ACIS
    reads the material side off the winding, and the surface is stated with that
    normal — so ``same_sense`` is true by construction.
    """
    from ada.cadit.sat.write.write_plate import outline_ccw_about

    points3d, normal = pl.outline_global()
    outline = outline_ccw_about(points3d, normal)

    edges = []
    for i, p_start in enumerate(outline):
        p_end = outline[(i + 1) % len(outline)]
        direction = np.asarray(p_end, dtype=float) - np.asarray(p_start, dtype=float)
        line = geo_cu.Line(ada.Point(*p_start), ada.Direction(*direction))
        edges.append(
            geo_cu.OrientedEdge(
                start=ada.Point(*p_start),
                end=ada.Point(*p_end),
                edge_element=geo_cu.EdgeCurve(
                    start=ada.Point(*p_start), end=ada.Point(*p_end), edge_geometry=line, same_sense=True
                ),
                orientation=True,
            )
        )

    centroid = ada.Point(*np.mean(np.asarray(outline, dtype=float), axis=0))
    plane = geo_su.Plane(
        position=geo_su.Axis2Placement3D(
            location=centroid,
            axis=ada.Direction(*normal),
            ref_direction=ada.Direction(*pl.poly.xdir),
        )
    )
    return geo_su.AdvancedFace(
        bounds=[geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges), orientation=True)],
        face_surface=plane,
        same_sense=True,
    )


def _edge_midpoint(edge: se.Edge) -> np.ndarray:
    """A point well inside a curved edge: on its curve, halfway through its parameter range."""
    t = 0.5 * (edge.t_start + edge.t_end)
    if isinstance(edge.straight_curve, se.EllipseCurve):
        circle = edge.straight_curve.circle
        is_circle = isinstance(circle, geo_cu.Circle)
        a, b = (circle.radius, circle.radius) if is_circle else (circle.semi_axis1, circle.semi_axis2)
        z, x = (np.asarray(v, dtype=float) for v in (circle.position.axis, circle.position.ref_direction))
        centre = np.asarray(circle.position.location, dtype=float)
        return centre + a * np.cos(t) * x + b * np.sin(t) * np.cross(z, x)
    curve = edge.straight_curve.curve
    pts = np.asarray(curve.sample(201), dtype=float)
    return pts[int(round((t - curve.knots[0]) / (curve.knots[-1] - curve.knots[0]) * 200))]


def _lies_on_axis(bm, tol: float) -> Callable[[se.Edge], bool] | None:
    """Whether an edge lies on the curved axis of ``bm``, asked of its two ends and a point between them. None
    where the axis is not known: its curve does not run from end to end."""
    from ada.api.beams.curved_axis import curved_axis_points
    from ada.api.transforms import to_global_points

    axis = curved_axis_points(bm)
    if axis is None:
        return None
    axis = np.asarray(to_global_points(bm, axis), dtype=float)
    a, d = axis[:-1], np.diff(axis, axis=0)
    length2 = np.maximum(np.einsum("ij,ij->i", d, d), 1e-30)

    def near(p) -> bool:
        w = np.asarray(p, dtype=float) - a
        s = np.clip(np.einsum("ij,ij->i", w, d) / length2, 0.0, 1.0)
        return float(np.linalg.norm(w - s[:, None] * d, axis=1).min()) < tol

    return lambda edge: near(edge.start_pt) and near(edge.end_pt) and near(_edge_midpoint(edge))


def name_curved_beam_edges(sw: SatWriter, weld: TopologyWeld) -> None:
    """Name the shared curved edges the arc beams run along and record the map.

    The axis of a :class:`~ada.api.beams.BeamRevolve` or a :class:`~ada.api.beams.BeamCurved`
    coincides with the face edges of the curved plate it lies on. Which of the two a beam is
    read as only says how the source stated its curve: GeniE writes the ring frame of a
    cylinder as a circle in one model and as a NURBS arc in the next. Genie names those edges and points the curved
    beam at them — no new topology. We do the same: find the weld edge(s) between
    the beam's two endpoints and give each an ``EDGE`` name, so the gxml writer
    can emit a ``<curved_beam>`` whose ``<sat_reference>`` resolves on import.

    The arc is usually not a single edge: Genie splits a curved stiffener at each
    frame it crosses, so its axis is a *chain* of curved edges (commonly two, at a
    mid-span vertex). Try the single shared edge first, then walk the curved
    adjacency for the whole chain. A beam whose arc is on no plate edge gets no
    name here; :func:`~ada.cadit.sat.write.free_arcs.add_free_arcs` gives it an edge of its own.
    """
    from ada.api.beams import BeamCurved, BeamRevolve

    beams = list(sw.part.get_all_physical_objects(by_type=(BeamRevolve, BeamCurved)))
    if not beams:
        return

    named = 0
    for bm in beams:
        p1, p2 = bm.axis_global()
        on_axis = _lies_on_axis(bm, tol=1e-3)
        edge = weld.find_arc_edge(p1, p2, tol=1e-3, on_axis=on_axis)
        edges = [edge] if edge is not None else weld.find_arc_edges_on(p1, p2, tol=1e-3, on_axis=on_axis)
        if not edges:
            continue
        names: list[str] = []
        for edge in edges:
            if edge.attrib_name is None:
                name = f"EDGE{sw.edge_name_id:08d}"
                sw.edge_name_id += 1
                edge.attrib_name = se.StringAttribName(sw.id_generator.next_id(), name, edge)
                sw.add_entity(edge.attrib_name)
            if edge.attrib_name.name not in names:
                names.append(edge.attrib_name.name)
        sw.edge_map[bm.guid] = names
        named += 1

    logger.info(f"sat-write: named {named}/{len(beams)} curved-beam axes on shared curved-plate edges")


def name_straight_beam_edges(sw: SatWriter, weld: TopologyWeld) -> int:
    """Name the existing welded edges each straight beam's axis lies on.

    A stiffener on a plate coincides with the face edges the plate is split into
    along it. Genie's own export is pre-split and the reader hands those sub-faces
    back, so once the neighbouring faces are welded the stiffener's edge already
    exists — shared between the two sub-faces it separates. Naming it and pointing
    the beam's ``<sat_reference>`` at it lets Genie reuse the edge instead of
    re-imprinting the beam on import (which relinks a face edge and raises ACIS
    21013). No fuse, no new topology — the edge Genie needs is already there.

    A beam already named (e.g. a curved beam handled as an arc) is left alone. A
    long stiffener spanning several bays resolves to a chain of collinear edges,
    all named and referenced in order.
    """
    from ada import Beam, BeamTapered

    beams = list(sw.part.get_all_physical_objects(by_type=(Beam, BeamTapered)))
    if not beams:
        return 0

    named = 0
    for bm in beams:
        if bm.guid in sw.edge_map:
            continue
        p1, p2 = bm.axis_global()
        # 1e-3 (1 mm): a beam endpoint and the plate corner it sits on come from
        # separate reads and disagree by more than the 1e-4 default in a small
        # tail; the min-lateral pick in the walk keeps the looser tol from taking
        # a wrong edge.
        edges = weld.find_axis_edges_on(p1, p2, tol=1e-3)
        if not edges:
            # A curved stiffener read as a straight chord (the reader only builds
            # BeamRevolve from circular arcs) has edges that curve along the skin,
            # so the straight-line walk cannot follow them. Genie splits such a
            # stiffener into a short arc chain (usually two intcurve edges at a
            # mid-span vertex) and references every one for the straight beam, so
            # walk the curved edges and name the whole chain.
            edges = weld.find_arc_edges_on(p1, p2, tol=1e-3)
        if not edges:
            continue
        names: list[str] = []
        for edge in edges:
            if edge.attrib_name is None:
                name = f"EDGE{sw.edge_name_id:08d}"
                sw.edge_name_id += 1
                edge.attrib_name = se.StringAttribName(sw.id_generator.next_id(), name, edge)
                sw.add_entity(edge.attrib_name)
            if edge.attrib_name.name not in names:
                names.append(edge.attrib_name.name)
        if names:
            sw.edge_map[bm.guid] = names
            named += 1

    logger.info(f"sat-write: named {named}/{len(beams)} straight-beam axes on existing welded edges")
    return named


def name_imprinted_beam_edges(sw: SatWriter, weld: TopologyWeld, beams, beam_edges) -> int:
    """Name the weld edges each beam was imprinted into and record beam -> [EDGE].

    ``beam_edges`` is index-aligned with ``beams`` (see
    :func:`~ada.cadit.sat.write.imprint_faces.imprint_advanced_faces`): each entry
    is the endpoint pairs of the face-bounding edges that beam became. Naming them
    and pointing the beam's ``<sat_reference>`` at them lets Genie reuse the edge
    instead of re-imprinting the beam on import (which relinks and raises 21013).
    An edge index built once keeps this off the O(beams x edges) diagonal.
    """
    index: dict[frozenset, se.Edge] = {}
    for edge in weld._edges.values():
        index[frozenset({_vkey(edge.start_pt, weld.nd), _vkey(edge.end_pt, weld.nd)})] = edge

    named = 0
    for bm, pairs in zip(beams, beam_edges):
        names: list[str] = []
        for p1, p2 in pairs:
            edge = index.get(frozenset({_vkey(p1, weld.nd), _vkey(p2, weld.nd)}))
            # an edge with a corner of another plate on it was split there: name its pieces
            for edge in weld.find_axis_edges_on(p1, p2) if edge is None else [edge]:
                if edge.attrib_name is None:
                    name = f"EDGE{sw.edge_name_id:08d}"
                    sw.edge_name_id += 1
                    edge.attrib_name = se.StringAttribName(sw.id_generator.next_id(), name, edge)
                    sw.add_entity(edge.attrib_name)
                if edge.attrib_name.name not in names:
                    names.append(edge.attrib_name.name)
        if names:
            sw.edge_map[bm.guid] = names
            named += 1

    logger.info(f"sat-write: named imprinted edges for {named}/{len(beams)} beams")
    return named


def curved_plate_to_sat_entities(
    pl: PlateCurved, face_name: str, sw: SatWriter, weld: TopologyWeld
) -> list[se.SATEntity]:
    """Convert one :class:`~ada.api.plates.PlateCurved` into its ACIS face."""
    return advanced_face_to_sat_entities(pl.geom.geometry, face_name, sw, weld)


def advanced_face_to_sat_entities(geom, face_name: str, sw: SatWriter, weld: TopologyWeld) -> list[se.SATEntity]:
    """Convert one :class:`~ada.geom.surfaces.AdvancedFace` into its ACIS face.

    Vertices and edges come from ``weld``, so a face shares them with its
    neighbours instead of minting coincident copies (see :class:`TopologyWeld`).
    The imprint path cannot take these — it splits *planar* outlines and has
    nothing to say about a B-spline patch — so the sharing is recovered by
    position and curve rather than by re-cutting the geometry.

    Senses are reconstructed from the edge's parameter range rather than
    guessed. Every edge in a Genie export is ``forward`` (18924 of 18924 in a
    hull model) and its parameters ascend, so the loop's direction lives on the
    coedge: the reader hands back ``t_start > t_end`` exactly when the loop runs
    the edge against its curve, which is a ``reversed`` coedge and an edge whose
    two vertices swap. Deriving it from the range keeps the edge record's range
    ascending, as ACIS reads it.

    Every bound becomes a loop: the outer boundary first (the face's own loop
    pointer), each hole hung off the one before it through ``next_loop``, as
    GeniE writes a plate with a hole. Writing the outer loop alone was
    Krande/adapy#410. A hole bounded by one closed curve (GeniE's round hole is
    one closed NURBS edge) is a loop of a single coedge on an edge that starts
    and ends at the same vertex.
    """
    if not isinstance(geom, geo_su.AdvancedFace):
        raise UnsupportedCurvedFace(f"{type(geom).__name__} is not an AdvancedFace")
    if not geom.bounds:
        raise UnsupportedCurvedFace("no bounds")
    for fb in geom.bounds:
        if not isinstance(fb.bound, (geo_cu.EdgeLoop, geo_cu.VertexLoop)):
            raise UnsupportedCurvedFace(f"{type(fb.bound).__name__} is not an EdgeLoop")
    outer = geom.bounds[0].bound.edge_list
    points = [fb.bound.loop_vertex for fb in geom.bounds if isinstance(fb.bound, geo_cu.VertexLoop)]
    if points:
        geom = replace(geom, bounds=[fb for fb in geom.bounds if isinstance(fb.bound, geo_cu.EdgeLoop)])
    if len(outer) < 2 and not _is_closed_curve_loop(outer):
        raise UnsupportedCurvedFace(f"{len(outer)} edges in the loop")

    id_gen = sw.id_generator
    entities: list[se.SATEntity] = []

    surface, face_sense = _surface_entity(id_gen, geom.face_surface, geom.same_sense)
    entities.append(surface)

    face_id = id_gen.next_id()
    name = se.StringAttribName(id_gen.next_id(), face_name, face_id)
    face = se.Face(face_id, None, sw.shell, name, surface, sense=face_sense)
    name.entity = face
    entities += [face, name]

    normal_at = None
    if isinstance(geom.face_surface, (geo_su.Plane, geo_su.CylindricalSurface)):
        normal_at = SurfaceMap(geom.face_surface, geom.same_sense).normal
    elif any(_runs_an_edge_twice(fb.bound.edge_list) for fb in geom.bounds):
        normal_at = surface_map(geom.face_surface, geom.same_sense).normal

    previous: se.Loop | None = None
    for fb in geom.bounds:
        loop = se.Loop(id_gen.next_id(), None, [0.0] * 6, face=face)
        entities.append(loop)
        entities += _author_loop(loop, fb.bound.edge_list, face_name, surface, sw, weld, normal_at)
        if previous is None:
            face.loop = loop
        else:
            previous.next_loop = loop
        previous = loop
    for p in points:
        previous.next_loop, *others = _point_loop(p, face, sw, weld)
        previous = previous.next_loop
        entities += [previous, *others]

    return sorted(entities, key=lambda x: x.id)


def _point_loop(p, face: se.Face, sw: SatWriter, weld: TopologyWeld) -> list[se.SATEntity]:
    """A loop of a vertex alone, on an edge without a curve: how GeniE has a face hold the point a beam
    meets it at."""
    ids = sw.id_generator
    vertex, at = weld.vertex_at(p), [float(c) for c in p]
    loop = se.Loop(ids.next_id(), None, make_ints_if_possible([*at, *at]), face=face)
    edge = se.Edge(ids.next_id(), vertex, vertex, None, None, ada.Point(*p), ada.Point(*p), t_start=1.0, t_end=0.0)
    coedge = se.CoEdge(ids.next_id(), None, None, edge, loop, "forward")
    coedge.next_coedge = coedge.prev_coedge = loop.coedge = edge.coedge = coedge
    if vertex.edge is None:
        vertex.edge = edge
    return [loop, edge, coedge]


def _is_closed_curve_loop(edge_list) -> bool:
    """One edge running a whole closed curve: its ends coincide, its parameter range does not."""
    if len(edge_list) != 1:
        return False
    oe = edge_list[0]
    curve = getattr(oe.edge_element, "edge_geometry", None)
    return (
        curve is not None
        and not isinstance(curve, geo_cu.Line)
        and oe.t_start is not None
        and oe.t_end is not None
        and abs(oe.t_end - oe.t_start) > 1e-12
    )


def _author_loop(
    loop: se.Loop, edge_list, face_name: str, surface, sw: SatWriter, weld: TopologyWeld, normal_at=None
) -> list[se.SATEntity]:
    """The coedges of one loop of a face, with whatever edges, curves and pcurves it adds.

    `normal_at` gives the face's normal at a point, on a surface that has it at hand.
    """
    id_gen = sw.id_generator
    entities: list[se.SATEntity] = []
    loop_points = [np.asarray(oe.start, dtype=float) for oe in edge_list]
    closed_single = _is_closed_curve_loop(edge_list)

    coedges: list[se.CoEdge] = []
    box_points: list[np.ndarray] = []
    for oriented_edge in edge_list:
        edge_curve = oriented_edge.edge_element
        curve_geom = getattr(edge_curve, "edge_geometry", None)
        if curve_geom is None:
            raise UnsupportedCurvedFace("edge carries no curve geometry")

        p_start, p_end = oriented_edge.start, oriented_edge.end

        # A zero-length edge (coincident endpoints) has no direction to
        # normalise and bounds nothing: a StraightCurve built on it blows up in
        # ``Direction.get_normalized`` and takes the whole SAT write down with
        # it. ACIS marks such singularities with a null curve and the reader
        # steps over them (see ``ACISDegenerateEdge`` in read/curves.py); do the
        # same here so the coedge ring simply closes over the survivors. A whole
        # closed curve has coincident ends too, and is the loop.
        if _vkey(p_start, weld.nd) == _vkey(p_end, weld.nd) and not closed_single:
            logger.debug("advanced_face %r: skipping zero-length edge at %s", face_name, tuple(p_start))
            continue

        t_start, t_end = oriented_edge.t_start, oriented_edge.t_end
        if t_start is None or t_end is None:
            # Only a straight curve has a parameterisation we can rebuild
            # unaided (arc length from the edge start); on a circle or a
            # b-spline the range is not recoverable from the endpoints. Re-seat
            # the line on the edge's own start so that 0..length — what Edge
            # falls back to without parameters — is the range it means.
            if not isinstance(curve_geom, geo_cu.Line):
                raise UnsupportedCurvedFace(f"{type(curve_geom).__name__} edge without authored parameters")
            curve_geom = geo_cu.Line(ada.Point(*p_start), ada.Direction(*(np.asarray(p_end) - np.asarray(p_start))))
        runs_backwards = t_start is not None and t_end < t_start
        if runs_backwards:
            t_lo, t_hi = t_end, t_start
            p_lo, p_hi = p_end, p_start
        else:
            t_lo, t_hi = t_start, t_end
            p_lo, p_hi = p_start, p_end

        # The neighbour that already built this edge wrote the vertices, the
        # curve and the range; only the coedge is ours.
        key = weld.edge_key(p_lo, p_hi, curve_geom)
        own = TrimmedCurve.of(curve_geom, p_lo, p_hi, t_lo, t_hi)
        on_spline = oriented_edge.pcurve is not None and isinstance(surface, se.SplineSurface)
        shared = weld.shared_edge(key, own, keep_range=on_spline)
        edge, relation = shared or (None, (1.0, 0.0))
        if edge is None:
            curve = _curve_entity(id_gen, curve_geom, t_lo, t_hi)
            v_start, v_end = weld.vertex_at(p_lo), weld.vertex_at(p_hi)
            edge = se.Edge(
                id_gen.next_id(),
                v_start,
                v_end,
                None,
                curve,
                start_pt=ada.Point(*p_lo),
                end_pt=ada.Point(*p_hi),
                t_start=t_lo,
                t_end=t_hi,
            )
            if not isinstance(curve_geom, geo_cu.Line):
                around = np.asarray(edge_box_points(curve_geom, p_lo, p_hi, t_lo, t_hi), dtype=float)
                edge.box = [float(x) for x in (*around.min(axis=0), *around.max(axis=0))]
            weld.add_edge(key, edge, curve, own)

        for v in (edge.vertex_start, edge.vertex_end):
            if v.edge is None:
                v.edge = edge
        # the box of a loop holds its edges, arcs and all -- not just its vertices
        box_points += edge_box_points(curve_geom, p_lo, p_hi, t_lo, t_hi)

        # Which way this loop runs the edge, asked of the edge rather than of
        # our own parameters: a neighbour may have built it, and the sense has
        # to be read against the record as written. For the face that built it
        # this says exactly what `runs_backwards` did. The two ends of a closed
        # curve are one vertex and say nothing; its range, which the record
        # holds ascending, already did -- unless the edge found runs it the other way.
        was_backwards = runs_backwards
        if not closed_single:
            runs_backwards = _vkey(p_start, weld.nd) != _vkey(edge.start_pt, weld.nd)
        elif relation[0] < 0:
            runs_backwards = not runs_backwards

        # A pcurve belongs to a spline face: it is the edge in that surface's
        # parameter space, and a plane has none to speak of. Genie agrees —
        # every coedge on a spline face carries one and no coedge on a plane
        # face does.
        pcurve = None
        if on_spline:
            # The sense is authored, not derived: it says whether the 2D curve
            # runs along its edge's 3D curve, and nothing in the knots or the
            # coedge implies it. Defaulting it to forward is what ACIS rejects
            # as "pcurve's range doesn't include coedge's range".
            pcurve = se.PCurve(
                id_gen.next_id(),
                _pcurve_on(oriented_edge.pcurve, relation, was_backwards, runs_backwards),
                surface,
                sense="forward" if oriented_edge.pcurve.same_sense else "reversed",
            )
            entities.append(pcurve)

        coedge = se.CoEdge(
            id_gen.next_id(),
            None,
            None,
            edge,
            loop,
            "reversed" if runs_backwards else "forward",
            pcurve=pcurve,
        )
        # An edge names ONE of its coedges; the others are reached round the
        # partner ring, so the first face to claim it wins.
        if edge.coedge is None:
            edge.coedge = coedge
        into = _left_of(oriented_edge, normal_at) if normal_at and own else _into_face(p_lo, p_hi, loop_points)
        weld.coedges_on_edge[id(edge)].append((coedge, into))
        entities.append(coedge)
        coedges.append(coedge)

    if not coedges:
        # what used to be an IndexError further down: a loop of nothing but zero-length edges
        raise UnsupportedCurvedFace("a loop with no edge left once its zero-length edges are dropped")
    for i, coedge in enumerate(coedges):
        coedge.next_coedge = coedges[(i + 1) % len(coedges)]
        coedge.prev_coedge = coedges[i - 1]
    loop.coedge = coedges[0]

    pts = np.asarray(box_points, dtype=float)
    loop.bbox = make_ints_if_possible([*np.min(pts, axis=0), *np.max(pts, axis=0)])
    return entities


def _into_face(p_lo, p_hi, loop_points: list[np.ndarray]) -> np.ndarray:
    """A vector from the edge into the face it bounds, perpendicular to it.

    Where an edge carries more than two coedges, ACIS wants them ordered by
    where their faces sit radially about it, and this is what that angle is
    measured on. The face's centroid stands in for the surface normal, which
    would otherwise have to be evaluated on the patch; it only has to separate
    the faces around the edge, and only 35 of a hull export's 11573 edges carry
    more than two.
    """
    a = np.asarray(p_lo, dtype=float)
    b = np.asarray(p_hi, dtype=float)
    axis = b - a
    length = float(np.linalg.norm(axis))
    if length < 1e-12:
        return np.zeros(3)
    axis = axis / length
    into = np.mean(np.asarray(loop_points, dtype=float), axis=0) - 0.5 * (a + b)
    into = into - axis * float(into @ axis)
    norm = float(np.linalg.norm(into))
    return into / norm if norm > 1e-12 else np.zeros(3)


def _runs_an_edge_twice(edge_list) -> bool:
    return len({id(oe.edge_element) for oe in edge_list}) < len(edge_list)


def _left_of(oriented_edge, normal_at) -> np.ndarray:
    """A vector from the edge into the face, which lies to the left of its loop about its normal.

    Exact where :func:`_into_face` is a guess, and the only way to tell the two sides of an edge the
    face lies on both sides of.
    """
    curve = curve_of(oriented_edge)
    a, middle, b = curve.points([0.499, 0.5, 0.501])
    into = np.cross(normal_at(middle), b - a)
    return into / np.linalg.norm(into)


def link_partner_rings(weld: TopologyWeld) -> None:
    """Join the coedges lying on each edge into a ring, ordered about it.

    An edge bounding one face leaves the slot null, as Genie writes it; two
    faces link to each other. Beyond that ACIS wants them counter-clockwise
    about the edge's own direction and says so ("coedges out of order about
    edge") — the same rule the imprinted planar path sorts on.
    """
    for entries in weld.coedges_on_edge.values():
        if len(entries) < 2:
            continue
        if len(entries) == 2:
            # a 2-cycle reads the same either way round
            ordered = [entries[0][0], entries[1][0]]
        else:
            ordered = _ordered_about_edge(entries)
        for cur, nxt in zip(ordered, ordered[1:] + ordered[:1]):
            cur.partner = nxt


def _ordered_about_edge(entries) -> list[se.CoEdge]:
    """The coedges on one edge, counter-clockwise about it."""
    coedge = entries[0][0]
    edge = coedge.edge
    a = np.asarray(edge.start_pt, dtype=float)
    b = np.asarray(edge.end_pt, dtype=float)
    axis = b - a
    length = float(np.linalg.norm(axis))
    if length < 1e-12:
        return [c for c, _ in entries]
    axis = axis / length

    # any pair perpendicular to the edge; (ref, ortho, axis) is right-handed, so
    # the angle increases counter-clockwise about it
    seed = np.array([1.0, 0.0, 0.0]) if abs(axis[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    ref = np.cross(axis, seed)
    ref = ref / np.linalg.norm(ref)
    ortho = np.cross(axis, ref)

    def angle(entry) -> float:
        _, into = entry
        if float(np.linalg.norm(into)) < 1e-12:
            return 0.0
        return float(np.arctan2(into @ ortho, into @ ref))

    return [c for c, _ in sorted(entries, key=angle)]
