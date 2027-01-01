"""The mirror image of an ``ada.geom`` tree in its local xz-plane, exact and of the same kind.

A placement (``Axis2Placement3D``, a STEP or IFC placement) is always right-handed, so an object whose placement in the
world is left-handed cannot be written as its own geometry and a placement. With ``F`` the reflection
``(x, y, z) -> (x, -y, z)`` its world matrix ``W`` is ``(W F) F``: ``W F`` is right-handed, and what it places is the
mirror image ``F g`` of the geometry, made here.

An extrusion stays an extrusion, a revolution a revolution, a sweep a sweep and a B-spline a B-spline: a frame that the
mirror makes left-handed is stated as the right-handed one of the same solid. A curve keeps its parameters, so its trims
and the sense of its edges stay as they are; the loops of a face are turned round, as its normal is mirrored with its
surface. Without a CAD kernel.
"""

from __future__ import annotations

import dataclasses
from typing import Any

import numpy as np

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.geom.booleans import BooleanOperation, BooleanResult
from ada.geom.core import Geometry
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point

__all__ = [
    "MIRROR",
    "MirrorNotSupported",
    "mirror_geometry",
    "mirror_item",
    "mirror_placed_sweep",
    "mirror_point",
    "right_handed",
]

#: The reflection, as a 4x4 matrix. It is its own inverse.
MIRROR = np.diag([1.0, -1.0, 1.0, 1.0])


class MirrorNotSupported(ValueError):
    """A kind of geometry whose exact mirror image is not known here."""


def right_handed(matrix: np.ndarray) -> np.ndarray:
    """``matrix`` (4x4) when it is right-handed, else the right-handed one that places the mirror image."""
    matrix = np.asarray(matrix, dtype=float)
    return matrix @ MIRROR if np.linalg.det(matrix[:3, :3]) < 0.0 else matrix


def mirror_point(p) -> Point:
    if len(p) != 3:
        raise MirrorNotSupported("a point in the plane of a curve or a surface")
    return Point(float(p[0]), 0.0 - float(p[1]), float(p[2]))


def mirror_geometry(geometry: Geometry, keep_profile: bool = False) -> Geometry:
    """The mirror image of ``geometry`` with its boolean operands and instances.

    ``keep_profile``: a swept solid keeps its profile as it is, for a profile that is shared or stated by dimensions.
    One that is not its own mirror image is then swept from the other end."""
    return _Mirror(keep_profile).geometry(geometry)


def mirror_item(item: Any, keep_profile: bool = False) -> Any:
    """The mirror image of a bare solid, surface or curve (see :func:`mirror_geometry`)."""
    return _Mirror(keep_profile).item(item)


def mirror_placed_sweep(sweep: so.FixedReferenceSweptAreaSolid) -> so.FixedReferenceSweptAreaSolid:
    """The mirror image of a sweep stated as IFC states one: its directrix in the frame of its ``position``, its
    profile's x the fixed reference and its y at right angles to that and to the path. A mirrored path turns that y
    round, so the profile is written with its own y turned round. The path keeps its direction."""
    area = _mapped_area(sweep.swept_area, 1.0, -1.0)
    if area is None:
        raise MirrorNotSupported("a sweep of this profile")
    return dataclasses.replace(
        sweep, swept_area=area, position=_frame(sweep.position), directrix=mirror_item(sweep.directrix)
    )


def _dir(d) -> Direction:
    return Direction(float(d[0]), 0.0 - float(d[1]), float(d[2]))


def _minus(d) -> Direction:
    return Direction(*(0.0 - float(c) for c in d))


def _frame(pos: Axis2Placement3D) -> Axis2Placement3D:
    """``pos`` with its x and z mirrored; its y, which follows from them, is the opposite of the mirrored one."""
    return Axis2Placement3D(mirror_point(pos.location), _dir(pos.axis), _dir(pos.ref_direction))


def _frame_y_kept(pos: Axis2Placement3D) -> Axis2Placement3D:
    """``pos`` with its x and y mirrored; its z is the opposite of the mirrored one."""
    return Axis2Placement3D(mirror_point(pos.location), _minus(_dir(pos.axis)), _dir(pos.ref_direction))


def _unit(v) -> np.ndarray:
    v = np.asarray(v, dtype=float)
    return v / np.linalg.norm(v)


def _axes(pos: Axis2Placement3D) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    z = _unit(pos.axis)
    x = np.asarray(pos.ref_direction, dtype=float)
    x = _unit(x - z * float(x @ z))
    return x, np.cross(z, x), z


