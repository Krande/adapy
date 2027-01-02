from __future__ import annotations

import os
from typing import TYPE_CHECKING

import ifcopenshell.geom

from ada import Shape
from ada.cadit.ifc.read.geom.geom_reader import get_product_definitions
from ada.cadit.ifc.read.geom.placement import (
    get_local_placement,
    placement_from_ifc_4x4,
)
from ada.cadit.ifc.read.read_color import get_product_color
from ada.config import Config, logger
from ada.geom import Geometry
from ada.geom.scaling import scale_item

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


#: The classes read as a Wall, or as a shape
WALL_CLASSES = ("IfcWall", "IfcWallStandardCase")


def import_ifc_shape(product: ifcopenshell.entity_instance, name, ifc_store: IfcStore, force_geom: bool = False):
    """The generic ``Shape`` of a product, with its own body, placement and colour.

    ``force_geom`` reads the body also where ``ifc.import_shape_geom`` is off."""
    logger.info(f'importing Shape "{name}"')

    color = get_product_color(product, ifc_store.f)

    geom = None
    occ_body = None
    blob_rec = None
    if Config().ifc_import_shape_geom or force_geom:
        geom, occ_body, blob_rec = _read_shape_geometry(product, color, ifc_store)
    if getattr(product, "HasOpenings", None) and (occ_body is not None or blob_rec is not None):
        # The IFC kernel and the native stream cut the openings out of the body, and the stream leaves out a product
        # with one it cannot read. What the Python reader makes (``geom``) is the body without them.
        ifc_store.cut_bodies.add(product.id())

    extra_opts = {}
    # Only apply the IFC local placement when we keep the native (parametric) geometry, which is
    # expressed in the product's local coordinates. The kernel fallback below bakes world
    # coordinates into the OCC body (``USE_WORLD_COORDS``), so re-applying the placement there would
    # double-transform it. ``get_local_placement`` returns the full world 4x4 regardless of whether
    # the ObjectPlacement is relative (PlacementRelTo chain) or ABSOLUTE — an absolute placement can
    # still carry a non-identity rotation (e.g. an IfcBeam that fell through to the shape importer,
    # with its extrusion axis rotated into the world frame), so it must be applied too. Gating on
    # PlacementRelTo dropped those rotations and rendered the product on the wrong world axis.
    if occ_body is None:
        obj_placement = product.ObjectPlacement
        if obj_placement is not None:
            extra_opts["placement"] = placement_from_ifc_4x4(get_local_placement(obj_placement))

    common = dict(
        guid=product.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
        color=color,
        opacity=color.opacity if color is not None else 1.0,
        **extra_opts,
    )

    if (geom is not None or blob_rec is not None) and Config().cad_lazy_shape_store:
        # Lazy shape store (default on): keep the geometry as one compact blob and
        # mint a ShapeProxy that hydrates on demand — large IFC imports stop holding
        # every product's ada.geom tree. Python-native geometry pickles losslessly
        # (bool_operations, half-space operands, parametric profiles); products the
        # Python readers can't resolve keep the adacpp IfcNgeomStream NGEOM buffer
        # as-arrived (zero-copy, tessellation fast-path capable). Kernel-fallback
        # products (occ_body) stay eager Shapes: their geometry is the transient
        # OCC body, and there is nothing heavy retained to avoid.
        from ada.api.shapes import ShapeProxy, ShapeStore

        store = getattr(ifc_store, "_lazy_shape_store", None)
        if store is None:
            store = ShapeStore(compress=Config().cad_shape_store_compress)
            ifc_store._lazy_shape_store = store
        if geom is not None:
            idx = store.add_geometry(geom)
        else:
            blob, meta, *faces_of_each = blob_rec
            # The stream reads the file on disk: the buffer and the transform are in ITS length
            # unit, also when ``ifc_store.f`` was converted to the model's.
            unit_scale = ifc_store.source_unit_scale
            # meta.transforms is the composed world placement (column-major 16-float,
            # like the STEP path); a single instance becomes the Shape placement so
            # downstream behaves exactly like the eager IFC path (local geometry +
            # Placement). Multi-instance products were filtered out at lookup time.
            if len(meta.transforms) == 1:
                import numpy as np

                mat = np.array(meta.transforms[0], dtype=float).reshape(4, 4, order="F")
                mat[:3, 3] *= unit_scale
                common["placement"] = placement_from_ifc_4x4(mat)
            cut = _cut_body(blob) if product.id() in ifc_store.cut_bodies else None
            if cut is None:
                solids = faces_of_each[0] if faces_of_each else None
                idx = store.add_blob(blob, gid=product.GlobalId, color=color, scale=unit_scale, solids=solids)
            else:
                idx = store.add_geometry(Geometry(product.GlobalId, scale_item(cut, unit_scale), color))
        return ShapeProxy(name, store, idx, **common)

    shape = Shape(name, geom=geom, **common)

    # Assign the kernel-built OCC body to the transient cache explicitly rather than via
    # the constructor: the constructor only routes ``geom`` to ``_occ_cache`` when the
    # *active* backend recognises it as a shape handle, which is false under adacpp (the
    # body is always a pythonocc TopoDS from IfcOpenShell). The tessellator/exporters read
    # ``_occ_cache`` and adopt a foreign OCC body across the kernel boundary as needed.
    if occ_body is not None:
        shape._occ_cache = occ_body

    return shape


