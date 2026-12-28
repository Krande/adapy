"""Split the edges of a set of faces wherever another face has a corner partway along them.

The faces of a body are welded by position: two faces share an edge when both run it between the
same two corners. Where one face's corner lies partway along the other's edge -- a plate that meets
a longer one, two curved plates stacked beside one flat plate, a stiffener that ends on a shared
edge and splits the plate on one side of it only -- the one side holds one long edge and the other
two short ones. Nothing is shared there, the short edges lie on top of the long one, and GeniE stops
on it with ``ACIS error: 21013 - attempt to relink other than vertex or wire``. GeniE's own bodies
have every such edge split.

Only edges are split. The faces, their surfaces and the curves of their edges stay as they are.
"""

from __future__ import annotations

from dataclasses import replace

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.curve_box import edge_box_points
from ada.geom.points import Point
from ada.geom.trimmed_curve import TrimmedCurve

#: How far a corner may lie off an edge and still be on it, and the least length of a piece. The
#: corners two faces share disagree by up to 1e-5 m through separate reads (see ``TopologyWeld``).
ON_EDGE_TOL = 2e-5


def split_edges_at_corners(faces: list, extra_points=(), tol: float = ON_EDGE_TOL) -> list:
    """``faces`` with each edge split at the corners of all of them, and at ``extra_points``, on it.

    A face none of whose edges is split comes back as the object it was. ``None`` entries (a plate
    whose face could not be built) stay ``None``.
    """
    corners = _corners(faces, extra_points)
    if len(corners) == 0:
        return list(faces)
    return [face if face is None else _split_face(face, corners, tol) for face in faces]


def _corners(faces: list, extra_points) -> np.ndarray:
    """Every corner once, ordered by x."""
    points = [oe.start for f in faces if f is not None for fb in f.bounds for oe in _edges(fb)]
    points += list(extra_points)
    if not points:
        return np.empty((0, 3))
    pts = np.array([[float(c) for c in p] for p in points], dtype=float)
    _, first = np.unique(np.round(pts, 5) + 0.0, axis=0, return_index=True)
    pts = pts[np.sort(first)]
    return pts[np.argsort(pts[:, 0], kind="stable")]


def _edges(face_bound) -> list:
    return getattr(face_bound.bound, "edge_list", None) or []


def _split_face(face: geo_su.AdvancedFace, corners: np.ndarray, tol: float) -> geo_su.AdvancedFace:
    bounds, changed = [], False
    for fb in face.bounds:
        edges = _edges(fb)
        pieces = [piece for oe in edges for piece in _split_edge(oe, corners, tol)]
        if len(pieces) > len(edges):
            changed = True
            fb = replace(fb, bound=replace(fb.bound, edge_list=pieces))
        bounds.append(fb)
    return replace(face, bounds=bounds) if changed else face


def _split_edge(oe: geo_cu.OrientedEdge, corners: np.ndarray, tol: float) -> list:
    t0, t1 = oe.t_start, oe.t_end
    trimmed = TrimmedCurve.of(getattr(oe.edge_element, "edge_geometry", None), oe.start, oe.end, t0, t1)
    if trimmed is None:
        return [oe]
    near = _in_box(corners, trimmed, tol)
    if len(near):
        ends = np.array([trimmed.start, trimmed.end])
        near = near[np.linalg.norm(near[:, None, :] - ends[None, :, :], axis=2).min(axis=1) > tol]
    if len(near) == 0:
        return [oe]
    along, gap = trimmed.locate(near)
    on = (gap <= tol) & (along > 0.0) & (along < 1.0)
    if not on.any():
        return [oe]
    order = np.argsort(along[on], kind="stable")
    points, along = near[on][order], along[on][order]
    # two corners closer than the tolerance are one
    keep = [0]
    for i in range(1, len(points)):
        if np.linalg.norm(points[i] - points[keep[-1]]) > tol:
            keep.append(i)
    points, along = points[keep], along[keep]

    stops = [oe.start, *(Point(*(float(c) for c in p)) for p in points), oe.end]
    params = [None] * len(stops)
    if t0 is not None and t1 is not None:
        params = [t0, *(float(t0) + float(a) * (float(t1) - float(t0)) for a in along), t1]
    return [_piece(oe, *stops[i : i + 2], *params[i : i + 2]) for i in range(len(stops) - 1)]


def _piece(oe: geo_cu.OrientedEdge, start, end, t_start, t_end) -> geo_cu.OrientedEdge:
    """The part of ``oe`` from ``start`` to ``end``, on the same curve (and pcurve: it covers more)."""
    ends = (start, end) if oe.orientation else (end, start)
    ec = replace(oe.edge_element, start=ends[0], end=ends[1])
    return replace(oe, start=start, end=end, edge_element=ec, t_start=t_start, t_end=t_end)


def _in_box(corners: np.ndarray, trimmed: TrimmedCurve, tol: float) -> np.ndarray:
    """The corners in the edge's box; ``corners`` are ordered by x."""
    trim = (None, None) if trimmed.t0 is None or trimmed.t1 is None else sorted((trimmed.t0, trimmed.t1))
    box = np.array(edge_box_points(trimmed.curve, trimmed.start, trimmed.end, *trim), dtype=float)
    lo, hi = box.min(axis=0) - tol, box.max(axis=0) + tol
    i, j = np.searchsorted(corners[:, 0], lo[0], "left"), np.searchsorted(corners[:, 0], hi[0], "right")
    some = corners[i:j]
    return some[np.all((some[:, 1:] >= lo[1:]) & (some[:, 1:] <= hi[1:]), axis=1)]
