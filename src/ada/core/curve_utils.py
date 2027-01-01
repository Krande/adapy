from __future__ import annotations

import math
import os
from collections import defaultdict
from typing import TYPE_CHECKING, Iterable

import numpy as np

from ada.config import Config, logger
from ada.geom.direction import Direction
from ada.geom.points import Point

from .exceptions import VectorNormalizeError
from .utils import roundoff
from .vector_utils import (
    angle_between,
    intersect_calc,
    intersection_point,
    unit_vector,
    vector_length,
    vector_length_2d,
)

if TYPE_CHECKING:
    from ada import Placement
    from ada.api.curves import ArcSegment, LineSegment


def calculate_center(v1, v2) -> Point | None:
    # Calculate midpoints of v1 and v2
    m1 = v1 / 2
    m2 = v2 / 2

    # Calculate slopes of perpendicular bisectors
    slope1 = -v1[0] / v1[1] if v1[1] != 0 else np.inf
    slope2 = -v2[0] / v2[1] if v2[1] != 0 else np.inf

    if np.isinf(slope1) and np.isinf(slope2):
        return None  # parallel or antiparallel vectors, no unique center
    elif np.isinf(slope1):
        return Point(*[m1[0], slope2 * m1[0] + (m2[1] - slope2 * m2[0])])
    elif np.isinf(slope2):
        return Point(*[m2[0], slope1 * m2[0] + (m1[1] - slope1 * m1[0])])
    else:
        # Calculate y-intercepts
        b1 = m1[1] - slope1 * m1[0]
        b2 = m2[1] - slope2 * m2[0]

        # Solve for intersection point
        px = (b2 - b1) / (slope1 - slope2)
        py = slope1 * px + b1

        return Point(*[px, py])


def create_arc_segment(v1, v2, radius):
    from ada import ArcSegment

    # Normalize vectors
    v1 = v1 / np.linalg.norm(v1)
    v2 = v2 / np.linalg.norm(v2)

    # Calculate center point
    pc = calculate_center(v1, v2)
    if pc is None:
        return None  # cannot create arc segment

    # Get angle between vectors
    angle = np.arccos(np.clip(np.dot(v1, v2), -1.0, 1.0))

    # Find arc points
    start = pc + radius * v1
    end = pc + radius * v2
    midpoint = pc + radius * np.cos(angle / 2) * (v1 + v2) / np.linalg.norm(v1 + v2)

    return ArcSegment(start, end, midpoint, radius, pc)


def make_arc_segment_with_tolerance(
    start: Iterable | Point,
    center: Iterable | Point,
    end: Iterable | Point,
    radius: float,
    min_radius_abs: float = None,
    min_radius_rel: float = 0.3,
) -> list[LineSegment | ArcSegment]:
    original_radius = radius
    while True:
        try:
            segments = make_arc_segment(start, center, end, radius)
            if radius != original_radius:
                logger.warning(f"radius: {radius}")
            break
        except VectorNormalizeError:
            radius *= 0.99
            if min_radius_abs is not None and radius < min_radius_abs:
                raise ValueError(f"Could not make arc with radius {original_radius}. stopped at {radius}")
            if radius < min_radius_rel * original_radius:
                raise ValueError(f"Could not make arc with radius {original_radius}. stopped at {radius}")
    return segments


def make_arc_segment(
    start: Iterable | Point, intersect_p: Iterable | Point, end: Iterable | Point, radius: float
) -> list[LineSegment | ArcSegment]:
    """
    Generates a list of segments, including lines and arcs, forming a path between the specified start,
    intermediate intersection point, and end point with a given radius for the arc.

    Parameters:
    start : Iterable | Point
        The starting point of the segment. Can be an instance of Point or an iterable representation.
    intersect_p : Iterable | Point
        The intermediate intersection point to form the arc. Can be an instance of Point or an
        iterable representation.
    end : Iterable | Point
        The ending point of the segment. Can be an instance of Point or an iterable representation.
    radius : float
        The radius of the arc created at the intersection point.

    Returns:
    list[LineSegment | ArcSegment]
        A list of segments forming the path. The segments are either LineSegment or ArcSegment instances.

    Raises:
    ValueError
        If input points have inappropriate dimensions or are malformed. Other exceptions may occur
        depending on the methods invoked by the helper classes like SegCreator and Placement.
    """
    from ada import ArcSegment, LineSegment, Placement

    if not isinstance(start, Point):
        start = Point(*start)
    if not isinstance(intersect_p, Point):
        intersect_p = Point(*intersect_p)
    if not isinstance(end, Point):
        end = Point(*end)

    # The SegCreator always creates a closed loop, that's why we pop the first segment
    if start.dim == 3:
        place = Placement.from_co_linear_points([start, intersect_p, end])
        points2d = place.transform_global_points_to_local([start, intersect_p, end])

        points = [points2d[0], [*points2d[1], radius], points2d[2]]
        sc = SegCreator(points, is_closed=False)
        segments = sc.build()
        segments3d = []
        for seg in segments:
            if isinstance(seg, ArcSegment):
                seg3d = transform_2d_arc_segment_to_3d(seg, place)
                segments3d.append(seg3d)
            else:
                points = np.array([seg.p1, seg.p2])
                s, e = place.transform_local_points_back_to_global(points)
                segments3d.append(LineSegment(s, e))
        segments = segments3d
    else:
        points = [start, [*intersect_p, radius], end]
        sc = SegCreator(points, is_closed=False)
        segments = sc.build()

    if len(segments) > 3:
        segments.pop(0)

    return segments


#: The distance under which two points of a curve are one, in the unit of the curve, unless its maker gives another.
POINT_TOLERANCE = 1e-3


