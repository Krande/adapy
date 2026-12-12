"""Direct surface-intersection face-plane replacement for the pythonocc backend.

Replaces one or more planar faces of a solid onto exact target planes and re-intersects every
incident edge and vertex (including curved neighbours such as cylinders/holes), preserving exact
topology, wire structure, and face order without ``BRepOffsetAPI_DraftAngle``.
"""

from __future__ import annotations

import math

import numpy as np


def _downcast(cls, obj):
    if obj is None:
        return None
    try:
        return cls.DownCast(obj)
    except (TypeError, RuntimeError):
        return None


def _project_point_on_curve(curve, pnt, ref: float | None = None) -> tuple[float, float]:
    from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnCurve

    pr = GeomAPI_ProjectPointOnCurve(pnt, curve)
    best_u = 0.0 if ref is None else ref
    best_d = 1e300
    best_du = 1e300
    for i in range(1, pr.NbPoints() + 1):
        d = float(pr.Distance(i))
        u = float(pr.Parameter(i))
        du = 0.0 if ref is None else abs(u - ref)
        if d < best_d - 1e-9 or (d < best_d + 1e-9 and du < best_du):
            best_d = d
            best_du = du
            best_u = u
    return best_u, best_d


def _param_near(curve, pnt, ref: float, limit: float) -> float:
    u, d = _project_point_on_curve(curve, pnt, ref)
    if d > limit:
        raise ValueError(f"replace_face_plane: vertex lies {d:.3e} off re-intersected edge")
    if curve.IsPeriodic():
        per = float(curve.Period())
        u += per * round((ref - u) / per)
    return u


def _surface_dist(surf, pnt) -> float:
    from OCC.Core.GeomAPI import GeomAPI_ProjectPointOnSurf

    pr = GeomAPI_ProjectPointOnSurf(pnt, surf)
    if not pr.IsDone() or pr.NbPoints() == 0:
        return 1e300
    return float(pr.LowerDistance())


def _aligned_plane(old_pln, origin, normal):
    from OCC.Core.Geom import Geom_Plane
    from OCC.Core.gp import gp_Ax3, gp_Dir, gp_Pln, gp_Pnt

    o_old = old_pln.Location()
    n_old = old_pln.Axis().Direction()
    n_old_v = np.array([n_old.X(), n_old.Y(), n_old.Z()], float)
    n_new = np.asarray(normal, float)
    n_norm = float(np.linalg.norm(n_new))
    if n_norm < 1e-12:
        raise ValueError("replace_face_plane: zero plane normal")
    n_new = n_new / n_norm
    if float(n_new @ n_old_v) < 0.0:
        n_new = -n_new
    o_new = np.asarray(origin, float)
    # Keep the plane origin close to the old face location so UV coordinates stay well-conditioned.
    p_old = np.array([o_old.X(), o_old.Y(), o_old.Z()], float)
    p_proj = p_old + float((o_new - p_old) @ n_new) * n_new
    x_old = old_pln.XAxis().Direction()
    x_v = np.array([x_old.X(), x_old.Y(), x_old.Z()], float)
    x_v = x_v - float(x_v @ n_new) * n_new
    if float(np.linalg.norm(x_v)) > 1e-6:
        x_v /= float(np.linalg.norm(x_v))
        ax3 = gp_Ax3(gp_Pnt(*p_proj), gp_Dir(*n_new), gp_Dir(*x_v))
        pln = gp_Pln(ax3)
    else:
        pln = gp_Pln(gp_Pnt(*p_proj), gp_Dir(*n_new))
    return pln, Geom_Plane(pln), n_new, float(o_new @ n_new)


