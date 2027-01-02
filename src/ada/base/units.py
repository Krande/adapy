from __future__ import annotations

from enum import Enum
from functools import lru_cache

from ada.config import Config


class InvalidUnit(Exception):
    pass


class Units(Enum):
    M = "m"
    MM = "mm"

    @staticmethod
    def is_valid_unit(unit: str):
        return unit.lower() in list([x.value.lower() for x in Units])

    @staticmethod
    @lru_cache(maxsize=40)
    def from_str(unit: str) -> Units:
        units_map = {x.value.lower(): x for x in Units}
        unit_safe = units_map.get(unit.lower())
        if unit_safe is None:
            raise InvalidUnit
        return unit_safe

    @staticmethod
    def get_scale_factor(from_unit, to_unit) -> float:
        if isinstance(from_unit, str):
            from_unit = Units.from_str(from_unit)
        if isinstance(to_unit, str):
            to_unit = Units.from_str(to_unit)

        # Asked several times for every object of a model whose unit changes, and an enum is slow to hash
        if isinstance(from_unit, Units) and isinstance(to_unit, Units):
            if from_unit is to_unit:
                return 1.0
            return 1000.0 if to_unit is Units.MM else 0.001
        raise InvalidUnit(f"Unable to convert {from_unit=} {to_unit=}")

    @staticmethod
    def get_general_point_tol(units: str | Units):
        if isinstance(units, str):
            units = Units.from_str(units)

        if units == Units.MM:
            tol = Config().general_mmtol
        elif units == Units.M:
            tol = Config().general_mtol
        else:
            raise ValueError(f'Unknown unit "{units}"')
        return tol
