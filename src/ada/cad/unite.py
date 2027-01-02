"""The boolean operations of a geometry, carried out by a CAD backend, and unions of many solids that do not take the
square of their number.

Each union with a body of n solids looks at all of them again, so 200 solids one after the other take a hundred times as
long as 20. Solids whose boxes do not meet have nothing to unite: they are put side by side. Those that may touch are
united two by two, then the results two by two.
"""

from __future__ import annotations

from itertools import groupby
from typing import TYPE_CHECKING, Callable

import numpy as np

from ada.geom.booleans import BoolOpEnum

if TYPE_CHECKING:
    from ada.cad import CadBackend, ShapeHandle
    from ada.geom import Geometry
    from ada.geom.booleans import BooleanOperation

__all__ = ["apply_operations", "united"]


def apply_operations(
    backend: CadBackend,
    shape: ShapeHandle,
    operations: list[BooleanOperation],
    build: Callable[[Geometry], ShapeHandle],
) -> ShapeHandle:
    """``shape`` after ``operations``, one after the other, those unions that follow each other at once. ``build`` makes
    the shape of an operand."""
    for operator, some in groupby(operations or (), key=lambda op: op.operator):
        operands = (build(op.second_operand) for op in some)
        if operator == BoolOpEnum.UNION:
            shape = united(backend, [shape, *operands])
            continue
        for operand in operands:
            shape = backend.boolean(operator, shape, operand)
    return shape


def united(backend: CadBackend, shapes: list[ShapeHandle]) -> ShapeHandle:
    """The union of ``shapes``. Solids that share nothing stay solids of their own."""
    groups = [[shapes[i] for i in group] for group in _meeting(backend, shapes)] if len(shapes) > 1 else [shapes]
    return _side_by_side(backend, [_united_in_pairs(backend, group) for group in groups])


def _united_in_pairs(backend, shapes: list):
    while len(shapes) > 1:
        pairs = [shapes[i : i + 2] for i in range(0, len(shapes), 2)]
        shapes = [backend.boolean(BoolOpEnum.UNION, *pair) if len(pair) == 2 else pair[0] for pair in pairs]
    return shapes[0]


def _side_by_side(backend, shapes: list):
    if len(shapes) == 1:
        return shapes[0]
    try:
        return backend.deserialize_brep(backend.serialize_cells(shapes))
    except NotImplementedError:  # a kernel that puts no shapes in one
        return _united_in_pairs(backend, shapes)


def _meeting(backend, shapes: list) -> list[list[int]]:
    """The indices of ``shapes`` in groups, no box of one meeting a box of another. In a group they follow each other
    along its longest side, so that what is united in pairs is mostly next to each other."""
    boxes = np.array([backend.bbox(s, optimal=False) for s in shapes], dtype=float)
    low, high = boxes[:, :3], boxes[:, 3:]
    groups, left = [], np.arange(len(shapes))
    while len(left):
        group, left = [int(left[0])], left[1:]
        for i in group:  # which grows by what meets it
            meets = ((low[left] <= high[i]) & (low[i] <= high[left])).all(axis=1)
            group += left[meets].tolist()
            left = left[~meets]
        groups.append(group)
    for group in groups:
        side = int(np.argmax(high[group].max(axis=0) - low[group].min(axis=0)))
        group.sort(key=lambda i: low[i, side])
    return groups
