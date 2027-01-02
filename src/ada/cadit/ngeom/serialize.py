"""Serialize ``ada.geom`` geometry into the NGEOM binary buffer (spec v1).

The buffer is the contract with adacpp's neutral geometry layer (no adacpp import here). See
the neutral-geometry schema spec for the wire format and tag catalog.
"""

from __future__ import annotations

import functools
import math
import re
import struct
from collections import Counter
from typing import Iterable

import numpy as np

import ada.geom.curves as cu
import ada.geom.surfaces as su

NGEOM_VERSION = 1

# Per-face coverage for THIS path. The OCC backend has an equivalent counter
# (ada.occ.geom.surfaces.FACE_COVERAGE_STATS), but it only fires when OCC builds the shell — on the
# adacpp stream path (the default) nothing counted, so the run summary reported a face_coverage of
# total=0 and called it 100%. A face that cannot be mapped is skipped for robustness
# (connected_face_set), which is the right call for a whole-file conversion and the wrong one to do
# SILENTLY: 26 of the Ventilator's 305 faces — a third of its surface — left on the floor under a
# green check. Keys: "total", "built", "dropped"; drop reasons are counted separately so the caller
# can summarize instead of logging per face.
FACE_STATS: Counter = Counter()
FACE_DROP_REASONS: Counter = Counter()

# Root-level (whole-geometry) drops. ``connected_face_set`` counts individual faces, but an
# entire root geometry whose top-level type isn't mappable (``_dispatch`` -> _Unsupported) was
# skipped SILENTLY in ``serialize_geometries`` with no counter — a whole solid could leave the
# stream with nothing recorded, the same silent-drop class the per-face counters exist to expose.
# Keys: "total", "built", "dropped"; reasons tallied by (geometry type, exception).
ROOT_STATS: Counter = Counter()
ROOT_DROP_REASONS: Counter = Counter()


def consume_face_stats() -> dict[str, int]:
    """Return and reset this process's per-face serialization counters."""
    out = dict(FACE_STATS)
    FACE_STATS.clear()
    return out


def consume_face_drop_reasons() -> dict[str, int]:
    """Return and reset the per-reason tally of faces this path could not serialize."""
    out = dict(FACE_DROP_REASONS)
    FACE_DROP_REASONS.clear()
    return out


def consume_root_stats() -> dict[str, int]:
    """Return and reset this process's per-root (whole-geometry) serialization counters."""
    out = dict(ROOT_STATS)
    ROOT_STATS.clear()
    return out


def consume_root_drop_reasons() -> dict[str, int]:
    """Return and reset the per-reason tally of root geometries this path could not serialize."""
    out = dict(ROOT_DROP_REASONS)
    ROOT_DROP_REASONS.clear()
    return out


# Arrays shorter than this serialize via per-scalar ``struct.pack`` (faster than building a numpy
# array); longer arrays go through ``numpy.tobytes()`` (the B-spline / polyline bulk path).
_BULK_MIN = 16


def _sample_arc(start, mid, end, n: int = 24) -> list:
    """Sample a 3-point circular arc (IFC ArcLine) into an ordered polyline start->mid->end.
    Falls back to the 3 raw points if the points are (near-)collinear."""

    # A profile's ArcLine (I/T/... section fillet) carries 2D points; np.cross of two 2D vectors is
    # a SCALAR, and the circumcenter math below then does np.cross(vec, scalar) -> "array has zero
    # dimension". Lift to 3D (z=0) so the cross products stay vector-valued.
    def _v3(p):
        p = np.asarray(p, float).ravel()
        return (
            p if p.shape[0] == 3 else np.array([p[0] if p.shape[0] > 0 else 0.0, p[1] if p.shape[0] > 1 else 0.0, 0.0])
        )

    start, mid, end = _v3(start), _v3(mid), _v3(end)
    p0, p1, p2 = start, mid, end
    a, b = p1 - p0, p2 - p0
    n_vec = np.cross(a, b)
    nn = np.linalg.norm(n_vec)
    if nn < 1e-12:
        return [start, mid, end]  # collinear -> straight
    # circumcenter (in 3D, via the perpendicular-bisector formula)
    a2, b2 = a @ a, b @ b
    center = p0 + (np.cross((a2 * b - b2 * a), n_vec)) / (2.0 * nn * nn)
    nhat = n_vec / nn
    u = p0 - center
    r = np.linalg.norm(u)
    if r < 1e-12:
        return [start, mid, end]
    uhat = u / r
    vhat = np.cross(nhat, uhat)

    def ang(p):
        d = np.asarray(p, float) - center
        return np.arctan2(d @ vhat, d @ uhat)

    t0, tm, t1 = ang(p0), ang(p1), ang(p2)
    tau = 2.0 * np.pi
    # choose the sweep direction that passes through the midpoint
    t1f = t1 + (tau if t1 < t0 else 0.0)
    tmf = tm + (tau if tm < t0 else 0.0)
    if not (t0 <= tmf <= t1f):  # mid not on the CCW side -> go clockwise
        t1f = t1 - (tau if t1 > t0 else 0.0)
    pts = []
    for i in range(n + 1):
        t = t0 + (t1f - t0) * i / n
        pts.append(center + r * (np.cos(t) * uhat + np.sin(t) * vhat))
    pts[0], pts[-1] = np.asarray(start, float), np.asarray(end, float)
    return pts


def _sample_trimmed_curve(tc, n: int = 24) -> list:
    """Sample a TrimmedCurve — a conic arc (circle/ellipse) or a line segment — start->end into an
    ordered point list. Conic trims are angles in radians (the reader normalized the file's plane
    -angle unit); a Cartesian-point trim is projected back to its angle."""
    import ada.geom.curves as _cu

    basis = tc.basis_curve
    if isinstance(basis, (_cu.Circle, _cu.Ellipse)):
        pos = basis.position
        loc = np.asarray(pos.location, float)
        ref = np.asarray(pos.ref_direction, float)
        ref = ref / (np.linalg.norm(ref) or 1.0)
        axis = np.asarray(pos.axis, float)
        axis = axis / (np.linalg.norm(axis) or 1.0)
        y = np.cross(axis, ref)
        a = float(getattr(basis, "radius", None) or basis.semi_axis1)
        b = float(getattr(basis, "radius", None) or basis.semi_axis2)

        def _angle(trim):
            if isinstance(trim, (int, float)):
                return float(trim)
            d = np.asarray(trim, float) - loc  # Cartesian point -> its parametric angle
            return float(np.arctan2((d @ y) / (b or 1.0), (d @ ref) / (a or 1.0)))

        t1, t2 = _angle(tc.trim1), _angle(tc.trim2)
        if tc.sense_agreement:
            if t2 <= t1:
                t2 += 2.0 * np.pi
        elif t2 >= t1:
            t2 -= 2.0 * np.pi
        return [loc + a * np.cos(t) * ref + b * np.sin(t) * y for t in np.linspace(t1, t2, n + 1)]
    if isinstance(basis, _cu.Line):
        p0 = np.asarray(basis.pnt, float)
        d = np.asarray(basis.dir, float)

        def _pt(trim):
            return (p0 + float(trim) * d) if isinstance(trim, (int, float)) else np.asarray(trim, float)

        endpoints = [_pt(tc.trim1), _pt(tc.trim2)]
        return endpoints if tc.sense_agreement else endpoints[::-1]  # False = reversed trim direction
    raise _Unsupported(f"trimmed-curve basis {type(basis).__name__}")


def _composite_curve_loop_points(cc) -> list:
    """Ordered boundary points of an IfcCompositeCurve profile boundary — sample each segment's
    parent curve (trimmed conic / line / polyline), honour ``same_sense``, and chain, dropping the
    shared join point so the POLY_LOOP closes cleanly."""
    import ada.geom.curves as _cu

    def _p3(x):
        x = np.asarray(x, float).ravel()
        return np.array([x[0], x[1], x[2] if x.shape[0] > 2 else 0.0])

    pts: list = []
    for seg in cc.segments:
        p = seg.parent_curve
        if isinstance(p, _cu.TrimmedCurve):
            spts = [_p3(x) for x in _sample_trimmed_curve(p)]
        elif isinstance(p, _cu.PolyLine):
            spts = [_p3(x) for x in p.points]
        elif isinstance(p, _cu.ArcLine):
            spts = [_p3(x) for x in _sample_arc(p.start, p.midpoint, p.end)]
        else:
            raise _Unsupported(f"composite-curve segment {type(p).__name__}")
        if not getattr(seg, "same_sense", True):
            spts = spts[::-1]
        if pts and np.linalg.norm(pts[-1] - spts[0]) < 1e-7:
            spts = spts[1:]
        pts.extend(spts)
    if len(pts) > 1 and np.linalg.norm(pts[0] - pts[-1]) < 1e-7:
        pts.pop()
    return [(float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0) for p in pts]


# tag catalog (spec §3)
_PLACEMENT3 = 1
_PLACEMENT1 = 2
_LINE = 10
_POLYLINE = 11
_HYPERBOLA = 12
_PARABOLA = 13
_COMPOSITE_CURVE = 14
_CIRCLE = 20
_ELLIPSE = 21
_BSPLINE_CURVE = 22
_TRIMMED_CURVE = 24
_PLANE = 40
_CYLINDER = 41
_CONE = 42
_SPHERE = 43
_TORUS = 44
_BSPLINE_SURFACE = 45
_SURF_LIN_EXTRUSION = 46
_SURF_REVOLUTION = 47
# solids (50-59) — swept/CSG solids mapped to ifcopenshell taxonomy items
_EXTRUDED_AREA_SOLID = 50
_REVOLVED_AREA_SOLID = 51
_BOOLEAN_RESULT = 52
_SPHERE_SOLID = 53
_FIXED_REF_SWEPT_SOLID = 54
_EDGE_CURVE = 60
_ORIENTED_EDGE = 61
_EDGE_LOOP = 62
_POLY_LOOP = 63
_FACE_BOUND = 64
_FACE_SURFACE = 65
_CONNECTED_FACE_SET = 66
# 67 CURVE_SET is C++-only. 68: a body that is already triangles -- [n_pos][n_pos x vec3][n_idx]
# [n_idx x i32], 0-based corners. Only emitted when the encoder is asked for mesh kinds (the mesh
# writers draw it; the STEP / IFC record writers do not).
_TRI_MESH = 68


