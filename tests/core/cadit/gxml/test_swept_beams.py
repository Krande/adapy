"""A swept beam is written to Genie XML as one curved beam on the legs and bends of its path."""

from __future__ import annotations

import math
import xml.etree.ElementTree as ET

import numpy as np
import pytest

import ada
import ada.geom.curves as cu
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.writer import part_to_sat_writer

BEND = [(0, 0, 0), (3, 0, 0, 1.0), (3, 3, 0)]
UP = (0, 0, 1)


def _sweep(path=BEND, up=UP, **kwargs) -> ada.BeamSweep:
    return ada.BeamSweep("s", path, "IPE200", up=up, **kwargs)


def _half(name, start, on, end) -> ada.BeamRevolve:
    return ada.BeamRevolve(name, ada.CurveRevolve(start, end, point_on=on), "IPE200")


def _write(tmp_path, *objects, placement=None) -> list[ET.Element]:
    part = ada.Part("p", **({} if placement is None else {"placement": placement})) / list(objects)
    (ada.Assembly("a") / part).to_genie_xml(tmp_path / "a.xml", embed_sat=True)
    return [e for e in ET.parse(tmp_path / "a.xml").iter() if e.get("name") == "s"]


def _xyz(el) -> list[float]:
    return [float(el.get(k)) for k in "xyz"]


def _guides(beam) -> list:
    return [[_xyz(p) for p in seg.iter("position")] for seg in beam.iter("curved_segment")]


def test_every_leg_and_bend_is_a_segment_on_its_own_edge(tmp_path):
    (beam,) = _write(tmp_path, _sweep())
    assert beam.tag == "curved_beam"
    np.testing.assert_allclose(
        _guides(beam), [[(0, 0, 0), (2, 0, 0)], [(2, 0, 0), (3, 1, 0)], [(3, 1, 0), (3, 3, 0)]], atol=1e-6
    )
    refs = [[e.get("edge_ref") for e in seg.iter("edge")] for seg in beam.iter("curved_segment")]
    assert [len(r) for r in refs] == [1, 1, 1] and len({r[0] for r in refs}) == 3
    assert [seg.get("index") for seg in beam.iter("curved_segment")] == ["1", "2", "3"]


def test_it_is_read_back_along_the_same_path(tmp_path):
    _write(tmp_path, _sweep())
    back = list(ada.from_genie_xml(tmp_path / "a.xml").get_all_physical_objects(by_type=(ada.Beam, ada.BeamRevolve)))
    (bend,) = [b for b in back if isinstance(b, ada.BeamRevolve)]
    assert len(back) == 3 and bend.curve.radius == pytest.approx(1.0) and abs(bend.curve.angle) == pytest.approx(90.0)


def test_its_axes_are_those_at_the_start_of_the_path(tmp_path):
    """The chord from end to end leans by 45 degrees here."""
    (beam,) = _write(tmp_path, _sweep([(0, 0, 0), (3, 0, 0, 1.0), (3, 0, 3)]))
    axes = {v.get("dir"): _xyz(v) for v in beam.find("local_system")}
    np.testing.assert_allclose([axes[k] for k in "xyz"], np.eye(3), atol=1e-9)


def test_an_upright_half_circle_has_the_axes_of_its_start(tmp_path):
    """Its path starts along the up of its chord."""
    arch = cu.ArcLine(ada.Point(0, 0, 0), ada.Point(2, 0, 2), ada.Point(4, 0, 0))
    (beam,) = _write(tmp_path, _sweep(arch, up=(-1, 0, 0)))
    axes = {v.get("dir"): _xyz(v) for v in beam.find("local_system")}
    np.testing.assert_allclose([axes[k] for k in "xz"], [(0, 0, 1), (-1, 0, 0)], atol=1e-9)


def test_it_is_written_where_its_part_is(tmp_path):
    (beam,) = _write(tmp_path, _sweep(), placement=ada.Placement((10, 0, 0), xdir=(0, 1, 0), zdir=(0, 0, 1)))
    np.testing.assert_allclose(_guides(beam)[1], [(10, 2, 0), (9, 3, 0)], atol=1e-6)
    axes = {v.get("dir"): _xyz(v) for v in beam.find("local_system")}
    np.testing.assert_allclose(axes["x"], (0, 1, 0), atol=1e-9)


def test_one_offset_at_both_ends_is_the_same_vector_all_along(tmp_path):
    (beam,) = _write(tmp_path, _sweep(e1=(0.1, 0, 0.2), e2=(0.1, 0, 0.2)))
    (stated,) = beam.iter("constant_curve_offset")
    assert stated.get("use_local_system") == "false"
    np.testing.assert_allclose(_xyz(stated.find("constant_offset")), (-0.1, 0, -0.2), atol=1e-9)


def test_a_beam_that_meets_a_leg_parts_it():
    sweep = _sweep()
    sw = part_to_sat_writer(ada.Part("p") / [sweep, ada.Beam("b", (1, 0, 0), (1, -2, 0), "IPE200")])
    assert [len(names) for _, names in sw.leg_edges[sweep.guid]] == [2, 1, 1]


RING = cu.IndexedPolyCurve(
    [
        cu.ArcLine(ada.Point(2, 0, 0), ada.Point(0, 2, 0), ada.Point(-2, 0, 0)),
        cu.ArcLine(ada.Point(-2, 0, 0), ada.Point(0, -2, 0), ada.Point(2, 0, 0)),
    ]
)
HALVES = [("s", (2, 0, 0), (0, 2, 0), (-2, 0, 0)), ("t", (-2, 0, 0), (0, -2, 0), (2, 0, 0))]


@pytest.mark.parametrize(
    "ring", [lambda: [_sweep(RING)], lambda: [_half(*h) for h in HALVES]], ids=["one sweep", "two beams"]
)
def test_the_two_halves_of_a_ring_are_two_edges(ring):
    """They have the same ends, and each runs from 0 to pi from its own start."""
    sw = part_to_sat_writer(ada.Part("p") / ring())
    edges = sw.get_entities_by_type(se.Edge)
    assert len(edges) == 2 and len({n for names in sw.edge_map.values() for n in names}) == 2
    tops = sorted(round(e.box[4], 3) for e in edges)
    assert tops == [0.0, 2.0] and math.isclose(min(e.box[1] for e in edges), -2.0, abs_tol=1e-6)
