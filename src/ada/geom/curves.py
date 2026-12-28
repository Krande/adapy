from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Iterable, Union

import numpy as np

from ada.core.curve_utils import calc_arc_radius_center_from_3points
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

if TYPE_CHECKING:
    from ada.geom.surfaces import SURFACE_GEOM_TYPES

CURVE_GEOM_TYPES = Union[
    "Line",
    "ArcLine",
    "Circle",
    "Ellipse",
    "Parabola",
    "Hyperbola",
    "BSplineCurveWithKnots",
    "RationalBSplineCurveWithKnots",
    "IndexedPolyCurve",
    "PolyLine",
    "TrimmedCurve",
    "CompositeCurve",
    "Clothoid",
    "CosineSpiral",
    "CurveSegment",
    "GradientCurve",
    "SegmentedReferenceCurve",
    "PCurve",
    "SurfaceCurve",
    "PointOnCurve",
    "OffsetCurve3D",
    "GeometricCurveSet",
]


@dataclass(slots=True)
class Line:
    """
    IFC4x3 https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcLine.htm
    STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_line.html
    """

    pnt: Point | Iterable
    dir: Direction | Iterable

    def __post_init__(self):
        if not isinstance(self.pnt, Point) and isinstance(self.pnt, Iterable):
            self.pnt = Point(*self.pnt)
        if not isinstance(self.dir, Direction) and isinstance(self.dir, Iterable):
            self.dir = Direction(*self.dir)


@dataclass(slots=True)
class ArcLine:
    """
    IFC4x3 https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcArcIndex.htm

    """

    start: Point | Iterable
    midpoint: Point | Iterable
    end: Point | Iterable

    def __post_init__(self):
        if not isinstance(self.start, Point) and isinstance(self.start, Iterable):
            self.start = Point(*self.start)
        if not isinstance(self.midpoint, Point) and isinstance(self.midpoint, Iterable):
            self.midpoint = Point(*self.midpoint)
        if not isinstance(self.end, Point) and isinstance(self.end, Iterable):
            self.end = Point(*self.end)

        dim = self.start.dim
        if dim != self.end.dim or dim != self.midpoint.dim:
            raise ValueError("Start and end points must have the same dimension")

    @property
    def dim(self):
        return self.start.dim

    def __iter__(self):
        return iter((self.start, self.midpoint, self.end))


@dataclass(slots=True)
class PolyLine:
    points: list[Point]


@dataclass(slots=True)
class TrimmedCurve:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcTrimmedCurve.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_trimmed_curve.html)

    A bounded segment of an (unbounded) basis curve — line / circle / ellipse. Each trim is
    either a Cartesian ``Point`` lying on the curve or a parameter value (float);
    ``master_representation`` records which the producer considered authoritative
    ("PARAMETER", "CARTESIAN" or "UNSPECIFIED").
    """

    basis_curve: "Line | Circle | Ellipse | BSplineCurveWithKnots"
    trim1: "Point | float"
    trim2: "Point | float"
    sense_agreement: bool = True
    master_representation: str = "PARAMETER"


@dataclass(slots=True)
class CompositeCurveSegment:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCompositeCurveSegment.htm)

    One segment of a CompositeCurve, wrapping a bounded parent curve.
    """

    parent_curve: "CURVE_GEOM_TYPES"
    same_sense: bool = True
    transition: str = "CONTINUOUS"


def _sample_circle_arc(circle, t1, t2, sense_agreement, n: int = 24) -> list[tuple[float, float]]:
    """Sample a 2D arc of ``circle`` between cartesian trims ``t1``/``t2`` (full ring if either is None).

    Natural parametrization is CCW about the placement axis with x = ``ref_direction``; ``sense_agreement``
    False sweeps CW instead. Used by :meth:`CompositeCurve.to_points2d` for the rare arc-in-composite."""
    center = np.asarray(circle.position.location, dtype=float)[:2]
    ref = np.asarray(circle.position.ref_direction, dtype=float)[:2]
    rn = np.linalg.norm(ref)
    xdir = ref / rn if rn else np.array([1.0, 0.0])
    ydir = np.array([-xdir[1], xdir[0]])  # +90deg (CCW natural direction of an IfcCircle)
    r = float(circle.radius)

    def _ang(p):
        d = np.asarray(p, dtype=float)[:2] - center
        return float(np.arctan2(float(d @ ydir), float(d @ xdir)))

    if t1 is None or t2 is None:
        a0, a1 = 0.0, 2.0 * np.pi
    else:
        a0, a1 = _ang(t1), _ang(t2)
        if sense_agreement:
            while a1 <= a0:
                a1 += 2.0 * np.pi
        else:
            while a1 >= a0:
                a1 -= 2.0 * np.pi
    out = []
    for a in np.linspace(a0, a1, n):
        p = center + r * np.cos(a) * xdir + r * np.sin(a) * ydir
        out.append((float(p[0]), float(p[1])))
    return out