def mesh_record_tags() -> frozenset[int]:
    """The NGEOM root kinds this adacpp's mesh writers draw (empty when it cannot say)."""
    try:
        import adacpp.cad as _cad

        return frozenset(int(t) for t in _cad.ngeom_mesh_record_tags())
    except Exception:  # noqa: BLE001 - an adacpp without the query predates TRI_MESH
        return frozenset()


def tri_mesh_supported() -> bool:
    return _TRI_MESH in mesh_record_tags()


def _xyz(p) -> tuple[float, float, float]:
    # IFC readers occasionally emit a 2D point — the z is dropped when it's 0, e.g. a polyline
    # edge lying in the z=0 plane (one edge of a face whose other edges came through 3D). Treat
    # the missing component as 0 (it was 0) instead of IndexError-crashing the whole serialize.
    try:
        z = float(p[2])
    except IndexError:
        z = 0.0
    return (float(p[0]), float(p[1]), z)


class _Encoder:
    def __init__(self, mesh_kinds: bool = False):
        # mesh_kinds: emit TRI_MESH for geometry that is already a mesh (TriangulatedFaceSet /
        # PolygonalFaceSet). Only the mesh writers draw it, so it is opt-in per caller.
        self.mesh_kinds = bool(mesh_kinds)
        self._records: list[tuple[int, bytes]] = []
        self._memo: dict[int, int] = {}  # id(obj) -> record index
        # What is in the memo stays alive: the curves of a parametric profile and the plane of a plain face are made
        # here, and the id() of one that is gone is that of the next, which would get its record.
        self._pinned: list = []

    def _add(self, tag: int, payload: bytes) -> int:
        idx = len(self._records)
        self._records.append((tag, payload))
        return idx

    # --- scalar/array helpers ----------------------------------------------------------
    @staticmethod
    def i32(v: int) -> bytes:
        return struct.pack("<i", int(v))

    @staticmethod
    def f64(v: float) -> bytes:
        return struct.pack("<d", float(v))

    def v3(self, p) -> bytes:
        x, y, z = _xyz(p)
        return struct.pack("<ddd", x, y, z)

    def f64s(self, xs: Iterable[float]) -> bytes:
        xs = list(xs)
        return self.i32(len(xs)) + self._f64_raw(xs)

    def i32s(self, xs: Iterable[int]) -> bytes:
        xs = list(xs)
        return self.i32(len(xs)) + self._i32_raw(xs)

    # --- bulk array helpers ------------------------------------------------------------
    # Vectorize the large geometry arrays (B-spline control grids, knots, polylines, big
    # connected-face-set lists) with ``numpy.tobytes()`` instead of per-scalar ``struct.pack`` +
    # ``b"".join`` (~600 calls for a 100-pt B-spline). Wire format is unchanged: numpy ``<f8``/
    # ``<i4`` little-endian bytes are byte-for-byte identical to ``struct.pack("<d"/"<i")``. Arrays
    # below ``_BULK_MIN`` keep the per-scalar path. Crucially, the *per-face* tiny index lists
    # (a face's 1-2 bounds, an edge-loop's handful of edge refs) are joined inline at the call site
    # rather than via these helpers — on a B-rep model that path runs millions of times and the
    # helper's call+guard overhead was measured to slightly *regress* the large reference assembly (the bulk win only
    # materializes on genuinely large arrays / NURBS-heavy geometry).
    @staticmethod
    def _f64_raw(xs) -> bytes:
        """Raw little-endian f64 bytes (no count prefix) for a 1-D float sequence."""
        xs = xs if isinstance(xs, list) else list(xs)
        if len(xs) < _BULK_MIN:
            return b"".join(struct.pack("<d", float(x)) for x in xs)
        return np.ascontiguousarray(np.asarray(xs, dtype="<f8")).tobytes()

    @staticmethod
    def _i32_raw(xs) -> bytes:
        """Raw little-endian i32 bytes (no count prefix) for a 1-D int sequence."""
        xs = xs if isinstance(xs, list) else list(xs)
        if len(xs) < _BULK_MIN:
            return b"".join(struct.pack("<i", int(x)) for x in xs)
        return np.ascontiguousarray(np.asarray(xs, dtype="<i4")).tobytes()

    def _v3_raw(self, pts) -> bytes:
        """Raw little-endian f64 bytes for a sequence of 3D points, ``(n,3)`` row-major.
        Falls back to the per-point ``v3`` path for small, ragged or 2D inputs (IFC sometimes
        drops a zero z) — byte-for-byte identical to the old ``b"".join(v3(p) ...)``."""
        pts = pts if isinstance(pts, list) else list(pts)
        if len(pts) < _BULK_MIN:
            return b"".join(self.v3(p) for p in pts)
        try:
            arr = np.asarray(pts, dtype=np.float64)
        except (ValueError, TypeError):
            arr = None
        if arr is None or arr.ndim != 2 or arr.shape[1] != 3:
            return b"".join(self.v3(p) for p in pts)  # ragged / 2D → exact old path
        return np.ascontiguousarray(arr, dtype="<f8").tobytes()

    # --- placements --------------------------------------------------------------------
    def placement3(self, pos: su.Axis2Placement3D) -> int:
        return self._add(_PLACEMENT3, self.v3(pos.location) + self.v3(pos.axis) + self.v3(pos.ref_direction))

    def placement1(self, axis1) -> int:
        return self._add(_PLACEMENT1, self.v3(axis1.location) + self.v3(axis1.axis))

    # --- curves ------------------------------------------------------------------------
    def curve(self, c) -> int:
        key = id(c)
        if key in self._memo:
            return self._memo[key]
        if isinstance(c, cu.Line):
            d = c.dir
            idx = self._add(_LINE, self.v3(c.pnt) + self.v3(d))
        elif isinstance(c, cu.Circle):
            pl = self.placement3(c.position)
            idx = self._add(_CIRCLE, self.i32(pl) + self.f64(c.radius))
        elif isinstance(c, cu.Ellipse):
            pl = self.placement3(c.position)
            idx = self._add(_ELLIPSE, self.i32(pl) + self.f64(c.semi_axis1) + self.f64(c.semi_axis2))
        elif isinstance(c, cu.BSplineCurveWithKnots):
            idx = self._bspline_curve(c)
        elif isinstance(c, cu.TrimmedCurve):
            idx = self._trimmed_curve(c)
        elif isinstance(c, cu.PolyLine):
            pts = list(c.points)
            idx = self._add(_POLYLINE, self.i32(len(pts)) + self._v3_raw(pts))
        elif isinstance(c, cu.Hyperbola):
            pl = self.placement3(c.position)
            idx = self._add(_HYPERBOLA, self.i32(pl) + self.f64(c.semi_axis) + self.f64(c.semi_imag_axis))
        elif isinstance(c, cu.Parabola):
            pl = self.placement3(c.position)
            idx = self._add(_PARABOLA, self.i32(pl) + self.f64(c.focal_dist))
        elif isinstance(c, cu.CompositeCurve):
            segs = list(c.segments)
            body = self.i32(len(segs))
            for s in segs:
                body += self.i32(self.curve(s.parent_curve)) + self.i32(1 if s.same_sense else 0)
            idx = self._add(_COMPOSITE_CURVE, body)
        elif isinstance(c, cu.ArcLine):
            # 3-point arc (no STEP entity): sample to a polyline through start->mid->end
            pts = _sample_arc(c.start, c.midpoint, c.end)
            idx = self._add(_POLYLINE, self.i32(len(pts)) + self._v3_raw(pts))
        elif isinstance(c, cu.OffsetCurve3D):
            idx = self.curve(c.basis_curve)  # offset approximated by its basis (step2glb has no offset arm)
        else:
            raise _Unsupported(f"curve {type(c).__name__}")
        self._memo[key] = idx
        self._pinned.append(c)
        return idx

    def _bspline_curve(self, c: cu.BSplineCurveWithKnots) -> int:
        weights = list(getattr(c, "weights_data", None) or [])
        body = self.i32(c.degree) + self.i32(1 if c.closed_curve else 0) + self.i32(1 if c.self_intersect else 0)
        cps = list(c.control_points_list)
        body += self.i32(len(cps)) + self._v3_raw(cps)
        body += self.f64s(c.knots) + self._i32_raw(c.knot_multiplicities)
        body += self.i32(1 if weights else 0)
        if weights:
            body += self._f64_raw(weights)
        return self._add(_BSPLINE_CURVE, body)

    def _trimmed_curve(self, c: cu.TrimmedCurve) -> int:
        basis = self.curve(c.basis_curve)
        t1, t2 = c.trim1, c.trim2  # serializer resolves to parameters upstream
        master = {"PARAMETER": 0, "CARTESIAN": 1}.get(getattr(c, "master_representation", "PARAMETER"), 2)
        return self._add(
            _TRIMMED_CURVE,
            self.i32(basis) + self.f64(t1) + self.f64(t2) + self.i32(1 if c.sense_agreement else 0) + self.i32(master),
        )

    # --- surfaces ----------------------------------------------------------------------
    def surface(self, s) -> int:
        key = id(s)
        if key in self._memo:
            return self._memo[key]
        if isinstance(s, su.Plane):
            idx = self._add(_PLANE, self.i32(self.placement3(s.position)))
        elif isinstance(s, su.CylindricalSurface):
            idx = self._add(_CYLINDER, self.i32(self.placement3(s.position)) + self.f64(s.radius))
        elif isinstance(s, su.ConicalSurface):
            idx = self._add(_CONE, self.i32(self.placement3(s.position)) + self.f64(s.radius) + self.f64(s.semi_angle))
        elif isinstance(s, su.SphericalSurface):
            idx = self._add(_SPHERE, self.i32(self.placement3(s.position)) + self.f64(s.radius))
        elif isinstance(s, su.ToroidalSurface):
            idx = self._add(
                _TORUS, self.i32(self.placement3(s.position)) + self.f64(s.major_radius) + self.f64(s.minor_radius)
            )
        elif isinstance(s, su.BSplineSurfaceWithKnots):
            idx = self._bspline_surface(s)
        elif isinstance(s, su.SurfaceOfLinearExtrusion):
            sc = self.curve(s.swept_curve)
            # ``position`` is None for a STEP-sourced surface: SURFACE_OF_LINEAR_EXTRUSION carries
            # only a swept curve + vector (the curve is already placed), while ada.geom models the
            # IFC form, which has a Position. Emit the standard negative "no record" sentinel rather
            # than dereferencing None — placement3(None) raised AttributeError, which
            # connected_face_set's blanket except swallowed into a silently dropped FACE (26/305 =
            # 32% of the Ventilator's surface, invisible because face_coverage never counted it).
            pos = self.placement3(s.position) if s.position is not None else -1
            idx = self._add(
                _SURF_LIN_EXTRUSION,
                self.i32(sc) + self.i32(pos) + self.v3(s.extrusion_direction) + self.f64(s.depth),
            )
        elif isinstance(s, su.SurfaceOfRevolution):
            sc = self.curve(s.swept_curve)
            ax = self.placement1(s.axis_position)
            idx = self._add(_SURF_REVOLUTION, self.i32(sc) + self.i32(ax) + self.i32(-1))
        elif isinstance(s, su.RectangularTrimmedSurface):
            idx = self.surface(s.basis_surface)  # rectangular trim lives in UV; face bounds trim it
        elif isinstance(s, su.OffsetSurface):
            idx = self.surface(s.basis_surface)  # offset approximated by its basis surface
        elif isinstance(s, su.CurveBoundedPlane):
            idx = self.surface(s.basis_surface)  # the bounding curves come through the face bounds
        else:
            raise _Unsupported(f"surface {type(s).__name__}")
        self._memo[key] = idx
        self._pinned.append(s)
        return idx

    def _bspline_surface(self, s: su.BSplineSurfaceWithKnots) -> int:
        rows = list(s.control_points_list)  # list[list[Point]] (u rows x v cols)
        nu, nv = len(rows), len(rows[0])
        weights = getattr(s, "weights_data", None)
        body = self.i32(s.u_degree) + self.i32(s.v_degree)
        body += (
            self.i32(1 if s.u_closed else 0) + self.i32(1 if s.v_closed else 0) + self.i32(1 if s.self_intersect else 0)
        )
        body += self.i32(nu) + self.i32(nv)
        # row-major: u outer, v inner — flatten then bulk-serialize the control grid
        body += self._v3_raw([p for row in rows for p in row])
        body += self.f64s(s.u_knots) + self._i32_raw(s.u_multiplicities)
        body += self.f64s(s.v_knots) + self._i32_raw(s.v_multiplicities)
        flat_w = []
        if weights:
            for row in weights:
                flat_w.extend(row)
        body += self.i32(1 if flat_w else 0)
        if flat_w:
            body += self._f64_raw(flat_w)
        return self._add(_BSPLINE_SURFACE, body)

    # --- topology ----------------------------------------------------------------------
    def _edge_curve(self, ec) -> int:
        geom = -1
        same_sense = getattr(ec, "same_sense", True)
        eg = getattr(ec, "edge_geometry", None)
        if eg is not None and not isinstance(eg, cu.Line):
            try:
                geom = self.curve(eg)
            except _Unsupported:
                geom = -1
        return self._add(
            _EDGE_CURVE,
            self.v3(ec.start) + self.v3(ec.end) + self.i32(geom) + self.i32(1 if same_sense else 0),
        )

    def oriented_edge(self, oe: cu.OrientedEdge) -> int:
        elem = oe.edge_element
        eref = self._edge_curve(elem)
        has_params = oe.t_start is not None and oe.t_end is not None
        body = self.i32(eref) + self.i32(1 if oe.orientation else 0) + self.i32(0)  # has_pcurve=0 (v1)
        body += self.i32(1 if has_params else 0)
        if has_params:
            body += self.f64(oe.t_start) + self.f64(oe.t_end)
        return self._add(_ORIENTED_EDGE, body)

    def loop(self, lp) -> int:
        if isinstance(lp, cu.PolyLoop):
            pts = list(lp.polygon)
            return self._add(_POLY_LOOP, self.i32(len(pts)) + self._v3_raw(pts))
        edges = list(lp.edge_list)
        # one inline join per face-loop (few edges, ~always < _BULK_MIN); the helper's guard
        # overhead would dominate on B-rep models with millions of these tiny loops
        return self._add(_EDGE_LOOP, self.i32(len(edges)) + b"".join(self.i32(self.oriented_edge(e)) for e in edges))

    def face_bound(self, fb: su.FaceBound) -> int:
        lp = self.loop(fb.bound)
        return self._add(_FACE_BOUND, self.i32(lp) + self.i32(1 if fb.orientation else 0))

    def _infer_plane(self, loop) -> su.Plane:
        """The plane of a polygon, its normal summed over the edges (Newell). In plain floats: for three numbers each
        numpy call costs many times what it computes, and there were several for each edge. The products of the whole
        polygon stay with ``np.dot``, which may round a product and a sum at once: so the last digit stays as it was."""
        from ada.geom.placement import Axis2Placement3D

        pts = [tuple(map(float, p.tolist() if isinstance(p, np.ndarray) else p))[:3] for p in loop.polygon]
        if any(len(p) != 3 for p in pts):
            raise ValueError("the plane of a polygon needs points of three coordinates")
        nx = ny = nz = 0.0
        for (ax, ay, az), (bx, by, bz) in zip(pts, pts[1:] + pts[:1]):
            nx += ay * bz - az * by
            ny += az * bx - ax * bz
            nz += ax * by - ay * bx
        normal = np.array((nx, ny, nz))
        ln = math.sqrt(np.dot(normal, normal))
        if ln < 1e-12:
            raise _Unsupported("degenerate planar face")
        ux, uy, uz = nx / ln, ny / ln, nz / ln
        rx, ry, rz = (b - a for a, b in zip(pts[0], pts[1]))
        along = float(np.dot((rx, ry, rz), (ux, uy, uz)))
        rx, ry, rz = rx - along * ux, ry - along * uy, rz - along * uz
        ref = np.array((rx, ry, rz))
        rn = math.sqrt(np.dot(ref, ref))
        if rn < 1e-9:  # the first edge has no length: across the normal and x, or y for a normal near x
            rx, ry, rz = (0.0, uz, -uy) if abs(ux) < 0.9 else (-uz, 0.0, ux)
            ref = np.array((rx, ry, rz))
            rn = math.sqrt(np.dot(ref, ref))
        return su.Plane(
            position=Axis2Placement3D(location=pts[0], axis=(ux, uy, uz), ref_direction=(rx / rn, ry / rn, rz / rn))
        )

    def face_surface(self, f: su.Face) -> int:
        fs = getattr(f, "face_surface", None)
        surf = self.surface(fs if fs is not None else self._infer_plane(f.bounds[0].bound))
        bounds = [self.face_bound(b) for b in f.bounds]
        body = self.i32(surf) + self.i32(1 if getattr(f, "same_sense", True) else 0) + self.i32(len(bounds))
        body += b"".join(self.i32(b) for b in bounds)  # 1-2 bounds/face: inline (per-face hot path)
        return self._add(_FACE_SURFACE, body)

    def _count_mapped_face(self, f, build) -> int | None:
        """Map one face to a record index via ``build``, tallying the outcome on the
        shared FACE_STATS/FACE_DROP_REASONS counters. Skipping a face that can't be
        mapped stays the behaviour; being SILENT about it does not — every face-set
        path (connected_face_set / face_based / shell_based) routes through here so a
        dropped OR merely un-counted face can never hide under a green coverage check.
        Tally by (surface type, exception) rather than logging per face — a bad file
        can carry thousands, and the caller summarizes once per run."""
        FACE_STATS["total"] += 1
        try:
            idx = build(f)
            FACE_STATS["built"] += 1
            return idx
        except Exception as ex:  # noqa: BLE001 - skip any face that can't be mapped (robustness)
            FACE_STATS["dropped"] += 1
            surf = getattr(f, "face_surface", None)
            FACE_DROP_REASONS[f"{type(surf).__name__}: {type(ex).__name__}: {ex}"] += 1
            return None

    def connected_face_set(self, cfs) -> int:
        # ConnectedFaceSet / ClosedShell / OpenShell all expose ``cfs_faces`` (FaceSurface or
        # the structurally-identical AdvancedFace). Skip any face that can't be mapped.
        faces = []
        for f in cfs.cfs_faces:
            idx = self._count_mapped_face(f, self.face_surface)
            if idx is not None:
                faces.append(idx)
        return self._add(_CONNECTED_FACE_SET, self.i32(len(faces)) + self._i32_raw(faces))

    # --- solids ------------------------------------------------------------------------
    @staticmethod
    def _loop_points_3d(curve) -> list[tuple[float, float, float]]:
        """Ordered boundary points of a closed profile curve, lifted to z=0
        (the profile lives in its local XY plane).

        For an IndexedPolyCurve, walk the SEGMENTS so ``ArcLine`` fillets are sampled into
        arc polylines — ``get_points()`` returns only each segment's start/end, chording every
        arc. Chording a concave web/flange fillet fills the whole corner triangle instead of
        the smaller arc region, so an IPE profile came out ~4% over-area with straight
        chamfers instead of rounded fillets. Polyline / everything else falls back to
        ``get_points()`` / ``.points``."""
        import ada.geom.curves as cu

        def _to3(p):
            p = list(p)
            return (float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0)

        if isinstance(curve, cu.CompositeCurve):  # trimmed-conic / line segments -> sampled loop
            return _composite_curve_loop_points(curve)

        if isinstance(curve, cu.BSplineCurveWithKnots):
            # A TOP-LEVEL analytic B-spline — a sweep directrix (a Genie stiffener's arc carried as
            # its native BSplineCurveWithKnots axis, BeamCurved's headline case) or a bare spline
            # profile edge. Without this it fell through to the get_points()/.points branch, which a
            # bspline has neither of, raising _Unsupported. (A bspline nested as an IndexedPolyCurve
            # SEGMENT is already sampled in the segments walk below; this is the un-nested case.)
            # Sample densely so bends stay smooth; RationalBSplineCurveWithKnots is a subclass, so
            # weights_data is de-homogenised inside sample().
            n = max(24, int(curve.degree) * 12)
            pts = [_to3(p) for p in curve.sample(n)]
            # A closed spline profile returns to its start; drop the duplicate so the POLY_LOOP
            # doesn't emit a zero-length edge. An open directrix ends on a distinct point — kept.
            if len(pts) > 1 and np.allclose(pts[0], pts[-1], atol=1e-9):
                pts.pop()
            return pts

        segs = getattr(curve, "segments", None)
        if segs and any(isinstance(s, (cu.ArcLine, cu.BSplineCurveWithKnots)) for s in segs):
            pts: list[tuple[float, float, float]] = []
            last_end: tuple[float, float, float] | None = None
            for s in segs:
                if isinstance(s, cu.ArcLine):
                    arc = _sample_arc(s.start, s.midpoint, s.end)
                    pts.extend(_to3(p) for p in arc[:-1])  # end repeats the next segment's start
                    last_end = _to3(arc[-1])
                elif isinstance(s, cu.BSplineCurveWithKnots):  # analytic spline edge -> polyline
                    sp = s.sample(max(16, int(s.degree) * 8))
                    pts.extend(_to3(p) for p in sp[:-1])  # end repeats the next segment's start
                    last_end = _to3(sp[-1])
                else:  # Edge / straight segment
                    pts.append(_to3(s.start))
                    last_end = _to3(s.end)
            # A CLOSED profile loop returns to pts[0], so its final endpoint is already the
            # first point — dropping it (the ``[:-1]`` / start-only walk above) avoids a
            # duplicate. An OPEN curve (a sweep DIRECTRIX — polyline+arc duct/cable-tray run)
            # ends on a distinct point the walk never emits; without it the last segment is
            # lost (the sweep stopped one vertex short, e.g. a z 0->2 run truncated at z~1).
            if last_end is not None and (not pts or not np.allclose(last_end, pts[0], atol=1e-9)):
                pts.append(last_end)
            return pts

        getp = getattr(curve, "get_points", None)
        raw = getp() if callable(getp) else getattr(curve, "points", None)
        if raw is None:
            raise _Unsupported(f"profile curve {type(curve).__name__}")
        pts = [_to3(p) for p in raw]
        if len(pts) > 1 and pts[0] == pts[-1]:  # POLY_LOOP closes implicitly
            pts.pop()
        return pts

    def _poly_face_bound(self, curve, outer: bool, reverse: bool = False) -> int:
        pts = self._loop_points_3d(curve)
        if reverse:
            pts = pts[::-1]
        loop = self._add(_POLY_LOOP, self.i32(len(pts)) + self._v3_raw(pts))
        return self._add(_FACE_BOUND, self.i32(loop) + self.i32(1 if outer else 0))

    def _conic_edge_loop(self, curve, sense: bool = True) -> int:
        """EDGE_LOOP with one full conic (circle/ellipse) edge, parameter [0, 2pi].
        Lets round profiles (pipes, circular columns) tessellate at the requested
        deflection instead of being dropped to a polyline. ``sense=False`` runs the
        edge clockwise (the oriented edge's orientation flag)."""
        import math

        import numpy as np

        cref = self.curve(curve)  # CIRCLE/ELLIPSE record carries the curve's own position
        pos = curve.position
        loc = np.asarray(pos.location, dtype=float)
        ref = np.asarray(pos.ref_direction, dtype=float)
        r = float(getattr(curve, "radius", 0.0) or getattr(curve, "semi_axis1", 0.0))
        start = loc + ref * r  # point at parameter 0
        s = (float(start[0]), float(start[1]), float(start[2]))
        edge = self._add(_EDGE_CURVE, self.v3(s) + self.v3(s) + self.i32(cref) + self.i32(1))
        oedge = self._add(
            _ORIENTED_EDGE,
            self.i32(edge)
            + self.i32(1 if sense else 0)
            + self.i32(0)
            + self.i32(1)
            + self.f64(0.0)
            + self.f64(2 * math.pi),
        )
        return self._add(_EDGE_LOOP, self.i32(1) + self.i32(oedge))

    def _curve_face_bound(self, curve, outer: bool, reverse: bool = False) -> int:
        """FACE_BOUND for one profile boundary curve: Circle/Ellipse -> a conic edge
        loop; polyline / IndexedPolyCurve -> a POLY_LOOP. The hole (inner) bound is
        emitted with orientation=0 so the decoder reverses it into a proper hole.
        ``reverse`` runs the loop the other way round."""
        import ada.geom.curves as _cu

        conic = tuple(t for t in (getattr(_cu, "Circle", None), getattr(_cu, "Ellipse", None)) if t is not None)
        if conic and isinstance(curve, conic):
            loop = self._conic_edge_loop(curve, sense=not reverse)
            return self._add(_FACE_BOUND, self.i32(loop) + self.i32(1 if outer else 0))
        return self._poly_face_bound(curve, outer, reverse=reverse)

    def _planar_face(self, bounds: list[int]) -> int:
        """A planar FACE_SURFACE in the local XY plane (z=0) from boundary refs."""
        from ada.geom.placement import Axis2Placement3D

        plane = self._add(_PLANE, self.i32(self.placement3(Axis2Placement3D())))
        return self._add(
            _FACE_SURFACE,
            self.i32(plane) + self.i32(1) + self.i32(len(bounds)) + b"".join(self.i32(b) for b in bounds),
        )

    def _profile_face(self, profile) -> int:
        """Planar profile FACE (local XY) from an ArbitraryProfileDef's outer +
        inner boundary loops (polyline profiles)."""
        # Parametric sections (I/H/T/U/L/C/…) carry no outer_curve — only dims. Normalize them to
        # an ArbitraryProfileDef outline (the same backend-neutral conversion the OCC build uses)
        # so the stream kernel gets a real profile instead of an empty extrusion → 0 triangles.
        if getattr(profile, "outer_curve", None) is None:
            try:
                from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

                profile = parametric_profile_to_arbitrary(profile)
            except Exception:  # noqa: BLE001 - unconvertible profile → reported as unsupported below
                pass
        outer = getattr(profile, "outer_curve", None)
        if outer is None:
            raise _Unsupported(f"profile {type(profile).__name__}")
        bounds = [self._curve_face_bound(outer, True)]
        inners = getattr(profile, "inner_curves", None) or []
        if inners:
            from ada.geom.sweep_frames import loop_signed_area

            outer_ccw = loop_signed_area(outer) > 0.0
        for ic in inners:
            # A void must run opposite to the outline. libtess2 and cdt ring each loop as it
            # runs and take no hint from the bound's orientation flag, so a void wound like the
            # outline (adapy's box and tube sections, a hand-made poly section) came out with
            # its walls facing into the material: an inside-out bore and twice the volume.
            # The taxonomy kernels orient the loops themselves and are unaffected.
            bounds.append(self._curve_face_bound(ic, False, reverse=(loop_signed_area(ic) > 0.0) == outer_ccw))
        return self._planar_face(bounds)

    def extruded_area_solid(self, eas) -> int:
        """ExtrudedAreaSolid -> profile FACE + extrude direction + depth +
        placement. Decoded by adacpp into an ifcopenshell taxonomy::extrusion."""
        face = self._profile_face(eas.swept_area)
        body = (
            self.i32(face)
            + self.i32(self.placement3(eas.position))
            + self.v3(eas.extruded_direction)
            + self.f64(eas.depth)
        )
        return self._add(_EXTRUDED_AREA_SOLID, body)

    def box_solid(self, box) -> int:
        """Box -> an x*y rectangle profile extruded by z_length (reuses the
        EXTRUDED_AREA_SOLID record; no taxonomy box primitive exists)."""
        x, y = float(box.x_length), float(box.y_length)
        pts = [(0.0, 0.0, 0.0), (x, 0.0, 0.0), (x, y, 0.0), (0.0, y, 0.0)]
        loop = self._add(_POLY_LOOP, self.i32(4) + self._v3_raw(pts))
        bound = self._add(_FACE_BOUND, self.i32(loop) + self.i32(1))
        face = self._planar_face([bound])
        body = (
            self.i32(face) + self.i32(self.placement3(box.position)) + self.v3((0.0, 0.0, 1.0)) + self.f64(box.z_length)
        )
        return self._add(_EXTRUDED_AREA_SOLID, body)

    def revolved_area_solid(self, ras) -> int:
        """RevolvedAreaSolid -> profile FACE + revolution axis (placement1) +
        angle + placement. Decoded by adacpp into a BRepPrimAPI_MakeRevol.

        Two frame/unit conventions must be reconciled with the NGEOM tessellator:

        * ``RevolvedAreaSolid.angle`` is in DEGREES (the OCC build path converts it
          ``angle_deg * pi/180``); the NGEOM field is RADIANS (``_revolve_z`` writes
          ``2*pi`` for a full turn). Without the conversion a 87.2deg beam revolve
          tessellated as 87.2 RADIANS (~14 turns), splattering the profile.

        * ``tessellate_revolve`` rotates the (local) profile ring about the axis and
          THEN transforms by the position frame (``F.to_world(rotate(ring, axo, axd))``)
          — i.e. it expects the axis in the POSITION-LOCAL frame (as cylinders/cones
          emit it: local +Z at the origin). But ``ras.axis`` is in GLOBAL coordinates
          (the convention the OCC build path consumes). Left global, the axis and the
          profile's own normal ended up parallel and the sweep collapsed flat. Rotation
          commutes with the rigid position transform when the axis is expressed in that
          frame, so transform the global axis into position-local here."""
        import math

        pos = ras.position
        local_loc, local_dir = local_revolution_axis(pos, ras.axis)

        face = self._profile_face(ras.swept_area)
        axis_rec = self._add(_PLACEMENT1, self.v3(tuple(local_loc)) + self.v3(tuple(local_dir)))
        body = self.i32(face) + self.i32(self.placement3(pos)) + self.i32(axis_rec) + self.f64(math.radians(ras.angle))
        return self._add(_REVOLVED_AREA_SOLID, body)

    def _general_directrix_frames(self, directrix, fixed_reference):
        return general_directrix_frames(directrix, fixed_reference)

    def fixed_reference_swept_area_solid(self, frs) -> int:
        """FixedReferenceSweptAreaSolid -> profile FACE + a precomputed field of per-station frames
        (origin, dir_x, dir_y). adacpp's tessellate_sweep rings + caps the frames via libtess2 (no
        OCC).

        An alignment sweep (GradientCurve directrix: line/clothoid/arc + vertical gradient) is
        framed by ``directrix_frames``. Any other directrix — a plain IndexedPolyCurve / polyline /
        arc, e.g. a routed duct or cable-tray run swept like piping — is sampled and framed with the
        fixed-reference method here, with an identity placement (the sampled origins are already
        world-space), mirroring how ``swept_disk_solid`` frames pipes."""
        import ada.geom.curves as geo_cu

        pre = getattr(frs, "precomputed_frames", None)
        if pre is not None:
            # Frames computed CONTINUOUSLY across a segmented run (see
            # FixedReferenceSweptAreaSolid.precomputed_frames) — use as-is with an
            # identity placement (origins are absolute world-space stations).
            from ada.geom.placement import Axis2Placement3D

            origins, dir_x, dir_y = (np.asarray(a, dtype=float) for a in pre)
            position = Axis2Placement3D(location=(0.0, 0.0, 0.0))
        elif isinstance(frs.directrix, geo_cu.GradientCurve):
            from ada.cadit.ngeom._alignment_sweep import directrix_frames

            origins, dir_x, dir_y = directrix_frames(frs)
            position = frs.position
        else:
            from ada.geom.placement import Axis2Placement3D

            origins, dir_x, dir_y = self._general_directrix_frames(frs.directrix, frs.fixed_reference)
            position = Axis2Placement3D(location=(0.0, 0.0, 0.0))
        profile = frs.swept_area
        if pre is None and not isinstance(frs.directrix, geo_cu.GradientCurve):
            from ada.geom.sweep_frames import (
                placed_profile_to_planar,
                swept_area_is_planar_2d,
            )

            if getattr(profile, "outer_curve", None) is not None and not swept_area_is_planar_2d(profile):
                # A profile already placed in 3D at the path start (PrimSweep). Read as a flat
                # section its z is dropped and the sweep collapses to a zero-volume sheet; express
                # it in its own plane and carry that plane along the path instead.
                try:
                    profile, origins, dir_x, dir_y = placed_profile_to_planar(profile, frs.directrix)
                except NotImplementedError:
                    pass
        n = len(origins)
        if n < 2:
            raise _Unsupported("fixed-reference sweep directrix has < 2 stations")
        return self._swept_profile(profile, position, origins, dir_x, dir_y)

    def _sweep_record(self, face: int, position, origins, dir_x, dir_y) -> int:
        body = (
            self.i32(face)
            + self.i32(self.placement3(position))
            + self.i32(len(origins))
            + self._f64_raw(np.asarray(origins, dtype=float).ravel())
            + self._f64_raw(np.asarray(dir_x, dtype=float).ravel())
            + self._f64_raw(np.asarray(dir_y, dtype=float).ravel())
        )
        return self._add(_FIXED_REF_SWEPT_SOLID, body)

    def _swept_profile(self, profile, position, origins, dir_x, dir_y) -> int:
        """One FIXED_REF_SWEPT_SOLID of ``profile`` over the stations. Voids in the profile (a tube, a box section)
        become bores, open at both ends.

        A kernel older than 0.63.1 caps a holed profile correctly but gives its voids no walls: for one of those each
        void is swept too and subtracted (BOOLEAN_RESULT DIFFERENCE). The mesh is as exact, but takes about 15
        times as long."""
        if getattr(profile, "outer_curve", None) is None:
            try:
                from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

                profile = parametric_profile_to_arbitrary(profile)
            except Exception:  # noqa: BLE001 - unconvertible profile -> reported by _profile_face
                pass
        inners = list(getattr(profile, "inner_curves", None) or [])
        if not inners or _kernel_walls_swept_voids():
            return self._sweep_record(self._profile_face(profile), position, origins, dir_x, dir_y)

        from ada.geom.sweep_frames import (
            extend_stations,
            loop_signed_area,
            reversed_loop,
        )

        # Such a kernel sweeps a loop inside out unless it runs counter-clockwise seen against the path.
        along = np.dot(np.cross(dir_x[0], dir_y[0]), np.subtract(origins[1], origins[0])) > 0.0

        def swept(loop, *stations):
            if (loop_signed_area(loop) > 0.0) != along:
                turned = reversed_loop(loop)
                if turned is loop:  # a conic (always CCW): sample it into a clockwise polygon
                    turned = cu.PolyLine(list(reversed(_conic_loop_points(loop))))
                loop = turned
            face = self._profile_face(su.ArbitraryProfileDef(profile.profile_type, loop, []))
            return self._sweep_record(face, position, *stations)

        idx = swept(profile.outer_curve, origins, dir_x, dir_y)
        # The cutters run a little past both ends: with caps coplanar to the outline's, the
        # difference keeps the bore closed off at the ends (a sealed cavity, not a tube).
        past = extend_stations(origins, dir_x, dir_y, 0.05 * abs(loop_signed_area(profile.outer_curve)) ** 0.5)
        for void in inners:
            cut = swept(void, *past)
            idx = self._add(_BOOLEAN_RESULT, self.i32(0) + self.i32(idx) + self.i32(cut))  # 0 = DIFFERENCE
        return idx

    def _sweep_frames(self, directrix):
        """Per-station (origin, profile-x, profile-y) frames along a general 3D directrix, using a
        rotation-minimising (parallel-transport) frame so the swept profile doesn't twist. profile-x
        and profile-y are both perpendicular to the tangent; profile-x x profile-y = tangent."""
        pts = np.asarray(self._loop_points_3d(directrix), float)
        if len(pts) < 2:
            return pts, np.zeros((0, 3)), np.zeros((0, 3))
        t = np.gradient(pts, axis=0)
        tn = np.linalg.norm(t, axis=1, keepdims=True)
        t = t / np.where(tn < 1e-12, 1.0, tn)
        ref = np.array([0.0, 0.0, 1.0]) if abs(t[0, 2]) < 0.9 else np.array([1.0, 0.0, 0.0])
        dir_x = np.zeros((len(pts), 3))
        x0 = np.cross(ref, t[0])
        dir_x[0] = x0 / (np.linalg.norm(x0) or 1.0)
        for i in range(1, len(pts)):
            v1, v2 = t[i - 1], t[i]
            ax = np.cross(v1, v2)
            s = float(np.linalg.norm(ax))
            xp = dir_x[i - 1]
            if s < 1e-9:  # no bend -> carry the frame
                dir_x[i] = xp
            else:  # Rodrigues-rotate the frame by the tangent turn
                ax /= s
                ang = np.arctan2(s, float(np.dot(v1, v2)))
                dir_x[i] = (
                    xp * np.cos(ang) + np.cross(ax, xp) * np.sin(ang) + ax * float(np.dot(ax, xp)) * (1 - np.cos(ang))
                )
            dir_x[i] -= float(np.dot(dir_x[i], t[i])) * t[i]  # re-orthogonalise against the tangent
            dir_x[i] /= np.linalg.norm(dir_x[i]) or 1.0
        return pts, dir_x, np.cross(t, dir_x)

    def swept_disk_solid(self, sds) -> int:
        """IfcSweptDiskSolid (rebar/pipe) -> a circular/annular profile swept along the directrix,
        encoded like a FixedReferenceSweptAreaSolid (profile FACE + per-station frames). The
        directrix is sampled + parallel-transport-framed here, so any directrix (polyline, arc,
        composite) works — not just alignment GradientCurves."""
        from ada.geom.placement import Axis2Placement3D

        o = Axis2Placement3D(location=(0.0, 0.0, 0.0))
        inner = [cu.Circle(position=o, radius=float(sds.inner_radius))] if sds.inner_radius else []
        prof = su.ArbitraryProfileDef(
            profile_type=su.ProfileType.AREA,
            outer_curve=cu.Circle(position=o, radius=float(sds.radius)),
            inner_curves=inner,
        )
        origins, dir_x, dir_y = self._sweep_frames(sds.directrix)
        if len(origins) < 2:
            raise _Unsupported("swept-disk directrix has < 2 stations")
        return self._swept_profile(prof, o, origins, dir_x, dir_y)

    def _xz_planar_face(self, pts3d) -> int:
        """Planar FACE_SURFACE in the local XZ plane (y=0; normal=+Y, ref=+X)."""
        place = self._add(_PLACEMENT3, self.v3((0.0, 0.0, 0.0)) + self.v3((0.0, 1.0, 0.0)) + self.v3((1.0, 0.0, 0.0)))
        plane = self._add(_PLANE, self.i32(place))
        loop = self._add(_POLY_LOOP, self.i32(len(pts3d)) + self._v3_raw(pts3d))
        bound = self._add(_FACE_BOUND, self.i32(loop) + self.i32(1))
        return self._add(_FACE_SURFACE, self.i32(plane) + self.i32(1) + self.i32(1) + self.i32(bound))

    def _revolve_z(self, face: int, position) -> int:
        """Emit a REVOLVED_AREA_SOLID: ``face`` revolved 360deg about local Z,
        placed by ``position``."""
        import math

        axis = self._add(_PLACEMENT1, self.v3((0.0, 0.0, 0.0)) + self.v3((0.0, 0.0, 1.0)))
        body = self.i32(face) + self.i32(self.placement3(position)) + self.i32(axis) + self.f64(2 * math.pi)
        return self._add(_REVOLVED_AREA_SOLID, body)

    def cylinder_solid(self, cyl) -> int:
        """Cylinder -> a circle profile (radius, local XY) extruded by height.
        A pure taxonomy::extrusion (no raw OCC; taxonomy has no cylinder solid,
        only a cylindrical *surface*)."""
        import math

        r, h = float(cyl.radius), float(cyl.height)
        circ_pl = self._add(_PLACEMENT3, self.v3((0.0, 0.0, 0.0)) + self.v3((0.0, 0.0, 1.0)) + self.v3((1.0, 0.0, 0.0)))
        circle = self._add(_CIRCLE, self.i32(circ_pl) + self.f64(r))
        start = (r, 0.0, 0.0)  # circle param t=0
        edge = self._add(_EDGE_CURVE, self.v3(start) + self.v3(start) + self.i32(circle) + self.i32(1))
        # full-circle oriented edge: orientation=1, has_pcurve=0, has_params=1, t in [0, 2pi]
        oedge = self._add(
            _ORIENTED_EDGE,
            self.i32(edge) + self.i32(1) + self.i32(0) + self.i32(1) + self.f64(0.0) + self.f64(2 * math.pi),
        )
        loop = self._add(_EDGE_LOOP, self.i32(1) + self.i32(oedge))
        bound = self._add(_FACE_BOUND, self.i32(loop) + self.i32(1))
        face = self._planar_face([bound])
        body = self.i32(face) + self.i32(self.placement3(cyl.position)) + self.v3((0.0, 0.0, 1.0)) + self.f64(h)
        return self._add(_EXTRUDED_AREA_SOLID, body)

    def sphere_solid(self, sphere) -> int:
        """Sphere -> a SPHERE_SOLID record (centre placement + radius). Decoded
        by adacpp into an analytic UV sphere (libtess2) / BRepPrimAPI_MakeSphere
        (occ/cgal); taxonomy has no sphere solid (only a spherical surface)."""
        from ada.geom.placement import Axis2Placement3D, Point

        c = sphere.center
        pos = Axis2Placement3D(location=Point(float(c[0]), float(c[1]), float(c[2])))
        body = self.i32(self.placement3(pos)) + self.f64(float(sphere.radius))
        return self._add(_SPHERE_SOLID, body)

    def cone_solid(self, cone) -> int:
        """Cone -> a base-radius/height triangle (XZ plane) revolved about Z."""
        r, h = float(cone.bottom_radius), float(cone.height)
        face = self._xz_planar_face([(0.0, 0.0, 0.0), (r, 0.0, 0.0), (0.0, 0.0, h)])
        return self._revolve_z(face, cone.position)

    def _planar_face_from_loop(self, bound) -> int:
        """Synthesize a planar FACE_SURFACE from a closed 3D loop (a fitted plane
        through its points). Beam.shell_geom puts bare FaceBound/PolyLoops in its
        ConnectedFaceSet (no surface), so we plane-fit them here."""
        import numpy as np

        poly = getattr(bound, "polygon", None)
        raw = (
            poly
            if poly is not None
            else (bound.get_points() if hasattr(bound, "get_points") else getattr(bound, "points", None))
        )
        if raw is None:
            raise _Unsupported(f"loop {type(bound).__name__}")
        pts = []
        for p in raw:
            p = list(p)
            pts.append((float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0))
        if len(pts) > 1 and pts[0] == pts[-1]:
            pts.pop()
        if len(pts) < 3:
            raise _Unsupported("degenerate loop")
        a, b, c = np.array(pts[0]), np.array(pts[1]), np.array(pts[2])
        n = np.cross(b - a, c - a)
        nn = float(np.linalg.norm(n))
        rxn = float(np.linalg.norm(b - a))
        if nn < 1e-12 or rxn < 1e-12:
            raise _Unsupported("collinear loop")
        n = n / nn
        rx = (b - a) / rxn
        place = self._add(_PLACEMENT3, self.v3(a) + self.v3(n) + self.v3(rx))
        plane = self._add(_PLANE, self.i32(place))
        loop = self._add(_POLY_LOOP, self.i32(len(pts)) + self._v3_raw(pts))
        bnd = self._add(_FACE_BOUND, self.i32(loop) + self.i32(1))
        return self._add(_FACE_SURFACE, self.i32(plane) + self.i32(1) + self.i32(1) + self.i32(bnd))

    def _any_face(self, f) -> int:
        # FaceSurface / AdvancedFace / a plain IfcFace (bounds, but no surface attribute — e.g. an
        # IfcFaceBasedSurfaceModel's polyloop faces) all go through face_surface, which infers a
        # plane when no surface is carried. A bare FaceBound (planar loop — Beam.shell_geom) ->
        # synthesize a planar face.
        if hasattr(f, "bounds"):
            return self.face_surface(f)
        bound = getattr(f, "bound", None)
        if bound is not None:
            return self._planar_face_from_loop(bound)
        raise _Unsupported(f"face {type(f).__name__}")

    def face_based_surface_model(self, fbsm) -> int:
        """FaceBasedSurfaceModel -> flatten its ConnectedFaceSets' faces into one
        CONNECTED_FACE_SET (so face-based shell reps tessellate via NGEOM)."""
        faces = []
        for cfs in fbsm.fbsm_faces:
            for f in getattr(cfs, "cfs_faces", []):
                idx = self._count_mapped_face(f, self._any_face)
                if idx is not None:
                    faces.append(idx)
        return self._add(_CONNECTED_FACE_SET, self.i32(len(faces)) + self._i32_raw(faces))

    def shell_based_surface_model(self, sbsm) -> int:
        """ShellBasedSurfaceModel -> flatten its open/closed shells' faces into one
        CONNECTED_FACE_SET (so shell-based reps — e.g. FEA/abaqus-exported flat & curved
        plates, which were silently dropped → empty mesh — tessellate via NGEOM)."""
        faces = []
        for shell in sbsm.sbsm_boundary:
            for f in getattr(shell, "cfs_faces", []):
                idx = self._count_mapped_face(f, self._any_face)
                if idx is not None:
                    faces.append(idx)
        return self._add(_CONNECTED_FACE_SET, self.i32(len(faces)) + self._i32_raw(faces))

    # --- meshes and the primitives that had no record ------------------------------------
    def tri_mesh(self, positions, triangles) -> int:
        """A TRI_MESH record: ``positions`` (n, 3) and 0-based ``triangles`` (m, 3)."""
        pos = np.ascontiguousarray(np.asarray(positions, dtype="<f8").reshape(-1, 3))
        tri = np.ascontiguousarray(np.asarray(triangles, dtype="<i4").reshape(-1))
        if len(pos) == 0 or len(tri) == 0:
            raise _Unsupported("empty mesh")
        if int(tri.min()) < 0 or int(tri.max()) >= len(pos):
            raise _Unsupported("mesh index out of range")
        return self._add(_TRI_MESH, self.i32(len(pos)) + pos.tobytes() + self.i32(len(tri)) + tri.tobytes())

    def triangulated_face_set(self, tfs) -> int:
        idx = np.asarray([int(i) for i in tfs.indices], dtype=np.int64).reshape(-1, 3) - 1  # 1-based
        return self.tri_mesh([_xyz(p) for p in tfs.coordinates], idx)

    def polygonal_face_set(self, pfs) -> int:
        # A fan per face from its first corner: the triangulation the Python scene writer's direct
        # mesh path makes of the same faces, so both writers draw the same triangles.
        tris = []
        for face in pfs.faces:
            f = [int(i) - 1 for i in face]
            tris.extend((f[0], f[k], f[k + 1]) for k in range(1, len(f) - 1))
        if not tris:
            raise _Unsupported("polygonal face set without a face")
        return self.tri_mesh([_xyz(p) for p in pfs.coordinates], tris)

    def _poly_faces(self, polygons) -> int:
        """A CONNECTED_FACE_SET of planar polygons (each wound about its outward normal)."""
        from types import SimpleNamespace

        faces = [self._planar_face_from_loop(SimpleNamespace(polygon=p)) for p in polygons]
        return self._add(_CONNECTED_FACE_SET, self.i32(len(faces)) + self._i32_raw(faces))

    def rectangular_pyramid(self, pyr) -> int:
        """Rectangular base (local XY) and its apex centred above at z_length, placed by position."""
        x, y, z = float(pyr.x_length), float(pyr.y_length), float(pyr.z_length)
        o, ax_z, ax_x = _frame_vectors(pyr.position)
        ax_y = tuple(np.cross(ax_z, ax_x))

        def w(px, py, pz):
            return tuple(o[k] + px * ax_x[k] + py * ax_y[k] + pz * ax_z[k] for k in range(3))

        base = [w(0, 0, 0), w(x, 0, 0), w(x, y, 0), w(0, y, 0)]
        apex = w(x / 2.0, y / 2.0, z)
        polys = [list(reversed(base))] + [[base[i], base[(i + 1) % 4], apex] for i in range(4)]
        return self._poly_faces(polys)

    def torus_solid(self, torus) -> int:
        """Torus -> its tube's circle (radius minor, centred major out along local X, in the local
        XZ plane) revolved a full turn about the local Z axis."""
        import math

        from ada.geom.placement import Axis2Placement3D, Direction, Point

        big, small = float(torus.major_radius), float(torus.minor_radius)
        circ_pl = self._add(
            _PLACEMENT3, self.v3((big, 0.0, 0.0)) + self.v3((0.0, -1.0, 0.0)) + self.v3((1.0, 0.0, 0.0))
        )
        circle = self._add(_CIRCLE, self.i32(circ_pl) + self.f64(small))
        start = (big + small, 0.0, 0.0)
        edge = self._add(_EDGE_CURVE, self.v3(start) + self.v3(start) + self.i32(circle) + self.i32(1))
        oedge = self._add(
            _ORIENTED_EDGE,
            self.i32(edge) + self.i32(1) + self.i32(0) + self.i32(1) + self.f64(0.0) + self.f64(2 * math.pi),
        )
        loop = self._add(_EDGE_LOOP, self.i32(1) + self.i32(oedge))
        bound = self._add(_FACE_BOUND, self.i32(loop) + self.i32(1))
        place = self._add(_PLACEMENT3, self.v3((0.0, 0.0, 0.0)) + self.v3((0.0, -1.0, 0.0)) + self.v3((1.0, 0.0, 0.0)))
        plane = self._add(_PLANE, self.i32(place))
        face = self._add(_FACE_SURFACE, self.i32(plane) + self.i32(1) + self.i32(1) + self.i32(bound))
        pos = torus.position
        axis = [float(c) for c in pos.axis]
        ref = _perp_of(tuple(axis), (1.0, 0.0, 0.0))
        position = Axis2Placement3D(
            location=Point(*[float(c) for c in pos.location]), axis=Direction(*axis), ref_direction=Direction(*ref)
        )
        return self._revolve_z(face, position)

    def boolean_result(self, br) -> int:
        """BooleanResult -> operator + two operand records (recursively
        serialized). adacpp builds each operand's TopoDS_Shape and applies
        BRepAlgoAPI_Cut/Fuse/Common."""
        op_name = getattr(br.operator, "value", br.operator)
        op = {"DIFFERENCE": 0, "UNION": 1, "INTERSECTION": 2}.get(str(op_name).upper(), 0)
        a = self._dispatch(br.first_operand)
        b = self._dispatch(br.second_operand)
        return self._add(_BOOLEAN_RESULT, self.i32(op) + self.i32(a) + self.i32(b))

    def half_space_box(self, hs, ref_min, ref_max, reach=()) -> int:
        """HalfSpaceSolid -> a finite box (EXTRUDED_AREA_SOLID) on the material side
        of the plane, sized to cover the reference bbox — the same lowering adacpp's
        native STEP/IFC readers apply (``mk_halfspace``), so the neutral buffer needs
        no half-space entity and the boolean evaluates identically everywhere.
        ``agreement_flag=True`` keeps the material BELOW the plane (-normal side).
        ``reach``: corners the box has to reach as well, where the bbox is not all there is to cut."""
        import math

        pos = hs.base_surface.position
        o, z, x_ref = _frame_vectors(pos)
        agree = bool(getattr(hs, "agreement_flag", True))
        hd = tuple(-c for c in z) if agree else z

        c = tuple((mn + mx) / 2.0 for mn, mx in zip(ref_min, ref_max))
        diag = math.sqrt(sum((mx - mn) ** 2 for mn, mx in zip(ref_min, ref_max)))
        s = diag * 1.5 + 1e-6
        # project the bbox centre onto the cutting plane -> box origin ON the plane
        d = sum(zc * (cc - oc) for zc, cc, oc in zip(z, c, o))
        cp = tuple(cc - zc * d for cc, zc in zip(c, z))
        farthest = max((math.dist(cp, corner) for corner in reach), default=0.0)
        if farthest > s:
            s = farthest * 1.5
        # frame: local Z = material side; X from the plane frame, orthonormalised
        t = x_ref if abs(sum(a * b for a, b in zip(hd, x_ref))) < 0.9 else _perp_of(z, x_ref)
        dt = sum(a * b for a, b in zip(hd, t))
        fx = tuple(tc - hc * dt for tc, hc in zip(t, hd))
        n = math.sqrt(sum(v * v for v in fx)) or 1.0
        fx = tuple(v / n for v in fx)

        pts = [(-s, -s, 0.0), (s, -s, 0.0), (s, s, 0.0), (-s, s, 0.0)]
        loop = self._add(_POLY_LOOP, self.i32(4) + self._v3_raw(pts))
        bound = self._add(_FACE_BOUND, self.i32(loop) + self.i32(1))
        face = self._planar_face([bound])
        place = self._add(_PLACEMENT3, self.v3(cp) + self.v3(hd) + self.v3(fx))
        body = self.i32(face) + self.i32(place) + self.v3((0.0, 0.0, 1.0)) + self.f64(s)
        return self._add(_EXTRUDED_AREA_SOLID, body)

    def _fold_bool_ops(self, base_idx: int, base_geom, bool_ops) -> int:
        """Chain a base solid's ``Geometry.bool_operations`` into nested
        BOOLEAN_RESULT records (base as first operand, applied in order) so cuts
        reach the neutral kernel instead of being dropped with the wrapper.
        An operand with operations of its own is a chain itself, made first."""
        idx = base_idx
        bbox = None
        joined = [base_geom]  # what a half-space cuts: the base, and what is united with it before
        for op in bool_ops:
            og, own = _unwrapped(op.second_operand)

            if isinstance(og, su.HalfSpaceSolid):
                if own:
                    raise _Unsupported("HalfSpaceSolid operand with operations of its own")
                if bbox is None:
                    bbox = _loose_bbox(base_geom)
                if bbox is None:
                    raise _Unsupported("HalfSpaceSolid operand without a boundable base solid")
                op_idx = self.half_space_box(og, bbox[0], bbox[1], _corners_beyond(bbox, joined))
            else:
                op_idx = self.root(op.second_operand)
            op_name = getattr(op.operator, "value", op.operator)
            opi = {"DIFFERENCE": 0, "UNION": 1, "INTERSECTION": 2}.get(str(op_name).upper(), 0)
            if opi == 1:
                joined.append(op.second_operand)
            idx = self._add(_BOOLEAN_RESULT, self.i32(opi) + self.i32(idx) + self.i32(op_idx))
        return idx

    # --- root + finish -----------------------------------------------------------------
    def _dispatch(self, geom) -> int:
        """Serialize one geometry instance to its record index (used for both
        roots and boolean operands)."""
        from ada.geom import booleans as _bo
        from ada.geom import solids as _so

        if isinstance(geom, _bo.BooleanResult):
            return self.boolean_result(geom)
        if isinstance(geom, _so.ExtrudedAreaSolid) and not isinstance(geom, _so.ExtrudedAreaSolidTapered):
            return self.extruded_area_solid(geom)
        if isinstance(geom, _so.RevolvedAreaSolid):
            return self.revolved_area_solid(geom)
        if isinstance(geom, _so.FixedReferenceSweptAreaSolid):
            return self.fixed_reference_swept_area_solid(geom)
        if isinstance(geom, _so.SweptDiskSolid):
            return self.swept_disk_solid(geom)
        if isinstance(geom, _so.Box):
            return self.box_solid(geom)
        if isinstance(geom, _so.Cylinder):
            return self.cylinder_solid(geom)
        if isinstance(geom, _so.Cone):
            return self.cone_solid(geom)
        if isinstance(geom, _so.Sphere):
            return self.sphere_solid(geom)
        if isinstance(geom, su.FaceBasedSurfaceModel):
            return self.face_based_surface_model(geom)
        if isinstance(geom, su.ShellBasedSurfaceModel):
            return self.shell_based_surface_model(geom)
        # AdvancedFace is structurally identical to FaceSurface (same face_surface / bounds /
        # same_sense) but NOT a subclass, so it needs its own root check — without it a bare
        # AdvancedFace (e.g. PlateCurved.solid_geom()) is rejected and the curved plate silently
        # falls back to OCC. face_surface() handles both (the cfs path already mixes them).
        if isinstance(geom, (su.FaceSurface, su.AdvancedFace)):
            return self.face_surface(geom)
        if isinstance(geom, (su.ConnectedFaceSet, su.ClosedShell, su.OpenShell)):
            return self.connected_face_set(geom)
        if isinstance(geom, _so.FacetedBrep):
            # Render the outer shell's faces natively (each plain planar Face gets an inferred
            # plane in face_surface). Voids (FacetedBrepWithVoids) need a boolean cut not yet in
            # the stream path — the outer surface still renders, cavities simply not carved.
            return self.connected_face_set(geom.outer)
        if isinstance(geom, _so.AdvancedBrep):
            # The B-rep solid of an IFC/STEP import: its outer shell's (advanced) faces, as a
            # bare ClosedShell would serialize.
            return self.connected_face_set(geom.outer)
        if isinstance(geom, _so.RectangularPyramid):
            return self.rectangular_pyramid(geom)
        if isinstance(geom, _so.Torus):
            return self.torus_solid(geom)
        if self.mesh_kinds and isinstance(geom, su.TriangulatedFaceSet):
            return self.triangulated_face_set(geom)
        if self.mesh_kinds and isinstance(geom, su.PolygonalFaceSet):
            return self.polygonal_face_set(geom)
        raise _Unsupported(f"geometry {type(geom).__name__}")

    def root(self, geom) -> int:
        """Serialize a top-level geometry instance, returning its record index.

        Accepts a raw ``ada.geom`` type or a ``core.Geometry`` wrapper — the wrapper's
        ``bool_operations`` are folded into a BOOLEAN_RESULT chain (previously every
        caller stripped the wrapper, silently dropping IFC clipping cuts and API
        booleans from the stream-tessellation/export paths)."""
        geom, ops = _unwrapped(geom)
        idx = self._dispatch(geom)
        if ops:
            idx = self._fold_bool_ops(idx, geom, ops)
        return idx

    def finish(self, roots: list[tuple[int, str]]) -> bytes:
        out = bytearray(b"ADANGEOM")
        out += self.i32(NGEOM_VERSION) + self.i32(len(self._records))
        for tag, payload in self._records:
            out += self.i32(tag) + self.i32(len(payload)) + payload
        out += self.i32(len(roots))
        for gidx, rid in roots:
            rb = rid.encode("utf-8")
            out += self.i32(gidx) + self.i32(len(rb)) + rb
        return bytes(out)


