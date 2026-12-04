"""Which IFC class (and predefined type) an ada object or Part is written as -- one decision for
every IFC writer.

The schema questions an entity choice asks (is this a concrete ``IfcElement``? which predefined
types does it list?) go through a small :class:`IfcSchemaInfo` so the decision itself stays free of
ifcopenshell: the ifcopenshell writer answers them from ``ifcopenshell_wrapper``
(``write.entity_choice.IfcOpenShellSchemaInfo``), the native writer from adacpp's schema table once
it is exposed (until then :class:`PassThroughSchemaInfo` takes the request as stated).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from ada.base.ifc_types import IFC_ENTITY_KEY
from ada.config import logger

__all__ = [
    "IfcEntityChoice",
    "IfcSchemaInfo",
    "PassThroughSchemaInfo",
    "resolve_entity_choice",
    "segment_entity_class",
    "fitting_entity_class",
    "fitting_predefined_type",
    "routed_run_class",
    "shape_entity",
    "beam_entity",
    "spatial_entity",
    "system_predefined_type",
    "product_entity",
]


@dataclass(frozen=True)
class IfcEntityChoice:
    entity: str
    predefined_type: str | None = None
    #: Set with ``predefined_type == "USERDEFINED"``: the requested value the schema does not list.
    object_type: str | None = None

    def attributes(self) -> dict[str, Any]:
        """The ``PredefinedType``/``ObjectType`` attributes to create the entity with."""
        out: dict[str, Any] = {}
        if self.predefined_type:
            out["PredefinedType"] = self.predefined_type
        if self.object_type:
            out["ObjectType"] = self.object_type
        return out


class IfcSchemaInfo(Protocol):
    """The schema questions an entity choice asks."""

    #: Upper-case schema names to look a per-schema override up by (e.g. ``["IFC4X3_ADD2", "IFC4X3"]``).
    schema_keys: list[str]

    def element_entity(self, entity: str) -> str | None:
        """The canonical name of ``entity`` when it is a concrete ``IfcElement`` subtype, else None."""

    def predefined_items(self, entity: str) -> tuple[str, ...] | None:
        """The items of ``entity``'s ``PredefinedType`` enumeration, None when it has none."""

    def enum_items(self, enum: str) -> frozenset[str]:
        """The items of the enumeration type ``enum``; empty when the schema has no such enum."""


@dataclass
class PassThroughSchemaInfo:
    """Schema answers for a writer with no schema table at hand: every requested entity is taken
    as stated and validated by the writer itself."""

    schema: str = "IFC4X3_ADD2"

    @property
    def schema_keys(self) -> list[str]:
        return [self.schema.upper()]

    def element_entity(self, entity: str) -> str | None:
        return entity or None

    def predefined_items(self, entity: str) -> tuple[str, ...] | None:
        return None

    def enum_items(self, enum: str) -> frozenset[str]:
        return frozenset()


def resolve_entity_choice(metadata: dict | None, schema: IfcSchemaInfo) -> IfcEntityChoice | None:
    """The entity ``metadata`` asks for (:data:`IFC_ENTITY_KEY`) in ``schema``, or None to write
    the default.

    A per-schema override replaces the keys it names. An entity that is not a concrete
    ``IfcElement`` subtype in the schema is ignored with a warning. A predefined type the
    entity's enumeration does not list is written as ``USERDEFINED`` with the value as
    ``ObjectType``.
    """
    spec = (metadata or {}).get(IFC_ENTITY_KEY)
    if not isinstance(spec, dict) or not spec.get("entity"):
        return None
    resolved = {k: spec.get(k) for k in ("entity", "predefined_type")}
    overrides = {str(k).upper(): v for k, v in (spec.get("schemas") or {}).items()}
    for key in schema.schema_keys:
        if isinstance(overrides.get(key), dict):
            resolved.update(overrides[key])
            break

    entity = str(resolved.get("entity") or "").strip()
    name = schema.element_entity(entity) if entity else None
    if name is None:
        logger.warning(
            "ifc-write: %r is not a concrete IfcElement in %s; writing the default entity",
            entity,
            schema.schema_keys[0] if schema.schema_keys else "?",
        )
        return None

    predefined = str(resolved.get("predefined_type") or "").strip().upper() or None
    items = schema.predefined_items(name)
    if predefined is None:
        return IfcEntityChoice(name)
    if items is None:
        # The entity has no PredefinedType -- or, with no schema table at hand, the writer itself
        # validates the requested item.
        return IfcEntityChoice(name, predefined if isinstance(schema, PassThroughSchemaInfo) else None)
    if predefined in items:
        return IfcEntityChoice(name, predefined)
    return IfcEntityChoice(name, "USERDEFINED", predefined)


