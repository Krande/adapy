"""Points that box a trimmed curve."""

from __future__ import annotations

import numpy as np

from ada.geom import curves as geo_cu


def edge_box_points(curve, p_lo, p_hi, t_lo=None, t_hi=None) -> list[np.ndarray]:
    """Points whose box is an edge's: its ends, and where its curve turns between them.

    An arc bulges past its two ends -- GeniE's swept arc reaches y = 0.5 between ends at y = 0 --
    and a closed curve's two ends are one point. On a circle or ellipse
    ``p(t) = c + a cos(t) x + b sin(t) y``, each coordinate turns where
    ``t = atan2(b y_k, a x_k) + m pi``; those inside the edge's range ``[t_lo, t_hi]`` are added,
    which makes the box exact. Without a range the whole curve is boxed. A B-spline lies in the
    hull of its control points, which encloses it (loosely).
    """
    pts = [np.asarray(p_lo, dtype=float), np.asarray(p_hi, dtype=float)]
    if isinstance(curve, geo_cu.BSplineCurveWithKnots):
        pts += [np.asarray(cp, dtype=float)[:3] for cp in curve.control_points_list]
    elif isinstance(curve, (geo_cu.Circle, geo_cu.Ellipse)):
        a, b = (
            (curve.radius, curve.radius) if isinstance(curve, geo_cu.Circle) else (curve.semi_axis1, curve.semi_axis2)
        )
        c = np.asarray(curve.position.location, dtype=float)
        z = np.asarray(curve.position.axis, dtype=float)
        z = z / np.linalg.norm(z)
        x = np.asarray(curve.position.ref_direction, dtype=float)
        x = x - z * float(x @ z)
        x = x / np.linalg.norm(x)
        y = np.cross(z, x)
        lo, hi = (0.0, 2 * np.pi) if t_lo is None or t_hi is None else (float(t_lo), float(t_hi))
        for k in range(3):
            t0 = float(np.arctan2(b * y[k], a * x[k]))
            for m in range(int(np.floor((lo - t0) / np.pi)), int(np.ceil((hi - t0) / np.pi))):
                t = t0 + m * np.pi
                if lo <= t <= hi:
                    pts.append(c + a * np.cos(t) * x + b * np.sin(t) * y)
    return pts