def _intersect_surfaces(s1, s2, old_curve, f0: float, l0: float, is_closed: bool, tol: float, limit: float):
    from OCC.Core.Geom import Geom_Plane, Geom_TrimmedCurve
    from OCC.Core.GeomAPI import GeomAPI_IntSS
    from OCC.Core.GeomProjLib import geomprojlib
    from OCC.Core.gp import gp_Pnt, gp_Vec

    pa = old_curve.Value(f0)
    pm = old_curve.Value(0.5 * (f0 + l0))
    pb = old_curve.Value(l0)

    pl1 = _downcast(Geom_Plane, s1)
    pl2 = _downcast(Geom_Plane, s2)
    best = None
    bd = 1e300

    if (
        pl1 is not None
        and pl2 is not None
        and pl1.Pln().Axis().Direction().IsParallel(pl2.Pln().Axis().Direction(), 1e-12)
    ):
        if pl1.Pln().Distance(pl2.Pln().Location()) > max(tol, 1e-6):
            raise ValueError("replace_face_plane: edge joins two parallel, distinct planes")
        best = geomprojlib.ProjectOnPlane(old_curve, pl1, pl1.Pln().Axis().Direction(), True)
        bd = 0.0
    else:
        ss = GeomAPI_IntSS(s1, s2, max(tol, 1e-7))
        if not ss.IsDone() or ss.NbLines() == 0:
            raise ValueError("replace_face_plane: moved face and neighbour surfaces do not intersect")
        for i in range(1, ss.NbLines() + 1):
            c = ss.Line(i)
            d_max = 0.0
            for pt in (pa, pm, pb):
                _, dd = _project_point_on_curve(c, pt)
                if dd > d_max:
                    d_max = dd
            if d_max < bd:
                bd = d_max
                best = c

    if best is None or bd > limit:
        raise ValueError("replace_face_plane: no intersection near old edge (tangent neighbour?)")

    tr = _downcast(Geom_TrimmedCurve, best)
    if tr is not None and tr.BasisCurve().IsPeriodic():
        best = tr.BasisCurve()

    # Match the curve sense to the original edge curve.
    q1, t_old = gp_Pnt(), gp_Vec()
    q2, t_new = gp_Pnt(), gp_Vec()
    old_curve.D1(0.5 * (f0 + l0), q1, t_old)
    um, _ = _project_point_on_curve(best, pm)
    best.D1(um, q2, t_new)
    if t_old.Dot(t_new) < 0.0:
        best = best.Reversed()

    ref0, _ = _project_point_on_curve(best, pa)
    ref1, _ = _project_point_on_curve(best, pb, ref0)
    if best.IsPeriodic():
        per = float(best.Period())
        if is_closed:
            ref1 = ref0 + per
        else:
            while ref1 <= ref0 + 1e-12:
                ref1 += per
    return best, ref0, ref1


