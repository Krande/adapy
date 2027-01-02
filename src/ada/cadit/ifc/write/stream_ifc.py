"""Memory-bounded ("streaming") IFC writer.

The default writer (:meth:`IfcStore.sync`) builds the whole ``ifcopenshell.file``
in memory and serialises it once at the end, so peak RSS grows ~linearly with
object count — a large FEM→IFC convert (a jacket shell mesh becomes ~100k
plates) OOM-kills the worker.

ifcopenshell's file API cannot stream: ``remove()`` is ~1 ms/entity (O(N²) for a
chunked writer) and a fresh ``from_string`` file per chunk leaks on teardown. So
the dominant per-object entities — ``Plate`` solids — are hand-authored as
STEP-physical-file (SPF) text and written straight to disk. The spatial
structure, sections, materials and all non-plate objects (beams, shapes, …) are
built once with the normal writer as a shared *preamble*; only that preamble is
ever resident.

Two plate sources are supported, both bounded:
  * **fused** (FEM→IFC): the part's shell elements are turned into plates one at
    a time during the write — the ~100k-plate concept set is never materialised.
    The converter leaves plates unbuilt (``create_objects_from_fem(skip_plates``
    ``=True)``) so this path is taken.
  * **pre-built**: a non-FEM model whose ``part.plates`` already exist (e.g. a
    parametric CAD model) streams those objects as text. Curved plates
    (``PlateCurved``) and spline-boundary flat plates stream too when adacpp's
    ``ngeom_to_ifc_body_spf`` is importable: their analytic B-rep body graphs
    are emitted as C++ SPF fragments (~µs/face) under hand-authored TYPED
    ``IfcPlate`` wrappers, replacing the ~ms/face per-entity ifcopenshell
    writer that dominated large curved-shell hulls.

Entry point: :func:`stream_assembly_to_ifc`, used by
``Assembly.to_ifc(streaming=True)``.
"""

from __future__ import annotations

import os
import pathlib
import re
from typing import TYPE_CHECKING, Callable

from ada.cadit.ifc.plan.mirrored import body_geometry, is_mirrored
from ada.config import logger
from ada.geom.mirror import mirror_item

if TYPE_CHECKING:
    from ada.api.spatial.assembly import Assembly


# ── SPF text helpers ────────────────────────────────────────────────────────
def _f(x: float) -> str:
    """Format a float the way an IFC SPF reader expects (uppercase E exponent)."""
    s = repr(float(x))
    return s.replace("e", "E") if "e" in s else s


def _p(vec) -> str:
    return "(" + ",".join(_f(v) for v in vec) + ")"


_ID_LINE = re.compile(r"^#(\d+)=")


def _ngeom_body_fragment():
    """adacpp's C++ IFC geometry-body fragment emitter (``ngeom_to_ifc_body_spf``), or None.

    When available, curved plates (and spline-boundary flat plates) stream their heavy B-rep
    body graphs at C++ speed while the TYPED product wrapper (IfcPlate + placement + style)
    stays hand-authored here — the per-entity ifcopenshell writer costs ~ms/face and dominated
    large curved-shell models."""
    from ada.cad.adacpp_caps import adacpp_caps

    if not adacpp_caps().ngeom_to_ifc_body_spf:
        return None
    import adacpp

    return adacpp.cad.ngeom_to_ifc_body_spf


