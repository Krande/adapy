"""The shared topology of a set of cells (solids), for the ``ada.topo@1`` topology GLB.

OCC side of :meth:`ada.occ.backend.OccBackend.cells_topology`. The cells are expected to come
out of one boolean (``BOPAlgo_MakerVolume``, ``BOPAlgo_CellsBuilder``, ``BRepAlgoAPI_Splitter``),
so a face between two cells is ONE ``TopoDS_Face`` shared by both solids. Faces, edges and vertices
are numbered once over the compound of all cells (``TopTools_IndexedMapOfShape``, which matches
``IsSame`` and ignores orientation): that is what gives an internal face the same id from either
side.

Returns plain data only (lists, floats, numpy arrays), so the GLB assembly in
:mod:`ada.cadit.topo_glb` never imports OCC.
"""

from __future__ import annotations

import math
from typing import Any


def cells_topology(
    cells: list,
    linear_deflection: float = 0.0,
    angular_deflection: float = 0.5,
) -> dict[str, Any]:
    """Tessellate ``cells`` once and describe their shared topology.

    Returns ``{"cells", "faces", "edges", "vertices"}``:

    * ``cells[i]``: ``{"volume", "centroid", "point", "faces": [(face_id, positions)]}``, where
      ``positions`` is a float32 xyz triangle soup wound outwards for THIS cell (an internal face
      is wound one way in one cell and the other way in its neighbour);
    * ``faces[f]``: ``{"id", "cells", "surface", "area", "centroid", "point", "normal", "edges"}``;
      ``normal`` is the outward normal seen from ``cells[0]`` for a planar face, else None;
    * ``edges[e]``: ``{"id", "faces", "length", "mid", "curve", "verts", "polyline"}``, the
      polyline an ``(n, 3)`` float32 array;
    * ``vertices[v]``: ``{"id", "p"}``.

    Ids are dense and 0-based in each table.
    """
    import numpy as np
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRep import BRep_Builder, BRep_Tool
    from OCC.Core.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
    from OCC.Core.BRepBndLib import brepbndlib
    from OCC.Core.BRepClass3d import BRepClass3d_SolidClassifier
    from OCC.Core.BRepGProp import brepgprop
    from OCC.Core.BRepMesh import BRepMesh_IncrementalMesh
    from OCC.Core.GCPnts import GCPnts_AbscissaPoint, GCPnts_QuasiUniformDeflection
    from OCC.Core.GeomAbs import (
        GeomAbs_BSplineCurve,
        GeomAbs_Circle,
        GeomAbs_Cone,
        GeomAbs_Cylinder,
        GeomAbs_Line,
        GeomAbs_Plane,
        GeomAbs_Sphere,
        GeomAbs_Torus,
    )
    from OCC.Core.gp import gp_Pnt
    from OCC.Core.GProp import GProp_GProps
    from OCC.Core.TopAbs import (
        TopAbs_EDGE,
        TopAbs_FACE,
        TopAbs_IN,
        TopAbs_REVERSED,
        TopAbs_VERTEX,
    )
    from OCC.Core.TopExp import TopExp_Explorer, topexp
    from OCC.Core.TopLoc import TopLoc_Location
    from OCC.Core.TopoDS import TopoDS_Compound, topods
    from OCC.Core.TopTools import (
        TopTools_IndexedDataMapOfShapeListOfShape,
        TopTools_IndexedMapOfShape,
    )

    root = TopoDS_Compound()
    builder = BRep_Builder()
    builder.MakeCompound(root)
    for c in cells:
        builder.Add(root, c)

    box = Bnd_Box()
    brepbndlib.Add(root, box, True)
    diag = 0.0
    if not box.IsVoid():
        x0, y0, z0, x1, y1, z1 = box.Get()
        diag = math.dist((x0, y0, z0), (x1, y1, z1))
    if linear_deflection <= 0:
        linear_deflection = max(diag * 5e-4, 1e-6) if diag > 0 else 0.01
    BRepMesh_IncrementalMesh(root, linear_deflection, False, angular_deflection, True)

    face_map = TopTools_IndexedMapOfShape()
    topexp.MapShapes(root, TopAbs_FACE, face_map)
    edge_map = TopTools_IndexedMapOfShape()
    topexp.MapShapes(root, TopAbs_EDGE, edge_map)
    vert_map = TopTools_IndexedMapOfShape()
    topexp.MapShapes(root, TopAbs_VERTEX, vert_map)
    edge_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndAncestors(root, TopAbs_EDGE, TopAbs_FACE, edge_faces)

    def _xyz(p) -> list[float]:
        return [float(p.X()), float(p.Y()), float(p.Z())]

    # --- per-face tessellation, once, in the face's own (forward) orientation -----------------
    face_tris: dict[int, np.ndarray] = {}
    for fi in range(1, face_map.Size() + 1):
        face = topods.Face(face_map.FindKey(fi))
        loc = TopLoc_Location()
        tri = BRep_Tool.Triangulation(face, loc)
        if tri is None:
            face_tris[fi - 1] = np.empty((0, 3), dtype="float32")
            continue
        trsf = loc.Transformation()
        nodes = np.array([_xyz(tri.Node(i).Transformed(trsf)) for i in range(1, tri.NbNodes() + 1)], dtype="float64")
        idx = np.array([tri.Triangle(i).Get() for i in range(1, tri.NbTriangles() + 1)], dtype="int64") - 1
        face_tris[fi - 1] = nodes[idx.reshape(-1)].astype("float32")  # (3*ntri, 3) soup, forward winding

    # --- cells: which faces, and how each is wound in that cell --------------------------------
    face_cells: dict[int, list[int]] = {}
    face_first_reversed: dict[int, bool] = {}
    cell_rows: list[dict] = []
    for ci, cell in enumerate(cells):
        props = GProp_GProps()
        brepgprop.VolumeProperties(cell, props)
        com = props.CentreOfMass()
        centroid = _xyz(com)
        cell_faces: list[tuple[int, np.ndarray]] = []
        seen: set[int] = set()
        exp = TopExp_Explorer(cell, TopAbs_FACE)
        while exp.More():
            f = exp.Current()
            fid = face_map.FindIndex(f) - 1
            exp.Next()
            if fid < 0 or fid in seen:
                continue
            seen.add(fid)
            rev = f.Orientation() == TopAbs_REVERSED
            soup = face_tris[fid]
            if rev and soup.size:
                soup = soup.reshape(-1, 3, 3)[:, ::-1, :].reshape(-1, 3)
            cell_faces.append((fid, np.ascontiguousarray(soup, dtype="float32").reshape(-1)))
            face_cells.setdefault(fid, []).append(ci)
            face_first_reversed.setdefault(fid, rev)
        cell_rows.append(
            {
                "volume": float(props.Mass()),
                "centroid": centroid,
                "point": _inside_point(cell, centroid, cell_faces, BRepClass3d_SolidClassifier, gp_Pnt, TopAbs_IN),
                "faces": cell_faces,
            }
        )

    # --- faces ----------------------------------------------------------------------------------
    face_rows: list[dict] = []
    face_edges: dict[int, list[int]] = {}
    for fi in range(face_map.Size()):
        face = topods.Face(face_map.FindKey(fi + 1))
        exp = TopExp_Explorer(face, TopAbs_EDGE)
        eids: list[int] = []
        while exp.More():
            ei = edge_map.FindIndex(exp.Current()) - 1
            if ei >= 0 and ei not in eids:
                eids.append(ei)
            exp.Next()
        face_edges[fi] = eids

        props = GProp_GProps()
        brepgprop.SurfaceProperties(face, props)
        surf = BRepAdaptor_Surface(face, True)
        stype = surf.GetType()
        surface = {
            GeomAbs_Plane: "plane",
            GeomAbs_Cylinder: "cylinder",
            GeomAbs_Cone: "cone",
            GeomAbs_Sphere: "sphere",
            GeomAbs_Torus: "torus",
        }.get(stype, "other")
        normal = None
        if stype == GeomAbs_Plane:
            pln = surf.Plane()
            d = pln.Axis().Direction()
            n = [float(d.X()), float(d.Y()), float(d.Z())]
            if not pln.Position().Direct():
                n = [-v for v in n]
            # Outward from the first cell: the surface normal holds for a FORWARD face; flip it
            # when the face sits reversed in that cell.
            if face_first_reversed.get(fi, False):
                n = [-v for v in n]
            normal = n
        soup = face_tris[fi]
        point = _face_interior_point(soup) if soup.size else _xyz(props.CentreOfMass())
        owners = face_cells.get(fi, [])
        face_rows.append(
            {
                "id": fi,
                "cells": owners,
                "kind": "internal" if len(owners) > 1 else "boundary",
                "surface": surface,
                "area": float(props.Mass()),
                "centroid": _xyz(props.CentreOfMass()),
                "point": point,
                "normal": normal,
                "edges": eids,
            }
        )

    # --- edges ----------------------------------------------------------------------------------
    edge_rows: list[dict] = []
    for ei in range(edge_map.Size()):
        edge = topods.Edge(edge_map.FindKey(ei + 1))
        faces_of = []
        if edge_faces.Contains(edge):
            it = edge_faces.FindFromKey(edge)
            for f in it:
                fid = face_map.FindIndex(f) - 1
                if fid >= 0 and fid not in faces_of:
                    faces_of.append(fid)
        verts = []
        vexp = TopExp_Explorer(edge, TopAbs_VERTEX)
        while vexp.More():
            vi = vert_map.FindIndex(vexp.Current()) - 1
            if vi >= 0 and vi not in verts:
                verts.append(vi)
            vexp.Next()
        if BRep_Tool.Degenerated(edge):
            edge_rows.append(
                {
                    "id": ei,
                    "faces": faces_of,
                    "length": 0.0,
                    "mid": None,
                    "curve": "degenerate",
                    "verts": verts,
                    "polyline": np.empty((0, 3), dtype="float32"),
                }
            )
            continue
        curve = BRepAdaptor_Curve(edge)
        ctype = curve.GetType()
        kind = {GeomAbs_Line: "line", GeomAbs_Circle: "circle", GeomAbs_BSplineCurve: "bspline"}.get(ctype, "other")
        u0, u1 = curve.FirstParameter(), curve.LastParameter()
        # pythonocc renamed the static `Length_s` to `Length` (7.7+).
        length_of = getattr(GCPnts_AbscissaPoint, "Length_s", None) or GCPnts_AbscissaPoint.Length
        length = float(length_of(curve))
        if ctype == GeomAbs_Line:
            pts = [_xyz(curve.Value(u0)), _xyz(curve.Value(u1))]
        else:
            disc = GCPnts_QuasiUniformDeflection(curve, linear_deflection)
            if disc.IsDone() and disc.NbPoints() >= 2:
                pts = [_xyz(disc.Value(i)) for i in range(1, disc.NbPoints() + 1)]
            else:
                pts = [_xyz(curve.Value(u0 + (u1 - u0) * t / 8)) for t in range(9)]
        # The midpoint by arc length: the edge's locator.
        mid_u = GCPnts_AbscissaPoint(curve, length / 2.0, u0).Parameter() if length > 0 else (u0 + u1) / 2
        edge_rows.append(
            {
                "id": ei,
                "faces": faces_of,
                "length": length,
                "mid": _xyz(curve.Value(mid_u)),
                "curve": kind,
                "verts": verts,
                "polyline": np.asarray(pts, dtype="float32"),
            }
        )

    vert_rows = [
        {"id": vi, "p": _xyz(BRep_Tool.Pnt(topods.Vertex(vert_map.FindKey(vi + 1))))} for vi in range(vert_map.Size())
    ]

    return {"cells": cell_rows, "faces": face_rows, "edges": edge_rows, "vertices": vert_rows}


def _face_interior_point(soup) -> list[float]:
    """The centroid of the face's largest triangle: always ON the face, unlike the face's
    centroid (which may fall in a hole or outside an L-shaped face)."""
    import numpy as np

    tri = soup.reshape(-1, 3, 3).astype("float64")
    area = np.linalg.norm(np.cross(tri[:, 1] - tri[:, 0], tri[:, 2] - tri[:, 0]), axis=1)
    k = int(np.argmax(area))
    return [float(v) for v in tri[k].mean(axis=0)]


def _inside_point(cell, centroid, cell_faces, classifier_cls, pnt_cls, in_state) -> list[float]:
    """A point strictly inside ``cell``: its centroid when that is inside (a convex cell), else
    the first of the points halfway between the centroid and a face's interior point that is."""
    candidates = [centroid]
    for _fid, soup in cell_faces:
        if soup.size:
            p = _face_interior_point(soup)
            candidates.append([(a + b) / 2.0 for a, b in zip(centroid, p)])
    for c in candidates:
        clf = classifier_cls(cell, pnt_cls(*c), 1e-9)
        if clf.State() == in_state:
            return [float(v) for v in c]
    return [float(v) for v in centroid]