@dataclass(slots=True)
class CompositeCurve:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCompositeCurve.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_composite_curve.html)

    A curve assembled from an ordered list of bounded parent-curve segments.
    """

    segments: list[CompositeCurveSegment]
    self_intersect: bool = False

    def to_points2d(self) -> list[tuple[float, float]]:
        """Ordered, de-duplicated 2D outline points — line endpoints, sampled arcs/B-splines.

        Lets a spline-bearing plate profile (an ``IfcCompositeCurve``, which ``IfcIndexedPolyCurve``
        can't carry) be read back as a point-based ``Plate`` outline. The IFC file itself stays
        analytic (the composite carries the real ``IfcBSplineCurveWithKnots``); only this reader-side
        outline samples the curve."""

        def _parent_points(c) -> list:
            if isinstance(c, PolyLine):
                return list(c.points)
            if isinstance(c, BSplineCurveWithKnots):
                return c.sample(max(16, int(c.degree) * 8))
            if isinstance(c, Edge):
                return [c.start, c.end]
            if isinstance(c, TrimmedCurve) and isinstance(c.basis_curve, BSplineCurveWithKnots):
                # Parameter-trimmed over the full knot span (how the writer wraps a spline segment).
                return c.basis_curve.sample(max(16, int(c.basis_curve.degree) * 8))
            if isinstance(c, TrimmedCurve) and isinstance(c.basis_curve, Circle):
                return _sample_circle_arc(c.basis_curve, c.trim1, c.trim2, c.sense_agreement)
            if isinstance(c, Circle):
                return _sample_circle_arc(c, None, None, True)
            raise NotImplementedError(f"CompositeCurve.to_points2d: unsupported parent curve {type(c).__name__}")

        pts: list[tuple[float, float]] = []
        for seg in self.segments:
            seq = _parent_points(seg.parent_curve)
            if not seg.same_sense:
                seq = list(reversed(seq))
            for p in seq:
                xy = (float(p[0]), float(p[1]))
                if not pts or abs(pts[-1][0] - xy[0]) > 1e-9 or abs(pts[-1][1] - xy[1]) > 1e-9:
                    pts.append(xy)
        if len(pts) > 2 and abs(pts[0][0] - pts[-1][0]) < 1e-9 and abs(pts[0][1] - pts[-1][1]) < 1e-9:
            pts.pop()  # drop the closing duplicate
        return pts


@dataclass(slots=True)
class Clothoid:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcClothoid.htm)

    Euler spiral — curvature varies linearly with arc length. Evaluated about its 2D placement
    (``location`` + unit ``ref_direction``): with A = ``clothoid_constant`` (signed) and the
    normalized Fresnel integrals C/S, x(u) = |A|*sqrt(pi)*C(u/(|A|*sqrt(pi))) and
    y(u) = sign(A)*|A|*sqrt(pi)*S(u/(|A|*sqrt(pi))). The sign of A selects the turning sense.
    """

    location: Iterable  # 2D placement origin (the clothoid's inflection point)
    ref_direction: Iterable  # 2D unit tangent at u=0
    clothoid_constant: float


@dataclass(slots=True)
class CosineSpiral:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4x3/HTML/lexical/IfcCosineSpiral.htm)

    A transition spiral whose curvature varies as a cosine of arc length. With A1 =
    ``cosine_term``, A0 = ``constant_term`` (optional) and L the length over which the cosine
    completes half a period (the containing CurveSegment's length), the heading angle is
    ``theta(s) = s/A0 + (L/(pi*A1))*sin(pi*s/L)`` and the curvature ``kappa(s) = 1/A0 +
    (1/A1)*cos(pi*s/L)``. Position is obtained by integrating ``(cos theta, sin theta)`` (no
    closed form) about the 2D placement (``location`` + unit ``ref_direction``).
    """

    location: Iterable  # 2D placement origin
    ref_direction: Iterable  # 2D unit tangent at s=0
    cosine_term: float  # A1 (required)
    constant_term: float | None = None  # A0 (optional)


@dataclass(slots=True)
class CurveSegment:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCurveSegment.htm)

    A ``parent_curve`` restricted to the arc-length range [segment_start, segment_start +
    segment_length] and positioned in the containing curve by a placement (``location`` + unit
    ``ref_direction``). Distinct from CompositeCurveSegment (no SameSense; carries its own
    placement + parametric range). segment_length may be negative (parameter decreases).

    ``location``/``ref_direction`` are 2D for the planar (horizontal/vertical) curves, but 3D for
    the cant segments of an IfcSegmentedReferenceCurve (IfcAxis2Placement3D) — the extra vertical
    component of ``location`` is the superelevation offset baked onto the base curve. Planar
    consumers slice ``location[:2]``, so the 3D form is backward-compatible.
    """

    transition: str
    location: Iterable  # placement origin (2D planar, 3D for cant segments)
    ref_direction: Iterable  # unit tangent at the segment start (2D planar, 3D for cant)
    segment_start: float
    segment_length: float
    parent_curve: CURVE_GEOM_TYPES


@dataclass(slots=True)
class GradientCurve:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcGradientCurve.htm)

    A 3D directrix composing a horizontal ``base_curve`` (a CompositeCurve in x,y over arc length s)
    with a vertical gradient given by ``segments`` mapping s -> height z.
    """

    base_curve: "CompositeCurve"
    segments: list["CurveSegment"]
    self_intersect: bool = False


@dataclass(slots=True)
class SegmentedReferenceCurve:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4x3/HTML/lexical/IfcSegmentedReferenceCurve.htm)

    A 3D curve defined in the linear parameter space of its ``base_curve`` (typically an
    IfcGradientCurve giving x,y,z along arc length). Its ``segments`` carry the cant
    (superelevation): each maps a parameter range of the base curve to a vertical offset applied
    perpendicular to the base curve axis, producing the rail reference curve. The horizontal
    (x,y) is that of the base curve unchanged; only the vertical (z) is displaced by the cant.
    """

    base_curve: "GradientCurve"
    segments: list["CurveSegment"]
    self_intersect: bool = False


