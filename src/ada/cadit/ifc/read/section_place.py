"""Where the section of a beam is in the profile its body is swept from, for both IFC readers.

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
    "beam_line",
    "node_line_shift",
    "place_of_section",
    "report_left_out",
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


#: The profiles a section is made from by their dimensions, not recognised by a name or a shape
_BY_DIMENSIONS = ("IFCISHAPEPROFILEDEF", "IFCTSHAPEPROFILEDEF", "IFCUSHAPEPROFILEDEF", "IFCCIRCLEHOLLOWPROFILEDEF")


def place_of_section(
    sec: Section, ifc_class: str, dimensions: dict, position: ProfilePlace, by_adapy: bool
) -> ProfilePlace:
    """Where the origin of ``sec`` is, read from the parametric profile ``ifc_class`` with these ``dimensions`` and this
    ``Position``. ``by_adapy``: the profile has adapy's own section parameters. Raises ValueError when the outline
    ``sec`` is drawn with is not that of the profile."""
    from ada.sections.categories import BaseTypes

    if by_adapy and position == CENTRED:
        return CENTRED
    if ifc_class.upper() in _BY_DIMENSIONS and not by_adapy:
        return position.moved(-float(sec.w_top) / 2, 0.0) if sec.type == BaseTypes.CHANNEL else position
    return position.moved(*offset_of_outline(sec, centred_box(ifc_class, dimensions)))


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
    if w is None and ifc_class.upper() == "IFCLSHAPEPROFILEDEF":
        w = h  # an equal angle leaves its width out
    if w is None or h is None:
        raise ValueError(f"the outline of an {ifc_class} is not known")
    return [-w / 2, -h / 2, w / 2, h / 2]


def offset_of_outline(sec: Section, box, centroid: np.ndarray | None = None) -> tuple[float, float]:
    """Where the origin of ``sec`` is in the coordinates ``box`` is stated in, the ``[xmin, ymin, xmax, ymax]`` of the
    profile ``sec`` was read from, and ``centroid`` its centroid. A section keeps the shape of a profile, not where its
    outline lies. Raises ValueError when the outline ``sec`` is drawn with is another one."""
    own, own_centroid = _outline_measures(sec)
    size = max(own[2] - own[0], own[3] - own[1])
    offset = np.subtract(box[:2], own[:2])
    same = np.allclose(np.subtract(box[2:], own[2:]), offset, rtol=0, atol=1e-3 * size)
    if same and centroid is not None and own_centroid is not None:
        same = np.allclose(centroid - own_centroid, offset, rtol=0, atol=1e-2 * size)
    if not same:
        raise ValueError(f'section "{sec.name}" does not have the outline of the profile of its body')
    if float(np.linalg.norm(offset)) <= 1e-6 * size:
        return 0.0, 0.0
    return float(offset[0]), float(offset[1])


def _outline_measures(sec: Section) -> tuple[list[float], np.ndarray | None]:
    """The ``[xmin, ymin, xmax, ymax]`` and the area centroid of the outline ``sec`` is drawn with."""
    from ada.api.beams.geom_beams import section_to_arbitrary_profile_def_with_voids

    return curve_measures(section_to_arbitrary_profile_def_with_voids(sec).outer_curve)


def curve_measures(curve) -> tuple[list[float], np.ndarray | None]:
    """The ``[xmin, ymin, xmax, ymax]`` and the area centroid of a closed curve of lines and arcs, or a circle."""
    from ada.geom import curves as geo_cu

    if isinstance(curve, geo_cu.Circle):
        x, y = (float(c) for c in list(curve.position.location)[:2])
        r = float(curve.radius)
        return [x - r, y - r, x + r, y + r], np.array([x, y])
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
    return [*xy.min(axis=0), *xy.max(axis=0)], centroid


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
_DETAILS = ("FilletRadius", "EdgeRadius", "FlangeEdgeRadius", "WebEdgeRadius", "OuterFilletRadius", "InnerFilletRadius")
_DETAILS += ("RoundingRadius", "FlangeSlope", "WebSlope", "LegSlope")


def report_left_out(sec: Section, ifc_class: str, dimensions: dict) -> None:
    """Report the radii and slopes a parametric profile states that ``sec`` is drawn without."""
    from ada.sections.profiles import drawn_fillet_radius

    drawn = "FilletRadius" if dimensions.get("FilletRadius") and drawn_fillet_radius(sec) is not None else None
    left_out = [name for name in _DETAILS if name != drawn and dimensions.get(name)]
    if not left_out:
        return
    from ada.fem.formats import conversion_report

    does_not_fit = "FilletRadius" in left_out and sec.r is not None
    why = "the radius does not fit its edges" if does_not_fit else "a section has no value for it"
    conversion_report.current().approximated(
        "IFC reader",
        ifc_class,
        sec.name,
        f"{', '.join(left_out)} left out ({why}): the beam is drawn with sharp corners and straight flanges there",
        **{name: dimensions[name] for name in left_out},
    )
