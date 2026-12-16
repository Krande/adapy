"""ACIS Cellular Topology (CT) SAT writer for non-manifold partitioned 3D solids.

Exports a multi-cell partitioned solid (e.g. a glued OCCT/adacpp CompSolid or Compound
of adjacent solids sharing internal faces) as a single ACIS ``.sat`` body with full
Cellular Topology (``cell_ptr-ct-attrib``, ``cell3d-cell``, ``cshell``, ``cface``,
``cface_ptr-ct-attrib``) and counter-clockwise radial coedge partner rings around
non-manifold edges.

External boundary faces are authored as one-sided (``single``) with outward normals;
shared internal faces between adjacent cells are authored as two-sided internal faces
(``double in``) linked to both cells' ``cshell``s via ``cface`` records of opposite
sense (``0`` for the cell whose outward normal agrees with the face normal, ``1`` for
the cell on the positive-normal side).

Supported geometry (parsed directly from OCCT ASCII BREP V1/V2/V3 or constructed
programmatically via :class:`CellularModel`):
- Surfaces: planes (``plane-surface``), circular cylinders and cones (``cone-surface``),
  and NURBS/B-spline surfaces (``spline-surface``).
- Curves: lines (``straight-curve``), circles and ellipses (``ellipse-curve``), and
  B-spline curves (``intcurve-curve``).
- Multi-loop faces (outer periphery loop + interior hole loops), closed periodic edges,
  non-manifold radial edges (3+ incident faces), non-manifold pinch vertices
  (``vertedge-sys-attrib``), and multiple disconnected cell lumps.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

import numpy as np

from ada.cadit.sat.utils import make_ints_if_possible
from ada.cadit.sat.write import sat_entities as se
from ada.cadit.sat.write.writer import SatWriter
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point

CELLULAR_HEADER_M = (
    "2000 0 1 0\n" "11 adapy - SAT 12 ACIS 20.0 NT 24 Thu Jan 01 00:00:00 2026\n" "1 9.9999999999999995e-07 1e-10\n"
)

CELLULAR_HEADER_MM = (
    "2000 0 1 0\n" "11 adapy - SAT 12 ACIS 20.0 NT 24 Thu Jan 01 00:00:00 2026\n" "1000 9.9999999999999995e-07 1e-10\n"
)


# ---------------------------------------------------------------------------
# Intermediate geometry & cellular topology data model
# ---------------------------------------------------------------------------


@dataclass
class LineGeom:
    origin: np.ndarray
    direction: np.ndarray


@dataclass
class CircleGeom:
    center: np.ndarray
    axis: np.ndarray
    xdir: np.ndarray
    ydir: np.ndarray
    radius: float


@dataclass
class EllipseGeom:
    center: np.ndarray
    axis: np.ndarray
    xdir: np.ndarray
    ydir: np.ndarray
    major_radius: float
    minor_radius: float


@dataclass
class BSplineCurveGeom:
    degree: int
    control_points: list[np.ndarray]
    knots: list[float]
    multiplicities: list[int]
    weights: list[float] | None = None
    closed: bool = False


CurveGeom = LineGeom | CircleGeom | EllipseGeom | BSplineCurveGeom


@dataclass
class PlaneGeom:
    origin: np.ndarray
    normal: np.ndarray  # OCCT geometric normal (xdir x ydir)
    xdir: np.ndarray
    ydir: np.ndarray


@dataclass
class CylinderGeom:
    origin: np.ndarray
    axis: np.ndarray
    xdir: np.ndarray
    ydir: np.ndarray
    radius: float
    # +1 if (xdir, ydir, axis) is right-handed (OCCT normal is radially outward),
    # -1 if left-handed (OCCT normal is radially inward).
    handedness: int = 1


@dataclass
class ConeGeom:
    origin: np.ndarray
    axis: np.ndarray
    xdir: np.ndarray
    ydir: np.ndarray
    radius: float
    semi_angle: float  # radians, positive widens along +axis
    handedness: int = 1


@dataclass
class BSplineSurfaceGeom:
    u_degree: int
    v_degree: int
    control_points: list[list[np.ndarray]]  # [u][v]
    u_knots: list[float]
    u_multiplicities: list[int]
    v_knots: list[float]
    v_multiplicities: list[int]
    weights: list[list[float]] | None = None
    u_closed: bool = False
    v_closed: bool = False


SurfaceGeom = PlaneGeom | CylinderGeom | ConeGeom | BSplineSurfaceGeom


@dataclass
class CellVertex:
    key: Any
    point: np.ndarray


@dataclass
class CellEdge:
    key: Any
    v_start: Any
    v_end: Any
    curve: CurveGeom
    t_start: float
    t_end: float


@dataclass
class CellLoop:
    """Ordered directed cycle of ``(edge_key, forward_in_occt_face)``."""

    edges: list[tuple[Any, bool]]


@dataclass
class CellFace:
    key: Any
    surface: SurfaceGeom
    loops: list[CellLoop]


@dataclass
class CellSolid:
    """One 3D cell, composed of one or more closed shells of ``(face_key, same_sense)``."""

    cell_id: Any
    shells: list[list[tuple[Any, bool]]]


@dataclass
class CellularModel:
    """Backend-agnostic non-manifold cellular B-Rep ready for ACIS CT emission."""

    vertices: dict[Any, CellVertex] = field(default_factory=dict)
    edges: dict[Any, CellEdge] = field(default_factory=dict)
    faces: dict[Any, CellFace] = field(default_factory=dict)
    cells: list[CellSolid] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Geometry evaluation helpers
# ---------------------------------------------------------------------------


def _unit(v: np.ndarray) -> np.ndarray:
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-15 else np.array([0.0, 0.0, 1.0])


def _eval_curve(curve: CurveGeom, t: float) -> np.ndarray:
    if isinstance(curve, LineGeom):
        return curve.origin + t * curve.direction
    if isinstance(curve, CircleGeom):
        return curve.center + curve.radius * (math.cos(t) * curve.xdir + math.sin(t) * curve.ydir)
    if isinstance(curve, EllipseGeom):
        return (
            curve.center + curve.major_radius * math.cos(t) * curve.xdir + curve.minor_radius * math.sin(t) * curve.ydir
        )
    if isinstance(curve, BSplineCurveGeom):
        return _eval_bspline_curve(curve, t)
    raise TypeError(f"Unsupported curve geometry: {type(curve).__name__}")


def _eval_curve_tangent(curve: CurveGeom, t: float, t0: float, t1: float) -> np.ndarray:
    if isinstance(curve, LineGeom):
        return _unit(curve.direction)
    if isinstance(curve, CircleGeom):
        return _unit(-math.sin(t) * curve.xdir + math.cos(t) * curve.ydir)
    if isinstance(curve, EllipseGeom):
        return _unit(-curve.major_radius * math.sin(t) * curve.xdir + curve.minor_radius * math.cos(t) * curve.ydir)
    if isinstance(curve, BSplineCurveGeom):
        dt = max(1e-7 * abs(t1 - t0), 1e-9)
        ta = max(t0, t - dt)
        tb = min(t1, t + dt)
        return _unit(_eval_bspline_curve(curve, tb) - _eval_bspline_curve(curve, ta))
    raise TypeError(f"Unsupported curve geometry: {type(curve).__name__}")


def _expand_knots(knots: list[float], mults: list[int]) -> list[float]:
    out: list[float] = []
    for k, m in zip(knots, mults):
        out.extend([float(k)] * int(m))
    return out


def _eval_bspline_curve(curve: BSplineCurveGeom, t: float) -> np.ndarray:
    """De Boor evaluation of a (possibly rational) B-spline curve."""
    p = curve.degree
    U = _expand_knots(curve.knots, curve.multiplicities)
    n_pts = len(curve.control_points)
    t = max(U[p], min(U[n_pts], float(t)))
    # Find knot span k: U[k] <= t < U[k+1]
    if t >= U[n_pts]:
        k = n_pts - 1
    else:
        k = p
        while k < n_pts - 1 and not (U[k] <= t < U[k + 1]):
            k += 1
    weights = curve.weights
    if weights is not None:
        d = [np.append(curve.control_points[i] * weights[i], weights[i]) for i in range(k - p, k + 1)]
    else:
        d = [np.array(curve.control_points[i], dtype=float) for i in range(k - p, k + 1)]
    for r in range(1, p + 1):
        for j in range(p, r - 1, -1):
            denom = U[j + 1 + k - r] - U[j + k - p]
            alpha = (t - U[j + k - p]) / denom if abs(denom) > 1e-15 else 0.0
            d[j] = (1.0 - alpha) * d[j - 1] + alpha * d[j]
    res = d[p]
    return res[:3] / res[3] if weights is not None else res


def _surface_normal_occt(surf: SurfaceGeom, pt: np.ndarray) -> np.ndarray:
    """Unit geometric surface normal in OCCT's intrinsic ``dS/du x dS/dv`` sense."""
    if isinstance(surf, PlaneGeom):
        return _unit(surf.normal)
    if isinstance(surf, CylinderGeom):
        d = pt - surf.origin
        rad = d - float(np.dot(d, surf.axis)) * surf.axis
        rad_u = _unit(rad)
        return rad_u if surf.handedness >= 0 else -rad_u
    if isinstance(surf, ConeGeom):
        d = pt - surf.origin
        rad = d - float(np.dot(d, surf.axis)) * surf.axis
        rad_u = _unit(rad)
        n = math.cos(surf.semi_angle) * rad_u - math.sin(surf.semi_angle) * surf.axis
        n_u = _unit(n)
        return n_u if surf.handedness >= 0 else -n_u
    if isinstance(surf, BSplineSurfaceGeom):
        # Fallback approximate normal from control net corners
        c = surf.control_points
        du = c[-1][0] - c[0][0]
        dv = c[0][-1] - c[0][0]
        return _unit(np.cross(du, dv))
    raise TypeError(f"Unsupported surface geometry: {type(surf).__name__}")


