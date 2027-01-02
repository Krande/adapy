"""One walk of an ada model into the backend-neutral description every IFC writer writes.

:func:`build_export_plan` walks the assembly once and states, for every rooted thing the file will
hold, what an IFC writer needs to know: its class and predefined type (``plan.classes``), its own
GlobalId (never one derived from its position in the file), its name and attributes, its world
placement, its container, its property sets (``write.property_sets``), its material
(``write.write_material``), its colour, its openings and its group memberships.

The native writer turns the plan into adacpp records (``write.native_ifc_writer``); the fields
follow the object description of adacpp's writer records (``stream_ngeom_to_ifc(..., model=)``) so
that a field the installed adacpp accepts is passed through as is. The ifcopenshell writer, a
change-tracking sync engine on an editable ``ifcopenshell.file``, takes the same decisions from
``plan.classes`` and the same per-object helpers below (:func:`opening_guid`,
:func:`weld_property_sets`) object by object.

Free of ifcopenshell.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Iterator

import numpy as np

from ada.cadit.ifc.plan.classes import (
    IfcSchemaInfo,
    PassThroughSchemaInfo,
    product_entity,
    spatial_entity,
    system_predefined_type,
)
from ada.cadit.ifc.plan.mirrored import body_geometry, is_mirrored, local_point
from ada.cadit.ifc.plan.places import body_transforms, carried_primitive
from ada.config import logger
from ada.geom import Geometry
from ada.geom.mirror import MIRROR, mirror_item, right_handed
from ada.geom.scaling import scale_geometry

__all__ = [
    "PlanObject",
    "SpatialLevel",
    "ExportOpening",
    "ExportProduct",
    "ExportGroup",
    "IfcExportPlan",
    "build_export_plan",
    "opening_guid",
    "weld_property_sets",
    "element_psets",
    "material_record",
    "world_placement",
]


# --------------------------------------------------------------------------------------------- #
# Shared per-object helpers
# --------------------------------------------------------------------------------------------- #
def prepare_model_for_export(assembly) -> None:
    """What every IFC writer does to the model before it writes it: equal sections and equal
    materials consolidated into one each, so a file states one IfcProfileDef / IfcMaterial per
    distinct section / material and every object refers to the one that survives."""
    assembly.consolidate_sections()
    assembly.consolidate_materials()


#: The assembly metadata key naming the file in the header, when it is written under another name
#: than the one it is delivered as (a temporary path).
HEADER_FILE_NAME_KEY = "ifc_file_name"

#: The IfcApplication every file states as its writer (``IfcOwnerHistory.OwningApplication``).
APPLICATION = {"version": "XXX", "full_name": "ADA", "identifier": "ADA"}


def file_header_record(assembly, filepath) -> dict:
    """The SPF header's FILE_NAME as the file is: its name (``HEADER_FILE_NAME_KEY`` or the path's),
    a time stamp, the assembly user as author and their organization, and adapy as the system."""
    import pathlib
    from datetime import datetime, timezone

    from ada._version import __version__ as ada_version

    meta = getattr(assembly, "metadata", None) or {}
    out = {
        "name": str(meta.get(HEADER_FILE_NAME_KEY) or pathlib.Path(filepath).name),
        "time_stamp": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "originating_system": f"adapy {ada_version}",
    }
    user = getattr(assembly, "user", None)
    if user is not None:
        person = " ".join(p for p in (user.given_name, user.family_name) if p) or user.user_id
        out["author"] = [str(person)]
        out["organization"] = [str(user.org_name or user.org_id or "")]
    return out


def owner_history_record(user) -> dict | None:
    """The owner history a file states for ``user`` (person, organization, application)."""
    if user is None:
        return None
    from datetime import datetime

    return {
        "person": {
            "identification": user.user_id,
            "family_name": user.family_name,
            "given_name": user.given_name,
            "middle_names": user.middle_names,
            "prefix_titles": user.prefix_titles,
            "suffix_titles": user.suffix_titles,
            "roles": [str(user.role).upper()],
        },
        "organization": {"identification": user.org_id, "name": user.org_name, "description": user.org_description},
        "application": dict(APPLICATION),
        "state": "READWRITE",
        "change_action": None,
        "creation_date": int(datetime.now().timestamp()),
        "last_modified_date": None,
    }


def opening_guid(boolean) -> str:
    """The GlobalId of the IfcOpeningElement a boolean is written as: the boolean's own."""
    return boolean.guid


def world_placement(obj, mirrored: bool | None = None) -> list[float]:
    """The object's world matrix as 16 floats, column-major (identity where it has none). Always right-handed: of a
    mirrored object, the matrix that places its mirror image (``plan.mirrored``)."""
    world = obj.world_matrix() if hasattr(obj, "world_matrix") else None
    if world is None:
        world = np.eye(4)
    elif mirrored is None or mirrored:
        world = right_handed(world)
    return [float(v) for v in np.asarray(world, dtype=float).flatten(order="F")]


def _part_placement(part) -> list[float]:
    place = part.placement.get_absolute_placement(include_rotations=True)
    return [float(v) for v in right_handed(place.get_matrix4x4()).flatten(order="F")]


def element_psets(metadata, flat_only: bool = False) -> dict[str, dict]:
    """The property sets an object's metadata is written as (``write.property_sets``).

    ``flat_only`` drops values a flat property set cannot hold (a dict nested inside a set) for a
    writer that has no complex-property form for them."""
    from ada.cadit.ifc.write.property_sets import element_property_sets

    out = {}
    for set_name, props in element_property_sets(metadata).items():
        props = {str(k): v for k, v in props.items() if not (flat_only and isinstance(v, dict))}
        if props:
            out[set_name] = props
    return out