def replace_face_planes_occ(backend, shape, planes: list, tolerance: float = 1e-7):
    """Move one or more planar faces of ``shape`` onto target planes simultaneously.

    ``planes`` is a sequence of ``(face_index, (origin, normal))`` pairs indexing into
    ``backend.faces(shape)``. Raises ``ValueError`` if any face is non-planar, any neighbour is
    tangent, or the rebuilt solid fails validity/plane/face-count checks.
    """
    from OCC.Core.BRep import BRep_Builder, BRep_Tool
    from OCC.Core.BRepBuilderAPI import (
        BRepBuilderAPI_Copy,
        BRepBuilderAPI_MakeEdge,
        BRepBuilderAPI_MakeFace,
        BRepBuilderAPI_MakeSolid,
        BRepBuilderAPI_MakeVertex,
        BRepBuilderAPI_MakeWire,
    )
    from OCC.Core.BRepCheck import BRepCheck_Analyzer
    from OCC.Core.BRepLib import breplib
    from OCC.Core.BRepTools import BRepTools_WireExplorer, breptools
    from OCC.Core.Geom import Geom_Plane
    from OCC.Core.GeomAPI import GeomAPI_IntCS
    from OCC.Core.gp import gp_Pnt
    from OCC.Core.ShapeFix import ShapeFix_Face
    from OCC.Core.TopAbs import (
        TopAbs_EDGE,
        TopAbs_FACE,
        TopAbs_FORWARD,
        TopAbs_REVERSED,
        TopAbs_VERTEX,
        TopAbs_WIRE,
    )
    from OCC.Core.TopExp import TopExp_Explorer, topexp
    from OCC.Core.TopoDS import TopoDS_Shell, topods
    from OCC.Core.TopTools import (
        TopTools_IndexedDataMapOfShapeListOfShape,
        TopTools_IndexedMapOfShape,
    )

    if not planes:
        return BRepBuilderAPI_Copy(shape, True).Shape()

    orig_faces = [topods.Face(f) for f in backend.faces(shape)]
    n_faces = len(orig_faces)
    if n_faces == 0:
        raise ValueError("replace_face_plane: shape has no faces")

    # Map every sub-shape to a deterministic 1-based integer id.
    v_map = TopTools_IndexedMapOfShape()
    e_map = TopTools_IndexedMapOfShape()
    topexp.MapShapes(shape, TopAbs_VERTEX, v_map)
    topexp.MapShapes(shape, TopAbs_EDGE, e_map)

    e2f = TopTools_IndexedDataMapOfShapeListOfShape()
    v2f = TopTools_IndexedDataMapOfShapeListOfShape()
    v2e = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndUniqueAncestors(shape, TopAbs_EDGE, TopAbs_FACE, e2f)
    topexp.MapShapesAndUniqueAncestors(shape, TopAbs_VERTEX, TopAbs_FACE, v2f)
    topexp.MapShapesAndUniqueAncestors(shape, TopAbs_VERTEX, TopAbs_EDGE, v2e)

    def _face_idx(f_sh) -> int:
        for i, of in enumerate(orig_faces):
            if of.IsSame(f_sh):
                return i
        raise ValueError("replace_face_plane: face not found in shape")

    # Deduplicate moves by face index and validate each target plane.
    moved_planes: dict[int, tuple] = {}
    reach = 0.0
    max_ang = 0.0
    for fi, pl_arg in planes:
        if not (0 <= int(fi) < n_faces):
            raise ValueError(f"replace_face_plane: face index {fi} out of range (0..{n_faces - 1})")
        fi = int(fi)
        old_s = BRep_Tool.Surface(orig_faces[fi])
        old_pl = _downcast(Geom_Plane, old_s)
        if old_pl is None:
            raise ValueError(f"replace_face_plane: face {fi} is not planar")
        origin, normal = pl_arg
        pln, gpln, n_new, d_new = _aligned_plane(old_pl.Pln(), origin, normal)
        moved_planes[fi] = (pln, gpln, n_new, d_new)
        old_n = old_pl.Pln().Axis().Direction()
        old_nv = np.array([old_n.X(), old_n.Y(), old_n.Z()], float)
        max_ang = max(max_ang, float(math.acos(min(1.0, abs(float(old_nv @ n_new))))))
        vx = TopExp_Explorer(orig_faces[fi], TopAbs_VERTEX)
        while vx.More():
            pt = BRep_Tool.Pnt(topods.Vertex(vx.Current()))
            reach = max(reach, float(pln.Distance(pt)))
            vx.Next()

    if reach <= 1e-12 and max_ang <= 1e-12:
        return BRepBuilderAPI_Copy(shape, True).Shape()

    tol = float(tolerance)
    limit = 4.0 * reach + 100.0 * max(tol, 1e-6)

    def _surface(fi: int):
        if fi in moved_planes:
            return moved_planes[fi][1]
        return BRep_Tool.Surface(orig_faces[fi])

    def _list_shapes(imap, key):
        idx = imap.FindIndex(key)
        if idx == 0:
            return []
        lst = imap.FindFromIndex(idx)
        return list(lst)

    # 1. Re-intersect every edge touching at least one moved face.
    edge_data: dict[int, dict] = {}
    for ei in range(1, e_map.Extent() + 1):
        e = topods.Edge(e_map.FindKey(ei))
        ef_list = [_face_idx(f) for f in _list_shapes(e2f, e)]
        touches_moved = any(fi in moved_planes for fi in ef_list)
        ef_fwd = topods.Edge(e.Oriented(TopAbs_FORWARD))
        v0 = topexp.FirstVertex(ef_fwd, False)
        v1 = topexp.LastVertex(ef_fwd, False)
        iv0 = v_map.FindIndex(v0)
        iv1 = v_map.FindIndex(v1)
        is_closed = iv0 == iv1
        degen = bool(BRep_Tool.Degenerated(e))
        if degen:
            if touches_moved:
                raise ValueError("replace_face_plane: degenerated edge lies on a moved face")
            edge_data[ei] = {"changed": False, "degen": True, "iv0": iv0, "iv1": iv1, "faces": ef_list}
            continue
        old_c, f0, l0 = BRep_Tool.Curve(e)
        if old_c is None:
            if touches_moved:
                raise ValueError("replace_face_plane: edge on a moved face has no 3D curve")
            edge_data[ei] = {"changed": False, "degen": True, "iv0": iv0, "iv1": iv1, "faces": ef_list}
            continue
        if touches_moved:
            if len(ef_list) != 2:
                raise ValueError("replace_face_plane: edge on a moved face does not have exactly two faces")
            if any(BRep_Tool.IsClosed(e, orig_faces[fi]) for fi in ef_list):
                raise ValueError("replace_face_plane: seam edge on a moved face cannot be re-intersected")
            s1, s2 = _surface(ef_list[0]), _surface(ef_list[1])
            new_c, ref0, ref1 = _intersect_surfaces(s1, s2, old_c, float(f0), float(l0), is_closed, tol, limit)
            edge_data[ei] = {
                "changed": True,
                "degen": False,
                "curve": new_c,
                "ref0": ref0,
                "ref1": ref1,
                "iv0": iv0,
                "iv1": iv1,
                "is_closed": is_closed,
                "faces": ef_list,
            }
        else:
            edge_data[ei] = {
                "changed": False,
                "degen": False,
                "curve": old_c,
                "ref0": float(f0),
                "ref1": float(l0),
                "iv0": iv0,
                "iv1": iv1,
                "is_closed": is_closed,
                "faces": ef_list,
            }

    # 2. Solve new positions for vertices touching at least one moved face.
    new_vtx: dict[int, tuple] = {}  # iv -> (changed, gp_Pnt, TopoDS_Vertex)
    for iv in range(1, v_map.Extent() + 1):
        v = topods.Vertex(v_map.FindKey(iv))
        p0 = BRep_Tool.Pnt(v)
        p0_arr = np.array([p0.X(), p0.Y(), p0.Z()], float)
        vf_list = [_face_idx(f) for f in _list_shapes(v2f, v)]
        if not any(fi in moved_planes for fi in vf_list):
            new_vtx[iv] = (False, p0, v)
            continue

        # Fast exact solve when every incident face is planar.
        all_planar = True
        rows, rhs = [], []
        for fi in vf_list:
            pl = _downcast(Geom_Plane, _surface(fi))
            if pl is None:
                all_planar = False
                break
            nd = pl.Pln().Axis().Direction()
            nv = np.array([nd.X(), nd.Y(), nd.Z()], float)
            loc = pl.Pln().Location()
            lv = np.array([loc.X(), loc.Y(), loc.Z()], float)
            rows.append(nv)
            rhs.append(float(nv @ (lv - p0_arr)))

        best_p = None
        if all_planar and len(rows) >= 3:
            A = np.asarray(rows, float)
            b = np.asarray(rhs, float)
            delta = np.linalg.lstsq(A, b, rcond=None)[0]
            if float(np.max(np.abs(A @ delta - b))) <= max(10.0 * tol, 1e-6) and float(np.linalg.norm(delta)) <= limit:
                best_p = gp_Pnt(*(p0_arr + delta))

        if best_p is None:
            # General curved/mixed vertex: intersect an incident edge curve with another incident face surface.
            ve_list = [e_map.FindIndex(es) for es in _list_shapes(v2e, v)]
            bd = 1e300
            for ei in ve_list:
                ed = edge_data[ei]
                if ed["degen"]:
                    continue
                ef_set = set(ed["faces"])
                for fi in vf_list:
                    if fi in ef_set:
                        continue
                    try:
                        cs = GeomAPI_IntCS(ed["curve"], _surface(fi))
                    except Exception:  # noqa: BLE001
                        continue
                    if not cs.IsDone():
                        continue
                    for ip in range(1, cs.NbPoints() + 1):
                        cand = cs.Point(ip)
                        d0 = float(cand.Distance(p0))
                        if d0 > limit:
                            continue
                        # Ensure candidate lies on every incident face surface.
                        max_sd = max(_surface_dist(_surface(fj), cand) for fj in vf_list)
                        if max_sd > max(50.0 * tol, 1e-5):
                            continue
                        if d0 < bd:
                            bd = d0
                            best_p = cand
            if best_p is None:
                # Special case: 2-face closed edge vertex (e.g. a hole seam vertex where an arc closes on a cylinder).
                ve_list = [e_map.FindIndex(es) for es in _list_shapes(v2e, v)]
                for ei in ve_list:
                    ed = edge_data[ei]
                    if ed["changed"] and not ed["degen"]:
                        u_proj, d_proj = _project_point_on_curve(ed["curve"], p0)
                        if d_proj <= limit:
                            cand = ed["curve"].Value(u_proj)
                            max_sd = max(_surface_dist(_surface(fj), cand) for fj in vf_list)
                            if max_sd <= max(50.0 * tol, 1e-5):
                                best_p = cand
                                break
        if best_p is None:
            raise ValueError("replace_face_plane: cannot locate moved vertex on re-intersected surfaces")
        v_new = BRepBuilderAPI_MakeVertex(best_p).Vertex()
        new_vtx[iv] = (True, best_p, v_new)

    # 3. Rebuild every affected edge (sharing the exact new vertex instances).
    new_edges: dict[int, object] = {}
    for ei in range(1, e_map.Extent() + 1):
        orig_e = topods.Edge(e_map.FindKey(ei))
        ed = edge_data[ei]
        iv0, iv1 = ed["iv0"], ed["iv1"]
        v0_chg, p0_new, v0_new = new_vtx[iv0]
        v1_chg, p1_new, v1_new = new_vtx[iv1]
        if not ed["changed"] and not v0_chg and not v1_chg:
            new_edges[ei] = orig_e
            continue
        if ed["degen"]:
            new_edges[ei] = orig_e
            continue
        curve = ed["curve"]
        if ed["is_closed"]:
            u0 = _param_near(curve, p0_new, ed["ref0"], limit)
            if curve.IsPeriodic():
                u1 = u0 + float(curve.Period())
            else:
                u1 = _param_near(curve, p1_new, ed["ref1"], limit)
            mk_e = BRepBuilderAPI_MakeEdge(curve, v0_new, v0_new, u0, u1)
        else:
            u0 = _param_near(curve, p0_new, ed["ref0"], limit)
            u1 = _param_near(curve, p1_new, ed["ref1"], limit)
            if curve.IsPeriodic():
                per = float(curve.Period())
                while u1 <= u0 + 1e-12:
                    u1 += per
            if u1 <= u0 + 1e-12:
                raise ValueError("replace_face_plane: degenerate edge parameter range after rebuild")
            mk_e = BRepBuilderAPI_MakeEdge(curve, v0_new, v1_new, u0, u1)
        if not mk_e.IsDone():
            raise ValueError("replace_face_plane: BRepBuilderAPI_MakeEdge failed")
        new_edges[ei] = mk_e.Edge()

    # 4. Rebuild every affected face in exact original index order.
    rebuilt_faces = []
    for fi, orig_f in enumerate(orig_faces):
        f_edges = []
        ex = TopExp_Explorer(orig_f, TopAbs_EDGE)
        while ex.More():
            f_edges.append(e_map.FindIndex(ex.Current()))
            ex.Next()
        f_changed = fi in moved_planes or any(
            edge_data[ei]["changed"] or new_vtx[edge_data[ei]["iv0"]][0] or new_vtx[edge_data[ei]["iv1"]][0]
            for ei in f_edges
        )
        if not f_changed:
            rebuilt_faces.append(orig_f)
            continue

        orig_orient = orig_f.Orientation()
        f_fwd = topods.Face(orig_f.Oriented(TopAbs_FORWARD))
        outer_w = breptools.OuterWire(f_fwd)
        wires_raw = []
        wx = TopExp_Explorer(f_fwd, TopAbs_WIRE)
        while wx.More():
            w = topods.Wire(wx.Current())
            wires_raw.append((w.IsSame(outer_w), w))
            wx.Next()
        # Outer wire first.
        wires_raw.sort(key=lambda t: (0 if t[0] else 1))

        def _rebuild_wire(w):
            mk_w = BRepBuilderAPI_MakeWire()
            wexp = BRepTools_WireExplorer(w, f_fwd)
            while wexp.More():
                we = topods.Edge(wexp.Current())
                ei = e_map.FindIndex(we)
                ne = topods.Edge(new_edges[ei].Oriented(we.Orientation()))
                mk_w.Add(ne)
                wexp.Next()
            if not mk_w.IsDone():
                raise ValueError(f"replace_face_plane: failed to rebuild wire on face {fi}")
            return mk_w.Wire()

        new_wires = [_rebuild_wire(w) for _, w in wires_raw]
        surf = _surface(fi)
        if _downcast(Geom_Plane, surf) is not None:
            mk_f = BRepBuilderAPI_MakeFace(surf, new_wires[0], True)
            for hw in new_wires[1:]:
                mk_f.Add(hw)
            if not mk_f.IsDone():
                raise ValueError(f"replace_face_plane: BRepBuilderAPI_MakeFace failed on face {fi}")
            nf = mk_f.Face()
            if orig_orient == TopAbs_REVERSED:
                nf = topods.Face(nf.Reversed())
        else:
            from OCC.Core.TopoDS import TopoDS_Face

            nf = TopoDS_Face()
            BRep_Builder().MakeFace(nf, surf, max(tol, 1e-7))
            for nw in new_wires:
                BRep_Builder().Add(nf, nw)
            # Preserve seam pcurves (e.g. cylinder seam) from the original face so both U=0 and U=2pi
            # exist on the rebuilt periodic face before ShapeFix_Face validates orientations/bounds.
            seam_seen: set[int] = set()
            for _, w in wires_raw:
                wexp = BRepTools_WireExplorer(w, f_fwd)
                while wexp.More():
                    we = topods.Edge(wexp.Current())
                    ei = e_map.FindIndex(we)
                    if ei not in seam_seen and BRep_Tool.IsClosed(we, f_fwd):
                        seam_seen.add(ei)
                        c2_f, _, _ = BRep_Tool.CurveOnSurface(topods.Edge(we.Oriented(TopAbs_FORWARD)), f_fwd)
                        c2_r, _, _ = BRep_Tool.CurveOnSurface(topods.Edge(we.Oriented(TopAbs_REVERSED)), f_fwd)
                        if c2_f is not None and c2_r is not None:
                            BRep_Builder().UpdateEdge(new_edges[ei], c2_f, c2_r, nf, max(tol, 1e-7))
                    wexp.Next()
            if orig_orient == TopAbs_REVERSED:
                nf = topods.Face(nf.Reversed())
            fix = ShapeFix_Face(nf)
            fix.SetPrecision(max(tol, 1e-7))
            fix.FixMissingSeam()
            fix.FixOrientation()
            fix.Perform()
            nf = fix.Face()
        rebuilt_faces.append(nf)

    # 5. Assemble shell & solid preserving exact face order.
    builder = BRep_Builder()
    shell = TopoDS_Shell()
    builder.MakeShell(shell)
    for nf in rebuilt_faces:
        builder.Add(shell, nf)
    breplib.BuildCurves3d(shell)
    breplib.SameParameter(shell, max(tol, 1e-7), True)
    breplib.UpdateTolerances(shell, False)
    mk_s = BRepBuilderAPI_MakeSolid(shell)
    if not mk_s.IsDone():
        raise ValueError("replace_face_plane: BRepBuilderAPI_MakeSolid failed")
    solid = mk_s.Solid()
    if backend.volume(solid) < 0.0:
        solid = topods.Solid(solid.Reversed())

    # 6. Validate result: valid, closed, 1 solid, exact face count, moved faces on target planes.
    out_faces = backend.faces(solid)
    if len(out_faces) != n_faces:
        raise ValueError(f"replace_face_plane: face count changed ({n_faces} -> {len(out_faces)})")
    if not backend.shell_closed(solid) or not BRepCheck_Analyzer(solid).IsValid():
        raise ValueError("replace_face_plane: rebuilt solid failed BRepCheck or is not closed")
    for fi, (_pln, _gpln, n_new, d_new) in moved_planes.items():
        pl_out = backend.face_plane(out_faces[fi])
        if pl_out is None:
            raise ValueError(f"replace_face_plane: moved face {fi} lost planarity")
        o_out = np.asarray(pl_out[0], float)
        n_out = np.array(pl_out[1], dtype=float)
        n_out = n_out / max(float(np.linalg.norm(n_out)), 1e-12)
        if abs(abs(float(n_out @ n_new)) - 1.0) > 1e-9 or abs(float(n_new @ o_out) - d_new) > max(tol, 1e-6):
            raise ValueError(f"replace_face_plane: moved face {fi} did not land on target plane")
    return solid
