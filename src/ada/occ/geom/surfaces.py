import math
from collections import Counter

from OCC.Core.Bnd import Bnd_Box
from OCC.Core.BRep import BRep_Builder, BRep_Tool
from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut, BRepAlgoAPI_Fuse
from OCC.Core.BRepBndLib import brepbndlib
from OCC.Core.BRepBuilderAPI import (
    BRepBuilderAPI_MakeEdge,
    BRepBuilderAPI_MakeFace,
    BRepBuilderAPI_MakePolygon,
    BRepBuilderAPI_MakeVertex,
    BRepBuilderAPI_MakeWire,
    BRepBuilderAPI_Sewing,
)
from OCC.Core.BRepCheck import BRepCheck_Analyzer
from OCC.Core.BRepTools import BRepTools_WireExplorer, breptools
from OCC.Core.Geom import (
    Geom_BSplineSurface,
    Geom_ConicalSurface,
    Geom_CylindricalSurface,
    Geom_SphericalSurface,
    Geom_ToroidalSurface,
)
from OCC.Core.Geom2d import Geom2d_BSplineCurve, Geom2d_Line, Geom2d_TrimmedCurve
from OCC.Core.Geom2dAPI import Geom2dAPI_PointsToBSpline
from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnSurf
from OCC.Core.gp import (
    gp_Ax3,
    gp_Cone,
    gp_Cylinder,
    gp_Dir,
    gp_Dir2d,
    gp_Lin2d,
    gp_Pln,
    gp_Pnt,
    gp_Pnt2d,
    gp_Sphere,
    gp_Torus,
)
from OCC.Core.ShapeFix import ShapeFix_Face
from OCC.Core.TColgp import TColgp_Array1OfPnt2d, TColgp_Array2OfPnt
from OCC.Core.TColStd import (
    TColStd_Array1OfInteger,
    TColStd_Array1OfReal,
    TColStd_Array2OfReal,
)
from OCC.Core.TopAbs import TopAbs_FACE, TopAbs_REVERSED
from OCC.Core.TopExp import TopExp_Explorer
from OCC.Core.TopLoc import TopLoc_Location
from OCC.Core.TopoDS import TopoDS_Compound, TopoDS_Face, TopoDS_Shape, TopoDS_Shell, TopoDS_Solid, topods

from ada.cad.exceptions import (  # noqa: F401 — used by lockstep wire build
    UnableToCreateCurveOCCGeom,
    UnableToCreateTesselationFromSolidOCCGeom,
)
from ada.config import Config, logger
from ada.geom import curves as geo_cu
from ada.geom import surfaces as geo_su
from ada.geom.curves import PolyLoop
from ada.geom.surfaces import FaceBasedSurfaceModel
from ada.occ.geom.curves import (
    make_edge_from_edge,
    make_wire_from_circle,
    make_wire_from_curve,
    make_wire_from_edge_loop,
    make_wire_from_face_bound,
    make_wire_from_indexed_poly_curve_geom,
    make_wire_from_poly_loop,
)
from ada.occ.utils import point3d, transform_shape_to_pos


def make_face_from_poly_loop(poly_loop: PolyLoop) -> TopoDS_Shape:
    wire = make_wire_from_poly_loop(poly_loop)
    return BRepBuilderAPI_MakeFace(wire).Shape()


def _loop_newell(loop: PolyLoop):
    """Newell area-vector of a planar loop — magnitude 2*area, direction the winding normal.
    Robust for non-convex polygons."""
    import numpy as np

    pts = np.asarray([list(p)[:3] for p in loop.polygon], float)
    n = np.zeros(3)
    for i in range(len(pts)):
        n += np.cross(pts[i], pts[(i + 1) % len(pts)])
    return n


def make_planar_face_from_bounds(bounds) -> TopoDS_Shape:
    """Planar (IfcFace / faceted-brep) face from its ``FaceBound`` list: the first loop is the
    outer boundary, any further loops are cut as holes. The old faceted-brep path used only
    ``bounds[0]`` and dropped inner bounds, so a face with an opening (e.g. a basin's rim, whose
    IfcFaceOuterBound carries an IfcFaceBound hole for the mouth) built as a solid cap.

    A hole wire must wind opposite to the outer for MakeFace to subtract it, and sources are
    inconsistent about the inner loop's stored direction — so decide per inner loop from its
    winding relative to the outer normal rather than trusting a fixed convention."""
    import numpy as np

    outer = bounds[0].bound
    if not isinstance(outer, PolyLoop):
        raise NotImplementedError(f"Only PolyLoop bounds supported for Face, not {type(outer)}")
    onrm = _loop_newell(outer)
    mk = BRepBuilderAPI_MakeFace(make_wire_from_poly_loop(outer), True)  # True: plane inferred from the wire
    for fb in bounds[1:]:
        inner = fb.bound
        if not isinstance(inner, PolyLoop):
            raise NotImplementedError(f"Only PolyLoop inner bounds supported for Face, not {type(inner)}")
        inner_wire = make_wire_from_poly_loop(inner)
        if float(np.dot(_loop_newell(inner), onrm)) > 0.0:  # inner winds like the outer -> reverse to cut a hole
            inner_wire.Reverse()
        mk.Add(inner_wire)
    return mk.Face()


def make_face_from_indexed_poly_curve_geom(curve: geo_cu.IndexedPolyCurve) -> TopoDS_Shape:
    wire = make_wire_from_indexed_poly_curve_geom(curve)
    return BRepBuilderAPI_MakeFace(wire).Shape()


def make_face_from_circle(circle: geo_cu.Circle):
    if circle.radius <= 0:
        from ada.config import logger

        logger.error(f"make_face_from_circle: bad radius={circle.radius} at {circle.position.location}")
    circle_wire = make_wire_from_circle(circle)
    return BRepBuilderAPI_MakeFace(circle_wire).Shape()


# Above this face count the imprinting fuse below is skipped: beam shells and other structural
# plate sets have a handful of faces, while a tessellated IfcFaceBasedSurfaceModel can carry many —
# it must not pay O(n) sequential booleans and, being an already-conforming tessellation, needs no
# imprinting.
_FBSM_IMPRINT_MAX_FACES = 24


def _single_polyloop_of_face(cfs_face) -> "PolyLoop | None":
    """Outer ``PolyLoop`` of a hole-free planar ``Face``, else ``None``. A beam shell's plates (an
    I-beam's web + flanges) are exactly these; a tessellated face with holes or a non-PolyLoop bound
    is left to the faithful compound path."""
    if type(cfs_face) is not geo_su.Face:
        return None
    if len(cfs_face.bounds) != 1:
        return None
    outer = cfs_face.bounds[0].bound
    return outer if isinstance(outer, PolyLoop) else None


def make_shell_from_face_based_surface_geom(surface: FaceBasedSurfaceModel) -> TopoDS_Shape:
    """Build an IfcFaceBasedSurfaceModel — a set of IfcConnectedFaceSets — into an OCC shape.

    A small hole-free planar plate set (a parametric beam's disconnected web/flange plates) is
    *imprinted*: ``BRepAlgoAPI_Fuse`` of the coincident planar plates splits each flange along the
    web line where they meet (3 plates -> 5 faces), which is what a conforming shell FEM mesh needs
    (no hanging nodes at the web/flange T-junctions). Disjoint plates fuse to a plain compound, so
    this only changes touching geometry.

    Everything else (a large / non-planar / holed IfcFaceBasedSurfaceModel from the reader) builds
    as a faithful compound of per-connected-set shells — each Face read via its ``bounds`` — so an
    n-face surface model renders and exports without paying the boolean cost or needing imprinting.
    """
    faces = [f for cfs in surface.fbsm_faces for f in cfs.cfs_faces]
    loops = [_single_polyloop_of_face(f) for f in faces]
    if 0 < len(faces) <= _FBSM_IMPRINT_MAX_FACES and all(loop is not None for loop in loops):
        try:
            fused = None
            for loop in loops:
                face = make_face_from_poly_loop(loop)
                fused = face if fused is None else BRepAlgoAPI_Fuse(face, fused).Shape()
            if fused is not None:
                return fused
        except Exception:  # noqa: BLE001 - any boolean failure falls back to the faithful compound
            pass

    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for cfs in surface.fbsm_faces:
        builder.Add(compound, make_shell_from_connected_face_set_geom(cfs))
    return compound


def make_shell_from_curve_bounded_plane_geom(surface: geo_su.CurveBoundedPlane) -> TopoDS_Shape:
    if isinstance(surface.outer_boundary, geo_cu.IndexedPolyCurve):
        outer_curve = surface.outer_boundary
        face = make_face_from_indexed_poly_curve_geom(outer_curve)
        for inner_curve in map(make_face_from_curve, surface.inner_boundaries):
            face = BRepAlgoAPI_Cut(face, inner_curve).Shape()
    else:
        raise NotImplementedError(f"Curve type {type(surface.outer_boundary)} not implemented")

    position = surface.basis_surface.position
    face = transform_shape_to_pos(face, position.location, position.axis, position.ref_direction)

    return face


def make_bspline_surface_with_knots(
    advanced_face: geo_su.BSplineSurfaceWithKnots | geo_su.RationalBSplineSurfaceWithKnots,
) -> Geom_BSplineSurface:
    # Define control points
    num_u = advanced_face.get_num_u_control_points()
    num_v = advanced_face.get_num_v_control_points()
    control_points = TColgp_Array2OfPnt(1, num_u, 1, num_v)

    # Fill control points grid
    for u in range(0, num_u):
        for v in range(0, num_v):
            val = advanced_face.control_points_list[u][v]
            control_points.SetValue(u + 1, v + 1, gp_Pnt(val.x, val.y, val.z))

    # Set degrees (order = degree + 1)
    degree_u = advanced_face.u_degree
    degree_v = advanced_face.v_degree

    num_u_knots = len(advanced_face.u_knots)
    num_v_knots = len(advanced_face.v_knots)

    # Define knots for U direction
    knots_u = TColStd_Array1OfReal(1, num_u_knots)
    for i, knot in enumerate(advanced_face.u_knots, start=1):
        knots_u.SetValue(i, knot)

    # Define multiplicities for U direction
    multiplicities_u = TColStd_Array1OfInteger(1, num_u_knots)
    for i, mult in enumerate(advanced_face.u_multiplicities, start=1):
        multiplicities_u.SetValue(i, mult)

    # Define knots for V direction
    knots_v = TColStd_Array1OfReal(1, num_v_knots)
    for i, knot in enumerate(advanced_face.v_knots, start=1):
        knots_v.SetValue(i, knot)

    # Define multiplicities for V direction
    multiplicities_v = TColStd_Array1OfInteger(1, num_v_knots)
    for i, mult in enumerate(advanced_face.v_multiplicities, start=1):
        multiplicities_v.SetValue(i, mult)

    if Config().general_debug:
        # print the contents of each array
        logger.debug("Control points:")
        for u in range(1, num_u + 1):
            for v in range(1, num_v + 1):
                logger.debug(
                    control_points.Value(u, v).X(), control_points.Value(u, v).Y(), control_points.Value(u, v).Z()
                )
        logger.debug("Knots in U direction:")
        for i in range(1, num_u_knots + 1):
            logger.debug(knots_u.Value(i))
        logger.debug("Multiplicities in U direction:")
        for i in range(1, num_u_knots + 1):
            logger.debug(multiplicities_u.Value(i))
        logger.debug("Knots in V direction:")
        for i in range(1, num_v_knots + 1):
            logger.debug(knots_v.Value(i))
        logger.debug("Multiplicities in V direction:")
        for i in range(1, num_v_knots + 1):
            logger.debug(multiplicities_v.Value(i))
    if type(advanced_face) is geo_su.RationalBSplineSurfaceWithKnots:
        # Define weights
        weights_data = advanced_face.weights_data
        num_weights = len(weights_data)
        # **Define weights**
        weights = TColStd_Array2OfReal(1, num_u, 1, num_v)
        # Fill weights grid
        for u in range(0, num_u):
            for v in range(0, num_v):
                weight = weights_data[u][v]
                weights.SetValue(u + 1, v + 1, weight)

        if Config().general_debug:
            logger.debug("Weights:")
            for i in range(1, num_weights + 1):
                logger.debug(weights.Value(i))

        # Create the B-Spline surface
        bspline_surface = Geom_BSplineSurface(
            control_points,  # Control points
            weights,  # Weights
            knots_u,  # Knots in U direction
            knots_v,  # Knots in V direction
            multiplicities_u,  # Multiplicities in U direction
            multiplicities_v,  # Multiplicities in V direction
            degree_u,  # Degree in U direction
            degree_v,  # Degree in V direction
            False,  # Is the surface periodic in U direction
            False,  # Is the surface periodic in V direction
        )
    else:
        # Create the B-Spline surface
        bspline_surface = Geom_BSplineSurface(
            control_points,  # Control points
            knots_u,  # Knots in U direction
            knots_v,  # Knots in V direction
            multiplicities_u,  # Multiplicities in U direction
            multiplicities_v,  # Multiplicities in V direction
            degree_u,  # Degree in U direction
            degree_v,  # Degree in V direction
            False,  # Is the surface periodic in U direction
            False,  # Is the surface periodic in V direction
        )

    return bspline_surface


def update_edges_4corners(edges, builder, face_surface):
    # Create corresponding 2D curves in the parametric space (u-v space) of the B-Spline surface
    uv1 = gp_Pnt2d(0.0, 0.0)
    uv2 = gp_Pnt2d(0.0, 1.0)
    uv3 = gp_Pnt2d(1.0, 1.0)
    uv4 = gp_Pnt2d(1.0, 0.0)

    c2d_edges = [
        Geom2d_TrimmedCurve(Geom2d_Line(gp_Lin2d(uv1, gp_Dir2d(uv2.XY() - uv1.XY()))), 0.0, 1.0),
        Geom2d_TrimmedCurve(Geom2d_Line(gp_Lin2d(uv2, gp_Dir2d(uv3.XY() - uv2.XY()))), 0.0, 1.0),
        Geom2d_TrimmedCurve(Geom2d_Line(gp_Lin2d(uv3, gp_Dir2d(uv4.XY() - uv3.XY()))), 0.0, 1.0),
        Geom2d_TrimmedCurve(Geom2d_Line(gp_Lin2d(uv4, gp_Dir2d(uv1.XY() - uv4.XY()))), 0.0, 1.0),
    ]

    # Assign the 2D curves to the edges on the B-Spline surface using the correct signature
    identity_location = TopLoc_Location()  # No transformation (identity)
    for i, edge in enumerate(edges):
        builder.UpdateEdge(edge, c2d_edges[i], face_surface, identity_location, 1e-6)


