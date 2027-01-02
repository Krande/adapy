from __future__ import annotations

import copy
from dataclasses import dataclass
from typing import TYPE_CHECKING, Iterable, Optional

import numpy as np

from ada.api.nodes import Node
from ada.api.transforms import Placement
from ada.config import Config, logger
from ada.core.curve_utils import (
    POINT_TOLERANCE,
    area_and_centroid_of_segments,
    build_polycurve,
    calc_2darc_start_end_from_lines_radius,
    calc_center_from_start_end_radius,
    calc_center_from_three_points,
    calculate_angle,
    segments3d_from_points3d,
    segments_to_indexed_lists,
    transform_2d_arc_segment_to_3d,
)
from ada.core.utils import roundoff
from ada.core.vector_transforms import local_2_global_points
from ada.core.vector_utils import (
    is_clockwise,
    poly2d_center_of_gravity,
    poly_area_from_list,
)
from ada.geom.direction import Direction
from ada.geom.points import Point
from ada.geom.surfaces import ArbitraryProfileDef, ProfileType

if TYPE_CHECKING:
    from ada import Beam
    from ada.cad import ShapeHandle
    from ada.geom.curves import ArcLine, BSplineCurveWithKnots, Edge, IndexedPolyCurve


@dataclass
class PlateEdgeCurve:
    """Base: an analytic curve carried on ONE boundary edge of a ``CurvePoly2d``, between corners ``a``/``b``.

    A reader (e.g. the ACIS/SAT plate reader) emits these — as the concrete :class:`ArcEdge` /
    :class:`SplineEdge` — so a curved plate boundary stays analytic: :meth:`CurvePoly2d.build_edge_segments`
    turns ordered corners + these specs into the real segment list (arc/spline where a spec's ``a``/``b``
    match a corner pair, else a line), which ``Plate.from_segments`` carries verbatim — instead of the
    reader sampling the curve into extra outline points at read time (slow, and lower fidelity: it reaches
    IFC/STEP as a polyline).
    """

    a: tuple[float, float, float]
    b: tuple[float, float, float]


@dataclass
class ArcEdge(PlateEdgeCurve):
    """A circle/ellipse boundary edge. ``midpoint`` is the point on the arc halfway between ``a`` and
    ``b`` — the only datum OCC/NGEOM/IFC/STEP need to reconstruct the arc."""

    midpoint: tuple[float, float, float]


@dataclass
class SplineEdge(PlateEdgeCurve):
    """A B-spline boundary edge carrying the analytic ``ada.geom.curves.BSplineCurveWithKnots``."""

    curve: BSplineCurveWithKnots


def _is_plus_z(axis) -> bool:
    x, y, z = (float(c) for c in axis)
    return z > 0 and max(abs(x), abs(y)) <= 1e-9 * z


class CurveRevolve:
    """A circular arc from ``p1`` to ``p2``, turning right-handed about ``rot_axis`` by ``angle`` degrees.

    Give ``rot_origin`` and ``angle``, or leave the centre to be found:

    * from ``radius``: the arc of less than half a turn about ``rot_axis``. About +Z the centre is the one on the
      other side, for which the arc leads away from ``p2``; that is logged as a warning.
    * from ``point_on``: the arc through that point. ``rot_axis`` may then be left out.

    Raises ValueError when there is no such arc.
    """

    def __init__(
        self, p1, p2, radius=None, rot_axis=None, point_on=None, rot_origin=None, angle=None, parent=None, metadata=None
    ):
        if rot_axis is not None and not isinstance(rot_axis, Direction):
            rot_axis = Direction(rot_axis)

        self._p1 = p1
        self._p2 = p2
        self._angle = angle
        self._radius = radius
        self._rot_axis = rot_axis
        self._parent = parent
        self._point_on = point_on
        self._rot_origin = rot_origin
        self._ifc_elem = None
        self._profile_normal = None
        self._profile_perpendicular = None
        self.metadata = metadata if metadata is not None else dict()

        if self._point_on is not None:
            center, radius, arc_axis, angle = calc_center_from_three_points(p1, self._point_on, p2)
            if rot_axis is None:
                self._rot_axis = rot_axis = arc_axis
            else:
                cos_a = float(np.dot(rot_axis.get_normalized(), arc_axis))
                if abs(cos_a) < 1 - 1e-6:
                    raise ValueError(
                        f"The arc from {p1} through {self._point_on} to {p2} runs about "
                        f"{tuple(round(float(c), 6) for c in arc_axis)}, not about the given axis {tuple(rot_axis)}."
                    )
                # About the opposite axis the same arc has a negative angle
                angle = np.copysign(angle, cos_a)

            self._radius = roundoff(radius)
            self._rot_origin = center
            if self._angle is None:
                self._angle = float(np.rad2deg(angle))
            self._set_profile_frame(p1, center, rot_axis)
        elif self._radius is not None and self._rot_origin is None:
            right_handed, left_handed = calc_center_from_start_end_radius(p1, p2, self._radius, rot_axis)
            angle = float(np.rad2deg(calculate_angle(p1, p2, self._radius)))
            center = right_handed
            if rot_axis is None:
                center = left_handed
            elif _is_plus_z(rot_axis):
                # The centre of an arc about +Z has always been the left-handed one, and models are built on it
                center = left_handed
                if not np.allclose(left_handed, right_handed, atol=1e-9 * self._radius):
                    logger.warning(
                        f"CurveRevolve from {Point(p1).tolist()} to {Point(p2).tolist()}: turning from the first point about +Z around "
                        f"the centre {tuple(round(float(c), 6) for c in center)} leads away from the second point, so "
                        "the arc does not end there. For an arc that does, give the axis as (0, 0, -1), or give "
                        f"rot_origin={tuple(round(float(c), 6) for c in right_handed)} and the angle."
                    )

            self._angle = angle
            self._rot_origin = center
            self._set_profile_frame(p1, center, rot_axis)

    def _set_profile_frame(self, p1, center, rot_axis) -> None:
        """The direction of the section profile's normal and perpendicular at the start point"""
        place = Placement(p1, xdir=Direction(center - p1).get_normalized(), zdir=rot_axis)
        self._profile_normal = place.xdir
        self._profile_perpendicular = place.ydir

    def scale(self, factor: float) -> None:
        """Multiply every length of the curve by ``factor`` (a change of units)."""
        self._p1, self._p2, self._point_on, self._rot_origin = (
            None if p is None else Point(*(float(c) * factor for c in getattr(p, "p", p)))
            for p in (self._p1, self._p2, self._point_on, self._rot_origin)
        )
        if self._radius is not None:
            self._radius = float(self._radius) * factor

    def end_point(self) -> Point:
        """Where turning from ``p1`` about ``rot_axis`` by ``angle`` ends."""
        axis = np.asarray(self.rot_axis, dtype=float)
        axis = axis / np.linalg.norm(axis)
        origin = np.asarray(self.rot_origin, dtype=float)
        v = np.asarray(self.p1, dtype=float) - origin
        a = np.deg2rad(float(self.angle))
        return Point(*(origin + v * np.cos(a) + np.cross(axis, v) * np.sin(a) + axis * (axis @ v) * (1 - np.cos(a))))

    @property
    def p1(self):
        return self._p1

    @property
    def p2(self):
        return self._p2

    @property
    def profile_normal(self):
        return self._profile_normal

    @property
    def profile_perpendicular(self):
        return self._profile_perpendicular

    @property
    def angle(self):
        return self._angle

    @property
    def radius(self):
        return self._radius

    @property
    def point_on(self):
        return self._point_on

    @property
    def rot_axis(self) -> Direction:
        return self._rot_axis

    @property
    def rot_origin(self) -> Point:
        return self._rot_origin

    @property
    def parent(self) -> "Beam":
        return self._parent

    @parent.setter
    def parent(self, value):
        self._parent = value