class _Emitter:
    """Hand-authors the SPF lines for one Plate, allocating ids from a counter."""

    def __init__(self, start_id: int, owner_id: int, body_ctx_id: int):
        self.nid = start_id
        self.owner_id = owner_id
        self.body_ctx_id = body_ctx_id
        # (r,g,b,transparency) → (colour_id, shading_id, style_id). The colour +
        # surface-style entities are SHARED across every plate of that colour
        # (one set, referenced by many IfcStyledItems) and emitted once in the
        # trailing pass; only the per-plate IfcStyledItem is unavoidably 1:1.
        self.color_styles: dict = {}

    def _surface_style(self, key: tuple) -> int:
        """Return the shared IfcSurfaceStyle id for ``key``, reserving the 3
        shared style-entity ids on first sight (forward-referenced; emitted in
        the trailing pass)."""
        s = self.color_styles.get(key)
        if s is None:
            s = (self.nid, self.nid + 1, self.nid + 2)
            self.nid += 3
            self.color_styles[key] = s
        return s[2]

    def _curve(self, lines: list[str], curve) -> int:
        """Emit the profile curve and return its id.

        A B-spline-bearing outline is emitted analytically as an ``IfcCompositeCurve`` (line ->
        IfcPolyline, arc -> IfcTrimmedCurve, spline -> IfcBSplineCurveWithKnots) — ``IfcIndexedPolyCurve``
        can only index line/arc. Otherwise the compact ``IfcIndexedPolyCurve`` form ada's reader
        expects (with ``IfcArcIndex`` for fillets)."""
        from ada.geom.curves import BSplineCurveWithKnots

        segs = getattr(curve, "segments", None)
        if segs is not None and any(isinstance(s, BSplineCurveWithKnots) for s in segs):
            return self._composite_curve(lines, curve)

        pts, seg_idx = curve.get_unique_points_and_segment_indices()
        pts = pts.tolist() if hasattr(pts, "tolist") else pts
        ptlist = self.nid
        coords = ",".join("(" + ",".join(_f(c) for c in p) + ")" for p in pts)
        lines.append(f"#{ptlist}=IfcCartesianPointList2D(({coords}),$);")
        segs = ",".join(
            ("IfcArcIndex" if len(s) == 3 else "IfcLineIndex") + "((" + ",".join(str(int(x)) for x in s) + "))"
            for s in seg_idx
        )
        cid = ptlist + 1
        lines.append(f"#{cid}=IfcIndexedPolyCurve(#{ptlist},({segs}),$);")
        self.nid = cid + 1
        return cid

    def _pt2d(self, lines: list[str], xy) -> int:
        pid = self.nid
        self.nid += 1
        lines.append(f"#{pid}=IfcCartesianPoint(({_f(xy[0])},{_f(xy[1])}));")
        return pid

    def _polyline_parent(self, lines: list[str], a, b) -> int:
        p1, p2 = self._pt2d(lines, a), self._pt2d(lines, b)
        pid = self.nid
        self.nid += 1
        lines.append(f"#{pid}=IfcPolyline((#{p1},#{p2}));")
        return pid

    def _bspline_parent(self, lines: list[str], sp) -> int:
        cps = ",".join(f"#{self._pt2d(lines, cp)}" for cp in sp.control_points_list)
        mult = "(" + ",".join(str(int(m)) for m in sp.knot_multiplicities) + ")"
        kn = "(" + ",".join(_f(k) for k in sp.knots) + ")"
        form, spec = sp.curve_form.value, sp.knot_spec.value
        closed = ".T." if sp.closed_curve else ".F."
        si = ".T." if sp.self_intersect else ".F."
        bid = self.nid
        self.nid += 1
        weights = getattr(sp, "weights_data", None)
        if weights:
            w = "(" + ",".join(_f(x) for x in weights) + ")"
            lines.append(
                f"#{bid}=IfcRationalBSplineCurveWithKnots({sp.degree},({cps}),.{form}.,{closed},{si},"
                f"{mult},{kn},.{spec}.,{w});"
            )
        else:
            lines.append(
                f"#{bid}=IfcBSplineCurveWithKnots({sp.degree},({cps}),.{form}.,{closed},{si},{mult},{kn},.{spec}.);"
            )
        # A bare bounded B-spline is the schema-valid ParentCurve; an IfcTrimmedCurve wrapper would
        # violate IfcTrimmedCurve.NoTrimOfBoundedCurves. Mirrors the normal writer.
        return bid

    def _arc_parent(self, lines: list[str], arc) -> int:
        import numpy as np

        from ada.core.curve_utils import calc_arc_radius_center_from_3points

        s = np.asarray(arc.start, dtype=float)[:2]
        m = np.asarray(arc.midpoint, dtype=float)[:2]
        e = np.asarray(arc.end, dtype=float)[:2]
        center, radius = calc_arc_radius_center_from_3points(s, m, e)
        center = np.asarray(center, dtype=float)[:2]
        ccw = float(np.cross(m - s, e - s)) >= 0.0
        cpid = self._pt2d(lines, (center[0], center[1]))
        ref = s - center
        rn = np.linalg.norm(ref)
        ref = ref / rn if rn else np.array([1.0, 0.0])
        rdir = self.nid
        lines.append(f"#{rdir}=IfcDirection(({_f(ref[0])},{_f(ref[1])}));")
        a2p = rdir + 1
        lines.append(f"#{a2p}=IfcAxis2Placement2D(#{cpid},#{rdir});")
        circ = a2p + 1
        lines.append(f"#{circ}=IfcCircle(#{a2p},{_f(radius)});")
        self.nid = circ + 1
        t1, t2 = self._pt2d(lines, (s[0], s[1])), self._pt2d(lines, (e[0], e[1]))
        tc = self.nid
        self.nid += 1
        sense = ".T." if ccw else ".F."
        lines.append(f"#{tc}=IfcTrimmedCurve(#{circ},(#{t1}),(#{t2}),{sense},.CARTESIAN.);")
        return tc

    def _composite_curve(self, lines: list[str], curve) -> int:
        """Hand-author an IfcCompositeCurve for a spline-bearing outline (analytic, not sampled)."""
        import ada.geom.curves as cu

        seg_ids = []
        for seg in curve.segments:
            if isinstance(seg, cu.BSplineCurveWithKnots):
                parent = self._bspline_parent(lines, seg)
            elif isinstance(seg, cu.ArcLine):
                parent = self._arc_parent(lines, seg)
            else:  # Edge / straight
                parent = self._polyline_parent(lines, seg.start, seg.end)
            sid = self.nid
            self.nid += 1
            lines.append(f"#{sid}=IfcCompositeCurveSegment(.CONTINUOUS.,.T.,#{parent});")
            seg_ids.append(sid)
        cc = self.nid
        self.nid += 1
        lines.append(f"#{cc}=IfcCompositeCurve(({','.join(f'#{s}' for s in seg_ids)}),.F.);")
        return cc

    def plate(self, pl, lines: list[str]) -> int:
        """Append the SPF lines for ``pl``; return its IfcPlate id."""
        g = body_geometry(pl).geometry  # ExtrudedAreaSolid
        op = pl.placement.to_axis2placement3d()
        pos = g.position
        sa = g.swept_area

        a = self.nid
        lines.append(f"#{a}=IfcCartesianPoint({_p(op.location)});")
        lines.append(f"#{a + 1}=IfcDirection({_p(op.axis)});")
        lines.append(f"#{a + 2}=IfcDirection({_p(op.ref_direction)});")
        lines.append(f"#{a + 3}=IfcAxis2Placement3D(#{a},#{a + 1},#{a + 2});")
        lines.append(f"#{a + 4}=IfcLocalPlacement($,#{a + 3});")
        lines.append(f"#{a + 5}=IfcCartesianPoint({_p(pos.location)});")
        lines.append(f"#{a + 6}=IfcDirection({_p(pos.axis)});")
        lines.append(f"#{a + 7}=IfcDirection({_p(pos.ref_direction)});")
        lines.append(f"#{a + 8}=IfcAxis2Placement3D(#{a + 5},#{a + 6},#{a + 7});")
        self.nid = a + 9

        outer = self._curve(lines, sa.outer_curve)
        inners = [self._curve(lines, c) for c in (sa.inner_curves or [])]
        prof = self.nid
        if inners:
            voids = "(" + ",".join(f"#{i}" for i in inners) + ")"
            lines.append(f"#{prof}=IfcArbitraryProfileDefWithVoids(.AREA.,$,#{outer},{voids});")
        else:
            lines.append(f"#{prof}=IfcArbitraryClosedProfileDef(.AREA.,$,#{outer});")
        edir = prof + 1
        lines.append(f"#{edir}=IfcDirection({_p(g.extruded_direction)});")
        solid = edir + 1
        lines.append(f"#{solid}=IfcExtrudedAreaSolid(#{prof},#{a + 8},#{edir},{_f(g.depth)});")
        body = solid + 1
        lines.append(f"#{body}=IfcShapeRepresentation(#{self.body_ctx_id},'Body','SolidModel',(#{solid}));")
        pds = body + 1
        lines.append(f"#{pds}=IfcProductDefinitionShape($,$,(#{body}));")
        pid = pds + 1
        nm = _spf_str(pl.name)
        lines.append(f"#{pid}=IfcPlate('{pl.guid}',#{self.owner_id},{nm},{nm},$,#{a + 4},#{pds},$,$);")
        self.nid = pid + 1

        col = getattr(pl, "color", None)
        if col is not None:
            rgb = col.rgb
            key = (float(rgb[0]), float(rgb[1]), float(rgb[2]), float(getattr(col, "transparency", 0.0) or 0.0))
            style_id = self._surface_style(key)
            sitem = self.nid
            lines.append(f"#{sitem}=IfcStyledItem(#{solid},(#{style_id}),$);")
            self.nid = sitem + 1
        return pid

    def typed_plate_wrapper(self, pl, body_item: int, rep_type: str, lines: list[str]) -> int:
        """Hand-author the typed product entities around an already-emitted body item: the SAME
        wrapper the flat-plate path writes (placement + IfcShapeRepresentation +
        IfcProductDefinitionShape + IfcPlate + shared-style IfcStyledItem), but referencing an
        external body graph (C++ fragment or the Python B-rep emitter). Returns the IfcPlate id."""
        op = pl.placement.to_axis2placement3d()
        a = self.nid
        lines.append(f"#{a}=IfcCartesianPoint({_p(op.location)});")
        lines.append(f"#{a + 1}=IfcDirection({_p(op.axis)});")
        lines.append(f"#{a + 2}=IfcDirection({_p(op.ref_direction)});")
        lines.append(f"#{a + 3}=IfcAxis2Placement3D(#{a},#{a + 1},#{a + 2});")
        lines.append(f"#{a + 4}=IfcLocalPlacement($,#{a + 3});")
        body = a + 5
        lines.append(f"#{body}=IfcShapeRepresentation(#{self.body_ctx_id},'Body','{rep_type}',(#{body_item}));")
        pds = body + 1
        lines.append(f"#{pds}=IfcProductDefinitionShape($,$,(#{body}));")
        pid = pds + 1
        nm = _spf_str(pl.name)
        lines.append(f"#{pid}=IfcPlate('{pl.guid}',#{self.owner_id},{nm},{nm},$,#{a + 4},#{pds},$,$);")
        self.nid = pid + 1
        col = getattr(pl, "color", None)
        if col is not None:
            rgb = col.rgb
            key = (float(rgb[0]), float(rgb[1]), float(rgb[2]), float(getattr(col, "transparency", 0.0) or 0.0))
            style_id = self._surface_style(key)
            sitem = self.nid
            lines.append(f"#{sitem}=IfcStyledItem(#{body_item},(#{style_id}),$);")
            self.nid = sitem + 1
        return pid

    def brep_plate(self, pl, blob: bytes, frag_fn, lines: list[str]) -> int:
        """Emit ``pl`` as a typed IfcPlate whose geometry-body graph comes from adacpp's
        ``ngeom_to_ifc_body_spf`` fragment emitter (~µs/face vs the ~ms/face per-entity
        ifcopenshell writer). Raises when the fragment emit fails (unrepresentable root or any
        dropped face) so the caller can take its Python fallback — a partial body is never
        written."""
        spf, next_id, body_item, rep_type = frag_fn(blob, self.nid)
        if not body_item:
            raise ValueError("adacpp body-fragment emit failed (unrepresentable geometry or dropped faces)")
        lines.append(spf.rstrip("\n"))
        self.nid = next_id
        return self.typed_plate_wrapper(pl, body_item, rep_type, lines)