# --------------------------------------------------------------------------------------------- #
# Flow segments (pipes, ducts, cable trays)
# --------------------------------------------------------------------------------------------- #
_VALID_SEGMENT_CLASSES = ("IfcPipeSegment", "IfcCableSegment", "IfcDuctSegment")


def segment_entity_class(pipe_seg) -> str:
    """Entity class for a straight pipe segment, from the segment's (or its parent pipe's)
    ``segment_ifc_class`` metadata; defaults to ``IfcPipeSegment``."""
    meta = getattr(pipe_seg, "metadata", None) or {}
    cls = meta.get("segment_ifc_class")
    if cls is None and getattr(pipe_seg, "parent", None) is not None:
        cls = (getattr(pipe_seg.parent, "metadata", None) or {}).get("segment_ifc_class")
    if cls is None:
        return "IfcPipeSegment"
    if cls not in _VALID_SEGMENT_CLASSES:
        raise ValueError(f"Unsupported segment_ifc_class {cls!r}; expected one of {_VALID_SEGMENT_CLASSES}")
    return cls


def fitting_entity_class(pipe_seg) -> str:
    """Fitting class matching the segment class (IfcPipeFitting/IfcCableFitting/IfcDuctFitting)."""
    return segment_entity_class(pipe_seg).replace("Segment", "Fitting")


def fitting_predefined_type(fitting_class: str) -> str:
    """An elbow's predefined type: ``BEND``, except where the enumeration has no such item."""
    # IfcCableFittingTypeEnum has no BEND literal
    return "NOTDEFINED" if fitting_class == "IfcCableFitting" else "BEND"


def routed_run_class(beam) -> str | None:
    """The flow-segment class of a routed duct / cable-tray run beam (``segment_ifc_class``
    metadata), None for a structural beam."""
    return (getattr(beam, "metadata", None) or {}).get("segment_ifc_class") or None


# --------------------------------------------------------------------------------------------- #
# Products
# --------------------------------------------------------------------------------------------- #
def shape_entity(shape, schema: IfcSchemaInfo) -> IfcEntityChoice:
    """A Shape's entity: a requested entity choice, else its ``ifc_class``; a MassPoint is a
    proxy tagged ``MassPoint`` (so it reads back as one)."""
    from ada.api.mass import MassPoint
    from ada.base.ifc_types import ShapeTypes

    if isinstance(shape, MassPoint):
        cls = shape.ifc_class
        entity = str(cls.value) if isinstance(cls, ShapeTypes) else str(cls)
        return IfcEntityChoice(entity, None, "MassPoint")
    choice = resolve_entity_choice(shape.metadata, schema)
    if choice is not None:
        return choice
    cls = shape.ifc_class
    return IfcEntityChoice(str(cls.value) if isinstance(cls, ShapeTypes) else str(cls))


def beam_entity(beam, schema: IfcSchemaInfo) -> tuple[IfcEntityChoice, bool]:
    """A beam's entity and whether it is typed by its section (an ``IfcBeamType`` occurrence).

    A routed run is its flow-segment class; a beam the provider typed as something else (a pipe
    sleeve drawn as a section) is that entity, not an ``IfcBeamType`` occurrence; any other beam is
    an ``IfcBeam`` with ``ObjectType`` "Beam"."""
    run = routed_run_class(beam)
    if run is not None:
        return IfcEntityChoice(run, None, "Beam"), True
    choice = resolve_entity_choice(beam.metadata, schema)
    if choice is not None and choice.entity != "IfcBeam":
        return choice, False
    return IfcEntityChoice("IfcBeam", None, "Beam"), True


