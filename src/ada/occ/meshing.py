"""Meshing of pythonocc shapes: the OCC adapter's part of ``CadBackend.tessellate``."""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada.cad.exceptions import UnableToCreateTesselationFromSolidOCCGeom
from ada.cad.mesh import TriangleMesh, empty_triangle_mesh, vertex_normals
from ada.config import logger

if TYPE_CHECKING:
    from OCC.Core.TopoDS import TopoDS_Shape


def _tessellate_brepmesh(
    shape, linear_deflection: float, angular_deflection: float, relative: bool, parallel: bool = True
) -> TriangleMesh:
    """Tessellate via BRepMesh with an EXPLICIT linear + angular deflection and extract
    the per-face triangles (unwelded, 3 verts/tri, with area-weighted vertex normals).

    Unlike ShapeTesselator — which only exposes a single relative ``mesh_quality`` and no
    angular control — this gives curvature-adaptive smoothness: the angular deflection
    sets a minimum facet count around any curve regardless of size, and an *absolute*
    linear deflection adds facets in proportion to a curve's radius (matching step2glb's
    1 mm + 25° model). Used when ADA_TESS_LINEAR_DEFLECTION is configured."""
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRep import BRep_Tool
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
    from OCC.Core.TopAbs import TopAbs_FACE, TopAbs_REVERSED
    from OCC.Core.TopExp import TopExp_Explorer
    from OCC.Core.TopLoc import TopLoc_Location
    from OCC.Core.TopoDS import topods

    # Runaway clip reference: the shape's TIGHT geometric bbox, taken BEFORE meshing (the
    # shape arrives unmeshed; useTriangulation=True then yields the true extent). At a fine
    # absolute deflection an over-covered B-spline face — a param-extent / natural-bound
    # rebuild that spans more UV than its true trim — meshes well outside the real solid
    # and "explodes" the part. Triangle vertices on a healthy face sit on the surface, so
    # they cannot leave the tight bbox by more than a small margin; anything past 10% of
    # the diagonal is a phantom and is dropped. NB: must use the tight bbox, not an edge
    # hull — brepbndlib over-estimates B-spline EDGE bounds 5-6x (control polygon), which
    # silently defeats any edge-based guard.
    ref = Bnd_Box()
    try:
        brepbndlib.Add(shape, ref, True)
    except Exception:  # noqa: BLE001
        pass
    clip_lo = clip_hi = None
    if not ref.IsVoid():
        rx0, ry0, rz0, rx1, ry1, rz1 = ref.Get()
        pad = 0.1 * ((rx1 - rx0) ** 2 + (ry1 - ry0) ** 2 + (rz1 - rz0) ** 2) ** 0.5 + 1e-6
        clip_lo = (rx0 - pad, ry0 - pad, rz0 - pad)
        clip_hi = (rx1 + pad, ry1 + pad, rz1 + pad)

    BRepMesh_IncrementalMesh(shape, linear_deflection, relative, angular_deflection, parallel)
    verts: list = []
    exp = TopExp_Explorer(shape, TopAbs_FACE)
    while exp.More():
        face = topods.Face(exp.Current())
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation(face, loc)
        if tri is not None:
            trsf = loc.Transformation()
            rev = face.Orientation() == TopAbs_REVERSED
            for i in range(1, tri.NbTriangles() + 1):
                a, b, c = tri.Triangle(i).Get()
                if rev:
                    a, c = c, a
                pts = [tri.Node(ni).Transformed(trsf) for ni in (a, b, c)]
                if clip_lo is not None and any(
                    p.X() < clip_lo[0]
                    or p.X() > clip_hi[0]
                    or p.Y() < clip_lo[1]
                    or p.Y() > clip_hi[1]
                    or p.Z() < clip_lo[2]
                    or p.Z() > clip_hi[2]
                    for p in pts
                ):
                    continue  # phantom triangle outside the real solid — drop it
                for p in pts:
                    verts.extend((p.X(), p.Y(), p.Z()))
        exp.Next()
    positions = np.asarray(verts, dtype="float32")
    if not positions.size:
        return TriangleMesh(positions, np.arange(0, dtype="uint32"), None, positions)
    faces = np.arange(positions.size // 3, dtype="uint32")
    normals = vertex_normals(positions, faces)
    return TriangleMesh(positions, faces, None, normals)


def tessellate_advanced_face(face: TopoDS_Shape, linear_deflection=0.1, angular_deflection=0.1, relative=True) -> None:
    from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh

    # Perform tessellation using BRepMesh_IncrementalMesh
    mesh = BRepMesh_IncrementalMesh(face, linear_deflection, relative, angular_deflection)
    if not mesh.IsDone():
        raise RuntimeError("Tessellation failed")

    mesh.Perform()


def _edge_hull_box(shape):
    """Union bbox of the shape's edge curves plus its bounded closed surfaces
    (sphere/torus). Face interiors are excluded on purpose: a face whose wire
    failed to trim an infinite surface (cylinder/cone) poisons any face-inclusive
    bbox, while its boundary edges remain finite. Returns (xmin..zmax) or None."""
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRepAdaptor import BRepAdaptor_Surface
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.GeomAbs import GeomAbs_Sphere, GeomAbs_Torus
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCC.Core.TopExp import TopExp_Explorer

    box = Bnd_Box()
    exp = TopExp_Explorer(shape, TopAbs_EDGE)
    while exp.More():
        try:
            brepbndlib.Add(exp.Current(), box, False)
        except Exception:  # noqa: BLE001 - one bad edge must not void the hull
            pass
        exp.Next()
    fexp = TopExp_Explorer(shape, TopAbs_FACE)
    while fexp.More():
        try:
            ad = BRepAdaptor_Surface(fexp.Current())
            t = ad.GetType()
            if t in (GeomAbs_Sphere, GeomAbs_Torus):
                if t == GeomAbs_Sphere:
                    s = ad.Sphere()
                    c, r = s.Location(), s.Radius()
                else:
                    s = ad.Torus()
                    c, r = s.Location(), s.MajorRadius() + s.MinorRadius()
                box.Update(c.X() - r, c.Y() - r, c.Z() - r, c.X() + r, c.Y() + r, c.Z() + r)
        except Exception:  # noqa: BLE001
            pass
        fexp.Next()
    if box.IsVoid():
        return None
    return box.Get()


def _drop_runaway_triangles(shape, np_vertices, np_normals):
    """ShapeTesselator output is an unindexed triangle soup. A face whose wire
    failed to trim an infinite surface can mesh with interior vertices flying
    kilometres out (worst on sewn solids, where ShapeFix/sewing rebuilds pcurves) —
    a single such face explodes the converted model's bounding box. Drop every
    triangle with a vertex outside the shape's edge hull inflated by 10x its
    diagonal; legitimate surface bulge between edges is well under 1x."""
    hull = _edge_hull_box(shape)
    if hull is None:
        return np_vertices, np_normals
    xmin, ymin, zmin, xmax, ymax, zmax = hull
    lo = np.array([xmin, ymin, zmin], dtype="float64")
    hi = np.array([xmax, ymax, zmax], dtype="float64")
    pad = 10.0 * max(float(np.linalg.norm(hi - lo)), 1e-6)
    tri = np_vertices.reshape(-1, 3, 3)
    ok = ((tri >= (lo - pad)) & (tri <= (hi + pad))).all(axis=(1, 2))
    if bool(ok.all()):
        return np_vertices, np_normals
    np_vertices = np.ascontiguousarray(tri[ok].reshape(-1))
    if np_normals is not None and np_normals.size:
        np_normals = np.ascontiguousarray(np_normals.reshape(-1, 3, 3)[ok].reshape(-1))
    return np_vertices, np_normals


def _has_meshable_extent(shape: TopoDS_Shape) -> bool:
    """False when ``shape`` has nothing to triangulate — an empty body or a
    void / zero-extent bounding box.

    ``ShapeTesselator.Compute`` derives a *relative* linear deflection from the
    shape's bounding box, so a void/zero-extent box yields deflection 0 and OCC
    raises ``std::invalid_argument("The deviation must be greater than 0")``.
    That's a plain C++ exception (not a ``Standard_Failure``), so pythonocc
    doesn't translate it to a Python ``RuntimeError`` — it escapes the
    try/except in :func:`tessellate_default` and ``std::terminate``\\s the whole
    process. Empty bodies turn up from round-trips that drop geometry (e.g. a
    FEM deck whose elements don't convert exports an empty STEP compound), so
    guard rather than crash."""
    from OCC.Core.Bnd import Bnd_Box

    try:
        from OCC.Core.BRepBndLib import brepbndlib

        _add = brepbndlib.Add
    except (ImportError, AttributeError):
        from OCC.Core.BRepBndLib import brepbndlib_Add as _add

    box = Bnd_Box()
    try:
        _add(shape, box)
    except Exception:
        return False
    if box.IsVoid():
        return False
    xmin, ymin, zmin, xmax, ymax, zmax = box.Get()
    diag2 = (xmax - xmin) ** 2 + (ymax - ymin) ** 2 + (zmax - zmin) ** 2
    return diag2 > 1e-18  # ~1 nm extent floor


def with_missing_2d_curves(shape: TopoDS_Shape) -> TopoDS_Shape | None:
    """A copy of ``shape`` whose faces have the 2D boundary curves they lacked, or None for a shape
    without faces or one the kernel cannot fix.

    BRepMesh triangulates a face in the parameters of its surface. An imported B-rep face that is trimmed
    by 3D curves only is valid, but gives no triangle."""
    from OCC.Core.ShapeFix import ShapeFix_Shape
    from OCC.Core.TopAbs import TopAbs_FACE
    from OCC.Core.TopExp import TopExp_Explorer

    if shape.IsNull() or not TopExp_Explorer(shape, TopAbs_FACE).More():
        return None
    try:
        fix = ShapeFix_Shape(shape)
        fix.Perform()
        fixed = fix.Shape()
    except Exception as e:  # noqa: BLE001 - raised on a pathological body: it stays without a mesh
        logger.debug("ShapeFix_Shape failed on a shape without triangles: %s", e)
        return None
    return None if fixed is None or fixed.IsNull() else fixed


def tessellate_default(shape: TopoDS_Shape, quality=1.0, edges=False, parallel=True) -> TriangleMesh:
    """The mesh of a shape at the default density, with normals: ShapeTesselator's, or the one the
    ``occ_tess`` settings ask for.

    A shape with nothing to mesh gives an empty mesh. Raises
    ``UnableToCreateTesselationFromSolidOCCGeom`` where the kernel fails, and NotImplementedError for
    ``quality`` or ``edges`` when the settings give the density."""
    # Nothing to mesh (empty body / void bbox) → return empty rather than let
    # OCC SIGABRT on a zero relative deflection. See _has_meshable_extent.
    if not _has_meshable_extent(shape):
        return empty_triangle_mesh()

    # Configurable quality (Config ``occ_tess`` section / env ADA_OCC_TESS_*): when
    # linear_deflection > 0, tessellate with an explicit chordal + angular deflection via
    # BRepMesh — curvature-adaptive smoothness, à la step2glb (1 mm + ~25°). Default
    # (0) keeps the lean ShapeTesselator(quality) path so production GLB size / mobile
    # perf are unchanged unless a caller opts in. Read fresh from the singleton so a
    # spawned tessellation worker honours the per-job env the orchestrator set.
    import math as _math
    import os as _os_tess

    from ada.config import Config as _Config

    # Per-job env (set by the worker / orchestrator, inherited by spawned workers) wins;
    # the Config singleton supplies the startup/config-file default.
    _cfg = _Config()

    def _opt(env_name, attr, cast):
        raw = _os_tess.environ.get(env_name)
        if raw is not None and raw.strip() != "":
            return cast(raw)
        return cast(getattr(_cfg, attr, None))

    try:
        ld = float(_opt("ADA_OCC_TESS_LINEAR_DEFLECTION", "occ_tess_linear_deflection", float) or 0.0)
    except (ValueError, TypeError):
        ld = 0.0
    if ld > 0:
        if quality != 1.0 or edges:
            raise NotImplementedError("the occ_tess settings give the density, so the mesh has no quality and no edges")
        try:
            ang = _math.radians(float(_opt("ADA_OCC_TESS_ANGULAR_DEG", "occ_tess_angular_deg", float)))
            rel_raw = _os_tess.environ.get("ADA_OCC_TESS_RELATIVE")
            relative = (
                rel_raw.strip().lower() in {"1", "true", "yes", "on"}
                if rel_raw is not None and rel_raw.strip() != ""
                else bool(getattr(_cfg, "occ_tess_relative", False))
            )
            return _tessellate_brepmesh(shape, ld, ang, relative)
        except (ValueError, TypeError):
            pass

    from OCC.Core.Tesselator import ShapeTesselator

    # first, compute the tesselation
    try:
        tess = ShapeTesselator(shape)
        tess.Compute(compute_edges=edges, mesh_quality=quality, parallel=parallel)
    except RuntimeError as e:
        raise UnableToCreateTesselationFromSolidOCCGeom(f'Failed to tessellate OCC geometry due to "{e}"')

    # get vertices and normals
    vertices_position = tess.GetVerticesPositionAsTuple()
    number_of_triangles = tess.ObjGetTriangleCount()
    number_of_vertices = len(vertices_position)

    # number of vertices should be a multiple of 3
    if number_of_vertices % 3 != 0:
        raise AssertionError("Wrong number of vertices")
    if number_of_triangles * 9 != number_of_vertices:
        raise AssertionError("Wrong number of triangles")

    # then we build the vertex and faces collections as numpy ndarrays
    np_vertices = np.array(vertices_position, dtype="float32")
    np_normals = np.array(tess.GetNormalsAsTuple(), dtype="float32")
    np_vertices, np_normals = _drop_runaway_triangles(shape, np_vertices, np_normals)
    np_faces = np.arange(np_vertices.size // 3, dtype="uint32")
    edge_points = None
    if edges:
        edge_points = [
            np.array([tess.GetEdgeVertex(i, j) for j in range(tess.ObjEdgeGetVertexCount(i))], dtype="float32")
            for i in range(tess.ObjGetEdgeCount())
        ]

    return TriangleMesh(np_vertices, np_faces, edge_points, np_normals)