def _surface_signed_curvature_along(
    surf: SurfaceGeom, pt: np.ndarray, direction: np.ndarray, normal: np.ndarray
) -> float:
    """Signed normal curvature of ``surf`` at ``pt`` along unit tangent ``direction`` toward ``normal``.

    Used only to break radial partner-ring ties when two faces are tangent along an edge
    (e.g. a planar face tangent to a cylindrical face).
    """
    if isinstance(surf, PlaneGeom):
        return 0.0
    if isinstance(surf, CylinderGeom):
        # Cylinder bends toward its axis (opposite to outward radial) with curvature 1/R
        # in the circumferential direction and 0 along the axis.
        d = pt - surf.origin
        rad = _unit(d - float(np.dot(d, surf.axis)) * surf.axis)
        t_circ = direction - float(np.dot(direction, surf.axis)) * surf.axis
        k_mag = float(np.dot(t_circ, t_circ)) / max(surf.radius, 1e-12)
        # Curvature vector points along -rad
        return float(np.dot(-rad, normal)) * k_mag
    if isinstance(surf, ConeGeom):
        d = pt - surf.origin
        h = float(np.dot(d, surf.axis))
        r_local = abs(surf.radius + h * math.tan(surf.semi_angle))
        if r_local < 1e-12:
            return 0.0
        rad = _unit(d - h * surf.axis)
        t_circ = direction - float(np.dot(direction, surf.axis)) * surf.axis
        k_mag = float(np.dot(t_circ, t_circ)) * math.cos(surf.semi_angle) / r_local
        return float(np.dot(-rad, normal)) * k_mag
    return 0.0


def _edge_box_points(edge: CellEdge, p_start: np.ndarray, p_end: np.ndarray) -> list[np.ndarray]:
    """Exact bounding points for an edge (endpoints + curve extrema inside ``[t_start, t_end]``)."""
    pts = [p_start, p_end]
    c = edge.curve
    if isinstance(c, (CircleGeom, EllipseGeom)):
        a = c.radius if isinstance(c, CircleGeom) else c.major_radius
        b = c.radius if isinstance(c, CircleGeom) else c.minor_radius
        lo, hi = float(edge.t_start), float(edge.t_end)
        for k in range(3):
            t0 = math.atan2(b * float(c.ydir[k]), a * float(c.xdir[k]))
            m_lo = int(math.floor((lo - t0) / math.pi)) - 1
            m_hi = int(math.ceil((hi - t0) / math.pi)) + 1
            for m in range(m_lo, m_hi + 1):
                t = t0 + m * math.pi
                if lo <= t <= hi:
                    pts.append(_eval_curve(c, t))
    elif isinstance(c, BSplineCurveGeom):
        pts.extend(c.control_points)
    return pts


def _bbox_from_points(pts: list[np.ndarray]) -> list[float]:
    if not pts:
        return [0.0] * 6
    arr = np.asarray(pts, dtype=float)
    return make_ints_if_possible([*arr.min(axis=0), *arr.max(axis=0)])


# ---------------------------------------------------------------------------
# OCCT ASCII BREP (CASCADE Topology V1/V2/V3) parser -> CellularModel
# ---------------------------------------------------------------------------


def _pow_matrix(mat: np.ndarray, power: int) -> np.ndarray:
    if power == 0:
        return np.eye(4)
    if power < 0:
        mat = np.linalg.inv(mat)
        power = -power
    res = np.eye(4)
    base = mat
    while power > 0:
        if power & 1:
            res = res @ base
        base = base @ base
        power >>= 1
    return res


def _xform_pt(mat: np.ndarray, pt: np.ndarray) -> np.ndarray:
    return mat[:3, :3] @ pt + mat[:3, 3]


def _xform_vec(mat: np.ndarray, vec: np.ndarray) -> np.ndarray:
    return mat[:3, :3] @ vec


def _compose_orient(o1: str, o2: str) -> str:
    if o1 == "+":
        return o2
    if o1 == "-":
        if o2 == "+":
            return "-"
        if o2 == "-":
            return "+"
        return o2
    return o1


def _transform_curve(curve: CurveGeom, mat: np.ndarray) -> CurveGeom:
    if isinstance(curve, LineGeom):
        return LineGeom(_xform_pt(mat, curve.origin), _unit(_xform_vec(mat, curve.direction)))
    if isinstance(curve, CircleGeom):
        return CircleGeom(
            _xform_pt(mat, curve.center),
            _unit(_xform_vec(mat, curve.axis)),
            _unit(_xform_vec(mat, curve.xdir)),
            _unit(_xform_vec(mat, curve.ydir)),
            curve.radius,
        )
    if isinstance(curve, EllipseGeom):
        return EllipseGeom(
            _xform_pt(mat, curve.center),
            _unit(_xform_vec(mat, curve.axis)),
            _unit(_xform_vec(mat, curve.xdir)),
            _unit(_xform_vec(mat, curve.ydir)),
            curve.major_radius,
            curve.minor_radius,
        )
    if isinstance(curve, BSplineCurveGeom):
        return BSplineCurveGeom(
            degree=curve.degree,
            control_points=[_xform_pt(mat, p) for p in curve.control_points],
            knots=list(curve.knots),
            multiplicities=list(curve.multiplicities),
            weights=list(curve.weights) if curve.weights is not None else None,
            closed=curve.closed,
        )
    raise TypeError(f"Unsupported curve: {type(curve).__name__}")