# -- profiles --------------------------------------------------------------------------------------------------------- #
def _outline_keys(curve, size: float) -> set | None:
    """The pieces of a closed outline of lines and arcs or a circle, each as a set of its points, rounded to a small
    part of ``size``. None for another curve."""

    def key(*points):
        return frozenset(tuple(round(float(c) / size, 7) + 0.0 for c in list(p)[:2]) for p in points)

    if isinstance(curve, cu.Circle):
        return {(key(curve.position.location), round(float(curve.radius) / size, 7))}
    if isinstance(curve, cu.PolyLine):
        points = list(curve.points)
        return {key(a, b) for a, b in zip(points, points[1:] + points[:1]) if len(key(a, b)) == 2}
    if isinstance(curve, cu.IndexedPolyCurve):
        out = set()
        for s in curve.segments:
            if isinstance(s, cu.ArcLine):
                # The middle of the arc is told from its ends
                out.add((key(s.start, s.end), key(s.midpoint)))
            elif type(s) is cu.Edge:
                out.add(key(s.start, s.end))
            else:
                return None
        return out
    return None


def _outline_size(curve) -> float:
    points = [(curve.radius, 0.0)] if isinstance(curve, cu.Circle) else []
    if isinstance(curve, cu.PolyLine):
        points = curve.points
    elif isinstance(curve, cu.IndexedPolyCurve):
        points = [s.start for s in curve.segments if isinstance(s, (cu.Edge, cu.ArcLine))]
    return max((abs(float(c)) for p in points for c in list(p)[:2]), default=0.0) or 1.0


def _is_own_mirror(area, sx: float, sy: float) -> bool:
    """Whether a profile is the same with its coordinates multiplied by ``sx`` and ``sy``, one of them -1."""
    if isinstance(area, (su.CircleProfileDef, su.RectangleProfileDef)):
        return True
    if isinstance(area, su.IShapeProfileDef):
        return True
    if isinstance(area, su.TShapeProfileDef):
        return sx < 0
    if not isinstance(area, su.ArbitraryProfileDef):
        return False
    size = _outline_size(area.outer_curve)
    for curve in [area.outer_curve, *(area.inner_curves or [])]:
        mapped = _mapped_outline(curve, sx, sy)
        here = _outline_keys(curve, size)
        if here is None or mapped is None or here != _outline_keys(mapped, size):
            return False  # a hole that is the mirror image of another counts as none: the profile is mapped then
    return True


def _mapped_outline(curve, sx: float, sy: float):
    """A closed outline with its coordinates multiplied by ``sx`` and ``sy``, one of them -1, and walked the other way
    round, so that it stays counter-clockwise. None for a curve this does not map."""

    def pt(p):
        return Point(sx * float(p[0]) + 0.0, sy * float(p[1]) + 0.0, *(float(c) for c in list(p)[2:]))

    if isinstance(curve, cu.PolyLine):
        return cu.PolyLine([pt(p) for p in reversed(curve.points)])
    if isinstance(curve, cu.Circle):
        pos = curve.position
        # A circle bounds the same disk either way round: only its centre moves
        return cu.Circle(Axis2Placement3D(pt(pos.location), pos.axis, pos.ref_direction), curve.radius)
    if isinstance(curve, cu.IndexedPolyCurve):
        segments = []
        for s in reversed(curve.segments):
            if isinstance(s, cu.ArcLine):
                segments.append(cu.ArcLine(pt(s.end), pt(s.midpoint), pt(s.start)))
            elif type(s) is cu.Edge:
                segments.append(cu.Edge(pt(s.end), pt(s.start)))
            elif isinstance(s, cu.BSplineCurveWithKnots):
                from ada.geom.primitive_brep import _reversed_bspline

                mapped = dataclasses.replace(s, control_points_list=[pt(p) for p in s.control_points_list])
                segments.append(_reversed_bspline(mapped))
            else:
                return None
        return cu.IndexedPolyCurve(segments, curve.self_intersect)
    return None


def _mapped_area(area, sx: float, sy: float):
    if not isinstance(area, su.ArbitraryProfileDef):
        return None
    outlines = [_mapped_outline(c, sx, sy) for c in [area.outer_curve, *(area.inner_curves or [])]]
    if any(c is None for c in outlines):
        return None
    return dataclasses.replace(area, outer_curve=outlines[0], inner_curves=outlines[1:])


