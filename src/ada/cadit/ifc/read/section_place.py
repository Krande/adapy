"""The section a parametric profile states, and where it is in the profile the body of a beam is swept from, for both
IFC readers.

IFC puts the origin of a parametric profile in the middle of its bounding box, and lets the profile state a ``Position``
that moves and turns it. A ``Section`` has an origin of its own: that of a channel is on the back of its web, that of an
angle at the top of its web. :class:`ProfilePlace` is the difference, and :func:`beam_line` puts it into a beam.

Adapy once wrote a channel about the back of its web and stated no ``Position`` for that. Such a profile is told by the
section parameters adapy attaches to it, and is read as it was meant.

Free of ifcopenshell.
"""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, NamedTuple

import numpy as np

if TYPE_CHECKING:
    from ada import Section

__all__ = [
    "CENTRED",
    "BeamLine",
    "ProfilePlace",
    "angle_dimensions",
    "asymmetric_i_flanges",
    "beam_line",
    "is_by_dimensions",
    "node_line_shift",
    "place_of_outline",
    "place_of_section",
    "report_left_out",
    "section_of_dimensions",
    "stated_position",
]


class ProfilePlace(NamedTuple):
    """The origin of one system in the plane of another, and the direction of its x axis there."""

    x: float = 0.0
    y: float = 0.0
    cos: float = 1.0
    sin: float = 0.0

    def moved(self, dx: float, dy: float) -> ProfilePlace:
        """The place of a point ``dx``, ``dy`` in this system, with the same direction."""
        c, s = self.cos, self.sin
        return self._replace(x=self.x + c * dx - s * dy, y=self.y + s * dx + c * dy)


#: The profile where IFC has it without a ``Position``
CENTRED = ProfilePlace()
#: The same, upside down
HALF_TURN = ProfilePlace(cos=-1.0)


class BeamLine(NamedTuple):
    """The start of a beam's node line, the up of its section, and the eccentricity of both ends (None: none)"""

    start: np.ndarray
    up: np.ndarray
    eccentricity: np.ndarray | None


def stated_position(origin, direction, size: float) -> ProfilePlace:
    """A profile's ``Position``. What is no more than noise beside ``size``, that of the profile, is none."""
    x, y = (float(c) if abs(float(c)) > 1e-9 * size else 0.0 for c in origin)
    c, s = (float(v) for v in np.asarray(direction, dtype=float) / np.linalg.norm(direction))
    return ProfilePlace(x, y, 1.0, 0.0) if c > 0.0 and abs(s) < 1e-9 else ProfilePlace(x, y, c, s)


_ANGLE, _ASYMMETRIC_I = "IFCLSHAPEPROFILEDEF", "IFCASYMMETRICISHAPEPROFILEDEF"
#: The profiles a section is made from by their dimensions, not recognised by a name or a shape
_BY_DIMENSIONS = ("IFCISHAPEPROFILEDEF", _ASYMMETRIC_I, "IFCTSHAPEPROFILEDEF", "IFCUSHAPEPROFILEDEF", _ANGLE)
_BY_DIMENSIONS += ("IFCCIRCLEHOLLOWPROFILEDEF",)


class Flange(NamedTuple):
    width: float
    thickness: float
    fillet: float
    edge: float


def asymmetric_i_flanges(dimensions: dict) -> tuple[Flange, Flange]:
    """The top and the bottom flange of an ``IfcAsymmetricIShapeProfileDef``. In IFC2X3 the bottom one has the names of
    the symmetric profile. The top one may be without a thickness: it is then that of the bottom one."""

    def flange(which: str, old_fillet: str) -> Flange:
        thickness = dimensions.get(f"{which}FlangeThickness") or dimensions.get("FlangeThickness")
        return Flange(
            dimensions.get(f"{which}FlangeWidth") or dimensions["OverallWidth"],
            thickness or dimensions["BottomFlangeThickness"],
            dimensions.get(f"{which}FlangeFilletRadius", dimensions.get(old_fillet)) or 0.0,
            dimensions.get(f"{which}FlangeEdgeRadius") or 0.0,
        )

    return flange("Top", ""), flange("Bottom", "FilletRadius")