class CurveOpen2d:
    """A open curve defined by a list of points."""

    def __init__(
        self,
        points: list[tuple[float, float, Optional[float]]],
        origin: Iterable | Point = None,
        normal: Iterable | Direction = None,
        xdir: Iterable | Direction = None,
        tol=POINT_TOLERANCE,
        parent=None,
        orientation: Placement = None,
    ):
        self._tol = tol
        self._parent = parent
        self._orientation = Placement(origin, xdir=xdir, zdir=normal) if orientation is None else orientation
        self._placement = Placement()
        # Derived structures (3D points, 2D/3D segments, indexed lists, nodes)
        # are the bulk of a curve's footprint + build time. Keep only the cheap
        # inputs (2D points + orientation) eager; build the rest lazily on first
        # access via ``_ensure_built`` so instantiating large numbers of plates
        # is cheap and resident memory stays small until geometry is read.
        self._segments = None
        self._segments3d = None
        self._seg_index = None
        self._seg_global_points = None
        self._nodes = None
        self._points3d = None

        points = self._points_fix(points)

        self._radiis = {i: x[-1] for i, x in enumerate(points) if len(x) == 3}
        self._points2d = [Point(p[:2]) for p in points]
        self._raw_points = points  # retained for the deferred segment build

    def _ensure_built(self):
        """Realise the deferred derived structures (idempotent). Called by the
        ``points3d`` / ``segments`` / ``nodes`` / ``seg_*`` getters on first
        access; the result is byte-identical to the historical eager build."""
        if self._segments is not None:
            return
        self._points3d = [Point(x) for x in self._orientation.transform_local_points_back_to_global(self._points2d)]
        self._points_to_segments(self._raw_points, self._tol)

    def _points_fix(self, points):
        # Check to see if the points are clockwise
        if is_clockwise(points) is False:
            points = [p for p in reversed(points)]
        return points

    @classmethod
    def from_3d_points(cls, points, tol=POINT_TOLERANCE, xdir=None, parent=None, flip_n=False):
        points3d = np.array([p[:3] for p in points])
        place = Placement.from_co_linear_points(points3d, xdir=xdir, flip_n=flip_n)
        points2d = place.transform_global_points_to_local(points3d)
        radiis = {i: x for i, x in enumerate(points) if len(x) > 3}
        input_points = []
        for i, p in enumerate(points2d):
            r = radiis.get(i, None)
            if r is not None:
                input_points.append((points2d[i][0], points2d[i][1], r))
            else:
                input_points.append((points2d[i][0], points2d[i][1]))

        return cls(points2d, origin=place.origin, xdir=place.xdir, normal=place.zdir, tol=tol, parent=parent)

    def _from_2d_points(self, points2d: list[np.ndarray[float, float]]) -> list[Point]:
        place = self.orientation
        return local_2_global_points(points2d, place.origin, place.xdir, place.zdir)

    def _points_to_segments(self, local_points2d, tol=POINT_TOLERANCE):
        debug_name = self._parent.name if self._parent is not None else "PolyCurveDebugging"

        seg_list2d = build_polycurve(local_points2d, tol, Config().general_debug, debug_name)
        seg_list3d = []
        abs_place = self.orientation
        # Convert from local to global coordinates
        for i, seg in enumerate(seg_list2d):
            if type(seg) is ArcSegment:
                seg3d = transform_2d_arc_segment_to_3d(seg, abs_place)
                seg_list3d.append(seg3d)
            else:
                lpoints = [seg.p1, seg.p2]
                gp = abs_place.transform_local_points_back_to_global(lpoints)
                seg_list3d.append(LineSegment(gp[0], gp[1]))

        self._segments = seg_list2d
        self._segments3d = seg_list3d
        self._seg_global_points, self._seg_index = segments_to_indexed_lists(self._segments3d)
        self._nodes = [
            Node(p, r=self.radiis[i]) if i in self.radiis.keys() else Node(p) for i, p in enumerate(self._points3d)
        ]

    def scale(self, scale_factor, tol):
        """Multiply every length of the curve by ``scale_factor`` (a change of units). ``tol`` is the point tolerance
        in the new unit."""
        given = self._segments_not_from_corners()
        self._orientation = self._orientation.with_scaled_origin(scale_factor)
        self._points2d = [Point(*[x * scale_factor for x in p]) for p in self._points2d]
        self._radiis = {i: r * scale_factor for i, r in self._radiis.items()}
        self._raw_points = self._corners_with_radii()
        self._tol = tol
        # Built again on first access
        self._segments = self._segments3d = self._seg_index = self._seg_global_points = None
        self._points3d = self._nodes = None
        if given is not None:
            self._segments, self._segments3d = ([s.scaled(scale_factor) for s in segments] for segments in given)
            self._points3d = [Point(*s.p1) for s in self._segments3d]
            self._seg_global_points, self._seg_index = segments_to_indexed_lists(self._segments3d)
            self._nodes = [Node(p) for p in self._points3d]

    def scaled(self, scale_factor, tol) -> CurveOpen2d:
        """A copy of the curve with every length multiplied by ``scale_factor``. What holds a curve takes this one
        when its unit changes, so a curve two objects hold is not scaled once for each."""
        curve = copy.copy(self)
        curve.scale(scale_factor, tol)
        return curve

    def _segments_not_from_corners(self) -> tuple[list[LineSegment], list[LineSegment]] | None:
        """The 2D and 3D segments of a curve made from segments, where its corners and radii don't give them: it has
        an arc or a spline that is no fillet."""
        if self._radiis or not any(isinstance(s, (ArcSegment, SplineSegment)) for s in self._segments or ()):
            return None
        return self._segments, self._segments3d

    def _corners_with_radii(self) -> list[tuple]:
        """The corners as they are given to the constructor: ``(x, y)``, or ``(x, y, r)`` where one has a fillet."""
        return [(*p, self._radiis[i]) if i in self._radiis else tuple(p) for i, p in enumerate(self._points2d)]

    def _has_arcs(self) -> bool:
        """Whether the outline has an arc: a fillet radius, or an arc segment of a curve made from segments."""
        return bool(self._radiis) or any(isinstance(s, ArcSegment) for s in self._segments or ())

    def area_and_centroid(self) -> tuple[float, tuple[float, float] | None]:
        """The area the outline encloses and its centroid in the curve's plane, its arcs counted as arcs. The
        centroid is None where there is no area."""
        if self._has_arcs() and not any(isinstance(s, SplineSegment) for s in self.segments):
            return area_and_centroid_of_segments(self.segments)
        centroid = poly2d_center_of_gravity(np.asarray(self.points2d, dtype=float))
        return poly_area_from_list(self.points2d), None if centroid is None else (centroid[0], centroid[1])

    def get_area(self) -> float:
        return self.area_and_centroid()[0] if self._has_arcs() else poly_area_from_list(self.points2d)

    @property
    def orientation(self) -> Placement:
        return self._orientation

    @orientation.setter
    def orientation(self, value: Placement):
        self._orientation = value
        self._points3d = [Point(*x) for x in value.transform_local_points_to_global(self._points2d)]
        self._points_to_segments(self._corners_with_radii(), tol=self._tol)

    @property
    def seg_global_points(self):
        if self._seg_global_points is None:
            self._ensure_built()
        return self._seg_global_points

    @property
    def radiis(self) -> dict[int, float]:
        return self._radiis

    @property
    def points2d(self) -> list[Point[float, float]]:
        return self._points2d

    @property
    def points3d(self) -> list[Point[float, float, float]]:
        if self._points3d is None:
            self._ensure_built()
        return self._points3d

    @property
    def nodes(self) -> list[Node]:
        if self._nodes is None:
            self._ensure_built()
        return self._nodes

    @property
    def origin(self) -> Point:
        return self.orientation.origin

    @property
    def normal(self) -> Direction:
        return self.orientation.zdir

    @property
    def xdir(self) -> Direction:
        return self.orientation.xdir

    @property
    def ydir(self) -> Direction:
        return self.orientation.ydir

    def occ_edges(self) -> list[ShapeHandle]:
        """One edge of the active CAD backend per segment, in place. Raises NotImplementedError for a spline
        segment on a backend that only builds chords of it."""
        return [segment_edge(seg) for seg in self.segments3d]

    def curve_geom(self, use_3d_segments=False) -> IndexedPolyCurve | Edge | ArcLine:
        from ada.geom.curves import ArcLine, Edge, IndexedPolyCurve

        poly_segments = self.segments3d if use_3d_segments else self.segments

        def _to_geom(seg):
            if isinstance(seg, ArcSegment):
                return ArcLine(seg.p1, seg.midpoint, seg.p2)
            if isinstance(seg, SplineSegment):
                return seg.curve_geom()  # BSplineCurveWithKnots (2D-local or 3D per the segment)
            return Edge(seg.p1, seg.p2)

        if len(poly_segments) == 1:
            return _to_geom(poly_segments[0])

        return IndexedPolyCurve([_to_geom(seg) for seg in poly_segments])

    def occ_wire(self) -> ShapeHandle:
        """The outline as one wire of the active CAD backend, in place, with one edge per segment. Raises
        NotImplementedError for a spline segment on a backend that only builds chords of it."""
        return _segments_wire(self.segments3d)

    @property
    def seg_index(self):
        if self._seg_index is None:
            self._ensure_built()
        return self._seg_index

    @property
    def segments(self) -> list[LineSegment | ArcSegment]:
        if self._segments is None:
            self._ensure_built()
        return self._segments

    @property
    def segments3d(self) -> list[LineSegment | ArcSegment]:
        if self._segments3d is None:
            self._ensure_built()
        return self._segments3d

    @property
    def parent(self):
        return self._parent

    @parent.setter
    def parent(self, value):
        self._parent = value


