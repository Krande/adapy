"""Which parametric IFC profile a section is written as -- one decision for every IFC writer.

With ``Config().general_force_param_profiles`` (the default), an I, T or channel section is an
``IfcIShapeProfileDef`` / ``IfcTShapeProfileDef`` / ``IfcUShapeProfileDef`` with its dimensions;
every other section type (and every section with the option off) is written from its outline.

IFC puts the origin of a parametric profile in the middle of its bounding box. A section with its origin somewhere else
states where that middle is, as the ``Position`` of the profile (:func:`profile_position`), so that every program sees
the body where adapy draws it.

Free of ifcopenshell.
"""

from __future__ import annotations

from ada.config import Config, logger

__all__ = ["parametric_profile", "profile_position"]


def parametric_profile(section) -> tuple[str, dict[str, float]] | None:
    """``(IFC profile class, {attribute: value})`` for ``section`` written parametrically, or None
    when it is written from its outline."""
    from ada.sections.categories import BaseTypes, SectionCat
    from ada.sections.profiles import drawn_fillet_radius

    if Config().general_force_param_profiles is False:
        return None
    st = section.type
    r = drawn_fillet_radius(section)
    fillet = {} if r is None else {"FilletRadius": float(r)}
    if st == BaseTypes.IPROFILE:
        if SectionCat.is_strong_axis_symmetric(section) is False:
            logger.info("Note! IfcAsymmetricIShapeProfileDef as it is not supported by ifcopenshell v IFC4")
        return "IfcIShapeProfileDef", {
            "OverallWidth": float(section.w_top),
            "OverallDepth": float(section.h),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
            **fillet,
        }
    if st == BaseTypes.TPROFILE:
        if SectionCat.is_strong_axis_symmetric(section) is False:
            logger.info("Note! Not using IfcAsymmetricIShapeProfileDef as it is not supported by ifcopenshell v IFC4")
        return "IfcTShapeProfileDef", {
            "FlangeWidth": float(section.w_top),
            "Depth": float(section.h),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
            **fillet,
        }
    if st == BaseTypes.CHANNEL:
        return "IfcUShapeProfileDef", {
            "Depth": float(section.h),
            "FlangeWidth": float(section.w_top),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
            **fillet,
        }
    return None


def profile_position(section) -> tuple[float, float] | None:
    """Where the middle of the bounding box of ``section`` is from the section's origin, for the ``Position`` of its
    parametric profile. None where the two are the same. A channel has its origin on the back of its web."""
    from ada.sections.categories import BaseTypes

    if section.type == BaseTypes.CHANNEL:
        return float(section.w_top) / 2, 0.0
    return None