class SegCreator:
    def __init__(
        self,
        local_points,
        tol=POINT_TOLERANCE,
        debug=False,
        debug_name="ilog",
        parent=None,
        is_closed=True,
        fig=None,
    ):
        self._parent = parent
        self._seg_list = []
        self._local_points = local_points
        self._local_cog = self._calc_points_cog()
        self._debug_name = debug_name.replace("/", "_")
        self._debug_path = None
        self._tol = tol
        self._fig = fig
        self._i = 0
        self._debug = debug
        self._curve_data: ArcSegment | None = None
        self._is_closed = is_closed
        if debug is True:
            self._debug_path = Config().general_debug_dir

            if os.path.isdir(Config().general_debug_dir) is False:
                os.makedirs(Config().general_debug_dir, exist_ok=True)
            self._start_plot()

    def build(self) -> list[LineSegment | ArcSegment]:
        in_loop = True
        while in_loop:
            if self.radius is not None:
                self.calc_circle_line()
                if abs(self.radius) < 1e-5:
                    self._curve_data = None

                    self.calc_line()
                else:
                    self.calc_arc()
            else:
                self._curve_data = None
                self.calc_line()

            if self.i == len(self._local_points) - 1:
                in_loop = False
            else:
                self.next()

        return self._seg_list

    def next(self):
        self._i += 1

        # Debug
        if self._debug is True:
            if self.radius is not None:
                lbl_str = f"p={self._i}: Arc: p1, p2, p3, {self.radius}"
            else:
                lbl_str = f"p={self._i}: Line: p1, p2, p3"
            self._add_to_plot([self.p1, self.p2, self.p3], label=lbl_str)

    def calc_line(self):
        """Calculate line segment between p2 and p3 (p1 - p2 for i == 0)"""
        from ada import ArcSegment, LineSegment

        i = self._i
        if i == 0:
            if len(self._local_points[-1]) == 2:
                if self._debug is True:
                    self._add_to_plot([self.p1, self.p2], label=f"p={i}: Line Gen p1, p2")
                self._seg_list.append(LineSegment(p1=self.p1, p2=self.p2))

        if i == len(self._local_points) - 1:
            # Check BEFORE Center point
            if type(self.pseg) is ArcSegment:
                v = vector_length_2d((np.array(self.pseg.p2) - np.array(self.p2)))
                if v > self._tol:
                    if self._debug is True:
                        self._add_to_plot(
                            [self.pseg.p2, self.p2],
                            label=f"p={i}: Line Gen Arc End, p2",
                        )
                    self._seg_list.append(LineSegment(p1=self.pseg.p2, p2=self.p2))

            # Check AFTER center point
            if self._is_closed is False:
                return None
            v = vector_length_2d(np.array(self.p2) - self._seg_list[0].p2)
            if v < self._tol:
                if self._debug:
                    self._add_to_plot(
                        [self._seg_list[0].p1, self._seg_list[0].p2],
                        label=f"p={i}: Removing line",
                    )
                self._seg_list.pop(0)
            else:
                s = self._seg_list[0].p1
                e = self.p2
                v_s = vector_length_2d(s - e)
                if v_s > self._tol:
                    if self._debug is True:
                        self._add_to_plot(
                            [self.p2, self._seg_list[0].p2],
                            label=f"p={i}: Line Gen p2, Seg0.p2",
                        )
                    self._seg_list.append(LineSegment(p1=self.p2, p2=self._seg_list[0].p2))
        else:
            # Check BEFORE Center point
            if type(self.pseg) is ArcSegment:
                v = vector_length_2d((np.array(self.pseg.p2) - np.array(self.p2)))
                if v > self._tol:
                    if self._debug is True:
                        self._add_to_plot(
                            [self.pseg.p2, self.p2],
                            label=f"p={i}: Line Gen Arc End, p2",
                        )
                    self._seg_list.append(LineSegment(p1=self.pseg.p2, p2=self.p2))

            # Check AFTER center point
            v = vector_length_2d((np.array(self.p3) - np.array(self.p2)))
            if v > self._tol:
                if len(self._local_points[i + 1]) == 2:
                    if self._debug is True:
                        self._add_to_plot([self.p2, self.p3], label=f"p={i}: Line Gen p2, p3")
                    self._seg_list.append(LineSegment(p1=self.p2, p2=self.p3))
                elif abs(self._local_points[i + 1][2]) < 1e-5:
                    if self._debug is True:
                        self._add_to_plot([self.p2, self.p3], label=f"p={i}: Line Gen p2, p3")
                    self._seg_list.append(LineSegment(p1=self.p2, p2=self.p3))
                else:
                    pass

    def calc_arc(self):
        """Calculate arc segments when a fillet radius is given as 3rd value in the local_points listed tuples."""
        i = self._i
        from ada import ArcSegment, LineSegment

        seg_after = None

        # Before Arc
        if i == 0:
            d1 = vector_length_2d(np.array(self.curve_data.p1) - self.p1)
            if d1 > self._tol and len(self._local_points[-1]) == 2:
                if self._debug is True:
                    self._add_to_plot(
                        [self.p1, self.curve_data.p1],
                        label=f"p={i}: Line Gen BeforeArc p1, arc_start ",
                    )
                self._seg_list.append(LineSegment(p1=self.p1, p2=self.curve_data.p1))
            else:
                if type(self._local_points[-1]) is LineSegment:
                    if self._debug is True:
                        self._add_to_plot(
                            [self.p1, self.curve_data.p1],
                            label=f"p={i}: Moving arc_start to p1",
                        )
                    self.curve_data.p1 = self.p1
        elif self.pseg is None:
            # Nothing is emitted yet: the loop's first point is a plain corner and its last point is filleted
            # (so point 0 added no edge of its own), and this is the first filleted point after it. The edge
            # from the first corner to this arc must be added here. Without it the closing edge, which
            # runs to the first emitted segment's start, skips the first corner altogether.
            if vector_length_2d(np.array(self.curve_data.p1) - self.p1) > self._tol:
                self._seg_list.append(LineSegment(p1=self.p1, p2=self.curve_data.p1))
            else:
                self.curve_data.p1 = self.p1
        else:
            if vector_length_2d(self.pseg.p2 - self.curve_data.p1) < self._tol:
                if self._debug is True:
                    self._add_to_plot(
                        [self.pseg.p2, self.curve_data.p1],
                        label=f"p={i}: Moving arc_start to pseg.p2",
                    )
                self.curve_data.p1 = self.pseg.p2
            else:
                v1 = self.curve_data.midpoint - self.pseg.p2
                v2 = self.curve_data.p1 - self.pseg.p2
                deg1 = np.rad2deg(angle_between(v1, v2))
                if deg1 < 120:
                    if self._debug is True:
                        self._add_to_plot(
                            [self.pseg.p2, self.curve_data.p1],
                            label=f"p={i}: Line Gen BeforeArc p1, arc_start ",
                        )
                    self._seg_list.append(LineSegment(p1=self.pseg.p2, p2=self.curve_data.p1))
                else:
                    if type(self.pseg) is LineSegment and roundoff(self.angle_pseg_p1arc_start) == 180.0:
                        if self._debug is True:
                            self._add_to_plot(
                                [self.pseg.p2, self.curve_data.p1],
                                label=f"p={i}: Moving pseg.p2 to arc_start ",
                            )
                        self.pseg.p2 = self.curve_data.p1
                    else:
                        if self._debug is True:
                            self._add_to_plot(
                                [self.pseg.p2, self.curve_data.p1],
                                label=f"p={i}: Moving arc_start to pseg.p2",
                            )
                        self.curve_data.p1 = self.pseg.p2

        # After Arc
        after_arc_end = None
        if i == len(self._local_points) - 1:
            if self._is_closed is False:
                return None
            if vector_length_2d(self._seg_list[0].p1 - np.array(self.curve_data.p2)) > self._tol:
                after_arc_end = self._seg_list[0].p1
                seg_after = LineSegment(p1=self.curve_data.p2, p2=self._seg_list[0].p1)
            else:
                if type(self._seg_list[0]) is ArcSegment:
                    self._seg_list[0].p1 = self.curve_data.p2
                else:
                    self.curve_data.p2 = self._seg_list[0].p1
        else:
            delta_p3_arc_end = vector_length_2d(self.p3 - np.array(self.curve_data.p2))
            if delta_p3_arc_end < self._tol:
                if self._debug:
                    self._add_to_plot([self.curve_data.p2, self.p3], label=f"p={i}: Moving arc_end to p3")
                self.curve_data.p2 = self.p3
            else:
                v1 = unit_vector(self.curve_data.p2 - self.curve_data.midpoint)
                v2 = unit_vector(self.p3 - self.curve_data.p2)
                deg1 = np.rad2deg(angle_between(v1, v2))
                if len(self._local_points[i + 1]) == 2:
                    if deg1 < 100:
                        after_arc_end = self.p3
                        seg_after = LineSegment(p1=self.curve_data.p2, p2=self.p3)
                    else:
                        if self._debug:
                            self._add_to_plot(
                                [self.curve_data.p2, self.p3],
                                label=f"p={i}: Moving arc_end to p3",
                            )
                        self.curve_data.p2 = self.p3
                else:
                    # A line segment is added prior to next arc\line segment
                    pass

        # Adding segments
        if self._debug is True:
            self._add_to_plot(
                [self.curve_data.p1, self.curve_data.midpoint, self.curve_data.p2],
                label=f"p={i}: Arc Gen start, midp, end, radius={self.radius}",
            )

        self._seg_list.append(
            ArcSegment(
                p1=self.curve_data.p1,
                p2=self.curve_data.p2,
                midpoint=self.curve_data.midpoint,
                radius=self.radius,
                center=self.curve_data.center,
                intersection=self.curve_data.intersection,
                s_normal=self.curve_data.s_normal,
                e_normal=self.curve_data.e_normal,
            )
        )

        if seg_after is not None:
            if self._debug is True:
                self._add_to_plot(
                    [self.curve_data.p2, after_arc_end],
                    label=f"p={i}: Line Gen AfterArc, end, p3",
                )
            self._seg_list.append(seg_after)

    def calc_circle_line(self):
        from ada import ArcSegment

        self._curve_data = ArcSegment.from_start_center_end_radius(self.p1, self.p2, self.p3, self.radius)

        if self._debug is True:
            self._add_to_plot(
                [self.curve_data.center, self.curve_data.p1, self.curve_data.p2, self.curve_data.midpoint],
                label=f"p={self._i}: Arc Center, start, end, midp",
                mode="markers",
            )

    def _calc_points_cog(self):
        x = []
        y = []
        for p in self._local_points:
            x.append(p[0])
            y.append(p[1])
        return (min(x) + max(x)) / 2, (min(y) + max(y)) / 2

    @property
    def cog(self):
        return self._local_cog

    @property
    def p1(self):
        if self._i == 0:
            return np.array(self._local_points[-1][:2])
        else:
            return np.array(self._local_points[self._i - 1][:2])

    @property
    def p2(self):
        return np.array(self._local_points[self._i][:2])

    @property
    def p3(self):
        if self._i == len(self._local_points) - 1:
            return np.array(self._local_points[0][:2])
        else:
            return np.array(self._local_points[self._i + 1][:2])

    @property
    def prevp_to_arc_start_len(self):
        if self.curve_data.p1 is not None:
            return vector_length_2d(np.array(self.curve_data.p1) - self.p1)
        else:
            return vector_length_2d(self.p2 - self.p1)

    @property
    def pseg(self):
        if len(self._seg_list) > 0:
            return self._seg_list[-1]
        else:
            return None

    @property
    def pseg_vector(self):
        return unit_vector(self.pseg.p2 - self.pseg.p1)

    @property
    def p1p2_cross(self):
        return np.cross(unit_vector(self.p1 - self.p2), np.array([0, 0, 1]))

    @property
    def p2p3_cross(self):
        return np.cross(unit_vector(self.p3 - self.p2), np.array([0, 0, 1]))

    @property
    def angle_p1p2p3(self):
        return np.rad2deg(angle_between(self.p1p2_cross, self.p2p3_cross))

    @property
    def intersect_pseg_p1_arcstart(self):
        A = np.append(self.pseg.p1, [0])
        B = np.append(self.pseg.p2, [0])
        C = np.append(self.p1, [0])
        D = np.append(self.curve_data.p1, [0])
        s, t = intersect_calc(A, C, B - A, D - C)
        return s

    @property
    def intersect_p3arcend_arcmidend(self):
        A = np.append(self.curve_data.p2, [0])
        B = np.append(self.p3, [0])
        C = np.append(self.curve_data.midpoint, [0])
        D = np.append(self.curve_data.p2, [0])
        s, t = intersect_calc(A, C, B - A, D - C)
        return s

    @property
    def angle_pseg_p1arc_start(self):
        from ada import ArcSegment

        if type(self.pseg) is ArcSegment:
            n = np.array([0, 0, 1])
            tangent = np.cross(unit_vector(self.pseg.p2 - self.pseg.center), n)
            deg = np.rad2deg(angle_between(tangent[:2], self.arc_start_tangent))
            return deg
        else:
            return np.rad2deg(angle_between(self.pseg_vector, self.arc_start_tangent))

    @property
    def angle_arc_end_p3(self):
        n = np.array([0, 0, 1])
        end = np.append(self.curve_data.p2, [0])
        center = np.append(self.curve_data.center, [0])
        tangent = np.cross(unit_vector(end - center), n)
        nextseg = np.append(self.p3 - self.curve_data.p2, [0])
        deg = np.rad2deg(angle_between(tangent, nextseg))
        return deg

    # Arc Related properties
    @property
    def curve_data(self) -> ArcSegment:
        return self._curve_data

    @property
    def radius(self):
        if len(self._local_points[self._i]) == 3:
            if abs(self._local_points[self._i][2]) < 1e-5:
                return None
            else:
                return self._local_points[self._i][2]
        else:
            return None

    @property
    def arc_start_tangent(self):
        if self.curve_data.p1 is not None:
            n = Direction(0, 0, 1)
            unit_vec = np.array([*unit_vector(self.curve_data.p1 - self.curve_data.center), 0])
            tangent = np.cross(unit_vec, n)
            return tangent[:2]
        else:
            return None

    @property
    def plot_path(self):
        return rf"{self._debug_path}\{self._debug_name}.html"

    @property
    def i(self):
        return self._i

    @i.setter
    def i(self, value):
        self._i = value

    # Private methods
    def _start_plot(self):
        from plotly import graph_objs as go

        xv = [p[0] for p in self._local_points]
        yv = [p[1] for p in self._local_points]

        self._fig = go.FigureWidget() if self._fig is None else self._fig
        self._fig["layout"]["yaxis"]["scaleanchor"] = "x"
        trace1 = go.Scatter(
            x=xv,
            y=yv,
            mode="lines+markers",
            name="Original Local Points",
            # line=go.scatter.Line(color="gray"),
            marker=dict(symbol="circle"),
        )
        self._fig.add_trace(trace1)
        self._add_to_plot([self.p1, self.p2, self.p3], label=f"p={self._i}: p1, p2, p3 ")
        logger.debug(f'Creating debug HTML at "{self.plot_path}"')
        self._fig.write_html(self.plot_path)

    def _add_to_plot(self, data, label=None, mode="lines+markers", hovertemplate=None, text=None):
        from plotly import graph_objs as go

        xvals = [p[0] for p in data]
        yvals = [p[1] for p in data]
        trace = go.Scatter(
            x=xvals,
            y=yvals,
            name=label,
            mode=mode,
            # line=go.scatter.Line(color="gray"),
            # showlegend=False
            hovertemplate=hovertemplate,
            text=text,
        )

        self._fig.add_trace(trace)
        self._fig.write_html(self.plot_path)


