from __future__ import annotations

import math
from functools import lru_cache
from typing import Any, Iterable, Iterator, NamedTuple

import ifcopenshell.api
import ifcopenshell.util.element
import ifcopenshell.util.unit

from ada.base.units import Units
from ada.cadit.ifc.convert_length_unit_patch import Patcher
from ada.cadit.ifc.plan.units import (
    IFC_SCALED_UNIT_TYPES,
    ifc_si_prefix,
    ifc_unit_scale,
)
from ada.cadit.ifc.sections_props import scale_profile_section_props
from ada.config import logger


def convert_units(units: Units, f: ifcopenshell.file):
    units_str = "MILLIMETERS" if units == Units.MM else "METERS"

    task = Patcher(src=None, file=f, logger=None, unit=units_str)
    task.patch()

    return task.file_patched


def is_attr_type(
    content_type: ifcopenshell.ifcopenshell_wrapper.named_type | ifcopenshell.ifcopenshell_wrapper.type_declaration,
    ifc_unit_type_name: str,
) -> ifcopenshell.ifcopenshell_wrapper.type_declaration | None:
    cur_decl = content_type
    while hasattr(cur_decl, "declared_type") is True:
        cur_decl = cur_decl.declared_type()
        if hasattr(cur_decl, "name") is False:
            continue
        if cur_decl.name() == ifc_unit_type_name:
            return cur_decl

    if isinstance(cur_decl, ifcopenshell.ifcopenshell_wrapper.aggregation_type):
        res = cur_decl.type_of_element()
        if hasattr(res, "declared_type") is False:
            # it's likely a list of lists situation
            subres = res.type_of_element()
            if hasattr(subres, "declared_type"):
                res = subres
        cur_decl = res.declared_type()
        if hasattr(cur_decl, "name") and cur_decl.name() == ifc_unit_type_name:
            return cur_decl
        while hasattr(cur_decl, "declared_type") is True:
            cur_decl = cur_decl.declared_type()
            if hasattr(cur_decl, "name") is False:
                continue
            if cur_decl.name() == ifc_unit_type_name:
                return cur_decl

    return None


def iter_element_and_attributes_per_type(
    ifc_file: ifcopenshell.file, attr_type_name: str
) -> Iterable[tuple[ifcopenshell.entity_instance, ifcopenshell.ifcopenshell_wrapper.attribute, Any, str]]:
    schema_map = {"IFC4X3": "IFC4X3_ADD2"}
    schema_name = schema_map.get(ifc_file.schema, ifc_file.schema)
    schema = ifcopenshell.ifcopenshell_wrapper.schema_by_name(schema_name)

    for element in ifc_file:
        entity = schema.declaration_by_name(element.is_a())
        attrs = entity.all_attributes()
        for i, (attr, val, is_derived) in enumerate(zip(attrs, list(element), entity.derived())):
            if is_derived:
                continue

            # Get all methods and attributes of the element
            attr_type = attr.type_of_attribute()
            base_type = is_attr_type(attr_type, attr_type_name)
            if base_type is None:
                continue

            if val is None:
                continue

            yield element, attr, val


def convert_list_values(value, old_length, new_length):
    for v in value:
        if isinstance(v, tuple):
            yield tuple([x for x in convert_list_values(v, old_length, new_length)])
        else:
            yield ifcopenshell.util.unit.convert_unit(v, old_length, new_length)


def convert_file_length_units(ifc_file: ifcopenshell.file, units: Units) -> ifcopenshell.file:
    """Converts all units in an IFC file to the specified target units. Returns a new file."""
    target_units = "MILLIMETERS" if units == Units.MM else "METERS"
    prefix = "MILLI" if target_units == "MILLIMETERS" else None

    # Copy all elements from the original file to the patched file
    file_patched = ifcopenshell.file.from_string(ifc_file.to_string())

    unit_assignment = ifcopenshell.util.unit.get_unit_assignment(file_patched)

    old_length = [u for u in unit_assignment.Units if getattr(u, "UnitType", None) == "LENGTHUNIT"][0]
    new_length = ifcopenshell.api.run("unit.add_si_unit", file_patched, unit_type="LENGTHUNIT", prefix=prefix)

    # Traverse all elements and their nested attributes in the file and convert them
    for element, attr, val in iter_element_and_attributes_per_type(file_patched, "IfcLengthMeasure"):
        if isinstance(val, tuple):
            new_value = tuple(convert_list_values(val, old_length, new_length))
            setattr(element, attr.name(), new_value)
        else:
            new_value = ifcopenshell.util.unit.convert_unit(val, old_length, new_length)
            setattr(element, attr.name(), new_value)

    # adapy's own section parameters are plain numbers in the file's unit, with no measure type
    scale_profile_section_props(file_patched, ifcopenshell.util.unit.convert_unit(1.0, old_length, new_length))

    file_patched.remove(old_length)
    unit_assignment.Units = tuple([new_length, *unit_assignment.Units])

    return file_patched