class CurvePoly2d(CurveOpen2d):
    """A closed curve defined by a list of 2d points represented by line and arc segments."""

    def __init__(
        self,
        points2d,
        origin: Iterable | Point = None,
        normal: Iterable | Direction = None,
        xdir: Iterable | Direction = None,
        tol=POINT_TOLERANCE,
        parent=None,
        orientation: Placement = None,
    ):
        # Check to see if it is a closed curve
        super().__init__(points2d, origin, normal, xdir, tol, parent, orientation)

    def _points_fix(self, points):
        # Check to see if the points are clockwise
        if is_clockwise(points) is False:
            points = [points[0]] + [p for p in reversed(points[1:])]
        return points

    @classmethod
    def from_fem_shell(cls, points3d, tol=1e-3, parent=None) -> CurvePoly2d:
        """Fast constructor for flat FEM shell elements (3- or 4-gon, no arcs/radii).

        Geometrically equivalent to ``from_3d_points`` for a radius-free polygon,
        but it (a) computes the orientation once and injects it via
        :meth:`Placement.from_dirs_precomputed`, so the computed-placement LRU is
        never touched (it thrashes on per-element placements), and (b) builds the
        closed line loop directly instead of running ``build_polycurve`` /
        ``SegCreator``. Used only by the FEM shell -> Plate conversion; the general
        ``from_3d_points`` path (arcs, fillets, radii) is unchanged.
        """
        from ada.core.vector_transforms import (
            compute_orientation_vec,
            normal_to_points_in_plane,
            transform_3x3,
        )
        from ada.core.vector_utils import calc_yvec

        pts = np.array([p[:3] for p in points3d], dtype=float)
        if pts.shape[0] < 3:
            raise ValueError("At least three points are required to define a shell plate.")
        origin = pts[0]

        # Orientation -- mirrors Placement.from_co_linear_points feeding the
        # xdir/zdir-only orientation that CurveOpen2d builds. compute_orientation_vec
        # is the pure function the LRU wraps, so calling it directly is byte-for-byte
        # identical to the general path yet never touches get_computed_placement_cached.
        n = normal_to_points_in_plane(pts)
        xdir_raw = Direction(pts[1] - pts[0]).get_normalized()
        ydir_raw = Direction(calc_yvec(xdir_raw, n)).get_normalized()
        x1, y1, z1 = compute_orientation_vec(
            tuple(map(float, xdir_raw)), tuple(map(float, ydir_raw)), tuple(map(float, n))
        )
        rot1 = np.array([x1, y1, z1])

        # final orientation == Placement(origin, xdir=P1.xdir, zdir=P1.zdir)
        xf, yf, zf = compute_orientation_vec(x1, None, z1)
        xf, yf, zf = Direction(*xf), Direction(*yf), Direction(*zf)
        orientation = Placement.from_dirs_precomputed(origin, xf, yf, zf)
        rotf = np.array([xf, yf, zf])

        # 3D -> 2D using P1 (== transform_global_points_to_local)
        local = transform_3x3(rot1, pts - origin, inverse=False)[:, :2]

        # winding (CurvePoly2d._points_fix): keep first point, reverse the rest if CCW
        local_list = [p for p in local]
        if is_clockwise(local_list) is False:
            local_list = [local_list[0]] + list(reversed(local_list[1:]))

        points2d = [Point(p[0], p[1]) for p in local_list]
        # 3D points via the final orientation (== CurveOpen2d._points3d back-transform)
        back = transform_3x3(rotf, np.array([np.asarray(p) for p in points2d]), inverse=True) + origin
        points3d_pts = [Point(p) for p in back]

        # Segment order matches build_polycurve: closing edge first
        # ((p[-1]->p[0]), (p[0]->p[1]), ...), so seg_global_points / seg_index
        # come out identical to the general from_3d_points path.
        npts = len(points2d)
        segs2d = [LineSegment(points2d[i - 1], points2d[i]) for i in range(npts)]
        segs3d = [LineSegment(points3d_pts[i - 1], points3d_pts[i]) for i in range(npts)]
        seg_global_points, seg_index = segments_to_indexed_lists(segs3d)

        self = cls.__new__(cls)
        self._tol = tol
        self._parent = parent
        self._orientation = orientation
        self._placement = Placement()
        self._radiis = {}
        self._points2d = points2d
        self._points3d = points3d_pts
        self._segments = segs2d
        self._segments3d = segs3d
        self._seg_global_points = seg_global_points
        self._seg_index = seg_index
        self._nodes = [Node(p) for p in points3d_pts]
        return self

    @classmethod
    def from_fem_shells_batch(cls, pts: np.ndarray, parent=None, tol=1e-3) -> list[CurvePoly2d | None]:
        """Vectorized :meth:`from_fem_shell` for ``m`` same-arity k-gons (m, k, 3).

        The per-element orientation/projection math runs once over arrays
        (:func:`ada.core.vector_transforms.shell_orientations_bulk` — same
        floating-point operation order and Decimal rounding as the scalar
        chain); only the output objects (Point/LineSegment/Node) are built per
        element. Rows the bulk math can't take (degenerate corners/edges)
        return ``None`` — the caller runs those through ``from_fem_shell``.
        """
        from ada.core.vector_transforms import shell_orientations_bulk

        pts = np.asarray(pts, dtype=float)
        m, k, _ = pts.shape
        ok, rot1, rotf = shell_orientations_bulk(pts)
        origin = pts[:, 0]

        # 3D -> 2D via rot1 (transform_3x3: pos @ rot.T), batched — matmul runs
        # the same (k,3)@(3,3) product per element as the scalar np.dot.
        rel = pts - origin[:, None, :]
        local = np.matmul(rel, np.transpose(rot1, (0, 2, 1)))[:, :, :2]

        # winding: keep first point + reverse the rest when is_clockwise is False.
        # is_clockwise sums (x2-x1)(y2+y1) over consecutive pairs and closes with
        # (x[-1]-x[0])(y[-1]+y[0]) — NOT the wrapped shoelace closing edge —
        # replicated verbatim so the reorder decision matches bit for bit.
        x, y = local[:, :, 0], local[:, :, 1]
        psum = ((x[:, 1:] - x[:, :-1]) * (y[:, 1:] + y[:, :-1])).sum(axis=1)
        psum = psum + (x[:, -1] - x[:, 0]) * (y[:, -1] + y[:, 0])
        ccw = psum < 0  # is_clockwise returns `not psum < 0`
        reordered = local.copy()
        reordered[:, 1:, :] = local[:, :0:-1, :]
        wound = np.where(ccw[:, None, None], reordered, local)

        # back to 3D via the final frame (transform_3x3 inverse: pos @ rot) + origin
        wound3 = np.concatenate([wound, np.zeros((m, k, 1))], axis=2)
        back = np.matmul(wound3, rotf) + origin[:, None, :]

        out: list[CurvePoly2d | None] = []
        for i in range(m):
            if not ok[i]:
                out.append(None)
                continue
            points2d = [Point(wound[i, j, 0], wound[i, j, 1]) for j in range(k)]
            points3d_pts = [Point(back[i, j]) for j in range(k)]
            segs2d = [LineSegment(points2d[j - 1], points2d[j]) for j in range(k)]
            segs3d = [LineSegment(points3d_pts[j - 1], points3d_pts[j]) for j in range(k)]
            seg_global_points, seg_index = segments_to_indexed_lists(segs3d)
            xf, yf, zf = Direction(rotf[i, 0]), Direction(rotf[i, 1]), Direction(rotf[i, 2])

            self = cls.__new__(cls)
            self._tol = tol
            self._parent = parent
            self._orientation = Placement.from_dirs_precomputed(origin[i], xf, yf, zf)
            self._placement = Placement()
            self._radiis = {}
            self._points2d = points2d
            self._points3d = points3d_pts
            self._segments = segs2d
            self._segments3d = segs3d
            self._seg_global_points = seg_global_points
            self._seg_index = seg_index
            self._nodes = [Node(p) for p in points3d_pts]
            out.append(self)
        return out

    @staticmethod
    def build_edge_segments(points3d, edge_curves=None) -> list[LineSegment]:
        """Ordered, closed loop of 3D segments from ordered corner points + optional ``PlateEdgeCurve``.

        Consecutive corners form each edge; an edge whose endpoints match a spec becomes an
        ``ArcSegment`` (circle/ellipse) or ``SplineSegment``, otherwise a ``LineSegment``. Endpoint
        match is winding-agnostic; an unmatched spec (e.g. a corner pruned as collinear) just leaves
        that edge straight. Feed the result to :meth:`from_segments` / ``Plate.from_segments``.
        """
        pts = [Point(np.asarray(p, dtype=float)[:3]) for p in points3d]
        n = len(pts)
        spec_by_key = {_endpoint_key(s.a, s.b): s for s in (edge_curves or [])}
        segs: list[LineSegment] = []
        for i in range(n):
            a, b = pts[i], pts[(i + 1) % n]
            spec = spec_by_key.get(_endpoint_key(a, b))
            if isinstance(spec, ArcEdge):
                segs.append(ArcSegment(a, b, midpoint=Point(np.asarray(spec.midpoint, dtype=float))))
            elif isinstance(spec, SplineEdge):
                segs.append(SplineSegment(a, b, curve=spec.curve))
            else:
                segs.append(LineSegment(a, b))
        return segs

    @classmethod
    def from_segments(cls, segments, tol=1e-3, parent=None, xdir=None, flip_n=False) -> CurvePoly2d:
        """Construct directly from an ordered, closed loop of 3D segments (line/arc/spline).

        Unlike :meth:`from_3d_points` this neither samples nor rebuilds the boundary via
        ``build_polycurve``: each segment is carried through to both the 3D and the projected 2D
        outline as-is (arc midpoints, spline curves preserved), so analytic edges survive to IFC/STEP
        and are discretized only downstream at tessellation. Orientation is derived from the corner
        points exactly like :meth:`from_3d_points` (``Placement.from_co_linear_points``), so a
        segments-built plate sits in the same frame a points-built one would.
        """
        segments = list(segments)
        if len(segments) < 3:
            raise ValueError("At least three segments are required to define a plate outline.")

        points3d = np.array([np.asarray(seg.p1, dtype=float)[:3] for seg in segments])
        place = Placement.from_co_linear_points(points3d, xdir=xdir, flip_n=flip_n)
        points2d_arr = place.transform_global_points_to_local(points3d)
        points2d = [Point(p[0], p[1]) for p in points2d_arr]
        points3d_pts = [Point(p) for p in points3d]

        def _to2d(p) -> Point:
            q = place.transform_global_points_to_local(np.array([np.asarray(p, dtype=float)[:3]]))[0]
            return Point(q[0], q[1])

        segs2d: list[LineSegment] = []
        for seg in segments:
            if isinstance(seg, ArcSegment):
                segs2d.append(ArcSegment(_to2d(seg.p1), _to2d(seg.p2), midpoint=_to2d(seg.midpoint)))
            elif isinstance(seg, SplineSegment):
                # The extruded profile is 2D in the plate's local frame, so the B-spline's control
                # points must be projected into that frame too (affine -> knots/degree/weights unchanged).
                p1_2d, p2_2d = _to2d(seg.p1), _to2d(seg.p2)
                curve2d = _project_bspline_2d(seg.curve, place)
                # Snap the endpoints to the exact corner vertices so the outline wire closes: a plate
                # boundary spline is clamped (end knot mult = degree+1), so its curve endpoints ARE its
                # first/last control points, and the adjacent line edges join at these corners.
                curve2d.control_points_list[0] = p1_2d
                curve2d.control_points_list[-1] = p2_2d
                segs2d.append(SplineSegment(p1_2d, p2_2d, curve=curve2d))
            else:
                segs2d.append(LineSegment(_to2d(seg.p1), _to2d(seg.p2)))

        seg_global_points, seg_index = segments_to_indexed_lists(segments)

        self = cls.__new__(cls)
        self._tol = tol
        self._parent = parent
        self._orientation = place
        self._placement = Placement()
        self._radiis = {}
        self._points2d = points2d
        self._points3d = points3d_pts
        self._segments = segs2d
        self._segments3d = segments
        self._seg_global_points = seg_global_points
        self._seg_index = seg_index
        self._nodes = [Node(p) for p in points3d_pts]
        return self

    def get_face_geom(self) -> ArbitraryProfileDef:
        outer_curve = self.curve_geom()
        return ArbitraryProfileDef(ProfileType.AREA, outer_curve, [])

    def face(self) -> ShapeHandle:
        """The outline as a face of the active CAD backend, in the outline's OWN coordinates: at the origin, in
        the plane z = 0. :meth:`occ_wire` and :meth:`occ_edges` give it in place.

        Raises NotImplementedError for a spline segment on a backend that only builds chords of it."""
        from ada.cad import active_backend
        from ada.geom import Geometry
        from ada.geom.placement import Axis2Placement3D
        from ada.geom.surfaces import CurveBoundedPlane, Plane

        backend = active_backend()
        if any(isinstance(seg, SplineSegment) for seg in self.segments):
            # The segments of face_from_loops are lines and arcs only
            plane = Plane(Axis2Placement3D(Point(0, 0, 0)))
            face = backend.build(Geometry(None, CurveBoundedPlane(plane, self.curve_geom(), []), None))
            _check_one_edge_per_segment(backend, face, self.segments)
            return face

        def flat(p) -> tuple[float, float, float]:
            return float(p[0]), float(p[1]), 0.0

        loop = [
            [flat(p) for p in ((s.p1, s.midpoint, s.p2) if isinstance(s, ArcSegment) else (s.p1, s.p2))]
            for s in self.segments
        ]
        return backend.face_from_loops([loop])

    def get_centroid(self):
        xyz_points = np.asarray([p for p in self.points3d])
        centroid = Point(np.sum(xyz_points, axis=0) / len(xyz_points))
        return centroid

    def copy_to(self, origin=None, xdir=None, n=None) -> CurvePoly2d:
        if origin is None:
            origin = self.origin

        return CurvePoly2d(
            self._corners_with_radii(), origin=origin, xdir=xdir, normal=n, tol=self._tol, parent=self._parent
        )