def _transform_surface(surf: SurfaceGeom, mat: np.ndarray) -> SurfaceGeom:
    if isinstance(surf, PlaneGeom):
        xdir = _unit(_xform_vec(mat, surf.xdir))
        ydir = _unit(_xform_vec(mat, surf.ydir))
        normal = _unit(np.cross(xdir, ydir))
        return PlaneGeom(_xform_pt(mat, surf.origin), normal, xdir, ydir)
    if isinstance(surf, CylinderGeom):
        axis = _unit(_xform_vec(mat, surf.axis))
        xdir = _unit(_xform_vec(mat, surf.xdir))
        ydir = _unit(_xform_vec(mat, surf.ydir))
        handed = 1 if float(np.dot(np.cross(xdir, ydir), axis)) >= 0.0 else -1
        return CylinderGeom(_xform_pt(mat, surf.origin), axis, xdir, ydir, surf.radius, handed)
    if isinstance(surf, ConeGeom):
        axis = _unit(_xform_vec(mat, surf.axis))
        xdir = _unit(_xform_vec(mat, surf.xdir))
        ydir = _unit(_xform_vec(mat, surf.ydir))
        handed = 1 if float(np.dot(np.cross(xdir, ydir), axis)) >= 0.0 else -1
        return ConeGeom(_xform_pt(mat, surf.origin), axis, xdir, ydir, surf.radius, surf.semi_angle, handed)
    if isinstance(surf, BSplineSurfaceGeom):
        return BSplineSurfaceGeom(
            u_degree=surf.u_degree,
            v_degree=surf.v_degree,
            control_points=[[_xform_pt(mat, p) for p in row] for row in surf.control_points],
            u_knots=list(surf.u_knots),
            u_multiplicities=list(surf.u_multiplicities),
            v_knots=list(surf.v_knots),
            v_multiplicities=list(surf.v_multiplicities),
            weights=[list(r) for r in surf.weights] if surf.weights is not None else None,
            u_closed=surf.u_closed,
            v_closed=surf.v_closed,
        )
    raise TypeError(f"Unsupported surface: {type(surf).__name__}")


def _mat_key(mat: np.ndarray, nd: int = 7) -> tuple[float, ...]:
    return tuple(round(float(x), nd) for x in mat[:3, :].ravel())


def _chain_wire_edges(
    oriented_edges: list[tuple[Any, bool, Any, Any]],
) -> list[list[tuple[Any, bool]]]:
    """Order an OCCT wire's edges into head-to-tail directed closed cycle(s).

    Each input entry is ``(edge_key, forward_in_face, start_vkey, end_vkey)``.
    OCCT stores wire sub-edges in arbitrary/reverse order; ACIS loops require
    ``coedge.next_coedge`` to walk head-to-tail around the closed boundary.
    """
    if not oriented_edges:
        return []
    # Single closed-curve edge (start == end)
    if len(oriented_edges) == 1:
        ek, fwd, _, _ = oriented_edges[0]
        return [[(ek, fwd)]]

    remaining = list(range(len(oriented_edges)))
    by_start: dict[Any, list[int]] = defaultdict(list)
    for idx, (_, _, sv, _) in enumerate(oriented_edges):
        by_start[sv].append(idx)

    used = [False] * len(oriented_edges)
    cycles: list[list[tuple[Any, bool]]] = []

    for start_idx in remaining:
        if used[start_idx]:
            continue
        cycle: list[tuple[Any, bool]] = []
        cur_idx = start_idx
        while not used[cur_idx]:
            used[cur_idx] = True
            ek, fwd, _sv, ev = oriented_edges[cur_idx]
            cycle.append((ek, fwd))
            nxt_idx = None
            for cand in by_start.get(ev, ()):
                if not used[cand]:
                    nxt_idx = cand
                    break
            if nxt_idx is None:
                break
            cur_idx = nxt_idx
        if cycle:
            cycles.append(cycle)
    return cycles