def _read_shape_geometry(product: ifcopenshell.entity_instance, color, ifc_store: IfcStore = None):
    """Resolve a product's body geometry, preferring adapy's native (parametric) reader.

    ``blob_rec`` has a third entry where the buffer is of several faceted solids: the number of faces of each.

    Returns ``(geom, occ_body, blob_rec)``: a native :class:`~ada.geom.Geometry` when
    every body item is a type adapy reads natively; else ``blob_rec = (ngeom_buffer,
    meta)`` from adacpp's dep-free ``IfcNgeomStream`` when it resolved the product
    (B-reps and analytic solids, kernel-free and lazily storable); else ``occ_body``,
    a world-placed OCC ``TopoDS`` built by the IfcOpenShell geometry kernel. The kernel
    fallback is what lets ``ifc.import_shape_geom`` be on by default: any IFC geometry
    representation still imports, just as a faceted B-rep rather than a parametric one.
    ``(None, None, None)`` only when no geometry can be produced at all (logged)."""
    if product.Representation is None:
        return None, None, None

    # Plain manifold-solid B-reps (IfcAdvancedBrep / IfcFacetedBrep, no boolean/CSG) are heavy and
    # have an exact, kernel-free adacpp IfcNgeomStream form: under the lazy store, prefer that
    # compact zero-copy ngeom blob over the Python reader's ClosedShell, which would pickle the whole
    # ada.geom face tree into the store — exactly the object graph the store exists to avoid.
    # Parametric / boolean / mapped products fall through to the Python-first path below so their
    # bool_operations / profiles survive. If adacpp can't resolve it, blob_rec is None and we fall
    # through unchanged.
    if ifc_store is not None and Config().cad_lazy_shape_store and _is_plain_brep_body(product):
        blob_rec = _native_geom_blob(product, ifc_store)
        if blob_rec is not None:
            return None, None, blob_rec

    several = ifc_store is not None and len(all_items(product)) > 1
    if several and Config().cad_lazy_shape_store and (faces := _faces_of_faceted_items(product)):
        from ada.cadit.ngeom.faceted import is_face_set_of

        blob_rec = _native_geom_blob(product, ifc_store)
        if blob_rec is not None and is_face_set_of(blob_rec[0], sum(faces)):
            ifc_store.read_as_one.add(product.id())
            return None, None, (*blob_rec, faces)

    geometries = python_geometries(product)
    if several and reads_as_one(product, geometries):
        ifc_store.read_as_one.add(product.id())
        if _needs_cut_body(product) and (blob_rec := _native_geom_blob(product, ifc_store)) is not None:
            return None, None, blob_rec
    if geometries:
        geometry = geometries[0]
        # A boolean result (e.g. IfcBooleanClippingResult) already comes back as a Geometry
        # carrying its bool_operations — adopt the product's guid/color rather than re-wrap.
        if isinstance(geometry, Geometry):
            geometry.id = product.GlobalId
            geometry.color = color
            return geometry, None, None
        return Geometry(product.GlobalId, geometry, color), None, None

    # Only fall back to the kernel for products that carry a *Body* representation, i.e. an
    # actual solid/surface to render. Curve-only products (e.g. IfcAlignmentSegment, whose
    # representation is an "Axis") have no body geometry, and the IfcOpenShell kernel can
    # spin effectively forever evaluating such curves (IfcCurveSegment runs a 9000-iter
    # root-find per sample point) — an uninterruptible C++ hang that no Python timeout can
    # break. The native reader already restricts itself to "Body" items, so this keeps the
    # fallback aligned with it.
    if not _has_body_representation(product):
        return None, None, None

    # Between the Python-native readers and the OCC kernel: adacpp's dep-free native IFC
    # resolver (advanced/faceted B-reps + analytic solids the Python readers don't cover).
    blob_rec = _native_geom_blob(product, ifc_store)
    if blob_rec is not None:
        return None, None, blob_rec

    occ_body = _kernel_occ_shape(product)
    if occ_body is None:
        logger.warning(f"No geometry could be produced for product {product}")
    return None, occ_body, None