@dataclass(slots=True)
class IndexedPolyCurve:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcIndexedPolyCurve.htm)
    STEP (not found direct equivalent, but can be represented by using 'B_SPLINE_CURVE' and 'POLYLINE' entities)
    """

    segments: list[Edge | ArcLine]
    self_intersect: bool = False

    def get_points(self):
        points = []
        for i, p in enumerate(self.segments):
            if i == 0:
                points.append(p.start.tolist())
                points.append(p.end.tolist())
            else:
                points.append(p.end.tolist())

        return points

    def get_unique_points_and_segment_indices(self) -> tuple[np.ndarray, list[list[int]]]:
        # Per-segment point sequence: Edge -> 2 pts (line), ArcLine -> 3 pts (arc). A B-spline can't be
        # indexed analytically here (IfcIndexedPolyCurve only has line/arc index), so it is sampled into
        # a polyline -> a single IfcLineIndex of k>2 points. The analytic path routes spline outlines to
        # an IfcCompositeCurve instead (see indexed_poly_curve_or_composite); this keeps every other
        # get_unique consumer (e.g. the streaming IFC writer) working with a faceted-but-valid spline.
        seg_point_lists = [
            (
                [tuple(p) for p in segment.sample(max(16, int(segment.degree) * 8))]
                if isinstance(segment, BSplineCurveWithKnots)
                else [tuple(p) for p in segment]
            )
            for segment in self.segments
        ]
        all_pts = [p for lst in seg_point_lists for p in lst]
        unique_pts, inv = np.unique(all_pts, axis=0, return_inverse=True)
        inv = np.asarray(inv).reshape(-1)  # np>=2 returns shape (n,1); flatten for indexing
        indices, cursor = [], 0
        for lst in seg_point_lists:
            indices.append([int(inv[cursor + j]) + 1 for j in range(len(lst))])
            cursor += len(lst)
        return unique_pts, indices

    def to_points2d(self):
        """The outline's CORNERS, in adapy's ``(x, y)`` / ``(x, y, radius)`` convention.

        One point per segment, taken at the segment's start -- which for a closed loop of N
        segments is N corners, each named exactly once. An ``ArcLine`` is a FILLET: the corner it
        stands for is where the two adjacent lines would have met, so it contributes that
        intersection plus the arc's radius, and the neighbouring lines do not also emit their
        (tangent) endpoints.

        This used to walk ``segments[1:]`` and emit both endpoints of every line, which named the
        first corner not at all and every other one twice. A plate read back from IFC therefore
        came out with a polygon of zero-length segments: it still rendered (the duplicates are
        collinear), but anything reasoning about the OUTLINE -- clash detection's plate passes
        above all, which look for beams along an edge and for edge-connected plates -- saw
        degenerate edges and silently found less. Round-tripping a model through IFC dropped a
        third of its joints.
        """
        segments = self.segments
        n = len(segments)
        if n == 0:
            return []

        local_points = []
        for i, seg in enumerate(segments):
            pseg = segments[(i - 1) % n]
            nseg = segments[(i + 1) % n]

            if isinstance(seg, Edge):
                # A line's start point is a corner unless the arc before it already stood in for
                # that corner -- there, the line starts at the arc's tangent point, not at a
                # vertex of the outline.
                if not isinstance(pseg, ArcLine):
                    local_points.append(seg.start)
                continue

            if not isinstance(seg, ArcLine):
                raise NotImplementedError(
                    f"IndexedPolyCurve.to_points2d: unsupported segment {type(seg).__name__}. Only "
                    f"lines and arcs have a corner-and-radius form; sample the curve instead."
                )

            local_points.extend(fillet_corner_points(seg.start, seg.midpoint, seg.end, pseg, nseg))

        return local_points


def _xy(p) -> np.ndarray:
    return np.asarray(p, dtype=float)[:2]


def fillet_corner_points(start, midpoint, end, prev=None, nxt=None, tol: float = 1e-7) -> list[tuple]:
    """The corner points an arc between two straight edges stands for, in adapy's ``(x, y)`` /
    ``(x, y, radius)`` convention.

    The arc is the fillet of one corner: the corner is where its tangents at the two ends meet,
    and the radius is the arc's own. Usually both neighbouring edges run along those tangents. When
    the radius takes up a whole edge of the polygon it rounds, that edge has no straight part left,
    so the writer emits no segment for it and the arc's neighbour there is the edge BEFORE it: the
    arc's end point is then a corner of the polygon too, and is returned as one (before the fillet
    corner at the start, after it at the end). ``prev`` / ``nxt`` are the neighbouring segments
    (anything with ``start`` / ``end``); a missing one counts as tangent."""
    s, m, e = _xy(start), _xy(midpoint), _xy(end)
    center, radius = calc_arc_radius_center_from_3points(s, m, e)
    center = _xy(center)
    rs, re_ = s - center, e - center
    # Travel direction along the arc: the sense that goes from start through the midpoint.
    turn = np.sign((m - s)[0] * (e - m)[1] - (m - s)[1] * (e - m)[0]) or 1.0
    t_s = turn * np.array([-rs[1], rs[0]])
    t_e = turn * np.array([-re_[1], re_[0]])
    t_s, t_e = t_s / np.linalg.norm(t_s), t_e / np.linalg.norm(t_e)

    def _along(seg, direction) -> bool:
        if seg is None:
            return True
        d = _xy(seg.end) - _xy(seg.start)
        ln = float(np.linalg.norm(d))
        if ln < tol:
            return True
        d = d / ln
        return abs(d[0] * direction[1] - d[1] * direction[0]) < 1e-6 and float(d @ direction) > 0

    cross = t_s[0] * t_e[1] - t_s[1] * t_e[0]
    if abs(cross) < 1e-12:  # a half circle or more: no single corner -- keep the three points
        return [(float(s[0]), float(s[1])), (float(m[0]), float(m[1])), (float(e[0]), float(e[1]))]
    k = ((e - s)[0] * t_e[1] - (e - s)[1] * t_e[0]) / cross
    corner = s + k * t_s

    out: list[tuple] = []
    if not _along(prev, t_s):
        out.append((float(s[0]), float(s[1])))
    out.append((float(corner[0]), float(corner[1]), float(radius)))
    if not _along(nxt, t_e):
        out.append((float(e[0]), float(e[1])))
    return out


@dataclass(slots=True)
class GeometricCurveSet:
    elements: list[CURVE_GEOM_TYPES]


@dataclass(slots=True)
class Circle:
    """
    IFC4x3 https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcCircle.htm
    STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_circle.html
    """

    position: Axis2Placement3D
    radius: float


@dataclass(slots=True)
class Ellipse:
    """
    IFC4x3 https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcEllipse.htm
    STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_ellipse.html
    """

    position: Axis2Placement3D
    semi_axis1: float
    semi_axis2: float


@dataclass(slots=True)
class Parabola:
    """STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_parabola.html

    A conic: ``focal_dist`` is the distance from vertex to focus. (No IFC equivalent.)
    """

    position: Axis2Placement3D
    focal_dist: float


@dataclass(slots=True)
class PointOnCurve:
    """STEP AP242 t_point_on_curve — a point located at ``parameter`` on a basis curve."""

    basis_curve: "CURVE_GEOM_TYPES"
    parameter: float


@dataclass(slots=True)
class OffsetCurve3D:
    """STEP AP242 t_offset_curve_3d — a curve offset from a basis curve by ``distance``."""

    basis_curve: "CURVE_GEOM_TYPES"
    distance: float
    self_intersect: bool = False
    ref_direction: "Direction | None" = None


@dataclass(slots=True)
class Hyperbola:
    """STEP AP242 https://www.steptools.com/stds/stp_aim/html/t_hyperbola.html

    A conic with real (``semi_axis``) and imaginary (``semi_imag_axis``) semi-axes.
    """

    position: Axis2Placement3D
    semi_axis: float
    semi_imag_axis: float


class BSplineCurveFormEnum(Enum):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcBSplineCurveForm.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_b_spline_curve_form.html)
    """

    POLYLINE_FORM = "POLYLINE_FORM"
    CIRCULAR_ARC = "CIRCULAR_ARC"
    ELLIPTIC_ARC = "ELLIPTIC_ARC"
    HYPERBOLIC_ARC = "HYPERBOLIC_ARC"
    PARABOLIC_ARC = "PARABOLIC_ARC"
    UNSPECIFIED = "UNSPECIFIED"