def segments_to_local_points(segments_in: list[LineSegment | ArcSegment]) -> list[tuple]:
    from ada import LineSegment

    local_points = []
    segments = segments_in[1:]
    for i, seg in enumerate(segments):
        if i == 0:
            pseg = segments[-1]
        else:
            pseg = segments[i - 1]

        if i == len(segments) - 1:
            nseg = segments[0]
        else:
            nseg = segments[i + 1]

        if type(seg) is LineSegment:
            if i == 0:
                local_points.append((seg.p1[0], seg.p1[1]))
            else:
                if type(segments[i - 1]) is LineSegment:
                    local_points.append((seg.p1[0], seg.p1[1]))
            if i < len(segments) - 1:
                if type(segments[i + 1]) is LineSegment:
                    local_points.append((seg.p2[0], seg.p2[1]))
            else:
                local_points.append((seg.p2[0], seg.p2[1]))
        else:
            center, radius = calc_arc_radius_center_from_3points(seg.p1, seg.midpoint, seg.p2)

            p0 = pseg.p1
            p4 = nseg.p2
            v1 = (np.array([p0[0], p0[1]]), np.array([seg.p1[0], seg.p1[1]]))
            v2 = (np.array([seg.p2[0], seg.p2[1]]), np.array([p4[0], p4[1]]))
            v1_ = v1[1] - v1[0]
            v2_ = v2[1] - v2[0]
            # Promote 2D vectors to 3D for stable cross in NumPy 2.0 and use z-component
            ed = np.cross([v1_[0], v1_[1], 0.0], [v2_[0], v2_[1], 0.0])[2]
            if ed < 0:
                local_points.append((seg.p1[0], seg.p1[1]))
            ip = intersection_point(v1, v2)
            local_points.append((ip[0], ip[1], radius))

    return local_points