def material_record(material) -> dict | None:
    """A material as both writers state it: name, category and the mechanical property list."""
    if material is None:
        return None
    from ada.cadit.ifc.write.write_material import (
        MATERIAL_CATEGORY,
        MATERIAL_PROPERTIES_NAME,
        material_property_values,
    )

    try:
        props = material_property_values(material)
    except Exception as exc:  # noqa: BLE001 - a material model without these values: name only
        logger.debug(f"ifc plan: material {material.name!r} written by name only ({exc})")
        props = []
    return {
        "name": material.name,
        "guid": material.guid,
        "category": MATERIAL_CATEGORY,
        "properties_name": MATERIAL_PROPERTIES_NAME,
        "properties": [(name, value, ifc_type) for name, value, ifc_type in props],
    }


def cardinal_point(beam) -> int | None:
    """The beam's IfcCardinalPointReference (5 mid-depth centre, 8 top centre, ...):

    1 bottom left, 2 bottom centre, 3 bottom right, 4 mid-depth left, 5 mid-depth centre,
    6 mid-depth right, 7 top left, 8 top centre, 9 top right, 10 geometric centroid, 11-14 bottom /
    left / right / top in line with the centroid, 15 shear centre, 16-19 bottom / left / right / top
    in line with the shear centre. Left is the side of the profile's +x.

    None for a channel with none of them on its node line: the attribute is optional.

    https://standards.buildingsmart.org/IFC/RELEASE/IFC4_1/FINAL/HTML/schema/ifcmaterialresource/lexical/ifccardinalpointreference.htm
    """
    from ada.api.beams.justification import Justification as jt
    from ada.api.beams.justification import beam_no_offset_reference, get_justification
    from ada.sections.categories import BaseTypes

    if beam.section.type == BaseTypes.CHANNEL:
        return _channel_cardinal_point(beam)
    just = get_justification(beam)  # todo instead use bm.justification
    if just == jt.NA and beam.section.type in (BaseTypes.ANGULAR, BaseTypes.TPROFILE):
        # No offset stated: what is on the node line is ``Config().geom_beam_no_offset_reference``'s -- the
        # geometric centroid (10), or the profile origin: a T's mid-depth centre (5), an angle's web top, its back
        # at the profile's -x with the flange reaching to +x (7, top left).
        if beam_no_offset_reference() == "centroid":
            return 10
        return 7 if beam.section.type == BaseTypes.ANGULAR else 5
    value = {jt.NA: 5, jt.TOS: 8}.get(just, None)
    if value is None:
        if just != jt.NA:
            logger.info(f'Unknown JUSL value "{just}". Using NA')
        return 5
    return value


def _channel_cardinal_point(beam) -> int | None:
    """The point of a channel that its node line goes through at both ends, by the place of its solid. Its outline has the
    back of the web at x = 0 and the flanges towards +x, so the web is on the right."""
    from ada.api.beams import BeamTapered
    from ada.api.beams.justification import section_centroid_offset_local
    from ada.sections.profiles import flanges

    if beam.offset_helper.has_centroid_on_line():
        return 10
    sec, offset = beam.section, beam.offset_helper.curve_offset_local()
    if offset.is_varying or isinstance(beam, BeamTapered) and beam.taper_type != beam.taper_type.CENTERED:
        return None
    _, x, y = map(float, section_centroid_offset_local(sec))
    at_x, at_y = x - offset.end1[1], y - offset.end1[2]
    w_top, _, w_btn, _ = flanges(sec)
    left = max(w_top, w_btn)
    half, near = sec.h / 2, 1e-6 * sec.h
    columns = [name for name, v in (("c", x), ("l", left), ("m", left / 2), ("r", 0.0)) if abs(v - at_x) <= near]
    rows = [name for name, v in (("b", -half), ("m", 0.0), ("t", half), ("c", y)) if abs(v - at_y) <= near]
    return next((_CHANNEL_POINTS[c + r] for c in columns for r in rows if c + r in _CHANNEL_POINTS), None)


#: Cardinal points by column (in line with the centroid, left, middle, right) and row (centroid, bottom, middle, top)
_CHANNEL_POINTS = {"cc": 10, "ct": 14, "cb": 11, "lb": 1, "mb": 2, "rb": 3, "lm": 4, "mm": 5, "rm": 6}
_CHANNEL_POINTS |= {"lt": 7, "mt": 8, "rt": 9, "lc": 12, "rc": 13}


def material_profile_record(beam) -> dict:
    """How a beam's section and material are associated: the IfcMaterialProfile in an
    IfcMaterialProfileSet, used through an IfcMaterialProfileSetUsage at the beam's cardinal
    point -- as the ifcopenshell writer writes it (``write_beams.add_material_assignment``)."""
    sec = beam.section
    return {
        "name": sec.name,
        "description": "A material profile",
        "category": "LoadBearing",
        "priority": None,
        "set_name": sec.name,
        "set_description": None,
        "cardinal_point": cardinal_point(beam),
    }


def _position_record(pos) -> dict:
    return {
        "origin": tuple(float(c) for c in pos.location),
        "axis": tuple(float(c) for c in pos.axis),
        "ref": tuple(float(c) for c in pos.ref_direction),
    }


