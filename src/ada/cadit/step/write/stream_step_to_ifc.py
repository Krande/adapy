"""Streaming STEP → IFC (IFC4 advanced B-rep) — per-solid, no full Assembly, no OCC.

The native adacpp NGEOM reader (pure-Python stream reader as a drop-in fallback)
yields one analytic ``ada.geom.Geometry`` per solid; each is hand-authored straight
to IFC STEP-physical-file text as an ``IfcAdvancedBrep`` (analytic B-rep incl.
B-spline surfaces/curves and swept surfaces). Peak memory is O(one solid) — the
ifcopenshell.file is only ever the small spatial-structure *preamble*, never the
geometry — so the multi-GB CAD assemblies that OOM/timed out through
``ada.from_step`` → ``to_ifc`` stream through. No tessellation; analytic geometry
is preserved end-to-end.

The hand-authored emitter mirrors the AP242 STEP writer (same B-rep traversal +
instance-placement baking) but emits IFC entities in IFC4 positional schema order.
"""

from __future__ import annotations

import dataclasses
import math
import pathlib
from collections import Counter
from typing import Callable

from ada.cad.step_members import step_string
from ada.config import logger

ProgressFn = Callable[[str, float], None]


def _r(x) -> str:
    """IFC SPF real (uppercase E exponent, always a decimal point)."""
    s = "%.12g" % float(x)
    if "e" in s or "E" in s:
        mant, _, exp = s.replace("E", "e").partition("e")
        if "." not in mant:
            mant += "."
        return mant + "E" + exp
    if "." not in s:
        s += "."
    return s


def _b(v) -> str:
    return ".T." if v else ".F."


