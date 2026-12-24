from __future__ import annotations

from typing import TYPE_CHECKING, Iterable

from ada.api.primitives.base import Shape
from ada.base.units import Units
from ada.geom import Geometry

if TYPE_CHECKING:
    from ada import Point


class PrimSphere(Shape):
    def __init__(self, name, cog: Iterable[float] | Point, radius, **kwargs):
        self.radius = radius
        super(PrimSphere, self).__init__(name=name, cog=cog, **kwargs)

    def geom_occ(self):
        # Build through the active CAD backend (construction seam) rather than
        # the OCC-only geom_to_occ_geom, so this works under adacpp too.
        from ada.cad import active_backend

        return active_backend().build(self.solid_geom())

    def solid_geom(self) -> Geometry:
        from ada.geom.points import Point
        from ada.geom.solids import Sphere

        # In the local system of the sphere. Consumers apply its absolute placement (see BackendGeom.world_matrix).
        sphere = Sphere(Point(*self.cog.copy()), self.radius)
        booleans = [x.operation(self) for x in self.booleans]
        return Geometry(self.guid, sphere, self.color, bool_operations=booleans)

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        if isinstance(value, str):
            value = Units.from_str(value)
        if value != self._units:
            scale_factor = Units.get_scale_factor(self._units, value)
            self.placement = self.placement.with_scaled_origin(scale_factor)

            self.cog = [x * scale_factor for x in self.cog]
            self.radius = self.radius * scale_factor
            # OCC body cached transiently — never stored in the
            # serialisable ``_geom`` slot. The parametric (cog,
            # radius) is the durable representation.
            self._units = value
            self._convert_booleans(value)
            self._occ_cache = self.geom_occ()

    def __repr__(self):
        return f'PrimSphere("{self.name}", {self.cog.tolist()}, {self.radius})'
