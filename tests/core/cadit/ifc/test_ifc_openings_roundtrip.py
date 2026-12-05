"""An element's cuts survive an IFC round trip: written as IfcOpeningElements, read back as booleans
of the same primitives, where they were."""

from __future__ import annotations

import numpy as np
import pytest

import ada


def _cut_plate():
    pl = ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01, origin=(10, 20, 5))
    pl.add_boolean(ada.PrimCyl("hole", (10.5, 20.5, 4.9), (10.5, 20.5, 5.1), 0.1))
    pl.add_boolean(
        ada.PrimExtrude(
            "tri", [(0, 0), (0.2, 0), (0.1, 0.2)], 0.3, normal=(0, 0, 1), origin=(11.5, 20.3, 4.85), xdir=(1, 0, 0)
        )
    )
    return pl


def _cut_beam():
    bm = ada.Beam("bm", (0, 3, 0), (2, 3, 0), "IPE300", up=(0, 0, 1))
    bm.add_boolean(ada.PrimCyl("web_hole", (1.0, 2.8, 0.0), (1.0, 3.2, 0.0), 0.05))
    return bm


def _world_solid(prim):
    g = prim.solid_geom().geometry
    m = prim.world_matrix()
    loc = np.asarray(g.position.location, float)
    return loc if m is None else (np.asarray(m, float) @ np.append(loc, 1.0))[:3]


@pytest.mark.parametrize("make", [_cut_plate, _cut_beam], ids=["plate", "beam"])
def test_cuts_come_back_from_ifc_as_the_booleans_they_were_written_from(make, tmp_path):
    obj = make()
    a = ada.Assembly("A") / (ada.Part("P") / [obj])
    path = tmp_path / "cuts.ifc"
    a.to_ifc(path)
    back = {o.name: o for o in ada.from_ifc(path).get_all_physical_objects()}[obj.name]
    assert len(back.booleans) == len(obj.booleans)
    for b0, b1 in zip(sorted(obj.booleans, key=lambda b: b.name), sorted(back.booleans, key=lambda b: b.name)):
        assert type(b1.primitive).__name__ == type(b0.primitive).__name__
        np.testing.assert_allclose(_world_solid(b1.primitive), _world_solid(b0.primitive), atol=1e-6)