class CurveOpen3d:
    """A 3 dimensional open poly curve defined by a list of 3d points represented by line and arc segments."""

    def __init__(
        self,
        points3d,
        origin: Iterable | Point = None,
        normal: Iterable | Direction = None,
        xdir: Iterable | Direction = None,
        tol=1e-3,
        parent=None,
        orientation: Placement = None,
        radiis: dict[int, float] = None,
    ):
        self._radiis = {i: x[-1] for i, x in enumerate(points3d) if len(x) == 4} if radiis is None else radiis
        self._points3d = [Point(p[:3]) for p in points3d]

        self._segments = None
        self._tol = tol
        self._parent = parent
        self._orientation = Placement(origin, xdir=xdir, zdir=normal) if orientation is None else orientation

    def curve_geom(self) -> IndexedPolyCurve | Edge | ArcLine:
        from ada.geom.curves import ArcLine, Edge, IndexedPolyCurve

        poly_segments = self.segments

        if len(poly_segments) == 1:
            seg = poly_segments[0]
            if isinstance(seg, ArcSegment):
                return ArcLine(seg.p1, seg.midpoint, seg.p2)
            else:
                return Edge(seg.p1, seg.p2)

        segments = []
        for seg in poly_segments:
            if isinstance(seg, ArcSegment):
                segments.append(ArcLine(seg.p1, seg.midpoint, seg.p2))
            else:
                segments.append(Edge(seg.p1, seg.p2))

        return IndexedPolyCurve(segments)

    def scaled(self, scale_factor: float) -> CurveOpen3d:
        """A copy of the curve with every length multiplied by ``scale_factor`` (a change of units)."""
        curve = copy.copy(self)
        curve._points3d = [Point(*(c * scale_factor for c in p)) for p in self._points3d]
        curve._radiis = {i: r * scale_factor for i, r in self._radiis.items()}
        curve._orientation = self._orientation.with_scaled_origin(scale_factor)
        curve._segments = None
        return curve

    @property
    def segments(self) -> list[LineSegment | ArcSegment]:
        if self._segments is None:
            self._segments = segments3d_from_points3d(self._points3d, radius_dict=self._radiis)
        return self._segments

    @property
    def start_vector(self) -> Direction:
        seg0 = self.segments[0]
        if isinstance(seg0, ArcSegment):
            return seg0.s_normal
        else:
            return seg0.direction

    @property
    def orientation(self) -> Placement:
        return self._orientation

    @property
    def radiis(self) -> dict[int, float]:
        return self._radiis

    @property
    def points3d(self) -> list[Point]:
        return self._points3d

    def __repr__(self):
        return f"CurveOpen3d({self.points3d}, xdir={self.orientation.xdir}, zdir={self.orientation.zdir}, radiis={self.radiis})"


