"""Kernel-free uniform scaling of ``ada.geom`` trees.

Changing a shape's length unit scales its geometry by a constant factor. Doing that
on the ``ada.geom`` tree itself (instead of on a CAD-kernel body) keeps every
exporter that reads ``solid_geom()`` -- native STEP/IFC/GLB writers, tessellation --
consistent with the new unit, and needs neither pythonocc nor adacpp.

What scales by ``s``:

* points (``Point`` instances and coordinate fields given as raw tuples/arrays),
  placement origins, translation parts of ``Geometry.transforms``;
* length-valued scalars (radii, depths, profile dimensions, offsets, ...);
* curve and surface *parameters* whose parametrisation is a length (a line's
  parameter, a plane's UV, a cylinder's/cone's V, ...). Angle and knot-space
  parameters (circles, ellipses, B-splines) are unchanged.

What does not scale: directions, angles, slopes, knots, weights, indices.

A UV p-curve on a surface whose parametrisation convention is ambiguous under
scaling (a surface of revolution swept from a length-parametrised curve) is dropped
rather than guessed -- p-curves are optional hints that consumers re-derive.
"""

from __future__ import annotations

import copy
import dataclasses
import math
import numbers
from enum import Enum
from typing import Any

import numpy as np

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.config import logger
from ada.geom.core import Geometry
from ada.geom.direction import Direction
from ada.geom.points import Point

# Scalar fields measured in length units (scaled by ``s``), by field name.
LENGTH_FIELDS = frozenset(
    {
        "radius",
        "inner_radius",
        "fillet_radius",
        "bottom_radius",
        "major_radius",
        "minor_radius",
        "semi_axis",
        "semi_axis1",
        "semi_axis2",
        "semi_imag_axis",
        "focal_dist",
        "distance",
        "depth",
        "height",
        "x_length",
        "y_length",
        "z_length",
        "x_dim",
        "y_dim",
        "overall_width",
        "overall_depth",
        "flange_width",
        "web_thickness",
        "flange_thickness",
        "flange_edge_radius",
        "web_edge_radius",
        "fit_tolerance",
        "precision",
        # alignment curves (IFC4x3): lengths / length-valued spiral constants
        "clothoid_constant",
        "cosine_term",
        "constant_term",
        "segment_start",
        "segment_length",
    }
)

# Fields holding coordinates in whatever container form (Point, tuple, list of them,
# ndarray). Every numeric leaf is scaled.
COORD_FIELDS = frozenset(
    {
        "pnt",
        "start",
        "midpoint",
        "end",
        "location",
        "center",
        "coordinates",
        "control_points_list",
        "points",
        "polygon",
        "loop_vertex",
    }
)

# Scalar fields that are dimensionless or angular, or parameters handled per type
# below. Listed so that ``unclassified_float_fields`` can flag a newly added
# geometry field nobody decided on.
UNSCALED_FIELDS = frozenset(
    {
        "angle",
        "semi_angle",
        "flange_slope",
        "web_slope",
        "knots",
        "u_knots",
        "v_knots",
        "weights",
        "weights_data",
        "ref_direction",
        # parameters: scaled per their basis curve / surface, see the handlers below
        "trim1",
        "trim2",
        "parameter",
        "t_start",
        "t_end",
        "start_param",
        "end_param",
        "u",
        "v",
        "u1",
        "u2",
        "v1",
        "v2",
        "control_points_2d",
        "precomputed_frames",
    }
)


def rigid_and_scale(matrix) -> tuple[float, tuple] | None:
    """A 4x4 placement as ``(scale, rigid)``: a uniform scale about the local origin, then the rigid placement as a
    row-major flat 16-tuple. None when it stretches, shears or mirrors."""
    m = np.array(matrix, dtype=float)
    det = float(np.linalg.det(m[:3, :3]))
    if det <= 0.0:
        return None
    scale = det ** (1.0 / 3.0)
    scale = 1.0 if abs(scale - 1.0) < 1e-9 else scale
    m[:3, :3] /= scale
    if np.abs(m[:3, :3] @ m[:3, :3].T - np.eye(3)).max() > 1e-9:
        return None
    return scale, tuple(float(x) for x in m.ravel())