def _spf_str(s) -> str:
    """Quote a Python string as an SPF string literal (apostrophes doubled)."""
    if s is None:
        return "$"
    return "'" + str(s).replace("'", "''") + "'"


def _written_faces(faces: list, part):
    """Faces in the system of ``part`` as a surface model in the system the part is written in."""
    from ada.geom.surfaces import OpenShell, ShellBasedSurfaceModel

    model = ShellBasedSurfaceModel(sbsm_boundary=[OpenShell(cfs_faces=faces)])
    return mirror_item(model) if is_mirrored(part) else model


def _part_placement(emitter, part, lines: list[str]) -> int:
    """The absolute placement of ``part``, as the flat plates of its mesh are placed; returns its id."""
    place = part.placement.get_absolute_placement(include_rotations=True)
    axes = (tuple(float(c) for c in v) for v in (place.origin, place.zdir, place.xdir))
    return emitter._emit(lines, f"IfcLocalPlacement($,#{emitter._axis2(lines, *axes)})")


def _register_plate_materials(part, shells, GeomRepr) -> dict:
    """First pass over a fused part's shell elements: register their materials
    on the part (no geometry built) so they land in the preamble. Returns the
    name→material cache reused by the per-element plate build."""
    mat_dict: dict = {}
    for elem in shells:
        fs = elem.fem_sec
        if fs is None or fs.material is None:
            continue
        if fs.type == GeomRepr.SOLID or getattr(fs, "thickness", None) is None:
            continue
        name = fs.material.name
        if name not in mat_dict:
            mat_dict[name] = part.materials.add(fs.material.copy_to(name, parent=part))
    return mat_dict