def csg_items(shape) -> list[dict] | None:
    """A CSG primitive's body as the IFC item the ifcopenshell writer writes for it
    (``write.shapes``: IfcBlock / IfcRightCircularCylinder / IfcRightCircularCone / IfcSphere), in
    the shape's own frame; None for any other shape, or where the assembly asks for swept
    primitives (``swept_primitives``: the body is then a sweep, written from the solid)."""
    from ada import PrimBox, PrimCone, PrimCyl, PrimSphere
    from ada.cadit.ifc.write.shapes.swept_primitives import swept_primitives_wanted

    if type(shape) is PrimBox:
        g = body_geometry(shape).geometry
        return [
            {
                "kind": "block",
                "position": _position_record(g.position),
                "x_length": float(g.x_length),
                "y_length": float(g.y_length),
                "z_length": float(g.z_length),
            }
        ]
    if type(shape) is PrimSphere:
        cog = tuple(float(c) for c in local_point(shape.cog, is_mirrored(shape)))
        return [
            {
                "kind": "sphere",
                "position": {"origin": cog, "axis": (0.0, 0.0, 1.0), "ref": (1.0, 0.0, 0.0)},
                "radius": float(shape.radius),
            }
        ]
    if type(shape) in (PrimCyl, PrimCone) and not swept_primitives_wanted(shape):
        g = body_geometry(shape).geometry
        if type(shape) is PrimCyl:
            return [
                {
                    "kind": "cylinder",
                    "position": _position_record(g.position),
                    "height": float(g.height),
                    "radius": float(g.radius),
                }
            ]
        return [
            {
                "kind": "cone",
                "position": _position_record(g.position),
                "height": float(g.height),
                "bottom_radius": float(g.bottom_radius),
            }
        ]
    return None


def plate_brep_shell(plate):
    """The analytic closed shell a plate with a B-spline edge is written as (planar caps and sides
    plus the spline side face), in the system the plate is written in, or None for a plate written as an
    extrusion. IfcExtrudedAreaSolid cannot take a spline boundary through the tools that matter, so
    both writers state such a plate as an IfcAdvancedBrep of this shell."""
    from ada.api.curves import SplineSegment
    from ada.config import Config
    from ada.geom.primitive_brep import (
        extruded_loop_to_shell,
        thickness_anchor_base_offset,
    )

    segs = plate.poly.segments3d
    if not any(isinstance(s, SplineSegment) for s in segs):
        return None
    base_off = thickness_anchor_base_offset(Config().geom_thickness_anchor, plate.t)
    shell = extruded_loop_to_shell(segs, plate.poly.normal, plate.t, base_offset=base_off)
    if shell is None:
        logger.warning("plate %r: analytic B-rep build failed; falling back to the extruded solid", plate.name)
        return None
    return mirror_item(shell) if is_mirrored(plate) else shell


def mesh_items(geometry) -> list[dict] | None:
    """A mesh body (``TriangulatedFaceSet`` / ``PolygonalFaceSet``) as the triangulated / polygonal
    item records adacpp writes as IfcTriangulatedFaceSet / IfcPolygonalFaceSet (0-based indices;
    adapy's are 1-based, as IFC's), else None."""
    from ada.geom import surfaces as geo_su

    if isinstance(geometry, geo_su.TriangulatedFaceSet):
        idx = [int(i) - 1 for i in geometry.indices]
        return [
            {
                "kind": "triangulated",
                "coordinates": [(float(p[0]), float(p[1]), float(p[2])) for p in geometry.coordinates],
                "faces": [idx[i : i + 3] for i in range(0, len(idx), 3)],
                "closed": geometry.closed,
            }
        ]
    if isinstance(geometry, geo_su.PolygonalFaceSet):
        return [
            {
                "kind": "polygonal",
                "coordinates": [(float(p[0]), float(p[1]), float(p[2])) for p in geometry.coordinates],
                "faces": [[int(i) - 1 for i in face] for face in geometry.faces],
                "closed": geometry.closed,
            }
        ]
    return None


def copy_guid(guid: str, k: int) -> str:
    """The GlobalId of the ``k``-th further product of an object that is in several places (``plan.places``)."""
    from ada.core.guid import create_guid

    return create_guid(f"{guid}:instance:{k}")


def instances_guid(instance) -> str:
    """The GlobalId of the proxy a Part instance's mapped items are written on (derived from the
    instanced object's, so every write of the model states the same one)."""
    from ada.core.guid import create_guid

    return create_guid(f"ifc-instances:{instance.instance_ref.guid}")


def instance_transform(place, mirrored: bool = False) -> list[float]:
    """An instance placement (axes, origin, uniform scale) as 16 floats column-major. ``mirrored``: the body it places
    is written as its mirror image (``plan.mirrored``), which the transform turns back."""
    m = np.eye(4)
    s = float(place.scale)
    m[:3, 0] = np.asarray(place.xdir, dtype=float) * s
    m[:3, 1] = np.asarray(place.ydir, dtype=float) * s
    m[:3, 2] = np.asarray(place.zdir, dtype=float) * s
    m[:3, 3] = np.asarray(place.origin, dtype=float)
    if mirrored:
        m = m @ MIRROR
    return [float(v) for v in m.flatten(order="F")]


