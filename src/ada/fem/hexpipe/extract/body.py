"""One body back to its description: a plate's outline, thickness and cutters, or a sweep direction.

:func:`extract_plates <ada.fem.hexpipe.extract.api.extract_plates>` finds the plates that fill a fused
part, on a snapped 2D grid. This module reads ONE body and gives a description only when that
description builds the same body again: lines and arcs come from the body's own edges, and what the
outline and the thickness do not say (bevels, notches part way through) becomes cutters.

* :func:`compare_solids`: how far two solids are apart (:class:`Fit`), by distances and never by the
  size of the coordinates.
* :func:`plate_of_solid`: the :class:`~ada.fem.hexpipe.models.PlateSpec` of a plate, or the reason
  there is none.
* :func:`sweep_of_solid`: the direction a constant profile (a beam, with or without cut-outs) runs along.

Everything is in metres.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Mapping

import numpy as np

from ada.cad import POINT_IN, POINT_ON, POINT_OUT
from ada.geom.booleans import BoolOpEnum

from ..geom.facade import Kernel
from ..input.build import DefeatureOptions, OutlineOptions, build_bodies
from ..models import PlateSpec
from .corners import outline_corners
from .faces import canonical_axis

#: Two bodies are the same when nothing on one is further than this (m) from the other: the fuzzy value the
#: partition's own builder cuts a plate with, so a plate is not built more exactly than this.
FIT_TOL = 1e-5
#: A body states how exactly its faces and edges meet (its largest tolerance). Where that is more than
#: :data:`FIT_TOL` it is compared to no more than that, up to this distance (m).
FIT_TOL_MAX = 2e-5
#: A body is a plate (or a beam) when at least this share of its outline runs right through it. Below it
#: the "cut-outs" are most of the body, as on an I-section read as one thick plate.
MIN_FILL = 0.5
#: How far (m) a plane cutter reaches past the body, tried in turn until it touches nothing else of it.
_CUTTER_REACH = (0.1, 0.03, 0.01, 0.003)
#: Faces closer than this (m) are one where a body is cut to pieces here, as where the partition cuts a plate.
_FUZZY = 1e-5
#: Points per edge where two bodies are compared.
_EDGE_POINTS = 9


def raw_options() -> DefeatureOptions:
    """How the pipeline builds a body as it is given."""
    return DefeatureOptions(outline=OutlineOptions(negative_radius="center"))


class NotRecognised(ValueError):
    """The body is no plate, worded for the import report."""


# ---- comparing two bodies -----------------------------------------------------------------------


@dataclass(frozen=True)
class Fit:
    """How well one solid fits another. ``deviation`` is the smallest tried distance (m) within which all
    edges of each lie on the other's surface (inf: beyond ``tol``)."""

    volume_delta: float
    centre_shift: float
    box_shift: float
    deviation: float
    ok: bool
    why: str = ""


def fit_tolerance(kernel: Kernel, solid) -> float:
    """The distance ``solid`` is defined to: :data:`FIT_TOL`, or its own tolerance where that is larger."""
    return min(max(FIT_TOL, float(kernel.backend.max_tolerance(solid))), FIT_TOL_MAX)


def solid_samples(bk, solid) -> np.ndarray:
    """Points along every edge of ``solid``, (n, 3)."""
    return np.vstack([np.asarray(s, float).reshape(-1, 3) for s in bk.edge_samples(solid, _EDGE_POINTS)])


#: The directions a point's surroundings are looked at in: faces, edges and corners of a cube.
_AROUND = np.array([(i, j, k) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (-1, 0, 1) if (i, j, k) != (0, 0, 0)])
_AROUND = _AROUND / np.linalg.norm(_AROUND, axis=1)[:, None]