def _build_geom2d_bspline(pcurve_geom):
    """Construct a Geom2d_BSplineCurve from a Pcurve2dBSpline dataclass.

    Returns None on construction failure; the caller can fall back to
    the regenerative path."""
    cps = pcurve_geom.control_points_2d
    knots = list(pcurve_geom.knots)
    mults = list(pcurve_geom.knot_multiplicities)
    if not cps or not knots or len(knots) != len(mults):
        return None
    n_poles = len(cps)
    poles = TColgp_Array1OfPnt2d(1, n_poles)
    for i, cp in enumerate(cps, start=1):
        poles.SetValue(i, gp_Pnt2d(float(cp[0]), float(cp[1])))
    knots_arr = TColStd_Array1OfReal(1, len(knots))
    mults_arr = TColStd_Array1OfInteger(1, len(mults))
    for i, (k, m) in enumerate(zip(knots, mults), start=1):
        knots_arr.SetValue(i, float(k))
        mults_arr.SetValue(i, int(m))
    try:
        if pcurve_geom.weights:
            weights_arr = TColStd_Array1OfReal(1, len(pcurve_geom.weights))
            for i, w in enumerate(pcurve_geom.weights, start=1):
                weights_arr.SetValue(i, float(w))
            return Geom2d_BSplineCurve(
                poles,
                weights_arr,
                knots_arr,
                mults_arr,
                int(pcurve_geom.degree),
                bool(pcurve_geom.closed),
            )
        return Geom2d_BSplineCurve(
            poles,
            knots_arr,
            mults_arr,
            int(pcurve_geom.degree),
            bool(pcurve_geom.closed),
        )
    except Exception as ex:
        logger.warning(f"Geom2d_BSplineCurve construction failed: {ex}")
        return None


def _pcurve_trim_range(c2d, face_surface, edge_start, edge_end):
    """Sub-range ``[s_a, s_b]`` of the pcurve whose 3D image spans the edge.

    A single SAT pcurve is often *shared* by several coedges along one UV side
    of a face — each coedge is a different sub-segment, but the explicit pcurve
    carries the whole side's UV trajectory. The edge's own ``[t_start, t_end]``
    is in the 3D-curve's parameter space, which is offset/reversed relative to
    the pcurve's, so we can't slice the pcurve by it directly. Instead, map the
    edge's *3D endpoints* into pcurve space: sample the pcurve, push each sample
    through the surface, and pick the parameters whose 3D images are nearest the
    edge's two endpoints. Returns ``None`` when the pcurve already matches the
    edge's length (no trim needed) or the endpoints aren't usable."""
    if edge_start is None or edge_end is None:
        return None
    s0 = float(c2d.FirstParameter())
    s1 = float(c2d.LastParameter())
    if abs(s1 - s0) <= 1e-9:
        return None
    import numpy as _np

    a = _np.asarray(list(edge_start)[:3], dtype=float)
    b = _np.asarray(list(edge_end)[:3], dtype=float)
    edge_len = float(_np.linalg.norm(b - a))
    if edge_len <= 1e-9:
        return None
    tol = 0.05 * edge_len  # endpoints "coincide" within 5% of the edge length

    def _surf3d(s):
        uv = c2d.Value(s)
        p = face_surface.Value(uv.X(), uv.Y())
        return _np.array([p.X(), p.Y(), p.Z()])

    # Cheap common-case test: when the pcurve's own ends already land on the
    # edge's endpoints (either order), the edge uses the whole pcurve — no trim,
    # so skip the 200-sample scan. Only a *shared* pcurve (longer than the edge)
    # extends past the endpoints and needs trimming.
    e0, e1 = _surf3d(s0), _surf3d(s1)
    ends_match = (_np.linalg.norm(e0 - a) <= tol and _np.linalg.norm(e1 - b) <= tol) or (
        _np.linalg.norm(e0 - b) <= tol and _np.linalg.norm(e1 - a) <= tol
    )
    if ends_match:
        return None

    ss = _np.linspace(s0, s1, 200)
    pts = _np.array([_surf3d(s) for s in ss])
    s_a = float(ss[int(_np.argmin(_np.linalg.norm(pts - a, axis=1)))])
    s_b = float(ss[int(_np.argmin(_np.linalg.norm(pts - b, axis=1)))])
    lo, hi = (s_a, s_b) if s_a <= s_b else (s_b, s_a)
    if hi - lo <= 1e-9:
        return None
    return lo, hi


def _make_edge_from_pcurve(pcurve_geom, face_surface, edge_start=None, edge_end=None):
    """Build an OCC edge from a 2D BSpline pcurve + the face's surface.

    The 3D parametrization is derived implicitly by OCCT from
    surface(pcurve(t)), so 2D and 3D are guaranteed-consistent.

    ``edge_start`` / ``edge_end`` (the coedge's 3D endpoints) let us trim a
    *shared* pcurve to this coedge's sub-segment — without the trim, a
    split-edge wire traces the whole UV side twice, self-intersects, and
    BRepMesh grids only half the face (the hull-skin "missing triangles").
    Returns None on any failure so the caller falls back to building from the
    SAT-supplied 3D BSpline + reparam.
    """
    c2d = _build_geom2d_bspline(pcurve_geom)
    if c2d is None:
        return None
    try:
        first = float(c2d.FirstParameter())
        last = float(c2d.LastParameter())
        try:
            trim = _pcurve_trim_range(c2d, face_surface, edge_start, edge_end)
        except Exception as ex:
            logger.debug("pcurve trim probe failed, using full range: %s", ex)
            trim = None
        if trim is not None:
            first, last = trim
        maker = BRepBuilderAPI_MakeEdge(c2d, face_surface, first, last)
        if not maker.IsDone():
            return None
        return maker.Edge()
    except Exception as ex:
        logger.warning(f"BRepBuilderAPI_MakeEdge(c2d, surface) failed: {ex}")
        return None


def update_edges_uv_gen(edges, builder, face_surface, supplied_pcurves=None) -> tuple[int, int]:
    """Attach UV-space (p-curve) BSpline curves to each edge of a wire
    on a Geom_BSplineSurface. Returns (n_updated, n_total).

    When ``supplied_pcurves`` is provided (one entry per edge, ``None``
    where unavailable), each non-None pcurve is attached directly via
    ``BRep_Builder.UpdateEdge`` — this is the SAT-authored UV curve, no
    reprojection. Edges without a supplied pcurve fall through to the
    regenerative sampling path, which is fragile and gated by several
    sanity checks to avoid OCCT heap corruption (``double free`` /
    ``Knots interval values too close``).

    Edges where the construction fails are left without a p-curve; the
    caller (``make_face_from_geom``) treats any incomplete update as a
    degenerate face and skips it.
    """
    identity_location = TopLoc_Location()  # No transformation (identity)
    n_total = 0
    n_updated = 0
    for idx, edge in enumerate(edges):
        # Edges where ``supplied_pcurves[idx] is None`` were built by
        # ``_make_edge_from_pcurve`` (drive_edge path) — the OCC edge
        # already carries a consistent 2D pcurve from the
        # ``BRepBuilderAPI_MakeEdge(c2d, surface, t1, t2)`` constructor.
        # Don't re-process them: regen would (a) overwrite the
        # authored pcurve with a noisier one or (b) fail one of the
        # safety pre-screens and be counted as a failed update,
        # falsely tripping the strict ``n_updated < n_total`` guard
        # in ``_build_bspline_wire``. They're not in scope for this
        # function's "make sure every edge has a pcurve" purpose, so
        # skip them entirely (don't count toward n_total either).
        if supplied_pcurves is not None and idx < len(supplied_pcurves):
            if supplied_pcurves[idx] is None:
                continue
        n_total += 1
        # A supplied pcurve reaching here means the drive-edge path could not
        # build this coedge from it, so reproject the 3D curve onto the surface
        # (regen path below). The old "attach the raw UV curve via affine knot
        # remap" fast path was removed: it mis-stretched shared pcurves onto each
        # coedge's range and produced self-intersecting wires / zero-area faces.
        try:
            # Get the 3D curve of the edge
            edge_curve_handle, first, last = BRep_Tool.Curve(edge)
            if edge_curve_handle is None:
                continue

            # Sample points along the edge
            num_samples = 30
            parameters = [first + (last - first) * i / (num_samples - 1) for i in range(num_samples)]
            points_3d = [edge_curve_handle.Value(u) for u in parameters]
            # Project points onto the surface to get (u,v) parameters
            array_2d_points = TColgp_Array1OfPnt2d(1, num_samples)
            projection_failed = False
            for i, pt in enumerate(points_3d):
                projector = GeomAPI_ProjectPointOnSurf(pt, face_surface)
                if projector.NbPoints() == 0:
                    projection_failed = True
                    break
                u, v = projector.LowerDistanceParameters()
                if not (math.isfinite(u) and math.isfinite(v)):
                    projection_failed = True
                    break
                array_2d_points.SetValue(i + 1, gp_Pnt2d(u, v))
            if projection_failed:
                logger.warning("Failed to project edge sample onto BSpline surface; skipping p-curve update")
                continue
            # Pre-screen inputs before handing to Geom2dAPI_PointsToBSpline.
            # The constructor with chord-length parametrisation panics on
            # near-duplicate samples and the failure path is what corrupts
            # the OCCT heap (observed: ``double free or corruption`` even
            # when we discarded the output curve). Refusing the result
            # downstream is too late — we must avoid the call itself when
            # the inputs would trigger ``Knots interval values too close``.
            CHORD_TOL = 1.0e-9
            UV_INPUT_LIMIT = 1.0e6
            uv_pts = [array_2d_points.Value(i + 1) for i in range(num_samples)]
            # Reject huge UV magnitudes — these mean the projection landed on
            # an unbounded extension of the surface and the BSpline build
            # multiplies the magnitude further before reporting failure.
            if any(abs(p.X()) > UV_INPUT_LIMIT or abs(p.Y()) > UV_INPUT_LIMIT for p in uv_pts):
                logger.warning("UV samples grossly out of range; skipping p-curve update")
                continue
            chord_total = 0.0
            min_chord = float("inf")
            for i in range(1, num_samples):
                a, b = uv_pts[i - 1], uv_pts[i]
                d = math.hypot(b.X() - a.X(), b.Y() - a.Y())
                chord_total += d
                if d < min_chord:
                    min_chord = d
            if not math.isfinite(chord_total) or chord_total < CHORD_TOL or min_chord < CHORD_TOL:
                logger.warning(
                    "UV samples are near-duplicates "
                    f"(chord_total={chord_total:.3e}, min_chord={min_chord:.3e}); "
                    "skipping p-curve update to avoid Geom2dAPI_PointsToBSpline heap corruption"
                )
                continue
            # Build a Geom2d_BSplineCurve from the (u,v) points
            # 3rd param is Approx_ChordLength (1) or Approx_Centripetal (2) or Approx_IsoParametric (3)
            # We use default (Approx_ChordLength) which is usually fine for ordered points
            interpolator = Geom2dAPI_PointsToBSpline(array_2d_points)
            if not interpolator.IsDone():
                logger.warning(f"Failed to create 2D BSpline for edge {edge}")
                continue

            c2d_edge = interpolator.Curve()
            # Sanity-check the constructed curve. IsDone() can return True
            # for garbage geometry (degenerate inputs producing a curve
            # whose Value() returns 1e+13-magnitude points). Such curves
            # crash BRepBuilderAPI_MakeFace / ShapeFix later. Sample three
            # parameters (start, mid, end) and reject anything non-finite
            # or grossly out of range — UV is normally [0, 1]^2.
            UV_SANITY_LIMIT = 1.0e6
            try:
                c2d_first = c2d_edge.FirstParameter()
                c2d_last = c2d_edge.LastParameter()
                samples = (
                    c2d_edge.Value(c2d_first),
                    c2d_edge.Value((c2d_first + c2d_last) * 0.5),
                    c2d_edge.Value(c2d_last),
                )
            except Exception:
                logger.warning("constructed p-curve threw on Value(); treating as failed")
                continue
            bad_curve = False
            for s in samples:
                if not (math.isfinite(s.X()) and math.isfinite(s.Y())):
                    bad_curve = True
                    break
                if abs(s.X()) > UV_SANITY_LIMIT or abs(s.Y()) > UV_SANITY_LIMIT:
                    bad_curve = True
                    break
            if bad_curve:
                logger.warning("constructed p-curve produced out-of-range UV; treating as failed")
                continue
            # Now assign the 2D curve to the edge
            builder.UpdateEdge(edge, c2d_edge, face_surface, identity_location, 1e-6)
            n_updated += 1
        except Exception as ex:
            # Standard_ConstructionError ("Knots interval values too close")
            # comes through here. Leaving the edge un-updated is OK; the
            # caller raises if any edge failed so the whole face is
            # skipped rather than passed half-built into MakeFace.
            logger.warning(f"Error updating edge p-curve: {ex}")
    return n_updated, n_total


def _curve_on_surface(edge, face_surface):
    """Wrap BRep_Tool.CurveOnSurface so we tolerate both pythonocc return
    shapes seen in the wild: ``[curve, first, last]`` (3-tuple, common)
    and ``[first, last]`` (2-tuple, where the curve handle is omitted on
    NULL — observed on the prod worker's pythonocc build). Returns
    ``(curve_or_None, first, last)`` and never raises ValueError on
    unpack."""
    result = BRep_Tool.CurveOnSurface(edge, face_surface, TopLoc_Location())
    if not isinstance(result, (list, tuple)):
        return None, 0.0, 0.0
    if len(result) >= 3:
        # Standard shape; ignore any trailing optional fields.
        return result[0], float(result[1]), float(result[2])
    if len(result) == 2:
        a, b = result
        # Some pythonocc builds collapse the NULL curve handle and
        # return just the parameter range. Recognise that as "no
        # p-curve here" and let the caller skip the edge.
        if isinstance(a, (int, float)) and isinstance(b, (int, float)):
            return None, float(a), float(b)
        # Other rarer shape: (curve, (first, last)).
        if isinstance(b, (list, tuple)) and len(b) == 2:
            return a, float(b[0]), float(b[1])
    return None, 0.0, 0.0


