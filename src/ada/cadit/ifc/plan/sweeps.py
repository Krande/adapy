"""adapy's fixed-reference sweep as the IFC entity states it, for every IFC writer.

adapy and IFC frame a fixed-reference sweep differently:

- adapy (``ada.geom.solids.FixedReferenceSweptAreaSolid``, as the NGEOM encoder and the OCC
  builder sweep it): the directrix of a plain (non-alignment) sweep is in the object's own
  coordinates and ``position`` only records where the profile starts; it is not applied again. The
  profile's x axis is the horizontal lateral ``tangent x fixed_reference`` and its y axis the
  in-plane ``fixed_reference`` (``ngeom.serialize.general_directrix_frames``), or the axes of the
  precomputed frames a segmented run carries.
- IFC (``IfcFixedReferenceSweptAreaSolid``): the directrix is in the coordinate system ``Position``
  defines, and the profile's x axis is the projection of ``FixedReference`` onto the plane normal
  to the directrix, its y axis ``tangent x x``.

Writing adapy's values straight into the IFC attributes applied the profile's start placement to
the directrix a second time: every routed duct and cable-tray run landed metres off in any IFC
reader. :func:`ifc_fixed_reference_sweep` restates the sweep the IFC way -- no extra placement, the
profile's in-plane "up" as the fixed reference, the profile's axes mapped onto IFC's -- and
:func:`adapy_fixed_reference_sweep` reads an IFC-stated sweep back into adapy's convention.

Free of ifcopenshell: the native writer uses it as well.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ada.geom import curves as geo_cu
from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su

__all__ = ["IfcFixedReferenceSweep", "ifc_fixed_reference_sweep", "adapy_fixed_reference_sweep"]


@dataclass(frozen=True)
class IfcFixedReferenceSweep:
    """The attributes of an ``IfcFixedReferenceSweptAreaSolid``: ``position`` None is the identity."""

    swept_area: object
    position: object | None
    directrix: object
    fixed_reference: tuple[float, float, float]


def _is_alignment(directrix) -> bool:
    return isinstance(directrix, (geo_cu.GradientCurve, geo_cu.SegmentedReferenceCurve))


def _frames(frs) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    pre = getattr(frs, "precomputed_frames", None)
    if pre is not None:
        return tuple(np.asarray(a, dtype=float) for a in pre)
    from ada.cadit.ngeom.serialize import general_directrix_frames

    return general_directrix_frames(frs.directrix, frs.fixed_reference)


def _map_point(p, m: np.ndarray):
    from ada.geom.points import Point

    x, y = float(p[0]), float(p[1])
    rest = [float(c) for c in list(p)[2:]]
    return Point(m[0, 0] * x + m[0, 1] * y, m[1, 0] * x + m[1, 1] * y, *rest)


def _map_curve(curve, m: np.ndarray, flip: bool):
    """``curve`` with its 2D points mapped by ``m``; ``flip`` reverses its direction (a mirror turns
    a counter-clockwise loop clockwise, and IFC profiles are counter-clockwise). None for a curve
    kind this does not map."""
    if isinstance(curve, geo_cu.PolyLine):
        pts = [_map_point(p, m) for p in curve.points]
        return geo_cu.PolyLine(list(reversed(pts)) if flip else pts)
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        segs = []
        for s in curve.segments:
            if isinstance(s, geo_cu.ArcLine):
                a, b, c = (_map_point(q, m) for q in (s.start, s.midpoint, s.end))
                segs.append(geo_cu.ArcLine(c, b, a) if flip else geo_cu.ArcLine(a, b, c))
            elif isinstance(s, geo_cu.Edge):
                a, b = _map_point(s.start, m), _map_point(s.end, m)
                segs.append(geo_cu.Edge(b, a) if flip else geo_cu.Edge(a, b))
            else:
                return None
        return geo_cu.IndexedPolyCurve(list(reversed(segs)) if flip else segs)
    if isinstance(curve, geo_cu.Circle):
        from ada.geom.placement import Axis2Placement3D

        pos = curve.position
        loc = _map_point(pos.location, m) if pos is not None else None
        ref = pos.ref_direction if pos is not None else (1.0, 0.0, 0.0)
        ref2 = m @ np.asarray([float(ref[0]), float(ref[1])])
        # A circle bounds the same disk either way round: only its centre and start move.
        new_pos = Axis2Placement3D(
            location=loc if loc is not None else (0.0, 0.0, 0.0),
            axis=pos.axis if pos is not None else (0.0, 0.0, 1.0),
            ref_direction=(float(ref2[0]), float(ref2[1]), 0.0),
        )
        return geo_cu.Circle(position=new_pos, radius=curve.radius)
    return None


def _map_profile(profile, m: np.ndarray):
    """The profile with every loop's points mapped by the 2x2 ``m``, or None when a loop is a kind
    this cannot map (the profile is then written unmapped)."""
    if not isinstance(profile, geo_su.ArbitraryProfileDef):
        return None
    flip = float(np.linalg.det(m)) < 0.0
    outer = _map_curve(profile.outer_curve, m, flip)
    inners = [_map_curve(c, m, flip) for c in (profile.inner_curves or [])]
    if outer is None or any(c is None for c in inners):
        return None
    return geo_su.ArbitraryProfileDef(
        profile_type=profile.profile_type,
        outer_curve=outer,
        inner_curves=inners,
        profile_name=getattr(profile, "profile_name", None),
    )


def _planar_profile(profile) -> bool:
    try:
        from ada.geom.sweep_frames import swept_area_is_planar_2d

        return getattr(profile, "outer_curve", None) is None or swept_area_is_planar_2d(profile)
    except Exception:  # noqa: BLE001 - unknown profile kind: treat it as planar
        return True


def ifc_fixed_reference_sweep(frs: geo_so.FixedReferenceSweptAreaSolid) -> IfcFixedReferenceSweep:
    """``frs`` restated with IFC's semantics (see the module docstring).

    An alignment sweep (gradient or segmented reference curve) is IFC-shaped already and passes
    through; so does a profile already placed in 3D (a ``PrimSweep``), which its own writer
    handles. Every other sweep is written with no placement (its directrix is in the object's own
    coordinates), the profile's in-plane "up" at the middle station as the fixed reference, and the
    profile mapped from adapy's axes onto IFC's."""
    ref = frs.fixed_reference if frs.fixed_reference is not None else (0.0, 0.0, 1.0)
    as_is = IfcFixedReferenceSweep(
        frs.swept_area, frs.position, frs.directrix, (float(ref[0]), float(ref[1]), float(ref[2]))
    )
    if _is_alignment(frs.directrix) or not _planar_profile(frs.swept_area):
        return as_is
    try:
        origins, dir_x, dir_y = _frames(frs)
    except Exception:  # noqa: BLE001 - a directrix the frame sampler cannot read: unchanged
        return as_is
    if len(origins) < 2:
        return as_is
    mid = len(origins) // 2
    lo, hi = max(mid - 1, 0), min(mid + 1, len(origins) - 1)
    tangent = origins[hi] - origins[lo]
    tangent = tangent / (np.linalg.norm(tangent) or 1.0)
    up = dir_y[mid] / (np.linalg.norm(dir_y[mid]) or 1.0)
    lateral = dir_x[mid] / (np.linalg.norm(dir_x[mid]) or 1.0)
    # IFC: profile x = up (the fixed reference), profile y = tangent x up. adapy's lateral is
    # +/-(tangent x up) depending on the frame's handedness; so (x_ifc, y_ifc) = (y, s * x).
    s = 1.0 if float(np.dot(np.cross(tangent, up), lateral)) >= 0.0 else -1.0
    mapped = _map_profile(frs.swept_area, np.array([[0.0, 1.0], [s, 0.0]]))
    return IfcFixedReferenceSweep(
        mapped if mapped is not None else frs.swept_area,
        None,
        frs.directrix,
        (float(up[0]), float(up[1]), float(up[2])),
    )


def adapy_fixed_reference_sweep(
    swept_area, position, directrix, fixed_reference
) -> geo_so.FixedReferenceSweptAreaSolid:
    """An ``IfcFixedReferenceSweptAreaSolid``'s attributes (``position`` an ``Axis2Placement3D``
    or None) as adapy's sweep: the inverse of :func:`ifc_fixed_reference_sweep` for a plain
    directrix -- the directrix brought into the object's coordinates and the profile mapped from
    IFC's axes onto adapy's. An alignment sweep keeps its placement."""
    from ada.geom.direction import Direction
    from ada.geom.placement import Axis2Placement3D

    ref = Direction(*fixed_reference) if fixed_reference is not None else Direction(0.0, 0.0, 1.0)
    pos = position if position is not None else Axis2Placement3D()
    if _is_alignment(directrix) or not _planar_profile(swept_area):
        return geo_so.FixedReferenceSweptAreaSolid(swept_area, pos, directrix, fixed_reference=ref)

    loc = np.asarray(pos.location, dtype=float)
    z = np.asarray(pos.axis if pos.axis is not None else (0.0, 0.0, 1.0), dtype=float)
    x = np.asarray(pos.ref_direction if pos.ref_direction is not None else (1.0, 0.0, 0.0), dtype=float)
    z = z / (np.linalg.norm(z) or 1.0)
    x = x - float(np.dot(x, z)) * z
    x = x / (np.linalg.norm(x) or 1.0)
    rot = np.column_stack([x, np.cross(z, x), z])
    identity = np.allclose(rot, np.eye(3)) and np.allclose(loc, 0.0)
    if not identity:
        directrix = placed_curve(directrix, rot, loc)
        ref = Direction(*(rot @ np.asarray(ref, dtype=float)))
    # adapy's general frames are (tangent x up, up): (x_ada, y_ada) = (y_ifc, x_ifc).
    return geo_so.FixedReferenceSweptAreaSolid(
        profile_with_swapped_axes(swept_area), Axis2Placement3D(), directrix, fixed_reference=ref
    )


def profile_with_swapped_axes(profile):
    """``profile`` with its x and y axes exchanged. A profile stated by its dimensions becomes the outline it
    stands for, and an outline that is neither a polygon, arcs nor a circle becomes its exact pieces. Raises
    NotImplementedError for one that is neither: left as it was it would be swept a quarter turn off."""
    from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

    swap = np.array([[0.0, 1.0], [1.0, 0.0]])
    if getattr(profile, "outer_curve", None) is None:
        profile = parametric_profile_to_arbitrary(profile)
    mapped = _map_profile(profile, swap)
    if mapped is not None:
        return mapped
    if not isinstance(profile, geo_su.ArbitraryProfileDef):
        raise NotImplementedError(f"swept profile {type(profile).__name__}")
    from ada.geom.sweep_brep import (
        curve_from_pieces,
        curve_pieces,
        placed_pieces,
        reversed_pieces,
    )

    # A half turn about the diagonal exchanges x and y and turns the plane over; walked the other way round the
    # outline is counter-clockwise again.
    turn = np.array([[0.0, 1.0, 0.0], [1.0, 0.0, 0.0], [0.0, 0.0, -1.0]])

    def swapped(curve):
        return curve_from_pieces(reversed_pieces(placed_pieces(curve_pieces(curve), turn, np.zeros(3))))

    return geo_su.ArbitraryProfileDef(
        profile_type=profile.profile_type,
        outer_curve=swapped(profile.outer_curve),
        inner_curves=[swapped(c) for c in (profile.inner_curves or [])],
        profile_name=getattr(profile, "profile_name", None),
    )


def placed_curve(curve, rot: np.ndarray, loc: np.ndarray):
    """``curve`` turned by ``rot`` and moved by ``loc``, the same kind of curve as before."""
    from dataclasses import replace

    from ada.geom.direction import Direction
    from ada.geom.placement import Axis2Placement3D
    from ada.geom.points import Point

    def tp(p):
        q = np.zeros(3)
        q[: len(p)] = [float(c) for c in p]
        return Point(*(rot @ q + loc))

    def turned(d, default):
        q = np.zeros(3)
        d = default if d is None else d
        q[: len(d)] = [float(c) for c in d]
        return Direction(*(rot @ q))

    def position(p):
        return Axis2Placement3D(tp(p.location), turned(p.axis, (0, 0, 1)), turned(p.ref_direction, (1, 0, 0)))

    if isinstance(curve, geo_cu.PolyLine):
        return geo_cu.PolyLine([tp(p) for p in curve.points])
    if isinstance(curve, geo_cu.ArcLine):
        return geo_cu.ArcLine(tp(curve.start), tp(curve.midpoint), tp(curve.end))
    if type(curve) is geo_cu.Edge:
        return geo_cu.Edge(tp(curve.start), tp(curve.end))
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        return geo_cu.IndexedPolyCurve([placed_curve(s, rot, loc) for s in curve.segments])
    if isinstance(curve, geo_cu.Line):
        return replace(curve, pnt=tp(curve.pnt), dir=turned(curve.dir, (1, 0, 0)))
    if isinstance(curve, (geo_cu.Circle, geo_cu.Ellipse)):
        return replace(curve, position=position(curve.position))
    if isinstance(curve, geo_cu.BSplineCurveWithKnots):
        return replace(curve, control_points_list=[tp(p) for p in curve.control_points_list])
    if isinstance(curve, geo_cu.TrimmedCurve):
        trims = [t if isinstance(t, (int, float)) else tp(t) for t in (curve.trim1, curve.trim2)]
        return replace(curve, basis_curve=placed_curve(curve.basis_curve, rot, loc), trim1=trims[0], trim2=trims[1])
    if isinstance(curve, geo_cu.CompositeCurve) and all(
        isinstance(s, geo_cu.CompositeCurveSegment) for s in curve.segments
    ):
        segs = [replace(s, parent_curve=placed_curve(s.parent_curve, rot, loc)) for s in curve.segments]
        return replace(curve, segments=segs)
    raise NotImplementedError(f"a sweep along a {type(curve).__name__} with a placement of its own")
