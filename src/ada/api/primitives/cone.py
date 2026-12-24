from __future__ import annotations

import numpy as np

from ada.api.primitives.base import Shape
from ada.base.units import Units
from ada.cad import ShapeHandle
from ada.geom import Geometry


class PrimCone(Shape):
    def __init__(self, name, p1, p2, r, **kwargs):
        self.p1 = np.array(p1)
        self.p2 = np.array(p2)
        self.r = r
        super(PrimCone, self).__init__(name, geom=None, **kwargs)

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
            self.p1 = [x * scale_factor for x in self.p1]
            self.p2 = [x * scale_factor for x in self.p2]
            self.r = self.r * scale_factor
            self._units = value
            self._convert_booleans(value)

    def solid_occ(self) -> ShapeHandle:
        from ada.cad.shape_cache import get_solid_occ

        return get_solid_occ(self)

    def solid_geom(self) -> Geometry:
        from ada.geom.points import Point
        from ada.geom.solids import Cone

        cone = Cone.from_2points(Point(*self.p1), Point(*self.p2), self.r)
        booleans = [x.operation(self) for x in self.booleans]
        return Geometry(self.guid, cone, self.color, bool_operations=booleans)

    def __repr__(self):
        p1s = self.p1.tolist()
        p2s = self.p2.tolist()
        return f'PrimCone("{self.name}", {p1s}, {p2s}, {self.r})'