def _scaled_point(p, scale_factor: float) -> Point | None:
    return None if p is None else Point(*(float(c) * scale_factor for c in p))


def scaled_path(path, scale_factor: float):
    """A copy of a path in any form a sweep takes -- a curve of this module, an ``ada.geom`` curve or a list of
    points, each with or without a bend radius -- with every length multiplied by ``scale_factor``."""
    if isinstance(path, CurveOpen2d):
        return path.scaled(scale_factor, path._tol)
    if isinstance(path, CurveOpen3d):
        return path.scaled(scale_factor)
    if isinstance(path, (list, tuple, np.ndarray)):
        return [tuple(float(c) * scale_factor for c in p) for p in path]

    from ada.geom.scaling import scale_item

    return scale_item(path, scale_factor)


class LineSegment:
    def __init__(self, p1, p2, edge_geom=None, placement: Placement = None):
        self._p1 = p1 if isinstance(p1, Point) else Point(*p1)
        self._p2 = p2 if isinstance(p2, Point) else Point(*p2)
        self._edge_geom = edge_geom
        self._placement = placement
        self._direction = None

    @property
    def direction(self) -> Direction:
        if self._direction is None:
            self._direction = self.calc_direction()

        return self._direction

    @property
    def length(self) -> float:
        return self.direction.get_length()

    @property
    def p1(self) -> Point:
        return self._p1

    @p1.setter
    def p1(self, value: Iterable | Point):
        if not isinstance(value, Point):
            value = Point(*value)
        self._p1 = value
        self._direction = self.calc_direction()

    @property
    def p2(self) -> Point:
        return self._p2

    @p2.setter
    def p2(self, value):
        if not isinstance(value, Point):
            value = Point(*value)
        self._p2 = value
        self._direction = self.calc_direction()

    @property
    def edge_geom(self) -> ShapeHandle:
        return self._edge_geom

    @property
    def placement(self) -> Placement:
        return self._placement

    @placement.setter
    def placement(self, value: Placement):
        self._placement = value

    def calc_direction(self):
        return Direction(self.p2 - self.p1)

    def scaled(self, scale_factor: float) -> LineSegment:
        """A copy of the segment with every length multiplied by ``scale_factor`` (a change of units). A body the
        segment was read with stays behind: it has the old size."""
        segment = copy.copy(self)
        segment._p1, segment._p2 = _scaled_point(self._p1, scale_factor), _scaled_point(self._p2, scale_factor)
        segment._direction = segment._edge_geom = None
        return segment

    def curve_geom(self) -> Edge:
        from ada.geom.curves import Edge

        return Edge(self.p1, self.p2)

    def __repr__(self):
        return f"LineSegment({self.p1}, {self.p2})"