def is_by_dimensions(ifc_class: str) -> bool:
    """Whether ``ifc_class`` is a profile :func:`section_of_dimensions` makes a section from."""
    return ifc_class.upper() in _BY_DIMENSIONS


def section_of_dimensions(ifc_class: str, dimensions: dict, name: str | None, **more) -> Section | None:
    """The section a parametric profile states by its ``dimensions``, None where ``ifc_class`` is none of those read so.
    The class is that of the profile itself: in IFC2X3 an asymmetric I is a kind of ``IfcIShapeProfileDef``. ``more`` is
    given to the ``Section``."""
    from ada import Section

    types, get, kind = Section.TYPES, dimensions.get, ifc_class.upper()
    # The fillet radius of the inner corners, of an I, a T, a U and an angle: ``r``, which the outline is rounded with
    if kind == "IFCISHAPEPROFILEDEF":
        w, t, sec_type = get("OverallWidth"), get("FlangeThickness"), types.IPROFILE
        own = dict(h=get("OverallDepth"), w_top=w, w_btn=w, t_ftop=t, t_fbtn=t, r=get("FilletRadius"), sec_str=name)
    elif kind == _ASYMMETRIC_I:
        top, bottom = asymmetric_i_flanges(dimensions)
        sec_type = types.IPROFILE
        own = dict(w_top=top.width, w_btn=bottom.width, t_ftop=top.thickness, t_fbtn=bottom.thickness)
        # A section has one radius. Of two, the smaller fits at both flanges (:func:`report_left_out`).
        own |= dict(h=get("OverallDepth"), r=min(top.fillet, bottom.fillet) or None, sec_str=name)
    elif kind == "IFCTSHAPEPROFILEDEF":
        # Adapy's TPROFILE convention (see string_to_section): the absent bottom flange is encoded collapsed-onto-the-
        # web (w_btn = t_w, t_fbtn = t_ftop), not None -- the section writers (e.g. Genie XML's unsymmetrical_i_section)
        # do arithmetic on these fields.
        t, sec_type = get("FlangeThickness"), types.TPROFILE
        own = dict(w_top=get("FlangeWidth"), w_btn=get("WebThickness"), t_ftop=t, t_fbtn=t)
        own |= dict(h=get("Depth"), r=get("FilletRadius"))
    elif kind == "IFCUSHAPEPROFILEDEF":
        w, t, sec_type = get("FlangeWidth"), get("FlangeThickness"), types.CHANNEL
        own = dict(h=get("Depth"), w_top=w, w_btn=w, t_ftop=t, t_fbtn=t, r=get("FilletRadius"))
    elif kind == _ANGLE:
        return Section(name=name, sec_type=types.ANGULAR, **angle_dimensions(dimensions), **more)
    elif kind == "IFCCIRCLEHOLLOWPROFILEDEF":
        return Section(name=name, sec_type="TUB", r=get("Radius"), wt=get("WallThickness"), **more)
    else:
        return None
    return Section(name=name, sec_type=sec_type, t_w=get("WebThickness"), **own, **more)


def place_of_section(
    sec: Section, ifc_class: str, dimensions: dict, position: ProfilePlace, by_adapy: bool
) -> ProfilePlace:
    """Where the origin of ``sec`` is, read from the parametric profile ``ifc_class`` with these ``dimensions`` and this
    ``Position``. ``by_adapy``: the profile has adapy's own section parameters. Raises ValueError when the outline
    ``sec`` is drawn with is not that of the profile, or that is not known: of any class but those read by their
    dimensions, ``sec`` was made from no more than the name of the profile."""
    from ada.sections.categories import BaseTypes

    if by_adapy and position == CENTRED:
        return CENTRED
    if is_by_dimensions(ifc_class) and not by_adapy:
        if sec.type == BaseTypes.ANGULAR:
            return position.moved(*offset_of_outline(sec, centred_box(ifc_class, dimensions)))
        return position.moved(-float(sec.w_top) / 2, 0.0) if sec.type == BaseTypes.CHANNEL else position
    if sec.type == BaseTypes.CHANNEL and ifc_class.upper() == "IFCUSHAPEPROFILEDEF":
        # one of two different flanges was once written with the top one for both: its web is where it says
        web = position.moved(-float(dimensions["FlangeWidth"]) / 2, 0.0)
        return stated_position((web.x, web.y), (web.cos, web.sin), max(sec.h, dimensions["FlangeWidth"]))
    box = centred_box(ifc_class, dimensions)
    if by_adapy:
        return position.moved(*offset_of_outline(sec, box))
    areas = _areas_of_symmetric(ifc_class, dimensions)
    return position.moved(*offset_of_outline(sec, box, np.zeros(2), areas))