def product_entity(obj, schema: IfcSchemaInfo) -> IfcEntityChoice:
    """The entity any physical object (as ``get_all_physical_objects(pipe_to_segments=True)``
    yields them) is written as."""
    from ada import Beam, PipeSegElbow, PipeSegStraight, Plate, PlateCurved, Shape, Wall

    if isinstance(obj, Beam):
        return beam_entity(obj, schema)[0]
    if isinstance(obj, (Plate, PlateCurved)):
        return IfcEntityChoice("IfcPlate")
    if isinstance(obj, PipeSegElbow):
        cls = fitting_entity_class(obj)
        return IfcEntityChoice(cls, fitting_predefined_type(cls))
    if isinstance(obj, PipeSegStraight):
        return IfcEntityChoice(segment_entity_class(obj))
    if isinstance(obj, Wall):
        return IfcEntityChoice("IfcWall")
    if isinstance(obj, Shape):
        return shape_entity(obj, schema)
    return IfcEntityChoice("IfcBuildingElementProxy")


# --------------------------------------------------------------------------------------------- #
# Spatial levels and systems
# --------------------------------------------------------------------------------------------- #
@dataclass(frozen=True)
class SpatialEntity:
    """How a Part is written: ``choice`` the entity, ``element`` True when it is an element (an
    equipment or an entity choice: contained in / aggregated into its parent, not a spatial
    container), ``implicit_building`` True when a storey needs the IfcBuilding SPS002 puts between
    it and a site."""

    choice: IfcEntityChoice
    element: bool = False
    implicit_building: bool = False


_SPATIAL_PARENTS = ("IfcSite", "IfcProject")


def spatial_entity(
    part, parent_entity: str | None, schema: IfcSchemaInfo, parent_is_element: bool | None = None
) -> SpatialEntity:
    """The entity ``part`` is written as under a parent written as ``parent_entity``.

    ``parent_is_element``: whether that parent is an ``IfcElement``, where the caller can ask its
    schema; else it is judged from the entity name (every spatial class adapy writes is known)."""
    from ada.api.spatial.equipment import Equipment
    from ada.base.ifc_types import SpatialTypes as ITyp

    if isinstance(part, Equipment):
        return SpatialEntity(IfcEntityChoice(part.ifc_element_class), element=True)
    ifc_class = part.ifc_class
    implicit = ifc_class == ITyp.IfcBuildingStorey and parent_entity in _SPATIAL_PARENTS
    choice = resolve_entity_choice(part.metadata, schema)
    if choice is not None:
        return SpatialEntity(choice, element=True, implicit_building=implicit)
    if parent_is_element is None:
        parent_is_element = parent_entity is not None and _is_element_parent(parent_entity)
    if parent_is_element and ifc_class not in (ITyp.IfcElementAssembly, ITyp.IfcGrid):
        # A spatial element cannot decompose an element: a part inside one is an assembly.
        ifc_class = ITyp.IfcElementAssembly
    value = ifc_class.value if hasattr(ifc_class, "value") else str(ifc_class)
    return SpatialEntity(IfcEntityChoice(value), implicit_building=implicit)


_SPATIAL_CLASSES = frozenset(
    {
        "IfcSite",
        "IfcBuilding",
        "IfcBuildingStorey",
        "IfcSpace",
        "IfcSpatialZone",
        "IfcFacility",
        "IfcFacilityPart",
        "IfcExternalSpatialElement",
        "IfcProject",
    }
)


def _is_element_parent(entity: str) -> bool:
    return entity not in _SPATIAL_CLASSES


def system_predefined_type(system, enum_items: frozenset[str] = frozenset()) -> str:
    """A System's ``IfcDistributionSystem.PredefinedType``: the requested type where the schema's
    ``IfcDistributionSystemEnum`` (``enum_items``) lists it, else the system kind's default."""
    from ada.api.systems.base import (
        CableSystem,
        DuctSystem,
        ElectricalSystem,
        PipingSystem,
    )
    from ada.assets.relation_lookup import SYSTEM_TYPE_KEY

    asked = str((system.metadata or {}).get(SYSTEM_TYPE_KEY) or "").upper()
    if asked and asked in enum_items:
        return asked
    if isinstance(system, ElectricalSystem):
        return "ELECTRICAL"
    if isinstance(system, CableSystem):
        return "SIGNAL"
    if isinstance(system, DuctSystem):
        return "VENTILATION"
    if isinstance(system, PipingSystem):
        return "WATERSUPPLY"
    return "NOTDEFINED"