#: The measure of each unit type that follows the model's length unit, in the order of its power of a length
_MEASURES = dict(zip(("IfcLengthMeasure", "IfcAreaMeasure", "IfcVolumeMeasure"), IFC_SCALED_UNIT_TYPES))
_SI_NAMES = {"LENGTHUNIT": "METRE", "AREAUNIT": "SQUARE_METRE", "VOLUMEUNIT": "CUBIC_METRE"}


class _MeasuredAttribute(NamedTuple):
    index: int
    name: str
    #: The unit type of its numbers, or None where each value names its own measure (an ``IfcValue``)
    unit_type: str | None
    #: Whether the values can have a unit of their own, stated beside them
    can_state_unit: bool


def _measures_of(declared) -> set[tuple[str, bool]]:
    """The names in :data:`_MEASURES` an attribute of this declared type can hold, and whether as a typed value."""
    wrapper = ifcopenshell.ifcopenshell_wrapper
    if isinstance(declared, wrapper.aggregation_type):
        return _measures_of(declared.type_of_element())
    if isinstance(declared, wrapper.select_type):
        return {(name, True) for item in declared.select_list() for name, _ in _measures_of(item)}
    if isinstance(declared, wrapper.type_declaration) and declared.name() in _MEASURES:
        return {(declared.name(), False)}
    if isinstance(declared, (wrapper.named_type, wrapper.type_declaration)):
        return _measures_of(declared.declared_type())
    return set()


@lru_cache(maxsize=None)
def _measured_attributes(schema_identifier: str) -> dict[str, tuple[_MeasuredAttribute, ...]]:
    """The attributes of each entity of a schema that hold a length, an area or a volume."""
    schema = ifcopenshell.ifcopenshell_wrapper.schema_by_name(schema_identifier)
    measured = {}
    for entity in schema.entities():
        if entity.name() == "IfcMeasureWithUnit":  # always has its own unit: the definition of a foot, for one
            continue
        attributes = entity.all_attributes()
        has_unit = any(attribute.name() == "Unit" for attribute in attributes)
        found = []
        for index, (attribute, derived) in enumerate(zip(attributes, entity.derived())):
            measures = set() if derived else _measures_of(attribute.type_of_attribute())
            if not measures:
                continue
            typed = any(is_typed for _, is_typed in measures)
            unit_type = None if typed else _MEASURES[next(iter(measures))[0]]
            found.append(_MeasuredAttribute(index, attribute.name(), unit_type, typed or has_unit))
        if found:
            measured[entity.name()] = tuple(found)
    return measured


def _has_own_unit(f: ifcopenshell.file, entity, attribute: str, position: int) -> bool:
    """Whether the value at ``position`` of an attribute is stated in a unit of its own, not in the project's."""
    if attribute in ("DefiningValues", "DefinedValues"):
        unit = getattr(entity, "DefiningUnit" if attribute == "DefiningValues" else "DefinedUnit")
    elif entity.is_a("IfcPropertyEnumeratedValue"):
        unit = getattr(entity.EnumerationReference, "Unit", None)
    elif entity.is_a("IfcTableRow"):
        columns = [getattr(table, "Columns", None) or () for table in f.get_inverse(entity)]
        return any(position < len(of_table) and of_table[position].Unit is not None for of_table in columns)
    elif entity.is_a("IfcTimeSeriesValue") or entity.is_a("IfcIrregularTimeSeriesValue"):
        return any(getattr(series, "Unit", None) is not None for series in f.get_inverse(entity))
    else:
        unit = getattr(entity, "Unit", None)
    return unit is not None


def _scaled(value, factor: float):
    """A number, or a list of them of any depth, ``factor`` times as large."""
    if isinstance(value, tuple):
        return tuple([_scaled(v, factor) for v in value])
    # 300 / 1000 is 0.3, and 300 * 0.001 is not
    return value * factor if factor >= 1.0 else value / round(1.0 / factor, 9)


