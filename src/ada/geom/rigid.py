"""An ``ada.geom`` tree carried by a rotation and a translation, exact and of the same kind.

What a geometry states in space moves: points, directions, placements, the axis of a revolution, the directrix and the
frames of a sweep. What it states in a frame of its own (the profile of an extrusion, the parameters of a curve, a curve
in the parameters of a surface) stays, as the frame moves. Without a CAD kernel.
"""

from __future__ import annotations

import copy
import dataclasses
from typing import Any

import numpy as np

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.geom.core import Geometry
from ada.geom.direction import Direction
from ada.geom.mirror import mirror_geometry, right_handed
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point
from ada.geom.scaling import COORD_FIELDS

__all__ = ["move_geometry"]

#: Curves stated in a plane or along another curve: the position of the solid swept along them places them.
_ALIGNMENTS = (cu.GradientCurve, cu.SegmentedReferenceCurve)


def move_geometry(geometry: Geometry, matrix) -> Geometry:
    """``geometry``, with its boolean operands and instances, carried by the 4x4 ``matrix``: a rotation and a
    translation, or a left-handed one, which places the mirror image (``ada.geom.mirror``)."""
    matrix = np.asarray(matrix, dtype=float)
    if np.linalg.det(matrix[:3, :3]) < 0.0:
        geometry, matrix = mirror_geometry(geometry), right_handed(matrix)
    return _Mover(matrix).geometry(geometry)


def _in_plane(obj: Any) -> bool:
    """Whether a curve is stated in the coordinates of a plane: it has a point of two coordinates."""
    if isinstance(obj, Point):
        return len(obj) == 2
    if isinstance(obj, (list, tuple)):
        return any(_in_plane(o) for o in obj)
    if dataclasses.is_dataclass(obj):
        return any(_in_plane(getattr(obj, f.name)) for f in dataclasses.fields(obj) if f.name != "pcurve")
    return False


class _Mover:
    def __init__(self, matrix: np.ndarray):
        self.m = matrix
        self._memo: dict[int, tuple[Any, Any]] = {}  # what two faces share stays shared

    def _point(self, p):
        if len(p) != 3:
            return p
        return Point(*(self.m[:3, :3] @ np.asarray(p, dtype=float) + self.m[:3, 3]))

    def _direction(self, d):
        return d if d is None or len(d) != 3 else Direction(*(self.m[:3, :3] @ np.asarray(d, dtype=float)))

    def geometry(self, g: Geometry) -> Geometry:
        operations = [dataclasses.replace(op, second_operand=self._item(op.second_operand)) for op in g.bool_operations]
        transforms = g.transforms
        if transforms:  # T M g = (T M T^-1) T g
            back = np.linalg.inv(self.m)
            transforms = [self.m @ np.asarray(m, dtype=float).reshape(4, 4) @ back for m in transforms]
        return dataclasses.replace(
            g, geometry=self._item(g.geometry), bool_operations=operations, transforms=transforms
        )

    def _coords(self, value):
        """The points of a field that holds coordinates, as points or as bare tuples"""
        if isinstance(value, np.ndarray) and value.ndim == 2:
            return np.array([self._point(p) for p in value], dtype=float)
        if len(value) and np.isscalar(value[0]):
            return self._point(value)
        return [self._coords(v) for v in value]

    def _item(self, obj: Any) -> Any:
        if isinstance(obj, Point):
            return self._point(obj)
        if isinstance(obj, Direction):
            return self._direction(obj)
        if isinstance(obj, (list, tuple)):
            return type(obj)(self._item(o) for o in obj)
        if not (dataclasses.is_dataclass(obj) or isinstance(obj, (Axis1Placement, Axis2Placement3D))):
            return obj
        if isinstance(obj, cu.Pcurve2dBSpline):
            return obj
        _, new = self._memo.get(id(obj), (None, None))
        if new is None:
            new = self._make(obj)
            self._memo[id(obj)] = (obj, new)
        return new

    def _make(self, obj: Any) -> Any:
        if isinstance(obj, Geometry):
            return self.geometry(obj)
        if isinstance(obj, Axis2Placement3D):
            return Axis2Placement3D(
                self._point(obj.location), self._direction(obj.axis), self._direction(obj.ref_direction)
            )
        if isinstance(obj, Axis1Placement):
            return Axis1Placement(self._point(obj.location), self._direction(obj.axis))
        if isinstance(obj, so.FixedReferenceSweptAreaSolid):
            return self._sweep(obj)
        if isinstance(obj, su.SurfaceOfLinearExtrusion) and obj.position is not None:
            return dataclasses.replace(obj, position=self._item(obj.position))  # its curve is in that frame
        keep = set()
        if isinstance(obj, (so.ExtrudedAreaSolid, so.RevolvedAreaSolid)):
            keep = {"swept_area", "end_swept_area", "extruded_direction"}  # in the frame of the position
        elif isinstance(obj, su.CurveBoundedPlane) and _in_plane([obj.outer_boundary, *(obj.inner_boundaries or [])]):
            keep = {"outer_boundary", "inner_boundaries"}
        elif isinstance(obj, cu.SurfaceCurve):
            keep = {"associated_pcurves"}
        new = copy.copy(obj)
        for f in dataclasses.fields(obj):
            value = getattr(obj, f.name)
            if f.name in keep or value is None:
                continue
            if f.name in COORD_FIELDS:
                value = self._coords(value)
            elif f.name == "normals":
                value = [self._direction(n) for n in value]
            else:
                value = self._item(value)
            setattr(new, f.name, value)
        return new

    def _sweep(self, s: so.FixedReferenceSweptAreaSolid) -> so.FixedReferenceSweptAreaSolid:
        from ada.geom.sweep_frames import swept_area_is_planar_2d

        position = self._item(s.position)
        if isinstance(s.directrix, _ALIGNMENTS):
            return dataclasses.replace(s, position=position)  # the only path that is in that frame
        frames = s.precomputed_frames
        if frames is not None:
            origins, *axes = (np.asarray(a, dtype=float) for a in frames)
            frames = (origins @ self.m[:3, :3].T + self.m[:3, 3], *(a @ self.m[:3, :3].T for a in axes))
        area = s.swept_area
        if getattr(area, "outer_curve", None) is not None and not swept_area_is_planar_2d(area):
            area = self._item(area)  # stated in space, where the sweep starts
        return dataclasses.replace(
            s,
            swept_area=area,
            position=position,
            directrix=self._item(s.directrix),
            fixed_reference=self._direction(s.fixed_reference if s.fixed_reference is not None else (0.0, 0.0, 1.0)),
            precomputed_frames=frames,
        )