def on_surface(kernel: Kernel, solid, pts: np.ndarray, tol: float) -> np.ndarray:
    """Which of ``pts`` lie within ``tol`` of the surface of ``solid``: the kernel says so, or the points at
    ``tol`` round it are partly inside and partly outside (the kernel's answer is unsure at sharp corners)."""
    pts = np.asarray(pts, float).reshape(-1, 3)
    on = kernel.classify(solid, pts, tol) == POINT_ON
    rest = np.flatnonzero(~on)
    if len(rest):
        toward = np.asarray(kernel.backend.center_of_mass(solid), float) - pts[rest]
        toward /= np.maximum(np.linalg.norm(toward, axis=1), 1e-12)[:, None]
        steps = np.concatenate([np.repeat(_AROUND[None], len(rest), 0), toward[:, None], -toward[:, None]], axis=1)
        state = kernel.classify(solid, (pts[rest][:, None] + tol * steps).reshape(-1, 3), 1e-9).reshape(len(rest), -1)
        on[rest] = ((state != POINT_OUT).any(1)) & ((state != POINT_IN).any(1))
    return on


def _outside(kernel: Kernel, solid, pts: np.ndarray, tol: float) -> bool:
    """Whether one of ``pts`` is outside ``solid`` by more than ``tol``."""
    out = pts[kernel.classify(solid, pts, tol) == POINT_OUT]
    return bool(len(out)) and not on_surface(kernel, solid, out, tol).all()


def compare_solids(kernel: Kernel, a, b, tol: float | None = None) -> Fit:
    """:class:`Fit` of the solids ``a`` and ``b``: volume (within ``tol`` over the surface), centre of mass,
    bounding box, and the largest deviation of one's edges from the other's surface. ``tol``: default the
    :func:`fit_tolerance` of ``a``."""
    bk = kernel.backend
    tol = fit_tolerance(kernel, a) if tol is None else tol
    va, vb = abs(float(bk.volume(a))), abs(float(bk.volume(b)))
    dv = vb - va
    area = max(float(bk.area(a)), float(bk.area(b)))
    shift = math.dist(tuple(map(float, bk.center_of_mass(a))), tuple(map(float, bk.center_of_mass(b))))
    # a kernel's box is padded by the tolerances of the shape
    slack = float(bk.max_tolerance(a)) + float(bk.max_tolerance(b))
    box = float(np.abs(np.asarray(bk.bbox(a), float) - np.asarray(bk.bbox(b), float)).max())

    def result(deviation: float, why: str = "") -> Fit:
        return Fit(dv, shift, box, deviation, not why, why)

    if abs(dv) > tol * area:
        return result(math.inf, f"volume differs by {dv * 1e6:+.4g} cm3 ({dv / va:+.2e})")
    if box > tol + slack:
        return result(math.inf, f"bounding box differs by {box * 1e3:.4g} mm")
    size = float(np.linalg.norm(np.subtract(bk.bbox(a)[3:], bk.bbox(a)[:3])))
    if shift > tol * area * size / va:  # what a surface moved by ``tol`` can do to it
        return result(math.inf, f"centre of mass differs by {shift * 1e3:.4g} mm")
    pa, pb = solid_samples(bk, a), solid_samples(bk, b)
    for level in sorted({min(v, tol) for v in (1e-7, 1e-6, FIT_TOL, tol)}):
        if on_surface(kernel, b, pa, level).all() and on_surface(kernel, a, pb, level).all():
            return result(level)
    return result(math.inf, f"an edge is more than {tol * 1e3:.3g} mm off the other body")


# ---- the planes and levels of a body ------------------------------------------------------------


def _unit(v) -> np.ndarray:
    v = np.asarray(v, float)
    return v / np.linalg.norm(v)


@dataclass
class _Plane:
    face: Any
    normal: np.ndarray
    points: np.ndarray
    area: float


def _planes(bk, shape) -> list[_Plane]:
    """The planar faces of ``shape``, largest first, with points along their edges."""
    out = []
    for f, info in zip(bk.faces(shape), bk.face_infos(shape)):
        if info.kind != "plane":
            continue
        pts = solid_samples(bk, f)
        if info.normal is not None:
            n = _unit(info.normal)
        else:  # some faces with curved edges carry no plane: fit it to the edges
            n = np.linalg.svd(pts - pts.mean(0), full_matrices=False)[2][2]
        out.append(_Plane(f, n, pts, float(info.area)))
    return sorted(out, key=lambda p: -p.area)