def _mirrored_areas(areas: list, keep: bool) -> tuple[list, float, float] | None:
    """``areas``, the profiles of one solid, as they are in a frame whose x or y (sign -1) is the opposite of the
    mirrored one, with the two signs. None when they are only right in the mirrored, left-handed frame."""
    for sx, sy in ((-1.0, 1.0), (1.0, -1.0)):
        if all(_is_own_mirror(a, sx, sy) for a in areas):
            return areas, sx, sy
    if keep:
        return None
    mapped = [_mapped_area(a, -1.0, 1.0) for a in areas]
    return None if any(a is None for a in mapped) else (mapped, -1.0, 1.0)


def _reversed_path(curve):
    """``curve``, an open path, from its end to its start."""
    if isinstance(curve, cu.PolyLine):
        return cu.PolyLine(list(reversed(curve.points)))
    if isinstance(curve, cu.IndexedPolyCurve):
        return cu.IndexedPolyCurve([_reversed_path(s) for s in reversed(curve.segments)], curve.self_intersect)
    if isinstance(curve, cu.ArcLine):
        return cu.ArcLine(curve.end, curve.midpoint, curve.start)
    if type(curve) is cu.Edge:
        return curve.reversed()
    if isinstance(curve, cu.BSplineCurveWithKnots):
        from ada.geom.primitive_brep import _reversed_bspline

        return _reversed_bspline(curve)
    raise MirrorNotSupported(f"a sweep along a {type(curve).__name__}")


def _turned(e):
    """An edge of a loop, run the other way. Its edge element, which other faces share, is the same one."""
    if isinstance(e, cu.EdgeCurve):
        return cu.EdgeCurve(e.end, e.start, e.edge_geometry, not e.same_sense)
    if not isinstance(e, cu.OrientedEdge):
        return e.reversed()
    return dataclasses.replace(
        e, start=e.end, end=e.start, orientation=not e.orientation, t_start=e.t_end, t_end=e.t_start
    )


