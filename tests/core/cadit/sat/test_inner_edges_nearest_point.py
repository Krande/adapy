"""What is written of plates and beams on B-spline plates does not depend on how near places are searched."""

from __future__ import annotations

import re

import numpy as np
from tests.core.cadit.sat.curved_faces import SAG, arched_face
from tests.core.cadit.sat.sat_topology import parse
from tests.core.geom.bspline_reference import PlainSearch

import ada
from ada.cadit.sat.write.writer import part_to_sat_writer
from ada.geom import Geometry
from ada.geom.bspline_surface import BSplineSurfacePoints
from ada.visit.colors import Color

NUMBER = re.compile(r"[-+]?\d+\.?\d*(?:[eE][-+]?\d+)?")
STAMP = re.compile(r"<session_info[^>]*>|<!\[CDATA\[.*?\]\]>", re.S)


def _model():
    """An arched plate, plates that stand on it inside, from its border and beside it, and beams along it."""

    def up(name, x, y0, y1, lift=0.0):
        z = 2 * SAG * x * (1 - x) + lift
        return ada.Plate.from_3d_points(name, [(x, y0, z), (x, y1, z), (x, y1, 1), (x, y0, 1)], 0.01)

    def along(name, x):
        z = 2 * SAG * x * (1 - x)
        return ada.Beam(name, (x, 0.2, z), (x, 0.8, z), "IPE200")

    arched = ada.PlateCurved("arched", Geometry(1, arched_face(), Color(0.5, 0.5, 0.5)), t=0.01)
    plates = [up("inside", 0.5, 0.25, 0.75), up("border", 0.25, 0.0, 0.5), up("above", 0.75, 0.25, 0.75, 0.05)]
    return ada.Assembly("A") / (ada.Part("P") / [arched, *plates, along("b1", 0.4), along("b2", 0.6)])


def _same_but_for_rounding(a: str, b: str) -> bool:
    if NUMBER.sub("#", a) != NUMBER.sub("#", b):
        return False
    numbers = (np.array(NUMBER.findall(text), dtype=float) for text in (a, b))
    return bool(np.allclose(*numbers, rtol=0, atol=1e-9))


def test_the_written_files_are_those_of_a_search_without_short_cuts(tmp_path, monkeypatch):
    def written(name):
        _model().to_genie_xml(tmp_path / name, embed_sat=True)
        return part_to_sat_writer(_model()).to_str(), STAMP.sub("", (tmp_path / name).read_text())

    sat, xml = written("fast.xml")
    made = BSplineSurfacePoints.__init__
    asked = []

    def plain(self, surface):
        made(self, surface)
        search = PlainSearch(surface)

        def nearest(pts):
            asked.append(len(pts))
            return search.nearest(pts)

        self.nearest = nearest

    monkeypatch.setattr(BSplineSurfacePoints, "__init__", plain)
    plain_sat, plain_xml = written("plain.xml")
    assert asked
    kinds = [sorted(kind for kind, _ in parse(text).values()) for text in (sat, plain_sat)]
    assert kinds[0] == kinds[1] and {"body", "face", "loop", "edge", "vertex"} <= set(kinds[0])
    assert _same_but_for_rounding(sat, plain_sat)
    assert _same_but_for_rounding(xml, plain_xml)
