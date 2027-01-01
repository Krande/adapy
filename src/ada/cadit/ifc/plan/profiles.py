"""Which parametric IFC profile a section is written as -- one decision for every IFC writer.

With ``Config().general_force_param_profiles`` (the default), an I, T or channel section is an
``IfcIShapeProfileDef`` / ``IfcTShapeProfileDef`` / ``IfcUShapeProfileDef`` with its dimensions;
every other section type (and every section with the option off) is written from its outline.

So is an I or a channel whose two flanges differ. ``IfcIShapeProfileDef`` and ``IfcUShapeProfileDef`` state one flange
for both. ``IfcAsymmetricIShapeProfileDef`` states two, and ifcopenshell builds it right in IFC2X3, IFC4 and IFC4X3, but
adacpp (0.63) does not know it: a beam with that profile is missing from what it makes of the file (GLB, STEP, its
product stream and its member scan). The outline is read by all of them.

IFC puts the origin of a parametric profile in the middle of its bounding box. A section with its origin somewhere else
states where that middle is, as the ``Position`` of the profile (:func:`profile_position`), so that every program sees
the body where adapy draws it.

Free of ifcopenshell.
"""

from __future__ import annotations

from ada.config import Config

__all__ = ["parametric_profile", "profile_position"]


def parametric_profile(section) -> tuple[str, dict[str, float]] | None:
    """``(IFC profile class, {attribute: value})`` for ``section`` written parametrically, or None
    when it is written from its outline."""
    from ada.sections.categories import BaseTypes, SectionCat
    from ada.sections.profiles import drawn_fillet_radius, flanges

    if Config().general_force_param_profiles is False:
        return None
    st = section.type
    r = drawn_fillet_radius(section)
    fillet = {} if r is None else {"FilletRadius": float(r)}
    if st == BaseTypes.IPROFILE:
        if not SectionCat.is_strong_axis_symmetric(section):
            return None
        return "IfcIShapeProfileDef", {
            "OverallWidth": float(section.w_top),
            "OverallDepth": float(section.h),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
            **fillet,
        }
    if st == BaseTypes.TPROFILE:
        # drawn without what the slots of its bottom flange hold
        return "IfcTShapeProfileDef", {
            "FlangeWidth": float(section.w_top),
            "Depth": float(section.h),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(section.t_ftop),
            **fillet,
        }
    if st == BaseTypes.CHANNEL:
        if not SectionCat.is_strong_axis_symmetric(section):
            return None
        return "IfcUShapeProfileDef", {
            "Depth": float(section.h),
            "FlangeWidth": float(flanges(section).w_top),
            "WebThickness": float(section.t_w),
            "FlangeThickness": float(flanges(section).t_ftop),
            **fillet,
        }
    return None


def profile_position(section) -> tuple[float, float] | None:
    """Where the middle of the bounding box of ``section`` is from the section's origin, for the ``Position`` of its
    parametric profile. None where the two are the same. A channel has its origin on the back of its web."""
    from ada.sections.categories import BaseTypes

    if section.type == BaseTypes.CHANNEL:
        from ada.sections.profiles import flanges

        return float(flanges(section).w_top) / 2, 0.0
    return None