class _Unsupported(Exception):
    pass


@functools.lru_cache(maxsize=1)
def _kernel_walls_swept_voids() -> bool:
    """True when the installed adacpp gives the voids of a swept profile their walls (from 0.63.1 on). adapy's own
    environments pin such a build, but its packages set no floor, and an older one would leave them out without a word.
    Told by the version, so that nothing here imports the kernel; without one (a source build) it is trusted."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        release = re.match(r"(\d+)\.(\d+)\.(\d+)", version("ada-cpp"))
    except PackageNotFoundError:
        return True
    return release is None or tuple(int(n) for n in release.groups()) >= (0, 63, 1)


def _conic_loop_points(curve, n: int = 48) -> list[tuple[float, float]]:
    """A profile-plane Circle/Ellipse sampled counter-clockwise into ``n`` 2D points."""
    import math

    c = list(curve.position.location)
    ref = curve.position.ref_direction
    ang0 = math.atan2(float(ref[1]), float(ref[0])) if ref is not None else 0.0
    a = float(getattr(curve, "radius", 0.0) or curve.semi_axis1)
    b = float(getattr(curve, "radius", 0.0) or curve.semi_axis2)
    ca, sa = math.cos(ang0), math.sin(ang0)
    out = []
    for i in range(n):
        t = 2.0 * math.pi * i / n
        x, y = a * math.cos(t), b * math.sin(t)
        out.append((float(c[0]) + ca * x - sa * y, float(c[1]) + sa * x + ca * y))
    return out


def general_directrix_frames(directrix, fixed_reference):
    """Per-station (origin, dir_x, dir_y) frames for a sweep along a plain
    (non-alignment) directrix — an IndexedPolyCurve / polyline / arc, e.g. a
    routed duct or cable-tray run. Unlike ``directrix_frames`` (which only
    handles an alignment GradientCurve) this samples the directrix directly
    and orients the profile with the fixed-reference "up": the profile's
    local +x (``dir_x``) is the horizontal lateral ``tangent x up`` and its
    local +y (``dir_y``) is the in-plane up, so a box/channel section stays
    upright around the bends instead of rolling (the tangent-only parallel
    transport used for pipes twists a non-circular profile).

    A vertical run (tangent ~parallel to ``fixed_reference``) has no lateral
    from the cross product; that station carries the previous frame (or, at
    the head, an arbitrary perpendicular).

    Shared by the NGEOM/libtess2 stream serializer (``_Encoder``) and the OCC
    backend (``ada.occ.geom.solids``) so both paths frame a general-directrix
    fixed-reference sweep identically. Pure numpy — no adacpp/OCC."""
    pts = np.asarray(_Encoder._loop_points_3d(directrix), dtype=float)
    if len(pts) < 2:
        return pts, np.zeros((0, 3)), np.zeros((0, 3))
    f = np.asarray(fixed_reference, dtype=float)
    f = f / (np.linalg.norm(f) or 1.0)
    t = np.gradient(pts, axis=0)
    tn = np.linalg.norm(t, axis=1, keepdims=True)
    t = t / np.where(tn < 1e-12, 1.0, tn)
    lateral = np.cross(t, f)
    for i in range(len(pts)):
        n = float(np.linalg.norm(lateral[i]))
        if n < 1e-6:  # vertical run: no lateral from t x f — carry the frame
            if i > 0:
                lateral[i] = lateral[i - 1]
            else:
                a = np.array([1.0, 0.0, 0.0]) if abs(t[i, 0]) < 0.9 else np.array([0.0, 1.0, 0.0])
                perp = np.cross(t[i], a)
                lateral[i] = perp / (np.linalg.norm(perp) or 1.0)
        else:
            lateral[i] = lateral[i] / n
    up = np.cross(lateral, t)
    up /= np.where(np.linalg.norm(up, axis=1, keepdims=True) < 1e-12, 1.0, np.linalg.norm(up, axis=1, keepdims=True))
    # profile u (local x) -> lateral, profile v (local y) -> up
    return pts, lateral, up


def local_revolution_axis(position, axis) -> tuple[np.ndarray, np.ndarray]:
    """Location and direction of a revolution ``axis`` in the system of ``position``, which both are stated beside.

    What rounding leaves of an axis in the plane of the profile (the plane z = 0 of that system) beside that plane is
    taken off: IFC asks for an axis that is exactly in it."""
    x = np.asarray(position.ref_direction if position.ref_direction is not None else (1.0, 0.0, 0.0), dtype=float)
    z = np.asarray(position.axis if position.axis is not None else (0.0, 0.0, 1.0), dtype=float)
    x = x / (np.linalg.norm(x) or 1.0)
    z = z / (np.linalg.norm(z) or 1.0)
    rot = np.column_stack([x, np.cross(z, x), z])  # local->world; rot.T is world->local
    origin, at = np.asarray(position.location, dtype=float), np.asarray(axis.location, dtype=float)
    location, direction = rot.T @ (at - origin), rot.T @ np.asarray(axis.axis, dtype=float)
    if abs(direction[2]) <= 1e-12 * np.linalg.norm(direction):
        direction[2] = 0.0
    if abs(location[2]) <= 1e-12 * (np.linalg.norm(origin) + np.linalg.norm(at)):
        location[2] = 0.0
    return location, direction


def _frame_vectors(pos) -> tuple[tuple, tuple, tuple]:
    """(origin, z, x) of an Axis2Placement3D with the usual defaults, as plain tuples."""
    import math

    o = tuple(float(v) for v in pos.location) if pos is not None else (0.0, 0.0, 0.0)
    z = tuple(float(v) for v in pos.axis) if pos is not None and pos.axis is not None else (0.0, 0.0, 1.0)
    n = math.sqrt(sum(v * v for v in z)) or 1.0
    z = tuple(v / n for v in z)
    if pos is not None and getattr(pos, "ref_direction", None) is not None:
        x = tuple(float(v) for v in pos.ref_direction)
    else:
        x = _perp_of(z, (1.0, 0.0, 0.0))
    return o, z, x


def _perp_of(z, seed) -> tuple:
    """A unit vector perpendicular to ``z``, seeded by ``seed`` (world X/Y fallback)."""
    import math

    d = sum(a * b for a, b in zip(z, seed))
    if abs(d) > 0.9:
        seed = (0.0, 1.0, 0.0)
        d = sum(a * b for a, b in zip(z, seed))
    v = tuple(s - zc * d for s, zc in zip(seed, z))
    n = math.sqrt(sum(c * c for c in v)) or 1.0
    return tuple(c / n for c in v)


def _unwrapped(geom) -> tuple[object, list]:
    """The bare geometry in a ``core.Geometry``, or in one in another, and the operations on it in the order they
    apply: those of the innermost first."""
    operations = []
    while hasattr(geom, "geometry") and hasattr(geom, "bool_operations"):
        operations = [*(geom.bool_operations or []), *operations]
        geom = geom.geometry
    return geom, operations


def _corners_beyond(bbox, solids) -> list[tuple]:
    """The corners of the box round all ``solids``, or none where that is ``bbox``."""
    boxes = [_whole_bbox(g) for g in solids]
    if None in boxes:
        raise _Unsupported("HalfSpaceSolid operand on a union with a solid that has no bounds")
    low = tuple(min(b[0][i] for b in boxes) for i in range(3))
    high = tuple(max(b[1][i] for b in boxes) for i in range(3))
    return (
        []
        if (low, high) == bbox
        else [(x, y, z) for x in (low[0], high[0]) for y in (low[1], high[1]) for z in (low[2], high[2])]
    )


def _whole_bbox(geom) -> tuple[tuple, tuple] | None:
    """:func:`_loose_bbox` of a solid with all that its own operations unite with it"""
    import ada.geom.booleans as _bo

    geom, operations = _unwrapped(geom)
    parts = [op.second_operand for op in operations if op.operator == _bo.BoolOpEnum.UNION]
    if isinstance(geom, _bo.BooleanResult):
        parts += [geom.first_operand, *([geom.second_operand] if geom.operator == _bo.BoolOpEnum.UNION else [])]
        boxes = [_whole_bbox(p) for p in parts]
    else:
        boxes = [_loose_bbox(geom), *(_whole_bbox(p) for p in parts)]
    if None in boxes:
        return None
    return tuple(min(b[0][i] for b in boxes) for i in range(3)), tuple(max(b[1][i] for b in boxes) for i in range(3))


def _loose_bbox(geom) -> tuple[tuple, tuple] | None:
    """Loose world-frame bbox of an ada.geom solid — over-estimate is fine, it only
    sizes the finite box a HalfSpaceSolid operand is lowered to (mirrors adacpp's
    ``solid_item_bbox``). Pure Python/ada.geom — the neutral path stays OCC-free.
    Returns ``((minx,miny,minz), (maxx,maxy,maxz))`` or ``None``."""
    import ada.geom.booleans as _bo
    import ada.geom.solids as _so

    while hasattr(geom, "geometry") and hasattr(geom, "bool_operations"):
        geom = geom.geometry

    def frame_pts(pos, local_pts):
        o, z, x = _frame_vectors(pos)
        y = (
            z[1] * x[2] - z[2] * x[1],
            z[2] * x[0] - z[0] * x[2],
            z[0] * x[1] - z[1] * x[0],
        )
        return [tuple(o[i] + x[i] * p[0] + y[i] * p[1] + z[i] * p[2] for i in range(3)) for p in local_pts]

    pts: list[tuple] = []
    if isinstance(geom, _bo.BooleanResult):
        return _loose_bbox(geom.first_operand)  # the result is contained in operand a
    if isinstance(geom, _so.ExtrudedAreaSolid):
        profile = geom.swept_area
        outer = getattr(profile, "outer_curve", None)
        if outer is None:
            try:
                from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

                outer = parametric_profile_to_arbitrary(profile).outer_curve
            except Exception:  # noqa: BLE001
                return None
        base = _profile_curve_pts(outer)
        if base is None:
            return None
        d = tuple(float(v) * float(geom.depth) for v in geom.extruded_direction)
        local = base + [(p[0] + d[0], p[1] + d[1], p[2] + d[2]) for p in base]
        pts = frame_pts(geom.position, local)
    elif isinstance(geom, _so.RevolvedAreaSolid):
        base = _profile_curve_pts(getattr(geom.swept_area, "outer_curve", None))
        if base is None:
            return None
        r = max((p[0] ** 2 + p[1] ** 2 + p[2] ** 2) ** 0.5 for p in base)
        world = frame_pts(geom.position, base)
        pts = [tuple(c + s * r for c in p) for p in world for s in (-1.0, 1.0)]
    elif isinstance(geom, _so.Box):
        x, y, z = float(geom.x_length), float(geom.y_length), float(geom.z_length)
        pts = frame_pts(geom.position, [(0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0), (0, 0, z), (x, y, z)])
    elif isinstance(geom, _so.Cylinder) or isinstance(geom, _so.Cone):
        r = float(getattr(geom, "radius", 0.0) or getattr(geom, "bottom_radius", 0.0))
        h = float(geom.height)
        pts = frame_pts(geom.position, [(-r, -r, 0), (r, r, 0), (-r, -r, h), (r, r, h)])
    elif isinstance(geom, _so.Sphere):
        c, r = geom.center, float(geom.radius)
        pts = [tuple(float(cc) + s * r for cc in c) for s in (-1.0, 1.0)]
    else:
        faces = getattr(geom, "cfs_faces", None)
        if faces is None and hasattr(geom, "outer"):  # AdvancedBrep / FacetedBrep
            faces = getattr(geom.outer, "cfs_faces", None)
        if faces is None and hasattr(geom, "bounds"):  # a single face
            faces = [geom]
        if faces is None:
            return None
        for f in faces:
            for b in getattr(f, "bounds", []) or []:
                loop = getattr(b, "bound", None)
                for oe in getattr(loop, "edge_list", None) or []:
                    e = getattr(oe, "edge_element", oe)
                    pts.append(tuple(float(v) for v in e.start))
                    pts.append(tuple(float(v) for v in e.end))
                for p in getattr(loop, "polygon", None) or []:
                    pts.append(tuple(float(v) for v in p))
    if not pts:
        return None
    mn = tuple(min(p[i] for p in pts) for i in range(3))
    mx = tuple(max(p[i] for p in pts) for i in range(3))
    return mn, mx


def _profile_curve_pts(curve) -> list[tuple[float, float, float]] | None:
    """Boundary points of a profile curve (shared with the encoder's poly path);
    conics fall back to their bounding square."""
    if curve is None:
        return None
    r = float(getattr(curve, "radius", 0.0) or getattr(curve, "semi_axis1", 0.0) or 0.0)
    if r > 0.0:
        pos = getattr(curve, "position", None)
        o = tuple(float(v) for v in pos.location) if pos is not None else (0.0, 0.0, 0.0)
        return [(o[0] + sx * r, o[1] + sy * r, o[2]) for sx in (-1, 1) for sy in (-1, 1)]
    try:
        return _Encoder._loop_points_3d(curve)
    except _Unsupported:
        return None


def serialize_geometries(items: Iterable[tuple[str, object]]) -> bytes:
    """Serialize ``(id, geometry)`` pairs into one NGEOM buffer.

    ``geometry`` is an ``ada.geom`` ``FaceSurface`` or ``ConnectedFaceSet``. Instances whose
    geometry can't be mapped are skipped (logged by the caller via the returned root list — a
    skipped item simply gets no root). Returns the binary buffer.
    """
    enc = _Encoder()
    roots: list[tuple[int, str]] = []
    for rid, geom in items:
        ROOT_STATS["total"] += 1
        try:
            roots.append((enc.root(geom), rid))
            ROOT_STATS["built"] += 1
        except _Unsupported as ex:
            # A whole geometry that can't be mapped is skipped for robustness — but not
            # silently: tally it (by geometry type) so the run summary flags an unmapped
            # solid instead of it vanishing from the stream under a green check.
            ROOT_STATS["dropped"] += 1
            inner = getattr(geom, "geometry", geom)
            ROOT_DROP_REASONS[f"{type(inner).__name__}: {ex}"] += 1
            continue
    return enc.finish(roots)