class ArcSegment(LineSegment):
    def __init__(
        self,
        p1,
        p2,
        midpoint=None,
        radius=None,
        center=None,
        intersection=None,
        s_normal: Direction = None,
        e_normal: Direction = None,
        edge_geom=None,
    ):
        super(ArcSegment, self).__init__(p1, p2)
        if midpoint is not None and not isinstance(midpoint, Point):
            midpoint = Point(midpoint)
        if center is not None and not isinstance(center, Point):
            center = Point(center)

        self._midpoint = midpoint
        self._radius = radius
        self._center = center
        self._intersection = intersection
        self._edge_geom = edge_geom
        self._s_normal = s_normal
        self._e_normal = e_normal

    @staticmethod
    def from_start_center_end_radius(start, intersection_point, end, radius, tol=1e-3) -> ArcSegment:
        points = np.array([start, intersection_point, end])
        dim = points.shape[1]
        place = None
        if dim == 3:
            points3d = points.copy()
            place = Placement.from_co_linear_points(points3d)
            points2d = place.transform_global_points_to_local(points3d)
        else:
            points2d = points.copy()

        arc2d = calc_2darc_start_end_from_lines_radius(*points2d, radius, tol=tol)

        if place is not None:
            return transform_2d_arc_segment_to_3d(arc2d, place)

        return arc2d

    def scaled(self, scale_factor: float) -> ArcSegment:
        segment = super().scaled(scale_factor)
        segment._midpoint, segment._center, segment._intersection = (
            _scaled_point(p, scale_factor) for p in (self._midpoint, self._center, self._intersection)
        )
        segment._radius = None if self._radius is None else self._radius * scale_factor
        return segment

    @property
    def midpoint(self):
        return self._midpoint

    @midpoint.setter
    def midpoint(self, value):
        self._midpoint = value

    @property
    def radius(self) -> float:
        return self._radius

    @radius.setter
    def radius(self, value):
        self._radius = value

    @property
    def center(self):
        return self._center

    @property
    def intersection(self):
        return self._intersection

    @property
    def s_normal(self):
        """Start normal"""
        return self._s_normal

    @s_normal.setter
    def s_normal(self, value):
        self._s_normal = value

    @property
    def e_normal(self):
        """End normal"""
        return self._e_normal

    @e_normal.setter
    def e_normal(self, value):
        self._e_normal = value

    def curve_geom(self) -> ArcLine:
        from ada.geom.curves import ArcLine

        return ArcLine(self.p1, self.midpoint, self.p2)

    def __repr__(self):
        return f"ArcSegment({self.p1}, {self.midpoint}, {self.p2})"


