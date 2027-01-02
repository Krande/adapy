"""Native IFC reader: parse via adacpp's C++ IfcResolver (IfcNgeomStream), no ifcopenshell/OCC.

The geometry-shapes counterpart of ``ada.cadit.step.read.native_reader`` for IFC: iterate the native
per-product ``IfcNgeomStream`` (blob + meta = guid/color/transforms/instance_paths) and build the
Assembly's Part/ShapeProxy tree directly — lazy ShapeStore blobs, colour + spatial hierarchy resolved
in C++. Beams and plates the native member scan reads fully (``native_members``) come back as the
typed ``Beam`` / ``Plate`` the ifcopenshell reader would build; every other product is a shape. A product the
stream leaves out for a profile it does not know, or whose body has several items, is read with ifcopenshell
(``left_out_products``).
"""

from __future__ import annotations

import pathlib
from typing import Iterator


def native_adacpp_ifc_available() -> bool:
    """True if adacpp's native per-product IFC->NGEOM stream is importable."""
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "IfcNgeomStream")
    except Exception:
        return False


def _native_ifc_products(
    ifc_path: str | pathlib.Path, as_read: bool = True, stats: dict | None = None
) -> Iterator[tuple]:
    """Yield ``(ngeom_blob, name, guid, color, world_matrices, instance_paths)`` per IFC product.

    ``name`` is the product's own ``IfcRoot.Name`` (the deepest instance-path level, as the STEP
    reader names a solid after its owning product), falling back to the stream's id; ``guid`` is
    its ``GlobalId`` (empty when the file states none).

    The stream's geometry is in the file's length unit. With ``as_read`` (the default), as the
    reader uses it: a file not in metres gets its unit scale folded into each world matrix, so the
    product sits in metres as the ifcopenshell reader puts it (the blob itself is not touched), and
    the spatial path is kept for every product, placed or not, since it is the product's place in
    the IFC spatial structure. ``as_read=False`` yields the stream as it comes.

    ``stats``, when given, receives the stream's ``products_total`` and ``products_skipped`` (the
    products it could not turn into geometry) once the stream is exhausted."""
    import adacpp
    import numpy as np

    from ada.cadit.step.read.native_reader import decode_step_root_meta

    stream = adacpp.cad.IfcNgeomStream(str(ifc_path))
    scale = float(getattr(stream, "unit_scale", 1.0) or 1.0) if as_read else 1.0
    s = np.diag([scale, scale, scale, 1.0]) if abs(scale - 1.0) > 1e-12 else None
    for nbytes, meta in stream:
        # str: this reader gives names as text, and decoding one again changes what looks like a directive
        name, color, mats, paths = decode_step_root_meta(meta, str)
        if not as_read:
            yield nbytes, name, (meta.guid or ""), color, mats, paths
            continue
        raw_paths = [tuple(p) for p in meta.instance_paths]
        if s is not None:
            mats = [s @ m for m in mats] if mats else [s.copy()]
            paths = raw_paths
        elif not paths and raw_paths and len(raw_paths) == 1:
            # Unplaced, but inside the spatial structure: keep the path (the transform stays
            # identity) so the tree survives a read and a native write.
            paths = raw_paths
            mats = [np.eye(4)]
        yield nbytes, name, (meta.guid or ""), color, mats, paths
    if stats is not None:
        for key in ("products_total", "products_skipped"):
            stats[key] = int(getattr(stream, key, 0) or 0)


def native_stream_read_ifc_blobs(ifc_path: str | pathlib.Path) -> Iterator[tuple]:
    """Yield ``(ngeom_blob, gid, color, world_matrices, instance_paths)`` per IFC product WITHOUT
    hydrating the geometry — the foundation of the lazy ShapeStore native IFC import. The C++
    ``StepRootMeta`` is shared with the STEP path, so ``decode_step_root_meta`` decodes it; the IFC
    GlobalId (``meta.guid``) is preferred as the shape id when present."""
    for nbytes, name, guid, color, mats, paths in _native_ifc_products(ifc_path, as_read=False):
        yield nbytes, (guid or name), color, mats, paths


def _native_members_by_guid(
    ifc_path, classes: dict[str, str] | None = None, others: dict[str, dict] | None = None
) -> dict[str, dict]:
    """The member scan's beam/plate records by GlobalId, or {} where the installed adacpp scan
    cannot state a member fully (no structural fields): a member rebuilt from its axis alone would
    be a lesser object than the shape it replaces. ``classes``, when given, is filled with every
    scanned product's IFC class by GlobalId (also where no member is rebuilt). ``others``, when
    given, is filled with the scan record of every product that is NOT rebuilt as a member (a
    proxy, a pipe segment, a member the scan cannot state fully): its property sets and material
    still belong on the shape the reader makes of it."""
    from ada.cadit.ifc.read.native_members import (
        _BEAM_CLASSES,
        _PLATE_CLASSES,
        native_members_available,
        scan_ifc_members,
    )

    if not native_members_available():
        return {}
    out: dict[str, dict] = {}
    complete = True
    for rec in scan_ifc_members(ifc_path):
        guid = rec.get("guid")
        cls = (rec.get("ifc_class") or "").upper()
        if classes is not None and guid and cls:
            classes[guid] = cls
        is_member = cls in _BEAM_CLASSES or cls in _PLATE_CLASSES
        if "cuts" not in rec:
            complete = False
            if classes is None and others is None:
                return {}
        elif guid and is_member:
            out[guid] = rec
            continue
        if others is not None and guid:
            others[guid] = rec
    if not complete and others is not None:
        others.update(out)  # no member is rebuilt: every record dresses a shape
    return out if complete else {}