def _solids(bk, shape) -> list:
    return [s for s in (bk.solids(shape) or []) if abs(float(bk.volume(s))) > 0]


def _split(bk, a, b) -> tuple[list, list]:
    """The solids of ``a`` outside ``b``, and those inside it. Cut the way the partition cuts, with faces closer
    than :data:`_FUZZY` read as one: the kernel's exact boolean can fail, or end the process, where two bodies
    have nearly the same faces, and here they always do."""
    cells = bk.fragment(bk.copy_shapes([a, b]), _FUZZY)
    of_a = [(piece, 1 in origin) for piece, origin in zip(cells.pieces, cells.origins) if 0 in origin]
    return tuple([s for piece, shared in of_a if shared == want for s in _solids(bk, piece)] for want in (False, True))


def _volume(bk, solids: list) -> float:
    return sum(abs(float(bk.volume(s))) for s in solids)


def _caps(planes: list[_Plane], n: np.ndarray, base: np.ndarray, level: float, tol: float) -> list[_Plane]:
    return [p for p in planes if np.abs((p.points - base) @ n - level).max() <= tol]


@dataclass
class _Slab:
    """A direction in which a body lies between two of its planar faces."""

    normal: np.ndarray
    origin: np.ndarray  # on the lower plane, at the corner of the body's box, so the outline's numbers are small
    x: np.ndarray
    y: np.ndarray
    thickness: float
    lower: list[_Plane]
    upper: list[_Plane]

    def lift(self, u: float, v: float, w: float = 0.0) -> tuple[float, float, float]:
        return tuple(map(float, self.origin + u * self.x + v * self.y + w * self.normal))


def _thinnest_slab(bk, planes: list[_Plane], pts: np.ndarray, tol: float) -> _Slab | None:
    best = None
    seen: list[np.ndarray] = []
    for p in planes:
        n = canonical_axis(p.normal)
        if any(np.linalg.norm(n - m) < 1e-7 for m in seen):
            continue
        seen.append(n)
        h = (pts - p.points[0]) @ n
        lo, hi = float(h.min()), float(h.max())
        if best is not None and hi - lo >= best[2] - tol:
            continue
        lower, upper = (_caps(planes, n, p.points[0], z, tol) for z in (lo, hi))
        if hi - lo > tol and lower and upper:
            best = (n, p.points[0] + lo * n, hi - lo, lower, upper)
    if best is None:
        return None
    n, base, thickness, lower, upper = best
    edges = [e for e in bk.edge_infos(lower[0].face) if e.kind == "line"]
    if edges:
        longest = max(edges, key=lambda e: e.length)
        x = np.asarray(longest.end, float) - np.asarray(longest.start, float)
    else:
        x = np.eye(3)[int(np.argmin(np.abs(n)))]
    x = canonical_axis(x - float(x @ n) * n)
    y = np.cross(n, x)
    flat = pts - base
    return _Slab(n, base + (flat @ x).min() * x + (flat @ y).min() * y, x, y, thickness, lower, upper)


# ---- the outline --------------------------------------------------------------------------------


def _fuse(bk, prisms: list) -> list:
    acc = prisms[0]
    for p in prisms[1:]:
        u = bk.fuse_unify(acc, p)
        acc = u if u is not None else bk.unify_coplanar_faces(bk.boolean(BoolOpEnum.UNION, acc, p))
    return _solids(bk, bk.unify_same_domain(acc, 1e-6) if len(prisms) > 1 else acc)