def _curve_kinds(curve, out: set) -> None:
    from ada.geom import curves as geo_cu

    out.add(type(curve).__name__)
    for seg in getattr(curve, "segments", None) or []:
        out.add(type(seg).__name__)
        inner = getattr(seg, "parent_curve", None)
        if inner is not None:
            _curve_kinds(inner, out)
    if isinstance(curve, geo_cu.TrimmedCurve):
        out.add(type(curve.basis_curve).__name__)


def native_writer_gaps(assembly) -> list[str]:
    """What in ``assembly`` adacpp's writer records cannot state yet (as of writer-records level 3),
    one reason per kind found. A non-empty list keeps the ifcopenshell writer for this model when the
    native writer is the default (``Assembly.to_ifc(writer=None)``)."""
    from ada import BeamRevolve
    from ada.base.ifc_types import SpatialTypes
    from ada.geom import solids as geo_so

    gaps: list[str] = []

    def add(reason: str) -> None:
        if reason not in gaps:
            gaps.append(reason)

    store = assembly.__dict__.get("_ifc_store")  # never creates one
    f = store.__dict__.get("f") if store is not None else None
    try:
        if f is not None and f.by_type("IfcProduct"):
            # Read with ifcopenshell: the ifcopenshell writer passes the source entities through
            # (mapped representations with several items, types ...), the native one restates them.
            add("a model read from IFC by ifcopenshell (its source entities pass through)")
    except Exception:  # noqa: BLE001 - no file behind the store
        pass
    for part in assembly.get_all_parts_in_assembly(include_self=False):
        if part.ifc_class == SpatialTypes.IfcGrid:
            add("an IfcGrid level (grid axes)")
    from ada import Beam, BoolHalfSpace, Plate, PrimCone
    from ada.cadit.ifc.write.shapes.swept_primitives import swept_primitives_wanted
    from ada.geom import curves as geo_cu

    used = set()
    for obj in assembly.get_all_physical_objects(pipe_to_segments=True):
        mat = getattr(obj, "material", None)
        if mat is not None:
            used.add(id(mat))
        if isinstance(obj, BeamRevolve):
            add("a revolved beam (trimmed-circle axis)")
            continue
        if not isinstance(obj, (Beam, Plate)) and any(
            isinstance(getattr(b, "primitive", None), BoolHalfSpace) for b in getattr(obj, "booleans", None) or []
        ):
            add("a half-space cut on a shape (half-space operands in a solid's booleans)")
        if type(obj) is PrimCone and swept_primitives_wanted(obj):
            add("a cone asked for as a swept primitive")
        shape_geom = getattr(obj, "_geom", None) if not hasattr(obj, "_shape_store") else None
        if shape_geom is not None and isinstance(
            getattr(shape_geom, "geometry", None), (geo_cu.Edge, geo_cu.PolyLine, geo_cu.IndexedPolyCurve)
        ):
            add("a curve-only (wire) shape")
        try:
            if hasattr(obj, "is_bare_curve") and obj.is_bare_curve():
                add("a curve-only (wire) shape")
        except Exception:  # noqa: BLE001 - a proxy whose record cannot say: not a curve
            pass
        try:
            geo = obj.solid_geom().geometry if hasattr(obj, "solid_geom") else None
        except Exception:  # noqa: BLE001 - no parametric solid: the blob path decides
            continue
        kinds: set = set()
        if isinstance(geo, geo_so.FixedReferenceSweptAreaSolid):
            _curve_kinds(geo.directrix, kinds)
            if {"GradientCurve", "SegmentedReferenceCurve"} & kinds:
                add("a sweep along an alignment")
            if isinstance(geo.directrix, geo_cu.BSplineCurveWithKnots):
                # the native records sample it, and the solid is written as a faceted body
                add("a sweep along a B-spline")
        area = getattr(geo, "swept_area", None)
        for c in [getattr(area, "outer_curve", None), *(getattr(area, "inner_curves", None) or [])]:
            if c is not None:
                _curve_kinds(c, kinds)
        if "Ellipse" in kinds:
            add("an elliptical profile")
    if any(id(m) not in used for m in assembly.get_all_materials()):
        add("a material no object uses")
    return gaps


def weld_property_sets(weld) -> dict[str, dict]:
    """A weld's property sets: ``Pset_FastenerWeld`` and the adapy reconstruction parameters
    (profile, xdir, the welded members' GlobalIds), which geometry alone cannot carry."""
    import json

    from ada.cadit.ifc.write.property_sets import DEFAULT_PROPERTY_SET

    return {
        "Pset_FastenerWeld": {"Type1": weld.type.value},
        DEFAULT_PROPERTY_SET: {
            "weld_type": weld.type.value,
            "xdir": json.dumps([float(c) for c in weld.xdir]),
            "profile": json.dumps([[float(c) for c in pt] for pt in weld.profile]),
            # Member GUIDs are resolved back to the welded elements in a post-import pass
            # (members may be imported after the weld).
            "members": json.dumps([m.guid for m in weld.members]),
        },
    }


