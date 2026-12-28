"""A coedge that runs a whole circle backwards gives an edge that says so once.

The converter states the EdgeCurve in the loop's own direction, ``same_sense`` false where the coedge runs against the
curve. ``orientation`` false on top of that turns a closed edge round again: its two ends are one point, so the flags
are all there is to say which way it runs.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from ada.cadit.sat.parser import AcisToAdaConverter
from ada.cadit.sat.parser.acis_entities import (
    AcisCoedge,
    AcisEdge,
    AcisPoint,
    AcisVertex,
)
from ada.geom import curves as geo_cu
from ada.geom.curve_utils import runs_along_curve
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point


@pytest.mark.parametrize("edge_sense", ["forward", "reversed"])
@pytest.mark.parametrize("coedge_sense", ["forward", "reversed"])
def test_a_closed_coedge_runs_the_way_its_two_senses_say(monkeypatch, edge_sense, coedge_sense):
    entities = {
        1: AcisPoint(index=1, x=0.2, y=0.0, z=0.0),
        2: AcisVertex(index=2, point_ref=1),
        3: AcisEdge(index=3, start_vertex_ref=2, end_vertex_ref=2, curve_ref=4, sense=edge_sense),
        5: AcisCoedge(index=5, edge_ref=3, sense=coedge_sense),
    }
    circle = geo_cu.Circle(Axis2Placement3D(Point(0, 0, 0), np.array([0, 0, 1.0]), np.array([1.0, 0, 0])), 0.2)
    converter = AcisToAdaConverter(SimpleNamespace(entities=entities))
    monkeypatch.setattr(converter, "convert_curve", lambda ref: circle)
    edge = converter.convert_coedge(entities[5])
    assert runs_along_curve(edge) == (edge_sense == coedge_sense)