class SplineSegment(LineSegment):
    """A boundary edge that follows an analytic B-spline (``ada.geom.curves.BSplineCurveWithKnots``).

    Closes the gap the ``CurvePoly2d`` docstring notes: the outline had only line and arc segments, so
    a spline plate edge had nowhere analytic to live and was sampled into straight outline points at
    read time. The spline is carried here verbatim; discretization is a downstream (tessellation)
    concern via :meth:`sample`, so the analytic form survives to IFC/STEP export.
    """

    def __init__(self, p1, p2, curve: BSplineCurveWithKnots = None, edge_geom=None, placement: Placement = None):
        super().__init__(p1, p2, edge_geom=edge_geom, placement=placement)
        self._curve = curve

    def scaled(self, scale_factor: float) -> SplineSegment:
        from ada.geom.scaling import scale_item

        segment = super().scaled(scale_factor)
        segment._curve = None if self._curve is None else scale_item(self._curve, scale_factor)
        return segment

    @property
    def curve(self) -> BSplineCurveWithKnots:
        return self._curve

    def curve_geom(self) -> BSplineCurveWithKnots:
        return self._curve

    def sample(self, n: int) -> list[Point]:
        """Discretize the spline into ``n`` points along the curve (endpoints included)."""
        return [Point(p) for p in self._curve.sample(n)]

    def __repr__(self):
        return f"SplineSegment({self.p1}, {self.p2})"


