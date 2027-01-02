"""The units a clash check's lengths are in.

A check judges by lengths -- a margin of 10 mm, an overlap of 2 mm, a patch of 200 mm² -- that mean the same
whatever unit a model is in, so every limit is in METRES, and so is every size that is measured: an overlap, a gap,
a distance, an area [m²]. COORDINATES stay in the unit of the members they were found between -- a joint's centre,
the nearest points, the patch outlines -- because a connection builder sets them against those members' own; the
result and each contact name that unit (``units``).
"""

from __future__ import annotations

from typing import Any, Iterable

from ada.base.units import Units

__all__ = ["metres_per_unit", "units_of"]


def metres_per_unit(units: Units | str) -> float:
    return Units.get_scale_factor(units, Units.M)


def units_of(members: Iterable[Any]) -> Units:
    """The one unit of ``members`` (metres where there are none). Raises ``ValueError`` where they have several:
    their coordinates cannot be compared."""
    units = {getattr(m, "units", None) or Units.M for m in members}
    if len(units) > 1:
        names = ", ".join(sorted(u.value for u in units))
        raise ValueError(f"the members are in different units ({names}), so where they meet cannot be told")
    return units.pop() if units else Units.M