def _shadow(bk, plane: _Plane, slab: _Slab, tol: float):
    """The prism through the slab over ``plane`` seen along the slab's normal; None for a face that stands on
    edge or is seen thinner than ``tol``. A sloping face must have straight edges only: a circle seen at an
    angle is an ellipse."""
    slope = abs(float(plane.normal @ slab.normal))
    if slope * plane.area <= tol * sum(e.length for e in bk.edge_infos(plane.face)):
        return None
    loops = []
    for wire in bk.wires(plane.face):
        loop = _segments(bk, wire, slab, tol)
        if slope < 1.0 - 1e-6 and any(hasattr(s, "midpoint") for s in loop):
            raise NotRecognised("a sloping face with a curved edge reaches outside both plate faces")
        loops.append([tuple(slab.lift(*q) for q in _through(s)) for s in loop])
    return bk.extrude(bk.face_from_loops(loops), slab.normal * slab.thickness)


def _through(segment) -> list:
    """The 2D points a segment is drawn through."""
    ends = [segment.p1[:2], segment.p2[:2]]
    return [ends[0], segment.midpoint[:2], ends[1]] if hasattr(segment, "midpoint") else ends


def _outline_prism(kernel: Kernel, solid, slab: _Slab, planes: list[_Plane], tol: float):
    """The prism of the slab's thickness over the body's outline: the smallest one along the normal that
    holds the whole body. Built from the plate faces, and from sloping faces only where those reach
    beyond both."""
    bk = kernel.backend
    pts = solid_samples(bk, solid)

    def holds(prisms: list):
        try:
            joined = _fuse(bk, prisms)
        except Exception:  # noqa: BLE001 - the next candidate may still do
            return None
        if len(joined) != 1 or _outside(kernel, joined[0], pts, tol):
            return None
        # nothing of the body sticks out where none of its edges do and no edge of the prism runs inside it
        edges = solid_samples(bk, joined[0])
        inside = edges[kernel.classify(solid, edges, tol) == POINT_IN]
        return joined[0] if not len(inside) or on_surface(kernel, solid, inside, tol).all() else None

    low = [_shadow(bk, p, slab, tol) for p in slab.lower]
    high = [_shadow(bk, p, slab, tol) for p in slab.upper]
    for prisms in (low, high, low + high):
        prism = holds(prisms)
        if prism is not None:
            return prism
    if any(k not in ("plane", "cylinder") for k in (bk.face_surface_type(f) for f in bk.faces(solid))):
        raise NotRecognised("a curved face that is no cylinder reaches outside both plate faces")
    caps = {id(p) for p in slab.lower + slab.upper}
    sloping = [_shadow(bk, p, slab, tol) for p in planes if id(p) not in caps]
    prism = holds(low + high + [s for s in sloping if s is not None])
    if prism is None:
        raise NotRecognised("no single outline holds the whole body")
    return prism


def _straight(pts: np.ndarray, tol: float) -> bool:
    """Whether an edge's points lie on its chord: a cut leaves straight edges written as splines, or bent by
    the cut's own tolerance."""
    chord = pts[-1] - pts[0]
    length = float(np.linalg.norm(chord))
    return length > 1e-9 and float(np.linalg.norm(np.cross(pts - pts[0], chord / length), axis=1).max()) <= tol


def _ring(bk, wire, tol: float) -> list[tuple[str, np.ndarray, np.ndarray, np.ndarray]]:
    """The edges of a closed wire end to end: ``(kind, start, end, mid)``."""
    left = [
        (
            "line" if _straight(np.asarray(pts, float).reshape(-1, 3), tol) else e.kind,
            np.asarray(e.start, float),
            np.asarray(e.end, float),
            np.asarray(e.mid, float),
        )
        for e, pts in zip(bk.edge_infos(wire), bk.edge_samples(wire, _EDGE_POINTS))
        if e.length > 1e-9
    ]
    ring = [left.pop(0)]
    while left:
        at = ring[-1][2]
        d = [min(np.linalg.norm(e[1] - at), np.linalg.norm(e[2] - at)) for e in left]
        kind, a, b, m = left.pop(int(np.argmin(d)))
        if min(d) > 1e-5:
            raise NotRecognised("the outline is not one closed loop")
        ring.append((kind, a, b, m) if np.linalg.norm(a - at) <= np.linalg.norm(b - at) else (kind, b, a, m))
    if len(ring) > 1 and np.linalg.norm(ring[-1][2] - ring[0][1]) > 1e-5:
        ring[0] = (ring[0][0], ring[0][2], ring[0][1], ring[0][3])  # the first edge ran the other way
        if np.linalg.norm(ring[1][1] - ring[0][2]) > 1e-5:
            raise NotRecognised("the outline is not one closed loop")
    # edges meet within the body's tolerance: here they meet exactly
    return [(kind, ring[i - 1][2] if len(ring) > 1 else a, b, m) for i, (kind, a, b, m) in enumerate(ring)]


