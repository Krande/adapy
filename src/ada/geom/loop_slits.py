"""Loops of a face that run back along themselves: slits and fins of no width.

A hole can be joined to the outer edge of a face by a slit, all in one loop: along the slit to the hole, round it, and
the same way back. A fin is a detour out along a curve and straight back. Neither changes the area of the face, but once
the face gets a thickness the side faces of the two ways lie on each other and bound no solid.

:func:`loops_without_slits` leaves both ways out: a slit gives an outer edge and a hole, a fin nothing. The edges that
stay keep the curves they have. Only their ends are new, where one way met the other between its corners.
"""

from __future__ import annotations

import math

import ada.geom.curves as cu
from ada.geom.points import Point

#: How far the way back may lie from the way there, as a part of the size of the loop.
_SAME = 1e-6


def loops_without_slits(loops: list[list[cu.OrientedEdge]], normal) -> list[list[list[cu.OrientedEdge]]]:
    """For each loop of one face the loops it is without its slits and fins, the one that goes round the others first.

    ``normal`` is any direction the face can be seen along without covering itself. A loop comes back as it is, the same
    list, when no part of it is run along twice, or when what is left is no edge with holes in it: two areas joined by a
    bridge of no width are not one area."""
    found = {}
    for i, loop in enumerate(loops):
        pairs, tol = _close_pairs(loop)
        parts = _split(loop, pairs, tol) if pairs else None
        if parts is not None:
            found[i] = parts
    if any(len(parts) > 1 for parts in found.values()):
        x, y = _across(normal)
        areas = [abs(_area(_seen(loop, x, y))) if len(loops) > 1 else 1.0 for loop in loops]
        outer = areas.index(max(areas))
        for i in [i for i, parts in found.items() if len(parts) > 1]:
            found[i] = _outer_first(found[i], x, y) if i == outer else _side_by_side(found[i], x, y)
    return [found.get(i) or [loop] for i, loop in enumerate(loops)]


# -- which edges may lie on each other -----------------------------------------------------------------------------
def _xyz(p) -> tuple[float, float, float]:
    return float(p[0]), float(p[1]), float(p[2])


def _tolerance(corners) -> float:
    return _SAME * max(max(c) - min(c) for c in zip(*corners))


def _curve(oe):
    curve = oe.edge_element.edge_geometry
    return curve.curve_3d if isinstance(curve, cu.SurfaceCurve) else curve


def _is_line(curve) -> bool:
    return curve is None or isinstance(curve, cu.Line) or (isinstance(curve, cu.PolyLine) and len(curve.points) == 2)


def _close_pairs(loop) -> tuple[list[tuple[int, int]], float]:
    """The pairs of edges that may lie on each other, and the tolerance for the loop. Every loop of every plate comes
    here, so this looks at ends and boxes only: where two edges share a stretch, an end of one lies on the other."""
    n = len(loop)
    if n < 2:
        return [], 0.0
    starts, ends = [_xyz(oe.start) for oe in loop], [_xyz(oe.end) for oe in loop]
    tol = _tolerance(starts)
    if tol <= 0.0:
        return [], tol
    lines, bent = [], []
    for i, oe in enumerate(loop):
        curve, (ax, ay, az), (bx, by, bz) = _curve(oe), starts[i], ends[i]
        if _is_line(curve):
            dx, dy, dz = bx - ax, by - ay, bz - az
            length = math.sqrt(dx * dx + dy * dy + dz * dz)
            if length > tol:
                lines.append((i, dx / length, dy / length, dz / length, length))
        else:
            bent.append(i)

    pairs = []
    for k, (i, ux, uy, uz, length) in enumerate(lines):
        ax, ay, az = starts[i]
        for j, vx, vy, vz, _ in lines[k + 1 :]:
            if ux * vx + uy * vy + uz * vz > -0.99:
                continue
            (cx, cy, cz), (ex, ey, ez) = starts[j], ends[j]
            first = (cx - ax) * ux + (cy - ay) * uy + (cz - az) * uz
            last = (ex - ax) * ux + (ey - ay) * uy + (ez - az) * uz
            if min(first, length) - max(last, 0.0) <= tol:
                continue  # one after the other
            gx, gy, gz = cx - ax - first * ux, cy - ay - first * uy, cz - az - first * uz
            if gx * gx + gy * gy + gz * gz <= (tol + 0.15 * abs(first - last)) ** 2:
                pairs.append((i, j))
    if bent:
        boxes = [_box(loop[i], starts[i], ends[i], tol) for i in range(n)]
        for i in bent:
            for j in range(n):
                if j == i or (j < i and not _is_line(_curve(loop[j]))):
                    continue
                if (
                    (j != (i + 1) % n and _inside(starts[j], boxes[i]))
                    or (i != (j + 1) % n and _inside(ends[j], boxes[i]))
                    or (i != (j + 1) % n and _inside(starts[i], boxes[j]))
                    or (j != (i + 1) % n and _inside(ends[i], boxes[j]))
                    or n == 2
                ):
                    pairs.append((i, j))
    return pairs, tol


