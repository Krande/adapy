from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable

import ifcopenshell
import ifcopenshell.api.material
import ifcopenshell.geom

import ada
from ada.base.changes import ChangeAction
from ada.cadit.ifc.plan.mirrored import body_geometry, cutting_half_space, is_mirrored
from ada.cadit.ifc.plan.places import body_transforms
from ada.cadit.ifc.read.reader_utils import get_ifc_body_shape_representation
from ada.cadit.ifc.utils import add_negative_extrusion, write_elem_property_sets
from ada.cadit.ifc.write.geom.surfaces import create_plane
from ada.cadit.ifc.write.write_beams import update_ifc_beam, write_ifc_beam
from ada.cadit.ifc.write.write_fasteners import write_ifc_fastener
from ada.cadit.ifc.write.write_instances import write_mapped_instance
from ada.cadit.ifc.write.write_material import write_ifc_mat
from ada.cadit.ifc.write.write_openings import generate_ifc_opening
from ada.cadit.ifc.write.write_pipe import update_ifc_pipe, write_ifc_pipe
from ada.cadit.ifc.write.write_plates import (
    update_ifc_plate,
    write_ifc_plate,
    write_ifc_plate_curved,
)
from ada.cadit.ifc.write.write_sections import export_beam_section_profile_def
from ada.cadit.ifc.write.write_shapes import (
    body_is_mirrored,
    update_ifc_shape,
    write_ifc_shape,
)
from ada.cadit.ifc.write.write_spatial_elements import (
    write_ifc_part,
    write_ifc_spatial_hierarchy,
)
from ada.cadit.ifc.write.write_wall import update_ifc_wall, write_ifc_wall
from ada.config import logger
from ada.core.guid import create_guid
from ada.geom.mirror import MirrorNotSupported, mirror_point

if TYPE_CHECKING:
    from ada import Beam, Material, Part, Pipe, Plate, Section, Shape, Wall
    from ada.cadit.ifc.store import IfcStore


def is_added(x):
    return x.change_type == ChangeAction.ADDED


def is_modified(x):
    return x.change_type == ChangeAction.MODIFIED


def is_deleted(x):
    return x.change_type == ChangeAction.DELETED


def _default_color_name_gen():
    return ada.Counter(prefix="Color", start=1)