def is_wire_cw(wire, face_surface):
    # Calculate signed area of the polygon formed by edge endpoints in UV space.
    # Raises UnableToCreateTesselationFromSolidOCCGeom when any p-curve sample
    # is non-finite or the resulting area is unreasonable — these are the
    # tells that an upstream Geom2dAPI_PointsToBSpline produced garbage and
    # feeding the wire into MakeFace/ShapeFix would corrupt the OCCT heap
    # (observed crash: ``double free or corruption`` mid-tessellation).
    AREA_SANITY_LIMIT = 1.0e10  # UV is normally in [0, 1]^2 — anything past this is garbage.
    area = 0.0
    exp = (
        BRepTools_WireExplorer(wire, face_surface)
        if isinstance(face_surface, TopoDS_Face)
        else BRepTools_WireExplorer(wire)
    )
    # WireExplorer iterates edges in wire order
    while exp.More():
        edge = exp.Current()
        # Get p-curve
        curve, first, last = _curve_on_surface(edge, face_surface)
        if curve:
            # Note: WireExplorer handles orientation. If edge is REVERSED in wire,
            # it still returns the edge with REVERSED orientation.
            # However, we need UV coords following the LOOP direction.

            p1 = curve.Value(first)
            p2 = curve.Value(last)

            for pt in (p1, p2):
                if not (math.isfinite(pt.X()) and math.isfinite(pt.Y())):
                    raise UnableToCreateTesselationFromSolidOCCGeom(
                        "BSpline-surface p-curve returned non-finite UV — degenerate face, skipping."
                    )

            # Handle orientation
            if edge.Orientation() == TopAbs_REVERSED:
                # Wire goes Last -> First
                uv_start = p2
                uv_end = p1
            else:
                # Wire goes First -> Last
                uv_start = p1
                uv_end = p2

            # Integration term (Shoelace formula)
            # Sum (x2 - x1) * (y2 + y1)
            area += (uv_end.X() - uv_start.X()) * (uv_end.Y() + uv_start.Y())

        exp.Next()

    if not math.isfinite(area) or abs(area) > AREA_SANITY_LIMIT:
        raise UnableToCreateTesselationFromSolidOCCGeom(
            f"Wire signed area {area!r} is non-finite or out of range — degenerate face, skipping."
        )

    # Area > 0 means CW (for standard UV coords where U=Right, V=Up)
    # Area < 0 means CCW
    logger.debug(f"Wire signed area: {area}")
    return area > 0


def create_wire_from_bounds(bounds, face_surface, builder: BRep_Builder):
    edges = []
    for edge_loop in bounds:
        for para_edge in edge_loop.bound.edge_list:
            occ_edge = BRepBuilderAPI_MakeEdge(point3d(para_edge.start), point3d(para_edge.end)).Edge()
            edges.append(occ_edge)

    n_updated, n_total = update_edges_uv_gen(edges, builder, face_surface)
    if n_updated < n_total:
        raise UnableToCreateTesselationFromSolidOCCGeom(
            f"create_wire_from_bounds: p-curve update incomplete ({n_updated}/{n_total})"
        )

    # if len(edges) == 4:
    #     update_edges_4corners(edges, builder, face_surface)
    # else:
    #     update_edges_uv_gen(edges, builder, face_surface)

    wire_maker = BRepBuilderAPI_MakeWire()
    for edge in edges:
        wire_maker.Add(edge)

    return wire_maker.Wire()


def _points_close(a, b, tol: float = 1e-6) -> bool:
    try:
        return all(abs(float(x) - float(y)) <= tol for x, y in zip(a, b))
    except Exception:
        return False


def _has_full_circle_edge(advanced_face: geo_su.AdvancedFace) -> bool:
    """True if any boundary edge is a full circle/ellipse (start == end) — the
    signature of a face that is *closed* in a parametric direction (a full cylinder /
    cone / torus tube), which OCC represents with a seam, not a simple wire."""
    for fb in advanced_face.bounds:
        for oe in getattr(getattr(fb, "bound", None), "edge_list", []):
            ec = getattr(oe, "edge_element", None)
            geom = getattr(ec, "edge_geometry", None)
            if isinstance(geom, (geo_cu.Circle, geo_cu.Ellipse)) and _points_close(oe.start, oe.end):
                return True
    return False


def _sample_curve_edge_occ(oe, n: int = 12) -> list[tuple]:
    """Interior 3D samples *along the edge's own arc* via its OCC 3D curve.

    Endpoint-only sampling underestimates a curved edge's extent: a B-spline or
    elliptic edge that bulges in one direction between two endpoints sharing a
    coordinate reads as zero-extent there, which made genuine curved cylinder/cone
    faces (boundary = circle + B-spline) collapse to a degenerate parameter range and
    get dropped. Walking the 3D curve recovers the real swept set.

    Crucially, sample only the segment between the oriented edge's *actual* endpoints:
    ``make_edge_from_edge`` can yield an untrimmed full curve (a partial elliptic arc
    builds the whole ellipse), and walking its whole parameter range would sweep the
    entire surface — over-covering the boundary so the param-extent rebuild spans far
    too much and the face is rejected as a runaway. Endpoint parameters are recovered
    by projection; a genuinely closed edge (start == end) is walked over its full
    range. Returns [] when the edge can't be built/sampled (caller keeps endpoints)."""
    try:
        from OCC.Core.BRep import BRep_Tool
        from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnCurve
        from OCC.Core.gp import gp_Pnt

        occ_edge = make_edge_from_edge(oe)
        res = BRep_Tool.Curve(occ_edge)
        curve = res[0]
        if curve is None:
            return []
        f, l = float(res[1]), float(res[2])

        if _points_close(oe.start, oe.end):
            # genuinely closed edge: walk the full curve
            t0, t1 = f, l
        elif getattr(oe, "t_start", None) is not None and getattr(oe, "t_end", None) is not None:
            # Trimmed on its own parameter, the edge make_edge_from_edge built IS the arc, half a
            # turn or more included -- the shortest arc below guessed the other one there (a
            # three-quarter elliptic sector rebuilt as its quarter; Krande/adapy#435).
            t0, t1 = f, l
        else:

            def _param(pt):
                proj = GeomAPI_ProjectPointOnCurve(gp_Pnt(*[float(x) for x in pt]), curve)
                return proj.LowerDistanceParameter() if proj.NbPoints() > 0 else None

            t0 = _param(oe.start)
            t1 = _param(oe.end)
            if t0 is None or t1 is None:
                t0, t1 = f, l
            elif curve.IsPeriodic():
                # Take the SHORTEST arc between the endpoints. These samples only
                # estimate the boundary's parameter extent, and a face's boundary arc
                # lies on the near side; the long way around would sweep off the face
                # (the over-cover that rejected the rebuild). Direction-agnostic, so it
                # doesn't depend on whether make_edge_from_edge aligned the curve sense.
                per = curve.Period()
                d = (t1 - t0) % per
                if d > per / 2.0:
                    d -= per
                t1 = t0 + d
            elif t1 < t0:
                t0, t1 = t1, t0

        if not (math.isfinite(t0) and math.isfinite(t1)) or abs(t1 - t0) < 1e-12:
            return []
        out = []
        for k in range(n + 1):
            p = curve.Value(t0 + (t1 - t0) * k / n)
            out.append((p.X(), p.Y(), p.Z()))
        return out
    except Exception:  # noqa: BLE001 - fall back to endpoints
        return []


def _sample_edge_points(oe):
    """World-space sample points along one oriented edge. A circular edge is sampled
    analytically along its arc (the full period for a closed circle); other *curved*
    edges (B-spline, ellipse) are walked along their OCC 3D curve so the projected
    parameter range captures their real swept extent; straight edges contribute their
    endpoints (a line's extent is fully described by its ends)."""
    import math

    pts = [
        (float(oe.start[0]), float(oe.start[1]), float(oe.start[2])),
        (float(oe.end[0]), float(oe.end[1]), float(oe.end[2])),
    ]
    ec = getattr(oe, "edge_element", oe)
    g = getattr(ec, "edge_geometry", None)
    if isinstance(g, geo_cu.Circle):
        pos = g.position
        c = [float(x) for x in pos.location]
        z = [float(x) for x in pos.axis]
        xd = [float(x) for x in pos.ref_direction]
        yd = (z[1] * xd[2] - z[2] * xd[1], z[2] * xd[0] - z[0] * xd[2], z[0] * xd[1] - z[1] * xd[0])
        r = float(g.radius)
        if _points_close(oe.start, oe.end):
            a0, a1 = 0.0, 2.0 * math.pi
        else:
            # Partial arc: sample between the endpoint angles ALONG THE OCCUPIED ARC.
            # The arc's point-set is fully determined by the EdgeCurve alone: from
            # start to end going in the circle's positive parametric direction when
            # ``same_sense``, negative otherwise. Crucially this ignores
            # ``OrientedEdge.orientation`` — readers differ on whether they pre-swap
            # the oriented edge's endpoints (the STEP stream reader does, the SAT
            # converter doesn't), but every producer authors EdgeCurve(start, end,
            # same_sense) with the same semantics. Sampling the complement arc here
            # widened the parameter extent to the full period, so a small wedge face
            # rebuilt as a spurious full cylinder/cone band.
            def _ang(p):
                d = (p[0] - c[0], p[1] - c[1], p[2] - c[2])
                return math.atan2(
                    d[0] * yd[0] + d[1] * yd[1] + d[2] * yd[2],
                    d[0] * xd[0] + d[1] * xd[1] + d[2] * xd[2],
                )

            same_sense = bool(getattr(ec, "same_sense", True))
            ec_start = getattr(ec, "start", oe.start)
            ec_end = getattr(ec, "end", oe.end)
            a0, a1 = _ang(ec_start), _ang(ec_end)
            if same_sense:
                if a1 <= a0:
                    a1 += 2.0 * math.pi
            else:
                if a1 >= a0:
                    a1 -= 2.0 * math.pi
        for k in range(13):
            a = a0 + (a1 - a0) * k / 12.0
            ca, sa = math.cos(a), math.sin(a)
            pts.append(
                (
                    c[0] + r * (ca * xd[0] + sa * yd[0]),
                    c[1] + r * (ca * xd[1] + sa * yd[1]),
                    c[2] + r * (ca * xd[2] + sa * yd[2]),
                )
            )
    elif isinstance(g, (geo_cu.BSplineCurveWithKnots, geo_cu.Ellipse)):
        # Curved non-circular edge: endpoints miss the interior bulge, so walk the
        # real 3D curve. This is what recovers cylinder/cone faces whose boundary is
        # a circle + a B-spline that sweeps the axial direction.
        pts.extend(_sample_curve_edge_occ(oe))
    return pts


def _param_extent(vals: list[float], periodic: bool, period: float) -> tuple[float, float]:
    """Bounding parameter interval for ``vals``. For a periodic direction: if the
    samples cover (nearly) the whole period the face is closed → return [0, period];
    otherwise the face spans the arc on the far side of the largest gap (handling the
    seam wraparound)."""
    lo, hi = min(vals), max(vals)
    if not periodic or (hi - lo) < 1e-9:
        return lo, hi
    s = sorted(vals)
    best_gap = (s[0] + period) - s[-1]  # the wraparound gap
    best_i = -1  # -1 == the gap is at the seam
    for i in range(len(s) - 1):
        gap = s[i + 1] - s[i]
        if gap > best_gap:
            best_gap, best_i = gap, i
    if best_gap < 0.15 * period:
        return 0.0, period  # samples cover the whole period → closed in this direction
    if best_i == -1:
        return s[0], s[-1]
    return s[best_i + 1], s[best_i] + period


# Fidelity accounting for the param-extent repair paths. Consumed (return-and-reset)
# by the streaming conversion so its summary can quantify how much geometry was
# rebuilt/approximated/dropped — see consume_param_rebuild_stats().
PARAM_REBUILD_STATS: Counter = Counter()


def consume_param_rebuild_stats() -> dict[str, int]:
    """Return and reset the per-process rebuild counters (picked up after each solid
    by the streaming tessellation worker)."""
    out = dict(PARAM_REBUILD_STATS)
    PARAM_REBUILD_STATS.clear()
    return out


# Per-face build coverage: how many connected-face-set faces were attempted vs how
# many actually built into the OCC shell (the rest are holes — dropped faces). The
# mesh-stage coverage (built-but-unmeshed) is measured separately by
# ``ada.cadit.diagnostics.face_coverage``; this counter feeds the streaming summary
# cheaply without a second build. Keys: "total", "built", "dropped".
FACE_COVERAGE_STATS: Counter = Counter()


def consume_face_coverage_stats() -> dict[str, int]:
    """Return and reset the per-process face-build coverage counters."""
    out = dict(FACE_COVERAGE_STATS)
    FACE_COVERAGE_STATS.clear()
    return out


def _maybe_capture_dropped_face(cfs_face, ex) -> None:
    """When ``ADA_CAPTURE_DROPPED_FACES=<dir>`` is set, pickle a dropped face (the
    minimal failing ``ada.geom`` unit) so it can be replayed as a fast regression
    fixture without re-running a whole-file conversion. No-op by default; never raises
    (a capture failure must not change the build outcome). The captured objects are
    pure geometry — use them to author synthetic committed fixtures, not to commit
    source-derived data."""
    import os as _os_cap

    out_dir = _os_cap.environ.get("ADA_CAPTURE_DROPPED_FACES")
    if not out_dir:
        return
    try:
        import hashlib
        import pickle

        surf = type(getattr(cfs_face, "face_surface", None)).__name__
        reason = str(ex)
        # short reason slug for the filename so a specific failure mode can be isolated
        slug = "other"
        if "corrupt trim" in reason:
            slug = "runaway"
        elif "unbounded face after wire trim" in reason:
            slug = "overrun"
        elif "Failed to build wire" in reason:
            slug = "wirefail"
        elif "no face" in reason or "did not complete" in reason:
            slug = "noface"
        blob = pickle.dumps(cfs_face)
        tag = hashlib.sha1(blob, usedforsecurity=False).hexdigest()[:12]
        _os_cap.makedirs(out_dir, exist_ok=True)
        with open(_os_cap.path.join(out_dir, f"{surf}_{slug}_{tag}.pkl"), "wb") as fh:
            fh.write(blob)
        FACE_COVERAGE_STATS[f"captured_{surf}"] += 1
        logger.debug("captured dropped %s face (%s) -> %s", surf, reason, tag)
    except Exception as cap_ex:  # noqa: BLE001 - capture is best-effort diagnostics
        logger.debug("dropped-face capture failed: %s", cap_ex)


# A rebuilt face whose area exceeds this multiple of (boundary-sample bbox diagonal)^2
# is over-covering its own boundary evidence and gets dropped instead. Legitimate
# closed revolution faces stay far below: a full cylinder's worst area/diag^2 ratio is
# ~1.11 (at h = 2*sqrt(2)*r), a torus tube ~1.23 — 4.0 leaves >3x margin, while the
# failure mode (full-period band rebuilt from a small wedge's evidence) overshoots by
# ~period/arc_span.
_REBUILD_AREA_GATE = 4.0