class _IfcBrepEmitter:
    """Hand-authors the IFC4 advanced-B-rep SPF lines for one solid, allocating
    ids from a running counter and appending to a ``lines`` buffer (flushed in
    chunks). Bakes an optional 4x4 instance placement (rotation+translation) into
    every point/direction so an instanced solid lands at its world pose — numpy
    free, so it runs in the slim worker."""

    def __init__(self, start_id: int):
        self.nid = start_id
        self._tf = None  # active 16-tuple row-major 4x4, or None (identity)
        self._vcache: dict = {}
        # The edges of the solid that is written. solid() holds the whole geometry while it runs, so an
        # edge is known by its id(). solid_streaming() frees each face, and with it the ids, for the
        # next one: there an edge is known by its values, and waits here for its second use.
        self._ecache: dict = {}
        self._waiting: dict | None = None
        # Optional sink that drains the `lines` buffer to disk once it grows past
        # _flush_at, so a single multi-million-entity solid can't spike RSS (IFC is
        # emitted children-before-parents, so flushing complete entities mid-solid
        # is safe — SPF tolerates any reference order). Set by the driver.
        self._flush = None
        self._flush_at = 50000

    # -- low level ---------------------------------------------------------- #
    def _emit(self, lines, body) -> int:
        self.nid += 1
        lines.append(f"#{self.nid}={body};")
        if self._flush is not None and len(lines) >= self._flush_at:
            self._flush(lines)
        return self.nid

    def _tp(self, p):
        m = self._tf
        x, y, z = float(p[0]), float(p[1]), float(p[2])
        if m is None:
            return (x, y, z)
        return (
            m[0] * x + m[1] * y + m[2] * z + m[3],
            m[4] * x + m[5] * y + m[6] * z + m[7],
            m[8] * x + m[9] * y + m[10] * z + m[11],
        )

    def _td(self, v):
        m = self._tf
        x, y, z = float(v[0]), float(v[1]), float(v[2])
        if m is None:
            return (x, y, z)
        rx, ry, rz = m[0] * x + m[1] * y + m[2] * z, m[4] * x + m[5] * y + m[6] * z, m[8] * x + m[9] * y + m[10] * z
        n = math.sqrt(rx * rx + ry * ry + rz * rz)
        return (rx / n, ry / n, rz / n) if n else (x, y, z)

    def _p3(self, p):
        return "(" + ",".join(_r(c) for c in p) + ")"

    def _pt(self, lines, p):
        return self._emit(lines, f"IfcCartesianPoint({self._p3(self._tp(p))})")

    def _dir(self, lines, v):
        return self._emit(lines, f"IfcDirection({self._p3(self._td(v))})")

    def _vec(self, lines, v, mag=1.0):
        return self._emit(lines, f"IfcVector(#{self._dir(lines, v)},{_r(mag)})")

    def _vertex(self, lines, p):
        key = tuple(round(c, 9) for c in self._tp(p))
        vid = self._vcache.get(key)
        if vid is None:
            vid = self._emit(lines, f"IfcVertexPoint(#{self._pt(lines, p)})")
            self._vcache[key] = vid
        return vid

    def _axis2(self, lines, loc, axis, ref):
        return self._emit(
            lines,
            f"IfcAxis2Placement3D(#{self._pt(lines, loc)},#{self._dir(lines, axis)},#{self._dir(lines, ref)})",
        )

    def _axis1(self, lines, loc, axis):
        return self._emit(lines, f"IfcAxis1Placement(#{self._pt(lines, loc)},#{self._dir(lines, axis)})")

    def _refs(self, ids):
        return "(" + ",".join(f"#{i}" for i in ids) + ")"

    # -- curves ------------------------------------------------------------- #
    def _ilist(self, vs):
        return "(" + ",".join(str(int(v)) for v in vs) + ")"

    def _rlist(self, vs):
        return "(" + ",".join(_r(v) for v in vs) + ")"

    def _bspline_curve(self, lines, c):
        cps = self._refs([self._pt(lines, p) for p in c.control_points_list])
        common = (
            f"{c.degree},{cps},.{c.curve_form.value}.,{_b(c.closed_curve)},{_b(c.self_intersect)},"
            f"{self._ilist(c.knot_multiplicities)},{self._rlist(c.knots)},.{c.knot_spec.value}."
        )
        weights = getattr(c, "weights_data", None)
        if weights:
            return self._emit(lines, f"IfcRationalBSplineCurveWithKnots({common},{self._rlist(weights)})")
        return self._emit(lines, f"IfcBSplineCurveWithKnots({common})")

    def _curve(self, lines, g):
        """A bare 3D geometric curve (IfcLine/Circle/Ellipse/BSpline), or None."""
        import ada.geom.curves as cu

        if isinstance(g, cu.Line):
            return self._emit(lines, f"IfcLine(#{self._pt(lines, g.pnt)},#{self._vec(lines, g.dir)})")
        if isinstance(g, cu.Circle):
            pos = g.position
            a2 = self._axis2(lines, pos.location, _axis_or(pos.axis), _axis_or(pos.ref_direction, (1, 0, 0)))
            return self._emit(lines, f"IfcCircle(#{a2},{_r(g.radius)})")
        if isinstance(g, cu.Ellipse):
            pos = g.position
            a2 = self._axis2(lines, pos.location, _axis_or(pos.axis), _axis_or(pos.ref_direction, (1, 0, 0)))
            return self._emit(lines, f"IfcEllipse(#{a2},{_r(g.semi_axis1)},{_r(g.semi_axis2)})")
        if isinstance(g, cu.BSplineCurveWithKnots):
            return self._bspline_curve(lines, g)
        return None

    def _pcurve_bspline_2d(self, lines, pc):
        """Emit a :class:`Pcurve2dBSpline` as a 2D IfcBSplineCurveWithKnots (UV space —
        control points are raw parameter pairs, never transformed)."""
        cps = self._refs(
            [self._emit(lines, f"IfcCartesianPoint(({_r(p[0])},{_r(p[1])}))") for p in pc.control_points_2d]
        )
        common = (
            f"{int(pc.degree)},{cps},.UNSPECIFIED.,{_b(bool(pc.closed))},.F.,"
            f"{self._ilist(pc.knot_multiplicities)},{self._rlist(pc.knots)},.UNSPECIFIED."
        )
        if pc.weights:
            return self._emit(lines, f"IfcRationalBSplineCurveWithKnots({common},{self._rlist(pc.weights)})")
        return self._emit(lines, f"IfcBSplineCurveWithKnots({common})")

    def _edge_curve(self, lines, ec, pcurve=None, surf_id=None):
        g = ec.edge_geometry
        import ada.geom.curves as cu

        crv = self._curve(lines, g) if g is not None and not isinstance(g, cu.Line) else None
        if crv is None:
            # a straight edge: IfcLine through the two endpoints
            p0, p1 = ec.start, ec.end
            d = _unit(_sub(p1, p0))
            crv = self._emit(lines, f"IfcLine(#{self._pt(lines, p0)},#{self._vec(lines, d)})")
        if pcurve is not None and surf_id is not None:
            # Carry the coedge's UV p-curve: without it a trimmed analytic face
            # (joint-cut cylinder, exppc B-spline) can't rebuild its wire on
            # re-import ('wire build failed' in adacpp). The reader recovers it
            # from IfcSurfaceCurve.AssociatedGeometry[0].ReferenceCurve.
            pcv = self._emit(lines, f"IfcPcurve(#{surf_id},#{self._pcurve_bspline_2d(lines, pcurve)})")
            crv = self._emit(lines, f"IfcSurfaceCurve(#{crv},(#{pcv}),.CURVE3D.)")
        v0, v1 = self._vertex(lines, ec.start), self._vertex(lines, ec.end)
        return self._emit(lines, f"IfcEdgeCurve(#{v0},#{v1},#{crv},{_b(ec.same_sense)})")

    def _oriented_edge(self, lines, oe, surf_id=None, bound_sense=True):
        ec = getattr(oe, "edge_element", oe)
        pcurve = getattr(oe, "pcurve", None)
        if self._waiting is not None:
            edge_id = self._edge_by_value(lines, ec, bool(oe.orientation) == bool(bound_sense), pcurve, surf_id)
            return self._emit(lines, f"IfcOrientedEdge($,$,#{edge_id},{_b(oe.orientation)})")
        # The p-curve lives on the coedge (face-specific UV), so a pcurve-carrying
        # edge is cached per (edge, surface) — the bare 3D form stays shared.
        key = (id(ec), surf_id) if pcurve is not None else id(ec)
        edge_id = self._ecache.get(key)
        if edge_id is None:
            edge_id = self._edge_curve(lines, ec, pcurve=pcurve, surf_id=surf_id)
            self._ecache[key] = edge_id
        return self._emit(lines, f"IfcOrientedEdge($,$,#{edge_id},{_b(oe.orientation)})")

    def _edge_by_value(self, lines, ec, forward: bool, pcurve, surf_id) -> int:
        """The IfcEdgeCurve of an edge whose object does not outlive its face.

        Every face has its own copy of a shared edge, equal to the last bit. In a closed shell an edge is
        used once each way (``forward``: as its face bound runs, whose own flag counts too), so the first use waits for one the other way and is forgotten then: edges that
        merely coincide, where two parts of a solid touch, stay apart, and only the edges at the rim of
        the faces written so far are held."""
        curve = _value_key(getattr(ec, "edge_geometry", None))
        sense = getattr(ec, "same_sense", True)
        key = (tuple(ec.start), tuple(ec.end), curve, sense, surf_id if pcurve is not None else None)
        same_edge = self._waiting.get((key, not forward))
        if same_edge:
            edge_id = same_edge.pop()
            if not same_edge:
                del self._waiting[(key, not forward)]
            return edge_id
        edge_id = self._edge_curve(lines, ec, pcurve=pcurve, surf_id=surf_id)
        self._waiting.setdefault((key, forward), []).append(edge_id)
        return edge_id

    def _loop(self, lines, loop, surf_id=None, bound_sense=True):
        import ada.geom.curves as cu

        if isinstance(loop, cu.EdgeLoop):
            oe = [self._oriented_edge(lines, e, surf_id=surf_id, bound_sense=bound_sense) for e in loop.edge_list]
            if not oe:
                return None
            return self._emit(lines, f"IfcEdgeLoop({self._refs(oe)})")
        if isinstance(loop, cu.PolyLoop):
            pts = self._refs([self._pt(lines, p) for p in loop.polygon])
            return self._emit(lines, f"IfcPolyLoop({pts})")
        return None

    # -- surfaces ----------------------------------------------------------- #
    def _cone(self, lines, s, face):
        """IFC has no entity for a cone. It is a line turned about the axis, as long as the face needs, and a little
        more, but never past the tip."""
        loc, z = [float(c) for c in s.position.location], _unit(_axis_or(s.position.axis))
        x = _axis_or(s.position.ref_direction, (1.0, 0.0, 0.0))
        along = sum(a * b for a, b in zip(x, z))
        x = _unit([a - along * b for a, b in zip(x, z)])
        heights = [h for bound in face.bounds for h in _heights(bound.bound, loc, z)]
        widens = math.tan(float(s.semi_angle))
        if not heights or not widens:
            return None
        pad = 0.05 * (max(heights) - min(heights))
        ends = [min(heights) - pad, max(heights) + pad]
        tip = -float(s.radius) / widens
        ends = [max(h, tip) if widens > 0 else min(h, tip) for h in ends]
        if ends[1] <= ends[0]:
            return None
        points = [[o + h * dz + (float(s.radius) + h * widens) * dx for o, dz, dx in zip(loc, z, x)] for h in ends]
        line = self._emit(lines, f"IfcPolyline({self._refs([self._pt(lines, p) for p in points])})")
        profile = self._emit(lines, f"IfcArbitraryOpenProfileDef(.CURVE.,$,#{line})")
        return self._emit(lines, f"IfcSurfaceOfRevolution(#{profile},$,#{self._axis1(lines, loc, z)})")

    def _surface(self, lines, face):
        import ada.geom.surfaces as su

        s = face.face_surface
        if isinstance(s, su.ConicalSurface):
            return self._cone(lines, s, face)

        if isinstance(s, su.BSplineSurfaceWithKnots):
            rows = list(s.control_points_list)
            grid = "(" + ",".join(self._refs([self._pt(lines, p) for p in row]) for row in rows) + ")"
            common = (
                f"{s.u_degree},{s.v_degree},{grid},.{s.surface_form.value}.,"
                f"{_b(s.u_closed)},{_b(s.v_closed)},{_b(s.self_intersect)},"
                f"{self._ilist(s.u_multiplicities)},{self._ilist(s.v_multiplicities)},"
                f"{self._rlist(s.u_knots)},{self._rlist(s.v_knots)},.{s.knot_spec.value}."
            )
            weights = getattr(s, "weights_data", None)
            if weights:
                wgrid = "(" + ",".join(self._rlist(row) for row in weights) + ")"
                return self._emit(lines, f"IfcRationalBSplineSurfaceWithKnots({common},{wgrid})")
            return self._emit(lines, f"IfcBSplineSurfaceWithKnots({common})")
        if isinstance(s, su.SurfaceOfLinearExtrusion):
            crv = self._curve(lines, s.swept_curve)
            if crv is None:
                return None
            prof = self._emit(lines, f"IfcArbitraryOpenProfileDef(.CURVE.,$,#{crv})")
            ed = self._dir(lines, s.extrusion_direction)
            return self._emit(lines, f"IfcSurfaceOfLinearExtrusion(#{prof},$,#{ed},{_r(s.depth or 1.0)})")
        if isinstance(s, su.SurfaceOfRevolution):
            crv = self._curve(lines, s.swept_curve)
            if crv is None:
                return None
            prof = self._emit(lines, f"IfcArbitraryOpenProfileDef(.CURVE.,$,#{crv})")
            ap = s.axis_position
            ax1 = self._axis1(lines, ap.location, _axis_or(ap.axis))
            return self._emit(lines, f"IfcSurfaceOfRevolution(#{prof},$,#{ax1})")

        p = getattr(s, "position", None)
        if p is None:
            return None
        a2 = self._axis2(lines, p.location, _axis_or(p.axis), _axis_or(p.ref_direction, (1, 0, 0)))
        if isinstance(s, su.Plane):
            return self._emit(lines, f"IfcPlane(#{a2})")
        if isinstance(s, su.CylindricalSurface):
            return self._emit(lines, f"IfcCylindricalSurface(#{a2},{_r(s.radius)})")
        if isinstance(s, su.SphericalSurface):
            return self._emit(lines, f"IfcSphericalSurface(#{a2},{_r(s.radius)})")
        if isinstance(s, su.ToroidalSurface):
            return self._emit(lines, f"IfcToroidalSurface(#{a2},{_r(s.major_radius)},{_r(s.minor_radius)})")
        return None

    def _face(self, lines, face):
        surf = self._surface(lines, face)
        if surf is None:
            return None
        bounds = []
        for i, fb in enumerate(face.bounds):
            loop = self._loop(lines, fb.bound, surf_id=surf, bound_sense=fb.orientation)
            if loop is None:
                return None
            kw = "IfcFaceOuterBound" if i == 0 else "IfcFaceBound"
            bounds.append(self._emit(lines, f"{kw}(#{loop},{_b(fb.orientation)})"))
        if not bounds:
            return None
        return self._emit(lines, f"IfcAdvancedFace({self._refs(bounds)},#{surf},{_b(face.same_sense)})")

    def _shell_faces(self, lines, faces):
        out = []
        for fc in faces:
            fid = self._face(lines, fc)
            if fid is None:
                return None
            out.append(fid)
        return out or None

    def solid(self, lines, geom, *, transform=None):
        """Emit one solid/shell; return ``(item_id, representation_type)`` or
        ``(None, None)`` if any face uses geometry not yet emittable (skipped
        wholesale). Closed B-rep solids become ``IfcAdvancedBrep``; open shells /
        surface models become ``IfcShellBasedSurfaceModel`` (analytic faces either
        way)."""
        import ada.geom.surfaces as su

        self._tf = tuple(float(x) for x in transform) if transform is not None else None
        self._vcache = {}
        self._ecache = {}
        self._waiting = None

        if isinstance(geom, (su.ClosedShell, su.ConnectedFaceSet)):
            faces = self._shell_faces(lines, geom.cfs_faces)
            if faces is None:
                return None, None
            shell = self._emit(lines, f"IfcClosedShell({self._refs(faces)})")
            return self._emit(lines, f"IfcAdvancedBrep(#{shell})"), "AdvancedBrep"

        if isinstance(geom, su.ShellBasedSurfaceModel):
            shell_ids = []
            for sh in geom.sbsm_boundary:
                faces = self._shell_faces(lines, sh.cfs_faces)
                if faces is None:
                    return None, None
                kw = "IfcClosedShell" if isinstance(sh, su.ClosedShell) else "IfcOpenShell"
                shell_ids.append(self._emit(lines, f"{kw}({self._refs(faces)})"))
            if not shell_ids:
                return None, None
            return self._emit(lines, f"IfcShellBasedSurfaceModel({self._refs(shell_ids)})"), "SurfaceModel"

        if isinstance(geom, (su.OpenShell,)):
            faces = self._shell_faces(lines, geom.cfs_faces)
            if faces is None:
                return None, None
            shell = self._emit(lines, f"IfcOpenShell({self._refs(faces)})")
            return self._emit(lines, f"IfcShellBasedSurfaceModel((#{shell}))"), "SurfaceModel"

        if isinstance(geom, (su.AdvancedFace, su.FaceSurface)):
            fid = self._face(lines, geom)
            if fid is None:
                return None, None
            shell = self._emit(lines, f"IfcOpenShell((#{fid}))")
            return self._emit(lines, f"IfcShellBasedSurfaceModel((#{shell}))"), "SurfaceModel"

        return None, None

    def solid_streaming(self, lines, face_iter, *, transform=None):
        """Emit a ConnectedFaceSet B-rep (``IfcAdvancedBrep``) from a face ITERATOR —
        faces are decoded + emitted + freed one at a time (only their small entity ids
        are kept), so a giant solid (millions of faces) never holds its whole ada.geom
        tree. The memory-bounded counterpart to :meth:`solid` for the giant-solid OOM
        (e.g. the 67 MB single solid in 469826). Returns ``(item_id, rep_type)`` or
        ``(None, None)`` if any face uses non-emittable geometry (solid skipped)."""
        self._tf = tuple(float(x) for x in transform) if transform is not None else None
        self._vcache = {}
        self._waiting = {}
        face_ids: list[int] = []
        for fc in face_iter:
            fid = self._face(lines, fc)
            if fid is None:
                return None, None
            face_ids.append(fid)
        if not face_ids:
            return None, None
        shell = self._emit(lines, f"IfcClosedShell({self._refs(face_ids)})")
        return self._emit(lines, f"IfcAdvancedBrep(#{shell})"), "AdvancedBrep"