@dataclass
class IfcWriter:
    ifc_store: IfcStore
    callback: Callable[[int, int], None] = None
    color_name_gen: ada.Counter = field(default_factory=_default_color_name_gen)
    #: The further products of a shape that is in several places, by its GlobalId (``write_shapes.write_ifc_shape``).
    copies: dict[str, list] = field(default_factory=dict)

    def sync_spatial_hierarchy(self, include_fem=False) -> int:
        if len(list(self.ifc_store.f.by_type("IfcSite"))) == 0:
            write_ifc_spatial_hierarchy(self.ifc_store)

        num_new_spatial_objects = 0
        for part in filter(is_added, self.ifc_store.assembly.get_all_parts_in_assembly()):
            self.add_part(part, include_fem=include_fem)
            part.change_type = ChangeAction.NOCHANGE
            num_new_spatial_objects += 1
        return num_new_spatial_objects

    def sync_added_geom_repr(self):
        logger.warning("A Geom representation override dict is passed to ifc sync(). This is not yet implemented")
        ...

    def sync_added_physical_objects(self) -> int:
        from ada import Pipe

        a = self.ifc_store.assembly

        mat_map = {mat.guid: mat for mat in a.get_all_materials()}
        rel_mats_map = {
            m.GlobalId: m
            for m in filter(
                lambda x: x.RelatingMaterial.is_a("IfcMaterial"),
                self.ifc_store.f.by_type("IfcRelAssociatesMaterial"),
            )
        }

        # A previous sync's prune_empty_relationships may have dropped a material's (then-empty)
        # eager rel — e.g. a beam-only material, since beams associate via their profile-set usage
        # and never populate the bare rel. The rel doubles as the material's guid-lookup handle
        # (add_material_assignment resolves the IfcMaterial through f.by_guid(mat.guid)), so
        # recreate it here; the final prune removes it again if it stays empty.
        missing = {guid: mat for guid, mat in mat_map.items() if guid not in rel_mats_map}
        if missing:
            ifc_mats_by_name = {im.Name: im for im in self.ifc_store.f.by_type("IfcMaterial")}
            for guid, mat in missing.items():
                ifc_mat = ifc_mats_by_name.get(mat.name)
                if ifc_mat is None:
                    continue  # material itself never written; eval_validity reports it properly
                rel_mats_map[guid] = self.create_rel_associates_material(guid, ifc_mat)

        new_objects = list(filter(is_added, list(a.get_all_physical_objects())))
        num_new_objects = len(new_objects)

        contained_in_spatial = {x.guid: [] for x in a.get_all_parts_in_assembly(include_self=True)}

        # Track IFC instances we actually created for each object GUID.
        # This avoids brittle f.by_guid(obj.guid) lookups (which can fail for some object types).
        created_ifc_by_obj_guid: dict[str, object] = {}

        from ada import Beam as _Beam

        for i, to_be_added in enumerate(new_objects, start=1):
            # A routed duct/cable-tray run is a set of Beams tagged with a
            # segment_ifc_class; they are written as grouped IfcDuctSegment/
            # IfcCableSegment distribution elements in sync_systems, not as plain
            # structural IfcBeams here.
            if isinstance(to_be_added, _Beam) and (to_be_added.metadata or {}).get("segment_ifc_class"):
                to_be_added.change_type = ChangeAction.NOCHANGE
                continue

            self.eval_validity(to_be_added, mat_map, rel_mats_map)

            ifc_elem = self.add(to_be_added)
            if ifc_elem is None:
                # Some objects legitimately produce no IFC entity — e.g. a Pipe whose segments
                # couldn't be built (write_ifc_pipe returns None). Skip the post-processing
                # (openings/props/containment) instead of choking on a missing GlobalId.
                logger.warning(f'"{to_be_added.name}" ({type(to_be_added).__name__}) produced no IFC entity; skipping')
                to_be_added.change_type = ChangeAction.NOCHANGE
                continue
            created_ifc_by_obj_guid[to_be_added.guid] = ifc_elem

            self.create_ifc_openings(to_be_added, ifc_elem)

            products = [ifc_elem, *self.copies.get(to_be_added.guid, ())]
            for product in products:
                write_elem_property_sets(
                    to_be_added.metadata,
                    product,
                    self.ifc_store.f,
                    self.ifc_store.owner_history,
                )

            # A Pipe writes an IfcDistributionSystem (not a spatially-containable product) and
            # contains its own segments in the spatial structure, so skip the generic step.
            if not isinstance(to_be_added, Pipe):
                contained_in_spatial[to_be_added.parent.guid].extend(products)
            to_be_added.change_type = ChangeAction.NOCHANGE

            if self.callback is not None:
                self.callback(i, num_new_objects)

        # Create relationships between materials and physical objects
        from ada import Beam

        obj_map = defaultdict(list)
        for obj in new_objects:
            if not hasattr(obj, "material"):
                continue
            if isinstance(obj, Beam):
                # A beam's material association is its IfcMaterialProfileSetUsage rel (written in
                # add_material_assignment). Adding it to the bare per-material rel as well gives it
                # TWO IfcRelAssociatesMaterial, violating the EXPRESS where-rule
                # IfcBuiltElement.MaxOneMaterialAssociation (caught by ifcopenshell.validate).
                continue
            obj_map[obj.material].append(obj)

        f = self.ifc_store.f

        for mat, objects in obj_map.items():
            try:
                rel_mat = f.by_guid(mat.guid)
            except RuntimeError:
                rel_mat = None
            if rel_mat is None:
                # The material was never registered in the file — e.g. an ad-hoc
                # Shape material on a placeholder equipment body. Skip its material
                # association rather than crashing the whole export; the object's
                # geometry is still written.
                logger.warning(
                    "ifc-write: no IfcRelAssociatesMaterial for material %r; skipping its association",
                    getattr(mat, "name", None) or mat.guid,
                )
                continue

            ifc_elems = []
            ifc_elems_pipe_seg = []

            for obj in objects:
                if isinstance(obj, Pipe):
                    # Pipes are represented by segments with their own GUIDs
                    for seg in obj.segments:
                        try:
                            ifc_elems_pipe_seg.append(f.by_guid(seg.guid))
                        except RuntimeError:
                            # Segment not found; skip to avoid hard crash
                            pass
                    continue

                # Prefer the IFC instance we just created
                ifc_elem = created_ifc_by_obj_guid.get(obj.guid)
                if ifc_elem is not None:
                    ifc_elems.extend([ifc_elem, *self.copies.get(obj.guid, ())])
                    continue

                # Fallback: try lookup, but don't crash if missing
                try:
                    ifc_elems.append(f.by_guid(obj.guid))
                except RuntimeError:
                    pass

            # De-dup: pipe segments are already associated directly by write_ifc_pipe
            # (associate_elem_with_material), and RelatedObjects is a SET — a repeated
            # entry is a schema violation, not a harmless append.
            existing = set(rel_mat.RelatedObjects)
            fresh = [e for e in [*ifc_elems, *ifc_elems_pipe_seg] if e not in existing]
            rel_mat.RelatedObjects = [*rel_mat.RelatedObjects, *fresh]

        for spatial_elem_guid, relating_elements in contained_in_spatial.items():
            if len(relating_elements) == 0:
                continue
            self.add_related_elements_to_spatial_container(relating_elements, spatial_elem_guid)

        return num_new_objects

    def sync_systems(self) -> int:
        """Fold the assembly's logical systems (ada.api.systems) onto their
        written route pipes' IfcDistributionSystem groupings."""
        from ada.cadit.ifc.write.write_equipment import write_ifc_systems

        systems = getattr(self.ifc_store.assembly, "systems", None) or []
        if not systems:
            return 0
        return write_ifc_systems(self.ifc_store, systems)

    def sync_modified_physical_objects(self) -> int:
        num_mod = 0
        for to_be_modified in filter(is_modified, self.ifc_store.assembly.get_all_physical_objects()):
            self._cut_again(to_be_modified)
            to_be_modified.change_type = ChangeAction.NOCHANGE
            num_mod += 1
        return num_mod

    def _cut_again(self, obj) -> None:
        """The cuts of an object that is in the file already. It keeps those it has where one cannot be written."""
        if not self.entities(obj):
            logger.warning(f'"{obj.name}" is not in the IFC file: its changes are not written')
            return
        try:
            self._check_cuts(obj)
        except MirrorNotSupported as exc:
            logger.warning(f'The cuts of "{obj.name}" in the IFC file are not changed: {exc} cannot be mirrored')
            return
        self.create_ifc_openings(obj)

    def sync_added_welds(self):
        # Welds may live on any part, not just the top-level assembly.
        welds = [w for p in self.ifc_store.assembly.get_all_parts_in_assembly(include_self=True) for w in p.welds]
        for weld in welds:
            try:
                if weld.groove is not None:
                    body_geometry(weld.groove)
                ifc_weld = write_ifc_fastener(weld)
            except MirrorNotSupported as exc:
                logger.warning(f'Weld "{weld.name}" is left out of the IFC file: {exc} cannot be mirrored')
                continue
            self.add_related_elements_to_spatial_container([ifc_weld], weld.parent.guid)
            if weld.groove is None:
                continue

            for mem in weld.members:
                rel_ifc_mem = self.entities(mem)
                if not rel_ifc_mem:
                    logger.warning(f'The groove of weld "{weld.name}" does not cut "{mem.name}": it is not in the file')
                    continue
                ifc_opening = generate_ifc_opening(weld.groove)
                self.ifc_store.f.create_entity(
                    "IfcRelVoidsElement",
                    GlobalId=create_guid(),
                    OwnerHistory=self.ifc_store.owner_history,
                    Name=None,
                    Description=None,
                    RelatingBuildingElement=rel_ifc_mem[0],
                    RelatedOpeningElement=ifc_opening,
                )

    def sync_deleted_physical_objects(self) -> int:
        num_mod = 0
        for to_be_modified in filter(is_deleted, self.ifc_store.assembly.get_all_physical_objects()):
            self._cut_again(to_be_modified)
            to_be_modified.change_type = ChangeAction.NOCHANGE
            num_mod += 1
        return num_mod

    def sync_groups(self):
        for p in self.ifc_store.assembly.get_all_parts_in_assembly(include_self=True):
            for group in p.groups.values():
                if group.change_type in (ChangeAction.ADDED, ChangeAction.MODIFIED):
                    self._write_group(group)
                elif group.change_type == ChangeAction.NOCHANGE:
                    pass
                else:
                    raise NotImplementedError(f"Group change type {group.change_type} is not supported")

                group.change_type = ChangeAction.NOCHANGE

    def _write_group(self, group) -> None:
        """An IfcGroup, new or as it now is. Its members are in the IfcRelAssignsToGroup that refers to it."""
        f = self.ifc_store.f
        members, missing = [], []
        for member in group.members:
            if not hasattr(member, "guid"):
                continue
            entities = self.entities(member)
            members.extend(entities)
            if not entities:
                missing.append(f'"{member.name}"')
        if missing:
            logger.warning(f'Group "{group.name}" has no {", ".join(missing)} in the IFC file: not written there')

        ifc_group = next(iter(self.entities(group)), None)
        if ifc_group is None:
            ifc_group = f.create_entity("IfcGroup", GlobalId=group.guid, OwnerHistory=self.ifc_store.owner_history)
        ifc_group.Name = group.name
        ifc_group.Description = group.description

        rel, *others = ifc_group.IsGroupedBy or [None]
        for other in others:
            f.remove(other)
        if rel is None:
            f.create_entity(
                "IfcRelAssignsToGroup",
                GlobalId=create_guid(),
                OwnerHistory=self.ifc_store.owner_history,
                RelatingGroup=ifc_group,
                RelatedObjects=members,
            )
        else:
            rel.RelatedObjects = members

    def prune_empty_relationships(self) -> int:
        """Drop relationships whose required member set ended up empty.

        ``IfcRelAssociatesMaterial`` is created eagerly per material (populated as
        elements are written), and ``IfcRelAssignsToGroup`` per group — an unused
        material or member-less group leaves an empty ``RelatedObjects`` set, which
        violates the schema's ``[1:?]`` cardinality and fails ifcopenshell
        validation. Removing the empty relationship is safe: the IfcMaterial /
        IfcGroup it points at simply stays unassigned."""
        f = self.ifc_store.f
        removed = 0
        for rel_type in ("IfcRelAssociatesMaterial", "IfcRelAssignsToGroup"):
            for rel in list(f.by_type(rel_type)):
                if not rel.RelatedObjects:
                    f.remove(rel)
                    removed += 1
        if removed:
            logger.debug("Pruned %d IFC relationship(s) with empty member sets", removed)
        return removed

    def sync_presentation_layers(self) -> int:
        from ada import Boolean, Part, Pipe

        num_added = 0
        f = self.ifc_store.f

        def append_bodies(ifc_obj_: ifcopenshell.entity_instance, assigned_items_):
            # A shape in several places has a mapped item for each
            for representation in ifc_obj_.Representation.Representations:
                if representation.RepresentationIdentifier != "Axis":
                    assigned_items_.extend(representation.Items)

        for layer in self.ifc_store.assembly.presentation_layers.layers.values():
            assigned_items = []
            for member in layer.members:
                if isinstance(member, Pipe):
                    for seg in member.segments:
                        for product in self.entities(seg):
                            append_bodies(product, assigned_items)

                elif isinstance(member, Part):
                    continue
                elif isinstance(member, Boolean):
                    for ifc_opening in f.by_type("IfcOpeningElement"):
                        if ifc_opening.Name != member.name:
                            continue
                        append_bodies(ifc_opening, assigned_items)

                else:
                    for product in self.entities(member):  # none for one that could not be written
                        append_bodies(product, assigned_items)

            exist_layer = None
            for ifc_layer in f.by_type("IfcPresentationLayerAssignment"):
                if ifc_layer.Name == layer.name:
                    exist_layer = ifc_layer
                    break
            if len(assigned_items) == 0:
                continue

            if exist_layer is None:
                f.create_entity(
                    "IfcPresentationLayerAssignment",
                    Name=layer.name,
                    Description=layer.description,
                    AssignedItems=assigned_items,
                    Identifier=layer.identifier,
                    # LayerOn=True,
                    # LayerFrozen=False,
                    # LayerBlocked=False,
                    # LayerStyles=[presentation_style],
                )
            else:
                updated_assigned_items = list(exist_layer.AssignedItems)
                for ai in assigned_items:
                    if ai not in updated_assigned_items:
                        updated_assigned_items.append(ai)
                exist_layer.AssignedItems = updated_assigned_items

            layer.change_type = ChangeAction.NOCHANGE

        return num_added

    def sync_mapped_instances(self):
        for part in self.ifc_store.assembly.get_all_parts_in_assembly(include_self=True):
            for instance in part.instances.values():
                if not self.entities(instance.instance_ref):
                    name = instance.instance_ref.name
                    logger.warning(f'The instances of "{name}" are left out of the IFC file, as it is itself')
                    continue
                write_mapped_instance(instance, self.ifc_store.f)

    def sync_sections(self):
        added_any = False
        for sec in self.ifc_store.assembly.get_all_sections():
            if sec.change_type != ChangeAction.ADDED:
                continue

            self.create_ifc_profile_def(sec)
            self.create_ifc_beam_type(sec)
            sec.change_type = ChangeAction.NOCHANGE
            added_any = True

        if added_any:
            # New IfcProfileDef / IfcBeamType entities exist now; force the
            # lazy lookup caches to rebuild on next access.
            self.ifc_store._profile_def_cache = None
            self.ifc_store._beam_type_cache = None

    def sync_materials(self):
        all_mats = self.ifc_store.assembly.get_all_materials()

        orphan_mats = [m for m in all_mats if m.parent is None]
        if orphan_mats:
            names = ", ".join(f"{m.name} ({m.guid})" for m in orphan_mats)
            logger.warning(f"Materials without parent found during IFC sync: {names}")

        skipped_mats = []
        for mat in all_mats:
            if mat.change_type != ChangeAction.ADDED:
                skipped_mats.append(mat)
                continue
            self.create_ifc_material(mat)
            mat.change_type = ChangeAction.NOCHANGE

        skip_mats = set([m.guid for m in skipped_mats])
        mat_map = {mat.guid for mat in self.ifc_store.assembly.get_all_materials()} - skip_mats

        rel_mats_map = {
            m.GlobalId
            for m in filter(
                lambda x: x.RelatingMaterial.is_a("IfcMaterial"), self.ifc_store.f.by_type("IfcRelAssociatesMaterial")
            )
        }
        if len(mat_map - rel_mats_map) != 0:
            raise ValueError("Syncing of Materials failed")

    def create_ifc_openings(self, obj: Beam | Plate | Pipe | Shape | Wall, ifc_obj=None, transform=None):
        """``transform``: the one of the geometry of a shape that places this product of it (``plan.places``); its
        first one when not given."""
        from ada import BoolHalfSpace, Part, Shape, Wall
        from ada.core.constants import O, X, Z

        f = self.ifc_store.f

        if ifc_obj is None:
            ifc_obj = f.by_guid(obj.guid)

        if isinstance(obj, Wall):
            if len(obj.inserts) > 0:
                for i, insert in enumerate(obj.inserts):
                    outline = obj.openings_extrusions[i]
                    if is_mirrored(obj):
                        outline = [mirror_point(p) for p in reversed(outline)]
                    add_negative_extrusion(f, O, Z, X, insert.height, outline, ifc_obj)
                    if issubclass(type(insert), Part) is False:
                        raise ValueError(f'Unrecognized type "{type(insert)}"')

        else:
            if len(obj.booleans) > 0:
                transforms = body_transforms(obj) if isinstance(obj, Shape) else None
                if transforms and transform is None:
                    transform = transforms[0]
                mirrored = is_mirrored(obj) if transform is None else body_is_mirrored(obj, [transform])
                for pen in obj.booleans:
                    if hasattr(pen, "primitive") and isinstance(pen.primitive, BoolHalfSpace):
                        geometry = cutting_half_space(pen, obj, mirrored)
                        plane = create_plane(geometry.base_surface, f)
                        half_space = f.create_entity(
                            "IfcHalfSpaceSolid",
                            BaseSurface=plane,
                            AgreementFlag=geometry.agreement_flag,
                        )
                        if transform is None:
                            shape_rep = get_ifc_body_shape_representation(ifc_obj)
                        else:  # what the mapped items of the product map
                            shape_rep = ifc_obj.Representation.Representations[0].Items[0].MappingSource[1]
                        body = shape_rep.Items[0]
                        # A clipping result cuts a swept solid or another clipping result only; any
                        # other body, such as a B-rep, is cut by the plain boolean result.
                        clips = any(
                            body.is_a(name)
                            for name in ("IfcSweptAreaSolid", "IfcSweptDiskSolid", "IfcBooleanClippingResult")
                        )
                        updated_item = f.create_entity(
                            "IFCBOOLEANCLIPPINGRESULT" if clips else "IFCBOOLEANRESULT",
                            Operator="DIFFERENCE",
                            FirstOperand=body,
                            SecondOperand=half_space,
                        )
                        shape_rep.Items = [updated_item]
                        # The type names what the items are ('Clipping' or 'CSG'), which strict
                        # readers enforce (IfcShapeRepresentationTypes) by dropping the body.
                        shape_rep.RepresentationType = "Clipping" if clips else "CSG"
                    else:
                        ifc_opening = generate_ifc_opening(pen, transform)
                        f.create_entity(
                            "IfcRelVoidsElement",
                            GlobalId=create_guid(),
                            OwnerHistory=self.ifc_store.owner_history,
                            Name=None,
                            Description=None,
                            RelatingBuildingElement=ifc_obj,
                            RelatedOpeningElement=ifc_opening,
                        )

    def eval_validity(self, to_be_added, mat_map, rel_mats_map):
        from ada import Pipe, Shape, Wall

        if isinstance(to_be_added, Wall) is False and issubclass(type(to_be_added), Shape) is False:
            if to_be_added.material.guid not in mat_map.keys():
                raise ValueError(f"Object {to_be_added.material} is not among synced materials {mat_map}")
            if to_be_added.material.guid not in rel_mats_map.keys():
                raise ValueError(f"Object {to_be_added.material} is not among synced materials {rel_mats_map}")

        elif isinstance(to_be_added, Pipe):
            for seg in to_be_added.segments:
                if seg.material.guid not in mat_map.keys():
                    raise ValueError(f"Object {to_be_added.material} is not among synced materials {mat_map}")
                if seg.material.guid not in rel_mats_map.keys():
                    raise ValueError(f"Object {to_be_added.material} is not among synced materials {rel_mats_map}")

    def add_related_elements_to_spatial_container(self, elements: list[ifcopenshell.entity_instance], guid: str):
        parent_ifc_elem = self.ifc_store.get_by_guid(guid)

        if not parent_ifc_elem.is_a("IfcSpatialElement"):
            # IfcRelContainedInSpatialStructure requires a spatial element; a non-spatial
            # parent (IfcPump, IfcElementAssembly, ...) decomposes its children instead.
            existing_rel_agg = self.ifc_store.get_rel_aggregates(parent_ifc_elem)
            if existing_rel_agg is not None:
                existing_rel_agg.RelatedObjects = tuple([*existing_rel_agg.RelatedObjects, *elements])
            else:
                new_rel_agg = self.ifc_store.f.create_entity(
                    "IfcRelAggregates",
                    GlobalId=create_guid(),
                    OwnerHistory=self.ifc_store.owner_history,
                    Name="Element Decomposition",
                    Description=None,
                    RelatingObject=parent_ifc_elem,
                    RelatedObjects=elements,
                )
                self.ifc_store.register_rel_aggregates(parent_ifc_elem, new_rel_agg)
            return

        existing_spatial = None
        for existing_rel in self.ifc_store.f.by_type("IfcRelContainedInSpatialStructure"):
            if parent_ifc_elem == existing_rel.RelatingStructure:
                existing_spatial = existing_rel
                break

        if existing_spatial is not None:
            existing_spatial.OwnerHistory = self.ifc_store.owner_history
            existing_spatial.RelatedElements = list(existing_spatial.RelatedElements) + elements
        else:
            self.ifc_store.f.create_entity(
                "IfcRelContainedInSpatialStructure",
                GlobalId=create_guid(),
                OwnerHistory=self.ifc_store.owner_history,
                Name="Physical model",
                Description=None,
                RelatedElements=elements,
                RelatingStructure=parent_ifc_elem,
            )

    def associate_elem_with_material(self, material: Material, ifc_elem: ifcopenshell.entity_instance):
        rel_mat = self.ifc_store.f.by_guid(material.guid)
        related_objects = [*rel_mat.RelatedObjects, ifc_elem]
        rel_mat.RelatedObjects = related_objects
        return rel_mat

    def associate_elem_with_profiledef(self, section: Section, ifc_elem: ifcopenshell.entity_instance):
        """This is only for IFC 4.3++"""
        rel_profile_def = self.ifc_store.f.by_guid(section.guid)
        related_objects = [*rel_profile_def.RelatedObjects, ifc_elem]
        rel_profile_def.RelatedObjects = related_objects
        return rel_profile_def

    def add(self, obj: Beam | Plate | Pipe | Shape | Wall) -> ifcopenshell.entity_instance:
        try:
            self._check_cuts(obj)
            return self._add(obj)
        except MirrorNotSupported as exc:
            # Written as it is it would be in the wrong place: IFC has no left-handed placement
            logger.warning(f'"{obj.name}" ({type(obj).__name__}) is left out of the IFC file: {exc} cannot be mirrored')
            return None

    @staticmethod
    def _check_cuts(obj) -> None:
        """Raises MirrorNotSupported for an object with a cut that cannot be written: without its holes it is not the
        object. A primitive can be mirrored by its own placement, too."""
        for boolean in getattr(obj, "booleans", None) or []:
            if is_mirrored(boolean.primitive):
                body_geometry(boolean.primitive)

    def entities(self, obj) -> list[ifcopenshell.entity_instance]:
        """What the file has of ``obj``: nothing when it could not be written, by this sync or an earlier one, and
        several products for a shape in several places (``write_shapes.write_ifc_shape``)."""
        from ada import Shape
        from ada.cadit.ifc.plan.model import copy_guid

        f = self.ifc_store.f
        found = []
        try:
            found.append(f.by_guid(obj.guid))
            while isinstance(obj, Shape):
                found.append(f.by_guid(copy_guid(obj.guid, len(found))))
        except RuntimeError:
            pass  # no such GlobalId
        return found

    def _add(self, obj: Beam | Plate | Pipe | Shape | Wall) -> ifcopenshell.entity_instance:
        from ada import Beam, Pipe, Plate, PlateCurved, Shape, Wall

        if isinstance(obj, Beam):
            return write_ifc_beam(self.ifc_store, obj)
        elif isinstance(obj, Plate):
            return write_ifc_plate(self.ifc_store, obj)
        elif isinstance(obj, PlateCurved):
            return write_ifc_plate_curved(self.ifc_store, obj)
        elif isinstance(obj, Pipe):
            return write_ifc_pipe(self.ifc_store, obj)
        elif issubclass(type(obj), Shape):
            return write_ifc_shape(self.ifc_store, obj)
        elif isinstance(obj, Wall):
            return write_ifc_wall(self.ifc_store, obj)
        else:
            raise NotImplementedError(f"Object {obj} is not supported")

    def update(self, obj: Beam | Plate | Pipe | Shape | Wall) -> ifcopenshell.entity_instance:
        from ada import Beam, Pipe, Plate, Shape, Wall

        if isinstance(obj, Beam):
            return update_ifc_beam(self.ifc_store, obj)
        elif isinstance(obj, Plate):
            return update_ifc_plate(self.ifc_store, obj)
        elif isinstance(obj, Pipe):
            return update_ifc_pipe(self.ifc_store, obj)
        elif issubclass(type(obj), Shape):
            return update_ifc_shape(self.ifc_store, obj)
        elif isinstance(obj, Wall):
            return update_ifc_wall(self.ifc_store, obj)
        else:
            raise NotImplementedError(f"Object {obj} is not supported")

    def add_part(self, part: Part, include_fem):
        return write_ifc_part(self.ifc_store, part, include_fem=include_fem)

    def create_ifc_profile_def(self, section: Section):
        export_beam_section_profile_def(self.ifc_store.f, section)

    def create_ifc_beam_type(self, section: Section):
        self.ifc_store.f.create_entity(
            "IfcBeamType",
            GlobalId=section.guid,
            OwnerHistory=self.ifc_store.owner_history,
            Name=section.name,
            Description=section.sec_str,
            PredefinedType="BEAM",
        )

    def create_ifc_material(self, material: Material):
        ifc_mat = write_ifc_mat(self.ifc_store.f, material)
        self.create_rel_associates_material(material.guid, ifc_mat)
        return ifc_mat

    def create_rel_associates_material(self, guid: str, relating_mat: ifcopenshell.entity_instance, related_objs=None):
        return self.ifc_store.f.create_entity(
            "IfcRelAssociatesMaterial",
            GlobalId=guid,
            OwnerHistory=self.ifc_store.owner_history,
            Name=relating_mat.Name if hasattr(relating_mat, "Name") else None,
            Description=f"Objects related to {relating_mat.Name}" if hasattr(relating_mat, "Description") else None,
            RelatedObjects=() if related_objs is None else related_objs,
            RelatingMaterial=relating_mat,
        )