def transform_2d_arc_segment_to_3d(arc2d: ArcSegment, place: Placement):
    from ada import ArcSegment

    # Lazy import to break a module-load cycle (vector_transforms ↔ curve_utils
    # via ada.geom) that otherwise surfaces when ada.api.* is the first entry
    # into the core/geom cluster — e.g. under the pyodide slim init.
    from ada.core.vector_transforms import transform_3x3

    arc_points = [arc2d.p1, arc2d.p2, arc2d.midpoint, arc2d.center, arc2d.intersection]
    r = place.transform_local_points_back_to_global(np.asarray(arc_points))
    sn, en = transform_3x3(place.rot_matrix, np.array([arc2d.s_normal, arc2d.e_normal]))
    return ArcSegment(r[0], r[1], r[2], arc2d.radius, r[3], r[4], sn, en)


def segments_to_indexed_lists(segments: list[LineSegment | ArcSegment]):
    from ada import ArcSegment

    final_point_list = []
    seg_index = []
    for i, seg in enumerate(segments):
        si = []
        if i == 0:
            final_point_list.append(seg.p1)

        if i == len(segments) - 1:
            si += [len(final_point_list)]
            if type(seg) is ArcSegment:
                final_point_list[-1] = seg.p1
                final_point_list.append(seg.midpoint)
                si += [len(final_point_list)]

            if len(segments) == i + 1:
                si += [1]
            else:
                si += [len(final_point_list)]
            seg_index.append(si)
        else:
            si += [len(final_point_list)]
            if type(seg) is ArcSegment:
                final_point_list[-1] = seg.p1
                final_point_list.append(seg.midpoint)
                si += [len(final_point_list)]

            final_point_list.append(seg.p2)
            if len(segments) == i + 1:
                si += [1]
            else:
                si += [len(final_point_list)]
            seg_index.append(si)
    return final_point_list, seg_index


def calc_arc_radius_center_from_3points(start, midpoint, end):
    """

    Source:

        http://paulbourke.net/geometry/circlesphere/

    :param start:
    :param midpoint:
    :param end:
    :return: Center, Radius
    """
    p1 = np.array(start[:2])
    p2 = np.array(midpoint[:2])
    p3 = np.array(end[:2])

    x1, y1 = p1
    x2, y2 = p2
    x3, y3 = p3

    ma = (y2 - y1) / (x2 - x1)
    mb = (y3 - y2) / (x3 - x2)

    x = (ma * mb * (y1 - y3) + mb * (x1 + x2) - ma * (x2 + x3)) / (2 * (mb - ma))
    yda = -(1 / ma) * (x - (x1 + x2) / 2) + (y1 + y2) / 2

    center = np.array([x, yda])
    radius = roundoff(vector_length_2d(p1 - center))

    return center, radius


def intersect_line_circle(line, center, radius, tol=1e-1):
    """

    Source:

        http://paulbourke.net/geometry/circlesphere/

        # Working with threshold value for real parts
        https://stackoverflow.com/a/28084225/8053631
    """

    x1, y1 = line[0][:2]
    x2, y2 = line[1][:2]
    x3, y3 = center[:2]
    z1, z2, z3 = 0, 0, 0

    a = (x2 - x1) ** 2 + (y2 - y1) ** 2 + (z2 - z1) ** 2
    b = 2 * ((x2 - x1) * (x1 - x3) + (y2 - y1) * (y1 - y3) + (z2 - z1) * (z1 - z3))
    c = x3**2 + y3**2 + z3**2 + x1**2 + y1**2 + z1**2 - 2 * (x3 * x1 + y3 * y1 + z3 * z1) - radius**2

    ev = b * b - 4 * a * c

    coeff = [a, b, c]

    r = np.roots(coeff)
    res = r.real[abs(r.imag) < 1e-5]
    p1 = np.array(line[0])
    p2 = np.array(line[1])
    vec = p2 - p1
    p = []

    # It's not necessarily practical to use a 1mm point tolerance for this. Will increase tol to 3mm for now
    if tol == 1:
        tol = 5

    if ev < 0.0 and abs(ev) > tol:
        raise ValueError(f'Line "{line}" does not intersect sphere ({center=}, {radius=}) {abs(ev)=}>{tol=}')
    elif ev > 0.0 and abs(ev) > tol:
        raise ValueError(f'Line "{line}" intersects sphere ({center=}, {radius=}) at multiple points {abs(ev)=}>{tol=}')

    if len(res) < 2:
        raise ValueError(
            f'Line "{line}" yielded only {len(res)} real intersection root(s) with sphere '
            f"({center=}, {radius=}); cannot compute midpoint."
        )

    for pa, pb in zip(p1 + res[1] * vec, p1 + res[1] * vec):
        p.append(roundoff((pa + pb) / 2, 5))

    return p


