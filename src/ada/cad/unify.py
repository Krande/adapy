"""Join what a kernel left split: two faces on one plane, two edges on one line or circle.

Such a seam says nothing about the shape, but every consumer of the topology has to respect it: a
swept mesh gets nodes there, on one end of a body and not on the other. Booleans leave seams behind,
and ``ShapeUpgrade_UnifySameDomain`` with its default angular tolerance (1e-12 rad) only joins them
while the coordinates are small: some hundred metres from the origin the rounding of the coordinates
alone turns a millimetre long edge, or a face a few centimetres wide, by more than that.

:func:`unify_same_domain` compares distances instead: two pieces are one when every point of one lies
within ``tolerance`` of the other's plane, line or circle. The faces beside a seam are built again on
their own surfaces, the others are kept, and all of them are sewn into the solid.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import numpy as np

#: Points of the solid closer than this are one vertex (the kernel's vertices carry tolerances).
_VERTEX = 1e-6
_CURVES = ("line", "circle", "ellipse")


@dataclass
class _Edge:
    """One edge of a wire, in the direction the wire runs."""

    curve: Any
    start: np.ndarray
    end: np.ndarray
    t0: float
    t1: float
    fixed: bool  # a seam or degenerated edge, or a curve that is not rebuilt
    v0: int = -1
    v1: int = -1

    def at(self, t: float) -> np.ndarray:
        c = self.curve
        if c.type == "line":
            s = (t - self.t0) / (self.t1 - self.t0)
            return (1.0 - s) * self.start + s * self.end
        a, b = (c.radius, c.radius) if c.type == "circle" else (c.major_radius, c.minor_radius)
        x, y = np.asarray(c.x_direction, float), np.asarray(c.y_direction, float)
        return np.asarray(c.location, float) + a * np.cos(t) * x + b * np.sin(t) * y

    @property
    def mid(self) -> np.ndarray:
        return self.at(0.5 * (self.t0 + self.t1))


@dataclass
class _Face:
    surface: Any
    normal: np.ndarray | None  # of a plane, out of the solid (its sign only matters face to face)
    wires: list[list[_Edge]]
    area: float
    handle: Any  # None: to be built

    @property
    def edges(self):
        return [e for w in self.wires for e in w]


def _read(cad: Any, solid) -> list[_Face]:
    out = []
    for f in cad.faces(solid):
        d = cad.decompose_face(f)
        wires = [
            [
                _Edge(
                    e.curve,
                    np.asarray(e.start, float),
                    np.asarray(e.end, float),
                    float(e.t_start),
                    float(e.t_end),
                    bool(e.seam or e.degenerated or e.curve.type not in _CURVES),
                )
                for e in w
            ]
            for w in d.wires
        ]
        normal = np.asarray(d.surface.axis, float) if d.surface.type == "plane" else None
        if normal is not None and not d.same_sense:
            normal = -normal
        out.append(_Face(d.surface, normal, wires, float(cad.area(f)), f))
    edges = [e for f in out for e in f.edges]
    ends = np.array([p for e in edges for p in (e.start, e.end)], float).reshape(-1, 3)
    ids = np.full(len(ends), -1)
    n = 0
    for i in range(len(ends)):
        if ids[i] < 0:
            ids[(ids < 0) & (np.abs(ends - ends[i]).max(axis=1) <= _VERTEX)] = n
            n += 1
    for i, e in enumerate(edges):
        e.v0, e.v1 = int(ids[2 * i]), int(ids[2 * i + 1])
    return out


# --- faces -----------------------------------------------------------------------------------------


def _twins(a: _Edge, b: _Edge) -> bool:
    """Whether the two are one edge of the solid, met from its two faces."""
    if (a.v0, a.v1) != (b.v1, b.v0) or a.curve.type != b.curve.type or a.fixed or b.fixed:
        return False
    return float(np.abs(a.mid - b.mid).max()) <= _VERTEX


def _one_plane(a: _Face, b: _Face, tol: float) -> bool:
    """Whether the smaller face lies on the larger one's plane, facing the same way. Not the other way
    round: the plane of a narrow face is only as good as the face is wide, and it is not the one kept."""
    if a.normal is None or b.normal is None or float(a.normal @ b.normal) <= 0.0:
        return False
    big, small = (a, b) if a.area >= b.area else (b, a)
    pts = np.array([q for e in small.edges for q in (e.start, e.mid)]) - np.asarray(big.surface.location, float)
    return float(np.abs(pts @ big.normal).max()) <= tol


def _chain(edges: list[_Edge]) -> list[list[_Edge]] | None:
    """Closed wires of ``edges``, the outer one first; None where a vertex leaves a choice."""
    after = {}
    for e in edges:
        if e.v0 in after:
            return None
        after[e.v0] = e
    wires = []
    while after:
        first = next(iter(after))
        w, v = [], first
        while v in after:
            w.append(after.pop(v))
            v = w[-1].v1
        if v != first:
            return None
        wires.append(w)

    def enclosed(w):
        p = np.array([q for e in w for q in (e.start, e.mid)])
        p = p - p[0]
        return float(np.linalg.norm(np.cross(p, np.roll(p, -1, axis=0)).sum(axis=0)))

    return sorted(wires, key=enclosed, reverse=True)


def _join_faces(faces: list[_Face], tol: float) -> list[_Face]:
    by_ends: dict[tuple[int, int], list[tuple[int, _Edge]]] = {}
    for i, f in enumerate(faces):
        for e in f.edges:
            by_ends.setdefault((e.v0, e.v1), []).append((i, e))
    group = list(range(len(faces)))

    def root(i):
        while group[i] != i:
            i = group[i]
        return i

    for i, f in enumerate(faces):
        if f.normal is None or any(e.fixed for e in f.edges):
            continue
        for e in f.edges:
            for j, o in by_ends.get((e.v1, e.v0), ()):
                if j <= i or root(i) == root(j) or any(x.fixed for x in faces[j].edges):
                    continue
                if _twins(e, o) and _one_plane(f, faces[j], tol):
                    group[root(j)] = root(i)
    members: dict[int, list[int]] = {}
    for i in range(len(faces)):
        members.setdefault(root(i), []).append(i)
    out = []
    for m in members.values():
        parts = [faces[i] for i in m]
        big = max(parts, key=lambda f: f.area)
        # a chain of small steps is not one plane
        if len(parts) > 1 and all(_one_plane(big, f, tol) for f in parts if f is not big):
            edges = [e for f in parts for e in f.edges]
            rest = [e for e in edges if not any(o is not e and _twins(e, o) for o in edges)]
            wires = _chain(rest) if rest else None
            if wires:
                parts = [_Face(big.surface, big.normal, wires, sum(f.area for f in parts), None)]
        out.extend(parts)
    return out


# --- edges -----------------------------------------------------------------------------------------


def _continues(a: _Edge, b: _Edge, tol: float) -> bool:
    """Whether ``b``, run after ``a``, continues it on the same line or circle."""
    if a.fixed or b.fixed or a.curve.type != b.curve.type:
        return False
    length = float(np.linalg.norm(b.end - a.start))
    if length <= 10.0 * _VERTEX:  # (joined, the edge would close on itself)
        return False
    if a.curve.type == "line":
        d = (b.end - a.start) / length
        t = float((a.end - a.start) @ d)
        return 0.0 < t < length and float(np.linalg.norm(a.end - a.start - t * d)) <= tol
    if a.curve.type == "circle":
        ca, cb = a.curve, b.curve
        off = float(np.linalg.norm(np.asarray(ca.location, float) - np.asarray(cb.location, float)))
        tilt = ca.radius * float(np.linalg.norm(np.cross(ca.axis, cb.axis)))
        same_way = (a.t1 - a.t0) * (b.t1 - b.t0) * float(np.dot(ca.axis, cb.axis)) > 0.0
        return same_way and max(abs(ca.radius - cb.radius), off, tilt) <= tol
    return False


def _runs(faces: list[_Face], tol: float) -> list[list[list[list[_Edge]]]]:
    """Per face and wire the edges as runs: the edges of a run are one edge in both their faces."""
    uses: dict[int, int] = {}
    for f in faces:
        for e in f.edges:
            for v in (e.v0, e.v1):
                uses[v] = uses.get(v, 0) + 1
    joints: dict[int, list[tuple[int, int, int]]] = {}
    for fi, f in enumerate(faces):
        # the face is built again: on a plane or a cylinder, and with edges the records can carry
        if f.surface.type not in ("plane", "cylinder") or any(e.fixed for e in f.edges):
            continue
        for wi, w in enumerate(f.wires):
            for ei, a in enumerate(w):
                b = w[(ei + 1) % len(w)]
                # an edge is met in both its faces: a vertex of two edges only is an edge end four times
                if b is not a and uses[a.v1] == 4 and _continues(a, b, tol):
                    joints.setdefault(a.v1, []).append((fi, wi, ei))
    on = {p for j in joints.values() if len(j) == 2 and j[0][0] != j[1][0] for p in j}
    out = []
    for fi, f in enumerate(faces):
        wires = []
        for wi, w in enumerate(f.wires):
            n = len(w)
            runs = []
            for i in range(n):
                if (fi, wi, (i - 1) % n) in on:
                    continue
                run, j = [w[i]], i
                while (fi, wi, j) in on:
                    j = (j + 1) % n
                    run.append(w[j])
                runs.append(run)
            wires.append(runs)
        out.append(wires)
    return out


def _record(run: list[_Edge]) -> list[float]:
    """The adacpp edge record of the edges of ``run`` as one."""
    first, last = run[0], run[-1]
    s, e = [float(x) for x in first.start], [float(x) for x in last.end]
    c = first.curve
    if c.type == "line":
        return [0.0, *s, *e]
    if c.type == "ellipse":  # trimmed from its first point to its last, turning about its axis
        axis = [float(x) if first.t1 > first.t0 else -float(x) for x in c.axis]
        ref = [float(x) for x in c.x_direction]
        return [4.0, *(float(x) for x in c.location), *axis, *ref, c.major_radius, c.minor_radius, 1.0, *s, *e]
    if first is last and first.v0 == first.v1:
        axis = [float(x) if first.t1 > first.t0 else -float(x) for x in c.axis]
        ref = [float(x) for x in c.x_direction]
        return [2.0, *(float(x) for x in c.location), *axis, *ref, c.radius, *s]
    half = 0.5 * sum(abs(x.t1 - x.t0) for x in run)
    for x in run:
        sweep = abs(x.t1 - x.t0)
        if half <= sweep:
            return [1.0, *s, *(float(q) for q in x.at(x.t0 + np.sign(x.t1 - x.t0) * half)), *e]
        half -= sweep
    raise ValueError("unify_same_domain: an arc without extent")


def _reversed_record(r: list[float]) -> list[float]:
    if r[0] == 0.0:
        return [0.0, *r[4:7], *r[1:4]]
    if r[0] == 1.0:
        return [1.0, *r[7:10], *r[4:7], *r[1:4]]
    out = [*r[:4], *(-x for x in r[4:7]), *r[7:]]
    if r[0] == 4.0:
        out[13:19] = [*r[16:19], *r[13:16]]
    return out


def _build(cad: Any, f: _Face, runs: list[list[list[_Edge]]]):
    """The face within its joined edges, wound whichever way gives it its area back."""
    s = f.surface
    wires = [[_record(run) for run in w] for w in runs]
    for b in (wires, [[_reversed_record(r) for r in reversed(w)] for w in wires]):
        if s.type == "plane":
            new = cad.build_advanced_face_planar(s.location, s.axis, s.x_direction, b)
        else:
            new = cad.build_advanced_face_cylindrical(s.location, s.axis, s.x_direction, s.radius, b)
        if cad.is_valid(new) and abs(float(cad.area(new)) - f.area) <= 1e-5 * f.area:
            return new
    raise ValueError("unify_same_domain: a face with a joined edge could not be built")


def unify_same_domain(cad: Any, solid, tolerance: float = 1e-7):
    """``solid`` with its split faces and edges joined (``cad``: the ``adacpp.cad`` module); ``solid``
    itself when it has none. Faces are joined on planes, edges on lines and circles between planes and
    cylinders. ValueError when the kernel cannot build the result."""
    faces = _join_faces(_read(cad, solid), tolerance)
    runs = _runs(faces, tolerance)
    if all(f.handle is not None and all(len(r) == 1 for w in rs for r in w) for f, rs in zip(faces, runs)):
        return solid
    try:
        new = cad.sew_solid(
            [
                f.handle if f.handle is not None and all(len(r) == 1 for w in rs for r in w) else _build(cad, f, rs)
                for f, rs in zip(faces, runs)
            ],
            _VERTEX,
        )
    except RuntimeError as exc:
        raise ValueError(f"unify_same_domain: {exc}") from exc
    v0, v1 = float(cad.volume(solid)), float(cad.volume(new))
    if len(cad.faces(new)) != len(faces) or abs(v1 - v0) > 1e-6 * abs(v0) or not cad.is_valid(new):
        raise ValueError(f"unify_same_domain: the solid came back different (volume {v0:.9g} -> {v1:.9g})")
    return new
