from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from ada.base.changes import ChangeAction
from ada.cadit.ifc.read.read_physical_objects import import_physical_ifc_elem
from ada.cadit.ifc.read.reader_utils import (
    add_to_assembly,
    get_ifc_property_sets,
    get_parent,
    resolve_name,
)
from ada.config import logger
from ada.fem.formats import conversion_report

from .read_materials import MaterialImporter
from .read_parts import PartImporter

if TYPE_CHECKING:
    from ada import Part
    from ada.cadit.ifc.store import IfcStore


def _skipped(product, name, why) -> None:
    """Say that ``product`` could not be read: in the log, and to whoever collects what a conversion leaves out."""
    logger.warning(f'Skipping product "{name}" (#{product.id()}, {product.is_a()}): {why}')
    if conversion_report.is_collecting():
        conversion_report.current().omitted("ifc reader", product.is_a(), name, f"could not be read ({why})")


def _holds_anything(part: Part) -> bool:
    return bool(part.parts or part.welds) or any(True for _ in part.get_all_physical_objects(sub_elements_only=True))


@dataclass
class IfcReader:
    ifc_store: IfcStore

    def load_spatial_hierarchy(self):
        pi = PartImporter(self.ifc_store)
        pi.load_hierarchies()

    def load_materials(self):
        mi = MaterialImporter(self.ifc_store)
        mi.load_ifc_materials()

    def load_systems(self):
        """Reconstruct pipes from the elements that group their segments.

        A Pipe is written as an IfcDistributionSystem grouping its IfcPipeSegment/IfcPipeFitting
        members (which the per-product pass skips). Build one Pipe per system from its members and
        add it to the spatial element the system services. Any other IfcSystem of such segments is
        read the same way, and a segment in more than one system belongs to the first. Earlier
        versions wrote a Pipe as an IfcSpatialZone containing them: that zone is the Pipe, and not a
        Part as well, unless its Part holds anything else."""
        from .read_pipe import PIPE_SEGMENT_CLASSES, contained_elements, is_pipe_zone

        f = self.ifc_store.f
        assembly = self.ifc_store.assembly

        read = set()
        for system in f.by_type("IfcSystem"):
            members = []
            for rel in system.IsGroupedBy or []:
                members.extend(rel.RelatedObjects)
            seg_products = [m for m in members if m.is_a() in PIPE_SEGMENT_CLASSES and m.id() not in read]
            if not seg_products:
                continue
            read.update(m.id() for m in seg_products)

            parent = self._resolve_system_parent(system) or assembly
            self._load_pipe(system, seg_products, parent)

        try:
            zones = f.by_type("IfcSpatialZone")
        except RuntimeError:  # IFC2X3 has no IfcSpatialZone
            zones = []
        for zone in filter(is_pipe_zone, zones):
            seg_products = [m for m in contained_elements(zone) if m.id() not in read]
            if not seg_products:
                continue
            part = assembly.get_by_guid(zone.GlobalId)
            parent = getattr(part, "parent", None) or assembly
            self._load_pipe(zone, seg_products, parent, part)

    def _load_pipe(self, group, seg_products, parent, part=None):
        """The segments ``group`` (a system or a zone) stands for as one Pipe in ``parent``, and those that cannot
        be read as segments as plain shapes beside it.

        ``part`` is the Part of a zone. The Pipe takes its place and its GlobalId. A Part that holds anything else
        stays, as does one no Pipe comes of, and what is read here goes into it."""
        from ada.core.guid import create_guid

        from .read_color import set_product_color
        from .read_pipe import common_placement, import_pipe_segment, pipe_from_segments

        # Segments with a placement in common keep their coordinates, and the pipe has the placement.
        # Those placed one by one have no frame in common but the world.
        placement = common_placement(seg_products)
        to_world = placement is None

        segments = []
        unread = []
        for sp in seg_products:
            name = sp.Name or sp.GlobalId
            try:
                segment = import_pipe_segment(sp, name, self.ifc_store, to_world=to_world)
                set_product_color(segment, sp, self.ifc_store.f)
                segments.append(segment)
            except Exception as e:  # noqa: BLE001 - one bad segment must not drop the pipe
                logger.warning(
                    f'Pipe segment "{name}" of "{group.Name}" not read ("{e}"); importing as a generic shape'
                )
                unread.append((sp, name))

        guid = group.GlobalId
        if part is not None:
            if segments and not _holds_anything(part):
                parent.parts.pop(part.name, None)
            else:
                parent = part
                # The Part keeps the GlobalId of the zone. A segment is in one pipe only, so its own tells pipes apart.
                guid = create_guid(f"pipe {group.GlobalId} {seg_products[0].GlobalId}")

        for sp, name in unread:
            self._load_segment_as_shape(sp, name, parent)
        if segments:
            name = group.Name or group.GlobalId
            units = self.ifc_store.assembly.units
            pipe = pipe_from_segments(name, segments, units, guid=guid, placement=placement)
            pipe.color = segments[0].color
            parent.add_pipe(pipe)

    def _load_segment_as_shape(self, product, name, parent):
        from .read_openings import attach_openings
        from .read_shapes import import_ifc_shape

        if product.Representation is None:
            return  # nothing to show, as any other product without one
        try:
            shape = import_ifc_shape(product, name, self.ifc_store)
            attach_openings(product, shape, self.ifc_store)
        except Exception as e:  # noqa: BLE001 - nor may it stop the import
            _skipped(product, name, e)
            return
        shape.metadata = get_ifc_property_sets(product)
        parent.add_shape(shape)

    def resolve_weld_members(self):
        """Link each imported Weld back to its welded members by GUID.

        Members are persisted as GUIDs on the IfcFastener (read into ``weld.metadata``); they
        may be imported after the weld, so resolution runs as a post-pass."""
        import json

        from ada import Weld

        assembly = self.ifc_store.assembly
        for part in assembly.get_all_parts_in_assembly(include_self=True):
            for w in part.welds:
                if not isinstance(w, Weld):
                    continue
                raw = w.metadata.get("Properties", {}).get("members")
                if not raw:
                    continue
                resolved = [obj for obj in (assembly.get_by_guid(g) for g in json.loads(raw)) if obj is not None]
                if resolved:
                    w._members = tuple(resolved)

    def _resolve_system_parent(self, system):
        """The adapy Part that the system services (via IfcRelServicesBuildings → spatial elem)."""
        for rel in system.ServicesBuildings or []:
            for spatial in rel.RelatedBuildings:
                part = self.ifc_store.assembly.get_by_guid(spatial.GlobalId)
                if part is not None:
                    return part
        return None

    def load_presentation_layers(self):
        from ada.api.presentation_layers import PresentationLayer, PresentationLayers

        layers = dict()
        for obj in self.ifc_store.f.by_type("IfcPresentationLayerAssignment"):
            members = []
            for x in obj.AssignedItems:
                guid = None
                for inverse in self.ifc_store.f.get_inverse(x):
                    if inverse.is_a("IfcShapeRepresentation"):
                        product = inverse.OfProductRepresentation[0].ShapeOfProduct[0]
                        guid = product.GlobalId
                        break
                elem = self.ifc_store.assembly.get_by_guid(guid)
                if elem is None:
                    # raise ValueError()
                    continue
                if elem not in members:
                    members.append(elem)

            pl = PresentationLayer(
                obj.Name, obj.Description, members, identifier=obj.Identifier, change_type=ChangeAction.NOCHANGE
            )
            layers[pl.name] = pl

        self.ifc_store.assembly.presentation_layers = PresentationLayers(layers)

    def import_product(self, product):
        """The adapy object of ``product`` with its property sets, or None for one that is none, or that cannot be read,
        which is said."""
        name = product.Name
        props = get_ifc_property_sets(product)
        if name is None:
            name = resolve_name(props, product)

        logger.info(f"importing {name}")

        try:
            obj = import_physical_ifc_elem(product, name, self.ifc_store)
        except Exception as e:  # noqa: BLE001
            # A single unsupported/broken element must not abort import of the
            # entire model — say so and keep going.
            _skipped(product, name, e)
            return None
        if obj is not None:
            obj.metadata = props
        return obj

    def load_objects(self, data_only=False, elements2part=None):
        any_product_imported = False
        for product in self.ifc_store.f.by_type("IfcProduct"):
            if product.Representation is None or data_only is True:
                logger.info(f'Passing product "{product}"')
                continue

            parent = get_parent(product)
            obj = self.import_product(product)
            if obj is None:
                continue

            any_product_imported = True

            add_to_assembly(self.ifc_store.assembly, obj, parent, elements2part)

        # Only when NO placed product carried geometry: a normal model with
        # uninstantiated type definitions alongside real products must not
        # grow phantom shapes at the origin.
        if data_only is False and not any_product_imported:
            self.load_instanceless_type_products()

    def load_instanceless_type_products(self):
        """Import geometry from type products in a type-library file.

        Type-library files (e.g. the buildingSMART texture samples: a single
        IfcBoilerType carrying an IfcTriangulatedFaceSet via a RepresentationMap,
        with no IfcProduct placed anywhere) hold real geometry that the per-product
        pass never sees — without this it silently renders as an empty scene.
        Types WITH occurrences are skipped: their geometry arrives through the
        placed products."""
        from ada import Shape
        from ada.cadit.ifc.read.geom.geom_reader import import_geometry_from_ifc_geom
        from ada.cadit.ifc.read.read_color import get_product_color
        from ada.geom import Geometry

        f = self.ifc_store.f
        for tp in f.by_type("IfcTypeProduct"):
            if not tp.RepresentationMaps:
                continue
            # IFC4 inverse for "occurrences of this type" is Types (IfcRelDefinesByType);
            # IFC2x3 calls it ObjectTypeOf.
            rels = getattr(tp, "Types", None) or getattr(tp, "ObjectTypeOf", None) or []
            if any(rel.RelatedObjects for rel in rels):
                continue
            name = tp.Name or tp.GlobalId
            try:
                color = get_product_color(tp, f)
            except Exception:  # noqa: BLE001 - style resolution is best-effort for type maps
                color = None
            n_found = 0
            for rep_map in tp.RepresentationMaps:
                mapped_rep = rep_map.MappedRepresentation
                if mapped_rep is None or mapped_rep.RepresentationIdentifier not in ("Body", "Facetation", None):
                    continue
                for item in mapped_rep.Items:
                    try:
                        res = import_geometry_from_ifc_geom(item)
                    except NotImplementedError as e:
                        logger.warning(f'Skipping type-product geometry for "{name}" (#{item.id()}): {e}')
                        continue
                    geom = res if isinstance(res, Geometry) else Geometry(tp.GlobalId, res, color)
                    shape_name = name if n_found == 0 else f"{name}_{n_found}"
                    # guid only on the first shape — one GlobalId can't be shared.
                    guid = tp.GlobalId if n_found == 0 else None
                    self.ifc_store.assembly.add_shape(
                        Shape(shape_name, geom=geom, guid=guid, color=color, ifc_store=self.ifc_store)
                    )
                    n_found += 1
            if n_found > 0:
                logger.info(f'Imported {n_found} geometry item(s) from instance-less type "{name}"')