# -- the walk --------------------------------------------------------------------------------------------------------- #
class _Mirror:
    def __init__(self, keep_profile: bool):
        self.keep = keep_profile
        self._memo: dict[int, tuple[Any, Any]] = {}  # what two faces share stays shared

    def geometry(self, g: Geometry) -> Geometry:
        operations = [
            BooleanOperation(_Mirror(False).geometry(op.second_operand), op.operator) for op in g.bool_operations
        ]
        transforms = g.transforms
        if transforms:  # F M g = (F M F) F g
            transforms = [MIRROR @ np.asarray(m, dtype=float) @ MIRROR for m in transforms]
        return dataclasses.replace(g, geometry=self.item(g.geometry), bool_operations=operations, transforms=transforms)

    def item(self, obj: Any) -> Any:
        _, new = self._memo.get(id(obj), (None, None))
        if new is None:
            make = next((m for m in (self._solid, self._surface, self._curve) if type(obj) in _KINDS[m.__name__]), None)
            if make is None:
                raise MirrorNotSupported(f"a {type(obj).__name__}")
            new = make(obj)
            self._memo[id(obj)] = (obj, new)
        return new

    def items(self, objs) -> list:
        return [self.item(o) for o in objs]

    def _curve(self, c):
        replace = dataclasses.replace
        if isinstance(c, cu.Line):
            return cu.Line(mirror_point(c.pnt), _dir(c.dir))
        if isinstance(c, cu.ArcLine):
            return cu.ArcLine(*(mirror_point(p) for p in c))
        if isinstance(c, cu.EdgeCurve):
            geometry = None if c.edge_geometry is None else self.item(c.edge_geometry)
            return cu.EdgeCurve(mirror_point(c.start), mirror_point(c.end), geometry, c.same_sense)
        if isinstance(c, cu.OrientedEdge):
            # The curve in the parameters of the surface is only a hint: a writer works it out again
            return replace(
                c,
                start=mirror_point(c.start),
                end=mirror_point(c.end),
                edge_element=self.item(c.edge_element),
                pcurve=None,
            )
        if isinstance(c, cu.Edge):
            return cu.Edge(mirror_point(c.start), mirror_point(c.end))
        if isinstance(c, cu.PolyLine):
            return cu.PolyLine([mirror_point(p) for p in c.points])
        if isinstance(c, (cu.IndexedPolyCurve, cu.CompositeCurve)):
            return replace(c, segments=self.items(c.segments))
        if isinstance(c, cu.CompositeCurveSegment):
            return replace(c, parent_curve=self.item(c.parent_curve))
        if isinstance(c, (cu.Circle, cu.Ellipse, cu.Parabola, cu.Hyperbola)):
            return replace(c, position=_frame_y_kept(c.position))  # its parameter runs from x to y
        if isinstance(c, cu.BSplineCurveWithKnots):
            return replace(c, control_points_list=[mirror_point(p) for p in c.control_points_list])
        if isinstance(c, cu.TrimmedCurve):
            trims = [t if t is None or np.isscalar(t) else mirror_point(t) for t in (c.trim1, c.trim2)]
            return replace(c, basis_curve=self.item(c.basis_curve), trim1=trims[0], trim2=trims[1])
        if isinstance(c, cu.SurfaceCurve):
            return replace(c, curve_3d=self.item(c.curve_3d), associated_pcurves=[None] * len(c.associated_pcurves))
        if isinstance(c, cu.GeometricCurveSet):
            return cu.GeometricCurveSet(self.items(c.elements))
        if isinstance(c, cu.PolyLoop):
            return cu.PolyLoop([mirror_point(p) for p in c.polygon])
        if isinstance(c, cu.EdgeLoop):
            return cu.EdgeLoop(self.items(c.edge_list))
        return cu.VertexLoop(mirror_point(c.loop_vertex))

    def _surface(self, s):
        replace = dataclasses.replace
        if isinstance(s, (su.Plane, su.CylindricalSurface, su.ConicalSurface, su.SphericalSurface, su.ToroidalSurface)):
            return replace(s, position=_frame(s.position))
        if isinstance(s, su.BSplineSurface):
            rows = [[mirror_point(p) for p in row] for row in s.control_points_list]
            return replace(s, control_points_list=rows)
        if isinstance(s, su.SurfaceOfLinearExtrusion):
            position = None if s.position is None else _frame(s.position)
            return replace(
                s,
                swept_curve=self.item(s.swept_curve),
                position=position,
                extrusion_direction=_dir(s.extrusion_direction),
            )
        if isinstance(s, su.SurfaceOfRevolution):
            if s.position is not None and not np.allclose(_axes(s.position), np.eye(3)):
                raise MirrorNotSupported("a surface of revolution with a frame of its own")
            position = None if s.position is None else Axis2Placement3D(mirror_point(s.position.location))
            return su.SurfaceOfRevolution(self.item(s.swept_curve), self._axis1(s.axis_position), position)
        if isinstance(s, (su.Face, su.AdvancedFace, su.WireFilledFace)):
            return self._face(s)
        if isinstance(s, su.CurveBoundedPlane):
            return self._curve_bounded_plane(s)
        if isinstance(s, (su.ConnectedFaceSet, su.ClosedShell, su.OpenShell)):
            return replace(s, cfs_faces=self.items(s.cfs_faces))
        if isinstance(s, su.FaceBasedSurfaceModel):
            return replace(s, fbsm_faces=self.items(s.fbsm_faces))
        if isinstance(s, su.ShellBasedSurfaceModel):
            return replace(s, sbsm_boundary=self.items(s.sbsm_boundary))
        if isinstance(s, su.HalfSpaceSolid):
            return replace(s, base_surface=self.item(s.base_surface))
        if isinstance(s, su.TriangulatedFaceSet):
            idx = np.asarray(s.indices, dtype=int).reshape(-1, 3)[:, [0, 2, 1]]
            points, normals = [mirror_point(p) for p in s.coordinates], [_dir(n) for n in s.normals]
            return replace(s, coordinates=points, normals=normals, indices=[int(i) for i in idx.ravel()])
        # a PolygonalFaceSet
        holes = s.holes and {i: [list(reversed(loop)) for loop in loops] for i, loops in s.holes.items()}
        return replace(
            s,
            coordinates=[mirror_point(p) for p in s.coordinates],
            faces=[list(reversed(f)) for f in s.faces],
            holes=holes,
        )

    def _face(self, face):
        bounds = []
        for b in face.bounds:
            # Walked the other way rather than marked as turned: not every reader heeds the mark
            loop = self.item(b.bound)
            if isinstance(loop, cu.PolyLoop):
                loop = cu.PolyLoop(list(reversed(loop.polygon)))
            elif isinstance(loop, cu.EdgeLoop):
                loop = cu.EdgeLoop([_turned(e) for e in reversed(loop.edge_list)])
            bounds.append(su.FaceBound(loop, b.orientation))
        surface = getattr(face, "face_surface", None)
        if surface is None:
            return dataclasses.replace(face, bounds=bounds)
        # The normal comes with the surface, but for the kinds that have it from the directions of their parameters
        by_parameters = isinstance(surface, (su.BSplineSurface, su.SurfaceOfLinearExtrusion))
        same_sense = (not face.same_sense) if by_parameters else face.same_sense
        return dataclasses.replace(face, bounds=bounds, face_surface=self.item(surface), same_sense=same_sense)

    def _curve_bounded_plane(self, s):
        boundaries = [s.outer_boundary, *(s.inner_boundaries or [])]
        try:
            plane, curves = self.item(s.basis_surface), self.items(boundaries)
        except MirrorNotSupported:
            # Stated in the coordinates of the plane: they hold in a frame that keeps x and y
            plane, curves = su.Plane(_frame_y_kept(s.basis_surface.position)), boundaries
        return su.CurveBoundedPlane(plane, curves[0], curves[1:])

    @staticmethod
    def _axis1(a: Axis1Placement) -> Axis1Placement:
        return Axis1Placement(mirror_point(a.location), _dir(a.axis))

    def _solid(self, s):
        replace = dataclasses.replace
        if isinstance(s, so.ExtrudedAreaSolid):
            return self._extrusion(s)
        if isinstance(s, so.RevolvedAreaSolid):
            return self._revolution(s)
        if isinstance(s, so.FixedReferenceSweptAreaSolid):
            return self._sweep(s)
        if isinstance(s, so.SweptDiskSolid):
            return replace(s, directrix=self.item(s.directrix))
        if isinstance(s, (so.Box, so.RectangularPyramid)):
            # Its corner is the one that is lowest in the new y
            corner = np.asarray(s.position.location, dtype=float) + s.y_length * _axes(s.position)[1]
            return replace(s, position=_frame(replace(s.position, location=Point(*corner))))
        if isinstance(s, (so.Cone, so.Cylinder)):
            return replace(s, position=_frame(s.position))
        if isinstance(s, so.Sphere):
            return replace(s, center=mirror_point(s.center))
        if isinstance(s, so.Torus):
            return replace(s, position=self._axis1(s.position))
        if isinstance(s, so.AdvancedBrep):
            return so.AdvancedBrep(self.item(s.outer))
        if isinstance(s, so.FacetedBrep):
            return so.FacetedBrep(self.item(s.outer), self.items(s.voids))
        operands = (
            self.geometry(o) if isinstance(o, Geometry) else self.item(o) for o in (s.first_operand, s.second_operand)
        )
        return BooleanResult(*operands, s.operator)

    @staticmethod
    def _profile_frame(pos: Axis2Placement3D, sx: float) -> Axis2Placement3D:
        frame = _frame(pos)
        return frame if sx > 0 else replace_ref(frame, _minus(frame.ref_direction))

    def _extrusion(self, s):
        tapered = isinstance(s, so.ExtrudedAreaSolidTapered)
        areas = [s.swept_area, s.end_swept_area] if tapered else [s.swept_area]
        direction = np.asarray(s.extruded_direction, dtype=float)
        found = _mirrored_areas(areas, self.keep)
        if found is None:
            # From the other end: with the z reversed as well, the mirrored x and y make a right-handed frame
            x, y, z = _axes(s.position)
            along = _unit(direction) * s.depth
            end = np.asarray(s.position.location, dtype=float) + along[0] * x + along[1] * y + along[2] * z
            position = _frame_y_kept(replace_location(s.position, end))
            areas, direction = areas[::-1], direction * (-1.0, -1.0, 1.0)
        else:
            areas, sx, sy = found
            position, direction = self._profile_frame(s.position, sx), direction * (sx, sy, 1.0)
        new = dict(swept_area=areas[0], position=position, extruded_direction=Direction(*(direction + 0.0)))
        if tapered:
            new["end_swept_area"] = areas[1]
        return dataclasses.replace(s, **new)

    def _revolution(self, s):
        found = _mirrored_areas([s.swept_area], self.keep)
        # The mirror image turns the other way: as far about the opposite axis
        axis = Axis1Placement(mirror_point(s.axis.location), _minus(_dir(s.axis.axis)))
        if found is None:  # the side the plane of the profile is seen from does not matter
            return dataclasses.replace(s, position=_frame_y_kept(s.position), axis=axis)
        (area,), sx, _ = found
        return dataclasses.replace(s, swept_area=area, position=self._profile_frame(s.position, sx), axis=axis)

    def _sweep(self, s):
        from ada.geom.sweep_frames import swept_area_is_planar_2d

        if isinstance(s.directrix, (cu.GradientCurve, cu.SegmentedReferenceCurve)):
            raise MirrorNotSupported("a sweep along an alignment")
        directrix = self.item(s.directrix)
        reference = _dir(s.fixed_reference if s.fixed_reference is not None else (0.0, 0.0, 1.0))
        frames = s.precomputed_frames
        area = s.swept_area
        if getattr(area, "outer_curve", None) is not None and not swept_area_is_planar_2d(area):
            # Stated in space, where the sweep starts
            area = dataclasses.replace(
                area, outer_curve=self.item(area.outer_curve), inner_curves=self.items(area.inner_curves or [])
            )
            return dataclasses.replace(
                s, swept_area=area, position=_frame(s.position), directrix=directrix, fixed_reference=reference
            )
        found = _mirrored_areas([area], self.keep)
        flip = np.array([1.0, -1.0, 1.0])
        if found is None:
            # From the other end, where the mirrored axes of the profile are right-handed about the path
            directrix = _reversed_path(directrix)
            position = _frame_y_kept(s.position)
            if frames is not None:
                frames = tuple((np.asarray(a, dtype=float) * flip)[::-1] for a in frames)
                position = Axis2Placement3D(
                    Point(*frames[0][0]), Direction(*np.cross(frames[1][0], frames[2][0])), Direction(*frames[1][0])
                )
        else:
            (area,), sx, sy = found
            position = self._profile_frame(s.position, sx)
            if sy < 0:
                reference = _minus(reference)
            if frames is not None:
                frames = tuple(np.asarray(a, dtype=float) * flip * k for a, k in zip(frames, (1.0, sx, sy)))
        return dataclasses.replace(
            s,
            swept_area=area,
            position=position,
            directrix=directrix,
            fixed_reference=reference,
            precomputed_frames=frames,
        )


