"""Which parametric IFC profile a section is written as -- one decision for every IFC writer.

With ``Config().general_force_param_profiles`` (the default), an I, T or channel section is an
``IfcIShapeProfileDef`` / ``IfcTShapeProfileDef`` / ``IfcUShapeProfileDef`` with its dimensions;
every other section type (and every section with the option off) is written from its outline.

Free of ifcopenshell.
"""

from __future__ import annotations

from ada.config import Config, logger

__all__ = ["parametric_profile"]


def parametric_profile(section) -> tuple[str, dict[str, float]] | None:
    """``(IFC profile class, {attribute: value})`` for ``section`` written parametrically, or None
    when it is written from its outline."""
    from ada.sections.categories import BaseTypes, SectionCat

    if Config().general_force_param_profiles is False:
        return None
    st = section.type
    if st == BaseTypes.IPROFILE:
        if SectionCat.is_strong_axis_symmetric(section) is False:
            logger.info("Note! IfcAsymmetricIShapeProfileDef as it is not supported by ifcopenshell v IFC4")
        return "IfcIShapeProfileDef", {
            "OverallWidth": float(section.w_top),
            "OverallDepth": float(section.h),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
        }
    if st == BaseTypes.TPROFILE:
        if SectionCat.is_strong_axis_symmetric(section) is False:
            logger.info("Note! Not using IfcAsymmetricIShapeProfileDef as it is not supported by ifcopenshell v IFC4")
        return "IfcTShapeProfileDef", {
            "FlangeWidth": float(section.w_top),
            "Depth": float(section.h),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
        }
    if st == BaseTypes.CHANNEL:
        return "IfcUShapeProfileDef", {
            "Depth": float(section.h),
            "FlangeWidth": float(section.w_top),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
        }
    return None
