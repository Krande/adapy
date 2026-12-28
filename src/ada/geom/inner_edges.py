"""Edges that lie inside a face: a loop runs each of them there and back.

Where a plate stands on the middle of another, the line they meet on bounds the standing plate only.
To be shared it has to be an edge of the other face too, one that face has on both sides. This is the
topology of it, without a kernel: finding the loops of a face once such edges are added to it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.trimmed_curve import TrimmedCurve

#: Two edges that leave a vertex closer than this (radians) cannot be told apart by their direction.
_SAME_DIRECTION = 1e-3


class LoopsNotFound(ValueError):
    """The loops of a face with the edges added to it cannot be told."""


@dataclass(slots=True)
class HalfEdge:
    """An edge as one side of it is run. The angles are about the face's normal, counter-clockwise."""

    edge: int
    forward: bool
    start: int
    end: int
    leaves: float  # the angle it leaves ``start`` at
    back: float  # the angle it leaves ``end`` at when run back


def angle_about(normal: np.ndarray, direction: np.ndarray) -> float:
    """The angle of ``direction`` about ``normal``, from an axis that depends on ``normal`` alone."""
    seed = np.array([1.0, 0.0, 0.0]) if abs(normal[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    x = np.cross(normal, seed)
    return float(np.arctan2(direction @ np.cross(normal, x), direction @ x))


def trace_loops(halves: list[HalfEdge]) -> list[list[HalfEdge]]:
    """The loops the half-edges form, each with the face on its left.

    At every vertex a loop goes on along the first edge clockwise from the one it came by, and back
    along that one only where there is no other: it runs round the free end of an inner edge.
    """
    leaving: dict[int, list[HalfEdge]] = {}
    for h in halves:
        leaving.setdefault(h.start, []).append(h)

    def after(h: HalfEdge) -> HalfEdge:
        turns = []
        for g in leaving.get(h.end, ()):
            turn = (h.back - g.leaves) % (2 * np.pi)
            if g.edge == h.edge and g.forward != h.forward:
                turn = 2 * np.pi
            elif min(turn, 2 * np.pi - turn) < _SAME_DIRECTION:
                raise LoopsNotFound("two edges leave a corner in one direction")
            turns.append((turn, g))
        if not turns:
            raise LoopsNotFound("an edge leads to a corner nothing leaves")
        turns.sort(key=lambda item: item[0])
        if len(turns) > 1 and turns[1][0] - turns[0][0] < _SAME_DIRECTION and turns[1][0] < 2 * np.pi:
            raise LoopsNotFound("two edges leave a corner in one direction")
        return turns[0][1]

    loops, done = [], set()
    for first in halves:
        if id(first) in done:
            continue
        loop, h = [], first
        while id(h) not in done:
            done.add(id(h))
            loop.append(h)
            h = after(h)
        if h is not first:
            raise LoopsNotFound("the edges do not close")
        loops.append(loop)
    return loops


def is_there_and_back(loop: list[HalfEdge]) -> bool:
    """Whether the loop runs every edge both ways, and so encloses nothing."""
    sides = {(h.edge, h.forward) for h in loop}
    return all((edge, not forward) in sides for edge, forward in sides)


def surrounds(segments: np.ndarray, period: float | None = None) -> bool:
    """Whether loops enclose the origin of the plane they are given in, as ``(n, 2, 2)`` segments.

    ``period``: the plane is a cylinder unrolled, and repeats with that period along its first axis.
    """
    a, b = segments[:, 0], segments[:, 1]
    crosses = (a[:, 0] > 0.0) != (b[:, 0] > 0.0)
    if period is not None:
        crosses &= np.abs(a[:, 0] - b[:, 0]) < 0.5 * period
    a, b = a[crosses], b[crosses]
    at = a[:, 1] - a[:, 0] * (b[:, 1] - a[:, 1]) / (b[:, 0] - a[:, 0])
    return bool(np.count_nonzero(at > 0.0) % 2)


def run_back(oe: geo_cu.OrientedEdge) -> geo_cu.OrientedEdge:
    """The same edge, run the other way."""
    return replace(
        oe, start=oe.end, end=oe.start, orientation=not oe.orientation, t_start=oe.t_end, t_end=oe.t_start, pcurve=None
    )


def curve_of(oe: geo_cu.OrientedEdge) -> TrimmedCurve | None:
    return TrimmedCurve.of(getattr(oe.edge_element, "edge_geometry", None), oe.start, oe.end, oe.t_start, oe.t_end)


def edge_key(oe: geo_cu.OrientedEdge) -> tuple | None:
    """What an edge has in common with the same edge run back, and with no other."""
    curve = curve_of(oe)
    if curve is None:
        return None
    a, b = (tuple(np.round(p, 6) + 0.0) for p in (curve.start, curve.end))
    return (min(a, b), max(a, b), tuple(np.round(curve.points([0.5])[0], 5) + 0.0))


def loops_apart(keys: list) -> list[list[int]]:
    """The loops of a flat face that one loop is made of, as places in it, given which edge is at each place.

    An edge at two places is run there and back. Without it the loop falls in two: nothing, for an edge
    with a free end, or the border and a hole it led to. None is an edge that is like no other.
    """
    loops, todo = [], [list(range(len(keys)))]
    while todo:
        loop = todo.pop()
        first: dict = {}
        for n, i in enumerate(loop):
            if keys[i] is not None and keys[i] in first:
                m = first[keys[i]]
                todo += [loop[m + 1 : n], loop[:m] + loop[n + 1 :]]
                break
            first[keys[i]] = n
        else:
            if loop:
                loops.append(loop)
    return sorted(loops, key=lambda loop: loop[0])


def without_inner_edges(edges: list[geo_cu.OrientedEdge]) -> list[geo_cu.OrientedEdge]:
    """A loop without the edges it runs out along and straight back: they enclose nothing.

    An edge it comes back along later stays: on a cylinder that is the seam.
    """
    kept: list[tuple] = []
    for oe in edges:
        key = edge_key(oe)
        if kept and key is not None and kept[-1][0] == key:
            kept.pop()
        else:
            kept.append((key, oe))
    while len(kept) > 1 and kept[0][0] is not None and kept[0][0] == kept[-1][0]:
        kept = kept[1:-1]
    return [oe for _, oe in kept]


class SurfaceMap:
    """A plane or a circular cylinder unrolled: counter-clockwise about the surface's own normal."""

    def __init__(self, surface: geo_su.Plane | geo_su.CylindricalSurface, same_sense: bool = True):
        pos = surface.position
        self.origin = np.asarray(pos.location, dtype=float)
        z = np.asarray(pos.axis, dtype=float)
        self.z = z / np.linalg.norm(z)
        x = np.asarray(pos.ref_direction, dtype=float)
        x = x - self.z * float(x @ self.z)
        self.x = x / np.linalg.norm(x)
        self.y = np.cross(self.z, self.x)
        self.sense = 1.0 if same_sense else -1.0
        self.radius = float(surface.radius) if isinstance(surface, geo_su.CylindricalSurface) else None
        self.period = None if self.radius is None else 2 * np.pi * self.radius

    def off(self, pts: np.ndarray) -> np.ndarray:
        """How far the points lie off the surface."""
        d = pts - self.origin
        if self.radius is None:
            return np.abs(d @ self.z)
        return np.abs(np.hypot(d @ self.x, d @ self.y) - self.radius)

    def normal(self, p) -> np.ndarray:
        """The face's normal at a point."""
        if self.radius is None:
            return self.sense * self.z
        d = np.asarray(p, dtype=float) - self.origin
        d = d - self.z * float(d @ self.z)
        return self.sense * d / np.linalg.norm(d)

    def flat(self, pts: np.ndarray) -> np.ndarray:
        d = np.asarray(pts, dtype=float) - self.origin
        if self.radius is None:
            return np.stack([d @ self.x, d @ self.y], axis=-1)
        return np.stack([self.radius * np.arctan2(d @ self.y, d @ self.x), d @ self.z], axis=-1)

    def _wrap(self, along: np.ndarray) -> np.ndarray:
        return along if self.period is None else (along + 0.5 * self.period) % self.period - 0.5 * self.period

    def encloses(self, segments: np.ndarray, p) -> bool:
        """Whether loops, as ``(n, 2, 3)`` segments, enclose a point of the surface."""
        rel = self.flat(segments) - self.flat(np.asarray(p, dtype=float))
        rel[..., 0] = self._wrap(rel[..., 0])
        return surrounds(rel, self.period)

    def encloses_each(self, segments: np.ndarray, pts: np.ndarray) -> np.ndarray:
        """The same for each of ``pts``."""
        flat, at = self.flat(segments), self.flat(pts)
        out = np.zeros(len(at), dtype=bool)
        for n, p in enumerate(at):
            rel = flat - p
            rel[..., 0] = self._wrap(rel[..., 0])
            out[n] = surrounds(rel, self.period)
        return out

    def area(self, segments: np.ndarray) -> float | None:
        """The area a loop encloses, negative where it is a hole; None for one round the cylinder."""
        flat = self.flat(segments)
        steps = flat[:, 1] - flat[:, 0]
        steps[:, 0] = self._wrap(steps[:, 0])
        if self.period is not None and abs(steps[:, 0].sum()) > 0.5 * self.period:
            return None
        pts = np.vstack([[0.0, 0.0], np.cumsum(steps, axis=0)])
        a, b = pts[:-1], pts[1:]
        return self.sense * 0.5 * float(np.sum(a[:, 0] * b[:, 1] - b[:, 0] * a[:, 1]))