def _box(oe, start, end, tol):
    """A box round the edge, as (low, high) for each axis; for a spline round the poles of the whole curve."""
    curve, points = _curve(oe), [start, end]
    if isinstance(curve, cu.BSplineCurveWithKnots):
        points += [_xyz(p) for p in curve.control_points_list]
    else:
        conic = _conic(oe, start, end, tol)
        if conic is not None:  # the corners of the tangents over a quarter turn at most
            at, t0, t1, centre = conic
            n = max(1, math.ceil(abs(t1 - t0) / (0.5 * math.pi) - 1e-9))
            half = 0.5 * (t1 - t0) / n
            points += [at(t0 + 2.0 * half * k) for k in range(1, n)]
            for k in range(n):
                p = at(t0 + half * (2 * k + 1))
                points.append(tuple(c + (v - c) / math.cos(half) for v, c in zip(p, centre)))
    return [(min(c) - tol, max(c) + tol) for c in zip(*points)]


def _along(oe) -> bool:
    """Whether the loop runs along the edge the way its curve does."""
    return bool(oe.orientation) == bool(oe.edge_element.same_sense)


def _conic(oe, start, end, tol):
    """The point at an angle on the circle or ellipse of the edge, the angles of its start and its end, and the
    centre; None for any other curve."""
    curve = _curve(oe)
    if not isinstance(curve, (cu.Circle, cu.Ellipse)) or curve.position.axis is None:
        return None
    pos, circle = curve.position, isinstance(curve, cu.Circle)
    rx, ry = (curve.radius, curve.radius) if circle else (curve.semi_axis1, curve.semi_axis2)
    rx, ry = float(rx), float(ry)
    if rx <= 0.0 or ry <= 0.0:
        return None
    from ada.geom.primitive_brep import _right_hand, _unit

    zx, zy, zz = _unit(pos.axis)
    x = _unit(pos.ref_direction) if pos.ref_direction is not None else _right_hand((zx, zy, zz))[0]
    centre = _xyz(pos.location)
    (cx, cy, cz), (xx, xy, xz) = centre, x
    yx, yy, yz = zy * xz - zz * xy, zz * xx - zx * xz, zx * xy - zy * xx

    def angle(p):
        dx, dy, dz = p[0] - cx, p[1] - cy, p[2] - cz
        return math.atan2((dx * yx + dy * yy + dz * yz) / ry, (dx * xx + dy * xy + dz * xz) / rx)

    def at(t):
        u, v = rx * math.cos(t), ry * math.sin(t)
        return cx + u * xx + v * yx, cy + u * xy + v * yy, cz + u * xz + v * yz

    t0, turn = angle(start), 2.0 * math.pi
    sweep = turn if math.dist(start, end) <= tol else (angle(end) - t0) % turn
    if not _along(oe):
        sweep = -turn if sweep == turn else sweep - turn
    return at, t0, t0 + sweep, centre


def _inside(p, box) -> bool:
    return all(low <= c <= high for c, (low, high) in zip(p, box))


