"""OccBackend.boolean asks OCCT whether the boolean ran, and says why when it did not.

``BRepAlgoAPI_Cut/Fuse/Common`` record a failure in their report instead of raising: ``Shape()`` then
either raises a bare ``StdFail_NotDone`` or hands back a degenerate shape. The other BOP verbs of
the backend check ``HasErrors()`` and name OCCT's alerts; boolean now does the same."""

from __future__ import annotations

import pytest

pytest.importorskip("OCC.Core.BRepAlgoAPI")

from OCC.Core.BRepPrimAPI import BRepPrimAPI_MakeBox  # noqa: E402
from OCC.Core.TopoDS import TopoDS_Shape  # noqa: E402

from ada.geom.booleans import BoolOpEnum  # noqa: E402
from ada.occ.backend import OccBackend  # noqa: E402


@pytest.fixture(scope="module")
def backend() -> OccBackend:
    return OccBackend()


def _box(x: float = 0.0):
    from OCC.Core.gp import gp_Pnt

    return BRepPrimAPI_MakeBox(gp_Pnt(x, 0, 0), 1.0, 1.0, 1.0).Shape()


@pytest.mark.parametrize("op", list(BoolOpEnum), ids=lambda o: o.name)
def test_a_failed_boolean_names_the_algorithm_and_its_alerts(backend, op):
    with pytest.raises(RuntimeError, match=r"BRepAlgoAPI_\w+ reported errors \[.*NullInputShapes"):
        backend.boolean(op, _box(), TopoDS_Shape())


def test_a_good_boolean_still_returns_its_shape(backend):
    out = backend.boolean(BoolOpEnum.DIFFERENCE, _box(), _box(0.5))
    assert not out.IsNull()
    assert backend.volume(out) == pytest.approx(0.5)
