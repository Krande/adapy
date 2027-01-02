from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

from ada.api.primitives.sphere import PrimSphere
from ada.base.units import Units

if TYPE_CHECKING:
    from ada import Placement, Point
    from ada.api.nodes import numeric


class MassPoint(PrimSphere):
    """Concept mass point object, added to handle export to genie xml without needing to use fem-object"""

    _units_stated = True

    def __init__(
        self,
        name: str,
        p: Point | Iterable[numeric, numeric, numeric],
        mass: float,
        radius=0.2,
        placement: Placement = None,
        units: Units | str | None = None,
    ):
        """``units`` is the unit of ``p`` and ``radius``. Left out, they are in the unit of the part the mass is added
        to (:meth:`ada.Part.add_mass`), and in metres until then."""
        super().__init__(
            name=name, cog=p, radius=radius, placement=placement, units=Units.M if units is None else units
        )
        self._units_stated = units is not None
        self.mass = mass

    def _take_units(self, units: Units) -> None:
        """Come into a part in ``units``: converted from the unit this was stated in, or as it is without one."""
        if self._units_stated:
            self.units = units
        self._units = units
        self._units_stated = True

    def __repr__(self):
        return f"{self.__class__.__name__}([{self.cog}, {self.mass})"