def _areas_of_symmetric(ifc_class: str, dimensions: dict) -> tuple[float, float]:
    """The area in the outer outline of a circle or a rectangle, about its middle, and that of its void. Its rounded
    corners are taken as sharp (:func:`report_left_out`). Raises ValueError for any other profile."""
    name = ifc_class.upper()
    if name == "IFCCIRCLEPROFILEDEF":
        return math.pi * float(dimensions["Radius"]) ** 2, 0.0
    if name in ("IFCRECTANGLEPROFILEDEF", "IFCROUNDEDRECTANGLEPROFILEDEF", "IFCRECTANGLEHOLLOWPROFILEDEF"):
        x, y = float(dimensions["XDim"]), float(dimensions["YDim"])
        if name != "IFCRECTANGLEHOLLOWPROFILEDEF":
            return x * y, 0.0
        wall = float(dimensions["WallThickness"])
        return x * y, max(x - 2 * wall, 0.0) * max(y - 2 * wall, 0.0)
    raise ValueError(f"the outline of an {ifc_class} is not known, and its name alone is no proof of a section")


def centred_box(ifc_class: str, dimensions: dict) -> list[float]:
    """The ``[xmin, ymin, xmax, ymax]`` of a parametric profile, about its middle. Raises ValueError where the
    dimensions do not say."""

    def first(*names):
        return next((float(v) for n in names if (v := dimensions.get(n)) is not None), None)

    r = first("Radius")
    if r is not None:
        return [-r, -r, r, r]
    h = first("OverallDepth", "Depth", "YDim")
    w = first("OverallWidth", "FlangeWidth", "Width", "XDim")
    if ifc_class.upper() == _ASYMMETRIC_I and dimensions:
        w = max(float(flange.width) for flange in asymmetric_i_flanges(dimensions))
    if w is None and ifc_class.upper() == _ANGLE:
        w = h  # an equal angle leaves its width out
    if w is None or h is None:
        raise ValueError(f"the outline of an {ifc_class} is not known")
    return [-w / 2, -h / 2, w / 2, h / 2]


def place_of_outline(sec: Section, outer, inners) -> ProfilePlace:
    """Where the origin of ``sec`` is in the plane of the free outline it was recognised in, the curve ``outer`` with the
    voids ``inners``. A T is recognised with its flange below its web too, and is then turned by half a turn: a section
    has its flange on top. Raises ValueError when the outline ``sec`` is drawn with is another one."""
    from ada.sections.categories import BaseTypes

    box, centroid, areas = profile_measures(outer, inners)
    if sec.type == BaseTypes.TPROFILE and centroid is not None and centroid[1] < (box[1] + box[3]) / 2:
        xmin, ymin, xmax, ymax = box
        x, y = offset_of_outline(sec, [-xmax, -ymax, -xmin, -ymin], -centroid, areas)
        return HALF_TURN.moved(x, y)
    return CENTRED.moved(*offset_of_outline(sec, box, centroid, areas))