def python_geometries(product: ifcopenshell.entity_instance) -> list:
    """The body of a product as the Python reader makes it, without its openings, or nothing where it makes none that
    stands for all of the body: the native stream or the IFC kernel then makes it, and cuts the openings out itself."""
    try:
        geometries = get_product_definitions(product)
    except NotImplementedError as e:
        logger.debug(f"native IFC geom reader unsupported for {product.is_a()}; using kernel fallback ({e})")
        geometries = []

    if len(geometries) > 1:
        # One Shape carries one geometry, so taking geometries[0] would silently drop the rest.
        folded = _of_all_items(product, geometries)
        if folded is None:
            logger.debug(f"product {product.is_a()} has {len(geometries)} Body geometries; kernel fallback")
        geometries = [] if folded is None else [folded]
    return geometries


def _needs_cut_body(product: ifcopenshell.entity_instance) -> bool:
    """Whether a body of several items has an opening the reader cannot state. The native stream cuts some of those, such
    as a revolved one, out of a body of B-reps, and the object is read with that body where there is one."""
    from .read_openings import openings_are_read

    return bool(getattr(product, "HasOpenings", None)) and not openings_are_read(product)


def _of_all_items(product, geometries: list) -> Geometry | None:
    """One geometry of all Body items of a product, or None to leave it to the native stream or the IFC kernel: the
    instances of one mapped source as one geometry in several places, anything else as one body of all items."""
    from ada.cadit.ifc.read.geom.geom_reader import mapped_instance_group
    from ada.cadit.ifc.read.geom.several_items import is_union, one_body

    instances = mapped_instance_group(product)
    if instances is not None and not getattr(product, "HasOpenings", None):
        return instances
    # An opening is one cut in the world, which no one place of several has for all
    body = one_body(body_items(product), geometries, product.GlobalId)
    if body is not None and is_union(body):
        name = product.Name or product.GlobalId
        logger.info(f'the {len(geometries)} solids of "{name}" are read as one body, their union')
    return body or instances


def reads_as_union(product: ifcopenshell.entity_instance) -> bool:
    """Whether several solids of a product are read as one body, their union, so that what they share is in it once"""
    from ada.cadit.ifc.read.geom.several_items import is_union

    geometries = python_geometries(product)
    return bool(geometries) and is_union(geometries[0]) and len(geometries[0].transforms or ()) < 2


def reads_as_one(product: ifcopenshell.entity_instance, geometries: list) -> bool:
    """Whether ``geometries``, those of :func:`python_geometries`, are one body of several items, not the instances of
    one mapped item"""
    from ada.cadit.ifc.read.geom.several_items import is_union

    if not geometries or len(all_items(product)) < 2:
        return False
    return is_union(geometries[0]) or len(getattr(geometries[0], "transforms", None) or ()) < 2


