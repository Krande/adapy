"""The world matrix of a parent placement is worked out once per file, and gives the same as ifcopenshell's own."""

import ifcopenshell
import numpy as np
import pytest
from ifcopenshell.util.placement import get_local_placement as reference

from ada.cadit.ifc.read.geom import placement as mod


def _chain():
    f = ifcopenshell.file(schema="IFC4")

    def axis(origin, x=(1.0, 0.0, 0.0), z=(0.0, 0.0, 1.0)):
        return f.create_entity(
            "IfcAxis2Placement3D",
            f.create_entity("IfcCartesianPoint", origin),
            f.create_entity("IfcDirection", z),
            f.create_entity("IfcDirection", x),
        )

    site = f.create_entity("IfcLocalPlacement", None, axis((10.0, 0.0, 0.0), x=(0.0, 1.0, 0.0)))
    storey = f.create_entity("IfcLocalPlacement", site, axis((0.0, 5.0, 3.0), z=(0.0, 1.0, 0.0)))
    return f, storey, [f.create_entity("IfcLocalPlacement", storey, axis((float(i), 2.0, 1.0))) for i in range(5)]


def test_same_matrices_as_ifcopenshell(monkeypatch):
    f, storey, products = _chain()
    calls = []
    original = mod.rigid_axis2placement
    monkeypatch.setattr(mod, "rigid_axis2placement", lambda p: calls.append(p.id()) or original(p))

    with mod.shared_parent_placements():
        got = [mod.get_local_placement(p) for p in products]
    for m, p in zip(got, products):
        assert np.allclose(m, reference(p))
    assert len(calls) == len(products) + 2, "the storey and the site once each"
    assert mod._PARENT_MATRICES.get() is None

    calls.clear()
    assert np.allclose(mod.get_local_placement(products[0]), reference(products[0]))
    assert len(calls) == 3, "nothing is kept outside the block"


def test_nothing_is_kept_after_an_error():
    with pytest.raises(RuntimeError):
        with mod.shared_parent_placements():
            raise RuntimeError
    assert mod._PARENT_MATRICES.get() is None
    assert np.allclose(mod.get_local_placement(None), np.eye(4))