def offset_of_outline(
    sec: Section, box, centroid: np.ndarray | None = None, areas: tuple[float, float] | None = None
) -> tuple[float, float]:
    """Where the origin of ``sec`` is in the coordinates ``box`` is stated in, the ``[xmin, ymin, xmax, ymax]`` of the
    profile ``sec`` was read from, ``centroid`` its centroid and ``areas`` those of its outer outline and of its voids: an I and
    the rectangle around it have the same box and centroid. A section keeps the shape of a profile, not where its
    outline lies. Raises ValueError when the outline ``sec`` is drawn with is another one."""
    own, own_centroid, own_areas = _outline_measures(sec)
    size = max(own[2] - own[0], own[3] - own[1])
    offset = np.subtract(box[:2], own[:2])
    same = np.allclose(np.subtract(box[2:], own[2:]), offset, rtol=0, atol=1e-3 * size)
    if same and centroid is not None and own_centroid is not None:
        same = np.allclose(centroid - own_centroid, offset, rtol=0, atol=1e-2 * size)
    if same and areas is not None:
        same = np.allclose(areas, own_areas, rtol=0, atol=1e-2 * (own_areas[0] - own_areas[1]))
    if not same:
        raise ValueError(f'section "{sec.name}" does not have the outline of the profile of its body')
    if float(np.linalg.norm(offset)) <= 1e-6 * size:
        return 0.0, 0.0
    return float(offset[0]), float(offset[1])


def _outline_measures(sec: Section) -> tuple[list[float], np.ndarray | None, tuple[float, float]]:
    """:func:`profile_measures` of the outline ``sec`` is drawn with"""
    from ada.api.beams.geom_beams import section_to_arbitrary_profile_def_with_voids

    profile = section_to_arbitrary_profile_def_with_voids(sec)
    return profile_measures(profile.outer_curve, profile.inner_curves)


def profile_measures(outer, inners) -> tuple[list[float], np.ndarray | None, tuple[float, float]]:
    """The ``[xmin, ymin, xmax, ymax]`` and the area centroid of the curve ``outer``, and the areas in it and in the
    curves ``inners`` together."""
    box, centroid, area = _curve_measures(outer)
    return box, centroid, (area, sum(_curve_measures(c)[2] for c in inners))


def _curve_measures(curve) -> tuple[list[float], np.ndarray | None, float]:
    """The ``[xmin, ymin, xmax, ymax]``, the area centroid and the area of a closed curve of lines and arcs, or a
    circle. An arc counts as its two chords."""
    from ada.geom import curves as geo_cu

    if isinstance(curve, geo_cu.Circle):
        x, y = (float(c) for c in list(curve.position.location)[:2])
        r = float(curve.radius)
        return [x - r, y - r, x + r, y + r], np.array([x, y]), math.pi * r**2
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        pts = []
        for seg in curve.segments:
            if isinstance(seg, geo_cu.ArcLine):
                pts += [seg.start, seg.midpoint, seg.end]
            elif isinstance(seg, geo_cu.Edge):
                pts += [seg.start, seg.end]
            else:
                raise ValueError(f"the outline of its section has a {type(seg).__name__}")
    elif isinstance(curve, geo_cu.PolyLine):
        pts = list(curve.points)
    else:
        raise ValueError(f"the outline of its section is a {type(curve).__name__}")
    xy = np.array([[float(c) for c in list(p)[:2]] for p in pts])
    nxt = np.roll(xy, -1, axis=0)
    cross = xy[:, 0] * nxt[:, 1] - nxt[:, 0] * xy[:, 1]
    area = cross.sum() / 2
    centroid = ((xy + nxt) * cross[:, None]).sum(axis=0) / (6 * area) if area != 0 else None
    return [*xy.min(axis=0), *xy.max(axis=0)], centroid, abs(float(area))


def angle_dimensions(dimensions: dict) -> dict:
    """The dimensions of the ``Section`` of type angle an ``IfcLShapeProfileDef`` with these ``dimensions`` is read as. An
    equal angle leaves its width out, and ``Thickness`` is that of both legs. The leg along x is in both flange slots, as
    in every angle of adapy. Raises ValueError where they are those of no angle."""
    h, t = float(dimensions["Depth"]), float(dimensions["Thickness"])
    w = float(dimensions["Width"]) if dimensions.get("Width") is not None else h
    if not 0.0 < t < min(h, w):
        raise ValueError(f"an angle of {h:g} x {w:g} has no legs of the thickness {t:g}")
    return dict(h=h, w_top=w, w_btn=w, t_w=t, t_ftop=t, t_fbtn=t, r=dimensions.get("FilletRadius") or None)


