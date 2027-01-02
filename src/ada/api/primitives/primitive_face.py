from __future__ import annotations

from typing import TYPE_CHECKING

from ada.api.curves import CurvePoly2d
from ada.api.primitives.base import Shape
from ada.base.units import Units
from ada.geom import Geometry
from ada.geom.surfaces import CurveBoundedPlane, Plane

if TYPE_CHECKING:
    from ada.cad import ShapeHandle


class PrimFace(Shape):
    def __init__(self, name, curve2d: list[tuple], normal=None, origin=None, xdir=None, tol=1e-3, **kwargs):
        self._name = name
        if isinstance(curve2d, CurvePoly2d):
            poly = curve2d
        else:
            poly = CurvePoly2d(
                points2d=curve2d,
                normal=normal,
                origin=origin,
                xdir=xdir,
                tol=tol,
                parent=self,
            )

        self._poly = poly
        super(PrimFace, self).__init__(name=name, **kwargs)

    @property
    def poly(self) -> CurvePoly2d:
        return self._poly

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        if isinstance(value, str):
            value = Units.from_str(value)
        if value != self._units:
            scale_factor = Units.get_scale_factor(self._units, value)
            self._scale_position(scale_factor)
            self._poly = self.poly.scaled(scale_factor, Units.get_general_point_tol(value))
            self._units = value
            self._convert_booleans(value)

    def solid_occ(self) -> ShapeHandle:
        from ada.cad.shape_cache import get_solid_occ

        return get_solid_occ(self)

    def solid_geom(self) -> Geometry:
        from ada.geom.curves import IndexedPolyCurve
        from ada.geom.placement import Axis2Placement3D

        outer_curve: IndexedPolyCurve = self.poly.curve_geom()

        place = Axis2Placement3D(self.poly.origin, axis=self.poly.normal, ref_direction=self.poly.xdir)
        plane = Plane(place)
        surface = CurveBoundedPlane(plane, outer_curve)
        booleans = [x.operation(self) for x in self.booleans]

        return Geometry(self.guid, surface, self.color, bool_operations=booleans)

    def __repr__(self):
        return f'{self.__class__.__name__}("{self.name}", curve2d={self.poly.points2d})'

    @classmethod
    def from_3d_points(cls, name: str, points3d):
        curve = CurvePoly2d.from_3d_points(points3d)
        return cls(name, curve)
