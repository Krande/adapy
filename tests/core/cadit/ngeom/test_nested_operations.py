"""The operands of a boolean operation with operations of their own: each is itself first, and then joined or cut."""

from __future__ import annotations

import numpy as np
import pytest

from ada.cadit.ngeom.serialize import serialize_geometries
from ada.geom import Geometry
from ada.geom.booleans import BooleanOperation, BoolOpEnum
from ada.geom.placement import Axis2Placement3D, Direction, Point
from ada.geom.solids import Box
from ada.geom.surfaces import HalfSpaceSolid, Plane

UNION, DIFFERENCE, INTERSECTION = BoolOpEnum.UNION, BoolOpEnum.DIFFERENCE, BoolOpEnum.INTERSECTION


def _at(x, y, z):
    return Axis2Placement3D(Point(x, y, z), Direction(0, 0, 1), Direction(1, 0, 0))


def _box(low, size, *operations):
    return Geometry("box", Box(_at(*low), *size), bool_operations=[BooleanOperation(o, op) for op, o in operations])


def _above(z):
    """All that is above ``z``"""
    return Geometry("above", HalfSpaceSolid(Plane(_at(0, 0, z)), agreement_flag=False))


def _volume(backend, geometry) -> float:
    mesh = backend.tessellate_stream([("solid", geometry)])
    points = np.asarray(mesh.positions, dtype=float).reshape(-1, 3)
    a, b, c = (points[np.asarray(mesh.indices).reshape(-1, 3)[:, i]] for i in range(3))
    return abs(float(np.einsum("ij,ij->i", a, np.cross(b, c)).sum())) / 6.0


UNIT = (1, 1, 1)
CASES = {
    # A second box beside the first, clipped to its lower half
    "union of a clipped solid": (_box((0, 0, 0), UNIT, (UNION, _box((3, 0, 0), UNIT, (DIFFERENCE, _above(0.5))))), 1.5),
    # The same far away: the half-space reaches all of the solid it cuts, and nothing else
    "far away": (_box((0, 0, 0), UNIT, (UNION, _box((300, 0, 0), (9, 9, 9), (DIFFERENCE, _above(1))))), 1 + 81),
    # What has a hole cuts all but what is in the hole
    "difference with a holed solid": (
        _box(
            (0, 0, 0),
            (4, 4, 1),
            (DIFFERENCE, _box((1, 1, -1), (2, 2, 3), (DIFFERENCE, _box((1.5, 1.5, -2), (1, 1, 5))))),
        ),
        16 - 4 + 1,
    ),
    "three deep": (
        _box(
            (0, 0, 0),
            (4, 4, 1),
            (
                DIFFERENCE,
                _box(
                    (1, 1, -1),
                    (2, 2, 3),
                    (DIFFERENCE, _box((1.5, 1.5, -2), (1, 1, 5), (DIFFERENCE, _above(0.5)))),
                ),
            ),
        ),
        16 - 4 + 0.5,
    ),
    "intersection with a union": (
        _box((0, 0, 0), (4, 1, 1), (INTERSECTION, _box((0, 0, 0), UNIT, (UNION, _box((3, 0, 0), UNIT))))),
        2.0,
    ),
    # A half-space after a union cuts all that is joined by then
    "a union, then clipped": (
        _box((0, 0, 0), UNIT, (UNION, _box((30, 0, 0), UNIT)), (DIFFERENCE, _above(0.5))),
        1.0,
    ),
    "a union in the operand, then clipped": (
        _box(
            (0, 0, 0),
            UNIT,
            (UNION, _box((5, 0, 0), UNIT, (UNION, _box((50, 0, 0), UNIT)))),
            (DIFFERENCE, _above(0.5)),
        ),
        1.5,
    ),
    # Operations of the inner geometry come first
    "a geometry in a geometry": (
        Geometry(
            "outer",
            _box((0, 0, 0), UNIT, (DIFFERENCE, _above(0.5))),
            bool_operations=[BooleanOperation(_box((0, 0, 0), UNIT), UNION)],
        ),
        1.0,
    ),
}


@pytest.mark.adacpp
@pytest.mark.parametrize("case", CASES)
def test_an_operand_has_its_own_operations(pinned_backend, case):
    geometry, volume = CASES[case]
    assert _volume(pinned_backend, geometry) == pytest.approx(volume, rel=1e-5)


def test_an_operand_without_operations_is_the_same_bytes_wrapped_or_not():
    def wrapped(operand):
        return serialize_geometries(
            [("solid", Geometry("box", Box(_at(0, 0, 0), 1, 1, 1), bool_operations=[BooleanOperation(operand, UNION)]))]
        )

    other = Box(_at(0.5, 0, 0), 1, 1, 1)
    assert wrapped(Geometry("other", other)) == wrapped(other)


def test_a_half_space_has_the_same_bytes_after_a_union_within_its_reach():
    """The box that stands for it is made for the first solid, and larger only where that does not do"""

    def half_space_box(*before):
        import ada.cadit.ngeom.serialize as serialize

        made = []
        encoder = serialize._Encoder()
        add = encoder._add
        encoder._add = lambda tag, body: made.append((tag, body)) or add(tag, body)
        encoder.root(_box((0, 0, 0), UNIT, *before, (DIFFERENCE, _above(0.5))))
        placements = [body for tag, body in made if tag == serialize._PLACEMENT3]
        depths = [body[-8:] for tag, body in made if tag == serialize._EXTRUDED_AREA_SOLID]
        return placements[-1], depths[-1]

    assert half_space_box((UNION, _box((0.5, 0, 0), UNIT))) == half_space_box()
    assert half_space_box((UNION, _box((30, 0, 0), UNIT))) != half_space_box()