def node_line_shift(sec: Section) -> float:
    """How far above the origin of ``sec`` the node line of a beam that states no offset is."""
    from ada.api.beams.justification import no_offset_node_line_local

    return float(no_offset_node_line_local(sec, strict=False)[2])


def beam_line(sec: Section, place: ProfilePlace, shift: float, origin, xdir, up) -> BeamLine:
    """The node line of a straight beam with the section ``sec`` at ``place`` in the plane of its extrusion, which has
    its origin at ``origin``, its x along ``xdir`` and its y along ``up``. ``shift``: the section's ``node_line_shift``.

    A beam that states no offset has on its node line what ``geom_beam_no_offset_reference`` says, by default the
    centroid of its section (``no_offset_node_line_local``). Where that is the line the file extrudes the profile along,
    or the profile is not moved from it, there is nothing to state. Otherwise the beam keeps the file's line, which is
    where it meets the others, and the rest is an eccentricity: the body is where the file has it either way."""
    origin, up = np.asarray(origin, dtype=float), np.asarray(up, dtype=float)
    if place == CENTRED:
        # taking the origin of an angle or a T as the node line put it one centroid shift off the file's own Axis
        return BeamLine(origin + shift * up if shift != 0.0 else origin, up, None)
    x = np.asarray(xdir, dtype=float)
    to_section = place.x * x + place.y * up
    turned_up = place.cos * up - place.sin * x
    to_line = to_section + shift * turned_up
    size = max(abs(float(v)) for v in (sec.h, sec.r, sec.w_top) if v is not None) if sec.h or sec.r else 1.0
    if not (place.x or place.y) or math.hypot(*to_line) <= 1e-6 * size:
        return BeamLine(origin + to_line, turned_up, None)
    return BeamLine(origin, turned_up, -to_section)  # ``Beam.e1`` runs from the section's origin to the node


#: What a parametric profile may state of its shape besides its dimensions
_FILLETS = ("FilletRadius", "BottomFlangeFilletRadius", "TopFlangeFilletRadius")
_DETAILS = (*_FILLETS, "EdgeRadius", "FlangeEdgeRadius", "WebEdgeRadius", "OuterFilletRadius", "InnerFilletRadius")
_DETAILS += ("RoundingRadius", "FlangeSlope", "WebSlope", "LegSlope")
_DETAILS += ("BottomFlangeEdgeRadius", "TopFlangeEdgeRadius", "BottomFlangeSlope", "TopFlangeSlope")


def report_left_out(sec: Section, ifc_class: str, dimensions: dict) -> None:
    """Report the radii and slopes a parametric profile states that ``sec`` is drawn without."""
    if not any(dimensions.get(name) for name in _DETAILS):
        return
    from ada.sections.profiles import drawn_fillet_radius

    drawn = drawn_fillet_radius(sec)

    def is_drawn(name: str) -> bool:
        return drawn is not None and name in _FILLETS and math.isclose(dimensions[name], drawn)

    left_out = [name for name in _DETAILS if dimensions.get(name) and not is_drawn(name)]
    if not left_out:
        return
    from ada.fem.formats import conversion_report

    why, corners = "a section has no value for it", "sharp corners"
    if any(name in _FILLETS for name in left_out):
        if ifc_class.upper() == _ASYMMETRIC_I and (drawn is not None or sec.r is None):
            why = "a section has one radius for both flanges, the smaller one"
            corners = "sharp corners" if drawn is None else f"a radius of {drawn:g} at each corner of the web"
        elif sec.r is not None:
            why = "the radius does not fit its edges"
    conversion_report.current().approximated(
        "IFC reader",
        ifc_class,
        sec.name,
        f"{', '.join(left_out)} left out ({why}): the beam is drawn with {corners} and straight flanges there",
        **{name: dimensions[name] for name in left_out},
    )