# --------------------------------------------------------------------------------------------- #
# The description
# --------------------------------------------------------------------------------------------- #
@dataclass
class PlanObject:
    """The fields every rooted thing carries (adacpp's ``Obj``)."""

    ifc_class: str
    guid: str
    name: str
    description: str | None = None
    object_type: str | None = None
    tag: str | None = None
    long_name: str | None = None
    predefined_type: str | None = None
    #: Any other attribute by its schema name (``CompositionType``, ``Elevation``, ...).
    attributes: dict[str, Any] = field(default_factory=dict)
    #: World matrix, 16 floats column-major, in model units. None: no placement.
    placement: list[float] | None = None
    #: GlobalId of the container (a spatial level, or an element such as an equipment). None: the
    #: project.
    parent: str | None = None
    psets: dict[str, dict] = field(default_factory=dict)

    def as_record(self) -> dict:
        """The adacpp object description (``Obj``) of this item: None/empty fields left out."""
        out: dict[str, Any] = {"ifc_class": self.ifc_class, "guid": self.guid, "name": self.name}
        for key in ("description", "object_type", "tag", "long_name", "predefined_type", "placement", "parent"):
            value = getattr(self, key)
            if value is not None:
                out[key] = value
        if self.attributes:
            out["attributes"] = dict(self.attributes)
        if self.psets:
            out["psets"] = {k: dict(v) for k, v in self.psets.items()}
        return out


@dataclass
class SpatialLevel(PlanObject):
    """A Part (or the assembly's site) as a container: a spatial element, an element assembly, or
    an element (an equipment, an entity choice)."""

    source: Any = None
    #: True when the level is an element (contained in / aggregated into its parent).
    element: bool = False
    #: True when SPS002 puts an IfcBuilding between this storey and the site it sits on.
    implicit_building: bool = False
    ports: list[PlanObject] = field(default_factory=list)


@dataclass
class ExportOpening:
    """A non-half-space boolean as the IfcOpeningElement voiding its host."""

    guid: str
    name: str
    boolean: Any
    #: The primitive's world matrix (16 floats column-major).
    placement: list[float]
    #: The primitive, where the first transform of the geometry it cuts puts it (``plan.places``).
    primitive: Any = None
    scale: float = 1.0
    #: Set by a writer that wrote circles or arcs of it as polygons.
    sampled: bool = False

    def geometry(self) -> Geometry:
        """The opening's solid in the frame ``placement`` states."""
        geometry = body_geometry(self.primitive or self.boolean.primitive)
        return scale_geometry(geometry, self.scale) if self.scale != 1.0 else geometry

    def blob(self) -> bytes:
        """That solid as an NGEOM blob. adacpp writes the circles and arcs in one as polygons."""
        from ada.cadit.ngeom.serialize import _Encoder

        enc = _Encoder()
        return bytes(enc.finish([(enc.root(self.geometry()), self.name)]))


@dataclass
class ExportProduct(PlanObject):
    """A physical object (or a weld) as the IfcProduct it is written as."""

    source: Any = None
    material: dict | None = None
    color: list[float] | None = None
    openings: list[ExportOpening] = field(default_factory=list)
    #: Half-space booleans, in the order applied (written as clipping results).
    cuts: list[Any] = field(default_factory=list)
    #: An axis polyline (weld path), product-local points; None: no axis representation.
    axis: list[tuple[float, float, float]] | None = None
    #: Whether its placement in the world is left-handed: it is written as its mirror image then (``plan.mirrored``).
    mirrored: bool = False
    #: True when an ``IfcBeamType`` of the object's section types it.
    typed_by_section: bool = False
    #: Set by a writer that wrote circles or arcs of its body as polygons.
    sampled: bool = False


@dataclass
class ExportGroup(PlanObject):
    """A group or system: IfcGroup, IfcDistributionSystem, ..."""

    members: list[str] = field(default_factory=list)
    #: GlobalIds of the spatial elements a system services (IfcRelServicesBuildings).
    services: list[str] = field(default_factory=list)


@dataclass
class IfcExportPlan:
    """Everything an IFC writer writes for one assembly."""

    project: PlanObject
    units: str
    levels: list[SpatialLevel] = field(default_factory=list)
    products: list[ExportProduct] = field(default_factory=list)
    groups: list[ExportGroup] = field(default_factory=list)
    #: Relationships other than containment, groups and voids (IfcRelConnectsPorts ...): adacpp's
    #: ``relations`` form, reference attributes as GlobalIds.
    relations: list[dict] = field(default_factory=list)
    #: Part instances: (proxy, [(source GlobalId, 16-float transform)]) -- an
    #: IfcBuildingElementProxy of IfcMappedItems of the instanced object's body.
    instances: list[tuple[PlanObject, list[tuple[str, list[float]]]]] = field(default_factory=list)
    #: Free-standing IfcDistributionPorts at the model boundary (a system's site terminals).
    site_ports: list[PlanObject] = field(default_factory=list)
    #: Objects the walk could not describe, with the reason.
    skipped: list[tuple[str, str]] = field(default_factory=list)


