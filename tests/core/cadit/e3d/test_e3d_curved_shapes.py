"""Curved shapes in the E3D macro: a swept (bent) member's spine follows its path, and a plate's
rounded corners keep their arcs (PAVERT FRAD)."""

from __future__ import annotations

import re

import numpy as np

import ada
from ada.cadit.e3d.write_mac import E3DWriter

_NUM = r"(-?\d+(?:\.\d+)?)"


def _model(*objs):
    return ada.Assembly("A") / (ada.Part("P") / list(objs))


def test_a_swept_member_s_spine_runs_through_its_bend_not_its_chord():
    # a U in the XZ plane: down, two 90 degree bends of radius 0.5 m meeting at the bottom, up
    path = [(0, 0, 1.5), (0, 0, 0.5, 0.5), (1, 0, 0.5, 0.5), (1, 0, 1.5)]
    bm = ada.BeamSweep("bar", path, "FB100x10", up=(1, 0, 0))
    mac = E3DWriter().write_macro(_model(bm))
    g = mac.split("new GENSEC /bar")[1]
    pts = np.array(
        [[float(v) for v in m.groups()] for m in re.finditer(rf"POSITION E {_NUM}mm N {_NUM}mm U {_NUM}mm", g)]
    )
    origin, spine = pts[0], pts[1:] + pts[0]
    # legs as POINSPs at their ends, each bend E3D's own arc: a CURVE (THRU) at the arc's midpoint
    assert g.count("new CURVE") == 2 and g.count("CURTYP THRU") == 2
    assert abs(spine[:, 2].min() - 500) < 1e-6  # the bottom of the U
    curves = (
        np.array(
            [
                [float(v) for v in m.groups()]
                for m in re.finditer(rf"CURTYP THRU\s+POSITION E {_NUM}mm N {_NUM}mm U {_NUM}mm", g)
            ]
        )
        + pts[0]
    )
    # the arcs' midpoints lie on them (both bends round the one centre (500, 1000), radius 500)
    np.testing.assert_allclose(np.hypot(curves[:, 0] - 500, curves[:, 2] - 1000), 500, atol=0.01)
    np.testing.assert_allclose(spine[0], [0, 0, 1500], atol=1e-6)
    np.testing.assert_allclose(spine[-1], [1000, 0, 1500], atol=1e-6)
    np.testing.assert_allclose(origin, spine[0])
    # a planar path: YDIR is its normal (N or S); up (1, 0, 0) puts the section's y on it: turned a quarter
    assert re.search(r"ydir [NS]\n", g) and "BANG 90" in g


def test_a_swept_member_whose_up_is_its_plane_s_normal_is_not_turned():
    path = [(0, 0, 1.5), (0, 0, 0.5, 0.5), (1, 0, 0.5, 0.5), (1, 0, 1.5)]
    g = (
        E3DWriter()
        .write_macro(_model(ada.BeamSweep("bar", path, "FB100x10", up=(0, 1, 0))))
        .split("new GENSEC /bar")[1]
    )
    assert re.search(r"ydir [NS]\n", g) and "BANG" not in g


def test_a_plate_s_rounded_corner_is_written_as_its_fillet():
    pl = ada.Plate("pl", [(0, 0), (0.4, 0, 0.1), (0.4, 0.4), (0, 0.4)], 0.01)
    p = E3DWriter().write_macro(_model(pl)).split("new PANEL /pl")[1]
    assert p.count("FRAD") == 1 and "FRAD 100mm" in p


def test_a_bent_member_s_cut_datum_is_halfway_along_its_spine_not_its_chord():
    # the U: 0.5 m down, a half circle of radius 0.5 m (two quarter bends), 0.5 m up -- 2.571 m along,
    # 1 m end to end
    path = [(0, 0, 1.5), (0, 0, 0.5, 0.5), (1, 0, 0.5, 0.5), (1, 0, 1.5)]
    bm = ada.BeamSweep("bar", path, "FB100x10", up=(0, 1, 0))
    bm.add_boolean(ada.PrimCyl("hole", (0.5, -0.1, 0.0), (0.5, 0.1, 0.0), 0.02))
    g = E3DWriter().write_macro(_model(bm)).split("new GENSEC /bar")[1]
    zdis = float(re.search(r"ZDIS (-?[\d.]+)mm", g).group(1))
    assert abs(zdis - (1000 + 500 * np.pi) / 2) < 5.0  # along the spine (stations: chords of the arc)
