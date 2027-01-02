from __future__ import annotations

import copy
from dataclasses import dataclass, field, fields, replace
from typing import TYPE_CHECKING

from ada.base.root import Root
from ada.base.units import Units
from ada.config import Config, get_logger
from ada.core.guid import create_guid
from ada.sections.categories import BaseTypes, SectionCat

if TYPE_CHECKING:
    from ada import Beam, BeamTapered, CurvePoly2d, Pipe, PipeSegElbow, PipeSegStraight
    from ada.fem import FemSection
    from ada.sections.profiles import SectionProfile

logger = get_logger()

#: Relative difference below which stored section properties count as the calculated ones
#: (``GeneralProperties.modified``). A Sesam field carries 9 significant digits (E16.8, 5e-9); GeniE
#: computes from single-precision dimensions, and its GBEAMG is within 1.6e-7 of adapy's calculation
#: for every parametric section in files/fem_files/sesam/section_props (measured, GeniE V8.13-02).
MODIFIED_RTOL = 1e-6

#: The lengths that describe a section, as they are named on it. What scales, compares or copies a section, or keys
#: a cache on it, goes by this list. The outlines of a section given by curves are lengths too, and not in it.
SECTION_DIMENSIONS = ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "r_inner", "wt")


class Section(Root):
    TYPES = BaseTypes

    def __init__(
        self,
        name,
        sec_type: BaseTypes | str = None,
        h=None,
        w_top=None,
        w_btn=None,
        t_w=None,
        t_ftop=None,
        t_fbtn=None,
        r=None,
        wt=None,
        sec_id=None,
        parent=None,
        sec_str=None,
        from_str=None,
        outer_poly: CurvePoly2d = None,
        inner_poly: CurvePoly2d = None,
        genprops: GeneralProperties = None,
        metadata=None,
        units=Units.M,
        guid=None,
        refs=None,
        auto_display_in_html=True,
        r_inner=None,
    ):
        super(Section, self).__init__(name=name, guid=guid, metadata=metadata, units=units, parent=parent)
        if isinstance(sec_type, str):
            sec_type_in = sec_type
            sec_type = BaseTypes.from_str(sec_type_in)
            if sec_type is None:
                raise ValueError(f"Unrecognized section type {sec_type_in}]")

        self._type = sec_type
        self._h = h
        self._w_top = w_top
        self._w_btn = w_btn
        self._t_w = t_w
        self._t_ftop = t_ftop
        self._t_fbtn = t_fbtn
        self._r = r
        self._r_inner = r_inner
        self._wt = wt
        self._id = sec_id
        self._outer_poly = outer_poly
        self._inner_poly = inner_poly
        self._sec_str = sec_str

        self._ifc_profile = None
        self._ifc_beam_type = None

        if from_str is not None:
            from ada.sections.string_to_section import interpret_section_str

            if units == Units.M:
                scalef = 0.001
            elif units == Units.MM:
                scalef = 1.0
            else:
                raise ValueError(f'Unknown units "{units}"')

            sec, tap = interpret_section_str(from_str, scalef, units=units)
            self.__dict__.update(sec.__dict__)

        if self._type == BaseTypes.TPROFILE:
            # A T has no bottom flange; adapy keeps one in the I-section slots as a stub as wide as
            # the web and as thick as the flange (string_to_section, from_geometry, the IFC reader),
            # which is web. A T declared without them (geom_beams, from an IFC TShapeProfileDef) gets
            # the same stub, so every writer sees one T: Sesam, USFOS and Genie XML failed on None.
            if self._w_btn is None:
                self._w_btn = self._t_w
            if self._t_fbtn is None:
                self._t_fbtn = self._t_ftop

        self._genprops = None
        # Tracks whether `_genprops` has been passed through
        # normalize_general_properties yet. Normalization fills missing
        # centroid fields and for several section types recomputes the full
        # general properties, so it must run exactly once. Previously the
        # `properties` getter re-normalized on every access, which made
        # COG/mass loops recompute section properties per beam (see #174/#182
        # routing beam COG through section.properties).
        self._genprops_normalized = False
        self._refs = refs if refs is not None else []
        if genprops is not None:
            genprops.parent = self
            self._genprops = genprops

        self.auto_display_in_html = auto_display_in_html

    def equal_props(self, other: Section):
        for propa, propb in zip(self.unique_props(), other.unique_props()):
            if propa != propb:
                return False

        return True

    def unique_props(self):
        props = ["type", *SECTION_DIMENSIONS, "poly_outer", "poly_inner"]
        if self.type == self.TYPES.GENERAL:
            props += ["properties"]
        return tuple([getattr(self, p) for p in props])

    @staticmethod
    def from_str(section_str: str) -> Section | list[Section]:
        """Create a section from a string representation. If tapered, returns a list of two sections"""
        from ada.sections.string_to_section import interpret_section_str

        sec, tap = interpret_section_str(section_str)
        if sec != tap and tap is not None:
            return [sec, tap]

        return sec

    def separate_copy(self) -> Section:
        """The same section in the same unit as an object of its own, with a guid of its own and no refs: what is
        done to the one is not done to the other."""
        sec = copy.copy(self)
        sec._guid = create_guid()
        sec._metadata = dict(self._metadata)
        sec._refs = []
        sec.__dict__.pop("_ref_id_set", None)  # the container's index of the refs
        if self._genprops is not None:
            sec._genprops = replace(self._genprops, parent=sec)
        return sec

    def _leave_meshes_a_copy(self) -> None:
        """Called before the section is converted. A mesh stays in the unit it was made in (nodes, thicknesses and
        offsets are not converted), so its FEM sections get a copy as the section is now, one for all of them."""
        from ada.fem.sections import FemSection

        meshed = [ref for ref in self._refs if isinstance(ref, FemSection)]
        if not meshed:
            return
        kept = self.separate_copy()
        for fem_sec in meshed:
            if fem_sec.section is self:
                fem_sec._section = kept
                kept._refs.append(fem_sec)
        self._refs[:] = [ref for ref in self._refs if not isinstance(ref, FemSection)]

    def _dimension_changed(self) -> None:
        """Called by the setter of every dimension: drops the properties and the outlines made from the old one."""
        self._genprops = None
        # The outline builders (`ada.sections.profiles`) keep what they built from the old value.
        from ada.sections.profiles import clear_profile_caches

        clear_profile_caches()

    @property
    def type(self) -> BaseTypes:
        return self._type

    @property
    def id(self):
        return self._id

    @id.setter
    def id(self, value):
        if not isinstance(value, int):
            raise ValueError
        self._id = value

    @property
    def h(self):
        return self._h

    @property
    def w_top(self):
        return self._w_top

    @w_top.setter
    def w_top(self, value):
        """Width of top flange"""
        self._w_top = value
        self._dimension_changed()

    @property
    def w_btn(self):
        """Width of bottom flange"""
        return self._w_btn

    @w_btn.setter
    def w_btn(self, value):
        self._w_btn = value
        self._dimension_changed()

    @property
    def t_w(self):
        """Thickness of web"""
        return self._t_w

    @property
    def t_ftop(self):
        """Thickness of top flange"""
        return self._t_ftop

    @property
    def t_fbtn(self):
        """Thickness of bottom flange"""
        return self._t_fbtn

    @property
    def r(self) -> float:
        """Radius (Outer)"""
        return self._r

    @r.setter
    def r(self, value: float):
        self._r = value
        self._dimension_changed()

    @property
    def r_inner(self) -> float | None:
        """A box's inner corner radius (IfcRectangleHollowProfileDef.InnerFilletRadius), where it
        is not ``r`` less the wall: a hot-finished hollow section (EN 10210) is r = 1.5 t outside
        but 1.0 t inside. None: ``r`` less the wall, as on a cold-formed one (EN 10219)."""
        return self._r_inner

    @r_inner.setter
    def r_inner(self, value: float | None):
        self._r_inner = value
        self._dimension_changed()

    @property
    def wt(self) -> float:
        """Wall thickness"""
        return self._wt

    @wt.setter
    def wt(self, value: float):
        self._wt = value
        self._dimension_changed()

    @property
    def sec_str(self):
        def s(x):
            return x / 0.001

        if self.type == BaseTypes.BOX:
            sec_str = "{}{:g}x{:g}x{:g}x{:g}".format(
                self.type.value, s(self.h), s(self.w_top), s(self.t_w), s(self.t_ftop)
            )
        elif self.type == BaseTypes.TUBULAR:
            sec_str = "{}{:g}x{:g}".format(self.type.value, s(self.r), s(self.wt))
        elif self.type == BaseTypes.CIRCULAR:
            sec_str = "{}{:g}".format(self.type.value, s(self.r))
        elif self.type == BaseTypes.ANGULAR:
            if self.t_fbtn == self.t_w and self.w_btn == self.h:
                sec_str = "L{:g}x{:g}".format(s(self.h), s(self.t_w))
            elif self.t_fbtn == self.t_w:
                sec_str = "L{:g}x{:g}x{:g}".format(s(self.h), s(self.w_btn), s(self.t_w))
            else:  # a bulb flat (HP180x10): its flange is no plate of the web's thickness
                sec_str = "{}{:g}x{:g}".format(self.type.value, s(self.h), s(self.t_w))
        elif self.type == BaseTypes.IPROFILE:
            sec_str = self._sec_str
        elif self.type == BaseTypes.TPROFILE:
            sec_str = "{}{:g}x{:g}x{:g}".format(self.type.value, s(self.h), s(self.w_top), s(self.t_w))
        elif self.type == BaseTypes.CHANNEL:
            sec_str = "{}{:g}".format(self.type.value, s(self.h))
        elif self.type == BaseTypes.GENERAL:
            sec_str = "{}{}".format(self.type.value, self.id)
        elif self.type == BaseTypes.FLATBAR:
            sec_str = f"{self.type.value}{s(self.h)}x{s(self.w_top)}"
        elif self.type == BaseTypes.POLY:
            sec_str = "PolyCurve"

        else:
            raise ValueError(f'Section type "{self.type}" has not been given a section str')

        return sec_str.replace(".", "_") if sec_str is not None else None

    @property
    def properties(self) -> GeneralProperties:
        if self._genprops is None:
            from .properties import (
                calculate_general_properties,
                normalize_general_properties,
            )

            self._genprops = calculate_general_properties(self)
            if self._genprops is not None:
                self._genprops = normalize_general_properties(self, self._genprops)
            self._genprops_normalized = True
        elif not self._genprops_normalized:
            # `_genprops` was supplied externally (e.g. read from a Sesam
            # GBEAMG record) and not yet normalized. Normalize once, then
            # cache — repeating it per access recomputes full section
            # properties for I/BOX/channel/angular types for no gain.
            from .properties import normalize_general_properties

            self._genprops = normalize_general_properties(self, self._genprops)
            self._genprops_normalized = True

        return self._genprops

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        if isinstance(value, str):
            value = Units.from_str(value)
        if self._units != value:
            self._leave_meshes_a_copy()
            scale_factor = Units.get_scale_factor(self._units, value)

            tol = Config().general_point_tol
            if self._inner_poly is not None:
                self._inner_poly = self._inner_poly.scaled(scale_factor, tol)

            if self._outer_poly is not None:
                self._outer_poly = self._outer_poly.scaled(scale_factor, tol)

            for name in SECTION_DIMENSIONS:
                dimension = getattr(self, f"_{name}")
                if dimension is not None:
                    setattr(self, f"_{name}", dimension * scale_factor)
            if self._genprops is not None:
                # given (a GENERAL section has no other) or calculated in the old unit
                self._genprops = self._genprops.scaled(scale_factor)
            self._units = value

    @property
    def poly_outer(self) -> CurvePoly2d:
        return self._outer_poly

    @property
    def poly_inner(self) -> CurvePoly2d:
        return self._inner_poly

    def get_section_profile(self, is_solid=True) -> SectionProfile:
        from .profiles import build_section_profile

        return build_section_profile(self, is_solid)

    def show(self, return_as_html_str=False):
        from IPython.display import HTML, display

        from ada.visit.plots import section_overview_to_html_str

        if return_as_html_str:
            return section_overview_to_html_str(self)

        display(HTML(section_overview_to_html_str(self)))

    def _repr_html_(self):
        if self.auto_display_in_html:
            self.show()

    @property
    def refs(self) -> list[Beam | BeamTapered | FemSection | Pipe | PipeSegStraight | PipeSegElbow]:
        return self._refs

    def __hash__(self):
        return hash(self.guid)

    def __eq__(self, other: Section):
        if not isinstance(other, Section):
            return False
        return self._guid == other._guid

    def __repr__(self):
        if self.type in SectionCat.circular + SectionCat.tubular:
            props_str = f"r: {self.r}, wt: {self.wt}"
        elif self.type in SectionCat.general:
            p = self.properties
            props_str = f"Ax: {p.Ax}, Ix: {p.Ix}, Iy: {p.Iy}, Iz: {p.Iz}, Iyz: {p.Iyz}"
        else:
            props_str = (
                f"h: {self.h}, w_btn: {self.w_btn}, w_top: {self.w_top}, t_fbtn: {self.t_fbtn}, "
                f"t_ftop: {self.t_ftop}, t_w: {self.t_w}"
            )
        return f"{self.__class__.__name__}({self.name}, {self.type}, {props_str})"

    def copy_to(self, name: str = None):
        """Make a copy of the section"""
        return self.__class__(
            name=name if name is not None else self.name,
            sec_type=self.type,
            **{dimension: getattr(self, dimension) for dimension in SECTION_DIMENSIONS},
            sec_str=self.sec_str,
            outer_poly=self.poly_outer.copy_to() if self.poly_outer else None,
            inner_poly=self.poly_inner.copy_to() if self.poly_inner else None,
        )