def scale_apart(matrix: list[float] | None) -> tuple[float, list[float] | tuple | None]:
    """A row-major flat 4x4 placement as ``(scale, rest)``: a uniform scale about the local origin, then what is left,
    a rigid placement that may mirror. As it is, with 1.0, when it scales nothing or not alike in all directions.

    Made for the matrices of the STEP readers. Those of adacpp have single precision, so a scale that is a short
    decimal but for that, as the ratio of two units is, is taken for that decimal."""
    if matrix is None:
        return 1.0, None
    axes = [(matrix[k], matrix[4 + k], matrix[8 + k]) for k in range(3)]
    sizes = [math.sqrt(x * x + y * y + z * z) for x, y, z in axes]
    scale = sum(sizes) / 3.0
    if abs(scale - 1.0) < 1e-6 or max(abs(size - scale) for size in sizes) > 1e-6 * scale:
        return 1.0, matrix
    short = float(f"{scale:.5g}")
    scale = short if abs(scale / short - 1.0) < 1e-7 else scale
    return scale, tuple(v if k % 4 == 3 or k > 11 else v / scale for k, v in enumerate(matrix))


def scale_geometry(geometry: Geometry, factor: float) -> Geometry:
    """A copy of ``geometry`` uniformly scaled about the local origin by ``factor``.

    Sub-objects shared within the tree (a B-rep edge curve used by two faces) stay
    shared in the copy. Boolean operands are scaled with it, and each per-instance
    ``transforms`` matrix ``M`` becomes ``S @ M @ S^-1`` so that the instance lands
    where ``S`` would have moved it.
    """
    scaler = _Scaler(float(factor))
    out = scaler.geometry(geometry)
    _report_unknown(scaler, geometry.id)
    return out


def scale_item(item: Any, factor: float) -> Any:
    """A uniformly scaled copy of a bare geometry item (curve, surface, solid, ...)."""
    scaler = _Scaler(float(factor))
    out = scaler.item(item)
    _report_unknown(scaler, type(item).__name__)
    return out


def _report_unknown(scaler: "_Scaler", what) -> None:
    if scaler.unknown:
        kinds = ", ".join(sorted(set(scaler.unknown)))
        logger.warning(
            "scale_geometry(%s): kept %d parameter value(s) on %s unscaled -- their parametrisation "
            "under scaling is unknown; trims on these may be off",
            what,
            len(scaler.unknown),
            kinds,
        )


def curve_parameter_scale(curve: Any, factor: float) -> float | None:
    """How a curve's parameter changes under a uniform scale by ``factor``:
    ``factor`` when it is a length, ``1.0`` when it is an angle / knot value,
    ``None`` when unknown."""
    if isinstance(curve, (cu.Line, cu.Edge)) and not isinstance(curve, cu.EdgeCurve):
        return factor
    if isinstance(curve, cu.EdgeCurve):
        return curve_parameter_scale(curve.edge_geometry, factor)
    if isinstance(curve, cu.Parabola):
        return factor  # OCC/ISO: P(u) = O + u^2/(4F) X + u Y, u is a length
    if isinstance(curve, (cu.Clothoid, cu.CosineSpiral)):
        return factor  # arc-length parametrised
    if isinstance(
        curve,
        (
            cu.Circle,
            cu.Ellipse,
            cu.Hyperbola,
            cu.BSplineCurveWithKnots,
            cu.PolyLine,
            cu.IndexedPolyCurve,
            cu.CompositeCurve,
            cu.ArcLine,
        ),
    ):
        return 1.0
    if isinstance(curve, (cu.TrimmedCurve, cu.OffsetCurve3D)):
        return curve_parameter_scale(curve.basis_curve, factor)
    if isinstance(curve, cu.SurfaceCurve):
        return curve_parameter_scale(curve.curve_3d, factor)
    return None


def surface_parameter_scale(surface: Any, factor: float) -> tuple[float, float] | None:
    """``(u, v)`` scale of a surface's parameters under a uniform scale by ``factor``;
    ``None`` when it can't be told."""
    if isinstance(surface, (su.Plane, su.CurveBoundedPlane)):
        return factor, factor
    if isinstance(surface, (su.CylindricalSurface, su.ConicalSurface)):
        return 1.0, factor  # u: angle, v: along the axis / generator
    if isinstance(surface, (su.SphericalSurface, su.ToroidalSurface, su.BSplineSurface)):
        return 1.0, 1.0
    if isinstance(surface, su.SurfaceOfLinearExtrusion):
        cu_scale = curve_parameter_scale(surface.swept_curve, factor)
        return None if cu_scale is None else (cu_scale, factor)
    if isinstance(surface, su.SurfaceOfRevolution):
        # One parameter is the swept curve's, the other an angle; which is u differs
        # between conventions, so this is only unambiguous when both are unitless.
        return (1.0, 1.0) if curve_parameter_scale(surface.swept_curve, factor) == 1.0 else None
    if isinstance(surface, (su.OffsetSurface, su.RectangularTrimmedSurface)):
        return surface_parameter_scale(surface.basis_surface, factor)
    return None


