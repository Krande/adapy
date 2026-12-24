"""A plate's outline of lines and arcs as the corners of a PlateSpec: the reverse of
:mod:`ada.fem.hexpipe.geom.outline`."""

from __future__ import annotations

import math

import numpy as np

#: The widest arc one centre stands for: the marker means the SHORTER way round between its neighbours.
_MAX_CENTRE_ARC = math.radians(170)
#: An outline's built arcs are good to about 1e-5 m: two whose centres and radii differ by less than this are
#: on one circle, and a corner this close to a given one is that one.
_ARC_TOL = 5e-5
#: A line further (rad) than this from an arc's tangent makes a corner with it.
_TANGENT_TOL = 2e-3


def outline_corners(segments, given=(), *, fillets: bool = True) -> list[tuple[float, ...]] | None:
    """A plate's outline, a closed loop of 2D line and arc ``segments``, as a PlateSpec's corners.

    An arc that rounds the corner between two lines is that corner with its fillet radius ``(x, y, r)``; any
    other arc is its centre ``(cx, cy, -r)`` between its two ends, so it is the same circle in the partition
    as on the plate. Lines are their ends. An outline drawn as chords stays as drawn. ``given`` are the
    corners the plate was made with, ``(x, y, r)`` where one has a fillet: a fillet found is given back as
    exactly that corner, and the outline begins at the first of them. ``fillets=False`` gives every arc by its
    centre. None for an outline with a segment that is neither line nor arc (a spline).
    """
    from ada.api.curves import ArcSegment, SplineSegment
    from ada.core.curve_utils import arc_circle

    parts: list[tuple[np.ndarray, np.ndarray, tuple | None]] = []
    for s in segments:
        if isinstance(s, SplineSegment):
            return None
        a, b = np.asarray(s.p1, float)[:2], np.asarray(s.p2, float)[:2]
        parts.append((a, b, arc_circle(s) if isinstance(s, ArcSegment) else None))
    # Arcs that run on along one circle are one arc.
    k = next((i for i, part in enumerate(parts) if part[2] is None), 0)
    joined: list = []
    for a, b, arc in parts[k:] + parts[:k]:
        last = joined[-1][2] if joined else None
        if arc and last and arc[3] * last[3] > 0 and math.dist(arc[:3], last[:3]) <= _ARC_TOL:
            joined[-1] = (joined[-1][0], b, (*last[:3], last[3] + arc[3]))
        else:
            joined.append((a, b, arc))
    n = len(joined)

    def meets(line, p, arc) -> bool:
        """Whether the straight ``line`` runs tangent into the arc at its end ``p``."""
        along = line[1] - line[0]
        return line[2] is None and abs(along @ (p - arc[:2])) <= _TANGENT_TOL * np.linalg.norm(along) * arc[2]

    def fillet_corner(i: int) -> tuple[tuple[float, ...], float, bool, bool] | None:
        """The corner arc ``i`` rounds, how far it is from the arc's ends, and which of its two edges are
        left beside the arc. None for an arc that rounds no corner."""
        a, b, arc = joined[i]
        if arc is None or n < 3 or abs(arc[3]) > _MAX_CENTRE_ARC:
            return None
        x, y, r, sweep = arc
        reach, mid = r * math.tan(0.5 * abs(sweep)), math.atan2(a[1] - y, a[0] - x) + 0.5 * sweep
        d = math.hypot(r, reach)
        corner = (x + d * math.cos(mid), y + d * math.sin(mid), r)
        near = min((c for c in given if len(c) > 2), key=lambda c: math.dist(c, corner), default=None)
        as_given = near is not None and math.dist(near, corner) <= 4 * _ARC_TOL
        before, after = meets(joined[i - 1], a, arc), meets(joined[(i + 1) % n], b, arc)
        # A given fillet may use up its edges, and then meets what comes after them at an angle.
        if not (before and after) and not as_given:
            return None
        return tuple(map(float, near)) if as_given else corner, reach, before, after

    corners = [fillet_corner(i) if fillets else None for i in range(n)]
    # Two fillets share the edge between them half and half in the partition: a longer one is its centre.
    for i in [i for i in range(n) if corners[i]]:
        reach = corners[i][1]
        for line, other in ((joined[i - 1], corners[i - 2]), (joined[(i + 1) % n], corners[(i + 2) % n])):
            if line[2] is None and other and reach > other[1] + float(np.linalg.norm(line[1] - line[0])):
                corners[i] = None
                break

    out: list[tuple[float, ...]] = []
    for i, (a, _, arc) in enumerate(joined):
        last = corners[i - 1]
        if arc is None:
            if last is None or not last[3]:
                out.append((float(a[0]), float(a[1])))
            continue
        if corners[i]:
            if not corners[i][2] and not (last and last[3]):
                out.append((float(a[0]), float(a[1])))
            out.append(corners[i][0])
            continue
        x, y, r, sweep = arc
        start = math.atan2(a[1] - y, a[0] - x)
        pieces = math.ceil(abs(sweep) / _MAX_CENTRE_ARC)
        for j in range(pieces):
            at = start + sweep * j / pieces
            out.append((float(a[0]), float(a[1])) if j == 0 else (x + r * math.cos(at), y + r * math.sin(at)))
            out.append((x, y, -r))
    if given:  # begin where the plate does
        k = min(range(len(out)), key=lambda i: math.dist(out[i][:2], given[0][:2]))
        out = out[k:] + out[:k]
    return out