def replace_ref(pos: Axis2Placement3D, ref: Direction) -> Axis2Placement3D:
    return Axis2Placement3D(pos.location, pos.axis, ref)


def replace_location(pos: Axis2Placement3D, location) -> Axis2Placement3D:
    return Axis2Placement3D(Point(*location), pos.axis, pos.ref_direction)


_KINDS = {
    "_solid": {
        so.ExtrudedAreaSolid,
        so.ExtrudedAreaSolidTapered,
        so.RevolvedAreaSolid,
        so.FixedReferenceSweptAreaSolid,
        so.SweptDiskSolid,
        so.Box,
        so.RectangularPyramid,
        so.Cone,
        so.Cylinder,
        so.Sphere,
        so.Torus,
        so.AdvancedBrep,
        so.FacetedBrep,
        BooleanResult,
    },
    "_surface": {
        su.Plane,
        su.CylindricalSurface,
        su.ConicalSurface,
        su.SphericalSurface,
        su.ToroidalSurface,
        su.BSplineSurface,
        su.BSplineSurfaceWithKnots,
        su.RationalBSplineSurfaceWithKnots,
        su.SurfaceOfLinearExtrusion,
        su.SurfaceOfRevolution,
        su.Face,
        su.FaceSurface,
        su.AdvancedFace,
        su.WireFilledFace,
        su.CurveBoundedPlane,
        su.ConnectedFaceSet,
        su.ClosedShell,
        su.OpenShell,
        su.FaceBasedSurfaceModel,
        su.ShellBasedSurfaceModel,
        su.HalfSpaceSolid,
        su.TriangulatedFaceSet,
        su.PolygonalFaceSet,
    },
    "_curve": {
        cu.Line,
        cu.ArcLine,
        cu.Edge,
        cu.EdgeCurve,
        cu.OrientedEdge,
        cu.PolyLine,
        cu.IndexedPolyCurve,
        cu.CompositeCurve,
        cu.CompositeCurveSegment,
        cu.Circle,
        cu.Ellipse,
        cu.Parabola,
        cu.Hyperbola,
        cu.BSplineCurveWithKnots,
        cu.RationalBSplineCurveWithKnots,
        cu.TrimmedCurve,
        cu.SurfaceCurve,
        cu.GeometricCurveSet,
        cu.PolyLoop,
        cu.EdgeLoop,
        cu.VertexLoop,
    },
}