def _segments(bk, wire, slab: _Slab, tol: float) -> list:
    """The wire as 2D lines and arcs in the plate's frame. A full circle is three arcs of it."""
    from ada.api.curves import ArcSegment, LineSegment

    def flat(p):
        d = np.asarray(p, float) - slab.origin
        return float(d @ slab.x), float(d @ slab.y)

    out = []
    for kind, a, b, m in _ring(bk, wire, tol):
        a2, b2, m2 = flat(a), flat(b), flat(m)
        if kind == "line":
            out.append(LineSegment(a2, b2))
        elif kind != "circle":
            raise NotRecognised("the outline has an edge that is neither a line nor a circle")
        elif math.dist(a2, b2) > 1e-9:
            out.append(ArcSegment(a2, b2, midpoint=m2))
        else:
            c, r = (0.5 * (a2[0] + m2[0]), 0.5 * (a2[1] + m2[1])), 0.5 * math.dist(a2, m2)
            t0 = math.atan2(a2[1] - c[1], a2[0] - c[0])
            p = [
                (c[0] + r * math.cos(t0 + k * math.pi / 3), c[1] + r * math.sin(t0 + k * math.pi / 3)) for k in range(7)
            ]
            p[6] = p[0]
            out += [ArcSegment(p[k], p[k + 2], midpoint=p[k + 1]) for k in (0, 2, 4)]
    return out


def _loop_area(segments: list) -> float:
    pts = np.array([q for s in segments for q in _through(s)[:-1]], float)
    return 0.5 * float(np.sum(pts[:, 0] * np.roll(pts[:, 1], -1) - np.roll(pts[:, 0], -1) * pts[:, 1]))


def _reversed(segments: list) -> list:
    from ada.api.curves import ArcSegment, LineSegment

    return [
        ArcSegment(s.p2, s.p1, midpoint=s.midpoint) if isinstance(s, ArcSegment) else LineSegment(s.p2, s.p1)
        for s in reversed(segments)
    ]


# ---- the cutters --------------------------------------------------------------------------------


def _box(kernel: Kernel, pts: np.ndarray, frame: np.ndarray, reach: float):
    """The box along ``frame``'s rows round ``pts``, ``reach`` larger on every side."""
    bk = kernel.backend
    c = pts.mean(0)
    q = (pts - c) @ frame.T
    lo, hi = q.min(0) - reach, q.max(0) + reach
    p = [
        c + u * frame[0] + v * frame[1] + lo[2] * frame[2]
        for u, v in ((lo[0], lo[1]), (hi[0], lo[1]), (hi[0], hi[1]), (lo[0], hi[1]))
    ]
    face = bk.face_from_loops([[(tuple(p[i]), tuple(p[(i + 1) % 4])) for i in range(4)]])
    return bk.extrude(face, frame[2] * float(hi[2] - lo[2]))