def parse_occt_brep(brep_text: str) -> CellularModel:
    """Parse an OCCT ASCII BREP string (CASCADE Topology V1/V2/V3) into a :class:`CellularModel`."""
    lines = brep_text.splitlines()
    n = len(lines)
    i = 0

    def skip_empty() -> bool:
        nonlocal i
        while i < n and not lines[i].strip():
            i += 1
        return i < n

    if not skip_empty() or "CASCADE Topology" not in lines[i]:
        raise ValueError("Input text is not an OCCT CASCADE Topology BREP file")
    i += 1

    # --- Locations ---
    while i < n and not lines[i].startswith("Locations "):
        i += 1
    if i >= n:
        raise ValueError("Missing Locations section in BREP")
    n_locs = int(lines[i].split()[1])
    i += 1
    locs: dict[int, np.ndarray] = {0: np.eye(4)}
    for lid in range(1, n_locs + 1):
        skip_empty()
        toks = lines[i].split()
        kind = int(toks[0])
        if kind == 1:
            i += 1
            mat = np.eye(4)
            for r in range(3):
                mat[r, :4] = [float(x) for x in lines[i].split()[:4]]
                i += 1
            locs[lid] = mat
        elif kind == 2:
            nums = [int(x) for x in toks[1:]]
            i += 1
            mat = np.eye(4)
            k = 0
            while k + 1 < len(nums) and nums[k] != 0:
                mat = mat @ _pow_matrix(locs[nums[k]], nums[k + 1])
                k += 2
            locs[lid] = mat
        else:
            raise ValueError(f"Unsupported BREP Location kind {kind} at line {i + 1}")

    # --- 3D Curves ---
    while i < n and not lines[i].startswith("Curves "):
        i += 1
    if i >= n:
        raise ValueError("Missing Curves section in BREP")
    n_curves = int(lines[i].split()[1])
    i += 1

    def read_curve3d() -> CurveGeom:
        nonlocal i
        skip_empty()
        toks = lines[i].split()
        ctype = int(toks[0])
        i += 1
        if ctype == 1:  # Geom_Line
            vals = [float(x) for x in toks[1:]]
            return LineGeom(np.array(vals[0:3]), _unit(np.array(vals[3:6])))
        if ctype == 2:  # Geom_Circle
            vals = [float(x) for x in toks[1:]]
            return CircleGeom(
                np.array(vals[0:3]),
                _unit(np.array(vals[3:6])),
                _unit(np.array(vals[6:9])),
                _unit(np.array(vals[9:12])),
                vals[12],
            )
        if ctype == 3:  # Geom_Ellipse
            vals = [float(x) for x in toks[1:]]
            return EllipseGeom(
                np.array(vals[0:3]),
                _unit(np.array(vals[3:6])),
                _unit(np.array(vals[6:9])),
                _unit(np.array(vals[9:12])),
                vals[12],
                vals[13],
            )
        if ctype == 7:  # Geom_BSplineCurve
            # Format: 7 rational closed degree n_poles n_knots \n poles... \n knots...
            rational = int(toks[1]) != 0
            # Note: OCCT BREP format for BSplineCurve:
            # 7 <rational> <closed> <degree> <npoles> <nknots>
            closed = int(toks[2]) != 0
            degree = int(toks[3])
            n_poles = int(toks[4])
            n_knots = int(toks[5])
            # Collect remaining numbers across lines
            nums: list[float] = [float(x) for x in toks[6:]]
            need_poles = n_poles * (4 if rational else 3)
            need_total = need_poles + 2 * n_knots
            while len(nums) < need_total and i < n:
                nums.extend(float(x) for x in lines[i].split())
                i += 1
            poles: list[np.ndarray] = []
            weights: list[float] | None = [] if rational else None
            pos = 0
            for _ in range(n_poles):
                poles.append(np.array(nums[pos : pos + 3]))
                pos += 3
                if rational:
                    weights.append(nums[pos])
                    pos += 1
            knots: list[float] = []
            mults: list[int] = []
            for _ in range(n_knots):
                knots.append(nums[pos])
                mults.append(int(round(nums[pos + 1])))
                pos += 2
            return BSplineCurveGeom(degree, poles, knots, mults, weights, closed)
        if ctype == 8:  # Geom_TrimmedCurve: unwrap basis curve
            return read_curve3d()
        raise ValueError(f"Unsupported OCCT 3D curve type {ctype} at line {i}")

    curves: dict[int, CurveGeom] = {}
    for cid in range(1, n_curves + 1):
        curves[cid] = read_curve3d()

    # --- Surfaces ---
    while i < n and not lines[i].startswith("Surfaces "):
        i += 1
    if i >= n:
        raise ValueError("Missing Surfaces section in BREP")
    n_surfs = int(lines[i].split()[1])
    i += 1

    def read_surface() -> SurfaceGeom:
        nonlocal i
        skip_empty()
        toks = lines[i].split()
        stype = int(toks[0])
        i += 1
        if stype == 1:  # Geom_Plane
            vals = [float(x) for x in toks[1:]]
            xdir = _unit(np.array(vals[6:9]))
            ydir = _unit(np.array(vals[9:12]))
            normal = _unit(np.cross(xdir, ydir))
            return PlaneGeom(np.array(vals[0:3]), normal, xdir, ydir)
        if stype == 2:  # Geom_CylindricalSurface
            vals = [float(x) for x in toks[1:]]
            axis = _unit(np.array(vals[3:6]))
            xdir = _unit(np.array(vals[6:9]))
            ydir = _unit(np.array(vals[9:12]))
            handed = 1 if float(np.dot(np.cross(xdir, ydir), axis)) >= 0.0 else -1
            return CylinderGeom(np.array(vals[0:3]), axis, xdir, ydir, vals[12], handed)
        if stype == 3:  # Geom_ConicalSurface
            vals = [float(x) for x in toks[1:]]
            axis = _unit(np.array(vals[3:6]))
            xdir = _unit(np.array(vals[6:9]))
            ydir = _unit(np.array(vals[9:12]))
            handed = 1 if float(np.dot(np.cross(xdir, ydir), axis)) >= 0.0 else -1
            return ConeGeom(np.array(vals[0:3]), axis, xdir, ydir, vals[12], vals[13], handed)
        if stype == 9:  # Geom_BSplineSurface
            # 9 u_rat v_rat u_deg v_deg n_upoles n_vpoles n_uknots n_vknots u_closed v_closed ...
            u_rat = int(toks[1]) != 0
            v_rat = int(toks[2]) != 0
            u_deg = int(toks[3])
            v_deg = int(toks[4])
            nu = int(toks[5])
            nv = int(toks[6])
            nuk = int(toks[7])
            nvk = int(toks[8])
            u_cl = int(toks[9]) != 0
            v_cl = int(toks[10]) != 0
            rational = u_rat or v_rat
            nums: list[float] = [float(x) for x in toks[11:]]
            need = nu * nv * (4 if rational else 3) + 2 * nuk + 2 * nvk
            while len(nums) < need and i < n:
                nums.extend(float(x) for x in lines[i].split())
                i += 1
            poles_grid: list[list[np.ndarray]] = []
            w_grid: list[list[float]] | None = [] if rational else None
            pos = 0
            for _ in range(nu):
                row_p: list[np.ndarray] = []
                row_w: list[float] = []
                for _ in range(nv):
                    row_p.append(np.array(nums[pos : pos + 3]))
                    pos += 3
                    if rational:
                        row_w.append(nums[pos])
                        pos += 1
                poles_grid.append(row_p)
                if rational and w_grid is not None:
                    w_grid.append(row_w)
            u_knots, u_mults = [], []
            for _ in range(nuk):
                u_knots.append(nums[pos])
                u_mults.append(int(round(nums[pos + 1])))
                pos += 2
            v_knots, v_mults = [], []
            for _ in range(nvk):
                v_knots.append(nums[pos])
                v_mults.append(int(round(nums[pos + 1])))
                pos += 2
            return BSplineSurfaceGeom(u_deg, v_deg, poles_grid, u_knots, u_mults, v_knots, v_mults, w_grid, u_cl, v_cl)
        if stype == 10:  # Geom_RectangularTrimmedSurface: unwrap basis surface
            return read_surface()
        raise ValueError(f"Unsupported OCCT surface type {stype} at line {i}")

    surfs: dict[int, SurfaceGeom] = {}
    for sid in range(1, n_surfs + 1):
        surfs[sid] = read_surface()

    # --- TShapes ---
    while i < n and not lines[i].startswith("TShapes "):
        i += 1
    if i >= n:
        raise ValueError("Missing TShapes section in BREP")
    n_ts = int(lines[i].split()[1])
    i += 1

    def read_subshapes() -> list[tuple[str, int, int]]:
        nonlocal i
        subs: list[tuple[str, int, int]] = []
        while i < n:
            s = lines[i].strip()
            i += 1
            if not s:
                continue
            toks = s.split()
            j = 0
            while j < len(toks):
                if toks[j] == "*":
                    return subs
                subs.append((toks[j][0], int(toks[j][1:]), int(toks[j + 1])))
                j += 2
        return subs

    tshapes: dict[int, dict[str, Any]] = {}
    for k in range(n_ts):
        tid = n_ts - k
        skip_empty()
        kind = lines[i].strip()
        i += 1
        if kind == "Ve":
            tol = float(lines[i].strip())
            i += 1
            pt = np.array([float(x) for x in lines[i].split()[:3]])
            i += 1
            while i < n:
                s = lines[i].strip()
                i += 1
                if s in ("0 0", "0"):
                    break
            skip_empty()
            i += 1  # flags
            subs = read_subshapes()
            tshapes[tid] = dict(kind="Ve", tol=tol, pt=pt, subs=subs)
        elif kind == "Ed":
            hdr = lines[i].split()
            tol = float(hdr[0])
            degen = int(hdr[3]) if len(hdr) > 3 else 0
            i += 1
            curve3d = None
            while i < n:
                s = lines[i].strip()
                i += 1
                if s == "0":
                    break
                toks = s.split()
                if toks and toks[0] == "1":
                    curve3d = (int(toks[1]), int(toks[2]), float(toks[3]), float(toks[4]))
            skip_empty()
            i += 1  # flags
            subs = read_subshapes()
            tshapes[tid] = dict(kind="Ed", tol=tol, degen=degen, curve3d=curve3d, subs=subs)
        elif kind == "Fa":
            hdr = lines[i].split()
            tol = float(hdr[1])
            sidx = int(hdr[2])
            lidx = int(hdr[3])
            i += 1
            if i < n and lines[i].strip().startswith("2 "):
                i += 1
            skip_empty()
            i += 1  # flags
            subs = read_subshapes()
            tshapes[tid] = dict(kind="Fa", tol=tol, surf=sidx, loc=lidx, subs=subs)
        elif kind in ("Wi", "Sh", "So", "CS", "Co"):
            skip_empty()
            i += 1  # flags
            subs = read_subshapes()
            tshapes[tid] = dict(kind=kind, subs=subs)
        else:
            raise ValueError(f"Unknown BREP TShape kind {kind!r} at line {i}")

    skip_empty()
    rtoks = lines[i].split()
    root_ori, root_id, root_loc = rtoks[0][0], int(rtoks[0][1:]), int(rtoks[1])

    # Collect all solids recursively from root (handles So, CS, Co)
    solid_refs: list[tuple[str, int, np.ndarray]] = []

    def _collect_solids(ori: str, tid: int, mat: np.ndarray) -> None:
        ts = tshapes[tid]
        if ts["kind"] == "So":
            solid_refs.append((ori, tid, mat))
        elif ts["kind"] in ("Co", "CS"):
            for sub_ori, sub_id, sub_loc in ts["subs"]:
                _collect_solids(_compose_orient(ori, sub_ori), sub_id, mat @ locs[sub_loc])

    _collect_solids(root_ori, root_id, locs[root_loc])
    if not solid_refs:
        raise ValueError("BREP contains no solid cells")

    model = CellularModel()

    def _register_vertex(vid: int, mat_v: np.ndarray) -> tuple:
        pt = _xform_pt(mat_v, tshapes[vid]["pt"])
        vkey = (vid, tuple(round(float(c), 8) for c in pt))
        if vkey not in model.vertices:
            model.vertices[vkey] = CellVertex(key=vkey, point=pt)
        return vkey

    def _register_edge(eid: int, mat_e: np.ndarray) -> tuple | None:
        ed = tshapes[eid]
        if ed["degen"] or ed["curve3d"] is None:
            return None
        ekey = (eid, _mat_key(mat_e))
        if ekey in model.edges:
            return ekey
        v_fwd = [_register_vertex(vi, mat_e @ locs[vl]) for vo, vi, vl in ed["subs"] if vo == "+"]
        v_rev = [_register_vertex(vi, mat_e @ locs[vl]) for vo, vi, vl in ed["subs"] if vo == "-"]
        if not v_fwd or not v_rev:
            return None
        cidx, cloc, t0, t1 = ed["curve3d"]
        world_curve = _transform_curve(curves[cidx], mat_e @ locs[cloc])
        model.edges[ekey] = CellEdge(
            key=ekey,
            v_start=v_fwd[0],
            v_end=v_rev[0],
            curve=world_curve,
            t_start=t0,
            t_end=t1,
        )
        return ekey

    def _register_face(fid: int, mat_f: np.ndarray) -> tuple:
        fkey = (fid, _mat_key(mat_f))
        if fkey in model.faces:
            return fkey
        fa = tshapes[fid]
        world_surf = _transform_surface(surfs[fa["surf"]], mat_f @ locs[fa["loc"]])
        loops: list[CellLoop] = []
        for w_ori, w_id, w_loc in fa["subs"]:
            m_w = mat_f @ locs[w_loc]
            wi = tshapes[w_id]
            raw_wire_edges: list[tuple[Any, bool, Any, Any]] = []
            edge_dir_counts: dict[Any, set[bool]] = defaultdict(set)
            for e_ori, e_id, e_loc in wi["subs"]:
                m_e = m_w @ locs[e_loc]
                ekey = _register_edge(e_id, m_e)
                if ekey is None:
                    continue
                eff_e = _compose_orient(w_ori, e_ori)
                fwd = eff_e == "+"
                ce = model.edges[ekey]
                sv, ev = (ce.v_start, ce.v_end) if fwd else (ce.v_end, ce.v_start)
                raw_wire_edges.append((ekey, fwd, sv, ev))
                edge_dir_counts[ekey].add(fwd)
            # Drop OCCT UV-seam edges on periodic surfaces (an edge traversed both
            # forward and reversed within the same wire): ACIS periodic faces (e.g.
            # full 360-deg cylinders) have no seam edge and separate top/bottom loops.
            seam_keys = {ek for ek, dirs in edge_dir_counts.items() if len(dirs) == 2}
            wire_edges = [item for item in raw_wire_edges if item[0] not in seam_keys]
            for cycle in _chain_wire_edges(wire_edges):
                loops.append(CellLoop(edges=cycle))
        model.faces[fkey] = CellFace(key=fkey, surface=world_surf, loops=loops)
        return fkey

    for idx_s, (s_ori, s_id, m_s) in enumerate(solid_refs):
        so = tshapes[s_id]
        cell_shells: list[list[tuple[Any, bool]]] = []
        for sh_ori, sh_id, sh_loc in so["subs"]:
            m_sh = m_s @ locs[sh_loc]
            ori_sh = _compose_orient(s_ori, sh_ori)
            sh = tshapes[sh_id]
            shell_faces: list[tuple[Any, bool]] = []
            for f_ori, f_id, f_loc in sh["subs"]:
                m_f = m_sh @ locs[f_loc]
                ori_f = _compose_orient(ori_sh, f_ori)
                fkey = _register_face(f_id, m_f)
                shell_faces.append((fkey, ori_f == "+"))
            if shell_faces:
                cell_shells.append(shell_faces)
        if cell_shells:
            model.cells.append(CellSolid(cell_id=idx_s, shells=cell_shells))

    # Prune edges and vertices that were only referenced by dropped seam edges
    used_edges = {ek for cf in model.faces.values() for lp in cf.loops for ek, _ in lp.edges}
    model.edges = {ek: ed for ek, ed in model.edges.items() if ek in used_edges}
    used_verts = {vk for ed in model.edges.values() for vk in (ed.v_start, ed.v_end)}
    model.vertices = {vk: v for vk, v in model.vertices.items() if vk in used_verts}

    return model


