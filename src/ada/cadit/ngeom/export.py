"""Native NGEOM-record export: Assembly -> STEP / IFC via adacpp's C++ emitters.

Walks the assembly, serializes each physical object's ``solid_geom()`` to a per-object NGEOM
blob (the same neutral wire the stream tessellator consumes) and hands ``(name, blob, color,
transforms, paths)`` records to ``adacpp.cad.stream_ngeom_to_step`` / ``stream_ngeom_to_ifc``.
This replaces the per-entity Python writers (ifcopenshell / ap242_stream, ~ms/face) with the
~µs/face C++ emitters — on a hull model with thickened curved shells the emit drops from tens
of seconds to seconds.

Coverage rule ("no geometry left behind"): if ANY object fails to serialize, the export raises
:class:`NativeExportUnsupported` and the caller falls back WHOLESALE to the Python writer — a
partially-native file silently missing solids is never produced. ``MassPoint`` (no geometry)
is exempt. The serialize phase collects all records up front (per-object blobs are compact —
KBs each) so the fallback decision is made before any output file exists; the C++ side then
streams them one at a time at bounded memory.

Preserved: object names, presentation colours, units (header SI length unit), and the part
hierarchy — as a NEXT_ASSEMBLY_USAGE_OCCURRENCE product tree (STEP) / nested IfcSpatialZone
tree (IFC). IFC GlobalIds are writer-generated (deterministic per run), not the ada guids —
same property as the existing ``blobs_to_ifc`` native writer.
"""

from __future__ import annotations

import os
import pathlib
import sys
import threading
import uuid
from collections import OrderedDict
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Callable, Iterator

from ada.config import Config, logger

if TYPE_CHECKING:
    from ada.api.spatial.part import Part

#: ``(done, total)``: told by :func:`collect_ngeom_records` as it serializes each object.
_RECORD_PROGRESS: ContextVar[Callable[[int, int], None] | None] = ContextVar("ada_ngeom_record_progress", default=None)

#: Bounded thread-safe LRU of per-object encoded NGEOM blobs for unchanged beams & plates.
_MAX_NGEOM_BLOBS = 16384 if sys.platform == "emscripten" else 65536
_NGEOM_BLOB_LOCK = threading.RLock()
_NGEOM_BLOB_CACHE: OrderedDict[tuple, tuple[bytes, str]] = OrderedDict()


def clear_ngeom_blob_cache() -> None:
    """Drop all cached per-object NGEOM blobs."""
    with _NGEOM_BLOB_LOCK:
        _NGEOM_BLOB_CACHE.clear()


