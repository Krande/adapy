"""What the curved-face imprint does the same way on every kernel (``CadBackend.imprint_advanced_faces``).

A backend supplies one function, which splits ONE face along the polylines near it and gives the
pieces back as ``ada.geom``. :func:`imprint_faces` does the rest: which curves meet which face, what
a failure on one face means, and the form the pieces are returned in, so the kernels cannot drift
apart on any of it.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from typing import Callable

import numpy as np

from ada.config import logger
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.curve_box import edge_box_points

#: The surfaces the SAT writer has a record for. A face on any other is left whole.
SURFACES = (geo_su.Plane, geo_su.CylindricalSurface, geo_su.BSplineSurfaceWithKnots)

#: Two loop points closer than this are one vertex (pieces of one split share their vertices exactly).
_SAME_POINT = 1e-6

#: How far a built face's vertex may lie from its authored corner, per unit of the face's size.
#: pythonocc places it from the pcurves, which are a fit: up to 0.3 % was measured on faces built
#: right, and 30 % and more on faces built to the wrong extent.
_CORNER_TOL = 1e-2


class UnmappedFace(Exception):
    """A face that cannot be handed back as ``ada.geom`` without changing it, and why."""


def imprint_faces(advanced_faces: list, imprint_curves: list, tolerance: float, split: Callable) -> tuple[list, list]:
    """``(sub_faces, beam_edges)`` for the faces and curves, splitting each face with ``split``.

    ``split(face, polylines)`` returns ``(pieces, edges)``: the AdvancedFaces the face became, each
    with the sense its kernel gave it, and per polyline the ``(start, end)`` pairs of the edges it
    became. Fewer than two pieces means nothing cut the face. It raises :class:`UnmappedFace` for a
    face to leave whole, and so does a RuntimeError, which is what both bindings raise for a failure
    inside the kernel: the other faces are still split. Anything else is an error of the imprint
    (a TypeError: arguments the binding does not take) and propagates.

    ``sub_faces[i]`` is None where face ``i`` was not split -- author it whole. ``beam_edges[j]``
    holds the edges of curve ``j`` that bound a returned piece: one that ends inside a plate leaves
    an edge there which bounds nothing, and is not among them.
    """
    sub_faces: list = [None] * len(advanced_faces)
    beam_edges: list = [[] for _ in imprint_curves or []]
    whole: Counter = Counter()
    for i, near in _near_curves(advanced_faces, imprint_curves or [], tolerance):
        face = advanced_faces[i]
        try:
            if not isinstance(face.face_surface, SURFACES):
                raise UnmappedFace(f"no imprint on a {type(face.face_surface).__name__}")
            pieces, edges = _kernel_split(split, face, [imprint_curves[j] for j in near])
            if len(pieces) < 2:
                continue  # crossed at a point, or missed: the authored face stands
            pieces = [_as_authored(face, piece) for piece in pieces]
        except UnmappedFace as e:
            whole[str(e)] += 1
            continue
        sub_faces[i] = pieces
        bounding = {_edge_key(oe.start, oe.end) for p in pieces for fb in p.bounds for oe in fb.bound.edge_list}
        for j, pairs in zip(near, edges):
            beam_edges[j] += [(a, b) for a, b in pairs if _edge_key(a, b) in bounding]
    if whole:
        why = "; ".join(f"{reason} ({n})" for reason, n in whole.most_common())
        logger.warning(f"sat-write: {sum(whole.values())} plate(s) with beams on them left un-imprinted: {why}")
    logger.info(f"sat-write: imprint split {sum(s is not None for s in sub_faces)} plate(s) along beam axes")
    return sub_faces, beam_edges


def _kernel_split(split: Callable, face, polylines: list) -> tuple[list, list]:
    try:
        return split(face, polylines)
    except (NotImplementedError, RecursionError):
        raise  # RuntimeErrors to Python, but not failures of a kernel
    except RuntimeError as e:
        raise UnmappedFace(f"the kernel failed: {e}") from e


def check_built(face, vertices) -> None:
    """Refuse a kernel's build of ``face`` whose vertices are not the authored corners.

    A kernel can trim a face to more or less than its boundary and still call it valid (measured: a
    rational B-spline plate whose edges run a third of a pcurve they share, built over all of it).
    Its pieces would then be written over the neighbouring plates, or leave part of this one out.
    """
    corners = np.array([oe.start for fb in face.bounds for oe in fb.bound.edge_list], dtype=float)
    gap = np.linalg.norm(corners[:, None, :] - np.array(vertices, dtype=float)[None, :, :], axis=2)
    if max(gap.min(axis=0).max(), gap.min(axis=1).max()) > _CORNER_TOL * np.linalg.norm(np.ptp(corners, axis=0)):
        raise UnmappedFace("the kernel built the face to other corners than its own")


def _near_curves(faces: list, curves: list, tolerance: float):
    """``(face index, [curve indices])`` for every face whose box a curve's box meets.

    The margin is generous: a curve grazing a plate edge must still pair with it. The split decides
    the real answer; this only avoids splitting every face along every curve.
    """
    usable = [j for j, c in enumerate(curves) if len(c) >= 2]
    if not usable:
        return
    margin = max(tolerance, 1e-6) * 10 + 1e-3
    lo = np.array([np.min(np.asarray(curves[j], dtype=float), axis=0) for j in usable]) - margin
    hi = np.array([np.max(np.asarray(curves[j], dtype=float), axis=0) for j in usable]) + margin
    for i, face in enumerate(faces):
        pts = _face_points(face)
        if len(pts):
            hit = np.all((lo <= pts.max(axis=0)) & (hi >= pts.min(axis=0)), axis=1)
            if hit.any():
                yield i, [usable[k] for k in np.flatnonzero(hit)]


def _face_points(face) -> np.ndarray:
    """Points whose box holds the face. Its corners are not enough: an arc or a spline patch bulges
    past them, and a beam along the crown of a curved plate lies off their box."""
    pts = [
        np.asarray(cp, dtype=float)[:3] for row in getattr(face.face_surface, "control_points_list", []) for cp in row
    ]
    for fb in face.bounds:
        for oe in getattr(fb.bound, "edge_list", []):
            trim = (None, None) if oe.t_start is None or oe.t_end is None else sorted((oe.t_start, oe.t_end))
            pts += edge_box_points(getattr(oe.edge_element, "edge_geometry", None), oe.start, oe.end, *trim)
    return np.array(pts)


def _as_authored(parent, piece):
    """``piece`` with its loops run end to start, on ``parent``'s surface and facing its way.

    A kernel may turn a face over as it builds it, or its plane, and the loops then run about the
    opposite normal: they are turned back. A B-spline piece keeps the kernel's own surface, whose
    parameters its pcurves are in; on a plane or cylinder there is no pcurve to keep.
    """
    opposite = parent.same_sense != piece.same_sense
    if isinstance(piece.face_surface, geo_su.Plane):
        opposite ^= bool(np.dot(parent.face_surface.position.axis, piece.face_surface.position.axis) < 0)
    on_spline = isinstance(piece.face_surface, geo_su.BSplineSurfaceWithKnots)
    if on_spline and any(getattr(oe.pcurve, "weights", None) for fb in piece.bounds for oe in fb.bound.edge_list):
        raise UnmappedFace("a rational pcurve, which the SAT writer has no record for")
    bounds = []
    for fb in piece.bounds:
        edges = [_run(oe, opposite, on_spline) for oe in _chained(fb.bound.edge_list)]
        bounds.append(
            geo_su.FaceBound(bound=geo_cu.EdgeLoop(edge_list=edges[::-1] if opposite else edges), orientation=True)
        )
    surface = piece.face_surface if on_spline else parent.face_surface
    return geo_su.AdvancedFace(bounds=bounds, face_surface=surface, same_sense=parent.same_sense)


def _run(oe, turned: bool, keep_pcurve: bool):
    """The edge as its loop runs it, or the other way: from ``t_start`` to ``t_end`` on its curve,
    which its EdgeCurve runs with the parameter ascending whichever way the loop goes.

    A kernel's pcurve runs with that curve too. Where the loop runs the edge against it the pcurve
    is stated reversed, as in GeniE's own bodies: stated forward it covers ``[t0, t1]`` where the
    edge's use needs ``[-t1, -t0]``, and the body fails GeniE's geometry check.
    """
    ends = [(oe.start, oe.t_start), (oe.end, oe.t_end)]
    (start, t_start), (end, t_end) = ends[::-1] if turned else ends
    along = t_start <= t_end
    curve = oe.edge_element.edge_geometry
    pcurve = oe.pcurve if keep_pcurve else None
    if pcurve is not None and not along:
        pcurve = replace(pcurve, same_sense=not pcurve.same_sense)
    return geo_cu.OrientedEdge(
        start=start,
        end=end,
        edge_element=geo_cu.EdgeCurve(*((start, end) if along else (end, start)), curve, same_sense=True),
        orientation=along,
        pcurve=pcurve,
        t_start=t_start,
        t_end=t_end,
    )


def _chained(edges: list) -> list:
    """The loop's edges in the order it runs them, each starting where the one before it ends."""
    left = list(edges)
    out = [left.pop(0)]
    while left:
        k = next((k for k, oe in enumerate(left) if _same_point(oe.start, out[-1].end)), None)
        if k is None:
            break
        out.append(left.pop(k))
    if left or not _same_point(out[-1].end, out[0].start):
        raise UnmappedFace("a loop that does not close")
    return out


def _same_point(a, b) -> bool:
    return float(np.max(np.abs(np.asarray(a, dtype=float) - np.asarray(b, dtype=float)))) <= _SAME_POINT


def _edge_key(a, b) -> frozenset:
    return frozenset(tuple(round(float(c), 6) + 0.0 for c in p) for p in (a, b))