# --------------------------------------------------------------------------------------------- #
# The walk
# --------------------------------------------------------------------------------------------- #
def _levels(assembly, schema: IfcSchemaInfo) -> list[SpatialLevel]:
    site = SpatialLevel(
        ifc_class="IfcSite",
        guid=assembly.guid,
        name=str(assembly.name),
        attributes={"CompositionType": "ELEMENT"},
        placement=[float(v) for v in np.eye(4).flatten(order="F")],
        psets=element_psets(assembly.metadata),
        source=assembly,
    )
    out = [site]
    entity_of: dict[int, str] = {id(assembly): "IfcSite"}
    for part in assembly.get_all_parts_in_assembly(include_self=False):
        parent = part.parent
        parent_entity = entity_of.get(id(parent), "IfcSite")
        decided = spatial_entity(part, parent_entity, schema)
        choice = decided.choice
        entity_of[id(part)] = choice.entity
        meta = part.metadata or {}
        attrs: dict[str, Any] = {}
        long_name = None
        if not decided.element:
            if choice.entity not in ("IfcElementAssembly", "IfcGrid"):
                long_name = meta.get("LongName", None)
            if choice.entity not in ("IfcSpatialZone", "IfcElementAssembly", "IfcGrid"):
                attrs["CompositionType"] = meta.get("CompositionType", "ELEMENT")
            if choice.entity == "IfcBuildingStorey":
                attrs["Elevation"] = float(part.placement.origin[2])
        level = SpatialLevel(
            ifc_class=choice.entity,
            guid=part.guid,
            name=str(part.name),
            description=meta.get("Description", None),
            object_type=choice.object_type,
            long_name=long_name,
            predefined_type=choice.predefined_type,
            attributes=attrs,
            placement=_part_placement(part),
            parent=parent.guid if parent is not None else None,
            psets=element_psets(meta),
            source=part,
            element=decided.element,
            implicit_building=decided.implicit_building,
        )
        if decided.implicit_building:
            # buildingSMART SPS002: a storey is aggregated by an IfcBuilding, never by the site.
            parent_level = next(lv for lv in out if lv.guid == level.parent)
            level.parent = _implicit_building(out, parent_level).guid
        out.append(level)
        for port in getattr(part, "ports", None) or []:
            level.ports.append(_port(port))
    return out


#: ObjectType of the IfcBuilding put between a site and its storeys (SPS002), so a reader skips it.
IMPLICIT_BUILDING_TAG = "ada:implicit-building"


def implicit_building_guid(parent_guid: str) -> str:
    """The GlobalId of the implicit IfcBuilding under the site / project ``parent_guid``."""
    from ada.core.guid import create_guid

    return create_guid(f"ifc-implicit-building:{parent_guid}")


def _implicit_building(levels: list[SpatialLevel], parent: SpatialLevel) -> SpatialLevel:
    guid = implicit_building_guid(parent.guid)
    for lv in levels:
        if lv.guid == guid:
            return lv
    building = SpatialLevel(
        ifc_class="IfcBuilding",
        guid=guid,
        name=f"{parent.name or 'Site'} Building",
        object_type=IMPLICIT_BUILDING_TAG,
        attributes={"CompositionType": "ELEMENT"},
        placement=list(parent.placement) if parent.placement is not None else None,
        parent=parent.guid,
    )
    levels.append(building)
    return building


_FLOW_DIRECTION_MAP = {"IN": "SINK", "OUT": "SOURCE", "INOUT": "SOURCEANDSINK"}


def _port(port, description: str | None = None) -> PlanObject:
    # In the equipment, as the port is, and so placed with it; a site's port has none.
    world = np.eye(4)
    if port.parent is not None:
        world = np.reshape(_part_placement(port.parent), (4, 4), order="F")
    position = local_point(port.position, port.parent is not None and is_mirrored(port.parent))
    world[:3, 3] = world[:3, :3] @ position + world[:3, 3]
    return PlanObject(
        ifc_class="IfcDistributionPort",
        guid=port.guid,
        name=str(port.name),
        description=description,
        object_type=port.category,
        attributes={"FlowDirection": _FLOW_DIRECTION_MAP[port.direction.value]},
        placement=[float(v) for v in world.flatten(order="F")],
    )


def _spatial_ancestor_guid(part, plan_levels: dict[str, SpatialLevel]) -> str | None:
    """The nearest ancestor written as a spatial element (not an element / assembly)."""
    p = part
    while p is not None:
        lv = plan_levels.get(getattr(p, "guid", None))
        if lv is not None and not lv.element and lv.ifc_class not in ("IfcElementAssembly", "IfcGrid"):
            return lv.guid
        p = getattr(p, "parent", None)
    return None


def _product(obj, schema: IfcSchemaInfo, parent_guid: str | None) -> ExportProduct:
    from ada import Beam, BoolHalfSpace, PipeSegElbow, PipeSegStraight, Shape

    mirrored = is_mirrored(obj)
    choice = product_entity(obj, schema)
    typed = False
    description = None
    if isinstance(obj, Beam):
        from ada.cadit.ifc.plan.classes import beam_entity

        choice, typed = beam_entity(obj, schema)
        description = obj.section.sec_str
    elif isinstance(obj, PipeSegElbow):
        description = "Curved pipe segment"
    elif isinstance(obj, PipeSegStraight):
        description = "Pipe segment"
        typed = True
    if isinstance(obj, PipeSegElbow):
        typed = True
    meta = obj.metadata or {}
    psets = element_psets(meta)
    if isinstance(obj, PipeSegElbow):
        p1, p2, midpoint = (local_point(getattr(obj.arc_seg, k), mirrored) for k in ("p1", "p2", "midpoint"))
        psets.setdefault(
            "Properties",
            {
                "bend_radius": obj.bend_radius,
                "p1": [float(c) for c in p1],
                "p2": [float(c) for c in p2],
                "midpoint": [float(c) for c in midpoint],
            },
        )
    col = getattr(obj, "color", None)
    openings, cuts = [], []
    transforms = body_transforms(obj) if isinstance(obj, Shape) and obj.booleans else None
    for pen in getattr(obj, "booleans", None) or []:
        prim = getattr(pen, "primitive", None)
        if prim is None:
            continue
        if isinstance(prim, BoolHalfSpace):
            cuts.append(pen)
        else:
            opening = ExportOpening(
                guid=opening_guid(pen), name=str(pen.name), boolean=pen, placement=world_placement(prim)
            )
            if transforms:
                opening.primitive, scales = carried_primitive(prim, obj, transforms[0])
                if np.ptp(scales) > 1e-5 * scales.max():
                    raise ValueError("cut in a system that scales its axes differently")
                opening.placement, opening.scale = world_placement(opening.primitive), float(scales.mean())
            openings.append(opening)
    return ExportProduct(
        ifc_class=choice.entity,
        guid=obj.guid,
        name=str(obj.name),
        description=description,
        object_type=choice.object_type,
        predefined_type=choice.predefined_type,
        placement=world_placement(obj, mirrored),
        parent=parent_guid,
        psets=psets,
        mirrored=mirrored,
        source=obj,
        material=material_record(getattr(obj, "material", None)),
        color=[float(c) for c in col][:4] if col is not None else None,
        openings=openings,
        cuts=cuts,
        typed_by_section=typed,
    )