class KnotType(Enum):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcKnotType.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_knot_type.html)
    """

    PIECEWISE_BEZIER_KNOTS = "PIECEWISE_BEZIER_KNOTS"
    QUASI_UNIFORM_KNOTS = "QUASI_UNIFORM_KNOTS"
    UNIFORM_KNOTS = "UNIFORM_KNOTS"
    UNSPECIFIED = "UNSPECIFIED"

    @staticmethod
    def from_str(value: str) -> KnotType:
        return KnotType(value)


@dataclass(slots=True)
class BSplineCurveWithKnots:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcBSplineCurveWithKnots.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_b_spline_curve_with_knots.html)
    """

    degree: int
    control_points_list: list[Point] | list[tuple]
    curve_form: BSplineCurveFormEnum
    closed_curve: bool
    self_intersect: bool
    knot_multiplicities: list[int]
    knots: list[float]
    knot_spec: KnotType

    def sample(self, n: int) -> list[tuple[float, float, float]]:
        """Discretize the curve into ``n`` points evenly across its knot span (endpoints included).

        Vectorised de Boor (numpy only — scipy is not a core dep); the subclass
        :class:`RationalBSplineCurveWithKnots` is de-homogenised via ``weights_data``. This is where a
        B-spline plate/section edge is turned into a polyline for tessellation, so the analytic curve
        can be carried unsampled everywhere upstream and discretized only here. Raises ``ValueError``
        on a malformed spec (degree/knot/control-point-count mismatch or a zero rational weight).
        """
        return [tuple(p) for p in self._evaluate(lambda lo, hi: np.linspace(lo, hi, n)).tolist()]

    def points_at(self, params) -> np.ndarray:
        """The curve's points at ``params``, held to its knot span. Raises as :meth:`sample` does."""
        return self._evaluate(lambda lo, hi: np.clip(np.asarray(params, dtype=float), lo, hi))

    def derivatives_at(self, params, arrays: tuple | None = None) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """The points at ``params`` as :meth:`points_at` has them, and their first and second derivatives.

        At a knot the derivatives are those of the span after it, and outside the knot span, where the
        point is held, they are zero. ``arrays``: what :meth:`arrays` gave, to not make them again.
        """
        params = np.asarray(params, dtype=float)
        span = []

        def held(lo, hi):
            span.append((params < lo) | (params > hi))
            return np.clip(params, lo, hi)

        pts, d1, d2 = self._evaluate(held, arrays, derivatives=True)
        d1[span[0]] = d2[span[0]] = 0.0
        return pts, d1, d2

    def arrays(self) -> tuple[int, np.ndarray, np.ndarray]:
        """Degree, control points (homogeneous if rational) and expanded knots, as they are now."""
        cp = np.asarray([list(p)[:3] for p in self.control_points_list], dtype=float)
        # SAT/IFC store knots + multiplicities separately; de Boor wants them expanded.
        knots = np.repeat(np.asarray(self.knots, dtype=float), np.asarray(self.knot_multiplicities, dtype=int))
        deg = int(self.degree)
        if deg < 1 or len(cp) <= deg or len(knots) != len(cp) + deg + 1:
            raise ValueError("malformed B-spline (degree / knot / control-point-count mismatch)")
        weights = getattr(self, "weights_data", None)
        if weights is not None and len(weights) == len(cp):
            wa = np.asarray(weights, dtype=float).reshape(-1, 1)
            cp = np.hstack([cp * wa, wa])  # homogeneous; divided through after evaluation
        return deg, cp, knots

    def _evaluate(self, params_in, arrays: tuple | None = None, derivatives: bool = False):
        """The points at the parameters ``params_in(lo, hi)`` picks from the knot span.

        With ``derivatives``, a tuple of the points and their first and second derivatives.
        """
        deg, cp, knots = self.arrays() if arrays is None else arrays
        lo, hi = float(knots[deg]), float(knots[len(knots) - deg - 1])
        if not np.isfinite([lo, hi]).all() or hi <= lo:
            raise ValueError("degenerate B-spline knot span")
        xs = params_in(lo, hi)
        ks = np.clip(np.searchsorted(knots, xs, side="right") - 1, deg, len(cp) - 1)
        d = [cp[j + ks - deg] for j in range(deg + 1)]  # d[j][i] = j-th active ctrl pt for sample i

        def per_knot(diff, first, last):
            den = (knots[last] - knots[first])[:, None]
            return np.divide(diff, den, out=np.zeros_like(diff), where=den != 0)

        d1 = d2 = np.zeros_like(d[0])
        for r in range(1, deg + 1):
            # the derivatives are differences of the points the last two rounds start from
            if derivatives and r == deg - 1:
                before = per_knot(d[deg - 1] - d[deg - 2], ks - 1, ks + 1)
                after = per_knot(d[deg] - d[deg - 1], ks, ks + 2)
                d2 = deg * (deg - 1) * per_knot(after - before, ks, ks + 1)
            if derivatives and r == deg:
                d1 = deg * per_knot(d[deg] - d[deg - 1], ks, ks + 1)
            for j in range(deg, r - 1, -1):
                lo_ = knots[j + ks - deg]
                hi_ = knots[j + 1 + ks - r]
                den = hi_ - lo_
                a = np.divide(xs - lo_, den, out=np.zeros_like(den), where=den != 0)[:, None]
                d[j] = (1.0 - a) * d[j - 1] + a * d[j]
        pts = d[deg]
        if pts.shape[1] == 4:  # rational: de-homogenize
            w_last = pts[:, 3]
            if np.any(w_last == 0):
                raise ValueError("zero rational weight in B-spline evaluation")
            pts = pts[:, :3] / w_last[:, None]
            if derivatives:
                w, w1, w2 = w_last[:, None], d1[:, 3:], d2[:, 3:]
                d1 = (d1[:, :3] - w1 * pts) / w
                d2 = (d2[:, :3] - 2.0 * w1 * d1 - w2 * pts) / w
        if not np.isfinite(pts).all():
            raise ValueError("non-finite point in B-spline evaluation")
        return (pts, d1, d2) if derivatives else pts


