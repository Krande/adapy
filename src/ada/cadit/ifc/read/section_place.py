"""The section a parametric profile states, and where it is in the profile the body of a beam is swept from, for both
IFC readers.

IFC puts the origin of a parametric profile in the middle of its bounding box, and lets the profile state a ``Position``
that moves and turns it. A ``Section`` has an origin of its own: that of a channel is on the back of its web, that of an
angle at the top of its web. :class:`ProfilePlace` is the difference, and :func:`beam_line` puts it into a beam.

Adapy once wrote a channel about the back of its web and stated no ``Position`` for that. Such a profile is told by the
section parameters adapy attaches to it, and is read as it was meant. It also once had the back of the web on the node
line and not the centroid: :func:`beam_line` tells that from the Axis of the beam.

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
    "SectionOnLine",
    "node_line_shift",
    "place_of_outline",
    "place_of_section",
    "report_left_out",
    "section_of_dimensions",
    "stated_axis",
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
    """The ends of a beam's node line, the up of its section, and the eccentricities of its ends (None: none)"""

    start: np.ndarray
    end: np.ndarray
    up: np.ndarray
    e1: np.ndarray | None = None
    e2: np.ndarray | None = None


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


def node_line_shift(sec: Section) -> tuple[float, float]:
    """Where the node line of a beam that states no offset is from the origin of ``sec``: along its x, and up."""
    from ada.api.beams.justification import no_offset_node_line_local

    _, x, y = no_offset_node_line_local(sec, strict=False)
    return float(x), float(y)


class SectionOnLine(NamedTuple):
    """What a reader works out once for a profile that many beams share"""

    place: ProfilePlace
    #: :func:`node_line_shift`
    shift: tuple[float, float]
    #: Whether the profile has adapy's own section parameters
    by_adapy: bool = False


def beam_line(sec: Section, known: SectionOnLine, origin, xdir, up, along, axis=None, at_end=None) -> BeamLine:
    """The node line of a straight beam with the section ``sec`` in the plane of its extrusion, which has its origin at
    ``origin``, its x along ``xdir`` and its y along ``up``, and is swept by the vector ``along``. ``axis``: the two
    ends of its Axis representation, in the same system, None where the file has none. ``at_end``: the section at the
    other end of a taper, and where that is.

    A beam that states no offset has on its node line what ``geom_beam_no_offset_reference`` says, by default the
    centroid of its section (``no_offset_node_line_local``). Where that is the line the file extrudes the profile along,
    or the profile is not moved from it, there is nothing to state. Otherwise the beam keeps the file's line, which is
    where it meets the others, and the rest is an eccentricity: the body is where the file has it either way."""
    from ada.sections.categories import BaseTypes

    place, shift, by_adapy = known
    origin, up, along = (np.asarray(v, dtype=float) for v in (origin, up, along))
    x = np.asarray(xdir, dtype=float)
    size = max(abs(float(v)) for v in (sec.h, sec.r, sec.w_top) if v is not None) if sec.h or sec.r else 1.0
    if sec.type == BaseTypes.CHANNEL:
        at_start = sec, known
        return _channel_line(at_start, at_end or at_start, origin, x, up, along, axis if by_adapy else None, size)
    if place == CENTRED:
        # taking the origin of an angle or a T as the node line put it one centroid shift off the file's own Axis
        start = origin + shift[1] * up if shift[1] != 0.0 else origin
        return BeamLine(start, start + along, up)
    to_section = place.x * x + place.y * up
    turned_up = place.cos * up - place.sin * x
    to_line = to_section + shift[1] * turned_up
    if not (place.x or place.y) or math.hypot(*to_line) <= 1e-6 * size:
        return BeamLine(origin + to_line, origin + to_line + along, turned_up)
    # ``Beam.e1`` runs from the section's origin to the node
    return BeamLine(origin, origin + along, turned_up, -to_section, -to_section)


def _length(v) -> float:
    return math.sqrt(float(v @ v))


def _cross(a, b) -> np.ndarray:
    """``np.cross`` of two vectors, which takes ten times as long for one pair"""
    (ax, ay, az), (bx, by, bz) = a.tolist(), b.tolist()
    return np.array([ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx])


def _channel_line(at_start, at_end, origin, x, up, along, axis, size: float) -> BeamLine:
    """:func:`beam_line` of a channel. ``at_start``, ``at_end``: its section and that one's place at each end.

    One of adapy's own files has the node line as its Axis, so the distance of the body from that is the offset. That
    holds for the files of every version: once the back of the web was on the line, and now it is the centroid. A beam of
    the first kind therefore comes back with its nodes where they were and the offset that keeps its body there.

    Of another program only the body counts, and the line it is extruded along."""
    from ada.api.beams.justification import (
        no_offset_node_line_local,
        section_centroid_offset_local,
    )

    place = at_start[1].place
    turned_x, turned_up = place.cos * x + place.sin * up, place.cos * up - place.sin * x

    def from_path(known) -> tuple[np.ndarray, np.ndarray]:
        """To the origin of the section, and from there to what is on the line of a beam without an offset"""
        (across, above, *_), (sx, sy), _ = known
        return across * x + above * up, sx * turned_x + sy * turned_up

    starts, ends = origin, origin + along
    section1, line1 = section2, line2 = from_path(at_start[1])
    if at_end is not at_start:
        section2, line2 = from_path(at_end[1])
    tol = 1e-5 * size
    if axis is None:
        if max(_length(section1 + line1), _length(section2 + line2)) <= tol:
            return BeamLine(starts + section1 + line1, ends + section2 + line2, turned_up)
        return BeamLine(starts, ends, turned_up, -section1, -section2)
    p1, p2 = axis
    to_node = p1 - starts - section1 - line1, p2 - ends - section2 - line2
    if max(map(_length, to_node)) <= tol:
        return BeamLine(p1, p2, turned_up)
    # Square to the line between the nodes, and such that the section is turned about its body as it is in the file
    node_x = (p2 - p1) / _length(p2 - p1)
    node_up = _cross(node_x, turned_x)
    node_up = node_up / _length(node_up)
    node_y = _cross(node_up, node_x)

    def eccentricity(sec: Section, v) -> tuple[np.ndarray, np.ndarray]:
        """Of an end whose node is ``v`` from where it is without an offset, and that of an end without one. It runs
        from the section's origin, which is beside its centroid in the axes of the nodes."""
        _, y, z = section_centroid_offset_local(sec)
        _, y0, z0 = no_offset_node_line_local(sec)
        from_centroid = (y - y0) * turned_x + (z - z0) * turned_up
        return v - from_centroid + y * node_y + z * node_up, y0 * node_y + z0 * node_up

    (e1, none1), (e2, none2) = eccentricity(at_start[0], to_node[0]), eccentricity(at_end[0], to_node[1])
    if at_end is not at_start and max(_length(e1 - none1), _length(e2 - none2)) <= tol:
        # the line between the two places is not the one the taper is extruded along
        return BeamLine(p1, p2, node_up)
    return BeamLine(p1, p2, node_up, e1, e2)


def stated_axis(ends, along) -> tuple[np.ndarray, np.ndarray] | None:
    """The two ends of an Axis representation as the node line of a beam swept by ``along``. None where they are none:
    it has no two points, or does not run the way the body does."""
    if ends is None or len(ends) != 2 or any(p is None for p in ends):
        return None
    p1, p2 = (np.array([*p, 0.0][:3], dtype=float) for p in ends)
    length = _length(p2 - p1) * _length(along)
    return (p1, p2) if length > 0.0 and float((p2 - p1) @ np.asarray(along, dtype=float)) > 0.5 * length else None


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
