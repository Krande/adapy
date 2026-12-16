"""Face catalogue and 2D helpers of the plate extraction.

Every planar face of the input solid(s) is read once through the CadBackend: its outward normal
(``face_infos`` gives the surface normal only, so the sign is fixed by an inside/outside probe), its
plane level along a canonical axis, its boundary loops as a 2D polygon in the axis' frame, and its
circular edges (kept so the outlines can carry exact arcs again). Normals are clustered into
directions; each direction has one 2D frame shared by every face, slab and plate along it.

2D work is done in shapely on a fixed precision grid (``grid``) so that faces sharing an edge share
its coordinates exactly.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import numpy as np
import shapely
from shapely.geometry import MultiPolygon, Point, Polygon
from shapely.geometry.polygon import orient

from ..geom.facade import Kernel

ARC_SAMPLES = 33  # samples per circular/curved edge when a loop is read


def canonical_axis(n) -> np.ndarray:
    """Unit ``n`` with the sign that makes its largest component (first on ties) positive."""
    a = np.asarray(n, float)
    a = a / np.linalg.norm(a)
    i = int(np.argmax(np.round(np.abs(a), 9)))
    return -a if a[i] < 0 else a


@dataclass
class Frame:
    """A direction (``axis``, canonical sign) and its in-plane frame. World point ``W`` maps to
    ``(W.xdir, W.ydir)`` in 2D and ``W.axis`` along the axis (the frame origin is the world origin)."""

    id: int
    axis: np.ndarray
    xdir: np.ndarray
    ydir: np.ndarray

    @classmethod
    def from_axis(cls, id_: int, axis) -> "Frame":
        a = canonical_axis(axis)
        e = np.eye(3)[int(np.argmin(np.abs(a)))]
        x = e - float(e @ a) * a
        x /= np.linalg.norm(x)
        return cls(id_, a, x, np.cross(a, x))

    def to2d(self, pts) -> np.ndarray:
        P = np.asarray(pts, float).reshape(-1, 3)
        return np.c_[P @ self.xdir, P @ self.ydir]

    def level(self, pts) -> np.ndarray:
        return np.asarray(pts, float).reshape(-1, 3) @ self.axis

    def to3d(self, uv, h: float) -> np.ndarray:
        uv = np.asarray(uv, float).reshape(-1, 2)
        return uv[:, :1] * self.xdir + uv[:, 1:] * self.ydir + float(h) * self.axis


@dataclass
class FaceRec:
    """One planar face of the input."""

    index: int
    solid: int
    frame: int
    side: int  # +1: outward normal along the frame axis (a "top"), -1: against it (a "bottom")
    level: float
    area: float
    poly: Polygon | MultiPolygon
    circles: list[tuple[float, float, float]] = field(default_factory=list)  # (cx, cy, r) in 2D


@dataclass
class Catalogue:
    frames: list[Frame]
    faces: list[FaceRec]
    curved_area: float = 0.0  # area of non-planar faces (not paired: a later phase)
    curved_faces: int = 0


def frame_for(frames: list[Frame], n, angle_tol: float) -> Frame:
    a = canonical_axis(n)
    cos_tol = math.cos(angle_tol)
    for fr in frames:
        if abs(float(fr.axis @ a)) >= cos_tol:
            return fr
    fr = Frame.from_axis(len(frames), a)
    frames.append(fr)
    return fr


def _chain(polylines: list[np.ndarray], tol: float) -> list[np.ndarray]:
    """Closed rings from unordered edge polylines (each from its start to its end)."""
    left = [p for p in polylines if len(p) >= 2]
    rings = []
    while left:
        ring = [left.pop(0)]
        for _ in range(len(left) + 1):
            end, start = ring[-1][-1], ring[0][0]
            if np.linalg.norm(end - start) <= tol and len(ring) > 0 and sum(len(r) for r in ring) > 2:
                break
            hit = None
            for j, q in enumerate(left):
                if np.linalg.norm(q[0] - end) <= tol:
                    hit = (j, q)
                    break
                if np.linalg.norm(q[-1] - end) <= tol:
                    hit = (j, q[::-1])
                    break
            if hit is None:
                break
            left.pop(hit[0])
            ring.append(hit[1])
        pts = np.vstack([r[:-1] for r in ring])
        if len(pts) >= 3:
            rings.append(pts)
    return rings


def face_loops(kernel: Kernel, face, tol: float = 1e-7) -> tuple[list[np.ndarray], list[tuple]]:
    """The boundary loops (3D point rings) of a face and its circular edges as ``(centre, radius)``."""
    bk = kernel.backend
    infos = bk.edge_infos(face)
    samples = bk.edge_samples(face, ARC_SAMPLES)
    lines, circles = [], []
    for ei, sm in zip(infos, samples):
        if ei.kind == "line":
            lines.append(np.array([ei.start, ei.end], float))
            continue
        lines.append(np.asarray(sm, float).reshape(-1, 3))
        if ei.kind == "circle" and ei.centre is not None and ei.radius:
            circles.append((np.asarray(ei.centre, float), float(ei.radius)))
    return _chain(lines, tol), circles


def rings_to_polygon(rings2d: list[np.ndarray], grid: float) -> Polygon | MultiPolygon:
    """Even-odd polygon of 2D rings (largest ring the shell)."""
    polys = [Polygon(r) for r in rings2d if len(r) >= 3]
    polys = [p if p.is_valid else p.buffer(0) for p in polys]
    polys = [p for p in polys if not p.is_empty and p.area > 0]
    if not polys:
        return Polygon()
    polys.sort(key=lambda p: -p.area)
    acc = polys[0]
    for p in polys[1:]:
        acc = shapely.symmetric_difference(acc, p, grid_size=grid)
    return shapely.set_precision(acc, grid)


def catalogue(
    kernel: Kernel,
    solids: list,
    *,
    angle_tol: float,
    grid: float,
    frames: list[Frame] | None = None,
) -> Catalogue:
    """Read every planar face of ``solids`` (outward normal, level, 2D polygon, circles)."""
    bk = kernel.backend
    frames = frames if frames is not None else []
    out: list[FaceRec] = []
    curved_area, curved = 0.0, 0
    k = 0
    for si, solid in enumerate(solids):
        faces = bk.faces(solid)
        infos = bk.face_infos(solid)
        mp = kernel.mass_props([solid])
        bb = np.asarray(mp.bboxes[0], float)
        eps = max(1e-7, 1e-6 * float(np.linalg.norm(bb[3:] - bb[:3])))
        planar, probes = [], []
        for f, fi in zip(faces, infos):
            if fi.kind != "plane" or fi.normal is None:
                curved_area += float(fi.area)
                curved += 1
                continue
            n = np.asarray(fi.normal, float)
            n /= np.linalg.norm(n)
            rings, circles = face_loops(kernel, f)
            # a point on the face (not in a hole): the representative point of its own polygon
            loc = Frame.from_axis(-1, n)
            lvl = float(np.mean([loc.level(r).mean() for r in rings])) if rings else 0.0
            lp = rings_to_polygon([loc.to2d(r) for r in rings], grid)
            p = loc.to3d(lp.representative_point().coords[0], lvl)[0] if not lp.is_empty else kernel.face_point(f)
            planar.append((f, fi, n, rings, circles))
            probes += [p + eps * n, p - eps * n]
        if not planar:
            continue
        inside = kernel.inside(solid, np.asarray(probes))
        for j, (f, fi, n, rings, circles) in enumerate(planar):
            out_side, in_side = bool(inside[2 * j]), bool(inside[2 * j + 1])
            if out_side == in_side:  # both or neither: not a boundary face of this solid here
                continue
            n_out = -n if out_side else n
            fr = frame_for(frames, n_out, angle_tol)
            side = 1 if float(n_out @ fr.axis) > 0 else -1
            level = float(np.mean([fr.level(r).mean() for r in rings]))
            poly = rings_to_polygon([fr.to2d(r) for r in rings], grid)
            circ2 = [
                (*fr.to2d(c)[0], r)
                for c, r in circles
                if abs(abs(float(np.dot(n_out, fr.axis))) - 1.0) < 1e-6  # circle in the face's plane
            ]
            out.append(FaceRec(k, si, fr.id, side, level, float(fi.area), poly, circ2))
            k += 1
    return Catalogue(frames, out, curved_area, curved)


# ---- 2D helpers ---------------------------------------------------------------------------------


def polys(g) -> list[Polygon]:
    """The polygons of a geometry (empty list when empty)."""
    if g is None or g.is_empty:
        return []
    if isinstance(g, Polygon):
        return [g]
    return [p for p in getattr(g, "geoms", []) if isinstance(p, Polygon) and not p.is_empty]


def clean(g, eps: float, grid: float):
    """Drop slivers narrower than ``2 eps`` (a mitred opening) and snap to the grid."""
    if g is None or g.is_empty:
        return Polygon()
    o = g.buffer(-eps, join_style="mitre", mitre_limit=10.0).buffer(eps, join_style="mitre", mitre_limit=10.0)
    o = shapely.intersection(o, g.buffer(0), grid_size=grid)  # an opening never grows the shape
    return shapely.set_precision(MultiPolygon(polys(o)) if len(polys(o)) != 1 else polys(o)[0], grid)


def close(g, eps: float, grid: float):
    """Close cracks narrower than ``2 eps`` (a mitred closing) and snap to the grid."""
    if g is None or g.is_empty:
        return Polygon()
    c = g.buffer(eps, join_style="mitre", mitre_limit=10.0).buffer(-eps, join_style="mitre", mitre_limit=10.0)
    return shapely.set_precision(c, grid)


def width(p: Polygon) -> float:
    """Twice the radius of the largest inscribed circle: the narrowest in-plane extent."""
    if p.is_empty:
        return 0.0
    tol = max(1e-7, 1e-4 * math.sqrt(p.area))
    return 2.0 * float(shapely.maximum_inscribed_circle(p, tol).length)


def sample_points(p: Polygon, n: int = 5) -> np.ndarray:
    """``n`` points strictly inside ``p`` (its representative point first)."""
    out = [p.representative_point().coords[0]]
    rng = np.random.default_rng(0)
    x0, y0, x1, y1 = p.bounds
    shrunk = p.buffer(-0.05 * width(p))
    tries = 0
    while len(out) < n and tries < 50 * n:
        q = rng.uniform((x0, y0), (x1, y1))
        tries += 1
        if shrunk.contains(Point(q)):
            out.append(tuple(q))
    return np.asarray(out, float)


# ---- outlines -> PlateSpec corners (with exact arcs) --------------------------------------------


def _drop_collinear(pts: list, keep: set[int], tol: float) -> list[int]:
    idx = list(range(len(pts)))
    changed = True
    while changed and len(idx) > 3:
        changed = False
        for j in range(len(idx)):
            i = idx[j]
            if i in keep:
                continue
            a, b, c = np.asarray(pts[idx[j - 1]]), np.asarray(pts[i]), np.asarray(pts[idx[(j + 1) % len(idx)]])
            ac = c - a
            L = float(np.linalg.norm(ac))
            if L < 1e-15:
                continue
            d = abs(float(ac[0] * (b - a)[1] - ac[1] * (b - a)[0])) / L
            if d <= tol and float((b - a) @ ac) > 0 and float((c - b) @ ac) > 0:
                idx.pop(j)
                changed = True
                break
    return idx


def ring_to_corners(
    coords,
    circles: list[tuple[float, float, float]],
    *,
    tol: float = 1e-6,
    max_step_deg: float = 20.0,
) -> tuple[tuple[float, ...], ...]:
    """A closed 2D ring -> PlateSpec corners. Runs of 3+ consecutive points on one of ``circles``
    (steps <= ``max_step_deg``) become centre-marker arcs (``(cx, cy, -r)``, split <= 90 deg); other
    points are kept as corners with collinear ones dropped."""
    P = [tuple(map(float, c)) for c in coords]
    if len(P) > 1 and math.dist(P[0], P[-1]) < 1e-12:
        P = P[:-1]
    n = len(P)
    if n < 3:
        return tuple(P)
    on = [-1] * n
    for ci, (cx, cy, r) in enumerate(circles):
        rt = tol + 1e-5 * r
        for i, p in enumerate(P):
            if on[i] < 0 and abs(math.hypot(p[0] - cx, p[1] - cy) - r) <= rt:
                on[i] = ci

    def ang(i, ci):
        cx, cy, _ = circles[ci]
        return math.atan2(P[i][1] - cy, P[i][0] - cx)

    def step_ok(i, j, ci):
        d = abs((ang(j, ci) - ang(i, ci) + math.pi) % (2 * math.pi) - math.pi)
        return 0 < d <= math.radians(max_step_deg)

    # arc links i -> i+1 where both are on the same circle with a small angular step
    link = [on[i] >= 0 and on[i] == on[(i + 1) % n] and step_ok(i, (i + 1) % n, on[i]) for i in range(n)]
    if all(link):  # a full circle
        ci = on[0]
        q = [0, n // 4, n // 2, (3 * n) // 4]
        cx, cy, r = circles[ci]
        out: list[tuple[float, ...]] = []
        for i in q:
            out += [P[i], (cx, cy, -r)]
        return tuple(out)
    # rotate so that index 0 starts a link run or is a plain corner
    s0 = next(i for i in range(n) if not link[i - 1])
    P = P[s0:] + P[:s0]
    on = on[s0:] + on[:s0]
    link = link[s0:] + link[:s0]
    runs = []  # (i0, i1, ci): an arc through P[i0..i1]; link[n - 1] is False so i1 < n
    i = 0
    while i < n:
        if link[i]:
            j = i
            while link[j]:
                j += 1
            if j - i >= 2:  # 3+ points
                runs.append((i, j, on[i]))
            i = j
        else:
            i += 1
    in_run = {k for i0, i1, _ in runs for k in range(i0 + 1, i1)}
    keep = {i0 for i0, _, _ in runs} | {i1 for _, i1, _ in runs}
    plain = [i for i in range(n) if i not in in_run]
    kept = _drop_collinear([P[i] for i in plain], {plain.index(k) for k in keep}, tol)
    run_at = {i0: (i1, ci) for i0, i1, ci in runs}
    out = []
    quarter = math.radians(90.0) + 1e-9
    for i in (plain[k] for k in kept):
        out.append(P[i])
        if i in run_at:
            i1, ci = run_at[i]
            cx, cy, r = circles[ci]
            last, acc = i, 0.0
            for a in range(i, i1):
                d = abs((ang(a + 1, ci) - ang(a, ci) + math.pi) % (2 * math.pi) - math.pi)
                if acc + d > quarter and a != last:
                    out += [(cx, cy, -r), P[a]]
                    last, acc = a, 0.0
                acc += d
            out.append((cx, cy, -r))
    return tuple(out)


def polygon_to_outline(p: Polygon, circles, tol: float = 1e-6):
    """``(corners, holes)`` of a polygon for a PlateSpec (outer counter-clockwise)."""
    p = orient(p, 1.0)
    outer = ring_to_corners(p.exterior.coords, circles, tol=tol)
    holes = tuple(ring_to_corners(r.coords, circles, tol=tol) for r in p.interiors)
    return outer, holes


def outline_polygon(corners, holes=()) -> Polygon:
    """The 2D polygon of PlateSpec corners/holes (arcs sampled)."""
    from ..geom.outline import corners_to_loop

    def ring(c):
        lp = corners_to_loop(c, negative_radius="center")
        return lp.points(arc_pts=16)

    shell = Polygon(ring(corners))
    if not shell.is_valid:
        shell = shell.buffer(0)
    for h in holes:
        hp = Polygon(ring(h))
        shell = shell.difference(hp if hp.is_valid else hp.buffer(0))
    return shell


def shared_boundary_fraction(piece: Polygon, other, tol: float) -> float:
    """Fraction of ``piece``'s boundary within ``tol`` of ``other``."""
    if piece.is_empty or other is None or other.is_empty:
        return 0.0
    b = piece.boundary
    L = float(b.length)
    if L <= 0:
        return 0.0
    return float(b.intersection(other.buffer(tol, join_style="mitre")).length) / L


__all__ = [
    "ARC_SAMPLES",
    "Catalogue",
    "FaceRec",
    "Frame",
    "canonical_axis",
    "catalogue",
    "clean",
    "close",
    "face_loops",
    "frame_for",
    "outline_polygon",
    "polygon_to_outline",
    "polys",
    "ring_to_corners",
    "rings_to_polygon",
    "sample_points",
    "shared_boundary_fraction",
    "width",
]