# ---------------------------------------------------------------------------
# ACIS Cellular Topology SAT Emitter
# ---------------------------------------------------------------------------


def _make_acis_curve(idg, edge: CellEdge, p_start: np.ndarray, p_end: np.ndarray) -> tuple[se.SATEntity, float, float]:
    """Build the ACIS curve record and ``(t_start, t_end)`` for a :class:`CellEdge`."""
    c = edge.curve
    if isinstance(c, LineGeom):
        vec = p_end - p_start
        length = float(np.linalg.norm(vec))
        if length > 1e-12:
            # Re-seat straight edge exactly on its start vertex so endpoint error is 0.0
            curve_ent = se.StraightCurve(idg.next_id(), Point(*p_start), Direction(*(vec / length)))
            return curve_ent, 0.0, length
        curve_ent = se.StraightCurve(idg.next_id(), Point(*c.origin), Direction(*c.direction))
        return curve_ent, edge.t_start, edge.t_end

    if isinstance(c, CircleGeom):
        # Ensure right-handed (xdir, ydir, axis) for ACIS ellipse-curve
        axis = c.axis if float(np.dot(np.cross(c.xdir, c.ydir), c.axis)) >= 0.0 else -c.axis
        pos = Axis2Placement3D(location=Point(*c.center), axis=Direction(*axis), ref_direction=Direction(*c.xdir))
        circ = geo_cu.Circle(position=pos, radius=c.radius)
        full_circle = abs((edge.t_end - edge.t_start) - 2.0 * math.pi) < 1e-7
        t0, t1 = (None, None) if full_circle else (edge.t_start, edge.t_end)
        return se.EllipseCurve(idg.next_id(), circ, t_start=t0, t_end=t1), edge.t_start, edge.t_end

    if isinstance(c, EllipseGeom):
        axis = c.axis if float(np.dot(np.cross(c.xdir, c.ydir), c.axis)) >= 0.0 else -c.axis
        pos = Axis2Placement3D(location=Point(*c.center), axis=Direction(*axis), ref_direction=Direction(*c.xdir))
        ell = geo_cu.Ellipse(position=pos, semi_axis1=c.major_radius, semi_axis2=c.minor_radius)
        full_ell = abs((edge.t_end - edge.t_start) - 2.0 * math.pi) < 1e-7
        t0, t1 = (None, None) if full_ell else (edge.t_start, edge.t_end)
        return se.EllipseCurve(idg.next_id(), ell, t_start=t0, t_end=t1), edge.t_start, edge.t_end

    if isinstance(c, BSplineCurveGeom):
        pts = [Point(*p) for p in c.control_points]
        common = dict(
            degree=c.degree,
            control_points_list=pts,
            curve_form=geo_cu.BSplineCurveForm.UNSPECIFIED,
            closed_curve=c.closed,
            self_intersect=False,
            knot_multiplicities=list(c.multiplicities),
            knots=list(c.knots),
            knot_spec=geo_cu.KnotType.UNSPECIFIED,
        )
        if c.weights is not None:
            gcu = geo_cu.RationalBSplineCurveWithKnots(weights_data=list(c.weights), **common)
        else:
            gcu = geo_cu.BSplineCurveWithKnots(**common)
        return se.IntCurve(idg.next_id(), gcu, sense="forward"), edge.t_start, edge.t_end

    raise TypeError(f"Unsupported curve type for ACIS export: {type(c).__name__}")