def _dress_shape_kwargs(rec: dict | None, materials: dict) -> dict:
    """The ``Shape`` keyword arguments a scan record gives a product read as a shape: its property
    sets as ``metadata`` (as the ifcopenshell reader puts them, ``get_ifc_property_sets``) and its
    material where the file states one."""
    if not rec:
        return {}
    from ada.cadit.ifc.read.native_members import _material_for, member_metadata

    out: dict = {}
    meta = member_metadata(rec)
    if meta:
        out["metadata"] = meta
    if rec.get("material"):
        try:
            out["material"] = _material_for(rec, materials)
        except Exception:  # noqa: BLE001 - an unreadable material leaves the shape's default
            pass
    return out


def native_read_ifc_into(
    assembly, ifc_path: str | pathlib.Path, *, product_tree: bool = True, members: bool = True
) -> int:
    """Populate ``assembly`` with a Part/ShapeProxy tree from the native IFC reader. Returns the
    number of objects added. Lazy ShapeStore by default (``Config().cad_lazy_shape_store``); the eager
    fallback hydrates each blob to a ``Geometry``.

    ``members``: a beam or plate the native member scan reads fully (its section, cuts, material and
    property sets) is added as that ``Beam`` / ``Plate`` -- the object the ifcopenshell reader would
    build -- in place of its shape. A product the scan cannot rebuild stays a shape."""
    from ada.api.shapes import ShapeProxy, ShapeStore
    from ada.api.spatial import Part
    from ada.cadit.ifc.read.faceted_bodies import faceted_bodies
    from ada.cadit.ifc.read.left_out_products import (
        SeveralItems,
        add_left_out,
        read_several_items,
    )
    from ada.cadit.ifc.read.native_members import member_object
    from ada.cadit.ngeom.faceted import is_face_set_of
    from ada.config import Config, logger

    classes: dict[str, str] = {}
    # Scan records of the products read as shapes: their property sets and material dress the shape.
    others: dict[str, dict] = {}
    by_guid = _native_members_by_guid(ifc_path, classes, others if members else None)
    if not members:
        others.update(by_guid)
        by_guid = {}
    # The IFC class of every product the scan saw, by GlobalId: lets a caller tell a structural
    # member left as a shape from a product that is a shape in any reader.
    assembly._native_ifc_classes = classes
    materials: dict = {}
    places: dict = {}

    # Lazy store retains each product's NGEOM blob (the zero-copy ndarray view the C++ IfcNgeomStream
    # yields — no memcpy) and, when cad_shape_store_compress is on, zlib-compresses it in place to cut
    # resident memory — same as the STEP native reader (part.py).
    store = ShapeStore(compress=Config().cad_shape_store_compress) if Config().cad_lazy_shape_store else None
    asm_parts: dict[tuple, Part] = {}

    def _tree_parent(paths):
        # Mirror the STEP reader's _tree_parent: intermediate path levels become nested Parts
        # (reusing same-name siblings); the last level is the solid's own product (excluded).
        path = paths[0] if paths else None
        if not path or len(path) <= 1:
            return assembly
        parent = assembly
        name_path: tuple = ()
        # An IFC spatial path starts at the IfcProject, which is the assembly itself (the
        # ifcopenshell reader makes no Part of it either).
        levels = path[1:-1] if len(path) > 2 else []
        for level in levels:
            pname = (level[1] if level[1] else f"asm_{level[0]}") if isinstance(level, (tuple, list)) else str(level)
            name_path += (pname,)
            p = asm_parts.get(name_path)
            if p is None:
                existing = parent._parts.get(pname)
                p = existing if existing is not None else parent.add_part(Part(pname))
                asm_parts[name_path] = p
            parent = p
        return parent

    n = replaced = 0
    faceted = faceted_bodies(ifc_path)
    several = SeveralItems() if faceted.all else read_several_items(ifc_path, faceted.faces)
    in_stream: set[str] = set()
    stream_stats: dict = {}
    undecodable: list[str] = []
    for i, (blob, pname, guid, color, mats, paths) in enumerate(_native_ifc_products(ifc_path, stats=stream_stats)):
        if guid in several.objects:
            replaced += 1  # the stream has the faces of all its items in one face set
            continue
        parent = _tree_parent(paths) if product_tree else assembly
        in_stream.add(guid)
        rec = by_guid.pop(guid, None) if guid else None
        faces = faceted.faces.get(guid)
        if faces and is_face_set_of(blob, sum(faces)):
            others.setdefault(guid, rec or {})
            dressed = _dress_shape_kwargs(others[guid], materials)
            parent.add_shape(_shape_of_solids(blob, faces, pname or guid, guid, color, mats, store, dressed))
            n += 1
            continue
        if rec is not None:
            try:
                obj = member_object(rec, materials, places)
            except Exception as exc:  # noqa: BLE001 - not rebuildable: keep the product as its shape
                logger.debug(f"native IFC reader: member {rec.get('name')!r} kept as a shape ({exc})")
                obj = None
            if obj is not None:
                if color is not None:
                    obj.color = color
                parent.add_object(obj)
                n += 1
                continue
        # Named after the product, as the ifcopenshell reader names it, so an object keeps its name
        # through a write/read round-trip; the GlobalId rides as the shape's guid. A product the
        # file leaves unnamed falls back to its GlobalId, then to a positional name.
        name = pname or guid or f"{assembly.name}_{i}"
        ident = {"guid": guid} if guid else {}
        if rec is not None:
            others.setdefault(guid, rec)  # a member that could not be rebuilt keeps its sets
        ident.update(_dress_shape_kwargs(others.get(guid) if guid else None, materials))
        if store is not None:
            idx = store.add_blob(blob, gid=name, color=color, transforms=(mats or None), instance_paths=(paths or None))
            shp = ShapeProxy(name, store, idx, color=color, **ident)
        else:
            from ada.api.primitives import Shape
            from ada.cadit.ngeom.deserialize import deserialize_geometries
            from ada.geom import Geometry

            dec = deserialize_geometries(blob)
            if not dec:
                undecodable.append(name)
                continue
            shp = Shape(
                name,
                Geometry(
                    id=name, geometry=dec[0][1], color=color, transforms=(mats or None), instance_paths=(paths or None)
                ),
                color=color,
                **ident,
            )
        parent.add_shape(shp)
        n += 1
    if stream_stats.get("products_skipped", 0) or several.objects:
        added, unreadable = add_left_out(
            ifc_path,
            in_stream,
            lambda path: _tree_parent([("", *path, "")]) if product_tree else assembly,
            several,
        )
        n += added
        if added + unreadable > replaced:
            stream_stats["read_otherwise"] = added + unreadable - replaced
    _report_left_out(assembly, ifc_path, stream_stats, undecodable)
    return n


