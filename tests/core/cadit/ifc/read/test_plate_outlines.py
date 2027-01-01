"""When a plate's outline is taken without building its curve a second time to compare the two."""

from __future__ import annotations

import math
import random

import pytest

import ada
from ada.api.curves import CurvePoly2d
from ada.cadit.ifc.read import read_plates
from ada.core.curve_utils import (
    POINT_TOLERANCE,
    SHORT_EDGE_TOL_MARGIN,
    is_plain_polygon,
)
from ada.geom.curves import ArcLine, Edge, IndexedPolyCurve

LIMIT = SHORT_EDGE_TOL_MARGIN * POINT_TOLERANCE


def _loop(points) -> IndexedPolyCurve:
    return IndexedPolyCurve([Edge(a, b) for a, b in zip(points, [*points[1:], points[0]])])


def _fully_compared(outline) -> bool | None:
    """What building the curve says; None where it can not be built."""
    try:
        return read_plates._same_outline(outline, CurvePoly2d(outline.to_points2d()).curve_geom())
    except Exception:  # noqa: BLE001 - as the reader has it: no plate outline
        return None


def _outlines():
    """``(name, outline)`` of many kinds, in metres and in millimetres, both ways round."""
    square = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0)]
    kinds = {
        "square": square,
        "triangle": square[:3],
        "two corners": square[:2],
        "collinear point": [(0.0, 0.0), (0.5, 0.0), *square[1:]],
        "all on a line": [(0.0, 0.0), (1.0, 0.0), (2.0, 0.0)],
        "back on itself": [(0.0, 0.0), (1.0, 0.0), (0.5, 0.0), (0.5, 1.0)],
        "crossing": [(0.0, 0.0), (1.0, 1.0), (1.0, 0.0), (0.0, 1.0)],
        "doubled point": [square[0], *square],
        "first point again": [*square, square[0]],
        "touching itself": [(0.0, 0.0), (1.0, 0.0), (0.5, 0.5), (1.0, 1.0), (0.0, 1.0), (0.5, 0.5)],
        "far from the origin": [(x + 1e6, y - 1e6) for x, y in square],
    }
    for share in (1e-7, 0.01, 0.1, 0.5, 0.9, 0.999999, 1.0, 1.000001, 1.1, 2.0, 10.0):
        e = share * LIMIT
        kinds[f"chamfer {share}"] = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0 - e), (1.0 - e, 1.0), (0.0, 1.0)]
        kinds[f"strip {share}"] = [(0.0, 0.0), (1.0, 0.0), (1.0, e), (0.0, e)]
        kinds[f"closing edge {share}"] = [*square, (0.0, e)]
        kinds[f"tiny {share}"] = [(x * e, y * e) for x, y in square]
    rng = random.Random(3)
    for i in range(300):
        n, size = rng.randint(3, 12), 10.0 ** rng.uniform(-4, 3)
        kinds[f"random {i}"] = [(rng.uniform(-size, size), rng.uniform(-size, size)) for _ in range(n)]
    for name, points in kinds.items():
        for unit in (1.0, 1000.0):
            scaled = [(x * unit, y * unit) for x, y in points]
            yield f"{name} x {unit:g}", _loop(scaled)
            yield f"{name} x {unit:g}, the other way", _loop(scaled[::-1])

    r = math.sqrt(0.5) * 0.2
    fillet = ArcLine((0.8, 0.0), (0.8 + r, 0.2 - r), (1.0, 0.2))
    yield "rounded corner", IndexedPolyCurve(
        [Edge((0, 0), (0.8, 0)), fillet, Edge((1, 0.2), (1, 1)), Edge((1, 1), (0, 0))]
    )
    end = [Edge((0, 0), (1, 0)), ArcLine((1, 0), (1.5, 0.5), (1, 1)), Edge((1, 1), (0, 1)), Edge((0, 1), (0, 0))]
    yield "half circle", IndexedPolyCurve(end)
    yield "open end", IndexedPolyCurve(_loop(square).segments[:3])
    gap = _loop(square).segments[:3] + [Edge((0.0, 1.0), (0.0, 0.3))]
    yield "last edge too short", IndexedPolyCurve(gap)
    hole = [Edge((0, 0), (1, 0)), Edge((1, 0.4), (1, 1)), Edge((1, 1), (0, 1)), Edge((0, 1), (0, 0))]
    yield "gap between two edges", IndexedPolyCurve(hole)
    yield "three coordinates", _loop([(x, y, 0.0) for x, y in square])
    for value in (math.nan, math.inf):
        yield f"{value}", _loop([*square, (value, 0.5)])