def _make_acis_surface(
    idg, surf: SurfaceGeom, flip_from_occt: bool
) -> tuple[se.SATEntity, Literal["forward", "reversed"]]:
    """Build the ACIS surface record and ``face.sense`` matching ``(-1 if flip_from_occt else +1) * occt_snorm``."""
    if isinstance(surf, PlaneGeom):
        # PlaneSurface normal is surf.normal == occt_snorm.
        ps = se.PlaneSurface(idg.next_id(), Point(*surf.origin), Direction(*surf.normal), Direction(*surf.xdir))
        return ps, ("reversed" if flip_from_occt else "forward")

    if isinstance(surf, CylinderGeom):
        # ACIS ConeSurface with cos=+1 ALWAYS has radially outward surface normal.
        # OCCT CylinderGeom normal is (handedness * radial_outward).
        # Desired ACIS face normal is ((-1 if flip else +1) * handedness * radial_outward).
        desired_outward = (surf.handedness >= 0) ^ flip_from_occt
        pos = Axis2Placement3D(
            location=Point(*surf.origin),
            axis=Direction(*surf.axis),
            ref_direction=Direction(*surf.xdir),
        )
        cyl = geo_su.CylindricalSurface(position=pos, radius=surf.radius)
        cs = se.ConeSurface(idg.next_id(), cyl, sense="forward", half_angle=0.0, u_sense="forward")
        return cs, ("forward" if desired_outward else "reversed")

    if isinstance(surf, ConeGeom):
        # ACIS ConeSurface with cos>0 has outward normal (cos*rad - sin*axis).
        # OCCT ConeGeom normal is handedness * (cos*rad - sin*axis).
        desired_outward = (surf.handedness >= 0) ^ flip_from_occt
        pos = Axis2Placement3D(
            location=Point(*surf.origin),
            axis=Direction(*surf.axis),
            ref_direction=Direction(*surf.xdir),
        )
        cyl_like = geo_su.CylindricalSurface(position=pos, radius=surf.radius)
        cs = se.ConeSurface(idg.next_id(), cyl_like, sense="forward", half_angle=surf.semi_angle, u_sense="forward")
        return cs, ("forward" if desired_outward else "reversed")

    if isinstance(surf, BSplineSurfaceGeom):
        pts = [[Point(*p) for p in row] for row in surf.control_points]
        common = dict(
            u_degree=surf.u_degree,
            v_degree=surf.v_degree,
            control_points_list=pts,
            surface_form=geo_su.BSplineSurfaceForm.UNSPECIFIED,
            u_closed=surf.u_closed,
            v_closed=surf.v_closed,
            self_intersect=False,
            u_multiplicities=list(surf.u_multiplicities),
            v_multiplicities=list(surf.v_multiplicities),
            u_knots=list(surf.u_knots),
            v_knots=list(surf.v_knots),
            knot_spec=geo_cu.KnotType.UNSPECIFIED,
        )
        if surf.weights is not None:
            gsu = geo_su.RationalBSplineSurfaceWithKnots(weights_data=[list(r) for r in surf.weights], **common)
        else:
            gsu = geo_su.BSplineSurfaceWithKnots(**common)
        ss = se.SplineSurface(idg.next_id(), gsu, sense="reversed" if flip_from_occt else "forward")
        return ss, "forward"

    raise TypeError(f"Unsupported surface type for ACIS export: {type(surf).__name__}")


def _cell_components(model: CellularModel) -> list[list[int]]:
    """Group cell indices into connected components (cells sharing any face, edge, or vertex)."""
    n_cells = len(model.cells)
    parent = list(range(n_cells))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    v_owner: dict[Any, int] = {}
    for ci, cell in enumerate(model.cells):
        for sh in cell.shells:
            for fkey, _ in sh:
                face = model.faces[fkey]
                for lp in face.loops:
                    for ekey, _ in lp.edges:
                        ed = model.edges[ekey]
                        for vk in (ed.v_start, ed.v_end):
                            prev = v_owner.get(vk)
                            if prev is None:
                                v_owner[vk] = ci
                            else:
                                union(prev, ci)

    groups: dict[int, list[int]] = defaultdict(list)
    for ci in range(n_cells):
        groups[find(ci)].append(ci)
    return list(groups.values())


def _loop_signed_area_or_extent(model: CellularModel, face: CellFace, loop: CellLoop, flip_from_occt: bool) -> float:
    """Approximate bounding diagonal of a loop (larger loop is the outer periphery)."""
    pts: list[np.ndarray] = []
    for ekey, _ in loop.edges:
        ed = model.edges[ekey]
        pts.extend(_edge_box_points(ed, model.vertices[ed.v_start].point, model.vertices[ed.v_end].point))
    if not pts:
        return 0.0
    arr = np.asarray(pts, dtype=float)
    return float(np.linalg.norm(arr.max(axis=0) - arr.min(axis=0)))


def _order_coedges_radially(
    edge: CellEdge,
    entries: list[tuple[se.CoEdge, CellFace, bool]],
) -> list[se.CoEdge]:
    """Order coedges sharing an edge counter-clockwise about the edge's forward tangent.

    Each entry is ``(se_coedge, cell_face, flip_from_occt)``.
    For every coedge, the inward surface tangent at the edge midpoint is
    ``inward = acis_fnorm(mid) x ctan``, where ``ctan = +axis`` if the coedge runs
    forward along the edge and ``-axis`` if reversed.
    """
    if len(entries) <= 2:
        return [e[0] for e in entries]

    t_mid = 0.5 * (edge.t_start + edge.t_end)
    p_mid = _eval_curve(edge.curve, t_mid)
    axis = _eval_curve_tangent(edge.curve, t_mid, edge.t_start, edge.t_end)

    seed = np.array([1.0, 0.0, 0.0]) if abs(axis[0]) < 0.9 else np.array([0.0, 1.0, 0.0])
    ref = _unit(np.cross(axis, seed))
    ortho = _unit(np.cross(axis, ref))

    keyed: list[tuple[float, float, int, se.CoEdge]] = []
    for idx, (ce, cf, flip) in enumerate(entries):
        snorm = _surface_normal_occt(cf.surface, p_mid)
        fnorm = -snorm if flip else snorm
        ctan = axis if ce.orientation == "forward" else -axis
        inward = np.cross(fnorm, ctan)
        inward = inward - float(np.dot(inward, axis)) * axis
        norm_in = float(np.linalg.norm(inward))
        if norm_in > 1e-12:
            inward = inward / norm_in
            ang = math.atan2(float(np.dot(inward, ortho)), float(np.dot(inward, ref)))
            # Tie-breaker for tangent faces (same inward direction): signed curvature
            # in the direction of increasing angle (+axis x inward).
            up_dir = np.cross(axis, inward)
            curv = _surface_signed_curvature_along(cf.surface, p_mid, inward, up_dir)
        else:
            ang = 0.0
            curv = 0.0
        # Quantize angle slightly only for exact tangency tie-breaking
        keyed.append((ang, curv, idx, ce))

    # Sort primarily by angle; if two angles differ by < 1e-6 rad, sort by curvature
    keyed.sort(key=lambda item: (round(item[0], 6), item[1], item[2]))
    return [item[3] for item in keyed]