class SectionI(Section):
    def __init__(self, name: str, h, w_top, t_w, t_ftop, w_btn=None, t_fbtn=None, **kwargs):

        super().__init__(name=name, sec_type=BaseTypes.IPROFILE)
        self._h = h
        self._w_top = w_top
        self._w_btn = w_btn
        self._t_w = t_w
        self._t_ftop = t_ftop
        self._t_fbtn = t_fbtn
        self._sec_str = None


class SectionBox(Section):
    def __init__(self, name: str, h, w_top, t_w, t_ftop, w_btn=None, t_fbtn=None, **kwargs):
        super().__init__(name=name, sec_type=BaseTypes.BOX)
        self._h = h
        self._w_top = w_top
        self._w_btn = w_btn
        self._t_w = t_w
        self._t_ftop = t_ftop
        self._t_fbtn = t_fbtn
        self._sec_str = None


class SectionTubular(Section): ...


class SectionCircular(Section): ...


class SectionT(Section): ...


class SectionChannel(Section): ...


class SectionAngle(Section): ...


class SectionFlatBar(Section): ...


class SectionPoly(Section): ...


class SectionGeneral(Section): ...


class SectionParts:
    WEB = "web"
    TOP_FLANGE = "top_fl"
    BTN_FLANGE = "btn_fl"