def calc_2darc_start_end_from_lines_radius(p1, p2, p3, radius, tol=1e-1) -> ArcSegment:
    """
    From intersecting lines and a given radius return the arc start, end, center of radius and a point on the arc

    Source:

        http://paulbourke.net/geometry/circlesphere/
        https://math.stackexchange.com/questions/797828/calculate-center-of-circle-tangent-to-two-lines-in-space

    """
    from ada import ArcSegment

    # Lazy import to break the vector_transforms ↔ curve_utils module-load
    # cycle (see transform_2d_arc_segment_to_3d).
    from ada.core.vector_transforms import linear_2dtransform_rotate

    points = np.array([p1, p2, p3])

    if len(points.shape) > 1 and points.shape[1] == 3:
        raise NotImplementedError("3D not implemented yet")

    p1, p2, p3 = points

    v1 = unit_vector(p2 - p1)
    v2 = unit_vector(p2 - p3)

    alpha = angle_between(v1, v2)
    s = radius / np.sin(alpha / 2)
    # NumPy 2.0 deprecates cross for 2D vectors. Promote to 3D and use z-component for orientation.
    if v1.shape[-1] == 2 and v2.shape[-1] == 2:
        dir_eval = np.cross([v1[0], v1[1], 0.0], [v2[0], v2[1], 0.0])[2]
    else:
        dir_eval = np.cross(v1, v2)
        # If result is a vector (3D), use its z-component for 2D orientation checks
        if isinstance(dir_eval, np.ndarray):
            dir_eval = dir_eval[-1]
    if dir_eval < 0:
        theta = -alpha / 2
    else:
        theta = alpha / 2
    A = p2 - v1 * s

    if radius < 0:
        center = p2
        start = p2 + v1 * radius
        end = p2 + v2 * radius

        vc1 = np.array([center[0], center[1], 0.0]) - np.array([start[0], start[1], 0.0])
        vc2 = np.array([center[0], center[1], 0.0]) - np.array([end[0], end[1], 0.0])

        arbp = angle_between(vc2, vc1)

        if dir_eval < 0:
            gamma = -arbp / 2
        else:
            gamma = arbp / 2

    else:
        center = linear_2dtransform_rotate(p2, A, np.rad2deg(theta))
        start = intersect_line_circle((p1, p2), center, radius, tol=tol)
        end = intersect_line_circle((p3, p2), center, radius, tol=tol)

        vc1 = np.array([start[0], start[1], 0.0]) - np.array([center[0], center[1], 0.0])
        vc2 = np.array([end[0], end[1], 0.0]) - np.array([center[0], center[1], 0.0])

        arbp = angle_between(vc1, vc2)

        if dir_eval < 0:
            gamma = arbp / 2
        else:
            gamma = -arbp / 2

    midp = linear_2dtransform_rotate(center, start, np.rad2deg(gamma))

    return ArcSegment(start, end, midp, radius, center, p2, v1, v2)


def arc_circle(seg: ArcSegment) -> tuple[float, float, float, float] | None:
    """``(x, y, r, sweep)`` of a 2D arc segment, from its two ends and midpoint: its circle, and the angle it
    turns through, positive counter-clockwise. None for an arc whose three points are in line."""
    (ax, ay), (mx, my), (bx, by) = ((float(p[0]), float(p[1])) for p in (seg.p1, seg.midpoint, seg.p2))
    # relative to the first end, so an arc far from the origin keeps its digits
    ux, uy, vx, vy = mx - ax, my - ay, bx - ax, by - ay
    d = 2.0 * (ux * vy - uy * vx)
    u2, v2 = ux * ux + uy * uy, vx * vx + vy * vy
    if abs(d) <= 1e-14 * max(u2, v2):
        return None
    cx, cy = (vy * u2 - uy * v2) / d, (ux * v2 - vx * u2) / d
    start, end = math.atan2(-cy, -cx), math.atan2(vy - cy, vx - cx)
    way = 1.0 if d > 0 else -1.0
    sweep = way * ((way * (end - start)) % (2 * math.pi))
    return ax + cx, ay + cy, math.hypot(cx, cy), sweep


def area_and_centroid_of_segments(segments) -> tuple[float, tuple[float, float] | None]:
    """The area a closed loop of 2D line and arc segments encloses, and its centroid (None without an area)."""
    x0, y0 = float(segments[0].p1[0]), float(segments[0].p1[1])
    area = mx = my = 0.0
    for seg in segments:
        ax, ay, bx, by = (float(seg.p1[0]) - x0, float(seg.p1[1]) - y0, float(seg.p2[0]) - x0, float(seg.p2[1]) - y0)
        part = 0.5 * (ax * by - bx * ay)  # the triangle the chord makes with the first point
        area, mx, my = area + part, mx + part * (ax + bx) / 3, my + part * (ay + by) / 3
        circle = arc_circle(seg) if getattr(seg, "midpoint", None) is not None else None
        if circle is None:
            continue
        cx, cy, r, sweep = circle
        half = 0.5 * abs(sweep)
        between = 0.5 * r * r * (2 * half - math.sin(2 * half))  # what lies between the arc and its chord
        if between <= 0.0:
            continue
        reach = (2.0 / 3.0) * r**3 * math.sin(half) ** 3 / between
        mid = math.atan2(ay + y0 - cy, ax + x0 - cx) + 0.5 * sweep
        part = math.copysign(between, sweep)
        area += part
        mx += part * (cx - x0 + reach * math.cos(mid))
        my += part * (cy - y0 + reach * math.sin(mid))
    if area == 0.0:
        return 0.0, None
    return abs(area), (x0 + mx / area, y0 + my / area)


def build_polycurve(
    local_points2d: list[tuple], tol=POINT_TOLERANCE, debug=False, debug_name=None, is_closed=True
) -> list[LineSegment | ArcSegment]:
    if len(local_points2d) == 2:
        from ada.api.curves import LineSegment

        return [LineSegment(p1=local_points2d[0], p2=local_points2d[1])]

    given_tol = tol
    n_given = len(local_points2d)
    local_points2d = _merge_repeated_points(
        local_points2d, is_closed, atol=_degenerate_edge_length(local_points2d, tol)
    )
    if is_closed and n_given >= 3 and len(local_points2d) < 3:
        raise ValueError(
            f"The closed curve has {len(local_points2d)} distinct point(s) of the {n_given} given: "
            "the outline has no area to build."
        )
    tol = _feature_tolerance(local_points2d, tol, is_closed)
    segc = SegCreator(
        local_points2d, tol=tol, debug=debug, debug_name=debug_name or "PolyCurveDebugging", is_closed=is_closed
    )
    segments = segc.build()
    if (
        is_closed
        and len(local_points2d) >= 3
        and len(segments) < 3
        and not any(s.__class__.__name__ == "ArcSegment" for s in segments)
    ):
        raise ValueError(
            f"The closed curve collapsed to {len(segments)} straight segment(s) from {len(local_points2d)} "
            f"distinct points (point tolerance {given_tol}, {tol} used): the outline has no area to build."
        )
    return segments


#: An edge shorter than this fraction of the outline's bounding-box diagonal is a repeated point (float noise
#: of a vertex written twice), not geometry: 3 µm on a 300 mm section, 0.1 mm on a 10 m plate.
DEGENERATE_EDGE_REL = 1e-5

#: When an outline has real edges shorter than the point tolerance, the tolerance used is this fraction of
#: its shortest edge, so every edge survives and the corners still snap where they should.
SHORT_EDGE_TOL_FRACTION = 0.1

#: An edge must be longer than this many point tolerances to be built at the given tolerance; one at or
#: just over the tolerance is a real edge the tolerance would merge away.
SHORT_EDGE_TOL_MARGIN = 2.0


def _clear_of_tolerance(edge_length: float, tol: float) -> bool:
    """Whether an edge is so long that its two ends are never taken for one point."""
    return edge_length > SHORT_EDGE_TOL_MARGIN * tol