def test_the_short_way_agrees_with_building_the_curve(monkeypatch):
    compared = []
    original = read_plates._same_outline
    full = {name: _fully_compared(outline) for name, outline in _outlines()}
    monkeypatch.setattr(read_plates, "_same_outline", lambda a, b: compared.append(a) or original(a, b))

    short = set()
    for name, outline in _outlines():
        compared.clear()
        try:
            got = read_plates._rebuilt_from(outline, outline.to_points2d())
        except Exception:  # noqa: BLE001 - as _fully_compared
            got = None
        assert got == full[name], name
        if got and not compared:
            short.add(name)

    assert {"square x 1", "square x 1000, the other way", "collinear point x 1", "strip 1.1 x 1"} <= short
    assert not short & {"strip 0.9 x 1", "closing edge 0.5 x 1", "doubled point x 1", "first point again x 1"}
    assert not short & {"rounded corner", "half circle", "open end", "last edge too short", "gap between two edges"}
    assert not short & {"three coordinates", "nan", "inf", "two corners x 1"}


@pytest.mark.parametrize("tol", [1e-6, POINT_TOLERANCE, 0.5])
def test_a_plain_polygon_is_built_with_its_own_corners(tol):
    from ada.core.curve_utils import build_polycurve

    n_plain = 0
    for name, outline in _outlines():
        points = outline.to_points2d()
        if not is_plain_polygon(points, tol):
            continue
        n_plain += 1
        built = [(tuple(map(float, s.p1)), tuple(map(float, s.p2))) for s in build_polycurve(points, tol)]
        edges = [(tuple(map(float, a)), tuple(map(float, b))) for a, b in zip(points, [*points[1:], points[0]])]
        assert sorted(built) == sorted(edges), name
    assert n_plain > 100


@pytest.mark.parametrize("units", ["m", "mm"])
def test_only_a_plate_that_can_differ_has_its_curve_built_twice(tmp_path, monkeypatch, units):
    k = 1000.0 if units == "mm" else 1.0
    sharp = [(0, 0), (k, 0), (k, k), (0, k)]
    rounded = [(0, 0), (k, 0), (k, k, 0.2 * k), (0, k)]
    part = ada.Part("P", units=units)
    for i in range(5):
        part.add_plate(ada.Plate(f"sharp{i}", sharp, 0.01 * k, origin=(0, 0, i * k), units=units))
    part.add_plate(ada.Plate("rounded", rounded, 0.01 * k, origin=(0, 0, 9 * k), units=units))
    (ada.Assembly(units=units) / part).to_ifc(tmp_path / "plates.ifc", writer="ifcopenshell")

    compared = []
    original = read_plates._same_outline
    monkeypatch.setattr(read_plates, "_same_outline", lambda a, b: compared.append(a) or original(a, b))
    plates = list(ada.from_ifc(tmp_path / "plates.ifc", reader="ifcopenshell").get_all_physical_objects())
    assert len(compared) == 1
    assert len(plates) == 6 and all(type(pl) is ada.Plate for pl in plates)
    assert [len(pl.poly.radiis) for pl in sorted(plates, key=lambda pl: pl.name)] == [1, 0, 0, 0, 0, 0]