def _scale_coords(value: Any, s: float) -> Any:
    if value is None or isinstance(value, Direction):
        return value
    if isinstance(value, Point):
        return Point(np.asarray(value, dtype=float) * s)
    if isinstance(value, np.ndarray):
        return value * s if np.issubdtype(value.dtype, np.number) else value
    if isinstance(value, bool):
        return value
    if isinstance(value, numbers.Number):
        return value * s
    if isinstance(value, (list, tuple)):
        return type(value)(_scale_coords(v, s) for v in value)
    return value


def _scale_param(value: Any, k: float | None, unknown: list[str], what: str) -> Any:
    if value is None or isinstance(value, bool) or not isinstance(value, numbers.Number):
        return value
    if k is None:
        unknown.append(what)
        return value
    return value * k


class _Scaler:
    def __init__(self, s: float):
        self.s = s
        self._memo: dict[tuple[int, Any], Any] = {}
        # Curve/surface kinds whose parametrisation under scaling isn't known: their
        # parameters are kept as they are and reported once per scaling.
        self.unknown: list[str] = []

    # --- entry points -----------------------------------------------------------------------

    def geometry(self, g: Geometry) -> Geometry:
        out = Geometry(
            id=g.id,
            geometry=self.item(g.geometry),
            color=g.color,
            bool_operations=[self.item(op) for op in g.bool_operations],
            transforms=self._transforms(g.transforms),
            instance_paths=g.instance_paths,
        )
        return out

    def _transforms(self, mats):
        if not mats:
            return mats
        out = []
        for m in mats:
            m2 = np.array(m, dtype=float, copy=True)
            m2[:3, 3] *= self.s  # S @ M @ S^-1 for a similarity M
            out.append(m2)
        return out

    def item(self, obj: Any, uv: tuple[float, float] | None | str = "none") -> Any:
        if obj is None or isinstance(obj, (bool, str, bytes, Enum, numbers.Number)):
            return obj
        if isinstance(obj, Direction):
            return obj
        if isinstance(obj, Point):
            return Point(np.asarray(obj, dtype=float) * self.s)
        if isinstance(obj, np.ndarray):
            return obj  # an unnamed array carries no unit we know of
        if isinstance(obj, Geometry):
            key = (id(obj), None)
            if key not in self._memo:
                self._memo[key] = self.geometry(obj)
            return self._memo[key]
        if isinstance(obj, list):
            return [self.item(v, uv) for v in obj]
        if isinstance(obj, tuple):
            return tuple(self.item(v, uv) for v in obj)
        if not dataclasses.is_dataclass(obj) or isinstance(obj, type):
            return obj

        # Only an oriented edge reads the face context (its p-curve); everything else
        # is context-free and can be shared.
        ctx = uv if isinstance(obj, cu.OrientedEdge) else None
        key = (id(obj), ctx)
        hit = self._memo.get(key)
        if hit is not None:
            return hit
        new = self._dataclass(obj, uv)
        self._memo[key] = new
        return new

    # --- dataclasses ------------------------------------------------------------------------

    def _dataclass(self, obj: Any, uv) -> Any:
        s = self.s
        new = _shallow_copy(obj)
        # Faces hand their surface's UV scale to the edges bounding them.
        child_uv = uv
        if isinstance(obj, (su.AdvancedFace, su.FaceSurface)):
            child_uv = surface_parameter_scale(obj.face_surface, s)

        for f in dataclasses.fields(obj):
            name = f.name
            val = getattr(obj, name)
            if name in LENGTH_FIELDS and isinstance(val, numbers.Number) and not isinstance(val, bool):
                newval = val * s
            elif name in COORD_FIELDS:
                newval = _scale_coords(val, s) if not dataclasses.is_dataclass(val) else self.item(val, child_uv)
            elif name == "pcurve" and isinstance(obj, cu.OrientedEdge):
                newval = self._pcurve(val, uv)
            elif name in UNSCALED_FIELDS:
                newval = self._parameter_field(obj, name, val, uv)
            else:
                newval = self.item(val, child_uv)
            object.__setattr__(new, name, newval)
        return new

    def _parameter_field(self, obj: Any, name: str, val: Any, uv) -> Any:
        s = self.s
        if isinstance(obj, cu.TrimmedCurve) and name in ("trim1", "trim2"):
            if isinstance(val, Point):
                return Point(np.asarray(val, dtype=float) * s)
            if isinstance(val, (list, tuple, np.ndarray)) and not isinstance(val, Direction):
                return _scale_coords(val, s)
            return _scale_param(
                val, curve_parameter_scale(obj.basis_curve, s), self.unknown, type(obj.basis_curve).__name__
            )
        if isinstance(obj, cu.PointOnCurve) and name == "parameter":
            return _scale_param(
                val, curve_parameter_scale(obj.basis_curve, s), self.unknown, type(obj.basis_curve).__name__
            )
        if isinstance(obj, so.SweptDiskSolid) and name in ("start_param", "end_param"):
            return _scale_param(
                val, curve_parameter_scale(obj.directrix, s), self.unknown, type(obj.directrix).__name__
            )
        if isinstance(obj, su.PointOnSurface) and name in ("u", "v"):
            k = surface_parameter_scale(obj.basis_surface, s)
            return _scale_param(
                val, None if k is None else k[0 if name == "u" else 1], self.unknown, type(obj.basis_surface).__name__
            )
        if isinstance(obj, su.RectangularTrimmedSurface) and name in ("u1", "u2", "v1", "v2"):
            k = surface_parameter_scale(obj.basis_surface, s)
            return _scale_param(
                val,
                None if k is None else k[0 if name[0] == "u" else 1],
                self.unknown,
                type(obj.basis_surface).__name__,
            )
        if isinstance(obj, cu.OrientedEdge) and name in ("t_start", "t_end"):
            return _scale_param(
                val, curve_parameter_scale(obj.edge_element, s), self.unknown, type(obj.edge_element).__name__
            )
        if isinstance(obj, so.FixedReferenceSweptAreaSolid) and name == "precomputed_frames":
            if val is None:
                return None
            origins, *dirs = val
            return (np.asarray(origins, dtype=float) * s, *dirs)
        # knots / weights / angles / slopes / 2D control points of a free-standing p-curve
        return list(val) if isinstance(val, list) else val

    def _pcurve(self, pc: cu.Pcurve2dBSpline | None, uv) -> cu.Pcurve2dBSpline | None:
        if pc is None:
            return None
        if not isinstance(uv, tuple):
            return None  # unknown surface parametrisation: drop the hint rather than guess
        new = _shallow_copy(pc)
        ku, kv = uv
        if (ku, kv) != (1.0, 1.0):
            new.control_points_2d = [_scale_uv(p, ku, kv) for p in pc.control_points_2d]
        new.fit_tolerance = pc.fit_tolerance * self.s
        return new


def _scale_uv(p, ku: float, kv: float):
    u, v = float(p[0]) * ku, float(p[1]) * kv
    if isinstance(p, tuple):
        return (u, v)
    if isinstance(p, np.ndarray):
        return np.array((u, v), dtype=float)
    return [u, v]


def _shallow_copy(obj):
    return copy.copy(obj)


def unclassified_float_fields() -> list[str]:
    """``Class.field`` names of float-annotated geometry fields this module does not
    classify (neither length, coordinate nor unscaled). Kept empty by a test so a new
    geometry field gets an explicit scaling decision."""
    out = []
    for mod in (cu, su, so):
        for cls in vars(mod).values():
            if not (isinstance(cls, type) and dataclasses.is_dataclass(cls) and cls.__module__ == mod.__name__):
                continue
            for f in dataclasses.fields(cls):
                ann = str(f.type)
                if "float" not in ann:
                    continue
                if f.name in LENGTH_FIELDS or f.name in COORD_FIELDS or f.name in UNSCALED_FIELDS:
                    continue
                out.append(f"{cls.__name__}.{f.name}")
    return out