def _heights(loop, origin, axis):
    """How far along ``axis`` from ``origin`` the edges of a face go, or a little farther."""
    import ada.geom.curves as cu

    def at(p):
        return sum((float(a) - o) * d for a, o, d in zip(p, origin, axis))

    if isinstance(loop, cu.PolyLoop):
        yield from map(at, loop.polygon)
    elif isinstance(loop, cu.VertexLoop):
        yield at(loop.loop_vertex)
    for oriented in getattr(loop, "edge_list", None) or ():
        edge = getattr(oriented, "edge_element", oriented)
        yield at(edge.start)
        yield at(edge.end)
        curve = getattr(edge, "edge_geometry", None)
        if isinstance(curve, (cu.Circle, cu.Ellipse)):
            r = float(curve.radius if isinstance(curve, cu.Circle) else max(curve.semi_axis1, curve.semi_axis2))
            tilt = sum(a * b for a, b in zip(_unit(_axis_or(curve.position.axis)), axis))
            reach = r * math.sqrt(max(0.0, 1.0 - tilt * tilt))
            yield at(curve.position.location) - reach
            yield at(curve.position.location) + reach
        elif isinstance(curve, cu.BSplineCurveWithKnots):
            yield from map(at, curve.control_points_list)


def _value_key(v):
    """What ``v``, a curve or a part of one, is made of, as a key that does not depend on the object."""
    if dataclasses.is_dataclass(v):
        return (type(v).__name__, *(_value_key(getattr(v, f.name)) for f in dataclasses.fields(v)))
    if hasattr(v, "tolist"):  # a point or direction
        return _value_key(v.tolist())
    if isinstance(v, (list, tuple)):
        return tuple(_value_key(x) for x in v)
    return v