def _native_geom_blob(product: ifcopenshell.entity_instance, ifc_store: IfcStore):
    """``(ngeom_buffer, meta)`` for a product from adacpp's ``IfcNgeomStream``, or
    ``None``, in the length unit of the file on disk (``IfcStore.source_unit_scale``).
    The whole file is scanned ONCE per store on first need (guid-keyed map; buffers
    retained zero-copy as they arrive). Multi-instance (mapped-item) products
    are excluded — the lazy Shape path models one placement per Shape."""
    if ifc_store is None or not Config().cad_lazy_shape_store:
        return None
    path = getattr(ifc_store, "ifc_file_path", None)
    if path is None:
        return None
    cache = getattr(ifc_store, "_native_geom_blobs", None)
    if cache is None:
        cache = {}
        try:
            import adacpp

            stream = adacpp.cad.IfcNgeomStream(str(path))
            for blob, meta in stream:
                if meta.guid and len(meta.transforms) <= 1:
                    cache[meta.guid] = (blob, meta)
        except (ImportError, AttributeError):
            pass  # no adacpp / build predates IfcNgeomStream
        except Exception as exc:  # noqa: BLE001 - a native scan failure must not break the import
            logger.warning("native IFC NGEOM scan failed (%s); using the kernel fallback", exc)
            cache = {}
        ifc_store._native_geom_blobs = cache
    return cache.get(product.GlobalId)


def _cut_body(blob):
    """The body of an NGEOM buffer as a ``BooleanResult`` of solids, or None where it is none, or a face set in it is
    not closed: the buffer is then kept as it is.

    The buffer has the faces of all B-rep items of a product in one face set. A cut takes a solid."""
    from ada.cadit.ngeom.deserialize import (
        NgeomDecodeError,
        closed_shells,
        deserialize_geometries,
    )
    from ada.geom.booleans import BooleanResult, BoolOpEnum
    from ada.geom.solids import AdvancedBrep, FacetedBrep
    from ada.geom.surfaces import ClosedShell, ConnectedFaceSet, Face

    def solid(g):
        if isinstance(g, BooleanResult):
            return BooleanResult(solid(g.first_operand), solid(g.second_operand), g.operator)
        if not isinstance(g, (ClosedShell, ConnectedFaceSet)):
            return g
        whole = None
        for shell in closed_shells(g):
            item = (FacetedBrep if all(type(f) is Face for f in shell.cfs_faces) else AdvancedBrep)(shell)
            whole = item if whole is None else BooleanResult(whole, item, BoolOpEnum.UNION)
        return whole

    try:
        ((_, root),) = deserialize_geometries(bytes(blob))
        return solid(root) if isinstance(root, BooleanResult) else None
    except (NgeomDecodeError, ValueError) as exc:
        logger.debug(f"a body with openings is kept as it was read: {exc}")
        return None


def _has_body_representation(product: ifcopenshell.entity_instance) -> bool:
    rep = getattr(product, "Representation", None)
    if rep is None:
        return False
    return any(r.RepresentationIdentifier == "Body" for r in rep.Representations)


# IfcManifoldSolidBrep subtypes adacpp's IfcNgeomStream reproduces exactly and compactly. is_a()
# matches the WithVoids subtypes too; if adacpp can't resolve one, _native_geom_blob returns None and
# the caller falls through to the Python reader, so listing the base types is safe.
_BREP_BODY_TYPES = ("IfcAdvancedBrep", "IfcFacetedBrep")


def _is_plain_brep_body(product: ifcopenshell.entity_instance) -> bool:
    """True when the item of the product's Body representation is a plain manifold-solid B-rep
    (IfcAdvancedBrep / IfcFacetedBrep) — i.e. no boolean/CSG or parametric/mapped item that the
    Python reader must own to preserve bool_operations / profiles — and there is one: the blob has the
    faces of several in one face set, which is no solid. Such bodies route to the adacpp
    ngeom blob instead of pickling a ClosedShell tree into the lazy store. A product with openings
    is not plain: the native stream cuts them out of the body, and the reader adds them to the
    object as booleans, so they would be cut twice."""
    if getattr(product, "HasOpenings", None):
        return False
    rep = getattr(product, "Representation", None)
    if rep is None:
        return False
    body = next((r for r in rep.Representations if r.RepresentationIdentifier == "Body"), None)
    if body is None or len(body.Items) != 1:
        return False
    return any(body.Items[0].is_a(t) for t in _BREP_BODY_TYPES)


def _faces_of_faceted_items(product: ifcopenshell.entity_instance) -> tuple[int, ...] | None:
    """The number of faces of each item of a body of several plain IfcFacetedBrep without openings, else None. The
    stream's buffer and these numbers state its solids, without a Python object for each point of them."""
    if getattr(product, "HasOpenings", None) or product.Representation is None:
        return None
    bodies = [r for r in product.Representation.Representations if r.RepresentationIdentifier == "Body"]
    if len(bodies) != 1 or len(bodies[0].Items) < 2 or any(i.is_a() != "IfcFacetedBrep" for i in bodies[0].Items):
        return None
    return tuple(len(item.Outer.CfsFaces) for item in bodies[0].Items)


