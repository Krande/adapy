"""Material property unit conversion helpers.

Material properties on :class:`~ada.Material` and :class:`~ada.materials.metals.Metal` are always
stored in SI units (Pa for moduli and stresses, kg/m^3 for density) regardless of the length unit
of the model. Consumers that need values in a model's or mesh's length unit convert them here.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.base.units import Units
from ada.config import logger

if TYPE_CHECKING:
    from ada.materials.concept import Material


def looks_non_si(model) -> bool:
    """Return True if a material model's values appear hand-typed in N/mm/t rather than SI (Pa, kg/m^3).

    Used only for emitting a diagnostic warning; material values are always treated as SI.
    """
    E = getattr(model, "E", None)
    rho = getattr(model, "rho", None)
    if E is None or rho is None:
        return False
    return 0 < E < 1e8 and 0 < rho < 1e-2


def warn_if_non_si(material: Material) -> None:
    """Log a warning if ``material`` has values that appear hand-typed in N/mm/t instead of SI."""
    model = material.model
    if looks_non_si(model):
        logger.warning(
            f'Material "{material.name}" has E={model.E:g}, rho={model.rho:g}, which appear to be '
            f"in N/mm/t rather than SI (Pa, kg/m^3). Material properties are always treated as SI "
            f"and converted automatically."
        )


def density(material: Material, units: Units | str) -> float:
    """Material density in kg per cubic ``units`` (so ``volume * density`` is mass in kg).

    Material properties are always treated as SI (kg/m^3) and converted unconditionally. Emits a
    warning when the material's values appear hand-typed in N/mm/t.
    """
    if isinstance(units, str):
        units = Units.from_str(units)
    model = material.model
    rho = model.rho
    E = getattr(model, "E", None)
    if E is not None and rho is not None and 0 < E < 1e8 and 0 < rho < 1e-2:
        logger.warning(
            f'Material "{material.name}" has E={E:g}, rho={rho:g}, which appear to be '
            f"in N/mm/t rather than SI (Pa, kg/m^3). Material properties are always treated as SI "
            f"and converted automatically."
        )
    if units is Units.M:
        return rho
    if units is Units.MM:
        return rho * 1e-9
    scale = Units.get_scale_factor(units, Units.M)
    return rho * (scale**3)