# -- an edge as it is run through ------------------------------------------------------------------------------------
class _Way:
    """An edge of a loop from its start to its end, as points at the parameters ``t0`` to ``t1``, which may fall."""

    def __init__(self, oe, tol):
        self.oe, self.tol = oe, tol
        self.start, self.end = _xyz(oe.start), _xyz(oe.end)
        self.t0, self.t1 = 0.0, 1.0
        self.spans = 1
        self.known = self._line() or self._conic() or self._spline()
        if self.known:
            steps = max(16, 8 * self.spans)
            self.grid = [self.t0 + (self.t1 - self.t0) * k / steps for k in range(steps + 1)]
            self.points = [self.at(t) for t in self.grid]
            length = sum(math.dist(a, b) for a, b in zip(self.points, self.points[1:]))
            self.known = length > tol
            self.eps = 2.0 * tol * abs(self.t1 - self.t0) / length if self.known else 0.0

    def _line(self) -> bool:
        if not _is_line(_curve(self.oe)):
            return False
        a, d = self.start, [q - p for p, q in zip(self.start, self.end)]
        self.at = lambda t: tuple(p + t * v for p, v in zip(a, d))
        return True

    def _conic(self) -> bool:
        found = _conic(self.oe, self.start, self.end, self.tol)
        if found is None:
            return False
        self.at, self.t0, self.t1, _ = found
        return True

    def _spline(self) -> bool:
        from ada.geom.primitive_brep import _deboor_pt, _full_knots

        curve = _curve(self.oe)
        if not isinstance(curve, cu.BSplineCurveWithKnots):
            return False
        knots, degree = _full_knots(curve.knots, curve.knot_multiplicities), int(curve.degree)
        weights = getattr(curve, "weights_data", None) or [1.0] * len(curve.control_points_list)
        poles = [[*(c * float(w) for c in _xyz(p)), float(w)] for p, w in zip(curve.control_points_list, weights)]
        if len(knots) != len(poles) + degree + 1:
            return False
        low, high = knots[degree], knots[-degree - 1]

        def at(t):
            x, y, z, w = _deboor_pt(t, knots, poles, degree)
            return x / w, y / w, z / w

        self.at = at
        inner = sorted({k for k in knots if low < k < high})
        stated = (self.oe.t_start, self.oe.t_end)
        if not self.oe.orientation:
            stated = stated[::-1]
        near = 10.0 * self.tol
        if None not in stated and all(
            low - 1e-9 <= t <= high + 1e-9 and math.dist(at(t), p) <= near
            for t, p in zip(stated, (self.start, self.end))
        ):
            self.t0, self.t1 = (min(max(float(t), low), high) for t in stated)
        else:  # the ends by where they lie, and the whole curve when that is one point
            self.t0, self.t1, self.spans = low, high, len(inner) + 1
            steps = 8 * self.spans
            self.grid = [low + (high - low) * k / steps for k in range(steps + 1)]
            self.points = [at(t) for t in self.grid]
            first, last = self._nearest(self.start), self._nearest(self.end)
            if math.dist(at(first), self.start) > near or math.dist(at(last), self.end) > near:
                return False
            if not _along(self.oe):
                first, last = last, first
            if first >= last and math.dist(at(low), at(high)) <= near:  # over the ends of a closed curve
                first, last = (low if math.dist(at(first), at(low)) <= near else first), (
                    high if math.dist(at(last), at(high)) <= near else last
                )
            if first >= last:
                return False
            self.t0, self.t1 = (first, last) if _along(self.oe) else (last, first)
        between = min(self.t0, self.t1), max(self.t0, self.t1)
        self.spans = 1 + sum(between[0] < k < between[1] for k in inner)
        return self.t0 != self.t1

    def _nearest(self, p) -> float:
        """The parameter of the point of the edge nearest to ``p``."""
        far = [math.dist(p, q) for q in self.points]
        last = len(far) - 1
        low, high = min(self.t0, self.t1), max(self.t0, self.t1)
        step = (high - low) * 1e-6
        dips = [k for k in range(last + 1) if far[k] <= far[max(k - 1, 0)] and far[k] <= far[min(k + 1, last)]]
        best = None
        for k in sorted(dips, key=far.__getitem__)[:3]:
            t = self.grid[k]
            for _ in range(20):
                a, b = max(t - step, low), min(t + step, high)
                q, slope = self.at(t), [(v - u) / (b - a) for u, v in zip(self.at(a), self.at(b))]
                steep = sum(s * s for s in slope)
                if steep == 0.0:
                    break
                new = min(max(t + sum((u - v) * s for u, v, s in zip(p, q, slope)) / steep, low), high)
                done, t = abs(new - t) <= 1e-12 * (high - low), new
                if done:
                    break
            found = (math.dist(p, self.at(t)), t)
            best = found if best is None or found < best else best
        return best[1]

    def find(self, p) -> float | None:
        """The parameter where the edge comes through ``p``, or None when it does not."""
        for t, end in ((self.t0, self.start), (self.t1, self.end)):
            if math.dist(p, end) <= self.tol:
                return t
        t = self._nearest(p)
        return t if math.dist(self.at(t), p) <= self.tol else None

    def end_at(self, t):
        """The corner of the loop at the parameter ``t``, or None in between."""
        for end, p in ((self.t0, self.oe.start), (self.t1, self.oe.end)):
            if abs(t - end) <= self.eps:
                return p
        return None

    def piece(self, t, p, u, q) -> cu.OrientedEdge:
        """The edge from the corner ``p`` at ``t`` to ``q`` at ``u``, on the same curve."""
        stated = (self.oe.t_start, self.oe.t_end)
        if not self.oe.orientation:
            stated = stated[::-1]
        if None in stated:
            stated = (None, None)
        else:
            a, b = map(float, stated)
            stated = tuple(a + (b - a) * (s - self.t0) / (self.t1 - self.t0) for s in (t, u))
        curve = self.oe.edge_element.edge_geometry
        edge = cu.EdgeCurve(p, q, edge_geometry=curve, same_sense=_along(self.oe))
        return cu.OrientedEdge(p, q, edge_element=edge, orientation=True, t_start=stated[0], t_end=stated[1])