def _check_one_edge_per_segment(backend, shape: ShapeHandle, segments) -> None:
    """Raise NotImplementedError where ``backend`` built a spline of ``segments`` as a row of straight edges."""
    if not any(isinstance(seg, SplineSegment) for seg in segments):
        return
    n_edges = len(backend.edges(shape))
    if n_edges != len(segments):
        raise NotImplementedError(
            f"The {backend.name} CAD backend cannot build a spline edge: it made {n_edges} edges of the "
            f"{len(segments)} segments, with straight chords in place of the spline."
        )


def _segments_wire(segments) -> ShapeHandle:
    """A wire of the active CAD backend through ``segments`` (3D), with one edge for each."""
    from ada.cad import active_backend
    from ada.geom import Geometry
    from ada.geom.curves import IndexedPolyCurve

    backend = active_backend()
    wire = backend.build(Geometry(None, IndexedPolyCurve([seg.curve_geom() for seg in segments]), None))
    _check_one_edge_per_segment(backend, wire, segments)
    return wire


def segment_edge(segment: LineSegment) -> ShapeHandle:
    """The edge of a 3D line, arc or spline segment, built by the active CAD backend. Raises
    NotImplementedError for a spline on a backend that only builds chords of it."""
    from ada.cad import active_backend

    return active_backend().edges(_segments_wire([segment]))[0]


def _project_bspline_2d(curve, place):
    """Project a ``BSplineCurveWithKnots``'s control points into ``place``'s local frame (as in-plane
    3D points ``(x, y, 0)``), returning a same-kind curve with knots/degree/weights untouched — the
    profile a plate extrudes is 2D-local, so its analytic B-spline edge must live there too."""
    from ada.geom.curves import BSplineCurveWithKnots, RationalBSplineCurveWithKnots

    cps3d = np.array([np.asarray(p, dtype=float)[:3] for p in curve.control_points_list])
    local = place.transform_global_points_to_local(cps3d)
    # 2D control points, matching the 2D line/arc points of the extruded profile (a 3D (x,y,0) here
    # would make the outline point list inhomogeneous for get_unique / point3d).
    cps2d = [Point(float(p[0]), float(p[1])) for p in local]
    common = dict(
        degree=curve.degree,
        control_points_list=cps2d,
        curve_form=curve.curve_form,
        closed_curve=curve.closed_curve,
        self_intersect=curve.self_intersect,
        knot_multiplicities=curve.knot_multiplicities,
        knots=curve.knots,
        knot_spec=curve.knot_spec,
    )
    if isinstance(curve, RationalBSplineCurveWithKnots):
        return RationalBSplineCurveWithKnots(weights_data=curve.weights_data, **common)
    return BSplineCurveWithKnots(**common)


def _endpoint_key(a, b, ndigits: int = 6):
    """Order-independent key for an edge's two endpoints, so a ``PlateEdgeCurve`` spec can be matched to
    the corner pair that bounds it regardless of winding. Rounded to microns — plate corners are far
    enough apart that no two distinct corners collide."""
    ka = tuple(round(float(v), ndigits) for v in np.asarray(a, dtype=float)[:3])
    kb = tuple(round(float(v), ndigits) for v in np.asarray(b, dtype=float)[:3])
    return frozenset((ka, kb))