def _weld_product(weld, parent_guid: str | None) -> ExportProduct:
    axis = None
    mirrored = getattr(weld, "geometry", None) is not None and is_mirrored(weld.geometry)
    if weld.p1 is not None and weld.p2 is not None:
        axis = [tuple(float(c) for c in weld.p1.p), tuple(float(c) for c in weld.p2.p)]
    else:
        pts = getattr(weld.sweep_curve, "points3d", None)
        if pts:
            axis = [tuple(float(c) for c in p) for p in pts]
    if axis is not None and mirrored:
        axis = [tuple(float(c) for c in local_point(p, True)) for p in axis]
    return ExportProduct(
        ifc_class="IfcFastener",
        guid=weld.guid,
        name=str(weld.name),
        predefined_type="WELD",
        placement=world_placement(weld.geometry) if getattr(weld, "geometry", None) is not None else None,
        parent=parent_guid,
        psets=weld_property_sets(weld),
        source=weld,
        axis=axis,
    )


def _iter_products(assembly) -> Iterator:
    from ada.api.mass import MassPoint

    for obj in assembly.get_all_physical_objects(pipe_to_segments=True):
        if isinstance(obj, MassPoint):
            continue  # no body
        yield obj


def build_export_plan(assembly, schema: IfcSchemaInfo | None = None) -> IfcExportPlan:
    """Walk ``assembly`` once into the :class:`IfcExportPlan` both IFC writers write."""
    from ada import Beam, PipeSegElbow, PipeSegStraight

    schema = schema or PassThroughSchemaInfo()
    project_name = (assembly.metadata or {}).get("project") or str(assembly.name)
    plan = IfcExportPlan(
        project=PlanObject(
            ifc_class="IfcProject",
            guid=_project_guid(assembly),
            name=str(project_name),
        ),
        units=str(getattr(assembly.units, "value", assembly.units)),
    )
    plan.levels = _levels(assembly, schema)
    levels_by_guid = {lv.guid: lv for lv in plan.levels}

    pipe_segments: dict[int, list[str]] = {}
    for obj in _iter_products(assembly):
        parent = getattr(obj, "parent", None)
        if isinstance(obj, (PipeSegStraight, PipeSegElbow)):
            pipe = parent
            owner = getattr(pipe, "parent", None)
            parent_guid = _spatial_ancestor_guid(owner, levels_by_guid)
            if pipe is not None:
                pipe_segments.setdefault(id(pipe), []).append(obj.guid)
        elif isinstance(obj, Beam) and (obj.metadata or {}).get("segment_ifc_class"):
            parent_guid = _spatial_ancestor_guid(parent, levels_by_guid)
        else:
            parent_guid = getattr(parent, "guid", None) if parent is not None else None
        try:
            plan.products.append(_product(obj, schema, parent_guid))
        except Exception as exc:  # noqa: BLE001 - an object the plan cannot describe is reported
            plan.skipped.append((str(getattr(obj, "name", obj)), f"{type(exc).__name__}: {exc}"))

    for part in assembly.get_all_parts_in_assembly(include_self=True):
        for weld in getattr(part, "welds", None) or []:
            plan.products.append(_weld_product(weld, part.guid))

    for part in assembly.get_all_parts_in_assembly(include_self=True):
        for instance in (getattr(part, "instances", None) or {}).values():
            elem = instance.instance_ref
            proxy = PlanObject(
                ifc_class="IfcBuildingElementProxy",
                guid=instances_guid(instance),
                name=f"{elem.name}_instances",
                description="Mapped Instances",
            )
            mirrored = is_mirrored(elem)
            plan.instances.append((proxy, [(elem.guid, instance_transform(p, mirrored)) for p in instance.placements]))

    _groups(assembly, plan, levels_by_guid, pipe_segments)
    return plan


def _project_guid(assembly) -> str:
    """The project's GlobalId: one stated in the assembly's metadata, else derived from the
    assembly's own GlobalId (so two models never share one, and one model keeps its own)."""
    from ada.core.guid import create_guid

    stated = (assembly.metadata or {}).get("project_guid")
    return str(stated) if stated else create_guid(f"ifc-project:{assembly.guid}")