# tuple helpers (numpy-free)
def _sub(a, b):
    return (a[0] - b[0], a[1] - b[1], a[2] - b[2])


def _unit(a):
    # tolerant: a degenerate (zero-length) edge in real CAD must not sink the solid
    n = math.sqrt(a[0] * a[0] + a[1] * a[1] + a[2] * a[2])
    return (a[0] / n, a[1] / n, a[2] / n) if n else (0.0, 0.0, 1.0)


def _axis_or(v, default=(0.0, 0.0, 1.0)):
    if v is None:
        return default
    return (float(v[0]), float(v[1]), float(v[2]))


#: Why a solid is left out that a reader has nothing for.
_NO_GEOMETRY = "no geometry"


class _NativeReadFailed(Exception):
    """The native reader could not go on: the solids it gave so far are not the whole file."""


def _iter_native_solids(src_path, left_out: Counter):
    """Yield ``(gi, make_face_gen, gid, color_rgb, mats, paths)`` per solid of the native reader.

    For a ConnectedFaceSet solid, ``make_face_gen`` is a callable that returns a fresh face
    generator (faces decoded one at a time) so the giant solid emits face-by-face (bounded RSS);
    ``gi`` is None. Other roots yield a fully-hydrated ``gi`` and ``make_face_gen`` None. Both are
    None for a solid that decodes to nothing. The roots of the file the reader does not yield are
    added to ``left_out``, by reason, when it is through.
    Raises :class:`_NativeReadFailed` when a solid cannot be decoded.
    """
    import adacpp

    from ada.cadit.ngeom.deserialize import (
        deserialize_geometries,
        iter_connected_face_set_faces,
    )
    from ada.cadit.step.read.native_names import with_plain_strings
    from ada.cadit.step.read.native_reader import NativeReadStats, decode_step_root_meta
    from ada.cadit.step.write._solid_source import (
        MESH_SET,
        NATIVE_DECODE_ERRORS,
        NATIVE_ROOT_KINDS,
        file_census,
        native_losses,
        roots_but,
        roots_passed_over,
    )

    stats = NativeReadStats()
    try:
        with with_plain_strings(src_path) as source:
            for nbytes, meta in adacpp.cad.StepNgeomStream(str(source)):
                stats.buffers += 1
                gid, color, mats, paths = decode_step_root_meta(meta)
                rgb = color.rgb if color is not None else None
                streamed = iter_connected_face_set_faces(nbytes)
                if streamed is not None and streamed[1] == 0:  # a shell without a face
                    yield (None, None, gid, rgb, (mats or [None]), (paths or None))
                elif streamed is not None:
                    yield (
                        None,
                        (lambda nb=nbytes: iter_connected_face_set_faces(nb)[2]),
                        gid,
                        rgb,
                        (mats or [None]),
                        (paths or None),
                    )
                else:
                    dec = deserialize_geometries(nbytes)
                    yield (dec[0][1] if dec else None, None, gid, rgb, (mats or [None]), (paths or None))
    except NATIVE_DECODE_ERRORS as exc:
        raise _NativeReadFailed(str(exc)) from exc

    census = file_census(src_path)
    losses = native_losses(stats, census)
    if losses.skipped:
        left_out["not resolved"] += losses.skipped
    # Later builds yield some of these too; one that gave no geometry is counted already.
    more = stats.buffers - sum(losses.native_roots.values())
    for kind, n in roots_passed_over(roots_but(census, NATIVE_ROOT_KINDS | {MESH_SET}), more).items():
        left_out[f"not read:{kind}"] += n
    _add_mesh_sets(left_out, src_path, getattr(census, "mesh_sets", 0))
    if mapped_items := getattr(census, "mapped_items", 0):
        logger.warning("native STEP reader does not place the %d MAPPED_ITEM of %s", mapped_items, src_path)
    if losses.skipped_unknown:
        logger.info("whether the native STEP reader passed over a solid of %s is unknown", src_path)