def _is_closure_bound(fb, face_surface) -> bool:
    """True when every edge of the bound is a full circle concentric with the
    revolution surface's axis — the bound that *defines* a closed face's extent
    (e.g. a full cylinder's top/bottom rims, which often arrive as two separate
    bounds). Such a bound is no hole and must never be re-added as an inner wire."""
    pos = getattr(face_surface, "Position", None)
    if pos is None:
        return False
    ax = pos().Axis()
    a_loc, a_dir = ax.Location(), ax.Direction()
    edges = getattr(getattr(fb, "bound", None), "edge_list", None) or []
    if not edges:
        return False
    for oe in edges:
        ec = getattr(oe, "edge_element", oe)
        g = getattr(ec, "edge_geometry", None)
        if not isinstance(g, geo_cu.Circle) or not _points_close(oe.start, oe.end):
            return False
        c = [float(x) for x in g.position.location]
        z = [float(x) for x in g.position.axis]
        r = float(g.radius)
        # circle axis parallel to the surface axis
        dot = abs(z[0] * a_dir.X() + z[1] * a_dir.Y() + z[2] * a_dir.Z())
        zlen = math.sqrt(z[0] ** 2 + z[1] ** 2 + z[2] ** 2) or 1.0
        if dot / zlen < 1.0 - 1e-6:
            return False
        # circle centre on the surface axis (within tol*r)
        dx = c[0] - a_loc.X()
        dy = c[1] - a_loc.Y()
        dz = c[2] - a_loc.Z()
        along = dx * a_dir.X() + dy * a_dir.Y() + dz * a_dir.Z()
        off2 = dx * dx + dy * dy + dz * dz - along * along
        if off2 > (1e-4 * max(r, 1.0)) ** 2:
            return False
    return True


def _is_full_sphere_seam(advanced_face: geo_su.AdvancedFace, face_surface) -> bool:
    """True when a spherical face's boundary is only the closure seam of a *complete*
    sphere — i.e. every boundary edge is a great circle (radius == the sphere radius,
    centred on the sphere centre). Such a face covers the whole sphere; its wire is
    degenerate and won't mesh, so it must be built from natural bounds. A genuine
    spherical *patch* has a smaller trimming circle (radius < sphere radius) and fails
    this test, so it keeps the normal wire path."""
    try:
        sph = face_surface.Sphere()
        c = sph.Location()
        r = sph.Radius()
    except Exception:  # noqa: BLE001
        return False
    cx, cy, cz = c.X(), c.Y(), c.Z()
    n_circ = 0
    for fb in advanced_face.bounds:
        for oe in getattr(getattr(fb, "bound", None), "edge_list", None) or []:
            ec = getattr(oe, "edge_element", oe)
            g = getattr(ec, "edge_geometry", None)
            if not isinstance(g, geo_cu.Circle):
                return False  # any non-circular boundary edge => a real trim, not a seam
            ctr = [float(x) for x in g.position.location]
            if abs(float(g.radius) - r) > 1e-4 * max(r, 1.0):
                return False  # not a great circle => a trimming circle (a cap)
            if (ctr[0] - cx) ** 2 + (ctr[1] - cy) ** 2 + (ctr[2] - cz) ** 2 > (1e-4 * max(r, 1.0)) ** 2:
                return False  # not centred on the sphere => not a seam
            n_circ += 1
    return n_circ > 0


def _make_face_from_param_extent(advanced_face: geo_su.AdvancedFace, face_surface):
    """Build a face directly from the projected parameter extent of its boundary
    samples — for faces whose boundary wire cannot trim the surface (closed
    revolution faces, seam-crossing arc wires). Hole bounds are re-added when their
    wires build; a rebuild whose area overruns its own boundary evidence is rejected
    (None) — a dropped face beats a spurious full cone. Returns a face or None."""
    # Recover (u, v) parameter ranges by projecting the boundary samples onto the
    # surface; a closed direction snaps to the full period via _param_extent.
    us: list[float] = []
    vs: list[float] = []
    sample_pts: list[tuple] = []
    for fb in advanced_face.bounds:
        for oe in getattr(getattr(fb, "bound", None), "edge_list", []):
            for p in _sample_edge_points(oe):
                proj = GeomAPI_ProjectPointOnSurf(gp_Pnt(*p), face_surface)
                if proj.NbPoints() > 0:
                    u, v = proj.LowerDistanceParameters()
                    us.append(u)
                    vs.append(v)
                    sample_pts.append(p)
    if len(us) < 3:
        PARAM_REBUILD_STATS["rebuild_none_fewpts"] += 1
        return None

    two_pi = 2.0 * math.pi
    umin, umax = _param_extent(us, bool(face_surface.IsUPeriodic()), two_pi)
    vmin, vmax = _param_extent(vs, bool(face_surface.IsVPeriodic()), two_pi)
    if (umax - umin) < 1e-9 or (vmax - vmin) < 1e-9:
        PARAM_REBUILD_STATS["rebuild_none_degenerate"] += 1
        return None

    mk = BRepBuilderAPI_MakeFace(face_surface, umin, umax, vmin, vmax, 1e-6)
    if not mk.IsDone():
        PARAM_REBUILD_STATS["rebuild_none_makeface"] += 1
        return None
    face = mk.Face()

    # Area sanity gate: the boundary samples are world points ON the face's rim, so
    # the face cannot legitimately dwarf their bounding box. Catching it here (rather
    # than emitting) is what turns "spurious giant cone obfuscating the model" into a
    # small hole.
    lo = [min(p[i] for p in sample_pts) for i in range(3)]
    hi = [max(p[i] for p in sample_pts) for i in range(3)]
    diag2 = (hi[0] - lo[0]) ** 2 + (hi[1] - lo[1]) ** 2 + (hi[2] - lo[2]) ** 2
    area = _face_area(face)
    if area > _REBUILD_AREA_GATE * max(diag2, 1e-12):
        PARAM_REBUILD_STATS["area_gate_dropped"] += 1
        logger.debug(
            "param-extent rebuild over-covers boundary evidence (area %.3g > %.0fx diag^2 %.3g); dropping face",
            area,
            _REBUILD_AREA_GATE,
            diag2,
        )
        return None

    # Re-add hole bounds. ``bounds[0]`` is the outer boundary (the same assumption
    # the normal wire path makes) and is already represented by the parameter
    # extent — punching it as a hole would consume the face. Of the rest, a closure
    # bound (full concentric circles — e.g. a closed cylinder's second rim) defines
    # the extent and is NOT a hole; anything else is a cutout the plain param-range
    # face would otherwise fill. Each hole must shrink the area — a wire that
    # doesn't (wrong orientation / off-surface) is skipped rather than risked.
    holes = [fb for fb in advanced_face.bounds[1:] if not _is_closure_bound(fb, face_surface)]
    for fb in holes:
        try:
            wire = make_wire_from_face_bound(fb)
        except Exception as ex:  # noqa: BLE001 - holes are best-effort fidelity
            logger.debug("param-extent rebuild: inner bound wire failed (%s)", ex)
            PARAM_REBUILD_STATS["inner_bound_dropped"] += 1
            continue
        # A hole wire must wind opposite to the outer boundary; source files (and
        # make_wire_from_face_bound) don't guarantee which sense arrives, so try
        # both and keep whichever SHRINKS the area without zeroing it. The added
        # wire has no pcurves on this parametric face, so ShapeFix_Face computes
        # them (safe here: the face is BOUNDED — the known ShapeFix segfaults are
        # on faces still carrying infinite natural bounds).
        added = False
        for candidate in (wire, wire.Reversed()):
            try:
                mk2 = BRepBuilderAPI_MakeFace(face)
                mk2.Add(candidate)
                if not mk2.IsDone():
                    continue
                fixer = ShapeFix_Face(mk2.Face())
                fixer.Perform()
                fixed = fixer.Face()
                if 1e-12 < _face_area(fixed) < area:
                    face = fixed
                    area = _face_area(face)
                    PARAM_REBUILD_STATS["inner_bound_readded"] += 1
                    added = True
                    break
            except Exception as ex:  # noqa: BLE001
                logger.debug("param-extent rebuild: inner bound add failed (%s)", ex)
        if not added:
            PARAM_REBUILD_STATS["inner_bound_dropped"] += 1

    return face


def _try_make_closed_revolution_face(advanced_face: geo_su.AdvancedFace, face_surface):
    """Build a face that is *closed* in a parametric direction (full cylinder / cone /
    torus tube — signalled by a full-circle boundary edge) directly from the surface's
    parametric bounds, so OCC generates the seam itself. ``make_wire_from_face_bound``
    can't build a wire out of full-circle edges plus a doubled seam, which is why these
    faces (~5% of real-CAD curved faces — pipe walls, elbows) otherwise drop. Returns a
    face or None."""
    if not isinstance(face_surface, (Geom_CylindricalSurface, Geom_ConicalSurface, Geom_ToroidalSurface)):
        return None
    if not _has_full_circle_edge(advanced_face):
        return None
    face = _make_face_from_param_extent(advanced_face, face_surface)
    if face is not None:
        PARAM_REBUILD_STATS["closed_revolution_rebuilt"] += 1
    return face


_UV_FINITE_LIM = 1.0e50  # OCC marks an untrimmed natural bound as ±Precision::Infinite (~1e100)


def _face_uv_unbounded(face) -> bool:
    """True when the face still carries the surface's natural (infinite) parameter
    bounds — i.e. its boundary wire failed to trim the surface."""
    try:
        umin, umax, vmin, vmax = breptools.UVBounds(face)
    except Exception:  # noqa: BLE001 - treat an unqueryable face as unbounded
        return True
    return any((not math.isfinite(x)) or abs(x) > _UV_FINITE_LIM for x in (umin, umax, vmin, vmax))


def _shape_diag(shape) -> float:
    """Geometric bounding-box diagonal of any shape (no triangulation required)."""
    box = Bnd_Box()
    try:
        brepbndlib.Add(shape, box, False)
    except Exception:  # noqa: BLE001
        return math.inf
    if box.IsVoid():
        return 0.0
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    return math.dist((xmin, ymin, zmin), (xmax, ymax, zmax))


# A trimmed face cannot legitimately extend far beyond its own outer boundary wire.
# 10x leaves generous slack for curvature bulge (a half-cylinder face's bbox is at
# most ~2x its wire's) while catching runaway trims that are orders of magnitude off.
_FACE_OVERRUN_FACTOR = 10.0


def _face_overruns_wire(face, wire_diag: float) -> bool:
    fd = _shape_diag(face)
    if not math.isfinite(fd):
        return True
    return fd > _FACE_OVERRUN_FACTOR * max(wire_diag, 1e-6)


def _reliable_face_diag(face) -> float:
    """Mesh-based bounding-box diagonal — reliable where ``_shape_diag`` (brepbndlib on the
    geometry) over-estimates: a trimmed B-spline / seam-crossing arc face's control-polygon
    bound can span far beyond the actual trimmed patch (e.g. a thin arc on a large cylinder
    that straddles the u=0 seam reads as the whole ring). Coarse-mesh the face and take its
    node bbox. Returns ``inf`` if it can't mesh. Meshes, so use only on the rare recovery
    path (to confirm a brepbndlib-flagged overrun before discarding a good face)."""
    try:
        from OCC.Core.BRep import BRep_Tool
        from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
        from OCC.Core.TopLoc import TopLoc_Location

        BRepMesh_IncrementalMesh(face, 0.5, True, 0.5, False)
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation(face, loc)
        if tri is None or tri.NbNodes() == 0:
            return math.inf
        trsf = loc.Transformation()
        pts = [tri.Node(i).Transformed(trsf) for i in range(1, tri.NbNodes() + 1)]
        xs = [p.X() for p in pts]
        ys = [p.Y() for p in pts]
        zs = [p.Z() for p in pts]
        return math.sqrt((max(xs) - min(xs)) ** 2 + (max(ys) - min(ys)) ** 2 + (max(zs) - min(zs)) ** 2)
    except Exception:  # noqa: BLE001
        return math.inf


# A built face whose extent dwarfs the WHOLE SOLID's topological vertices means a
# bad edge/pcurve evaluated the surface far from those vertices — a corrupt trim
# that BRepMesh then meshes into a runaway face (observed: a 15 cm solid whose face
# built out to 18 m, ratio ~126x; it renders as a giant flat "disk"). No single
# face can legitimately exceed its solid's overall vertex extent by much — even a
# closed cylinder/cone/torus face is bounded by the solid's radius — so this factor
# catches gross corruption with wide margin while leaving legit geometry untouched.
# Compared to the SOLID's vertices (not a single face's wire/bound, which a runaway
# edge inflates too, and which is degenerate for closed-revolution seam faces).
_FACE_VS_VERTEX_FACTOR = 8.0


def _cfs_vertex_diag(cfs_faces) -> float:
    """Bounding-box diagonal of the topological edge endpoints across a whole set of
    connected faces (i.e. the solid's vertex extent). 0.0 when no usable points."""
    pts: list = []
    for cf in cfs_faces or []:
        for fb in getattr(cf, "bounds", None) or []:
            el = getattr(getattr(fb, "bound", None), "edge_list", None) or []
            for oe in el:
                for p in (getattr(oe, "start", None), getattr(oe, "end", None)):
                    if p is None:
                        continue
                    try:
                        pts.append([float(z) for z in list(p)[:3]])
                    except Exception:  # noqa: BLE001 - non-point edge endpoint, ignore
                        pass
    if len(pts) < 2:
        return 0.0
    import numpy as _np

    a = _np.asarray(pts)
    return float(_np.linalg.norm(a.max(axis=0) - a.min(axis=0)))