def is_plain_polygon(points: list[tuple], tol: float = POINT_TOLERANCE) -> bool:
    """Whether :func:`build_polycurve` is certain to make of the closed outline ``points`` one line from each to the
    next, and nothing else: three or more corners without a radius, and no edge short enough to be merged away or to
    need a finer tolerance. False for a coordinate that is no finite number."""
    if len(points) < 3 or any(len(p) != 2 for p in points):
        return False
    return all(
        _clear_of_tolerance(length, tol) and length < math.inf
        for length in map(math.dist, points, [*points[1:], points[0]])
    )


def _bbox_diagonal(points: list[tuple]) -> float:
    xy = np.asarray([p[:2] for p in points], dtype=float)
    if len(xy) == 0:
        return 0.0
    return float(np.linalg.norm(xy.max(axis=0) - xy.min(axis=0)))


def _degenerate_edge_length(points: list[tuple], tol: float) -> float:
    """How short an edge must be to be a repeated point rather than geometry: a size-relative sliver
    (:data:`DEGENERATE_EDGE_REL` of the bounding-box diagonal), never more than ``tol``, never under 1e-9."""
    return min(tol, max(1e-9, DEGENERATE_EDGE_REL * _bbox_diagonal(points)))


def _feature_tolerance(points: list[tuple], tol: float, is_closed: bool) -> float:
    """The point tolerance ``points`` can be built with without losing any of its edges.

    ``tol`` (1 mm by default) is the distance under which the segment builder treats two points as one and
    drops the edge between them. That is right for noise, and wrong for a real edge: a 0.5 mm chamfer on a
    12 mm plate strip, or a whole profile a millimetre across, lost its short edges, leaving a gap OCC could
    not make a face of, or a curve with no area at all. Repeated points are merged before this is asked
    (:func:`_degenerate_edge_length`), so every edge left is real: where the shortest of them is under
    ``tol``, the tolerance becomes :data:`SHORT_EDGE_TOL_FRACTION` of it. An outline whose edges are all
    longer than :data:`SHORT_EDGE_TOL_MARGIN` x ``tol`` is built exactly as before."""
    n = len(points)
    if n < 2:
        return tol
    xy = np.asarray([p[:2] for p in points], dtype=float)
    edges = np.diff(xy, axis=0)
    if is_closed:
        edges = np.vstack([edges, xy[0] - xy[-1]])
    shortest = float(np.min(np.linalg.norm(edges, axis=1)))
    # Points are "equal" within ``tol`` per coordinate plus a relative slack (``np.allclose``), so an edge
    # exactly ``tol`` long -- the 1 mm side of a 1 x 61 mm flat bar at the default 1 mm -- merged its two
    # ends and the outline collapsed to a line. Only an edge clear of that keeps ``tol``.
    if _clear_of_tolerance(shortest, tol):
        return tol
    return max(shortest * SHORT_EDGE_TOL_FRACTION, 1e-12)


def _merge_repeated_points(points: list[tuple], is_closed: bool, atol: float = 1e-9) -> list[tuple]:
    """``points`` with a vertex written twice in a row (or the last equal to the first, on a closed curve)
    reduced to one, keeping the larger fillet radius. The zero-length edge between the two cannot be
    normalised by the corner builder."""
    out: list[tuple] = []
    for p in points:
        if out and np.linalg.norm(np.asarray(p[:2], dtype=float) - np.asarray(out[-1][:2], dtype=float)) <= atol:
            if len(p) == 3 and (len(out[-1]) < 3 or abs(p[2]) > abs(out[-1][2])):
                out[-1] = p
            continue
        out.append(p)
    if is_closed and len(out) > 1:
        first, last = out[0], out[-1]
        if np.linalg.norm(np.asarray(first[:2], dtype=float) - np.asarray(last[:2], dtype=float)) <= atol:
            if len(last) == 3 and (len(first) < 3 or abs(last[2]) > abs(first[2])):
                out[0] = last
            out.pop()
    return out


def s_curve(ramp_up_t, ramp_down_t, magnitude, sustained_time=0.0):
    """
    A function created to

    :param ramp_up_t:
    :param ramp_down_t:
    :param magnitude:
    :param sustained_time:
    :return: tuple of X and Y lists describing a S-Curved ramp up and ramp down.
    """
    from .curve_fitting_utils import bezier

    yp = np.array([0.0, 0.1, 1.0, 1.0]) * magnitude
    if ramp_up_t is not None:
        xp1 = np.array([0.0, ramp_up_t / 2, ramp_up_t / 2, ramp_up_t])
        x1, y1 = bezier(list(zip(xp1, yp))).T
        if sustained_time > 0.0:
            delta_x = x1[-1] - x1[-2]
            x0_ = x1[-1] + delta_x
            x1_ = x1[-1] + sustained_time
            y = y1[-1]
            add_x = np.linspace(x0_, x1_, 50, endpoint=True)
            add_y = [y for r in add_x]
            x1 = np.append(x1, add_x)
            y1 = np.append(y1, add_y)
    else:
        x1, y1 = None, None

    if ramp_down_t is not None:
        xp2 = np.array([0, ramp_down_t / 2, ramp_down_t / 2, ramp_down_t])
        x2, y2 = bezier(list(zip(xp2, yp))).T
    else:
        x2, y2 = None, None

    if ramp_down_t is None and ramp_up_t is not None:
        total_curve = x1, x2
    elif ramp_down_t is not None and ramp_up_t is None:
        total_curve = x2, y2[::-1]
    else:
        total_curve = np.append(x1, x2[1:] + x1[-1]), np.append(y1, y2[::-1][1:])

    return total_curve


def line_segments3d_from_points3d(points: list[Point | Iterable]) -> list[LineSegment]:
    from ada.api.curves import LineSegment

    if not isinstance(points[0], Point):
        points = [Point(*p) for p in points]

    prelim_segments: list[LineSegment] = []
    for p1, p2 in zip(points[:-1], points[1:]):
        straight_seg = LineSegment(p1, p2)

        if straight_seg.length == 0.0:
            logger.info("skipping zero length segment")
            continue

        prelim_segments.append(straight_seg)
    return prelim_segments


#: sin of the largest turn (about 0.5 degrees) a plain point may make and still count as straight.
_NEAR_STRAIGHT_SIN = 1e-2


def _off_line(a, p, b) -> float:
    """Distance from ``p`` to the line through ``a`` and ``b``."""
    ab = b - a
    return float(np.linalg.norm(np.cross(p - a, ab)) / np.linalg.norm(ab))


