"""A corner radius that fills its legs exactly (a bend whose arc runs end to end) keeps its radius."""

import numpy as np

import ada


def test_a_bend_whose_arc_fills_its_legs_keeps_its_radius():
    # legs of equal length L meeting at 130 degrees' deflection: the radius whose tangent length is L
    # rounds the whole path; it used to be halved, leaving straight legs and a tighter bend
    leg, interior = 0.6787, np.radians(50.0)
    r = leg * np.tan(interior / 2) * 0.9995
    corner = np.array([0.0, 0.0, 0.0])
    a = corner + leg * np.array([1.0, 0.0, 0.0])
    b = corner + leg * np.array([np.cos(interior), 0.0, np.sin(interior)])
    bm = ada.BeamSweep("bend", [tuple(a), (*corner, r), tuple(b)], "FB60x10", up=(0, 1, 0))
    segs = bm.directrix.segments
    arcs = [s for s in segs if type(s).__name__ == "ArcLine"]
    assert len(arcs) == 1
    straight = sum(
        float(np.linalg.norm(np.asarray(s.end) - np.asarray(s.start))) for s in segs if type(s).__name__ == "Edge"
    )
    assert straight < 0.01  # the arc runs (nearly) end to end
    mid = np.asarray(arcs[0].midpoint, dtype=float)
    centre_dist = np.linalg.norm(mid - corner)
    # the arc's midpoint lies r / sin(interior / 2) - r from the corner, for the radius asked for (within 1 %)
    assert abs(centre_dist - (r / np.sin(interior / 2) - r)) < 0.01 * r