def _groups(assembly, plan: IfcExportPlan, levels_by_guid: dict, pipe_segments: dict[int, list[str]]) -> None:
    from ada import Beam, Pipe

    # Part groups -> IfcGroup.
    for part in assembly.get_all_parts_in_assembly(include_self=True):
        for group in (getattr(part, "groups", None) or {}).values():
            plan.groups.append(
                ExportGroup(
                    ifc_class="IfcGroup",
                    guid=group.guid,
                    name=str(group.name),
                    description=group.description,
                    members=[m.guid for m in group.members if hasattr(m, "guid")],
                )
            )

    # Every routed pipe -> an IfcDistributionSystem of its segments, servicing its spatial level.
    pipe_groups: dict[str, ExportGroup] = {}
    for obj in assembly.get_all_physical_objects():
        if not isinstance(obj, Pipe):
            continue
        segs = pipe_segments.get(id(obj), [])
        if not segs:
            continue
        spatial = _spatial_ancestor_guid(obj.parent, levels_by_guid)
        grp = ExportGroup(
            ifc_class="IfcDistributionSystem",
            guid=obj.guid,
            name=str(obj.name),
            predefined_type="NOTDEFINED",
            members=list(segs),
            services=[spatial] if spatial else [],
        )
        pipe_groups[obj.guid] = grp
        plan.groups.append(grp)

    # Logical systems fold onto their route's distribution system (as write_ifc_systems does).
    for system in getattr(assembly, "systems", None) or []:
        route = [pipe_groups[g.guid] for g in system.route_geometry if g.guid in pipe_groups]
        if route:
            primary = route[0]
            for extra in route[1:]:
                primary.members += [m for m in extra.members if m not in primary.members]
                plan.groups.remove(extra)
        else:
            beams = [g for g in system.route_geometry if isinstance(g, Beam)]
            if beams:
                spatial = _spatial_ancestor_guid(beams[0].parent, levels_by_guid)
                primary = ExportGroup(
                    ifc_class="IfcDistributionSystem",
                    guid=beams[0].guid,
                    name=str(system.name),
                    members=[b.guid for b in beams],
                    services=[spatial] if spatial else [],
                )
                plan.groups.append(primary)
            else:
                members = [m.guid for m in getattr(system, "members", ()) if hasattr(m, "guid")]
                if not members:
                    continue
                primary = ExportGroup(
                    ifc_class="IfcDistributionSystem",
                    guid=member_system_guid(system),
                    name=str(system.name),
                )
                plan.groups.append(primary)
        primary.name = str(system.name)
        primary.predefined_type = system_predefined_type(system, plan_schema_enum(plan))
        extra = [eq.guid for eq in system.connected_equipment] + [
            m.guid for m in getattr(system, "members", ()) if hasattr(m, "guid")
        ]
        primary.members += [g for g in extra if g not in primary.members]
        if len(system.ports) >= 2:
            p_start, p_end = system.ports[0], system.ports[-1]
            for port in (p_start, p_end):
                if getattr(port, "is_site", False) and all(p.guid != port.guid for p in plan.site_ports):
                    # A site terminal is a free-standing port at the model boundary: nested on no
                    # element, contained in nothing (as the ifcopenshell writer's _write_site_port).
                    plan.site_ports.append(_port(port, description="site"))
            plan.relations.append(
                {
                    "ifc_class": "IfcRelConnectsPorts",
                    "name": f"{system.name}_run",
                    "attributes": {"RelatingPort": p_start.guid, "RelatedPort": p_end.guid},
                }
            )


#: Where a system with no routed run keeps the GlobalId of the IfcDistributionSystem written for it.
MEMBER_SYSTEM_GUID_KEY = "ifc_member_system_guid"


def member_system_guid(system) -> str:
    """The GlobalId of the IfcDistributionSystem a system with no routed run is written as: kept in
    the system's metadata on first use, so every later write (by either writer) reuses it."""
    from ada.core.guid import create_guid

    meta = system.metadata
    guid = meta.get(MEMBER_SYSTEM_GUID_KEY)
    if not guid:
        guid = meta[MEMBER_SYSTEM_GUID_KEY] = create_guid()
    return guid


def plan_schema_enum(plan: IfcExportPlan) -> frozenset[str]:
    """The ``IfcDistributionSystemEnum`` items the plan states system types against.

    IFC4 and IFC4X3 list the same items adapy asks for; a writer with its schema at hand narrows
    them."""
    return frozenset(
        {
            "AIRCONDITIONING",
            "AUDIOVISUAL",
            "CHEMICAL",
            "CHILLEDWATER",
            "COMMUNICATION",
            "COMPRESSEDAIR",
            "CONDENSERWATER",
            "CONTROL",
            "CONVEYING",
            "DATA",
            "DISPOSAL",
            "DOMESTICCOLDWATER",
            "DOMESTICHOTWATER",
            "DRAINAGE",
            "EARTHING",
            "ELECTRICAL",
            "ELECTROACOUSTIC",
            "EXHAUST",
            "FIREPROTECTION",
            "FUEL",
            "GAS",
            "HAZARDOUS",
            "HEATING",
            "LIGHTING",
            "LIGHTNINGPROTECTION",
            "MUNICIPALSOLIDWASTE",
            "OIL",
            "OPERATIONAL",
            "POWERGENERATION",
            "RAINWATER",
            "REFRIGERATION",
            "SECURITY",
            "SEWAGE",
            "SIGNAL",
            "STORMWATER",
            "TELEPHONE",
            "TV",
            "VACUUM",
            "VENT",
            "VENTILATION",
            "WASTEWATER",
            "WATERSUPPLY",
            "USERDEFINED",
            "NOTDEFINED",
        }
    )