def _without_collinear_points(points, radius_dict: dict, tol: float = 1e-9, len_tol: float = 1e-3):
    """``points`` without the interior points the path runs straight on through, and ``radius_dict``
    re-keyed to the surviving indices.

    A point with a radius is a corner and stays. One without, between two filleted corners, used to
    derail the corner loop in `segments3d_from_points3d`: it joins the legs either side of it as a
    parallel pair, and the NEXT corner is then built from the leg before the point instead of the leg
    after it, so the second bend lands a whole leg early (a U with two R74 bends and a point on the
    run between them swept 390,779 mm3 against 440,146 without the point).

    A point only nearly on the line (a turn under ~0.5 degrees, and no further than ``len_tol`` off the
    line through its neighbours) is the same hand-placed straight run and derails the loop the same way.
    """
    pts = [np.asarray(p, dtype=float) for p in points]
    keep = [0]
    for i in range(1, len(pts) - 1):
        if i in radius_dict:
            keep.append(i)
            continue
        a = pts[i] - pts[keep[-1]]
        b = pts[i + 1] - pts[i]
        la, lb = np.linalg.norm(a), np.linalg.norm(b)
        if la < tol or lb < tol:
            keep.append(i)
            continue
        sin_turn = float(np.linalg.norm(np.cross(a, b))) / (la * lb)
        near = sin_turn < _NEAR_STRAIGHT_SIN and _off_line(pts[keep[-1]], pts[i], pts[i + 1]) < len_tol
        if float(np.dot(a, b)) > 0.0 and (sin_turn < tol or near):
            continue
        keep.append(i)
    keep.append(len(pts) - 1)
    if len(keep) == len(pts):
        return points, radius_dict
    return [points[i] for i in keep], {new: radius_dict[old] for new, old in enumerate(keep) if old in radius_dict}


def segments3d_from_points3d(
    points: list[Point | Iterable], radius=None, radius_dict=None, angle_tol=1e-1, len_tol=1e-3
) -> list[LineSegment | ArcSegment]:
    """The straight legs between ``points``, with a fillet at each corner: of ``radius`` at all of them, or as
    ``radius_dict`` gives by the index of the point.

    A point the path runs straight on through is left out. Where the path turns by less than ``angle_tol`` (radians)
    the two legs meet without a fillet.
    """
    from ada.api.curves import ArcSegment, LineSegment

    if isinstance(radius_dict, dict) and radius_dict:
        points, radius_dict = _without_collinear_points(points, radius_dict, len_tol=len_tol)
    elif radius_dict is None and radius is not None:
        points, _ = _without_collinear_points(points, {}, len_tol=len_tol)

    prelim_segments = line_segments3d_from_points3d(points)

    if len(prelim_segments) == 1:
        return prelim_segments

    if radius_dict is not None and len(radius_dict) == 0 and radius is None:
        return prelim_segments

    prelim_segments_zip = list(zip(prelim_segments[:-1], prelim_segments[1:]))
    segments = []
    for i, (seg1, seg2) in enumerate(prelim_segments_zip):
        seg1: LineSegment
        seg2: LineSegment
        prev_seg = segments[-1] if len(segments) > 0 else None

        if seg1.length < len_tol or seg2.length == len_tol:
            logger.error(f'Segment Length is below point tolerance "{len_tol}". Skipping')
            continue

        if prev_seg is not None and isinstance(prev_seg, LineSegment):
            if seg1.direction.is_parallel(prev_seg.direction) and seg1.p2.is_equal(prev_seg.p2):
                new_dir = Direction(seg1.p2 - prev_seg.p1)
                if new_dir.is_parallel(prev_seg.direction):
                    seg1.p1 = prev_seg.p1.copy()

        if seg1.direction.is_parallel(seg2.direction, angle_tol):
            # No fillet. The leg after the point is a segment of its own, which the next corner is made from
            if prev_seg is None or not prev_seg.p2.is_equal(seg1.p2):
                segments.append(LineSegment(seg1.p1.copy(), seg1.p2.copy()))
            segments.append(LineSegment(seg2.p1.copy(), seg2.p2.copy()))
            continue

        if not seg1.p2.is_equal(seg2.p1):
            logger.error("No shared point found")

        arc_end = seg2.p2
        if i != 0 and len(segments) > 0:
            arc_start = prev_seg.p1
            arc_intersection = prev_seg.p2
        else:
            arc_start = seg1.p1
            arc_intersection = seg1.p2

        if isinstance(radius_dict, dict):
            r = radius_dict.get(i + 1, min(seg1.length, seg2.length) / 3)
        elif isinstance(radius, (int, float)):
            r = radius
        else:
            raise ValueError(f"Radius must be a float, int, or dict. Got {type(radius)}")

        # Build the corner fillet. A fixed radius too large for a short leg makes the
        # fillet degenerate: make_arc_segment returns an arc with midpoint=None (which
        # crashes the ArcSegment copy below) or raises. Only in that case do we shrink
        # the radius for THIS corner until it fits — normal corners (where a large
        # radius legitimately merges neighbouring arcs) build on the first try and are
        # left exactly as before.
        new_seg1 = arc = new_seg2 = None
        r_try = r
        # The largest radius the legs can take: a fillet's tangent length is r / tan(phi / 2), phi the
        # angle between the legs, and a leg that ends the path (or the previous arc) is all its own,
        # one shared with the next corner half. A radius that fills its legs exactly -- a bend whose
        # arc runs end to end, as the source system often draws one -- fails to build (no straight
        # left), and halving it then drew a bend of half the radius with straight legs.
        v1 = np.asarray(arc_start, dtype=float) - np.asarray(arc_intersection, dtype=float)
        v2 = np.asarray(arc_end, dtype=float) - np.asarray(arc_intersection, dtype=float)
        n1, n2 = float(np.linalg.norm(v1)), float(np.linalg.norm(v2))
        r_fit = None
        if n1 > 0 and n2 > 0:
            phi = float(np.arccos(np.clip(np.dot(v1, v2) / (n1 * n2), -1.0, 1.0)))
            last = i == len(prelim_segments_zip) - 1
            avail = min(n1, n2 if last else n2 / 2)
            if 0 < phi < np.pi and avail > 2 * len_tol:
                # leave a straight a little above the point tolerance: one shorter fails to build
                r_fit = (avail - 2 * len_tol) * np.tan(phi / 2)
        fitted = False
        for _attempt in range(12):
            try:
                built = make_arc_segment(arc_start, arc_intersection, arc_end, r_try)
            except (ValueError, VectorNormalizeError) as e:
                points = [arc_start.tolist(), arc_intersection.tolist(), arc_end.tolist()]
                logger.error(f"Arc build failed for points: {points} radius {r_try}. Error: {e}")
                built = None
            if built is not None and len(built) == 3 and getattr(built[1], "midpoint", None) is not None:
                new_seg1, arc, new_seg2 = built
                break
            if not fitted and r_fit is not None and r_fit < r_try:
                r_try, fitted = r_fit, True  # the largest radius the legs can take, before anything smaller
                continue
            r_try *= 0.5  # radius overruns this corner; retry with a tighter fillet
        if arc is None:
            logger.error(f"Could not fit a fillet at {arc_intersection.tolist()}; skipping corner")
            continue

        if i == 0 or len(segments) == 0:
            segments.append(LineSegment(new_seg1.p1.copy(), new_seg1.p2.copy()))
        else:
            if len(segments) == 0:
                continue
            nlen = vector_length(new_seg1.p2 - prev_seg.p1)
            if nlen < len_tol:
                # The new arc starts at the same point as the previous segment. Remove the previous segment
                segments.pop(-1)
            else:
                prev_seg.p2 = new_seg1.p2

        segments.append(
            ArcSegment(
                arc.p1.copy(),
                arc.p2.copy(),
                midpoint=arc.midpoint.copy(),
                center=arc.center.copy() if arc.center is not None else None,
                intersection=arc.intersection.copy() if arc.intersection is not None else None,
                radius=arc.radius,
                s_normal=arc.s_normal.copy(),
                e_normal=arc.e_normal.copy(),
            )
        )

        segments.append(LineSegment(new_seg2.p1.copy(), new_seg2.p2.copy()))

    if radius_dict is not None and len(radius_dict) == len(
        points
    ):  # There should be arcs in each original point position.
        # Therefore looping over all points, there should be no line ends in point positions
        segment_map = defaultdict(list)
        for i, p in enumerate(points[:-1]):
            for j, seg in enumerate(segments):
                if isinstance(seg, LineSegment):
                    if seg.p1.is_equal(p):  # this end should be replaced with an arc
                        segment_map[tuple(p.tolist())].append((seg, "p1", i, j))
                    elif seg.p2.is_equal(p):  # this end should be replaced with an arc
                        segment_map[tuple(p.tolist())].append((seg, "p2", i, j))
        segments_copy = segments.copy()
        for p, segment_list in segment_map.items():
            # todo: place an arc at this position and trim the neighboring Line segments
            unique_segments = set([s[0] for s in segment_list])
            if len(unique_segments) != 2:
                logger.warning(f"Unable to place arc at {p}. Unique segments: {unique_segments}")
                continue
            (seg1, side1, idx1, jdx1), (seg2, side2, idx2, jdx2) = segment_list

            if side1 == "p1":
                arc_end = seg1.p2
            else:
                arc_start = seg1.p1

            if side2 == "p1":
                arc_end = seg2.p2
            else:
                arc_start = seg2.p1

            if idx1 != idx2:
                logger.warning(f"Unable to place arc at {p}. Segments {seg1} and {seg2} are not adjacent")
                continue

            idx = idx1
            if isinstance(radius_dict, dict):
                r = radius_dict.get(idx + 1, min(seg1.length, seg2.length) / 3)
            elif isinstance(radius, (int, float)):
                r = radius
            else:
                raise ValueError(f"Radius must be a float, int, or dict. Got {type(radius)}")

            new_seg1, arc, new_seg2 = make_arc_segment(arc_start, p, arc_end, r)

            if side2 == "p1":
                segments_copy[jdx2].p1 = new_seg2.p1
                segments_copy[jdx1].p2 = new_seg1.p2
            else:
                segments_copy[jdx2].p2 = new_seg1.p2
                segments_copy[jdx1].p1 = new_seg2.p1

            segments_copy.insert(
                jdx2 + 1,
                ArcSegment(
                    arc.p1.copy(),
                    arc.p2.copy(),
                    midpoint=arc.midpoint.copy(),
                    center=arc.center.copy() if arc.center is not None else None,
                    intersection=arc.intersection.copy() if arc.intersection is not None else None,
                    radius=arc.radius,
                    s_normal=arc.s_normal.copy(),
                    e_normal=arc.e_normal.copy(),
                ),
            )
            segments = segments_copy

    return segments