def _add_mesh_sets(left_out: Counter, src_path, n: int) -> None:
    """Add those of ``n`` TESSELLATED_GEOMETRIC_SETs that are a body, no drawing."""
    from ada.cadit.step._not_kept import bodies_of
    from ada.cadit.step.write._solid_source import MESH_SET

    for kind, bodies in bodies_of({MESH_SET: n}, src_path).items():
        left_out[f"not read:{kind}"] += bodies


def _iter_python_solids(src_path, left_out: Counter):
    """The same per solid of the pure-Python reader, always fully hydrated. The solids it cannot
    build are added to ``left_out``, by reason, when it is through."""
    from ada.cadit.step.read.stream_reader import stream_read_step
    from ada.cadit.step.write._solid_source import (
        MESH_SET,
        file_census,
        report_python_losses,
    )

    skipped: Counter = Counter()
    # local_pool=False: valid for any order of the statements
    for geom in stream_read_step(src_path, local_pool=False, tolerant=True, skipped=skipped):
        gi = geom.geometry.geometry if hasattr(geom.geometry, "geometry") else geom.geometry
        rgb = geom.color.rgb if geom.color is not None else None
        gid = str(geom.id) if geom.id not in (None, "") else None
        yield (gi, None, gid, rgb, (geom.transforms or [None]), geom.instance_paths or None)

    for reason, n in skipped.items():
        left_out[f"not built:{reason}"] += n
    for kind, n in report_python_losses(src_path).items():  # the kinds of root only the native reader takes
        if kind != MESH_SET:
            left_out[f"not read:{kind}"] += n
    _add_mesh_sets(left_out, src_path, getattr(file_census(src_path), "unread_mesh_sets", 0))