def _planar_boundary_polygon(advanced_face: geo_su.AdvancedFace, pln: "gp_Pln"):
    """Sample the face's boundary loops and project them onto the plane (cheap — no OCC
    face build). Returns ``(pln, loops, outer_idx, true_area)`` where ``loops`` is a list
    of ``(points_3d, signed_2d_area)`` and ``true_area`` is the polygon's net area
    (outer minus holes) — the plane's exact area. Returns ``None`` if no usable loop."""
    import numpy as np

    ax = pln.Position()
    origin = np.array([ax.Location().X(), ax.Location().Y(), ax.Location().Z()])
    xdir = np.array([ax.XDirection().X(), ax.XDirection().Y(), ax.XDirection().Z()])
    ydir = np.array([ax.YDirection().X(), ax.YDirection().Y(), ax.YDirection().Z()])

    loops: list = []  # (points_3d, signed_2d_area)
    for fb in advanced_face.bounds:
        edge_list = getattr(fb.bound, "edge_list", None) or []
        pts: list = []
        for oe in edge_list:
            try:
                for p in _sample_edge_points(oe):
                    p = (float(p[0]), float(p[1]), float(p[2]))
                    if not pts or abs(p[0] - pts[-1][0]) + abs(p[1] - pts[-1][1]) + abs(p[2] - pts[-1][2]) > 1e-9:
                        pts.append(p)
            except Exception:  # noqa: BLE001 - a single bad edge must not void the loop
                continue
        if len(pts) >= 3:
            arr = np.array(pts)
            uv = np.c_[(arr - origin) @ xdir, (arr - origin) @ ydir]
            area2d = 0.5 * float(np.sum(uv[:, 0] * np.roll(uv[:, 1], -1) - np.roll(uv[:, 0], -1) * uv[:, 1]))
            loops.append((arr, area2d))
    if not loops:
        return None

    outer = max(range(len(loops)), key=lambda i: abs(loops[i][1]))
    true_area = abs(loops[outer][1]) - sum(abs(a) for i, (_, a) in enumerate(loops) if i != outer)
    return pln, loops, outer, true_area


def _planar_face_from_polygon(pln, loops, outer):
    """Build a planar ``TopoDS_Face`` from sampled boundary loops (the Tier-2 wire
    recovery for planes). A planar face overruns when the boundary winding is reversed —
    ``MakeFace`` then bounds the huge complementary region. Sidestep the trim: build
    polygon wires with winding fixed by 2-D signed area (outer CCW, holes CW) and
    ``MakeFace`` from them. Returns a face or ``None``."""

    def _wire(points_3d, area2d, want_ccw: bool):
        seq = points_3d if (area2d > 0) == want_ccw else points_3d[::-1]
        poly = BRepBuilderAPI_MakePolygon()
        for p in seq:
            poly.Add(gp_Pnt(float(p[0]), float(p[1]), float(p[2])))
        poly.Close()
        return poly.Wire() if poly.IsDone() else None

    outer_wire = _wire(loops[outer][0], loops[outer][1], True)
    if outer_wire is None:
        return None
    face_maker = BRepBuilderAPI_MakeFace(pln, outer_wire, True)
    for i, (pts3d, area2d) in enumerate(loops):
        if i == outer:
            continue
        inner = _wire(pts3d, area2d, False)
        if inner is not None:
            face_maker.Add(inner)
    return face_maker.Face() if face_maker.IsDone() else None


def make_face_from_geom(advanced_face: geo_su.AdvancedFace) -> TopoDS_Face:
    """Create an OCC face from an AdvancedFace with arbitrary supported surface types and bounds.

    Supports Plane, CylindricalSurface, ConicalSurface, SphericalSurface, ToroidalSurface,
    BSplineSurfaceWithKnots and RationalBSplineSurfaceWithKnots.
    """
    # Build the OCC surface from the adapy face surface
    face_surface = make_surface_from_geom(advanced_face.face_surface)

    # A fully-closed periodic face (a complete sphere — closed in u AND v) is bound
    # only by a degenerate VERTEX_LOOP, which the reader filters out, leaving no edge
    # bounds. Build the natural full face straight from the surface; OCC generates the
    # seam(s) and poles itself (the only robust way — there is no wire to reconstruct).
    if not advanced_face.bounds:
        mk = BRepBuilderAPI_MakeFace(face_surface, 1e-6)
        if mk.IsDone():
            return mk.Face()
        raise ValueError("AdvancedFace has no bounds and the surface has no natural face")

    is_bspline_surface = isinstance(face_surface, Geom_BSplineSurface)

    def _build_bspline_wire(face_bound, builder) -> tuple:
        """Build an OCC wire for a BSpline-surface face by walking
        ``face_bound.bound.edge_list`` directly (rather than via
        ``make_wire_from_face_bound`` + post-hoc TopExp_Explorer match).

        Constructing the OCC edges in the same order as the source
        ``OrientedEdge`` list lets us pass ``supplied_pcurves`` 1:1 to
        ``update_edges_uv_gen`` without endpoint-matching guesswork.
        Pcurves are attached BEFORE adding the edge to the wire builder,
        so any reordering ``BRepBuilderAPI_MakeWire`` does internally
        cannot decouple them — pcurves travel with the OCC edge handle.

        Returns (wire, n_updated, n_total).
        """
        # SAT-supplied UV pcurves are now consumed by default. The fix
        # that made this work: when a coedge has a pcurve, build the
        # OCC edge via ``BRepBuilderAPI_MakeEdge(c2d, surface, t1, t2)``
        # so OCCT derives the 3D parametrization from
        # ``surface(pcurve(t))`` — guaranteed-consistent with the 2D
        # curve. SAT also stores a separate 3D BSpline curve per edge,
        # but its parameterization is independent of the pcurve's, and
        # for many OP1 faces the two take different *paths* between the
        # same endpoints. Using both together produced visually-stretched
        # faces; using only the pcurve+surface (the path STEP imports
        # take naturally) produces ~96% byte-for-byte agreement with the
        # regen baseline at ~5x the speed.
        #
        # Override knob:
        #   ADA_USE_SAT_PCURVES=false    skip SAT pcurves entirely → regen
        # (The older "attach pcurve via UpdateEdge with an affine knot remap"
        # path and its ADA_PCURVE_DRIVE_EDGE toggle were removed — the remap
        # mis-stretched shared pcurves into zero-area faces; the edge is now
        # always built directly from the pcurve, with shared pcurves trimmed.)
        import os as _os

        def _env_truthy(name: str, default: bool) -> bool:
            v = (_os.environ.get(name) or "").strip().lower()
            if v in {"1", "true", "yes", "on"}:
                return True
            if v in {"0", "false", "no", "off"}:
                return False
            return default

        use_pcurves = _env_truthy("ADA_USE_SAT_PCURVES", True)
        edge_list = getattr(face_bound.bound, "edge_list", None) or []
        occ_edges: list = []
        pcurves: list = []
        for oe in edge_list:
            supplied_pc = getattr(oe, "pcurve", None) if use_pcurves else None
            occ_edge = None
            # Build the edge directly from the SAT pcurve (3D derived as
            # surface(pcurve(t)) => 2D/3D consistent, shared pcurves trimmed to
            # the coedge). Edges this can't build fall to make_edge_from_edge +
            # the reproject path in update_edges_uv_gen.
            if supplied_pc is not None:
                occ_edge = _make_edge_from_pcurve(
                    supplied_pc,
                    face_surface,
                    edge_start=getattr(oe, "start", None),
                    edge_end=getattr(oe, "end", None),
                )
                if occ_edge is not None:
                    # Edge already carries a consistent 2D pcurve from
                    # the constructor; no UpdateEdge needed.
                    occ_edges.append(occ_edge)
                    pcurves.append(None)
                    continue
            try:
                occ_edge = make_edge_from_edge(oe)
            except (RuntimeError, UnableToCreateCurveOCCGeom) as ex:
                logger.debug("dropped degenerate edge in BSpline-surface bound: %s", ex)
                continue
            occ_edges.append(occ_edge)
            pcurves.append(supplied_pc)
        if not occ_edges:
            raise UnableToCreateTesselationFromSolidOCCGeom("BSpline-surface bound produced no usable edges")
        n_updated, n_total = update_edges_uv_gen(
            occ_edges,
            builder,
            face_surface,
            supplied_pcurves=pcurves,
        )
        # First attempt: default OCC vertex-snap tolerance.
        wire_maker = BRepBuilderAPI_MakeWire()
        for e in occ_edges:
            wire_maker.Add(e)
        wire_maker.Build()
        if not wire_maker.IsDone():
            # Relaxed pass. The default tolerance is a few microns,
            # which fails when SAT-derived edge endpoints land on
            # subtly-different vertex hash bins (drive_edge picks
            # endpoints from the surface's pcurve evaluation;
            # make_edge_from_edge picks them from the 3D-curve
            # endpoint snap — the two can differ by 0.1-1 mm). 1 mm
            # is well below structural feature size on the SAT plate
            # geometries we see and matches OCC's own tolerance bumps in
            # ShapeFix_Wire when it sees gaps below that.
            from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeWire as _MW

            wire_maker = _MW()
            try:
                wire_maker.SetTolerance(1.0e-3)
            except Exception:
                pass
            for e in occ_edges:
                wire_maker.Add(e)
            wire_maker.Build()
        if not wire_maker.IsDone():
            raise UnableToCreateTesselationFromSolidOCCGeom("BRepBuilderAPI_MakeWire failed for BSpline-surface bound")
        return wire_maker.Wire(), n_updated, n_total

    if is_bspline_surface:
        builder = BRep_Builder()
        try:
            outer_wire, n_updated, n_total = _build_bspline_wire(advanced_face.bounds[0], builder)
            if n_updated < n_total:
                # Any failed p-curve update on a BSpline-surface wire is a
                # crash trigger downstream — bail rather than feed the
                # half-attached wire into MakeFace/ShapeFix.
                raise UnableToCreateTesselationFromSolidOCCGeom(
                    f"p-curve update incomplete ({n_updated}/{n_total}); skipping degenerate BSpline face."
                )
        except UnableToCreateTesselationFromSolidOCCGeom as ex:
            # The trim wire couldn't be built from the bound edges (disconnected
            # or un-closeable even at relaxed tolerance — a frequent failure on
            # imported curved plates). Rather than drop the whole curved face and
            # lose most of the part's surface, build it from the surface's NATURAL
            # UV bounds. A B-spline is inherently bounded by its knot range, and a
            # plate's top/bottom B-spline spans the plate, so the untrimmed patch
            # recovers essentially the same surface (a genuinely-trimmed face
            # over-covers slightly — still far better than a missing face, which
            # is what dropped ~99% of some plates' area vs an external mesher).
            nat = BRepBuilderAPI_MakeFace(face_surface, 1e-6)
            if not nat.IsDone():
                raise
            PARAM_REBUILD_STATS["bspline_natural_bound"] += 1
            logger.debug("BSpline face wire build failed (%s); used natural surface bounds", ex)
            face = nat.Face()
            builder.UpdateFace(face, 1e-3)
            return face

        if is_wire_cw(outer_wire, face_surface):
            logger.info("Reversing CW wire to CCW for B-Spline surface")
            outer_wire = outer_wire.Reversed()
    elif isinstance(face_surface, Geom_SphericalSurface) and _is_full_sphere_seam(advanced_face, face_surface):
        # A complete sphere is bounded only by a seam (great-circle arcs through the two
        # poles). Building a face from that degenerate wire yields a face BRepMesh can't
        # mesh (0 triangles — the whole ball renders blank). Build from the surface's
        # natural bounds instead; OCC generates the seam + poles and meshes it cleanly.
        nat = BRepBuilderAPI_MakeFace(face_surface, 1e-6)
        if nat.IsDone():
            PARAM_REBUILD_STATS["full_sphere_natural_bound"] += 1
            return nat.Face()
        outer_wire = make_wire_from_face_bound(advanced_face.bounds[0])
    else:
        # A closed cylinder/cone face (full circle in u) can't be built from a wire
        # of full-circle edges + a doubled seam — build it from the surface's
        # parametric bounds instead, letting OCC generate the seam.
        closed_face = _try_make_closed_revolution_face(advanced_face, face_surface)
        if closed_face is not None:
            return closed_face
        outer_wire = make_wire_from_face_bound(advanced_face.bounds[0])

    face_maker = BRepBuilderAPI_MakeFace(face_surface, outer_wire)

    # Add inner wires (holes) if present
    if len(advanced_face.bounds) > 1:
        for inner_fb in advanced_face.bounds[1:]:
            try:
                if is_bspline_surface:
                    inner_wire, n_updated, n_total = _build_bspline_wire(inner_fb, builder)
                    if n_updated < n_total:
                        raise UnableToCreateTesselationFromSolidOCCGeom(
                            f"inner bound p-curve update incomplete ({n_updated}/{n_total})"
                        )
                else:
                    inner_wire = make_wire_from_face_bound(inner_fb)
                face_maker.Add(inner_wire)
            except UnableToCreateTesselationFromSolidOCCGeom:
                # Bubble the skip up — partial inner bounds on a degenerate
                # BSpline face would crash the same as the outer case.
                raise
            except Exception as ex:
                logger.warning(f"Skipping inner bound due to error creating wire: {ex}")

    if not face_maker.IsDone():
        raise Exception(f"Failed to create face from surface type {type(advanced_face.face_surface)}")

    face = face_maker.Face()

    # A wire that fails to close in UV on an infinite revolution surface — e.g. a
    # cylinder/cone face whose boundary circles are split into arcs and the wire
    # crosses the parametric seam — leaves the face with the surface's NATURAL bounds:
    # infinite (or absurdly large) along the axis. BRepMesh then emits vertices
    # millions of units out, so a single such face explodes the whole model's bounding
    # box in the viewer. Detect it by comparing the face's geometric extent against
    # its own boundary wire (a trimmed face cannot legitimately overrun its boundary
    # by 10x) and rebuild from the boundary's projected parameter extent; if that
    # fails too, drop the face — a hole beats a kilometres-long sliver. The check is
    # gated to cylinder/cone: those are the only surfaces here with an infinite
    # direction (gp_Pln UV-projects exactly; sphere/torus/B-spline are bounded), and
    # the gate keeps the cost off the hot path. NOTE: ShapeFix_Face must NOT be used
    # to repair these — it segfaults on many real-world unbounded cone faces.
    if isinstance(face_surface, (Geom_CylindricalSurface, Geom_ConicalSurface)):
        wire_diag = _shape_diag(outer_wire)
        if _face_overruns_wire(face, wire_diag):
            rebuilt = _make_face_from_param_extent(advanced_face, face_surface)
            if rebuilt is None:
                PARAM_REBUILD_STATS["rebuild_failed_none"] += 1
                raise UnableToCreateTesselationFromSolidOCCGeom(
                    f"unbounded face after wire trim on {type(advanced_face.face_surface).__name__}; skipping"
                )
            if _face_overruns_wire(rebuilt, wire_diag) and _reliable_face_diag(rebuilt) > _FACE_OVERRUN_FACTOR * max(
                wire_diag, 1e-6
            ):
                # brepbndlib over-estimates seam-crossing arc faces; only give up when a
                # reliable mesh extent confirms the rebuild really does overrun.
                PARAM_REBUILD_STATS["rebuild_still_overruns"] += 1
                raise UnableToCreateTesselationFromSolidOCCGeom(
                    f"unbounded face after wire trim on {type(advanced_face.face_surface).__name__}; skipping"
                )
            PARAM_REBUILD_STATS["unbounded_rebuilt"] += 1
            face = rebuilt

    # A PLANAR face can also overrun its wire — not because the plane is infinite after
    # trim (it UV-projects exactly) but because the boundary's winding is reversed, so
    # MakeFace bounded the huge complementary region. The plane's true area is exactly its
    # boundary polygon, so compare the built area against it (cheap — sampling only) and,
    # when the build ran away, rebuild from the polygon (winding fixed by signed area).
    # This is the dominant runaway-drop bucket on real models and the recovery is exact.
    if isinstance(face_surface, gp_Pln):
        poly = _planar_boundary_polygon(advanced_face, face_surface)
        if poly is not None and poly[3] > 1e-9 and _face_area(face) > 1.5 * poly[3]:
            rebuilt = _planar_face_from_polygon(poly[0], poly[1], poly[2])
            if rebuilt is not None and not rebuilt.IsNull() and _face_area(rebuilt) > 1e-9:
                # _planar_face_from_polygon builds the outer loop CCW → face normal = +plane
                # normal. Honour the source same_sense so the recovered normal matches the
                # face's intended side (the runaway face's own orientation is unreliable).
                if not advanced_face.same_sense:
                    from OCC.Core.TopoDS import topods

                    rebuilt = topods.Face(rebuilt.Reversed())
                PARAM_REBUILD_STATS["planar_runaway_recovered"] += 1
                face = rebuilt

    # A toroidal / cylindrical / conical face whose boundary wire fails to trim the
    # surface can collapse to ~zero area (instead of overrunning) — it then meshes to
    # nothing AND triggers the expensive MakeFilling wire-fill fallback downstream
    # (~seconds per face, blowing the per-solid timeout on pipe/elbow-heavy solids).
    # Recover it from the boundary's projected parameter extent: fast (ms) and correct
    # (the real patch), unlike the flat MakeFilling. Torus is bounded so it never hits
    # the overrun branch above; this 0-area branch is its recovery path.
    # NON-rational B-spline 0-area faces recover well + cheaply via param-extent;
    # *rational* B-spline faces are left to the ShapeFix p-curve heal below (param-extent
    # on a rational face with a complex boundary is much slower — it blew the per-solid
    # timeout on 10k-face rational solids).
    _is_nonrational_bspline = isinstance(face_surface, Geom_BSplineSurface) and not (
        face_surface.IsURational() or face_surface.IsVRational()
    )
    recovered_via_param_extent = False
    if _face_area(face) <= 1e-9 and (
        isinstance(face_surface, (Geom_ToroidalSurface, Geom_CylindricalSurface, Geom_ConicalSurface))
        or _is_nonrational_bspline
    ):
        rebuilt = _make_face_from_param_extent(advanced_face, face_surface)
        if rebuilt is not None and _face_area(rebuilt) > 1e-9:
            PARAM_REBUILD_STATS["zero_area_rebuilt"] += 1
            face = rebuilt
            recovered_via_param_extent = True

    # ShapeFix runs only on the regenerative-pcurve path — the
    # SAT-pcurve path produces clean topology and ShapeFix would
    # otherwise rebuild our authored p-curves to match its own
    # conventions, undoing the consistency we just established.
    # ADA_SKIP_SHAPEFIX=true forces a skip even on the regen path.
    import os as _os_sf

    skip_shapefix = (_os_sf.environ.get("ADA_SKIP_SHAPEFIX") or "").strip().lower() in {"1", "true", "yes", "on"}
    use_pcurves_env_sf = (_os_sf.environ.get("ADA_USE_SAT_PCURVES") or "").strip().lower()
    # Default: use_pcurves is ON. ShapeFix should fire only when
    # pcurves are explicitly OFF (regen path) AND the user hasn't set
    # ADA_SKIP_SHAPEFIX.
    use_pcurves_sf = use_pcurves_env_sf not in {"0", "false", "no", "off"}
    if isinstance(face_surface, Geom_BSplineSurface) and not (skip_shapefix or use_pcurves_sf):
        fixer = ShapeFix_Face(face)
        fixer.Perform()
        # Explicitly run wire fixes
        wire_fixer = fixer.FixWireTool()
        wire_fixer.FixConnected()
        wire_fixer.FixClosed()

        face = fixer.Face()

    # A rational B-spline face built from a 3D boundary wire (no authored 2D p-curves —
    # the common STEP/SAT case) frequently carries no p-curves on its surface, so
    # BRepMesh produces ZERO triangles ("built but unmeshed") — the face is valid but
    # renders blank. ShapeFix_Shape's cascade computes the missing p-curves
    # (BuildCurves3d + SameParameter + FixAddPCurve), making the face meshable. Gated to
    # *rational* B-spline faces to keep the cost off the common path (analytic and
    # non-rational B-spline faces mesh as-is); the face is bounded by its knot range, so
    # this avoids the unbounded-surface ShapeFix segfault. Verified: recovers curved
    # plates that otherwise tessellate to nothing.
    if (
        isinstance(face_surface, Geom_BSplineSurface)
        and (face_surface.IsURational() or face_surface.IsVRational())
        and not recovered_via_param_extent  # param-extent already produced a meshable face
        and not _face_meshes_ok(face)  # only heal faces that would otherwise render blank
    ):
        try:
            from OCC.Core.ShapeFix import ShapeFix_Shape
            from OCC.Core.TopoDS import topods

            sfs = ShapeFix_Shape(face)
            sfs.Perform()
            he = TopExp_Explorer(sfs.Shape(), TopAbs_FACE)
            if he.More():
                face = topods.Face(he.Current())
                PARAM_REBUILD_STATS["rational_bspline_healed"] += 1
        except Exception as ex:  # noqa: BLE001 - healing is best-effort
            logger.debug("rational B-spline p-curve heal failed: %s", ex)

    # Final validity guarantee: our wire builder can leave arc edges on a plane,
    # or SAT-pcurve edges on a B-spline, without a usable 2D curve-on-surface —
    # BRepCheck-invalid. Such a face renders as-is but hard-crashes any boolean
    # (the beam-imprint General Fuse segfaults on it). ShapeFix rebuilds the
    # missing p-curves and recovers ~100% of them. Gated to already-invalid faces
    # (valid faces are untouched, so authored p-curves are preserved) and away
    # from unbounded cone/cylinder/torus surfaces, where ShapeFix_Face segfaults.
    if not isinstance(face_surface, (Geom_CylindricalSurface, Geom_ConicalSurface, Geom_ToroidalSurface)):
        try:
            if not BRepCheck_Analyzer(face).IsValid():
                fixer = ShapeFix_Face(face)
                fixer.Perform()
                fixed = fixer.Face()
                if not fixed.IsNull() and BRepCheck_Analyzer(fixed).IsValid():
                    face = fixed
        except Exception as ex:  # noqa: BLE001 - healing is best-effort
            logger.debug("face validity heal failed: %s", ex)

    # Update the face tolerance
    builder = BRep_Builder()
    builder.UpdateFace(face, 1e-3)

    return face


