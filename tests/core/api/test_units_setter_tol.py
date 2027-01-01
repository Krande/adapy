"""Setting units to mm passes the mm point tolerance (not metre tolerance) when scaling 2D profiles."""

from __future__ import annotations

from ada.api.plates import Plate
from ada.api.primitives import BoolHalfSpace, PrimExtrude, PrimRevolve
from ada.base.units import Units
from ada.config import Config


def _capture_scale_tol(obj, target_units):
    seen: list[float] = []
    orig_scale = obj.poly.scale

    def spy(scale_factor, tol):
        seen.append(tol)
        return orig_scale(scale_factor, tol)

    obj.poly.scale = spy
    obj.units = target_units
    return seen


def test_units_setter_uses_mm_tolerance():
    pts = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    objs = [
        Plate("pl", pts, 0.02, units=Units.M),
        PrimExtrude("ex", pts, h=0.5, units=Units.M),
        PrimRevolve(
            "rv",
            [(1.0, 0.0), (2.0, 0.0), (2.0, 1.0), (1.0, 1.0)],
            rev_angle=90.0,
            origin=(0.0, 0.0, 0.0),
            xdir=(1.0, 0.0, 0.0),
            normal=(0.0, 0.0, 1.0),
            units=Units.M,
        ),
        BoolHalfSpace(origin=(0.0, 0.0, 0.0), normal=(0.0, 0.0, 1.0), name="hs", units=Units.M),
    ]
    for obj in objs:
        tols = _capture_scale_tol(obj, Units.MM)
        assert tols == [Config().general_mmtol], f"{type(obj).__name__} used {tols} instead of general_mmtol"
        tols_back = _capture_scale_tol(obj, Units.M)
        assert tols_back == [Config().general_mtol], f"{type(obj).__name__} used {tols_back} instead of general_mtol"
