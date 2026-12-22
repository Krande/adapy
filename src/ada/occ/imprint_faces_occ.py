"""OCC General-Fuse imprint of beam axes onto plate faces (the OCC backend's home for it).

Relocated out of ``ada.cadit.sat.write.imprint_faces`` so the OpenCASCADE dependency lives
under ``ada.occ`` (the OCC boundary). ``CadBackend.imprint_advanced_faces`` calls this; the SAT
writer reaches it through the backend, never importing OCC directly. See the caller module's
docstring for WHY the pre-split matters (Genie ACIS 21013 relink on un-imprinted curved plates).

Returns plain, backend-neutral data — ``ada.geom`` sub-faces + ``(start, end)`` endpoint pairs —
so nothing OCC crosses back to ``ada.cadit``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ada.geom import Point
    from ada.geom.surfaces import AdvancedFace


def imprint_advanced_faces_occ(
    advanced_faces: "list[AdvancedFace]",
    imprint_curves: "list[list[tuple[float, float, float]]]",
    tolerance: float = 1e-6,
) -> "tuple[list[list[AdvancedFace] | None], list[list[tuple[Point, Point]]]]":
    """Split each face in ``advanced_faces`` along the beams touching it and report both the
    sub-faces and the edges each beam became.

    Returns ``(sub_faces, beam_edges)``:
    * ``sub_faces[i]`` = the list of ``ada.geom`` sub-faces plate ``i`` became, or ``None`` when it
      was not imprinted (no beam touched it, or the fuse/conversion failed) — author it monolithically.
    * ``beam_edges[j]`` = ``(start, end)`` endpoint pairs of the face-bounding edges beam ``j`` became.
    """
    from ada.cad.curved_imprint import imprint_faces

    return imprint_faces(advanced_faces, imprint_curves, tolerance, lambda face, c: _split_face(face, c, tolerance))


def _split_face(advanced_face, polylines, tolerance: float) -> tuple[list, list]:
    from OCC.Core.BOPAlgo import BOPAlgo_Builder
    from OCC.Core.BRep import BRep_Tool
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeEdge
    from OCC.Core.BRepCheck import BRepCheck_Analyzer
    from OCC.Core.gp import gp_Pnt
    from OCC.Core.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_REVERSED
    from OCC.Core.TopExp import topexp
    from OCC.Core.TopoDS import topods
    from OCC.Core.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    from OCC.Extend.TopologyUtils import TopologyExplorer

    from ada import Point
    from ada.cad.curved_imprint import UnmappedFace, check_built
    from ada.occ.geom.surfaces import make_face_from_geom
    from ada.occ.step.geom.surfaces import occ_face_to_ada_face

    try:
        occ_face = make_face_from_geom(advanced_face)
    except Exception as e:  # noqa: BLE001 - one face the kernel cannot build stays whole
        raise UnmappedFace(f"the face did not build: {e}") from e
    # make_face_from_geom heals invalid faces at source now; a face still
    # BRepCheck-invalid here would hard-segfault the General Fuse, so skip it.
    if not BRepCheck_Analyzer(occ_face).IsValid():
        raise UnmappedFace("the face is invalid")
    corners = [BRep_Tool.Pnt(v) for v in TopologyExplorer(occ_face).vertices()]
    check_built(advanced_face, [(p.X(), p.Y(), p.Z()) for p in corners])

    cutters = []
    for pts in polylines:
        ends = [gp_Pnt(*(float(c) for c in p)) for p in pts]
        pairs = [(a, b) for a, b in zip(ends, ends[1:]) if a.Distance(b) > max(tolerance, 1e-12)]
        cutters.append([BRepBuilderAPI_MakeEdge(a, b).Edge() for a, b in pairs])
    if not any(cutters):
        return [], []

    builder = BOPAlgo_Builder()
    builder.AddArgument(occ_face)
    for edge in (e for seg in cutters for e in seg):
        builder.AddArgument(edge)
    if tolerance > 0:
        builder.SetFuzzyValue(tolerance)
    builder.Perform()
    if builder.HasErrors():
        raise UnmappedFace("the fuse failed")

    pieces = []
    subs = [topods.Face(s) for s in builder.Modified(occ_face) or []]
    if len(subs) < 2:
        return [], []
    for sub in subs:
        if not BRepCheck_Analyzer(sub).IsValid():
            raise UnmappedFace("the split gave an invalid face")
        if any(BRep_Tool.IsClosed(e, sub) for e in TopologyExplorer(sub).edges()):
            raise UnmappedFace("a seam edge")
        try:
            piece = occ_face_to_ada_face(sub)
        except Exception as e:  # noqa: BLE001 - one piece that cannot be converted leaves its plate whole
            raise UnmappedFace(f"a piece did not convert: {e}") from e
        if piece is None:
            raise UnmappedFace("a piece did not convert")
        piece.same_sense = sub.Orientation() != TopAbs_REVERSED
        pieces.append(piece)

    # The edges each cutter became, from the fuse's history: those in a face of the result.
    edge_faces = TopTools_IndexedDataMapOfShapeListOfShape()
    topexp.MapShapesAndAncestors(builder.Shape(), TopAbs_EDGE, TopAbs_FACE, edge_faces)
    edges: list = []
    for seg in cutters:
        found: dict = {}
        for cutter in seg:
            for shape in list(builder.Modified(cutter) or []) or [cutter]:
                if not (edge_faces.Contains(shape) and edge_faces.FindFromKey(shape).Size() > 0):
                    continue
                edge = topods.Edge(shape)
                p = [BRep_Tool.Pnt(v(edge, True)) for v in (topexp.FirstVertex, topexp.LastVertex)]
                ends = tuple((q.X(), q.Y(), q.Z()) for q in p)
                found.setdefault(tuple(round(c, 6) for q in ends for c in q), tuple(Point(*q) for q in ends))
        edges.append(list(found.values()))
    return pieces, edges