# ── main entry point ────────────────────────────────────────────────────────
def stream_assembly_to_ifc(
    assembly: "Assembly",
    destination: str | os.PathLike,
    include_fem: bool = False,
    progress_callback: Callable[[int, int], None] | None = None,
    merge_strategy=None,
) -> None:
    """Write ``assembly`` to ``destination`` with bounded peak memory.

    ``merge_strategy`` (None | "coplanar" | ...) folds FEM shells into plates via
    the shared object-free face engine before emit — passed straight through to
    ``Part.iter_objects_from_fem`` so streamed IFC plates merge the same way the
    Genie-XML and STEP streamers do."""
    from ada import Beam, Pipe, Plate
    from ada.base.types import GeomRepr
    from ada.cadit.ifc.utils import create_guid, write_elem_property_sets
    from ada.cadit.ifc.write.write_ifc import IfcWriter
    from ada.fem.formats.utils import convert_part_elem_bm_to_beams

    # Analytic strategy: emit one recognised-surface B-rep shell per FEM part (tubular
    # members -> IfcCylindricalSurface faces, flat panels -> IfcPlane faces) instead of one
    # IfcExtrudedAreaSolid plate per shell element — the IFC counterpart of the FEM->STEP
    # analytic emit. Mirrors _iter_stream_objects' analytic branch.
    analytic = merge_strategy is not None and str(merge_strategy).lower() in {"cylinder", "analytic"}

    destination = pathlib.Path(destination).resolve().absolute()
    os.makedirs(destination.parent, exist_ok=True)

    store = assembly.ifc_store
    f = store.f
    writer = IfcWriter(store)
    store.writer = writer

    # ── Decide each part's plate source. A FEM part whose plates haven't been
    # materialised is *fused*: build its beams + register its plate materials
    # now (so both land in the preamble), then stream its shells one at a time
    # via Part.iter_objects_from_fem during the write. ──
    fused: list = []  # (part, n_shells) — plates streamed from the FEM mesh
    for part in assembly.get_all_parts_in_assembly(include_self=True):
        fem = getattr(part, "fem", None)
        if fem is None:
            continue
        # Fuse beams straight from the mesh whenever the part has line elements but no
        # built beams — independent of whether it also carries shells, so a beam-only
        # FEM part still emits its beams (1:1 line→beam, matching the STEP/XML stream).
        if not len(part.beams) and len(list(fem.elements.lines)):
            part._beams = convert_part_elem_bm_to_beams(part)
        if len(part.plates):
            continue
        shells = list(fem.elements.shell)
        if not shells:
            continue
        _register_plate_materials(part, shells, GeomRepr)
        fused.append((part, len(shells)))

    # ── preamble: spatial structure, sections, materials ──
    from ada.cadit.ifc.plan.model import prepare_model_for_export

    prepare_model_for_export(assembly)
    store.update_owner(assembly.user)
    store.reset_query_caches()
    writer.sync_spatial_hierarchy(include_fem=include_fem)
    writer.sync_sections()
    writer.sync_materials()
    owner_id = store.owner_history.id()
    body_ctx_id = store.get_context("Body").id()

    # Pre-built plain Plates stream as text; everything else (beams, shapes, …)
    # is built once via the normal writer. Curved plates (PlateCurved) and
    # spline-boundary flat plates carry analytic IfcAdvancedBrep bodies — when
    # adacpp's fragment emitter is available their body graphs stream as
    # C++-emitted SPF text under a hand-authored typed IfcPlate wrapper (the
    # per-entity ifcopenshell writer is ~ms/face and dominated large hulls);
    # otherwise they keep the normal-writer path.
    from ada import PlateCurved
    from ada.api.curves import SplineSegment
    from ada.geom import Geometry
    from ada.geom import surfaces as geo_su

    def _streams_as_text(obj) -> bool:
        if type(obj) is not Plate or obj.booleans:
            return False
        return not any(isinstance(s, SplineSegment) for s in obj.poly.segments3d)

    frag_fn = _ngeom_body_fragment()

    def _brep_stream_record(obj) -> tuple | None:
        """``(shell Geometry, ngeom blob)`` when ``obj`` can stream as a typed B-rep plate
        (body graph via the C++ fragment emitter), else None -> the normal ifcopenshell
        writer keeps it. Serialization happens here, BEFORE the preamble is built, so a
        non-serializable object falls back to the existing per-entity path untouched."""
        if frag_fn is None or obj.booleans:
            # Only the ifcopenshell writer states a plate's cuts, as openings and half-space results.
            return None
        try:
            if isinstance(obj, PlateCurved):
                if obj.geom is None:  # from_occ_face plates carry no ada.geom tree
                    return None
                g = body_geometry(obj)
                if g is None or not isinstance(g.geometry, geo_su.ClosedShell):
                    # thickening off -> the Python writer's bare-face body is what keeps the
                    # PlateCurved round-trip; don't wrap an open face in a "closed" shell.
                    return None
            elif type(obj) is Plate:
                # spline-boundary flat plate: the same analytic extruded shell the normal
                # writer emits (write_plates._plate_body), so the parametric Plate round-trip
                # via _plate_from_extruded_brep is preserved.
                from ada.cadit.ifc.plan.model import plate_brep_shell

                shell = plate_brep_shell(obj)
                if shell is None:
                    return None
                g = Geometry(obj.guid, shell, getattr(obj, "color", None))
            else:
                return None
            from ada.cadit.ngeom.serialize import _Encoder

            enc = _Encoder()
            idx = enc.root(g)
            return g, enc.finish([(idx, str(obj.name))])
        except Exception as exc:  # noqa: BLE001 — any failure -> the existing writer path
            logger.debug(
                "plate %r: B-rep stream serialize failed (%s); using the ifcopenshell writer",
                getattr(obj, "name", "?"),
                exc,
            )
            return None

    prebuilt_plates, brep_stream, others = [], [], []
    for obj in assembly.get_all_physical_objects():
        if _streams_as_text(obj):
            prebuilt_plates.append(obj)
            continue
        rec = _brep_stream_record(obj)
        if rec is not None:
            brep_stream.append((obj, *rec))
        else:
            others.append(obj)

    spatial_id = {}
    for part in assembly.get_all_parts_in_assembly(include_self=True):
        try:
            spatial_id[part.guid] = f.by_guid(part.guid).id()
        except RuntimeError:
            pass
    mat_ent_id, stub_rel_ids = {}, set()
    for rel in f.by_type("IfcRelAssociatesMaterial"):
        mat_ent_id[rel.GlobalId] = rel.RelatingMaterial.id()
        stub_rel_ids.add(rel.id())
    # Pin the post-consolidation materials by name so fused plates reference the
    # same objects the preamble wrote (their guids are in mat_ent_id); without
    # this a post-consolidation materials.add() would mint a fresh-guid copy.
    mat_cache = {m.name: m for m in assembly.get_all_materials()}

    spatial_members: dict = {}
    material_members: dict = {}

    def _record_spatial(guid, ifc_id):
        spatial_members.setdefault(guid, []).append(ifc_id)

    def _record_material(guid, ifc_id):
        material_members.setdefault(guid, []).append(ifc_id)

    # ── build the non-plate objects (kept resident in the preamble) ──
    for obj in others:
        el = writer.add(obj)
        if el is None:
            continue
        writer.create_ifc_openings(obj, el)
        for product in [el, *writer.copies.get(obj.guid, ())]:
            write_elem_property_sets(obj.metadata, product, f, store.owner_history)
            if isinstance(obj, Pipe):
                continue  # a Pipe contains its own segments in the spatial structure
            _record_spatial(obj.parent.guid, product.id())
            mat = getattr(obj, "material", None)
            if mat is not None and not isinstance(obj, Beam):
                _record_material(mat.guid, product.id())
    store.flush_rel_defines_by_type()  # beam→IfcBeamType rels (reference resident beams)

    # Features that reference objects by GlobalId can't be reproduced for the
    # streamed plates; warn rather than drop silently (absent in FEM→IFC).
    dropped = []
    if assembly.presentation_layers.layers:
        dropped.append("presentation layers")
    if any(getattr(p, "groups", None) for p in assembly.get_all_subparts(include_self=True)):
        dropped.append("groups")
    if next(iter(assembly.get_all_welds()), None) is not None:
        dropped.append("welds")
    if dropped:
        logger.warning(
            "streaming IFC writer omits %s for streamed plates; disable to_ifc(streaming) for full fidelity",
            ", ".join(dropped),
        )

    # ── serialise the preamble (drop empty stub material-rels + the footer) ──
    pre_text = f.to_string()
    cut = pre_text.rindex("ENDSEC;")
    head = [
        ln
        for ln in pre_text[:cut].split("\n")
        if not (_ID_LINE.match(ln) and int(_ID_LINE.match(ln).group(1)) in stub_rel_ids)
    ]
    out = open(destination, "w")
    skipped = 0
    total = 0
    try:
        out.write("\n".join(head).rstrip("\n") + "\n")
        emitter = _Emitter(max((e.id() for e in f), default=0) + 1, owner_id, body_ctx_id)
        lines: list[str] = []

        def _emit(pl) -> None:
            nonlocal skipped, total
            try:
                pid = emitter.plate(pl, lines)
            except Exception as exc:  # noqa: BLE001 — a bad plate shouldn't sink the file
                skipped += 1
                if skipped <= 5:
                    logger.warning(f"streaming IFC: skipped plate {getattr(pl, 'name', '?')!r}: {exc}")
                return
            total += 1
            _record_spatial(pl.parent.guid, pid)
            mat = getattr(pl, "material", None)
            if mat is not None:
                _record_material(mat.guid, pid)

        # 1) pre-built plates
        for i, pl in enumerate(prebuilt_plates, 1):
            _emit(pl)
            if i % 2000 == 0 or i == len(prebuilt_plates):
                out.write("\n".join(lines) + "\n")
                lines.clear()
                if progress_callback is not None:
                    progress_callback(i, len(prebuilt_plates))
        if lines:
            out.write("\n".join(lines) + "\n")
            lines.clear()

        # 1b) pre-built curved / spline-boundary plates: typed IfcPlate wrappers around
        # C++-emitted B-rep body fragments (per-object Python B-rep-emitter fallback).
        if brep_stream:
            from ada.cadit.step.write.stream_step_to_ifc import _IfcBrepEmitter

            for i, (pl, shell_geom, blob) in enumerate(brep_stream, 1):
                try:
                    try:
                        pid = emitter.brep_plate(pl, blob, frag_fn, lines)
                    except Exception as frag_exc:  # noqa: BLE001 — per-object Python fallback
                        logger.debug(
                            "plate %r: C++ body fragment failed (%s); Python B-rep emitter",
                            getattr(pl, "name", "?"),
                            frag_exc,
                        )
                        be = _IfcBrepEmitter(emitter.nid - 1)
                        try:
                            brep, rep_type = be.solid(lines, shell_geom.geometry)
                        finally:
                            # Sync the id counter even when solid() RAISES mid-emit: a partial body
                            # leaves already-appended (orphan, harmless) entities whose ids must
                            # never be re-issued by later plates.
                            emitter.nid = be.nid + 1
                        if brep is None:
                            raise ValueError("B-rep body not emittable") from frag_exc
                        pid = emitter.typed_plate_wrapper(pl, brep, rep_type, lines)
                except Exception as exc:  # noqa: BLE001 — a bad plate shouldn't sink the file
                    skipped += 1
                    if skipped <= 5:
                        logger.warning(f"streaming IFC: skipped B-rep plate {getattr(pl, 'name', '?')!r}: {exc}")
                    continue
                total += 1
                _record_spatial(pl.parent.guid, pid)
                mat = getattr(pl, "material", None)
                if mat is not None:
                    _record_material(mat.guid, pid)
                if i % 64 == 0 or i == len(brep_stream):
                    out.write("\n".join(lines) + "\n")
                    lines.clear()
                    if progress_callback is not None:
                        progress_callback(i, len(brep_stream))
            if lines:
                out.write("\n".join(lines) + "\n")
                lines.clear()

        # 2) fused FEM shells.
        if analytic:
            # One recognised-surface B-rep shell per FEM part (cylinders + flat faces),
            # emitted via the shared IFC B-rep emitter and hung under the part's spatial
            # container. Ids continue from the plate emitter's counter (_Emitter.nid is the
            # NEXT id; _IfcBrepEmitter._emit pre-increments, so seed at nid-1).
            from ada.cadit.step.write.stream_step_to_ifc import _IfcBrepEmitter
            from ada.fem.formats.mesh_faces import iter_fem_analytic_faces

            be = _IfcBrepEmitter(emitter.nid - 1)
            be._flush = lambda buf: (out.write("\n".join(buf) + "\n"), buf.clear())
            for part, n_shells in fused:
                try:
                    faces = list(iter_fem_analytic_faces(part))
                    if not faces:
                        continue
                    place = _part_placement(be, part, lines)
                    shell = _written_faces(faces, part)
                    brep, rep_type = be.solid(lines, shell)
                    if brep is None:
                        skipped += 1
                        continue
                    rep = be._emit(lines, f"IfcShapeRepresentation(#{body_ctx_id},'Body','{rep_type}',(#{brep}))")
                    pds = be._emit(lines, f"IfcProductDefinitionShape($,$,(#{rep}))")
                    pid = be._emit(
                        lines,
                        f"IfcBuildingElementProxy('{create_guid()}',#{owner_id},"
                        f"{_spf_str((part.name or 'model') + '_analytic')},$,$,#{place},#{pds},$,$)",
                    )
                    total += 1
                    _record_spatial(part.guid, pid)
                except Exception as exc:  # noqa: BLE001 — one bad part shouldn't sink the file
                    skipped += 1
                    logger.warning(f"streaming IFC (analytic): skipped part {getattr(part, 'name', '?')!r}: {exc}")
                out.write("\n".join(lines) + "\n")
                lines.clear()
                if progress_callback is not None:
                    progress_callback(n_shells, n_shells)
            emitter.nid = be.nid + 1  # continue the trailing-relationship ids past the B-rep entities
        else:
            # Part.iter_objects_from_fem builds one element's plate(s) at a time; being
            # ``detached`` they carry no material back-ref and free as soon as _emit drops
            # them, so peak memory stays bounded. Curved plates (the SURFACE/PANEL
            # strategies' analytic cylinder/B-spline patches) can't be expressed by the
            # hand-authored flat-plate text — they buffer (tens of objects by construction)
            # and emit as B-rep products after the flat stream, since the B-rep emitter
            # must own the id counter while it runs.
            curved_pending: list = []  # (owning part, PlateCurved)
            for part, n_shells in fused:
                cnt = 0
                for pl in part.iter_objects_from_fem(
                    beams=False, plates=True, detached=True, mat_cache=mat_cache, merge_strategy=merge_strategy
                ):
                    if isinstance(pl, PlateCurved):
                        curved_pending.append((part, pl))
                        continue
                    _emit(pl)
                    cnt += 1
                    if cnt % 2000 == 0:
                        out.write("\n".join(lines) + "\n")
                        lines.clear()
                        if progress_callback is not None:
                            progress_callback(min(cnt, n_shells), n_shells)
                if lines:
                    out.write("\n".join(lines) + "\n")
                    lines.clear()
                if progress_callback is not None:
                    progress_callback(n_shells, n_shells)

            if curved_pending:
                from ada.cadit.step.write.stream_step_to_ifc import _IfcBrepEmitter

                be = _IfcBrepEmitter(emitter.nid - 1)
                be._flush = lambda buf: (out.write("\n".join(buf) + "\n"), buf.clear())
                placed: dict = {}  # one placement for the plates of a part
                for part, pl in curved_pending:
                    try:
                        if part.guid not in placed:
                            placed[part.guid] = _part_placement(be, part, lines)
                        shell = _written_faces([pl.geom.geometry], part)
                        brep, rep_type = be.solid(lines, shell)
                        if brep is None:
                            skipped += 1
                            continue
                        rep = be._emit(lines, f"IfcShapeRepresentation(#{body_ctx_id},'Body','{rep_type}',(#{brep}))")
                        pds = be._emit(lines, f"IfcProductDefinitionShape($,$,(#{rep}))")
                        pid = be._emit(
                            lines,
                            f"IfcPlate('{create_guid()}',#{owner_id},{_spf_str(pl.name)},$,$,"
                            f"#{placed[part.guid]},#{pds},$,$)",
                        )
                        total += 1
                        _record_spatial(part.guid, pid)
                        mat = getattr(pl, "material", None)
                        if mat is not None:
                            _record_material(mat.guid, pid)
                    except Exception as exc:  # noqa: BLE001 — one bad plate shouldn't sink the file
                        skipped += 1
                        logger.warning(f"streaming IFC: skipped curved plate {getattr(pl, 'name', '?')!r}: {exc}")
                if lines:
                    out.write("\n".join(lines) + "\n")
                    lines.clear()
                emitter.nid = be.nid + 1  # continue the trailing-relationship ids past the B-rep entities

        # ── trailing relationships (hand-emitted from recorded ids) ──
        nid = emitter.nid

        def _refs(ids):
            return "(" + ",".join(f"#{i}" for i in ids) + ")"

        for guid, members in spatial_members.items():
            if members and guid in spatial_id:
                out.write(
                    f"#{nid}=IfcRelContainedInSpatialStructure('{create_guid()}',#{owner_id},"
                    f"'Physical model',$,{_refs(members)},#{spatial_id[guid]});\n"
                )
                nid += 1
        for guid, members in material_members.items():
            if members and guid in mat_ent_id:
                out.write(
                    f"#{nid}=IfcRelAssociatesMaterial('{create_guid()}',#{owner_id},$,$,"
                    f"{_refs(members)},#{mat_ent_id[guid]});\n"
                )
                nid += 1

        # Shared colour/surface-style entities — one set per distinct plate
        # colour, referenced by the per-plate IfcStyledItems emitted above.
        for (r, g, b, tr), (cid, shid, stid) in emitter.color_styles.items():
            out.write(f"#{cid}=IfcColourRgb($,{_f(r)},{_f(g)},{_f(b)});\n")
            out.write(f"#{shid}=IfcSurfaceStyleShading(#{cid},{_f(tr)});\n")
            out.write(f"#{stid}=IfcSurfaceStyle($,.BOTH.,(#{shid}));\n")

        out.write("ENDSEC;\nEND-ISO-10303-21;\n")
    finally:
        out.close()

    if skipped:
        logger.warning(f"streaming IFC: {skipped} plate(s) skipped (geometry not emittable)")
    logger.info(f"streaming IFC write complete: {total} plates + {len(others)} other objects")