def _face_on(kernel: Kernel, face, body, tol: float) -> bool:
    """Whether ``face``, its edges and its inside, lies on the surface of ``body``."""
    bk = kernel.backend
    if not on_surface(kernel, body, solid_samples(bk, face), tol).all():
        return False
    # triangles are single precision: take them at the origin, wherever the body is
    centre = np.asarray(bk.edge_samples(face, 2)[0], float).reshape(-1, 3)[0]
    away = np.eye(4)
    away[:3, 3] = -centre
    m = bk.tessellate(bk.transform(face, away), 0.2 * tol)
    p = np.asarray(m.positions, float).reshape(-1, 3) + centre
    idx = getattr(m, "indices", None)
    tri = p[np.asarray(idx if idx is not None else m.faces, np.int64).reshape(-1, 3)]
    size = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    middles = tri[np.argsort(-size)[:9]].mean(1)
    return bool(len(middles)) and bool(on_surface(kernel, body, middles, tol).all())


def _cutters(kernel: Kernel, piece, solid, prism, frame: np.ndarray, tol: float) -> list:
    """The tools that take ``piece`` off the outline's prism. Where only planes bound it inside the plate, they
    are blocks behind those planes that reach past the plate, as a cutter is drawn: the partition moves
    outlines by fractions of a millimetre, and a tool that ends flush would leave a skin. One block between
    all the planes for a notch, a block behind each plane for a double bevel. Any other piece is its own tool."""
    bk = kernel.backend
    cuts = [f for f in bk.faces(piece) if not _face_on(kernel, f, prism, tol)]
    if not cuts or any(bk.face_surface_type(f) != "plane" for f in cuts):
        return [piece]
    planes = [p for f in cuts for p in _planes(bk, f)]
    pts = solid_samples(bk, piece)
    allowed = tol * float(bk.area(piece))

    def behind(tool, p: _Plane, away):
        side = float((np.asarray(away, float) - p.points[0]) @ p.normal)
        for half in bk.split_by_plane(tool, tuple(p.points[0]), tuple(p.normal)):
            if float((np.asarray(bk.center_of_mass(half), float) - p.points[0]) @ p.normal) * side > 0:
                return half
        raise ValueError("the plane misses the block")

    heights = [(pts - p.points[0]) @ p.normal for p in planes]
    notch = all(h.min() > -tol or h.max() < tol for h in heights)
    inside = kernel.inside_point(piece)
    body = kernel.inside_point(solid)
    for reach in _CUTTER_REACH:
        try:
            block = _box(kernel, pts, frame, reach)
            if notch:
                tool = block
                for p in planes:
                    tool = behind(tool, p, inside)
                tools = [tool]
            else:
                tools = [behind(block, p, 2.0 * p.points[0] - body) for p in planes]
            hit = sum(_volume(bk, _split(bk, t, solid)[1]) for t in tools)
            left = [piece]
            for tool in tools:
                left = [q for s in left for q in _split(bk, s, tool)[0]]
        except Exception:  # noqa: BLE001 - a smaller block, or the piece itself
            continue
        if max(hit, _volume(bk, left)) <= allowed:
            return tools
    return [piece]


def _without_short_edges(corners: list[tuple[float, ...]], shortest: float):
    """``(corners, triangles)`` of a polygon whose edges shorter than ``shortest`` are cut off a sharp corner
    instead, because the builder merges such an edge. Raises where the edge is no cut corner."""
    pts, triangles = [np.asarray(c, float) for c in corners], []
    while True:
        k = next((i for i in range(len(pts)) if np.linalg.norm(pts[(i + 1) % len(pts)] - pts[i]) < shortest), None)
        if k is None:
            return [tuple(map(float, p)) for p in pts], triangles
        a, b = pts[k], pts[(k + 1) % len(pts)]
        u, v = a - pts[k - 1], b - pts[(k + 2) % len(pts)]
        det = u[0] * v[1] - u[1] * v[0]
        t = ((b - a)[0] * v[1] - (b - a)[1] * v[0]) / det if len(pts) > 3 and abs(det) > 1e-12 else -1.0
        s = ((b - a)[0] * u[1] - (b - a)[1] * u[0]) / det if t > 0 else -1.0
        turn = u[0] * (b - a)[1] - u[1] * (b - a)[0]
        if t <= 0 or s <= 0 or turn <= 0:
            raise NotRecognised(f"an outline edge of {np.linalg.norm(b - a) * 1e3:.3g} mm, which the partition merges")
        corner = a + t * u
        triangles.append((a, corner, b))
        pts[k] = corner
        pts.pop((k + 1) % len(pts))