def _kernel_occ_shape(product: ifcopenshell.entity_instance):
    """Build a world-placed OCC ``TopoDS`` for a product via the IfcOpenShell geometry
    kernel. Universal fallback for representation types adapy has no native reader for.
    Returns ``None`` (logged) if the kernel can't process the product."""
    import platform

    # The IfcOpenShell OCC kernel (create_shape) aborts the whole process (SIGABRT) on macOS
    # for some representations (e.g. mapped items) — an uncatchable native crash. Skip the
    # kernel fallback there: products with no native reader come back without geometry instead
    # of taking down the interpreter. Natively-read geometry never hits this path, so on macOS
    # only kernel-only representations degrade to no-geom. Override with ADA_IFC_MACOS_KERNEL=1.
    if platform.system() == "Darwin" and os.getenv("ADA_IFC_MACOS_KERNEL") not in ("1", "true", "True"):
        logger.warning(
            f"Skipping IfcOpenShell kernel geometry on macOS for {product} (known native crash; "
            "set ADA_IFC_MACOS_KERNEL=1 to force)"
        )
        return None

    import ifcopenshell.geom

    settings = ifcopenshell.geom.settings()
    settings.set(settings.USE_PYTHON_OPENCASCADE, True)
    settings.set(settings.USE_WORLD_COORDS, True)
    # the kernel answers in metres unless told to keep the length unit of the (converted) file
    settings.set("convert-back-units", True)
    try:
        return ifcopenshell.geom.create_shape(settings, product).geometry
    except Exception as e:  # IfcOpenShell raises RuntimeError for unprocessable geometry
        logger.warning(f"IfcOpenShell kernel could not build geometry for {product}: {e}")
        return None


def body_items(product: ifcopenshell.entity_instance) -> list:
    """The items of all Body representations of a product, in the order the Python reader takes them"""
    representations = product.Representation.Representations if product.Representation else ()
    return [item for r in representations if r.RepresentationIdentifier == "Body" for item in r.Items]


def all_items(product: ifcopenshell.entity_instance) -> list:
    """The items of a body as :func:`body_items` has them, or those of the source where it is one mapped item"""
    items = body_items(product)
    if len(items) == 1 and items[0].is_a("IfcMappedItem"):
        return list(items[0].MappingSource.MappedRepresentation.Items)
    return items


def _body_items(product: ifcopenshell.entity_instance) -> list:
    if product.Representation is None:
        return []
    for rep in product.Representation.Representations:
        if rep.RepresentationIdentifier == "Body":
            return list(rep.Items)
    return []


def import_ifc_sphere(product: ifcopenshell.entity_instance, name, ifc_store: IfcStore):
    """Import a product whose body is a single ``IfcSphere`` as a ``PrimSphere``.

    Returns ``None`` if the product is not a plain sphere (so callers can fall
    through to the generic shape importer).
    """
    items = _body_items(product)
    if len(items) != 1 or not items[0].is_a("IfcSphere"):
        return None

    from ada.api.primitives import PrimSphere

    sphere = items[0]
    center = tuple(float(x) for x in sphere.Position.Location.Coordinates)
    color = get_product_color(product, ifc_store.f)

    extra_opts = {}
    obj_placement = product.ObjectPlacement
    if obj_placement is not None and obj_placement.PlacementRelTo:
        extra_opts["placement"] = placement_from_ifc_4x4(get_local_placement(obj_placement))

    # A sphere-bodied product marked MassPoint reads back as MassPoint (mass from properties).
    if product.ObjectType == "MassPoint":
        from ada.api.mass import MassPoint

        from .reader_utils import get_ifc_property_sets

        mass = get_ifc_property_sets(product).get("Properties", {}).get("mass", 0.0)
        return MassPoint(
            name,
            center,
            float(mass),
            radius=float(sphere.Radius),
            **{k: v for k, v in extra_opts.items() if k == "placement"},
        )

    return PrimSphere(
        name,
        center,
        float(sphere.Radius),
        guid=product.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
        color=color,
        opacity=color.opacity if color is not None else 1.0,
        **extra_opts,
    )