@dataclass(slots=True)
class PCurve:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcPcurve.htm)
    """

    basis_surface: SURFACE_GEOM_TYPES
    reference_curve: CURVE_GEOM_TYPES


@dataclass(slots=True)
class SurfaceCurve:
    """A curve that lies on one or two surfaces — a curve-on-surface.

    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcSurfaceCurve.htm)
    STEP AP242 (https://www.steptools.com/stds/stp_aim/html/t_surface_curve.html)
    ACIS ``surfintcur`` (a surface-surface intersection curve).

    ``curve_3d`` is the exact 3D B-spline; ``associated_pcurves`` are its images in
    the parameter space of the surfaces it lies on — slot ``i`` aligns with ACIS
    pcurve index ``i + 1`` (``None`` where the surface needs none, e.g. a plane).
    The surfaces themselves are not duplicated here: they live on the faces the
    curve bounds. Carrying the pcurves with the curve is what lets a coedge whose
    SAT ``pcurve`` record is a *reference* (``±n $intcurve``) be reconstructed —
    without them a spline face's boundary has no UV image and ACIS rejects it
    ("coedge on spline surface has no PCURVE").
    """

    curve_3d: CURVE_GEOM_TYPES
    associated_pcurves: list[Pcurve2dBSpline | None] = field(default_factory=list)


@dataclass(slots=True)
class RationalBSplineCurveWithKnots(BSplineCurveWithKnots):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcRationalBSplineCurveWithKnots.htm)
    """

    weights_data: list[float]


@dataclass(slots=True)
class Edge:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcEdge.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_edge.html)
    """

    start: Point
    end: Point

    def __post_init__(self):
        # Already-built Points are the common case (the NGEOM hydrate passes Points
        # straight in); a Point IS Iterable, so guard on Point first to avoid
        # re-constructing millions of them through the interning cache (hot in the
        # streaming STEP→IFC/XML export of B-rep-heavy assemblies).
        if not isinstance(self.start, Point) and isinstance(self.start, Iterable):
            self.start = Point(*self.start)
        if not isinstance(self.end, Point) and isinstance(self.end, Iterable):
            self.end = Point(*self.end)

        dim = self.start.dim
        if dim != self.end.dim:
            raise ValueError("Start and end points must have the same dimension")

    def reversed(self):
        return Edge(self.end, self.start)

    @property
    def dim(self):
        return self.start.dim

    def to_line(self) -> Line:
        return Line(self.start, Direction(self.end - self.start))

    def __iter__(self):
        return iter((self.start, self.end))


@dataclass(slots=True)
class Pcurve2dBSpline:
    """A 2D B-spline curve in the parameter space (UV) of a surface — the
    p-curve attached to a coedge in ACIS / STEP / IFC. Carrying the
    pcurve as authored upstream avoids the lossy "sample 3D points,
    project back to UV" reprojection that breaks on degenerate or
    near-singular surface parameterizations.

    Control points are 2D ``[u, v]`` pairs. Optional ``weights`` makes
    the curve rational; ``None`` means non-rational.

    ``fit_tolerance`` is how closely the curve approximates the true
    curve-on-surface, as the author measured it (ACIS ``exppc`` carries
    it; SAT v4.0 ch.5 calls it "Fit tolerance"). ``0.0`` asserts the
    pcurve is exact, so it is a claim rather than a neutral default —
    keep the authored value when there is one instead of re-asserting
    exactness a reprojection cannot support.

    ``same_sense`` is the ACIS ``pcurve`` record's own forward/reversed
    flag: whether this 2D curve runs along its edge's 3D curve or
    against it. It is authored data and not derivable from the rest —
    in a Genie export it splits 13722/5184 with no correlation to the
    knots — so a reader that drops it leaves the writer defaulting to
    forward, and ACIS then rejects the face with "pcurve's range doesn't
    include coedge's range" on every one it got wrong.
    """

    degree: int
    control_points_2d: list[tuple[float, float]] | list[list[float]]
    knots: list[float]
    knot_multiplicities: list[int]
    weights: list[float] | None = None
    closed: bool = False
    fit_tolerance: float = 0.0
    same_sense: bool = True


@dataclass(slots=True)
class OrientedEdge(Edge):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcOrientedEdge.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_oriented_edge.html)

    ``pcurve`` is the optional UV-space curve on the parent face's
    surface (one per coedge in ACIS). When present, downstream OCCT
    construction skips reprojection and attaches the curve directly via
    ``BRep_Builder.UpdateEdge``.

    ``t_start`` / ``t_end`` are the underlying curve's parameter values
    at the edge's start and end vertices. SAT records them explicitly
    on every edge. Without them, ``BRepBuilderAPI_MakeEdge(curve, p1,
    p2)`` recovers parameters from 3D points — ambiguous for closed
    curves (a circle has two arcs between any two non-coincident
    points) and for self-intersecting BSplines, so OCC may pick the
    *long* arc instead of the SAT-intended short one. Threading the
    parameters lets the OCC builder use the explicit-parameter
    overload and trim correctly.
    """

    edge_element: Edge | EdgeCurve
    orientation: bool
    pcurve: Pcurve2dBSpline | None = None
    t_start: float | None = None
    t_end: float | None = None


