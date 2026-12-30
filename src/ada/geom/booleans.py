from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from ada.geom import Geometry


class BoolOpEnum(Enum):
    UNION = "UNION"
    INTERSECTION = "INTERSECTION"
    DIFFERENCE = "DIFFERENCE"

    @classmethod
    def from_str(cls, value) -> BoolOpEnum:
        enum_map = {x.value.lower(): x for x in cls}
        return enum_map.get(value.lower())


@dataclass(slots=True)
class BooleanResult:
    first_operand: Any
    second_operand: Any
    operator: BoolOpEnum


@dataclass(slots=True)
class BooleanOperation:
    second_operand: Geometry
    operator: BoolOpEnum


def with_operations(geom: Geometry) -> Geometry:
    """``geom`` with a ``BooleanResult`` of solids stated as its first solid and the operations on that, which is what
    the CAD backends build. Returned as it is when it is none, or has a face set as an operand: a cut of faces is not
    the cut of the solid in them."""
    from dataclasses import replace

    import ada.geom.surfaces as su
    from ada.geom import Geometry

    first, operations = geom.geometry, []
    while isinstance(first, BooleanResult):
        operand = with_operations(Geometry(geom.id, first.second_operand, geom.color))
        operations.append(BooleanOperation(operand, first.operator))
        first = first.first_operand
    operands = [first, *(op.second_operand.geometry for op in operations)]
    if not operations or any(
        isinstance(o, (BooleanResult, su.ClosedShell, su.ConnectedFaceSet, su.OpenShell)) for o in operands
    ):
        return geom
    return replace(geom, geometry=first, bool_operations=[*reversed(operations), *geom.bool_operations])