def _scale_typed_values(f: ifcopenshell.file, entity, attribute: str, value, factors: dict[str, float]) -> None:
    for position, item in enumerate(value if isinstance(value, tuple) else (value,)):
        if not isinstance(item, ifcopenshell.entity_instance) or item.id() != 0:  # an entity, not a typed value
            continue
        unit_type = next((unit for measure, unit in _MEASURES.items() if item.is_a(measure)), None)
        if unit_type in factors and not _has_own_unit(f, entity, attribute, position):
            item.wrappedValue = _scaled(item.wrappedValue, factors[unit_type])


def _keep_map_units(f: ifcopenshell.file, factor: float) -> set[int]:
    """Keep what places the model on a map in the unit of the map, where that has one of its own: only the scale from
    the model to the map follows the model's unit. Returns the ids of the entities that are not to be converted."""
    kept = set()
    if f.schema != "IFC2X3":
        for operation in f.by_type("IfcCoordinateOperation"):
            if getattr(operation.TargetCRS, "MapUnit", None) is None:
                continue
            kept.add(operation.id())
            if operation.is_a("IfcMapConversion"):
                operation.Scale = _scaled(1.0 if operation.Scale is None else operation.Scale, 1.0 / factor)
        return kept

    # IFC2X3 has no such entities, and two property sets by agreement
    sets = {"ePSet_MapConversion": [], "ePSet_ProjectedCRS": []}
    for pset in f.by_type("IfcPropertySet"):
        if pset.Name in sets:
            sets[pset.Name].append(pset)
    if not any(p.Name == "MapUnit" and p.NominalValue for s in sets["ePSet_ProjectedCRS"] for p in s.HasProperties):
        return kept
    for pset in sets["ePSet_MapConversion"]:
        kept.update(p.id() for p in pset.HasProperties)
        scale = next((p for p in pset.HasProperties if p.Name == "Scale" and p.NominalValue), None)
        if scale is None:
            one = f.create_entity("IfcReal", 1.0)
            scale = f.create_entity("IfcPropertySingleValue", Name="Scale", NominalValue=one)
            pset.HasProperties = (*pset.HasProperties, scale)
            kept.add(scale.id())
        scale.NominalValue = f.create_entity("IfcReal", _scaled(scale.NominalValue.wrappedValue, 1.0 / factor))
    return kept


def _parameters_are_lengths(surface) -> tuple[bool, bool]:
    """Whether the parameters u and v of a surface are lengths. The others are angles, or fractions of it."""
    while surface.is_a("IfcRectangularTrimmedSurface"):
        surface = surface.BasisSurface
    if surface.is_a("IfcPlane") or surface.is_a("IfcCurveBoundedPlane"):
        return True, True
    return False, surface.is_a() in ("IfcCylindricalSurface", "IfcConicalSurface")


#: The entities that give a place on a surface by its parameters, and the attributes for u and for v
_SURFACE_PARAMETERS = {
    "IfcRectangularTrimmedSurface": (("U1", "U2"), ("V1", "V2")),
    "IfcPointOnSurface": (("PointParameterU",), ("PointParameterV",)),
}


def _convert_surface_parameters(f: ifcopenshell.file, factor: float) -> set[int]:
    """Convert what is stated in the parameters of a surface, where these are lengths. Returns the ids of the entities
    that are not to be converted as the coordinates and lengths they look like."""
    schema = ifcopenshell.ifcopenshell_wrapper.schema_by_name(f.schema_identifier)
    known = {entity.name() for entity in schema.entities()}
    for entity_name in known.intersection(_SURFACE_PARAMETERS):
        for entity in f.by_type(entity_name):
            for is_length, names in zip(_parameters_are_lengths(entity.BasisSurface), _SURFACE_PARAMETERS[entity_name]):
                for name in names if is_length else ():
                    setattr(entity, name, _scaled(getattr(entity, name), factor))

    kept = set()
    for pcurve in f.by_type("IfcPcurve") if "IfcPcurve" in known else ():
        u_is_length, v_is_length = _parameters_are_lengths(pcurve.BasisSurface)
        if u_is_length:
            continue
        for entity in f.traverse(pcurve.ReferenceCurve):
            if entity.id() in kept:
                continue
            kept.add(entity.id())
            if not v_is_length:
                continue
            if entity.is_a("IfcCartesianPoint"):
                u, v = entity.Coordinates
                entity.Coordinates = (u, _scaled(v, factor))
            elif entity.is_a("IfcVector"):
                u, v = entity.Orientation.DirectionRatios
                size = entity.Magnitude / math.hypot(u, v)
                u, v = u * size, _scaled(v * size, factor)
                entity.Orientation = f.create_entity("IfcDirection", (u, v))
                entity.Magnitude = math.hypot(u, v)
            elif entity.is_a("IfcConic"):
                logger.warning(f"{entity.is_a()} #{entity.id()} on a curved surface keeps the length unit it had")
    return kept