def _declare_length_unit(f, metres_per_unit: float) -> None:
    """Make ``metres_per_unit`` the length unit of the IFC file ``f``, which declares metres.

    The solids are written with the numbers the STEP file has, so the unit that goes with them has to be
    declared: an SI unit with its prefix, or else a conversion-based one (inches)."""
    from ada.cadit.step.write.stream_step_to_step import _si_prefix

    assignment = f.by_type("IfcUnitAssignment")[0]
    metre = next(u for u in assignment.Units if getattr(u, "UnitType", None) == "LENGTHUNIT")
    prefix = _si_prefix(metres_per_unit)
    if prefix is not None:
        metre.Prefix = prefix or None
        return

    names = {0.0254: "inch", 0.3048: "foot", 0.9144: "yard", 1609.344: "mile"}
    name = next((n for m, n in names.items() if math.isclose(m, metres_per_unit, rel_tol=1e-9)), None)
    unit = f.create_entity(
        "IfcConversionBasedUnit",
        Dimensions=f.create_entity("IfcDimensionalExponents", 1, 0, 0, 0, 0, 0, 0),
        UnitType="LENGTHUNIT",
        Name=name or f"{metres_per_unit:.12g} metre",
        ConversionFactor=f.create_entity(
            "IfcMeasureWithUnit",
            ValueComponent=f.create_entity("IfcLengthMeasure", metres_per_unit),
            UnitComponent=metre,
        ),
    )
    assignment.Units = [unit if u == metre else u for u in assignment.Units]


def stream_step_to_ifc(
    src_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    *,
    on_progress: ProgressFn | None = None,
) -> dict:
    """Stream a STEP file to IFC4, one solid at a time. Returns
    ``{emitted, skipped, total, instances, total_instances, reasons}``: ``total`` is every solid of the
    file, ``skipped`` those left out, and ``reasons`` how many of them for each reason.

    The file declares the length unit of the source, and has the coordinates, radii and placements in it.

    The solids come from the native reader, or from the pure-Python one without it or for a file with
    B-splines whose knots are implied or plane angles in several units, which the native one reads wrongly, or with
    bodies that mapped items place, which it leaves out. When the native reader
    fails on the way, the file is started again with the pure-Python reader: the two number, name and order
    the solids each in its own way, so one cannot go on where the other stopped."""
    from ada.cadit.step.read.native_reader import native_adacpp_step_available
    from ada.cadit.step.write._solid_source import (
        file_census,
        mapped_need_python,
        misread_by_native,
    )

    prog = on_progress or (lambda *_: None)
    native = native_adacpp_step_available()
    if native and (misread := misread_by_native(file_census(src_path))):
        logger.info(
            "native STEP reader does not read %s in %s; using the pure-Python reader for the file",
            misread,
            src_path,
        )
    elif native and (mapped := mapped_need_python(file_census(src_path))):
        logger.info(
            "native STEP reader does not place what %d MAPPED_ITEM of %s place; using the pure-Python reader",
            mapped,
            src_path,
        )
    elif native:
        try:
            return _write_ifc(src_path, out_path, _iter_native_solids, prog)
        except _NativeReadFailed as exc:
            logger.warning(
                "native STEP reader failed (%s); writing the file again with the pure-Python reader for %s",
                exc,
                src_path,
            )
    return _write_ifc(src_path, out_path, _iter_python_solids, prog)