def _face_meshes_ok(face) -> bool:
    """True when BRepMesh already produces triangles for ``face`` at a coarse deflection —
    i.e. it has valid p-curves and needs no healing. The rational B-spline ShapeFix heal
    re-derives p-curves (SameParameter / FixAddPCurve) and slightly perturbs a face that
    already meshes — which TWISTS SAT curved plates that carry authored p-curves so they
    no longer fit their neighbours. Gate the heal on this so it only runs on faces that
    would otherwise render blank (the STEP-stream rational case)."""
    try:
        from OCC.Core.BRep import BRep_Tool
        from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
        from OCC.Core.TopLoc import TopLoc_Location

        BRepMesh_IncrementalMesh(face, 0.1, True, 0.5, False)
        tri = BRep_Tool.Triangulation(face, TopLoc_Location())
        return tri is not None and tri.NbTriangles() > 0
    except Exception:  # noqa: BLE001 - an unmeshable face is treated as needing the heal
        return False


def make_plane_from_geom(plane: geo_su.Plane) -> gp_Pln:
    location = plane.position.location
    axis = plane.position.axis
    ref_direction = plane.position.ref_direction

    # Define the origin point of the plane
    origin = gp_Pnt(*location)

    # Define the normal to the plane
    normal = gp_Dir(*axis)

    # Define the reference direction to orient the plane
    ref_dir = gp_Dir(*ref_direction)

    # Create an Ax3 object using the origin, normal, and reference direction
    # The gp_Ax3 constructor with an origin, normal direction, and X-direction
    ax3 = gp_Ax3(origin, normal, ref_dir)

    # Create the plane using gp_Pln from the Ax3 object
    return gp_Pln(ax3)


def make_cylindrical_surface_from_geom(cylinder: geo_su.CylindricalSurface) -> Geom_CylindricalSurface:
    location = cylinder.position.location
    axis = cylinder.position.axis
    ref_direction = cylinder.position.ref_direction

    # Define the origin point of the cylinder
    origin = gp_Pnt(*location)

    # Define the axis direction
    axis_dir = gp_Dir(*axis)

    # Define the reference direction
    ref_dir = gp_Dir(*ref_direction)

    # Create an Ax3 object
    ax3 = gp_Ax3(origin, axis_dir, ref_dir)

    # Create the cylindrical surface
    return Geom_CylindricalSurface(gp_Cylinder(ax3, cylinder.radius))


def make_conical_surface_from_geom(cone: geo_su.ConicalSurface) -> Geom_ConicalSurface:
    location = cone.position.location
    axis = cone.position.axis
    ref_direction = cone.position.ref_direction

    # Define the origin point of the cone
    origin = gp_Pnt(*location)

    # Define the axis direction
    axis_dir = gp_Dir(*axis)

    # Define the reference direction
    ref_dir = gp_Dir(*ref_direction)

    # Create an Ax3 object
    ax3 = gp_Ax3(origin, axis_dir, ref_dir)

    # Create the conical surface
    return Geom_ConicalSurface(gp_Cone(ax3, cone.semi_angle, cone.radius))


def make_surface_of_revolution_from_geom(sor: geo_su.SurfaceOfRevolution):
    """Build a Geom_SurfaceOfRevolution by revolving the generatrix curve about the axis.
    Currently supports a Line generatrix (the common cone/cylinder-from-revolution case)."""
    from OCC.Core.Geom import Geom_Line, Geom_SurfaceOfRevolution
    from OCC.Core.gp import gp_Ax1

    gen = sor.swept_curve
    if isinstance(gen, geo_cu.Line):
        generatrix = Geom_Line(gp_Pnt(*gen.pnt), gp_Dir(*gen.dir))
    else:
        raise NotImplementedError(f"SurfaceOfRevolution generatrix {type(gen)} not implemented")
    axis = gp_Ax1(gp_Pnt(*sor.axis_position.location), gp_Dir(*sor.axis_position.axis))
    return Geom_SurfaceOfRevolution(generatrix, axis)


def make_spherical_surface_from_geom(sphere: geo_su.SphericalSurface) -> Geom_SphericalSurface:
    location = sphere.position.location
    axis = sphere.position.axis
    ref_direction = sphere.position.ref_direction

    # Define the origin point of the sphere
    origin = gp_Pnt(*location)

    # Define the axis direction
    axis_dir = gp_Dir(*axis)

    # Define the reference direction
    ref_dir = gp_Dir(*ref_direction)

    # Create an Ax3 object
    ax3 = gp_Ax3(origin, axis_dir, ref_dir)

    # Create the spherical surface
    return Geom_SphericalSurface(gp_Sphere(ax3, sphere.radius))


def make_toroidal_surface_from_geom(torus: geo_su.ToroidalSurface) -> Geom_ToroidalSurface:
    location = torus.position.location
    axis = torus.position.axis
    ref_direction = torus.position.ref_direction

    # Define the origin point of the torus
    origin = gp_Pnt(*location)

    # Define the axis direction
    axis_dir = gp_Dir(*axis)

    # Define the reference direction
    ref_dir = gp_Dir(*ref_direction)

    # Create an Ax3 object
    ax3 = gp_Ax3(origin, axis_dir, ref_dir)

    # Create the toroidal surface
    return Geom_ToroidalSurface(gp_Torus(ax3, torus.major_radius, torus.minor_radius))


def make_surface_of_linear_extrusion_from_geom(sle: geo_su.SurfaceOfLinearExtrusion):
    """Build a ``Geom_SurfaceOfLinearExtrusion`` from the swept curve + extrusion
    direction (the thickened curved-shell side faces from
    :func:`ada.geom.primitive_brep.face_to_thick_shell`). Supports Line / Circle /
    Ellipse / (Rational)BSplineCurveWithKnots basis curves."""
    from OCC.Core.Geom import (
        Geom_Circle,
        Geom_Ellipse,
        Geom_Line,
        Geom_SurfaceOfLinearExtrusion,
    )
    from OCC.Core.gp import gp_Ax2, gp_Circ, gp_Elips

    from ada.occ.geom.curves import _occ_bspline_curve_from_geom

    c = sle.swept_curve
    if isinstance(c, geo_cu.SurfaceCurve):
        c = c.curve_3d
    if isinstance(c, geo_cu.BSplineCurveWithKnots):
        basis = _occ_bspline_curve_from_geom(c)
    elif isinstance(c, geo_cu.Line):
        basis = Geom_Line(gp_Pnt(*c.pnt), gp_Dir(*c.dir))
    elif isinstance(c, (geo_cu.Circle, geo_cu.Ellipse)):
        pos = c.position
        if pos.ref_direction is not None:
            ax2 = gp_Ax2(gp_Pnt(*pos.location), gp_Dir(*pos.axis), gp_Dir(*pos.ref_direction))
        else:
            ax2 = gp_Ax2(gp_Pnt(*pos.location), gp_Dir(*pos.axis))
        if isinstance(c, geo_cu.Circle):
            basis = Geom_Circle(gp_Circ(ax2, float(c.radius)))
        else:
            basis = Geom_Ellipse(gp_Elips(ax2, float(c.semi_axis1), float(c.semi_axis2)))
    else:
        raise NotImplementedError(f"SurfaceOfLinearExtrusion swept curve {type(c)} not implemented")
    return Geom_SurfaceOfLinearExtrusion(basis, gp_Dir(*sle.extrusion_direction))


