"""The axis of a beam along a curve: its points from end 1 to end 2, and the beam's local axes at the two ends."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from .beam_curved import BeamCurved
from .beam_revolved import BeamRevolve

if TYPE_CHECKING:
    from .base_bm import Beam


def curved_axis_points(bm: Beam, n: int = 1001) -> np.ndarray | None:
    """The axis of a :class:`BeamRevolve` or :class:`BeamCurved` as points from its first node to its second, in the
    beam's own frame. None where the curve does not run between the nodes (a beam read from a segment on several
    curves carries the first one only), and for any other beam."""
    p1, p2 = (np.asarray(node.p, dtype=float) for node in (bm.n1, bm.n2))
    chord = float(np.linalg.norm(p2 - p1))
    if isinstance(bm, BeamRevolve):
        axis, origin = (np.asarray(v, dtype=float) for v in (bm.curve.rot_axis, bm.curve.rot_origin))
        axis = axis / np.linalg.norm(axis)
        r = p1 - origin
        t = np.linspace(0.0, np.deg2rad(float(bm.curve.angle)), n)[:, None]
        along = axis * float(axis @ r)
        pts = origin + along + np.cos(t) * (r - along) + np.sin(t) * np.cross(axis, r)
        return pts if np.linalg.norm(pts[-1] - p2) <= 1e-2 * chord else None
    if not isinstance(bm, BeamCurved):
        return None
    try:
        pts = np.asarray(bm.curve3d.sample(n), dtype=float)
    except ValueError:
        return None
    d1, d2 = (np.linalg.norm(pts - p, axis=1) for p in (p1, p2))
    i1, i2 = int(np.argmin(d1)), int(np.argmin(d2))
    if abs(i2 - i1) < 2 or max(d1[i1], d2[i2]) > 1e-2 * chord:
        return None
    return pts[i1 : i2 + 1] if i1 < i2 else pts[i2 : i1 + 1][::-1]


def curved_end_axes(bm: Beam) -> tuple[tuple | None, tuple | None]:
    """The local axes ``(x, y, up)`` at each end of a curved beam, x along the curve there. None is the
    beam's own axes: a straight beam, or a curve whose direction is not known."""
    pts = curved_axis_points(bm)
    if pts is None:
        return None, None
    if isinstance(bm, BeamRevolve):
        axis, origin = (np.asarray(v, dtype=float) for v in (bm.curve.rot_axis, bm.curve.rot_origin))
        turn = -1.0 if float(bm.curve.angle) < 0.0 else 1.0
        tangents = [turn * np.cross(axis, p - origin) for p in (pts[0], pts[-1])]
    else:
        # one-sided second-order differences
        tangents = [4 * pts[1] - 3 * pts[0] - pts[2], 3 * pts[-1] - 4 * pts[-2] + pts[-3]]

    out = []
    for t in tangents:
        x = t / np.linalg.norm(t)
        y = np.cross(np.asarray(bm.up, dtype=float), x)
        n = np.linalg.norm(y)
        out.append((x, y / n, np.cross(x, y / n)) if n > 1e-6 else None)
    return out[0], out[1]