def _shape_of_solids(blob, faces: tuple[int, ...], name: str, guid: str, color, mats, store, dressed: dict):
    """The shape of a body of several faceted solids, of so many ``faces`` each, in metres as the other reader has it:
    its one place is the placement of the object, not an instance of it."""
    import numpy as np

    from ada import Placement
    from ada.api.shapes import ShapeProxy, ShapeStore

    place = np.array(mats[0], dtype=float) if mats else np.eye(4)
    scale = float(np.linalg.norm(place[:3, 0]))  # the length unit of the file, in the matrices of this reader
    scale = 1.0 if abs(scale - 1.0) < 1e-9 else scale
    place[:3, :3] /= scale
    store = ShapeStore() if store is None else store
    index = store.add_blob(blob, gid=guid, color=color, scale=scale, solids=faces)
    opacity = 1.0 if color is None else color.opacity
    return ShapeProxy(
        name,
        store,
        index,
        guid=guid,
        color=color,
        opacity=opacity,
        placement=Placement.from_4x4_matrix(place),
        **dressed,
    )


def _report_left_out(assembly, ifc_path, stream_stats: dict, undecodable: list[str]) -> None:
    """Say what the read left out. The stream skips a product it cannot turn into geometry, and the
    eager path one whose blob decodes to nothing: neither used to leave any sign, so a model read
    natively could be short of products with nothing to tell it from a complete one. The counts are
    kept on the assembly (``_native_ifc_read_stats``) and reported as omissions (logged, and
    collected by ``ada convert`` or a ``report_file``)."""
    from ada.fem.formats import conversion_report

    skipped = max(stream_stats.get("products_skipped", 0) - stream_stats.get("read_otherwise", 0), 0)
    assembly._native_ifc_read_stats = {**stream_stats, "undecodable": len(undecodable)}
    report = conversion_report.current()
    source = pathlib.Path(ifc_path).name
    if skipped:
        report.omitted(
            "native IFC reader",
            "IfcProduct",
            source,
            f"{skipped} of {stream_stats.get('products_total', '?')} product(s) not read: no geometry the native "
            "reader can build (the ifcopenshell reader may read them)",
            count=skipped,
        )
    if undecodable:
        report.omitted(
            "native IFC reader",
            "IfcProduct",
            undecodable[0],
            f"{len(undecodable)} product(s) whose geometry decoded to nothing were not added",
            count=len(undecodable),
            products=undecodable[:10],
        )