def cellular_model_to_sat_writer(
    model: CellularModel,
    *,
    unit: Literal["m", "mm"] = "m",
    include_transform: bool = True,
) -> SatWriter:
    """Convert a :class:`CellularModel` into an ACIS Cellular Topology :class:`SatWriter`."""
    if not model.cells:
        raise ValueError("CellularModel has no cells")

    header = CELLULAR_HEADER_M if unit == "m" else CELLULAR_HEADER_MM
    sw = SatWriter(part=None, header=header)
    idg = sw.id_generator

    # Map every face -> list of (cell_idx, shell_idx, same_sense_in_cell)
    face_uses: dict[Any, list[tuple[int, int, bool]]] = defaultdict(list)
    for ci, cell in enumerate(model.cells):
        for si, sh in enumerate(cell.shells):
            for fkey, same_sense in sh:
                face_uses[fkey].append((ci, si, same_sense))

    for fkey, uses in face_uses.items():
        if len(uses) > 2:
            raise ValueError(f"Face {fkey!r} is referenced by {len(uses)} cells (expected 1 or 2)")
        if len(uses) == 2 and uses[0][2] == uses[1][2]:
            raise ValueError(
                f"Shared internal face {fkey!r} has identical orientation ({uses[0][2]}) in both cells; "
                "adjacent cells must have opposite orientations on shared faces"
            )

    # Create vertices and edges once (shared globally across the body)
    v_map: dict[Any, se.Vertex] = {}
    for vkey, cv in model.vertices.items():
        sp = se.SatPoint(idg.next_id(), Point(*cv.point))
        sv = se.Vertex(idg.next_id(), None, sp)
        v_map[vkey] = sv
        sw.add_entity(sp)
        sw.add_entity(sv)

    e_map: dict[Any, se.Edge] = {}
    e_box_pts: dict[Any, list[np.ndarray]] = {}
    for ekey, ce in model.edges.items():
        p_start = model.vertices[ce.v_start].point
        p_end = model.vertices[ce.v_end].point
        curve_ent, t0, t1 = _make_acis_curve(idg, ce, p_start, p_end)
        sw.add_entity(curve_ent)
        pts = _edge_box_points(ce, p_start, p_end)
        e_box_pts[ekey] = pts
        ebbox = _bbox_from_points(pts)
        se_edge = se.Edge(
            idg.next_id(),
            v_map[ce.v_start],
            v_map[ce.v_end],
            None,
            curve_ent,
            start_pt=Point(*p_start),
            end_pt=Point(*p_end),
            t_start=t0,
            t_end=t1,
            box=ebbox,
        )
        e_map[ekey] = se_edge
        sw.add_entity(se_edge)
        for sv in (v_map[ce.v_start], v_map[ce.v_end]):
            if sv.edge is None:
                sv.edge = se_edge

    # Overall body bounding box (including arc bulges)
    all_pts = [p for pts in e_box_pts.values() for p in pts]
    if not all_pts:
        all_pts = [cv.point for cv in model.vertices.values()]
    body_bbox = _bbox_from_points(all_pts)

    xform = se.Transform(idg.next_id()) if include_transform else None
    body = se.Body(idg.next_id(), None, list(body_bbox), transform=xform)
    sw.add_entity(body)
    if xform is not None:
        sw.add_entity(xform)
    sw.body = body

    # Coedge collector for radial partner rings: ekey -> [(se_coedge, cell_face, flip_from_occt)]
    coedges_on_edge: dict[Any, list[tuple[se.CoEdge, CellFace, bool]]] = defaultdict(list)
    # Vertex -> incident edges and face-edge adjacency (for non-manifold vertex detection)
    vert_edges: dict[Any, set[Any]] = defaultdict(set)
    face_edge_sets: list[set[Any]] = []

    components = _cell_components(model)
    lumps: list[se.Lump] = []

    for comp_cells in components:
        # Collect unique faces belonging to this connected component
        comp_face_keys: list[Any] = []
        seen_f: set[Any] = set()
        for ci in comp_cells:
            for sh in model.cells[ci].shells:
                for fkey, _ in sh:
                    if fkey not in seen_f:
                        seen_f.add(fkey)
                        comp_face_keys.append(fkey)

        comp_pts: list[np.ndarray] = []
        for fkey in comp_face_keys:
            for lp in model.faces[fkey].loops:
                for ekey, _ in lp.edges:
                    comp_pts.extend(e_box_pts[ekey])
        lump_bbox = _bbox_from_points(comp_pts)

        lump = se.Lump(idg.next_id(), None, body, list(lump_bbox))
        shell = se.Shell(idg.next_id(), None, lump, list(lump_bbox))
        lump.shell = shell
        sw.add_entity(lump)
        sw.add_entity(shell)
        lumps.append(lump)

        # Build ACIS faces, loops, coedges, surfaces, and cface_ptr attributes
        se_face_map: dict[Any, se.Face] = {}
        cface_ptr_map: dict[Any, se.CFacePtrAttrib] = {}
        face_flip_map: dict[Any, bool] = {}
        se_faces_in_shell: list[se.Face] = []

        for fkey in comp_face_keys:
            cf = model.faces[fkey]
            uses = face_uses[fkey]
            if len(uses) == 1:
                # Boundary face: ACIS single face normal MUST point outward from the cell.
                # Outward normal = (+1 if same_sense else -1) * occt_snorm.
                flip_from_occt = not uses[0][2]
                sides: Literal["single", "double"] = "single"
                containment: Literal["in", "out"] = "out"
            else:
                # Shared internal face: keep canonical OCCT surface normal; cell with
                # same_sense=True gets cface sense=0 (back), same_sense=False gets sense=1 (front).
                flip_from_occt = False
                sides = "double"
                containment = "in"

            face_flip_map[fkey] = flip_from_occt
            surf_rec, face_sense = _make_acis_surface(idg, cf.surface, flip_from_occt)
            sw.add_entity(surf_rec)

            # Face bounding box from all its loop edges
            f_pts = [p for lp in cf.loops for ekey, _ in lp.edges for p in e_box_pts[ekey]]
            face_bbox = _bbox_from_points(f_pts)

            se_face = se.Face(
                idg.next_id(),
                None,
                shell,
                None,
                surf_rec,
                sense=face_sense,
                bbox3d=face_bbox,
                sides=sides,
                containment=containment,
            )
            cface_ptr = se.CFacePtrAttrib(idg.next_id(), se_face)
            se_face.name = cface_ptr
            sw.add_entity(se_face)
            sw.add_entity(cface_ptr)
            se_face_map[fkey] = se_face
            cface_ptr_map[fkey] = cface_ptr
            se_faces_in_shell.append(se_face)

            # Order loops: largest extent first (outer periphery), then interior holes
            ordered_loops = sorted(
                cf.loops,
                key=lambda lp: _loop_signed_area_or_extent(model, cf, lp, flip_from_occt),
                reverse=True,
            )

            se_loops: list[se.Loop] = []
            f_edge_set: set[Any] = set()
            for lp_idx, lp in enumerate(ordered_loops):
                if not lp.edges:
                    continue
                lp_pts = [p for ekey, _ in lp.edges for p in e_box_pts[ekey]]
                lp_bbox = _bbox_from_points(lp_pts)
                # Set periphery on the outer loop for planar faces (and single-loop conical
                # faces); leave inner hole loops and multi-loop periodic cylinder loops as
                # `unknown` so ACIS classifies them natively.
                is_periph = (lp_idx == 0 and isinstance(surf_rec, se.PlaneSurface)) or (
                    lp_idx == 0 and len(ordered_loops) == 1 and isinstance(surf_rec, se.ConeSurface)
                )
                periph_surf = surf_rec if is_periph else None
                se_loop = se.Loop(
                    idg.next_id(),
                    None,
                    lp_bbox,
                    face=se_face,
                    periphery_plane=periph_surf,
                    periphery_reversed=(face_sense == "reversed"),
                )
                sw.add_entity(se_loop)

                # If we flipped the face relative to OCCT, reverse the loop traversal
                # and flip every coedge sense so (acis_fnorm x ctan) still points inward!
                loop_edges = [(ek, not fwd) for ek, fwd in reversed(lp.edges)] if flip_from_occt else list(lp.edges)

                se_coedges: list[se.CoEdge] = []
                for ekey, fwd in loop_edges:
                    se_edge = e_map[ekey]
                    coedge = se.CoEdge(
                        idg.next_id(),
                        None,
                        None,
                        se_edge,
                        se_loop,
                        "forward" if fwd else "reversed",
                    )
                    if se_edge.coedge is None:
                        se_edge.coedge = coedge
                    sw.add_entity(coedge)
                    se_coedges.append(coedge)
                    coedges_on_edge[ekey].append((coedge, cf, flip_from_occt))
                    f_edge_set.add(ekey)
                    ce_obj = model.edges[ekey]
                    vert_edges[ce_obj.v_start].add(ekey)
                    vert_edges[ce_obj.v_end].add(ekey)

                for j, ce_ent in enumerate(se_coedges):
                    ce_ent.next_coedge = se_coedges[(j + 1) % len(se_coedges)]
                    ce_ent.prev_coedge = se_coedges[j - 1]
                se_loop.coedge = se_coedges[0]
                se_loops.append(se_loop)

            face_edge_sets.append(f_edge_set)
            for j in range(len(se_loops) - 1):
                se_loops[j].next_loop = se_loops[j + 1]
            se_face.loop = se_loops[0] if se_loops else None

        # Chain faces in shell
        for j in range(len(se_faces_in_shell) - 1):
            se_faces_in_shell[j].next_face = se_faces_in_shell[j + 1]
        shell.face = se_faces_in_shell[0] if se_faces_in_shell else None

        # Build Cellular Topology records: Cell3d -> CShell -> CFace (+ CFacePtrAttrib links)
        se_cells: list[se.Cell3d] = []
        for ci in comp_cells:
            cell_obj = model.cells[ci]
            se_cell = se.Cell3d(idg.next_id(), lump, None)
            sw.add_entity(se_cell)
            se_cells.append(se_cell)

            se_cshells: list[se.CShell] = []
            for sh in cell_obj.shells:
                se_cshell = se.CShell(idg.next_id(), None, se_cell)
                sw.add_entity(se_cshell)
                se_cshells.append(se_cshell)

                se_cfaces: list[se.CFace] = []
                for fkey, same_sense in sh:
                    se_face = se_face_map[fkey]
                    flip = face_flip_map[fkey]
                    # Cell's outward normal agrees with ACIS face normal iff (same_sense != flip).
                    # sense=0: outward normal == +acis_fnorm -> back_cface slot (slot 2)
                    # sense=1: outward normal == -acis_fnorm -> front_cface slot (slot 1)
                    agrees_with_acis = same_sense != flip
                    cf_sense: Literal[0, 1] = 0 if agrees_with_acis else 1
                    cface = se.CFace(idg.next_id(), se_cshell, se_face, sense=cf_sense)
                    sw.add_entity(cface)
                    se_cfaces.append(cface)

                    ptr = cface_ptr_map[fkey]
                    if cf_sense == 0:
                        ptr.back_cface = cface
                    else:
                        ptr.front_cface = cface

                for j in range(len(se_cfaces) - 1):
                    se_cfaces[j].next_cface = se_cfaces[j + 1]
                se_cshell.cface = se_cfaces[0] if se_cfaces else None

            for j in range(len(se_cshells) - 1):
                se_cshells[j].next_cshell = se_cshells[j + 1]
            se_cell.cshell = se_cshells[0] if se_cshells else None

        for j in range(len(se_cells) - 1):
            se_cells[j].next_cell = se_cells[j + 1]

        cell_ptr = se.CellPtrAttrib(idg.next_id(), lump, se_cells[0])
        lump.attrib = cell_ptr
        sw.add_entity(cell_ptr)

    for j in range(len(lumps) - 1):
        lumps[j].next_lump = lumps[j + 1]
    body.lump = lumps[0]
    sw.lump = lumps[0]
    sw.shell = lumps[0].shell

    # Link radial partner rings on every edge
    for ekey, entries in coedges_on_edge.items():
        if len(entries) < 2:
            continue
        ordered = _order_coedges_radially(model.edges[ekey], entries)
        for cur, nxt in zip(ordered, ordered[1:] + ordered[:1]):
            cur.partner = nxt
        e_map[ekey].coedge = ordered[0]

    # Non-manifold pinch vertex check: if incident edges at a vertex split into >1
    # face-connected component, emit VertEdgeAttribute naming one edge per region.
    edge_adj: dict[Any, set[Any]] = defaultdict(set)
    for eset in face_edge_sets:
        elist = list(eset)
        for a_idx, ea in enumerate(elist):
            for eb in elist[a_idx + 1 :]:
                edge_adj[ea].add(eb)
                edge_adj[eb].add(ea)

    for vkey, inc_edges in vert_edges.items():
        if len(inc_edges) < 2:
            continue
        unvisited = set(inc_edges)
        regions: list[Any] = []
        while unvisited:
            start = next(iter(unvisited))
            regions.append(start)
            stack = [start]
            unvisited.remove(start)
            while stack:
                cur = stack.pop()
                for nb in edge_adj.get(cur, ()):
                    if nb in unvisited:
                        unvisited.remove(nb)
                        stack.append(nb)
        if len(regions) > 1:
            sv = v_map[vkey]
            sv.edge = None
            vea = se.VertEdgeAttribute(idg.next_id(), sv, [e_map[ek] for ek in regions])
            sv.attrib = vea
            sw.add_entity(vea)

    sw.renumber()
    return sw