def make_surface_from_geom(face_surface):
    """
    Create an OCC surface from an adapy surface geometry definition.

    Args:
        face_surface: Any supported adapy surface type

    Returns:
        OCC surface object (gp_Pln, Geom_CylindricalSurface, etc.)
    """
    if type(face_surface) is geo_su.Plane:
        return make_plane_from_geom(face_surface)
    elif type(face_surface) is geo_su.CylindricalSurface:
        return make_cylindrical_surface_from_geom(face_surface)
    elif type(face_surface) is geo_su.ConicalSurface:
        return make_conical_surface_from_geom(face_surface)
    elif type(face_surface) is geo_su.SphericalSurface:
        return make_spherical_surface_from_geom(face_surface)
    elif type(face_surface) is geo_su.ToroidalSurface:
        return make_toroidal_surface_from_geom(face_surface)
    elif type(face_surface) is geo_su.SurfaceOfRevolution:
        return make_surface_of_revolution_from_geom(face_surface)
    elif type(face_surface) is geo_su.SurfaceOfLinearExtrusion:
        return make_surface_of_linear_extrusion_from_geom(face_surface)
    elif type(face_surface) in (geo_su.BSplineSurfaceWithKnots, geo_su.RationalBSplineSurfaceWithKnots):
        return make_bspline_surface_with_knots(face_surface)
    else:
        raise NotImplementedError(f"Surface type {type(face_surface)} is not implemented")


def _face_area(shape) -> float:
    """Surface area of an OCC shape (0.0 if it can't be measured). Used to detect a
    trimmed face that collapsed to nothing."""
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.GProp import GProp_GProps

    try:
        props = GProp_GProps()
        brepgprop.SurfaceProperties(shape, props)
        return abs(props.Mass())
    except Exception:
        return 0.0


def _recover_runaway_face(cfs_face, built_face):
    """Recover a face the solid-extent runaway guard flagged, instead of dropping it.

    The guard (``_shape_diag`` vs ``solid_vdiag``) over-drops because brepbndlib
    over-estimates curved-edge faces and ``solid_vdiag`` can be small. Recover from the
    boundary, which is reliable: a PLANE's true area is exactly its boundary polygon (keep
    the built face when it matches, else rebuild from the polygon); a CYLINDER / CONE /
    TORUS / SPHERE rebuilds from its boundary's projected parameter extent. Returns a
    non-phantom face, or ``None`` when the face is a genuine runaway that can't be rebuilt."""
    surf_geom = getattr(cfs_face, "face_surface", None)
    try:
        occ_surface = make_surface_from_geom(surf_geom)
    except Exception:  # noqa: BLE001
        return None

    if isinstance(occ_surface, gp_Pln):
        poly = _planar_boundary_polygon(cfs_face, occ_surface)
        if poly is None or poly[3] <= 1e-9:
            return None
        if _face_area(built_face) <= 1.5 * poly[3]:
            PARAM_REBUILD_STATS["planar_runaway_kept"] += 1
            return built_face  # built face already matches its polygon — not a phantom
        rebuilt = _planar_face_from_polygon(poly[0], poly[1], poly[2])
        if rebuilt is not None and not rebuilt.IsNull() and _face_area(rebuilt) > 1e-9:
            PARAM_REBUILD_STATS["planar_runaway_recovered"] += 1
            return rebuilt
        return None

    if isinstance(
        occ_surface, (Geom_CylindricalSurface, Geom_ConicalSurface, Geom_ToroidalSurface, Geom_SphericalSurface)
    ):
        try:
            rebuilt = _make_face_from_param_extent(cfs_face, occ_surface)
        except Exception:  # noqa: BLE001
            return None
        if rebuilt is None or _face_area(rebuilt) <= 1e-9:
            return None
        try:
            wire_diag = _shape_diag(make_wire_from_face_bound(cfs_face.bounds[0]))
        except Exception:  # noqa: BLE001
            return None
        # _face_overruns_wire uses brepbndlib, which over-estimates seam-crossing arc
        # faces; confirm a flagged overrun with a reliable mesh extent before rejecting.
        if not _face_overruns_wire(rebuilt, wire_diag) or _reliable_face_diag(rebuilt) <= _FACE_OVERRUN_FACTOR * max(
            wire_diag, 1e-6
        ):
            PARAM_REBUILD_STATS["curved_runaway_recovered"] += 1
            return rebuilt
    return None


def _add_cfs_faces_to_shell(builder: BRep_Builder, occ_shell: TopoDS_Shell, cfs_faces) -> None:
    """Build each connected-face-set face (AdvancedFace / FaceSurface) and add it to
    ``occ_shell``. Shared by the closed-shell, open-shell and shell-based-surface-model
    builders — a face that can't be built is logged and skipped rather than aborting."""
    # The solid's overall vertex extent — used to catch a corrupt face that BRepMesh
    # would blow up into a runaway "disk" far larger than the solid itself (see
    # _FACE_VS_VERTEX_FACTOR). cfs_faces may be a one-shot iterator, so materialise it.
    cfs_faces = list(cfs_faces)
    solid_vdiag = _cfs_vertex_diag(cfs_faces)
    runaway_limit = _FACE_VS_VERTEX_FACTOR * solid_vdiag if solid_vdiag > 1e-9 else math.inf

    n_faces = 0
    n_dropped = 0
    for cfs_face in cfs_faces:
        # Handle AdvancedFace
        if type(cfs_face) is geo_su.AdvancedFace:
            n_faces += 1
            try:
                # Route through make_face_from_geom so closed (seam) cylinder/cone/torus
                # faces, B-spline faces and inner-bound holes build here exactly as on
                # the single-face path — not just the simple wire + MakeFace this builder
                # used to do, which dropped those faces (holes in the solid).
                face = make_face_from_geom(cfs_face)
                if face is None or face.IsNull():
                    raise UnableToCreateTesselationFromSolidOCCGeom("make_face_from_geom produced no face")

                # Drop a face whose built extent dwarfs the whole solid — a corrupt
                # trim that meshes into a metres-wide phantom. A missing small face
                # beats a runaway disk that wrecks the model's bounding box.
                fdiag = _shape_diag(face)
                if not math.isfinite(fdiag) or fdiag > runaway_limit:
                    # _shape_diag uses brepbndlib, which over-estimates faces with curved
                    # boundary edges (control-polygon bound) — and solid_vdiag can be small
                    # — so this guard FALSE-trips on faces that are actually fine. Try to
                    # recover the face from its boundary before dropping; only a face that
                    # cannot be recovered into a non-phantom is a genuine runaway.
                    recovered = _recover_runaway_face(cfs_face, face)
                    if recovered is None:
                        PARAM_REBUILD_STATS["runaway_face_dropped"] += 1
                        raise UnableToCreateTesselationFromSolidOCCGeom(
                            f"face extent {fdiag:.1f} >> solid vertices {solid_vdiag:.3f} "
                            f"({type(cfs_face.face_surface).__name__}); corrupt trim, dropping face"
                        )
                    face = recovered

                # A trimmed surface can collapse to zero area even when MakeFace reports
                # "done" — e.g. a planar SAT plate whose boundary mixes a b-spline edge that
                # yields no valid p-curve on the plane, so the face has no interior and
                # BRepMesh grids nothing. Fall back to filling the boundary wire directly
                # (the WireFilledFace path), which reconstructs a real surface from the same
                # closed wire. GATED TO PLANES: that's the only case this recovers, and on a
                # *curved* surface the fill runs GeomPlate (BRepOffsetAPI_MakeFilling) which
                # can grind for tens of seconds *per face* in an uninterruptible C++ loop
                # (blowing the per-solid timeout on pipe/elbow/spline-heavy solids). Curved
                # 0-area faces already have fast recovery in make_face_from_geom
                # (param-extent rebuild / natural bounds); if those didn't recover it, a
                # dropped face beats a multi-second flat MakeFilling that is wrong anyway.
                if _face_area(face) <= 1e-9 and isinstance(cfs_face.face_surface, geo_su.Plane):
                    try:
                        filled = make_face_from_wire_filled(geo_su.WireFilledFace(bounds=cfs_face.bounds))
                        if _face_area(filled) > 1e-9:
                            face = filled
                    except Exception as ex:
                        logger.debug("AdvancedFace wire-fill fallback failed: %s", ex)

                # Update the face tolerance
                builder.UpdateFace(face, 1e-6)

                # Add the face to the shell
                builder.Add(occ_shell, face)
            except Exception as ex:
                n_dropped += 1
                logger.warning("Skipping AdvancedFace (%s surface): %s", type(cfs_face.face_surface).__name__, ex)
                _maybe_capture_dropped_face(cfs_face, ex)
                continue

        # Handle plain Face with PolyLoop bounds (faceted-brep polygons)
        elif type(cfs_face) is geo_su.Face:
            n_faces += 1
            try:
                # bounds[0] is the outer loop; any further bounds are holes (openings)
                # in this planar face — build them so an IfcFace with a hole doesn't cap.
                face = make_planar_face_from_bounds(cfs_face.bounds)
                builder.UpdateFace(face, 1e-6)
                builder.Add(occ_shell, face)
            except Exception as ex:
                n_dropped += 1
                logger.warning("Skipping Face (PolyLoop): %s", ex)
                continue

        # Handle FaceSurface (legacy support)
        elif type(cfs_face) is geo_su.FaceSurface:
            n_faces += 1
            face_surface = cfs_face.face_surface
            if type(face_surface) is geo_su.Plane:
                occ_face_surface = make_plane_from_geom(face_surface)
            else:
                raise NotImplementedError(f"Only Plane is implemented for FaceSurface, not {type(face_surface)}")

            try:
                wire = make_wire_from_edge_loop(cfs_face.bounds[0].bound)

                face_maker = BRepBuilderAPI_MakeFace(occ_face_surface, wire)
                if not face_maker.IsDone():
                    logger.warning("Failed to create face from surface; skipping face")
                    continue

                face = face_maker.Face()

                # Update the face tolerance
                builder.UpdateFace(face, 1e-6)

                # Add the face to the shell
                builder.Add(occ_shell, face)
            except Exception as ex:
                n_dropped += 1
                logger.warning(f"Skipping FaceSurface due to error during wire/face creation: {ex}")
                continue
        else:
            raise NotImplementedError(
                f"Face type {type(cfs_face)} is not implemented (supported: AdvancedFace, FaceSurface)"
            )

    FACE_COVERAGE_STATS["total"] += n_faces
    FACE_COVERAGE_STATS["built"] += n_faces - n_dropped
    FACE_COVERAGE_STATS["dropped"] += n_dropped

    if n_dropped:
        # A dropped face is a hole in the solid — surface it so conversions never
        # silently lose geometry.
        logger.warning("shell build dropped %d/%d faces (holes in the solid)", n_dropped, n_faces)


def make_closed_shell_from_geom(shell: geo_su.ClosedShell) -> TopoDS_Shell:
    builder = BRep_Builder()
    occ_shell = TopoDS_Shell()
    builder.MakeShell(occ_shell)
    _add_cfs_faces_to_shell(builder, occ_shell, shell.cfs_faces)
    occ_shell.Closed(True)
    return occ_shell


def make_open_shell_from_geom(shell: geo_su.OpenShell) -> TopoDS_Shell:
    """Open (non-watertight) shell — a surface patch set, not a closed solid. Same face
    construction as the closed shell, but left un-flagged so downstream code renders/exports
    it as a surface rather than attempting solid operations on it."""
    builder = BRep_Builder()
    occ_shell = TopoDS_Shell()
    builder.MakeShell(occ_shell)
    _add_cfs_faces_to_shell(builder, occ_shell, shell.cfs_faces)
    return occ_shell


def make_shell_from_connected_face_set_geom(cfs: geo_su.ConnectedFaceSet) -> TopoDS_Shell:
    """Bare CONNECTED_FACE_SET — the native NGEOM reader's B-rep root form (the buffer
    does not record whether the source shell was closed). Build the faces like the
    closed/open shells above and let OCC determine closedness, so a manifold solid
    B-rep read natively behaves like the Python reader's ClosedShell downstream."""
    builder = BRep_Builder()
    occ_shell = TopoDS_Shell()
    builder.MakeShell(occ_shell)
    _add_cfs_faces_to_shell(builder, occ_shell, cfs.cfs_faces)
    try:
        from OCC.Core.BRep import BRep_Tool

        occ_shell.Closed(BRep_Tool.IsClosed(occ_shell))
    except Exception:  # noqa: BLE001 - closedness flag is an optimisation, not correctness
        pass
    return occ_shell


def _build_closed_face_set_occ(found) -> TopoDS_Shape:
    """Build closed face-set body(ies) directly into OCC TopoDS_Solid(s) with shared vertices and
    edges (O(N), no sewing). Outer shells wind outward and cavity shells inward, matching OCC."""
    from ada.geom.face_sets import oriented_face_loops

    points = found.points
    builder = BRep_Builder()

    def _build_shell(shell_faces) -> TopoDS_Shell:
        verts: dict[int, TopoDS_Shape] = {}
        edges: dict[tuple[int, int], TopoDS_Shape] = {}
        occ_shell = TopoDS_Shell()
        builder.MakeShell(occ_shell)

        def _wire(loop: list[int]):
            wm = BRepBuilderAPI_MakeWire()
            m = len(loop)
            for k in range(m):
                a, b = loop[k], loop[(k + 1) % m]
                if a == b:
                    continue
                if a not in verts:
                    p = points[a]
                    verts[a] = BRepBuilderAPI_MakeVertex(gp_Pnt(float(p[0]), float(p[1]), float(p[2]))).Vertex()
                if b not in verts:
                    p = points[b]
                    verts[b] = BRepBuilderAPI_MakeVertex(gp_Pnt(float(p[0]), float(p[1]), float(p[2]))).Vertex()
                key = (a, b) if a < b else (b, a)
                edge = edges.get(key)
                if edge is None:
                    edge = BRepBuilderAPI_MakeEdge(verts[key[0]], verts[key[1]]).Edge()
                    edges[key] = edge
                wm.Add(edge if a < b else topods.Edge(edge.Reversed()))
            return wm.Wire()

        for face_loops in shell_faces:
            unit_n, loops = oriented_face_loops(points, face_loops)
            p0 = points[loops[0][0]]
            pln = gp_Pln(
                gp_Pnt(float(p0[0]), float(p0[1]), float(p0[2])),
                gp_Dir(float(unit_n[0]), float(unit_n[1]), float(unit_n[2])),
            )
            face_maker = BRepBuilderAPI_MakeFace(pln, _wire(loops[0]), True)
            for hole in loops[1:]:
                face_maker.Add(_wire(hole))
            if not face_maker.IsDone():
                raise UnableToCreateTesselationFromSolidOCCGeom("closed face set: could not build planar face")
            builder.Add(occ_shell, face_maker.Face())

        occ_shell.Closed(True)
        return occ_shell

    solids = []
    for body in found.bodies:
        occ_solid = TopoDS_Solid()
        builder.MakeSolid(occ_solid)
        for shell_faces in body.shells:
            builder.Add(occ_solid, _build_shell(shell_faces))
        solids.append(occ_solid)

    if len(solids) == 1:
        return solids[0]
    comp = TopoDS_Compound()
    builder.MakeCompound(comp)
    for solid in solids:
        builder.Add(comp, solid)
    return comp