# ---- a plate ------------------------------------------------------------------------------------


def built_solids(kernel: Kernel, spec: PlateSpec) -> list:
    """The solids the partition builds ``spec`` to, as given (no clean-up of the input)."""
    bk = kernel.backend
    built = build_bodies(kernel, [spec], [], raw_options())
    return [s for b in built.bodies if b.shape_brep for s in _solids(bk, bk.deserialize_brep(b.shape_brep))]


def plate_of_solid(
    kernel: Kernel, solid, name: str, metadata: Mapping[str, Any] | None = None, tol: float | None = None
) -> tuple[PlateSpec, Fit]:
    """``solid`` as a plate, and how far the plate built from that description is from it.

    The plate lies between two parallel planar faces in the direction it is thinnest; its outline is the
    smallest one that holds the body, and what the outline holds too much of is cut away by cutters.
    Raises :class:`NotRecognised` with the reason when the body is no plate or the description does not
    build the same body."""
    bk = kernel.backend
    tol = fit_tolerance(kernel, solid) if tol is None else tol
    planes = _planes(bk, solid)
    pts = solid_samples(bk, solid)
    slab = _thinnest_slab(bk, planes, pts, tol)
    if slab is None:
        raise NotRecognised("the body does not lie between two parallel planar faces")
    prism = _outline_prism(kernel, solid, slab, planes, tol)
    fill = abs(float(bk.volume(solid))) / abs(float(bk.volume(prism)))
    if fill < MIN_FILL:
        raise NotRecognised(f"only {fill:.0%} of the outline is filled: a profile, not a plate")
    n = slab.normal
    level = [p for p in _planes(bk, prism) if np.abs((p.points - slab.origin) @ n).max() < 0.1 * slab.thickness]
    if len(level) != 1:
        raise NotRecognised("the outline is not one face")
    top = level[0]
    if slab.thickness > math.sqrt(top.area):
        raise NotRecognised("longer than it is wide: a bar, not a plate")

    loops = [_segments(bk, w, slab, tol) for w in bk.wires(top.face)]
    loops.sort(key=lambda lp: -abs(_loop_area(lp)))
    outer, inner = loops[0] if _loop_area(loops[0]) > 0 else _reversed(loops[0]), loops[1:]

    frame = np.array([slab.x, slab.y, n])
    waste = tol * float(bk.area(solid)) * 1e-3
    pieces = []
    if abs(float(bk.volume(prism))) - abs(float(bk.volume(solid))) > waste:
        pieces = [p for p in _split(bk, prism, solid)[0] if float(bk.volume(p)) > waste]
    cutters = [bk.serialize(c) for p in pieces for c in _cutters(kernel, p, solid, prism, frame, tol)]

    def block(polygon) -> str:
        p3 = [slab.lift(a, b, -0.5 * slab.thickness) for a, b in polygon]
        face = bk.face_from_loops([[(p3[i], p3[(i + 1) % len(p3)]) for i in range(len(p3))]])
        return bk.serialize(bk.extrude(face, n * 2.0 * slab.thickness))

    # Corners with fillets first, as a plate is drawn; then every arc by its centre, which the builder takes as
    # it is; then without its short edges, for an outline of lines only.
    shortest = raw_options().outline.edge_min
    straight = not any(hasattr(s, "midpoint") for s in outer)
    ways = [(True, False), (False, False)] if not straight else [(True, False), (True, True)]
    why = ""
    for fillets, cut_short in ways:
        extra = []
        try:
            corners = outline_corners(outer, fillets=fillets)
            holes = [outline_corners(lp, fillets=fillets) for lp in inner]
            if cut_short:
                corners, triangles = _without_short_edges(corners, shortest)
                extra = [block(t) for t in triangles]
                small = [h for h in holes if all(len(c) == 2 for c in h) and _shortest(h) < shortest]
                holes = [h for h in holes if h not in small]
                extra += [block(h) for h in small]
        except NotRecognised as exc:
            why = str(exc)
            continue
        spec = PlateSpec(
            name=name,
            origin=slab.lift(0.0, 0.0),
            xdir=tuple(map(float, slab.x)),
            normal=tuple(map(float, n)),
            thickness=float(slab.thickness),
            corners=tuple(corners),
            holes=tuple(tuple(h) for h in holes),
            cutters=tuple(cutters + extra),
            metadata=dict(metadata or {}),
        )
        built = built_solids(kernel, spec)
        if len(built) != 1:
            why = f"its description builds {len(built)} bodies"
            continue
        fit = compare_solids(kernel, solid, built[0], tol)
        if fit.ok:
            return spec, fit
        why = f"its description does not build the same body: {fit.why}"
    raise NotRecognised(why)