# ---------------------------------------------------------------------------
# High-level convenience API
# ---------------------------------------------------------------------------


def brep_to_cellular_sat(brep_text: str, *, unit: Literal["m", "mm"] = "m") -> SatWriter:
    """Parse OCCT ASCII BREP text of a partitioned multi-cell solid and return a CT :class:`SatWriter`."""
    model = parse_occt_brep(brep_text)
    return cellular_model_to_sat_writer(model, unit=unit)


def write_brep_to_cellular_sat(
    brep_path: str | Path,
    sat_path: str | Path,
    *,
    unit: Literal["m", "mm"] = "m",
) -> dict[str, Any]:
    """Convert an OCCT ``.brep`` file directly to an ACIS Cellular Topology ``.sat`` file."""
    brep_text = Path(brep_path).read_text(encoding="utf-8")
    model = parse_occt_brep(brep_text)
    sw = cellular_model_to_sat_writer(model, unit=unit)
    out = Path(sat_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sw.write(out)

    face_uses: dict[Any, int] = defaultdict(int)
    for cell in model.cells:
        for sh in cell.shells:
            for fkey, _ in sh:
                face_uses[fkey] += 1

    return {
        "ok": True,
        "sat": str(out),
        "unit": unit,
        "cells": len(model.cells),
        "faces": len(model.faces),
        "shared_internal_faces": sum(1 for c in face_uses.values() if c == 2),
        "boundary_faces": sum(1 for c in face_uses.values() if c == 1),
        "edges": len(model.edges),
        "vertices": len(model.vertices),
        "records": len(sw.entities),
    }


def shape_to_cellular_sat(backend, shape, *, unit: Literal["m", "mm"] = "m") -> SatWriter:
    """Convert a backend shape handle (CompSolid / Compound of glued solids) to a CT :class:`SatWriter`."""
    brep_text = backend.serialize(shape)
    return brep_to_cellular_sat(brep_text, unit=unit)


def export_cellular_sat(
    backend,
    shape,
    out_path: str | Path,
    *,
    unit: Literal["m", "mm"] = "m",
) -> dict[str, Any]:
    """Serialize a glued multi-cell backend shape to an ACIS Cellular Topology ``.sat`` file."""
    brep_text = backend.serialize(shape)
    model = parse_occt_brep(brep_text)
    sw = cellular_model_to_sat_writer(model, unit=unit)
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    sw.write(out)

    face_uses: dict[Any, int] = defaultdict(int)
    for cell in model.cells:
        for sh in cell.shells:
            for fkey, _ in sh:
                face_uses[fkey] += 1

    return {
        "ok": True,
        "sat": str(out),
        "unit": unit,
        "cells": len(model.cells),
        "faces": len(model.faces),
        "shared_internal_faces": sum(1 for c in face_uses.values() if c == 2),
        "boundary_faces": sum(1 for c in face_uses.values() if c == 1),
        "edges": len(model.edges),
        "vertices": len(model.vertices),
        "records": len(sw.entities),
    }


__all__ = [
    "BSplineCurveGeom",
    "BSplineSurfaceGeom",
    "CELLULAR_HEADER_M",
    "CELLULAR_HEADER_MM",
    "CellEdge",
    "CellFace",
    "CellLoop",
    "CellSolid",
    "CellVertex",
    "CellularModel",
    "CircleGeom",
    "ConeGeom",
    "CylinderGeom",
    "EllipseGeom",
    "LineGeom",
    "PlaneGeom",
    "brep_to_cellular_sat",
    "cellular_model_to_sat_writer",
    "export_cellular_sat",
    "parse_occt_brep",
    "shape_to_cellular_sat",
    "write_brep_to_cellular_sat",
]