def _scaled(gi, make_face_gen, scale: float) -> tuple:
    """A solid as :func:`_iter_native_solids` gives it, ``scale`` times as large."""
    from ada.geom.scaling import scale_item

    if make_face_gen is not None:
        return None, lambda: (scale_item(face, scale) for face in make_face_gen())
    return (None if gi is None else scale_item(gi, scale)), None


def _write_ifc(src_path, out_path, iter_solids, prog: ProgressFn) -> dict:
    """Write what ``iter_solids``, one of the two above, yields to a new file at ``out_path``."""
    import numpy as np

    import ada
    from ada.cadit.ifc.utils import create_guid
    from ada.cadit.ifc.write.write_ifc import IfcWriter
    from ada.cadit.step.read.stream_reader import detect_step_length_unit_scale
    from ada.geom.scaling import scale_apart

    prog("writing-ifc", 0.1)

    # ── bounded preamble: spatial structure only (no geometry) ──
    asm = ada.Assembly("StepImport")
    container = asm.add_part(ada.Part("Bodies"))
    store = asm.ifc_store
    writer = IfcWriter(store)
    store.writer = writer
    store.update_owner(asm.user)
    writer.sync_spatial_hierarchy()
    f = store.f
    _declare_length_unit(f, detect_step_length_unit_scale(src_path))
    owner_id = store.owner_history.id()
    body_ctx_id = store.get_context("Body").id()
    container_id = f.by_guid(container.guid).id()

    pre_text = f.to_string()
    cut = pre_text.rindex("ENDSEC;")
    head = pre_text[:cut].rstrip("\n")
    start_id = max((e.id() for e in f), default=0) + 1

    emitter = _IfcBrepEmitter(start_id - 1)
    # one shared identity placement (geometry is baked to world coords)
    pre_lines: list[str] = []
    ident_axis = emitter._axis2(pre_lines, (0, 0, 0), (0, 0, 1), (1, 0, 0))
    ident_place = emitter._emit(pre_lines, f"IfcLocalPlacement($,#{ident_axis})")

    emitted = skipped = total = 0
    # proxies: placed IfcBuildingElementProxy count (one per occurrence — matches
    # _count_ifc_proxies of the output). total_instances: every placed instance seen.
    # These are the parity metric, returned so the caller needn't re-scan the output.
    proxies = total_instances = 0
    reasons: Counter = Counter()
    left_out: Counter = Counter()  # solids of the file the reader has not yielded, by reason
    # Nested assembly tree rebuilt from instance_paths: each node (shared by rep_id)
    # becomes an IfcElementAssembly; children aggregate under it (IfcRelAggregates),
    # top-level nodes + flat leaves are contained in the storey. Bounded by node count.
    asm_nodes: dict = {}  # rep_id -> name
    asm_parent: dict = {}  # rep_id -> parent rep_id (None = root)
    node_children: dict = {}  # rep_id -> list of ("node", rep_id) | ("leaf", proxy_id)
    root_members: list = []  # ("node", rep_id) | ("leaf", proxy_id) directly under the storey

    def _register_path(parent_path):
        """Register the breadcrumb's assembly nodes + parent edges; return the deepest
        rep_id (the leaf's parent), or None for a flat solid."""
        if not parent_path:
            return None
        prev = None
        for level in parent_path:
            rep_id = level[0] if isinstance(level, (tuple, list)) else level
            nm = level[1] if (isinstance(level, (tuple, list)) and level[1]) else f"asm_{rep_id}"
            if rep_id not in asm_nodes:
                asm_nodes[rep_id] = nm
                asm_parent[rep_id] = prev
                node_children.setdefault(rep_id, [])
                (node_children[prev] if prev is not None else root_members).append(("node", rep_id))
            prev = rep_id
        return prev

    out = open(out_path, "w")
    try:
        out.write(head + "\n")
        out.write("\n".join(pre_lines) + "\n")
        lines: list[str] = []
        # Drain `lines` to disk as soon as it grows large — even within one solid —
        # so peak RSS stays bounded regardless of any single solid's complexity.
        emitter._flush = lambda buf: (out.write("\n".join(buf) + "\n"), buf.clear())
        for gi, make_face_gen, gid, color, mats, paths in iter_solids(src_path, left_out):
            total += 1
            total_instances += len(mats)
            base = gid if gid not in (None, "") else f"solid_{total}"
            any_ok = False
            scaled = {1.0: (gi, make_face_gen)}  # a placement may scale, as for a solid in a unit of its own
            for k, m in enumerate(mats):
                name = base if k == 0 else f"{base}/{k + 1}"
                scale, tf = scale_apart(None if m is None else [float(v) for v in np.asarray(m).reshape(-1)])
                if scale not in scaled:
                    scaled[scale] = _scaled(gi, make_face_gen, scale)
                gi_k, faces_k = scaled[scale]
                try:
                    # IFC entities are emitted children-before-parents, so a mid-solid
                    # failure leaves only orphan (unreferenced) lines — harmless SPF.
                    # Giant ConnectedFaceSet solids stream face-by-face (bounded RSS);
                    # everything else emits from the hydrated geom.
                    if faces_k is not None:
                        brep, rep_type = emitter.solid_streaming(lines, faces_k(), transform=tf)
                    else:
                        brep, rep_type = emitter.solid(lines, gi_k, transform=tf)
                    if brep is None:
                        continue
                    rep = emitter._emit(lines, f"IfcShapeRepresentation(#{body_ctx_id},'Body','{rep_type}',(#{brep}))")
                    pds = emitter._emit(lines, f"IfcProductDefinitionShape($,$,(#{rep}))")
                    nm = step_string(name)  # an IFC file codes its strings as a STEP file does
                    pid = emitter._emit(
                        lines,
                        f"IfcBuildingElementProxy('{create_guid()}',#{owner_id},{nm},$,$,#{ident_place},#{pds},$,$)",
                    )
                    proxies += 1  # one placed proxy written == one source instance preserved
                    # nest: aggregate under the leaf's parent assembly node, else storey
                    pp = list(paths[k][:-1]) if (paths and k < len(paths) and paths[k]) else None
                    parent_rep = _register_path(pp)
                    (node_children[parent_rep] if parent_rep is not None else root_members).append(("leaf", pid))
                    if color is not None:
                        cid = emitter._emit(lines, f"IfcColourRgb($,{_r(color[0])},{_r(color[1])},{_r(color[2])})")
                        sh = emitter._emit(lines, f"IfcSurfaceStyleShading(#{cid},0.)")
                        st = emitter._emit(lines, f"IfcSurfaceStyle($,.BOTH.,(#{sh}))")
                        emitter._emit(lines, f"IfcStyledItem(#{brep},(#{st}),$)")
                    any_ok = True
                except Exception as exc:  # noqa: BLE001 - one bad solid shouldn't sink the file
                    logger.warning("stream_step_to_ifc skipped %r: %s", name, exc)
            if any_ok:
                emitted += 1
            else:
                skipped += 1
                if gi is not None:
                    reasons[_unsupported_kind(gi)] += 1
                else:
                    reasons[_NO_GEOMETRY if make_face_gen is None else "ConnectedFaceSet(streamed)"] += 1
            # Flush by buffer size (not solid count) so a few huge solids can't spike RSS.
            if len(lines) >= 20000:
                out.write("\n".join(lines) + "\n")
                lines.clear()
                prog(f"writing-ifc {total}", 0.1 + 0.8 * min(0.99, total / 10000.0))
        if lines:
            out.write("\n".join(lines) + "\n")
            lines.clear()

        # ── trailing: assembly tree (IfcElementAssembly + IfcRelAggregates) + the
        # storey containment of every top-level element ──
        tail: list[str] = []

        def _e(body):
            emitter.nid += 1
            tail.append(f"#{emitter.nid}={body};")
            return emitter.nid

        # one IfcElementAssembly per node, then resolve child refs to entity ids
        node_entity = {
            rep: _e(f"IfcElementAssembly('{create_guid()}',#{owner_id},{step_string(nm)},$,$,#{ident_place},$,$,$,$)")
            for rep, nm in asm_nodes.items()
        }

        def _resolve(members):
            return [node_entity[rep] if kind == "node" else rep for kind, rep in members]

        for rep, kids in node_children.items():
            ids = _resolve(kids)
            if ids:
                refs = "(" + ",".join(f"#{i}" for i in ids) + ")"
                _e(f"IfcRelAggregates('{create_guid()}',#{owner_id},$,$,#{node_entity[rep]},{refs})")

        roots = _resolve(root_members)
        if roots:
            refs = "(" + ",".join(f"#{i}" for i in roots) + ")"
            _e(
                f"IfcRelContainedInSpatialStructure('{create_guid()}',#{owner_id},"
                f"'Physical model',$,{refs},#{container_id})"
            )
        if tail:
            out.write("\n".join(tail) + "\n")
        out.write("ENDSEC;\nEND-ISO-10303-21;\n")
    finally:
        out.close()

    n_left_out = sum(left_out.values())
    skipped += n_left_out
    total += n_left_out
    total_instances += n_left_out  # one each: where they are placed is not known
    reasons.update(left_out)
    if skipped:
        logger.warning("stream_step_to_ifc: %d/%d solids left out: %s", skipped, total, dict(reasons))
    prog("ready", 1.0)
    return {
        "emitted": emitted,
        "skipped": skipped,
        "total": total,
        "instances": proxies,
        "total_instances": total_instances,
        "reasons": dict(reasons),
    }


def _unsupported_kind(gi) -> str:
    import ada.geom.curves as cu
    import ada.geom.surfaces as su

    emittable_surf = (
        su.Plane,
        su.CylindricalSurface,
        su.ConicalSurface,
        su.SphericalSurface,
        su.ToroidalSurface,
        su.BSplineSurfaceWithKnots,
        su.SurfaceOfLinearExtrusion,
        su.SurfaceOfRevolution,
    )
    emittable_curve = (cu.Line, cu.Circle, cu.Ellipse, cu.BSplineCurveWithKnots)
    faces = getattr(gi, "cfs_faces", None) or ([gi] if hasattr(gi, "face_surface") else [])
    for fc in faces:
        s = getattr(fc, "face_surface", None)
        if s is not None and not isinstance(s, emittable_surf):
            return f"surface:{type(s).__name__}"
        for fb in getattr(fc, "bounds", []):
            for oe in getattr(fb.bound, "edge_list", []):
                ec = getattr(oe, "edge_element", oe)
                eg = getattr(ec, "edge_geometry", None)
                if eg is not None and not isinstance(eg, emittable_curve):
                    return f"curve:{type(eg).__name__}"
    return f"geometry:{type(gi).__name__}"