def _shared(a: _Way, b: _Way) -> list[tuple[float, float, float, float]]:
    """The stretches of ``a`` that ``b`` runs back along: from and to on ``a``, and the same two points on ``b``."""
    cuts = [a.t0, a.t1, *(t for t in (a.find(b.start), a.find(b.end)) if t is not None)]
    cuts.sort(reverse=a.t1 < a.t0)
    out = []
    steps = max(8, 4 * a.spans)
    for t, u in zip(cuts, cuts[1:]):
        if abs(u - t) <= a.eps:
            continue
        on_b = []
        for k in range(1, steps):
            on_b.append(b.find(a.at(t + (u - t) * k / steps)))
            if on_b[-1] is None:
                break  # most pairs that come this far end here, at the first point
        if on_b[-1] is None:
            continue
        turn = 1.0 if b.t1 > b.t0 else -1.0
        if any((w - v) * turn >= 0.0 for v, w in zip(on_b, on_b[1:])):
            continue  # the same way, not back
        ends = []
        for s, near in ((t, on_b[0]), (u, on_b[-1])):
            found = b.find(a.at(s))
            if found is None:
                return []
            if math.dist(b.start, b.end) <= b.tol:  # a closed edge has two ends in one point
                found = min((b.t0, b.t1), key=lambda e: abs(e - near)) if found in (b.t0, b.t1) else found
            ends.append(found)
        out.append((t, u, *ends))
    return out