@dataclass(slots=True)
class EdgeCurve(Edge):
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcEdgeCurve.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_edge_curve.html)
    """

    edge_geometry: CURVE_GEOM_TYPES
    same_sense: bool


@dataclass(slots=True)
class PolyLoop:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcPolyLoop.htm)
    """

    polygon: list[Point]


@dataclass(slots=True)
class EdgeLoop:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcEdgeLoop.htm)
    """

    edge_list: list[OrientedEdge]


@dataclass(slots=True)
class VertexLoop:
    """
    IFC4x3 (https://standards.buildingsmart.org/IFC/RELEASE/IFC4_3/HTML/lexical/IfcVertexLoop.htm)
    STEP (https://www.steptools.com/stds/stp_aim/html/t_vertex_loop.html)

    A loop of a single vertex — the degenerate boundary a fully-closed periodic
    surface (a whole sphere's spherical face) uses to anchor its one pole point.
    """

    loop_vertex: Point


# Concrete tuple of bare-curve geometry classes (CURVE_GEOM_TYPES is a Union of forward-ref
# strings, so it can't be used with isinstance). Used to detect a Geometry that carries a curve
# rather than a surface/solid — e.g. a sectionless SAT wire body that must render as glTF line
# geometry. Includes Edge (a bare topological edge) which CURVE_GEOM_TYPES omits.
CURVE_GEOM_TUPLE = (
    Line,
    ArcLine,
    Circle,
    Ellipse,
    Parabola,
    Hyperbola,
    BSplineCurveWithKnots,
    RationalBSplineCurveWithKnots,
    IndexedPolyCurve,
    PolyLine,
    TrimmedCurve,
    CompositeCurve,
    Edge,
    # Loose curve collection (STEP GEOMETRIC_CURVE_SET wireframe bodies) — a
    # curve body like its members, so every curve-body path treats it as one.
    GeometricCurveSet,
    # NB: the analytic alignment types (Clothoid / CosineSpiral / GradientCurve /
    # SegmentedReferenceCurve) are intentionally NOT here — they are intermediate curves consumed
    # by the alignment evaluator and never stored as a Shape's geometry (the reader converts them
    # to a sampled PolyLine, which IS a curve body). Listing them would misclassify a swept
    # solid's GradientCurve directrix as a bare wire body.
)