def _ngeom_cache_enabled() -> bool:
    raw = os.environ.get("ADA_NGEOM_CACHE", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _is_unrotated_transforms(transforms: list[list[float]] | None) -> bool:
    if transforms is None:
        return True
    if len(transforms) != 1:
        return False
    t = transforms[0]
    return (
        t[0] == 1.0
        and t[5] == 1.0
        and t[10] == 1.0
        and t[1] == 0.0
        and t[2] == 0.0
        and t[4] == 0.0
        and t[6] == 0.0
        and t[8] == 0.0
        and t[9] == 0.0
    )


def _ngeom_blob_key(obj, transforms: list[list[float]] | None, mesh_kinds: bool) -> tuple | None:
    """Exact geometry key for plain straight Beams and polygonal Plates without booleans, or None."""
    from ada.api.beams.base_bm import Beam
    from ada.api.plates.base_pl import Plate
    from ada.sections.categories import BaseTypes

    obj_type = type(obj)
    if obj_type is Beam:
        if obj._booleans or not _is_unrotated_transforms(transforms):
            return None
        sec = obj.section
        if sec is None or sec.type == BaseTypes.POLY:
            return None
        p1 = obj.n1.p
        p2 = obj.n2.p
        xv = obj.xvec
        yv = obj.yvec
        up = obj.up
        e1 = obj.e1
        e2 = obj.e2
        sec_key = (
            sec.name,
            str(sec.type),
            sec.h,
            sec.w_top,
            sec.w_btn,
            sec.t_w,
            sec.t_ftop,
            sec.t_fbtn,
            sec.r,
            sec.wt,
            getattr(sec, "r_inner", None),
            getattr(sec, "sec_str", None),
        )
        return (
            "beam",
            str(obj.name),
            (float(p1[0]), float(p1[1]), float(p1[2])),
            (float(p2[0]), float(p2[1]), float(p2[2])),
            (float(xv[0]), float(xv[1]), float(xv[2])),
            (float(yv[0]), float(yv[1]), float(yv[2])),
            (float(up[0]), float(up[1]), float(up[2])),
            str(obj.justification),
            None if e1 is None else (float(e1[0]), float(e1[1]), float(e1[2])),
            None if e2 is None else (float(e2[0]), float(e2[1]), float(e2[2])),
            sec_key,
            bool(mesh_kinds),
        )

    if obj_type is Plate:
        if obj._booleans:
            return None
        poly = obj.poly
        if getattr(poly, "_radiis", None):
            return None
        segs = getattr(poly, "_segments", None)
        if segs is not None and any(type(s).__name__ != "LineSegment" for s in segs):
            return None
        orig = poly.origin
        norm = poly.normal
        xdir = poly.xdir
        return (
            "plate",
            str(obj.name),
            tuple((float(pt[0]), float(pt[1])) for pt in poly.points2d),
            (float(orig[0]), float(orig[1]), float(orig[2])),
            (float(norm[0]), float(norm[1]), float(norm[2])),
            (float(xdir[0]), float(xdir[1]), float(xdir[2])),
            float(obj.t),
            str(Config().geom_thickness_anchor),
            bool(mesh_kinds),
        )

    return None


@contextmanager
def report_record_progress(callback: Callable[[int, int], None] | None) -> Iterator[None]:
    """Have :func:`collect_ngeom_records` inside the block call ``callback(done, total)`` as it
    serializes each object (``(0, total)`` before the first, ``(total, total)`` after the last).
    The C++ tessellate + emit that follows reports nothing of its own, so this walk is the
    native route's one per-object count (the browser's progress bar reads it)."""
    token = _RECORD_PROGRESS.set(callback)
    try:
        yield
    finally:
        _RECORD_PROGRESS.reset(token)


class NativeExportUnsupported(Exception):
    """The model (or environment) can't take the native NGEOM export path; fall back wholesale."""


def native_ngeom_writers_available() -> bool:
    """True if adacpp's NGEOM-record emitters (stream_ngeom_to_step/ifc) are importable."""
    try:
        import adacpp

        return hasattr(adacpp.cad, "stream_ngeom_to_step") and hasattr(adacpp.cad, "stream_ngeom_to_ifc")
    except Exception:
        return False


def native_export_enabled() -> bool:
    """The config switch for the converter legs (env ``ADA_CAD_NATIVE_NGEOM_EXPORT``)."""
    return bool(Config().cad_native_ngeom_export)


def native_mesh_writers_available() -> bool:
    """True if adacpp's NGEOM-record mesh emitters (stream_ngeom_to_glb / stream_ngeom_to_mesh)
    are importable."""
    try:
        import adacpp

        return hasattr(adacpp.cad, "stream_ngeom_to_glb") and hasattr(adacpp.cad, "stream_ngeom_to_mesh")
    except Exception:
        return False


def _object_color_rgba(obj) -> list[float] | None:
    col = getattr(obj, "color", None)
    if col is None:
        return None
    try:
        r, g, b, a = tuple(col)
    except Exception:
        return None
    return [float(r), float(g), float(b), float(a)]


def _geometry_transforms(obj) -> list | None:
    """The per-instance 4x4s the object's geometry carries beside its body (``Geometry.transforms``;
    for a lazily-loaded shape, its store record's, read without hydrating). A native IFC read folds
    the file's length unit into these (a millimetre file's products sit in metres through them), an
    IfcMappedItem instanced N times is N of them."""
    from ada.api.shapes import ShapeProxy

    if isinstance(obj, ShapeProxy):
        try:
            return obj._shape_store.record(obj._store_index).transforms or None
        except Exception:  # noqa: BLE001 - a record without transforms: none
            return None
    geom = getattr(obj, "_geom", None)
    return getattr(geom, "transforms", None) or None


def _world_transforms(obj) -> list[list[float]] | None:
    """The object's world placements as the records' transform slot (column-major 4x4s, one per
    instance), or None for a single identity. ``solid_geom()`` is in the object's local system and
    leaves out the geometry's own instance transforms; the Python scene writer bakes each instance
    transform (``_emit_with_geom_transforms``) and then the object's world matrix
    (``BatchTessellator.batch_tessellate``), so the records compose the same. Without them an object
    in a placed part landed at its local position, and a natively read millimetre IFC came out a
    thousand times too large."""
    import numpy as np

    try:
        world = obj.world_matrix()
    except Exception:  # noqa: BLE001 - an object without a placement is at the origin
        world = None
    inst = _geometry_transforms(obj)
    if world is None and not inst:
        return None
    w = np.eye(4) if world is None else np.asarray(world, dtype=float)
    mats = [w @ np.asarray(t, dtype=float).reshape(4, 4) for t in inst] if inst else [w]
    return [[float(v) for v in m.T.ravel()] for m in mats]


def collect_ngeom_records(
    part: Part,
    *,
    mesh_kinds: bool = False,
    include_welds: bool = False,
    include_mass_points: bool = False,
    on_unsupported=None,
    stats_out: dict | None = None,
) -> tuple[list[tuple], dict]:
    """Serialize every physical object under ``part`` to one NGEOM record.

    ``include_welds``: also the welds (``Part.get_all_welds()``). A weld is no physical object --
    the STEP / IFC / FEM writers leave welds out -- but the GLB draws it, as the scene writer
    (``BatchTessellator.tessellate_part``) does, so the mesh writers ask for them.
    ``include_mass_points``: draw a ``MassPoint`` as the sphere it is, as the scene writer does,
    instead of leaving it out as the CAD writers do.

    Returns ``(records, stats)`` where records are ``(name, blob, rgba|None, transforms|None,
    [path])`` tuples for the adacpp emitters and stats counts the walk. Raises
    :class:`NativeExportUnsupported` if any geometric object can't be serialized (listing the
    per-type reasons), so the caller can fall back wholesale to the Python writer.

    ``mesh_kinds``: also emit TRI_MESH for geometry that is already a mesh (the mesh writers
    draw it, the STEP / IFC writers do not). ``on_unsupported(obj, reason)``: asked for a record
    of its own for an object with no parametric record (the GLB writer tessellates it through
    the scene writer's own legs into a TRI_MESH record) -- returns ``(blob, transforms)`` or None,
    and only a None counts the object as unsupported. ``stats_out`` receives
    ``{"record_kinds": {kind: n}, "fallbacks": {reason: n}, "objects": [obj per record]}``.
    """
    from ada.api.mass import MassPoint
    from ada.api.shapes import ShapeProxy
    from ada.cadit.ngeom.serialize import _Encoder, _Unsupported

    records: list[tuple] = []
    unsupported: dict[str, int] = {}
    part_ids: dict[int, int] = {}  # id(Part) -> stable per-run int for the path rep-id slot
    n_objects = 0
    kinds: dict[str, int] = {}
    fallbacks: dict[str, int] = {}
    owners: list = []

    def _fallback(obj, reason: str) -> bool:
        if on_unsupported is None:
            unsupported[reason] = unsupported.get(reason, 0) + 1
            return False
        got = on_unsupported(obj, reason)
        if got is None:
            unsupported[reason] = unsupported.get(reason, 0) + 1
            return False
        blob, transforms = got
        fallbacks[reason] = fallbacks.get(reason, 0) + 1
        kinds["TRI_MESH (scene-writer tessellation)"] = kinds.get("TRI_MESH (scene-writer tessellation)", 0) + 1
        records.append((str(obj.name), blob, _object_color_rgba(obj), transforms, _paths_for(obj, transforms)))
        owners.append(obj)
        return True

    def _paths_for(obj, transforms) -> list:
        # One spatial path per instance, parallel to the transforms (one when there are none).
        path = _path_for(obj)
        return [path] * (len(transforms) if transforms else 1)

    def _path_for(obj) -> list[tuple[int, str]]:
        # Root-first (rep_id, name) levels; the last level is the object's own (leaf) product.
        chain = []
        p = getattr(obj, "parent", None)
        while p is not None:
            chain.append(p)
            p = getattr(p, "parent", None)
        levels: list[tuple[int, str]] = []
        for prt in reversed(chain):
            pid = part_ids.setdefault(id(prt), len(part_ids) + 1)
            levels.append((pid, str(prt.name)))
        leaf_id = len(part_ids) + 1000000 + len(records)  # unique, disjoint from part ids
        levels.append((leaf_id, str(obj.name)))
        return levels

    objects = part.get_all_physical_objects(pipe_to_segments=True)
    if include_welds:
        from itertools import chain

        objects = chain(objects, part.get_all_welds())
    progress = _RECORD_PROGRESS.get()
    if progress is not None:
        # Listed up front for the total only when someone asks.
        objects = list(objects)
        total = len(objects)
        progress(0, total)

    cache_on = _ngeom_cache_enabled()
    # Most beams & plates have identity local placement and no geometry instance transforms, so
    # they share their parent Part's world matrix. Resolve once per Part per walk.
    part_transforms_cache: dict[int, list[list[float]] | None] = {}
    for done, obj in enumerate(objects):
        if progress is not None and done:
            progress(done, total)
        if isinstance(obj, MassPoint) and not include_mass_points:
            continue  # a concept, not a part -- the Python STEP / IFC writers skip these too
        n_objects += 1
        parent_obj = getattr(obj, "parent", None)
        obj_place = getattr(obj, "_placement", None)
        if (
            parent_obj is not None
            and obj_place is not None
            and obj_place.parent is obj
            and obj_place._is_local_identity()
            and _geometry_transforms(obj) is None
        ):
            pid = id(parent_obj)
            if pid in part_transforms_cache:
                transforms = part_transforms_cache[pid]
            else:
                transforms = _world_transforms(obj)
                part_transforms_cache[pid] = transforms
        else:
            transforms = _world_transforms(obj)
        if isinstance(obj, ShapeProxy):
            # A lazily-loaded shape already holds its body as an NGEOM buffer: hand it over as is
            # (no hydration, no re-encode), unless it is a bare curve -- the GLB has no lines.
            blob = obj.ngeom_blob() if not obj.is_bare_curve() else None
            if blob is not None:
                kinds["stored NGEOM buffer"] = kinds.get("stored NGEOM buffer", 0) + 1
                records.append(
                    (str(obj.name), bytes(blob), _object_color_rgba(obj), transforms, _paths_for(obj, transforms))
                )
                owners.append(obj)
                continue
        blob_key = _ngeom_blob_key(obj, transforms, mesh_kinds) if cache_on else None
        if blob_key is not None:
            with _NGEOM_BLOB_LOCK:
                cached_blob = _NGEOM_BLOB_CACHE.get(blob_key)
                if cached_blob is not None:
                    _NGEOM_BLOB_CACHE.move_to_end(blob_key)
            if cached_blob is not None:
                blob, kind_name = cached_blob
                kinds[kind_name] = kinds.get(kind_name, 0) + 1
                records.append((str(obj.name), blob, _object_color_rgba(obj), transforms, _paths_for(obj, transforms)))
                owners.append(obj)
                continue
        try:
            geom = obj.solid_geom()
        except Exception as ex:  # no parametric solid_geom (e.g. raw-OCC import)
            _fallback(obj, f"{type(obj).__name__}: no solid_geom ({type(ex).__name__})")
            continue
        enc = _Encoder(mesh_kinds=mesh_kinds)
        try:
            idx = enc.root(geom)
        except _Unsupported as ex:
            inner = getattr(geom, "geometry", geom)
            _fallback(obj, f"{type(inner).__name__}: {ex}")
            continue
        blob = enc.finish([(idx, str(obj.name))])
        inner = getattr(geom, "geometry", geom)
        kind_name = type(inner).__name__
        if blob_key is not None:
            with _NGEOM_BLOB_LOCK:
                _NGEOM_BLOB_CACHE[blob_key] = (blob, kind_name)
                _NGEOM_BLOB_CACHE.move_to_end(blob_key)
                while len(_NGEOM_BLOB_CACHE) > _MAX_NGEOM_BLOBS:
                    _NGEOM_BLOB_CACHE.popitem(last=False)
        kinds[kind_name] = kinds.get(kind_name, 0) + 1
        records.append((str(obj.name), blob, _object_color_rgba(obj), transforms, _paths_for(obj, transforms)))
        owners.append(obj)

    if progress is not None:
        progress(total, total)
    if stats_out is not None:
        stats_out.update(record_kinds=kinds, fallbacks=fallbacks, objects=owners)
    if unsupported:
        n_bad = sum(unsupported.values())
        raise NativeExportUnsupported(
            f"native NGEOM export: {n_bad}/{n_objects} object(s) not serializable — falling back "
            f"to the Python writer. Reasons: {unsupported}"
        )
    if not records:
        raise NativeExportUnsupported("native NGEOM export: model has no serializable physical objects")
    stats = {"objects": n_objects, "records": len(records)}
    return records, stats


def _unit_scale(part: Part) -> float:
    from ada.base.units import Units

    return 0.001 if part.units == Units.MM else 1.0


@contextmanager
def whole_or_nothing(out_path: pathlib.Path) -> Iterator[pathlib.Path]:
    """A path to write ``out_path``'s content to; moved into place only when the block succeeds.

    The emitters write first and report what they left out after, and a skipped solid fails the
    native path (the caller falls back to the Python writer). Written in place, the partial file
    stayed at the destination. The temporary keeps the destination's suffix (a writer may read its
    format from it) and directory (so the move is a rename)."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = out_path.with_name(f".{out_path.stem}.{uuid.uuid4().hex[:8]}.partial{out_path.suffix}")
    try:
        yield tmp
        os.replace(tmp, out_path)
    finally:
        tmp.unlink(missing_ok=True)


def native_to_stp(part: Part, out_path: str | pathlib.Path) -> dict:
    """Write ``part`` to AP242 STEP via adacpp's NGEOM-record emitter. Returns the audit dict."""
    if not native_ngeom_writers_available():
        raise NativeExportUnsupported("adacpp with stream_ngeom_to_step is not importable")
    import adacpp

    out_path = pathlib.Path(out_path)
    records, walk = collect_ngeom_records(part)
    with whole_or_nothing(out_path) as tmp:
        stats = adacpp.cad.stream_ngeom_to_step(records, str(tmp), unit_scale=_unit_scale(part))
        stats.update(walk)
        if stats.get("solids_skipped"):
            raise NativeExportUnsupported(
                f"native STEP emit skipped {stats['solids_skipped']} solid(s): {stats.get('drop_reasons')}"
            )
    logger.info("native NGEOM->STEP: %s", stats)
    return stats


def _check_mesh_emit_stats(stats: dict, what: str) -> None:
    """No geometry left behind: any solid the tessellator skipped, or any dropped face
    (the [GEOMHEALTH-JSON] counter), fails the native path so the caller falls back
    WHOLESALE to the Python writer instead of shipping a silently-partial mesh."""
    if stats.get("solids_skipped"):
        raise NativeExportUnsupported(
            f"native {what} emit skipped {stats['solids_skipped']} solid(s): {stats.get('drop_reasons')}"
        )
    if stats.get("faces_dropped"):
        raise NativeExportUnsupported(
            f"native {what} emit dropped {stats['faces_dropped']} face(s): {stats.get('drop_reasons')}"
        )


def _stream_tess_params() -> dict:
    """Tessellation-density knobs for the record emitters, sourced from the SAME single source of
    truth as the Python scene/stream path (``ada.cad.registry.stream_tess_defaults`` +
    ``stream_tess_model_scale``) — so the native route produces the same density the Python
    ``to_gltf`` / ``to_trimesh_scene`` legs would have, and one nominal config can't mean
    different densities on different call paths."""
    from ada.cad.registry import stream_tess_defaults, stream_tess_model_scale

    deflection, angular_deg = stream_tess_defaults()
    return {"deflection": deflection, "angular_deg": angular_deg, "model_scale": stream_tess_model_scale()}


def native_to_glb(
    part: Part, out_path: str | pathlib.Path, *, meshopt: bool = True, pipeline: str = "libtess2"
) -> dict:
    """Write ``part`` to a viewer-structured GLB via adacpp's NGEOM-record tessellate+emit core
    (merge-by-colour materials, per-solid draw ranges, inline EXT_meshopt when ``meshopt``).
    Output is metres regardless of the model units. Returns the audit dict."""
    if not native_mesh_writers_available():
        raise NativeExportUnsupported("adacpp with stream_ngeom_to_glb is not importable")
    import adacpp

    out_path = pathlib.Path(out_path)
    records, walk = collect_ngeom_records(part, include_welds=True)
    with whole_or_nothing(out_path) as tmp:
        stats = adacpp.cad.stream_ngeom_to_glb(
            records,
            str(tmp),
            meshopt=meshopt,
            pipeline=pipeline,
            unit_scale=_unit_scale(part),
            **_stream_tess_params(),
        )
        stats.update(walk)
        _check_mesh_emit_stats(stats, "GLB")
        try:
            _add_design_extension(part, tmp)
        except Exception as exc:  # noqa: BLE001 - the geometry is written; its model data is a nicety
            logger.warning("native NGEOM->GLB: design extension not added: %s", exc)
    logger.info("native NGEOM->GLB: %s", stats)
    return stats


_GLB_MAGIC = b"glTF"
_GLB_JSON_CHUNK = b"JSON"


def _linear_to_srgb(c: float) -> float:
    if c <= 0.0:
        return 0.0
    if c >= 1.0:
        return 1.0
    return c * 12.92 if c <= 0.0031308 else 1.055 * c ** (1.0 / 2.4) - 0.055


def _match_scene_writer_materials(doc: dict) -> None:
    """Give the record writer's materials the colours the scene writer's carry.

    The C++ writer converts each colour from sRGB to linear before it writes ``baseColorFactor``
    (right for a STEP colour, which OCC's XCAF reads the same way); the scene writer writes an
    ada colour as it is, and the viewer's look -- its default grey, recolouring, highlights --
    is set against that. Undoing the conversion here makes an object the same colour whichever
    writer drew it. Black is drawn light grey, as the scene writer does."""
    from ada.visit.colors import color_dict

    grey = [c / 255.0 for c in color_dict["light-gray"]]
    for mat in doc.get("materials") or []:
        pbr = mat.get("pbrMetallicRoughness")
        factor = pbr.get("baseColorFactor") if isinstance(pbr, dict) else None
        if not isinstance(factor, list) or len(factor) != 4:
            continue
        rgb = [_linear_to_srgb(float(c)) for c in factor[:3]]
        if all(c == 0.0 for c in rgb):
            rgb = list(grey)
        pbr["baseColorFactor"] = [*(round(c, 6) for c in rgb), float(factor[3])]


def _match_scene_writer_nodes(doc: dict) -> None:
    """Drop the record writer's wrapper node, so that node ``k`` is the one ``draw_ranges_node<k>``
    names, as in the scene writer's GLB.

    The C++ writer puts every per-material mesh node under one meshless ``root`` node at index 0,
    which shifts the mesh nodes by one: the viewer reads ``draw_ranges_node<k>`` as node INDEX
    ``k`` (which objects have no colour of their own, what a selection highlights), so it looked
    one node off -- at the wrapper -- and found nothing. Materials get the scene writer's names
    (``mat<k>``) too."""
    nodes = doc.get("nodes") or []
    scenes = doc.get("scenes") or []
    if (
        nodes
        and "mesh" not in nodes[0]
        and nodes[0].get("name") == "root"
        and all(s.get("nodes") == [0] for s in scenes)
        and not doc.get("animations")
        and not doc.get("skins")
        and not any(0 in (n.get("children") or []) for n in nodes[1:])
    ):
        top = [c - 1 for c in nodes[0].get("children") or []]
        if not any(k in nodes[0] for k in ("matrix", "translation", "rotation", "scale")):
            del nodes[0]
            for n in nodes:
                if "children" in n:
                    n["children"] = [c - 1 for c in n["children"]]
            for s in scenes:
                s["nodes"] = top
    for i, mat in enumerate(doc.get("materials") or []):
        mat.setdefault("name", f"mat{i}")


def _match_scene_writer_hierarchy(doc: dict) -> None:
    """Give the record writer's ``id_hierarchy`` the shape the scene writer's has: the C++ writer
    puts a synthetic ``root`` above the model's own top part and writes parent ids as numbers;
    the scene writer's tree starts at the model (parent ``"*"``) and its parent ids are strings.
    Anything that addresses an element by its path below the model's root row (saved groups,
    element links, the selection tree) then reads the same tree from either writer."""
    for scene in doc.get("scenes") or []:
        h = (scene.get("extras") or {}).get("id_hierarchy")
        if not isinstance(h, dict):
            continue
        for k, v in h.items():
            if isinstance(v, list) and len(v) >= 2 and v[1] != "*":
                v[1] = str(v[1])
        roots = [k for k, v in h.items() if isinstance(v, list) and len(v) >= 2 and v[1] == "*"]
        if len(roots) != 1 or h[roots[0]][0] != "root":
            continue
        children = [k for k, v in h.items() if isinstance(v, list) and len(v) >= 2 and v[1] == str(roots[0])]
        if len(children) != 1:
            continue
        del h[roots[0]]
        h[children[0]][1] = "*"


def _add_undrawn_parts(doc: dict, part: Part) -> None:
    """Give the record writer's ``id_hierarchy`` the parts it has no record below. The C++ writer
    builds the tree from its records' paths, so a part that draws nothing (an empty one, or one
    holding only what is not drawn) was missing from it -- where the scene writer's tree lists every
    part of the model (``GraphStore.add_nodes_from_part``). Matched by name path below the model's
    root row, so a part already there keeps its id; each one added takes a new id."""
    for scene in doc.get("scenes") or []:
        h = (scene.get("extras") or {}).get("id_hierarchy")
        if not isinstance(h, dict):
            continue
        rows = {str(k): v for k, v in h.items() if isinstance(v, list) and len(v) >= 2}
        roots = [k for k, v in rows.items() if v[1] == "*"]
        if len(roots) != 1 or str(rows[roots[0]][0]) != str(part.name):
            continue
        by_parent: dict[str, dict[str, str]] = {}
        for k, v in rows.items():
            by_parent.setdefault(str(v[1]), {}).setdefault(str(v[0]), k)
        next_id = max((int(k) for k in rows if k.isdigit()), default=0) + 1

        def walk(p, pid: str) -> None:
            nonlocal next_id
            for child in p.parts.values():
                name = str(child.name)
                cid = by_parent.get(pid, {}).get(name)
                if cid is None:
                    cid = str(next_id)
                    next_id += 1
                    h[cid] = [name, pid]
                    by_parent.setdefault(pid, {})[name] = cid
                walk(child, cid)

        walk(part, roots[0])


def _add_design_extension(
    part: Part,
    glb_path: pathlib.Path,
    *,
    embed_metadata: bool = True,
    assembly_guid: str | None = None,
    asset_extras: dict | None = None,
    mass_cache: dict | None = None,
) -> None:
    """Give a native GLB the design block of its ``ADA_EXT_data`` the Python writer gives its own.

    The C++ emitter writes geometry, names and colours and leaves ``design_objects`` empty, which
    left a Genie model in the viewer without its groups, per-object properties and FEM concepts
    (masses, supports, loads, equipment) -- they exist only on the Python side. Only the JSON
    chunk is rewritten; the binary chunk is copied through.

    The GLB is in metres whatever the model's units, and the FEM concepts are in model
    coordinates, so a model in other units goes without them rather than with glyphs in the
    wrong place.
    """
    import json
    import struct

    from ada.visit.scene_handling.scene_from_part import build_design_data_extension

    data = glb_path.read_bytes()
    if len(data) < 20 or data[:4] != _GLB_MAGIC:
        raise ValueError("not a GLB")
    json_len, chunk_type = struct.unpack_from("<I4s", data, 12)
    if chunk_type != _GLB_JSON_CHUNK:
        raise ValueError("first GLB chunk is not JSON")
    doc = json.loads(data[20 : 20 + json_len].decode("utf-8"))
    _match_scene_writer_hierarchy(doc)
    _add_undrawn_parts(doc, part)
    _match_scene_writer_materials(doc)
    _match_scene_writer_nodes(doc)
    ada_ext = doc.setdefault("extensions", {}).setdefault("ADA_EXT_data", {})
    if not ada_ext.get("design_objects"):
        face_nodes = [n["name"] for n in doc.get("nodes", []) if "mesh" in n and n.get("name")]
        design = build_design_data_extension(
            part, face_nodes=face_nodes, embed_metadata=embed_metadata, mass_cache=mass_cache
        )
        if _unit_scale(part) != 1.0 and design.fem_concepts is not None:
            logger.info("native NGEOM->GLB: FEM concepts left out of a model not in metres")
            design.fem_concepts = None
        ada_ext["design_objects"] = [design.model_dump(mode="json", exclude_none=True)]
    if assembly_guid and not ada_ext.get("assembly_guid"):
        # The lineage anchor derived files (CAD GLB + FEA GLBs) are matched by, as the scene writer
        # stamps it.
        ada_ext["assembly_guid"] = assembly_guid
    if asset_extras:
        asset = doc.setdefault("asset", {})
        extras = asset.get("extras") or {}
        extras.update(asset_extras)
        asset["extras"] = extras
    used = doc.setdefault("extensionsUsed", [])
    if "ADA_EXT_data" not in used:
        used.append("ADA_EXT_data")

    def _plain(v):  # numpy scalars / arrays a take-off may carry
        tolist = getattr(v, "tolist", None)
        if callable(tolist):
            return tolist()
        raise TypeError(f"{type(v).__name__} is not JSON serializable")

    body = json.dumps(doc, separators=(",", ":"), default=_plain).encode("utf-8")
    body += b" " * (-len(body) % 4)  # JSON chunks pad with spaces
    rest = data[20 + json_len :]
    out = bytearray(_GLB_MAGIC)
    out += struct.pack("<II", 2, 12 + 8 + len(body) + len(rest))
    out += struct.pack("<I4s", len(body), _GLB_JSON_CHUNK)
    out += body
    out += rest
    glb_path.write_bytes(bytes(out))


def native_to_mesh(part: Part, out_path: str | pathlib.Path, fmt: str, *, pipeline: str = "libtess2") -> dict:
    """Write ``part`` to a binary STL / welded OBJ (``fmt``: ``"stl"`` | ``"obj"``) via adacpp's
    NGEOM-record tessellate+emit core. Output is metres regardless of the model units.
    Returns the audit dict."""
    if not native_mesh_writers_available():
        raise NativeExportUnsupported("adacpp with stream_ngeom_to_mesh is not importable")
    import adacpp

    out_path = pathlib.Path(out_path)
    records, walk = collect_ngeom_records(part, include_welds=True)
    with whole_or_nothing(out_path) as tmp:
        stats = adacpp.cad.stream_ngeom_to_mesh(
            records, str(tmp), fmt, pipeline=pipeline, unit_scale=_unit_scale(part), **_stream_tess_params()
        )
        stats.update(walk)
        _check_mesh_emit_stats(stats, fmt.upper())
    logger.info("native NGEOM->%s: %s", fmt.upper(), stats)
    return stats


def native_to_ifc(part: Part, out_path: str | pathlib.Path, schema: str = "IFC4X3_ADD2") -> dict:
    """Write ``part`` to IFC via adacpp's NGEOM-record emitter. Returns the audit dict."""
    if not native_ngeom_writers_available():
        raise NativeExportUnsupported("adacpp with stream_ngeom_to_ifc is not importable")
    import adacpp

    out_path = pathlib.Path(out_path)
    records, walk = collect_ngeom_records(part)
    with whole_or_nothing(out_path) as tmp:
        stats = adacpp.cad.stream_ngeom_to_ifc(records, str(tmp), schema=schema, unit_scale=_unit_scale(part))
        stats.update(walk)
        if stats.get("solids_skipped"):
            raise NativeExportUnsupported(
                f"native IFC emit skipped {stats['solids_skipped']} solid(s): {stats.get('drop_reasons')}"
            )
    logger.info("native NGEOM->IFC: %s", stats)
    return stats