# -- taking the loop apart -------------------------------------------------------------------------------------------
def _split(loop, pairs, tol) -> list[list[cu.OrientedEdge]] | None:
    """The loops left when every stretch that is run along there and back is taken out; None when there is none, or
    when the stretches do not lie within each other as those of slits and fins do."""
    ways = {i: _Way(loop[i], tol) for i in {i for pair in pairs for i in pair}}
    shared = [(i, j, s) for i, j in pairs if ways[i].known and ways[j].known for s in _shared(ways[i], ways[j])]
    if not shared:
        return None

    cuts: dict[int, list] = {i: [(w.t0, w.oe.start), (w.t1, w.oe.end)] for i, w in ways.items()}
    for i, j, (t, u, v, w) in shared:
        for on_i, on_j in ((t, v), (u, w)):
            p, q = ways[i].end_at(on_i), ways[j].end_at(on_j)
            corner = p if p is not None else q if q is not None else Point(*ways[i].at(on_i))
            for k, at, own in ((i, on_i, p), (j, on_j, q)):
                if own is None and all(abs(at - other) > ways[k].eps for other, _ in cuts[k]):
                    cuts[k].append((at, corner))

    pieces, places = [], {}
    for i, oe in enumerate(loop):
        if i not in ways:
            pieces.append(oe)
            continue
        way = ways[i]
        cuts[i].sort(key=lambda c: c[0], reverse=way.t1 < way.t0)
        places[i] = []
        for (t, p), (u, q) in zip(cuts[i], cuts[i][1:]):
            places[i].append((t, u, len(pieces)))
            pieces.append(oe if len(cuts[i]) == 2 else way.piece(t, p, u, q))

    def place(i, t, u):
        eps = 2.0 * ways[i].eps
        return next((k for a, b, k in places[i] if abs(a - t) <= eps and abs(b - u) <= eps), None)

    loops = [list(range(len(pieces)))]
    for i, j, (t, u, v, w) in shared:
        a, b = place(i, t, u), place(j, w, v)
        within = next((part for part in loops if a in part and b in part), None)
        if within is None:
            return None
        a, b = sorted((within.index(a), within.index(b)))
        loops.remove(within)
        loops += [part for part in (within[a + 1 : b], within[b + 1 :] + within[:a]) if part]
    return [[pieces[k] for k in part] for part in sorted(loops, key=min)] or None


# -- which of the loops goes round the others ------------------------------------------------------------------------
def _across(normal):
    from ada.geom.primitive_brep import _right_hand, _unit

    return _right_hand(_unit(normal))


def _seen(loop, x, y) -> list[tuple[float, float]] | None:
    """The loop as a polygon in the plane of ``x`` and ``y``, None when one of its curves is not known here."""
    corners = [c for oe in loop for c in zip(*_box(oe, _xyz(oe.start), _xyz(oe.end), 0.0))]
    ways = [_Way(oe, _tolerance(corners)) for oe in loop]
    if not all(w.known for w in ways):
        return None
    return [tuple(sum(map(float.__mul__, p, axis)) for axis in (x, y)) for w in ways for p in w.points[:-1]]


def _area(polygon) -> float:
    if not polygon:
        return 0.0
    ox, oy = polygon[0]
    return 0.5 * sum(
        (a[0] - ox) * (b[1] - oy) - (b[0] - ox) * (a[1] - oy) for a, b in zip(polygon, polygon[1:] + polygon[:1])
    )


def _within(inner, outer) -> bool:
    """Whether most of the points of one polygon lie in the other: loops of a face may touch, but do not cross."""

    def inside(p):
        odd = False
        for a, b in zip(outer, outer[1:] + outer[:1]):
            if (a[1] > p[1]) != (b[1] > p[1]) and p[0] < a[0] + (p[1] - a[1]) * (b[0] - a[0]) / (b[1] - a[1]):
                odd = not odd
        return odd

    return 2 * sum(map(inside, inner)) > len(inner)


def _outer_first(parts, x, y):
    """The parts of an outer edge as that edge and its holes, or None when they are something else."""
    seen = [_seen(part, x, y) for part in parts]
    areas = [_area(polygon) for polygon in seen]
    k = max(range(len(parts)), key=lambda i: abs(areas[i]))
    holes = [i for i in range(len(parts)) if i != k]
    if any(areas[i] * areas[k] >= 0.0 or not _within(seen[i], seen[k]) for i in holes):
        return None
    return [parts[k], *(parts[i] for i in holes)] if _apart([seen[i] for i in holes]) else None


def _side_by_side(parts, x, y):
    """The parts of a hole when each is a hole of its own, or None."""
    seen = [_seen(part, x, y) for part in parts]
    areas = [_area(polygon) for polygon in seen]
    same_way = all(a * areas[0] > 0.0 for a in areas)
    return parts if same_way and _apart(seen) else None


def _apart(polygons) -> bool:
    return not any(_within(a, b) for i, a in enumerate(polygons) for j, b in enumerate(polygons) if i != j)