def calc_center_from_start_end_radius(p1, p2, radius, rot_axis=None) -> tuple[Point, Point]:
    """The two centres of the circles of ``radius`` through ``p1`` and ``p2``, in the plane across ``rot_axis``.

    An arc of less than half a turn from ``p1`` to ``p2`` runs right-handed about ``rot_axis`` around the
    first centre, and left-handed around the second. Without a ``rot_axis`` the centres are looked for along
    the perpendicular of the two points in the XY plane.

    Raises ValueError when there is no such circle: the points coincide, they are further apart than the
    diameter, the line between them is not across ``rot_axis``, or it is along Z and there is no ``rot_axis``.
    """
    p1 = Point(p1)
    p2 = Point(p2)

    direction = np.asarray(p2 - p1, dtype=float)
    d = float(np.linalg.norm(direction))
    if d == 0.0:
        raise ValueError(f"No arc from {p1} to {p2}: the points coincide.")
    # Half a turn is the largest distance: allow for the rounding of the points, nothing more
    if d > 2 * radius * (1 + 1e-9):
        raise ValueError(
            f"The distance between the points is too large to fit a circle of the given radius: they are {d:g} "
            f"apart, and the diameter is {2 * radius:g}."
        )

    midpoint = (p1 + p2) / 2

    if rot_axis is None:
        perp_direction = np.array([-direction[1], direction[0], 0.0])
        if float(np.linalg.norm(perp_direction)) <= 1e-9 * d:
            raise ValueError(
                f"The line from {p1} to {p2} is along Z, so the XY plane does not give the side the centre is on: "
                "give the rot_axis the arc runs about."
            )
    else:
        axis = np.asarray(rot_axis, dtype=float)
        axis = axis / np.linalg.norm(axis)
        along = float(direction @ axis)
        if abs(along) > 1e-4 * d:
            raise ValueError(
                f"No arc about the axis {tuple(float(c) for c in axis)} goes from {p1} to {p2}: the line between "
                f"the points is not across the axis (they are {abs(along):g} apart along it)."
            )
        perp_direction = np.cross(axis, direction)
    perp_direction = perp_direction / np.linalg.norm(perp_direction)

    # Distance from midpoint to the circle center
    center_distance = np.sqrt(max(radius**2 - (d / 2) ** 2, 0.0))

    # The center could be in two possible directions (on the perpendicular bisector)
    center1 = midpoint + perp_direction * center_distance
    center2 = midpoint - perp_direction * center_distance

    return Point(center1), Point(center2)


def calc_center_from_three_points(p1, point_on, p2) -> tuple[Point, float, Direction, float]:
    """The arc from ``p1`` through ``point_on`` to ``p2``: its centre, its radius, the axis it runs right-handed
    about, and its angle (radians). Raises ValueError when the points are on one line."""
    a, b, c = (np.asarray(p, dtype=float) for p in (p1, point_on, p2))
    u, v = b - a, c - a
    n = np.cross(u, v)
    n2 = float(n @ n)
    if n2 <= (1e-9 * float(np.linalg.norm(u)) * float(np.linalg.norm(v))) ** 2:
        raise ValueError(f"Curve is not valid: {p1}, {point_on} and {p2} are on one line, so no arc goes through them.")
    from_a = (float(u @ u) * np.cross(v, n) + float(v @ v) * np.cross(n, u)) / (2 * n2)
    axis = n / np.sqrt(n2)
    end = v - from_a
    angle = np.arctan2(float(np.cross(-from_a, end) @ axis), float(-from_a @ end)) % (2 * np.pi)
    return Point(a + from_a), float(np.linalg.norm(from_a)), Direction(*axis), float(angle)


def calculate_angle(p1, p2, radius) -> float:
    # Calculate the distance between p1 and p2
    d = np.linalg.norm(np.array(p2) - np.array(p1))

    if d > 2 * radius * (1 + 1e-9):
        raise ValueError("The distance between the points is too large to fit a circle of the given radius.")

    # Using the law of cosines to calculate the angle
    cos_theta = (2 * radius**2 - d**2) / (2 * radius**2)
    return np.arccos(max(cos_theta, -1.0))  # Resulting angle in radians
