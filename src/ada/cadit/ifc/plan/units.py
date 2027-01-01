"""IFC SI length/area/volume unit mapping shared by every IFC writer.

No ifcopenshell import: the native writer runs where ifcopenshell is not installed.
"""

from __future__ import annotations

from ada.base.units import Units

#: IFC SI unit types that carry the model's length-unit prefix.
IFC_SCALED_UNIT_TYPES: tuple[str, ...] = ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT")


def normalize_ifc_units(units: Units | str) -> Units:
    """Resolve an adapy length unit (enum or string) to a :class:`Units` member."""
    if isinstance(units, Units):
        return units
    if isinstance(units, str):
        return Units.from_str(units)
    raise ValueError(f"Unsupported IFC unit: {units!r}")


def ifc_si_prefix(units: Units | str) -> str | None:
    """IFC ``IfcSIPrefix`` for ``units``: ``'MILLI'`` for millimetres, ``None`` for metres."""
    return "MILLI" if normalize_ifc_units(units) == Units.MM else None


def ifc_unit_scale(units: Units | str) -> float:
    """Metres per file length unit: ``0.001`` for millimetres, ``1.0`` for metres."""
    return 0.001 if normalize_ifc_units(units) == Units.MM else 1.0