def _assign_si_unit(f: ifcopenshell.file, assignment, old, unit_type: str, prefix: str | None) -> None:
    """State ``unit_type`` with ``prefix`` in the project's units, in the place of ``old`` (None: there is none).

    A unit that something else refers to as well, such as a derived unit or a quantity with a unit of its own, stays
    as it is for that."""
    if old is not None and old.is_a("IfcSIUnit") and f.get_total_inverses(old) == 1:
        old.Prefix = prefix
        return
    name = _SI_NAMES[unit_type]
    same = (u for u in f.by_type("IfcSIUnit") if (u.UnitType, u.Prefix, u.Name) == (unit_type, prefix, name))
    new = next(same, None) or f.create_entity("IfcSIUnit", UnitType=unit_type, Prefix=prefix, Name=name)
    units = assignment.Units or ()
    assignment.Units = (*units, new) if old is None else tuple(new if u == old else u for u in units)


def _unit_factors(units: dict[str, Any], target: Units) -> Iterator[tuple[str, float]]:
    """What the numbers of each unit type are multiplied by to be in the unit of ``target``."""
    for power, unit_type in enumerate(IFC_SCALED_UNIT_TYPES, start=1):
        unit = units.get(unit_type)
        if unit_type == "LENGTHUNIT":
            old_scale = 1.0 if unit is None else ifcopenshell.util.unit.get_unit_scale(unit)
        elif unit is not None and unit.is_a("IfcSIUnit"):
            old_scale = ifcopenshell.util.unit.get_prefix_multiplier(unit.Prefix)
        else:  # areas in square feet stay so, and those without a unit
            continue
        factor = (old_scale / ifc_unit_scale(target)) ** power
        if abs(factor - 1.0) > 1e-9:
            yield unit_type, factor


def convert_length_units_in_place(f: ifcopenshell.file, units: Units) -> None:
    """Convert the lengths, areas and volumes in ``f`` to ``units``, and the units it states for them.

    Every entity stays the one it was, with its id, so whoever holds one still can. A value with a unit of its own is
    left as it is, as is any other measure (an angle, a ratio, a density). Plain numbers (``IfcReal``) have no unit
    and are kept, except those known to be lengths: the precision of a context, and adapy's own section parameters."""
    projects = f.by_type("IfcProject")
    if not projects:
        logger.warning("The IFC file has no IfcProject to state a unit in: its lengths are not converted")
        return
    assignment = projects[0].UnitsInContext
    if assignment is None:
        assignment = projects[0].UnitsInContext = f.create_entity("IfcUnitAssignment")
    stated = {}
    for unit in assignment.Units or ():
        stated.setdefault(getattr(unit, "UnitType", None), unit)  # an IfcMonetaryUnit has no type

    factors = dict(_unit_factors(stated, units))
    length_factor = factors.get("LENGTHUNIT")
    kept = set()
    if length_factor is not None:
        kept = _keep_map_units(f, length_factor) | _convert_surface_parameters(f, length_factor)
        for context in f.by_type("IfcGeometricRepresentationContext", include_subtypes=False):
            if context.Precision is not None:
                context.Precision = _scaled(context.Precision, length_factor)
        scale_profile_section_props(f, length_factor)

    for entity_name, attributes in _measured_attributes(f.schema_identifier).items():
        for entity in f.by_type(entity_name, include_subtypes=False):
            if kept and entity.id() in kept:
                continue
            for index, name, unit_type, can_state_unit in attributes:
                value = entity[index]
                if value is None:
                    continue
                if unit_type is None:
                    _scale_typed_values(f, entity, name, value, factors)
                elif unit_type in factors and not (can_state_unit and _has_own_unit(f, entity, name, 0)):
                    entity[index] = _scaled(value, factors[unit_type])

    for unit_type in factors:
        _assign_si_unit(f, assignment, stated.get(unit_type), unit_type, ifc_si_prefix(units))