#: The power of length in each of the ``GeneralProperties``: what a change of length unit scales it by.
GENERAL_PROP_LENGTH_POWERS = {
    "Ax": 2,
    "Ix": 4,
    "Iy": 4,
    "Iz": 4,
    "Iyz": 4,
    "Wxmin": 3,
    "Wymin": 3,
    "Wzmin": 3,
    "Shary": 2,
    "Sharz": 2,
    "Shceny": 1,
    "Shcenz": 1,
    "Sy": 3,
    "Sz": 3,
    "Sfy": 0,
    "Sfz": 0,
    "Cy": 1,
    "Cz": 1,
    "Cgy": 1,
    "Cgz": 1,
}


@dataclass
class GeneralProperties:
    parent: Section = field(default=None, compare=False, repr=False)
    Ax: float = None
    Ix: float = None
    Iy: float = None
    Iz: float = None
    Iyz: float = None
    Wxmin: float = None
    Wymin: float = None
    Wzmin: float = None
    Shary: float = None
    Sharz: float = None
    Shceny: float = None
    Shcenz: float = None
    Sy: float = None
    Sz: float = None
    # Sesam shear factors already included in Shary / Sharz (GBEAMG SHARY = calculated x SFY); a
    # record of the factor applied, not a setting -- changing one does not rescale the shear area
    Sfy: float = 1
    Sfz: float = 1
    Cy: float = None
    Cz: float = None
    # --- geometric centroid (for geometry / COG) ---
    Cgy: float = None  # geometric centroid Y
    Cgz: float = None  # geometric centroid Z

    def __hash__(self):
        return hash(
            (
                self.Ax,
                self.Ix,
                self.Iy,
                self.Iz,
                self.Iyz,
                self.Wxmin,
                self.Wymin,
                self.Wzmin,
                self.Shary,
                self.Sharz,
                self.Shceny,
                self.Shcenz,
                self.Sy,
                self.Sz,
                self.Sfy,
                self.Sfz,
                self.Cy,
                self.Cz,
                self.Cgy,
                self.Cgz,
            )
        )

    def scaled(self, factor: float) -> GeneralProperties:
        """A copy with every length scaled by ``factor``, and every property by its power of it."""
        values = {name: getattr(self, name) for name in GENERAL_PROP_LENGTH_POWERS}
        return replace(
            self,
            **{
                name: value * factor ** GENERAL_PROP_LENGTH_POWERS[name]
                for name, value in values.items()
                if value is not None
            },
        )

    @property
    def modified(self) -> bool:
        """True if these properties are not the parent section's calculated ones (GBEAMG COMP = 1).

        Equal to within :data:`MODIFIED_RTOL`: properties read from a file carry the file's precision,
        and an exact comparison called every section read back from a Sesam deck modified. Lengths
        (shear centre, centroid) are compared on the scale sqrt(Ax) and Iyz on sqrt(Iy Iz), where a
        zero calculated from differences (2.8e-17 for an I's Shcenz) has no relative size."""
        calc = self.calc_parent_properties()
        if calc is None:
            return True
        scale = {f: abs(calc.Ax) ** 0.5 for f in ("Shceny", "Shcenz", "Cy", "Cz", "Cgy", "Cgz")}
        scale["Iyz"] = abs(calc.Iy * calc.Iz) ** 0.5
        for f in fields(self):
            if f.name == "parent":
                continue
            a, b = getattr(self, f.name), getattr(calc, f.name)
            if a is None or b is None:
                if a is not b:
                    return True
                continue
            if abs(a - b) > MODIFIED_RTOL * max(abs(a), abs(b), scale.get(f.name, 0.0)):
                return True
        return False

    def calc_parent_properties(self) -> GeneralProperties:
        """Returns calculated properties based on parent section, with this object's shear factors
        (``Shary``/``Sharz`` include ``Sfy``/``Sfz``, as GBEAMG's SHARY/SHARZ include SFY/SFZ)"""
        from ada.sections.properties import calculate_general_properties

        return calculate_general_properties(self.parent, sfy=self.Sfy, sfz=self.Sfz)