def _try_closed_face_set_occ(face_set, name: str = "") -> TopoDS_Shape | None:
    """When ``face_set`` declares Closed=True, build its solid(s) directly; report and return None
    (leaving it as an open surface) when it has a gap or cannot bound a solid."""
    from ada.fem.formats import conversion_report
    from ada.geom.face_sets import closed_bodies, says_closed

    if not says_closed(face_set):
        return None
    found = closed_bodies(face_set)
    if found.bodies:
        if found.split:
            conversion_report.current().approximated(
                "cad builder",
                type(face_set).__name__,
                str(name),
                f"{found.split} non-planar polygon(s) split into triangles",
                count=found.split,
            )
        if found.cavities_wound_as_bodies:
            conversion_report.current().note(
                "cad builder",
                type(face_set).__name__,
                str(name),
                f"{found.cavities_wound_as_bodies} inner shell(s) treated as cavity by containment",
                count=found.cavities_wound_as_bodies,
            )
        return _build_closed_face_set_occ(found)
    conversion_report.current().approximated(
        "cad builder",
        type(face_set).__name__,
        str(name),
        f"declared closed, left as open surface: {found.why}",
    )
    return None


def make_shell_from_polygonal_face_set_geom(pfs: geo_su.PolygonalFaceSet, name: str = "") -> TopoDS_Shape:
    """Build an IfcPolygonalFaceSet: a TopoDS_Solid (or compound of solids) when it states
    Closed=True and actually bounds volume(s), else a sewn open shell (keeping face holes)."""
    if (closed_shape := _try_closed_face_set_occ(pfs, name=name)) is not None:
        return closed_shape

    import numpy as np

    from ada.geom.face_sets import oriented_face_loops

    coords = pfs.coordinates
    points = (
        np.array([(float(p[0]), float(p[1]), float(p[2])) for p in coords], dtype=float).reshape(-1, 3)
        if pfs.holes
        else None
    )
    sewing = BRepBuilderAPI_Sewing(1e-6)
    n_faces = 0
    for idx_face, face_idx in enumerate(pfs.faces):
        if pfs.holes and idx_face in pfs.holes:
            loops_0 = [[int(i) - 1 for i in face_idx], *[[int(i) - 1 for i in h] for h in pfs.holes[idx_face]]]
            unit_n, loops = oriented_face_loops(points, loops_0)
            p0 = points[loops[0][0]]
            pln = gp_Pln(
                gp_Pnt(float(p0[0]), float(p0[1]), float(p0[2])),
                gp_Dir(float(unit_n[0]), float(unit_n[1]), float(unit_n[2])),
            )
            poly = BRepBuilderAPI_MakePolygon()
            for i in loops[0]:
                poly.Add(point3d(coords[i]))
            poly.Close()
            if not poly.IsDone():
                logger.warning("PolygonalFaceSet: skipping face %s (could not build polygon wire)", face_idx)
                continue
            face_maker = BRepBuilderAPI_MakeFace(pln, poly.Wire(), True)
            for hole in loops[1:]:
                hpoly = BRepBuilderAPI_MakePolygon()
                for i in hole:
                    hpoly.Add(point3d(coords[i]))
                hpoly.Close()
                if hpoly.IsDone():
                    face_maker.Add(hpoly.Wire())
        else:
            poly = BRepBuilderAPI_MakePolygon()
            for i in face_idx:
                poly.Add(point3d(coords[i - 1]))
            poly.Close()
            if not poly.IsDone():
                logger.warning("PolygonalFaceSet: skipping face %s (could not build polygon wire)", face_idx)
                continue
            face_maker = BRepBuilderAPI_MakeFace(poly.Wire(), True)
        if not face_maker.IsDone():
            logger.warning("PolygonalFaceSet: skipping non-planar/degenerate face %s", face_idx)
            continue
        sewing.Add(face_maker.Face())
        n_faces += 1

    if n_faces == 0:
        raise UnableToCreateTesselationFromSolidOCCGeom("PolygonalFaceSet produced no usable faces")

    sewing.Perform()
    return sewing.SewedShape()


def make_shell_from_triangulated_face_set_geom(tfs: geo_su.TriangulatedFaceSet, name: str = "") -> TopoDS_Shape:
    """Build an IfcTriangulatedFaceSet: a TopoDS_Solid (or compound of solids) when it states
    Closed=True and actually bounds volume(s), else a sewn open shell."""
    if (closed_shape := _try_closed_face_set_occ(tfs, name=name)) is not None:
        return closed_shape

    coords = tfs.coordinates
    idx = [int(i) for i in tfs.indices]
    sewing = BRepBuilderAPI_Sewing(1e-6)
    n_faces = 0
    for k in range(0, len(idx), 3):
        tri = idx[k : k + 3]
        poly = BRepBuilderAPI_MakePolygon()
        for i in tri:
            poly.Add(point3d(coords[i - 1]))
        poly.Close()
        if not poly.IsDone():
            logger.warning("TriangulatedFaceSet: skipping triangle %s (could not build wire)", tri)
            continue
        face_maker = BRepBuilderAPI_MakeFace(poly.Wire(), True)
        if not face_maker.IsDone():
            logger.warning("TriangulatedFaceSet: skipping degenerate triangle %s", tri)
            continue
        sewing.Add(face_maker.Face())
        n_faces += 1

    if n_faces == 0:
        raise UnableToCreateTesselationFromSolidOCCGeom("TriangulatedFaceSet produced no usable faces")

    sewing.Perform()
    return sewing.SewedShape()


def make_shell_from_shell_based_surface_geom(sbsm: geo_su.ShellBasedSurfaceModel) -> TopoDS_Shape:
    """Build an IfcShellBasedSurfaceModel — a set of open/closed shells — into a single OCC
    compound of shells, so a multi-shell wall/cladding surface renders and exports."""
    builder = BRep_Builder()
    compound = TopoDS_Compound()
    builder.MakeCompound(compound)
    for boundary in sbsm.sbsm_boundary:
        occ_shell = (
            make_closed_shell_from_geom(boundary)
            if isinstance(boundary, geo_su.ClosedShell)
            else (make_open_shell_from_geom(boundary))
        )
        builder.Add(compound, occ_shell)
    return compound


def make_face_from_curve(outer_curve: geo_cu.CURVE_GEOM_TYPES):
    if isinstance(outer_curve, geo_cu.IndexedPolyCurve):
        return make_face_from_indexed_poly_curve_geom(outer_curve)
    elif isinstance(outer_curve, geo_cu.Circle):
        return make_face_from_circle(outer_curve)
    else:
        # Composite / trimmed / ellipse outlines (e.g. IFC profile curves
        # stitched from IfcTrimmedCurve segments) — build the wire through
        # the generic dispatcher and face it planar.
        from ada.occ.geom.curves import make_wire_from_curve

        wire = make_wire_from_curve(outer_curve)
        return BRepBuilderAPI_MakeFace(wire, True).Shape()


def make_profile_from_geom(area: geo_su.ProfileDef) -> TopoDS_Shape | TopoDS_Face:
    if isinstance(area, geo_su.ProfileDef) and not isinstance(area, geo_su.ArbitraryProfileDef):
        # Parametric profile (I/T/...) -> derive a buildable arbitrary outline (shared with
        # the adacpp backend; keeps the geom-level representation parametric).
        from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

        area = parametric_profile_to_arbitrary(area)

    if not isinstance(area, geo_su.ArbitraryProfileDef):
        raise NotImplementedError("Only ArbitraryProfileDefWithVoids is implemented")

    if area.profile_type == geo_su.ProfileType.AREA:
        profile = make_face_from_curve(area.outer_curve)

        for inner in area.inner_curves:
            try:
                inner_face = make_face_from_curve(inner)
            except ValueError as e:
                # Typical case for “pipe with t ~= r”: inner radius ~ 0 or tiny negative
                logger.warning(f"[profile] Skipping inner void curve (treated as solid): {e}")
                logger.warning(f"[profile] Inner curve: {inner!r}")
                continue

            profile = BRepAlgoAPI_Cut(profile, inner_face).Shape()

        return profile

    # non-area profile
    profile = make_wire_from_curve(area.outer_curve)
    for inner in area.inner_curves:
        try:
            inner_wire = make_wire_from_curve(inner)
        except ValueError as e:
            logger.warning(f"[profile] Skipping inner wire: {e}")
            logger.warning(f"[profile] Inner curve: {inner!r}")
            continue
        profile = BRepAlgoAPI_Cut(profile, inner_wire).Shape()

    return profile


def make_face_from_wire_filled(wff: geo_su.WireFilledFace) -> TopoDS_Face:
    """Build an OCC face from a wire-only ``WireFilledFace``.

    Uses ``BRepFill_Filling`` (via ``BRepOffsetAPI_MakeFilling``) to
    interpolate a smooth surface through the boundary edges, then trims
    the surface to the boundary wire. Without explicit trimming, the
    surface generated by MakeFilling can extend several metres past the
    wire — even though the *face* should be clipped to the wire, the
    underlying surface's parameter domain isn't bounded, so downstream
    consumers that sample the face (BRepMesh, prism extrusion) can hit
    the unbounded region.
    """
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeFace, BRepBuilderAPI_MakeWire
    from OCC.Core.BRepOffsetAPI import BRepOffsetAPI_MakeFilling
    from OCC.Core.GeomAbs import GeomAbs_C0
    from OCC.Core.ShapeFix import ShapeFix_Face

    if not wff.bounds:
        raise UnableToCreateTesselationFromSolidOCCGeom("WireFilledFace has no bounds")

    primary = wff.bounds[0]
    edge_list = getattr(primary.bound, "edge_list", None) or []
    if len(edge_list) < 3:
        raise UnableToCreateTesselationFromSolidOCCGeom(f"WireFilledFace needs ≥3 boundary edges, got {len(edge_list)}")

    occ_edges: list = []
    for oe in edge_list:
        try:
            occ_edges.append(make_edge_from_edge(oe))
        except Exception as ex:
            logger.debug("WireFilledFace: dropped degenerate edge: %s", ex)
    if len(occ_edges) < 3:
        raise UnableToCreateTesselationFromSolidOCCGeom("WireFilledFace: <3 usable edges after conversion")

    # Step 1: stitch edges into a single closed wire. SAT-derived edge
    # endpoints can land on subtly-different vertex hashes (sub-mm
    # gaps), so retry with a relaxed tolerance — same trick the
    # AdvancedFace builder uses.
    wire_maker = BRepBuilderAPI_MakeWire()
    for e in occ_edges:
        wire_maker.Add(e)
    wire_maker.Build()
    if not wire_maker.IsDone():
        wire_maker = BRepBuilderAPI_MakeWire()
        try:
            wire_maker.SetTolerance(1.0e-3)
        except Exception:
            pass
        for e in occ_edges:
            wire_maker.Add(e)
        wire_maker.Build()
        if not wire_maker.IsDone():
            raise UnableToCreateTesselationFromSolidOCCGeom("WireFilledFace: failed to assemble wire from edges")
    wire = wire_maker.Wire()

    # Step 2: build a fitted surface from the boundary edges. Adding
    # edges individually with GeomAbs_C0 lets MakeFilling solve the
    # least-squares system that minimises bending under the boundary
    # constraints.
    #
    # Bound the GeomPlate cost. With OCC's defaults (NbPtsOnCur=15,
    # NbIter=2, MaxDeg=8, MaxSegments=9) a pathological boundary makes the
    # plate's curve-on-surface projection (ProjLib_CompProjectedCurve ->
    # math_NewtonFunctionSetRoot) grind for minutes on a single face — long
    # enough to blow the per-solid stream timeout and get the whole solid
    # *skipped*. This face is already a fallback (the exact ACIS/STEP
    # parameterisation is gone), so a coarse low-degree plate is plenty: it
    # only ever gets tessellated. Fewer projection points and a lower-degree
    # surface cut the dominant cost while still spanning the boundary; the
    # 120 s stream timeout remains the backstop for the rare residual hang.
    fill = BRepOffsetAPI_MakeFilling(
        2,  # Degree (default 3)
        6,  # NbPtsOnCur — points projected per constraint edge (default 15)
        1,  # NbIter — outer iterations (default 2)
        False,  # Anisotropie
        1.0e-4,  # Tol2d (default 1e-5)
        1.0e-3,  # Tol3d (default 1e-4)
        1.0e-2,  # TolAng
        1.0e-1,  # TolCurv
        3,  # MaxDeg — cap fitted-surface degree (default 8)
        4,  # MaxSegments — cap surface segments (default 9)
    )
    for e in occ_edges:
        fill.Add(e, GeomAbs_C0)
    try:
        fill.Build()
    except Exception as ex:
        raise UnableToCreateTesselationFromSolidOCCGeom(f"BRepOffsetAPI_MakeFilling failed: {ex}")
    if not fill.IsDone():
        raise UnableToCreateTesselationFromSolidOCCGeom("BRepOffsetAPI_MakeFilling did not complete")
    fill_shape = fill.Shape()

    # The shape returned by MakeFilling is already a TopoDS_Face, but
    # its outer wire is what MakeFilling derived from the constraint
    # edges — which can wander beyond the input wire when the constraint
    # solver projects edges onto the fitted surface. Re-trim by
    # extracting the underlying Geom_Surface and rebuilding the face
    # with our wire as the explicit boundary.
    exp = TopExp_Explorer(fill_shape, TopAbs_FACE)
    if not exp.More():
        raise UnableToCreateTesselationFromSolidOCCGeom("MakeFilling produced no face")
    fitted_face = exp.Current()
    fitted_surf = BRep_Tool.Surface(fitted_face)

    try:
        face_maker = BRepBuilderAPI_MakeFace(fitted_surf, wire, True)
        face_maker.Build()
        if face_maker.IsDone():
            rebuilt = face_maker.Face()
            # Apply ShapeFix to clean up any 2D pcurve issues that
            # the MakeFace-with-wire path introduces (rare, but
            # cheap insurance against malformed faces).
            fixer = ShapeFix_Face(rebuilt)
            fixer.Perform()
            return fixer.Face()
    except Exception as ex:
        logger.debug("WireFilledFace: re-trim failed (%s); using fitted face", ex)

    # Re-trim failed — return the original fitted face. Worst case,
    # the bbox is larger than the wire, but the face is still a valid
    # G0-continuous interpolation through the boundary.
    return fitted_face
