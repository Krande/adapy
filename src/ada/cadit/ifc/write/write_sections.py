from __future__ import annotations

from dataclasses import dataclass

import ifcopenshell
import numpy as np

from ada.config import Config, logger
from ada.core.utils import to_real
from ada.sections.concept import Section
from ada.sections.profiles import drawn_fillet_radius

from ..plan.profiles import parametric_profile, profile_position
from ..sections_props import write_profile_section_props
from ..utils import create_ifcindexpolyline, create_ifcpolyline


class UnrecognizedSectionType(Exception):
    pass


def get_profile_class(section: Section) -> ProfileBase:
    st = Section.TYPES

    if section.type == st.IPROFILE:
        return IProfile(section)
    elif section.type == st.ANGULAR:
        return AngularProfile(section)
    elif section.type == st.BOX:
        return BoxProfile(section)
    elif section.type == st.TPROFILE:
        return TProfile(section)
    elif section.type == st.CHANNEL:
        return ChannelProfile(section)
    elif section.type == st.CIRCULAR:
        return CircularProfile(section)
    elif section.type == st.TUBULAR:
        return TubularProfile(section)
    elif section.type == st.GENERAL:
        return GeneralProfile(section)
    elif section.type == st.FLATBAR:
        return FlatBarProfile(section)
    elif section.type == st.POLY:
        return PolyProfile(section)
    else:
        raise UnrecognizedSectionType(f"Type -> {section.type}")


def export_beam_section_profile_def(f: ifcopenshell.file, section: Section):
    if section.name is None:
        raise ValueError("Name cannot be None!")

    sec_props = dict(ProfileType="AREA", ProfileName=section.name)

    section_profile_instance = get_profile_class(section)
    sec_props.update(section_profile_instance.get_ifc_props(f))

    ifc_sec_type = section_profile_instance.get_ifc_type()
    profile = f.create_entity(ifc_sec_type, **sec_props)

    # Attach the parametric parameters to the profile so the section survives a
    # round-trip even when it is written as a (non-parametric) polyline profile.
    write_profile_section_props(f, profile, section)

    return profile


def _indexed_outline(f: ifcopenshell.file, poly):
    """An outline as an IfcIndexedPolyCurve, its rounded corners as arcs."""
    points = [(float(n[0]), float(n[1]), float(n[2])) for n in poly.seg_global_points]
    return create_ifcindexpolyline(f, points, poly.seg_index)


@dataclass
class ProfileBase:
    section: Section

    def get_ifc_type(self) -> str: ...

    def get_ifc_props(self, f: ifcopenshell.file) -> dict: ...


@dataclass
class _ParametricOrOutline(ProfileBase):
    """An I, T or channel section: the parametric profile ``plan.profiles.parametric_profile``
    decides on (shared with the native writer), else its outline: a polyline, or with arcs where it is rounded."""

    def get_ifc_type(self) -> str:
        param = parametric_profile(self.section)
        return param[0] if param is not None else "IfcArbitraryClosedProfileDef"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        param = parametric_profile(self.section)
        if param is not None:
            props = dict(param[1])
            position = profile_position(self.section)
            if position is not None:
                location = f.create_entity("IfcCartesianPoint", position)
                props["Position"] = f.create_entity("IfcAxis2Placement2D", location)
            return props
        outline = self.section.get_section_profile(True).outer_curve
        if drawn_fillet_radius(self.section) is not None:
            return dict(OuterCurve=_indexed_outline(f, outline))
        return dict(OuterCurve=create_ifcpolyline(f, outline.points2d))


@dataclass
class IProfile(_ParametricOrOutline):
    pass


@dataclass
class TProfile(_ParametricOrOutline):
    pass


@dataclass
class AngularProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        return "IfcArbitraryClosedProfileDef"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        section = self.section
        if Config().general_force_param_profiles is True:
            logger.debug(f'Export of "{section.type}" profile to parametric IFC profile is not yet added')

        section_profile = section.get_section_profile(True)
        if drawn_fillet_radius(section) is not None:
            return dict(OuterCurve=_indexed_outline(f, section_profile.outer_curve))
        # A copy: the outline is cached and shared between sections of the same dimensions.
        points2d = list(section_profile.outer_curve.points2d)
        if not points2d[0].is_equal(points2d[-1]):
            points2d.append(points2d[0])

        points = [f.create_entity("IfcCartesianPoint", Coordinates=to_real(p)) for p in points2d]
        ifc_polyline = f.create_entity("IfcPolyLine", Points=points)

        return dict(OuterCurve=ifc_polyline)


@dataclass
class BoxProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        return "IfcArbitraryProfileDefWithVoids"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        section = self.section
        if Config().general_force_param_profiles is True:
            logger.debug(f'Export of "{section.type}" profile to parametric IFC profile is not yet added')
        section_profile = section.get_section_profile(True)
        ot_disc = section_profile.outer_curve.points2d
        in_disc = section_profile.inner_curve.points2d
        outer_points = [f.createIfcCartesianPoint(to_real(p)) for p in ot_disc + [ot_disc[0]]]
        inner_points = [f.createIfcCartesianPoint(to_real(p)) for p in in_disc + [in_disc[0]]]
        inner_curve = f.createIfcPolyLine(inner_points)
        outer_curve = f.createIfcPolyLine(outer_points)
        return dict(OuterCurve=outer_curve, InnerCurves=[inner_curve])


@dataclass
class CircularProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        return "IfcCircleProfileDef"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        return dict(Radius=self.section.r)


@dataclass
class TubularProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        return "IfcCircleHollowProfileDef"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        section = self.section
        return dict(Radius=section.r, WallThickness=section.wt)


@dataclass
class GeneralProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        return "IfcCircleProfileDef"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        logger.warning("Note! Creating a Circle profile from general section (just for visual inspection as of now)")
        r = np.sqrt(self.section.properties.Ax / np.pi)
        return dict(Radius=r)


@dataclass
class FlatBarProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        return "IfcArbitraryClosedProfileDef"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        section = self.section
        if Config().general_force_param_profiles is True:
            logger.debug(f'Export of "{section.type}" profile to parametric IFC profile is not yet added')
        section_profile = section.get_section_profile(True)
        polyline = create_ifcpolyline(f, section_profile.outer_curve.points2d)
        return dict(OuterCurve=polyline)


@dataclass
class ChannelProfile(_ParametricOrOutline):
    pass


@dataclass
class PolyProfile(ProfileBase):
    def get_ifc_type(self) -> str:
        if self.section.poly_inner is None:
            return "IfcArbitraryClosedProfileDef"
        else:
            return "IfcArbitraryProfileDefWithVoids"

    def get_ifc_props(self, f: ifcopenshell.file) -> dict:
        section = self.section
        props = dict(OuterCurve=_indexed_outline(f, section.poly_outer))
        if section.poly_inner is not None:
            props["InnerCurves"] = [_indexed_outline(f, section.poly_inner)]
        return props