def _shortest(corners) -> float:
    return min(math.dist(c[:2], corners[(i + 1) % len(corners)][:2]) for i, c in enumerate(corners))


# ---- a beam -------------------------------------------------------------------------------------


def sweep_of_solid(kernel: Kernel, solid, tol: float | None = None) -> tuple[tuple[float, float, float], float] | None:
    """The direction a constant profile runs along through ``solid``, and the share of that profile's prism the
    body fills (1: nothing is cut out of it). None when no direction holds.

    The profile is the largest section between the levels at which the body has corners; the whole body
    must lie inside that profile's prism, and fill at least :data:`MIN_FILL` of it."""
    bk = kernel.backend
    tol = fit_tolerance(kernel, solid) if tol is None else tol
    pts = solid_samples(bk, solid)
    centre = pts.mean(0)
    lengths: list[list] = []  # direction, total straight edge length along it
    for e in bk.edge_infos(solid):
        if e.kind != "line":
            continue
        d = canonical_axis(np.asarray(e.end, float) - np.asarray(e.start, float))
        hit = next((r for r in lengths if np.linalg.norm(r[0] - d) < 1e-6), None)
        if hit is None:
            lengths.append([d, e.length])
        else:
            hit[1] += e.length
    spill = tol * float(bk.area(solid))
    volume = abs(float(bk.volume(solid)))
    best = None
    for d, _ in sorted(lengths, key=lambda r: -r[1])[:4]:
        h = np.sort((pts - centre) @ d)
        levels = h[np.r_[True, np.diff(h) > 1e-4]]
        lo, hi = float(h[0]), float(h[-1])
        try:
            sections = [
                bk.plane_section(solid, tuple(centre + 0.5 * (a + b) * d), tuple(d)) for a, b in zip(levels, levels[1:])
            ]
            mids = [0.5 * (a + b) for a, b in zip(levels, levels[1:])]
            k = max(range(len(sections)), key=lambda i: sections[i].area)
            prisms = [bk.extrude(f, d * s) for f in sections[k].faces for s in (hi - mids[k], lo - mids[k])]
            if not prisms or volume / (sections[k].area * (hi - lo)) < MIN_FILL:
                continue
            outside = [solid]
            for p in prisms:
                outside = [q for s in outside for q in _split(bk, s, p)[0]]
        except Exception:  # noqa: BLE001 - a direction the kernel cannot section is not the one
            continue
        if _volume(bk, outside) <= spill:
            fill = volume / (sections[k].area * (hi - lo))
            if best is None or fill > best[1] + 1e-6:
                best = (tuple(map(float, d)), fill)
    return best


__all__ = [
    "FIT_TOL",
    "FIT_TOL_MAX",
    "Fit",
    "NotRecognised",
    "built_solids",
    "compare_solids",
    "fit_tolerance",
    "plate_of_solid",
    "raw_options",
    "solid_samples",
    "sweep_of_solid",
]
