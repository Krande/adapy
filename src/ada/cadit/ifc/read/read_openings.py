"""An element's IfcOpeningElements (``HasOpenings`` / ``IfcRelVoidsElement``) back as its booleans.

The writer (``write_openings``) turns each DIFFERENCE boolean of an object into an IfcOpeningElement carrying the cut's
own parametric solid. Here each opening whose body is one parametric solid becomes a primitive again, in the frame of
the object it cuts (:func:`_to_body_of`), as every boolean of an object is:

- ``IfcExtrudedAreaSolid``, along the normal of its profile or against it: a circle -> ``PrimCyl``, an outline that
  corner points state -> ``PrimExtrude``, one with other arcs, such as a slot with half-round ends -> a ``Shape`` of the
  extrusion itself (:func:`_profile_outline`);
- ``IfcRightCircularCylinder`` -> ``PrimCyl``;
- ``IfcBlock`` -> ``PrimBox``.

Any other body is left out, logged and recorded in the conversion report: the element is read, without that cut. Among
them are profiles with a void, ellipses, L shapes and trapezia, and outlines that have a spline.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

import numpy as np

from ada.api.beams.geom_beams import parametric_profile_to_arbitrary
from ada.cadit.ifc.read.geom.curves import composite_curve
from ada.cadit.ifc.read.geom.placement import get_local_placement, rigid_axis2placement
from ada.cadit.ifc.read.geom.surfaces import get_surface
from ada.cadit.ifc.read.read_beam_section import _filleted_corner_points
from ada.config import logger
from ada.fem.formats import conversion_report
from ada.geom.curves import (
    ArcLine,
    Circle,
    CompositeCurve,
    Edge,
    IndexedPolyCurve,
    Line,
    PolyLine,
    TrimmedCurve,
)
from ada.geom.direction import Direction
from ada.geom.placement import Axis2Placement3D
from ada.geom.points import Point
from ada.geom.solids import ExtrudedAreaSolid
from ada.geom.surfaces import (
    ArbitraryProfileDef,
    IShapeProfileDef,
    ProfileType,
    TShapeProfileDef,
)

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


class _Circle(NamedTuple):
    centre: tuple[float, float]
    radius: float


def _profile_outline(profile) -> list[tuple[float, ...]] | _Circle | ArbitraryProfileDef:
    """A closed profile (profile frame, file units) as a circle, as its corner points, with a radius where a corner is
    rounded, or, where its arcs round no corner, as itself. Raises :class:`_NotRead` for any other, also for one with a
    void, as the cut leaves standing what is in it."""
    kind = profile.is_a()
    if profile.is_a("IfcCircleProfileDef") and kind != "IfcCircleHollowProfileDef":
        m = _axis2_matrix_2d(profile.Position)
        return _Circle((float(m[0, 2]), float(m[1, 2])), _positive(profile.Radius, kind))
    if kind == "IfcArbitraryClosedProfileDef" and profile.OuterCurve.is_a("IfcCircle"):
        circle = profile.OuterCurve
        x, y = circle.Position.Location.Coordinates[:2]
        return _Circle((float(x), float(y)), _positive(circle.Radius, kind))
    if profile.is_a("IfcRectangleProfileDef") and kind != "IfcRectangleHollowProfileDef":
        hx, hy = float(profile.XDim) / 2, float(profile.YDim) / 2
        pts = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
        m = _axis2_matrix_2d(getattr(profile, "Position", None))
        radius = float(getattr(profile, "RoundingRadius", None) or 0.0)  # of an IfcRoundedRectangleProfileDef
        rounded = (min(radius, hx, hy),) if radius > 0.0 else ()
        return [(*map(float, (m @ np.array([x, y, 1.0]))[:2]), *rounded) for x, y in pts]
    if kind == "IfcArbitraryClosedProfileDef":
        curve = profile.OuterCurve
        if curve.is_a("IfcPolyline"):
            return _polygon([tuple(float(c) for c in p.Coordinates[:2]) for p in curve.Points], kind)
        if curve.is_a("IfcIndexedPolyCurve") and not any(s.is_a("IfcArcIndex") for s in curve.Segments or ()):
            return _polygon(_points_in_order(curve, kind), kind)
        if curve.is_a() == "IfcCompositeCurve":
            segments = _lines_and_arcs(composite_curve(curve), kind)
            if segments is None:
                raise _NotRead(f"profile {kind} of an {curve.is_a()} that is not lines and circular arcs", kind)
            return _outline_of(segments, None)
        if not curve.is_a("IfcIndexedPolyCurve"):
            raise _NotRead(f"profile {kind} of an {curve.is_a()} not read", kind)
    try:
        area = get_surface(profile)
    except NotImplementedError:
        raise _NotRead(f"profile {kind} not read", kind) from None
    if isinstance(area, (IShapeProfileDef, TShapeProfileDef)):
        area = parametric_profile_to_arbitrary(area)
    curve = area.outer_curve if type(area) is ArbitraryProfileDef and not area.inner_curves else None
    if isinstance(curve, Circle):
        x, y = curve.position.location[:2]
        return _Circle((float(x), float(y)), _positive(curve.radius, kind))
    if isinstance(curve, PolyLine):
        return _polygon([(float(p[0]), float(p[1])) for p in curve.points], kind)
    if not isinstance(curve, IndexedPolyCurve):
        raise _NotRead(f"profile {kind} not read", kind)
    return _outline_of(curve.segments, area)


def circle_read_for(profile) -> _Circle | None:
    """The circle an opening of this profile is read with (profile frame, file units), or None: it is read with another
    outline, or not at all."""
    try:
        outline = _profile_outline(profile)
    except Exception:  # noqa: BLE001 - whatever it is, attach_openings leaves the opening out and reports it
        return None
    return outline if isinstance(outline, _Circle) else None


def _outline_of(
    segments: list, area: ArbitraryProfileDef | None
) -> list[tuple[float, ...]] | _Circle | ArbitraryProfileDef:
    """The simplest that states the outline of these lines and arcs; ``area`` is the profile it is of, if there is one"""
    simple = _circle_of_arcs(segments) or _filleted_corner_points(segments) or _straight_corners(segments)
    return simple or area or ArbitraryProfileDef(ProfileType.AREA, IndexedPolyCurve(segments), [])


def _lines_and_arcs(curve: CompositeCurve, kind: str) -> list[Edge | ArcLine] | None:
    """The segments of a closed composite curve, each starting where the one before it ends; None when it is not
    closed, or has any that is no line or circular arc. Raises :class:`_NotRead` for a circle without a radius."""
    pieces: list[list[tuple]] = []  # the ends of a line, or the ends of an arc with its middle between them
    for segment in curve.segments:
        parent = getattr(segment, "parent_curve", None)
        circle = parent.basis_curve if isinstance(parent, TrimmedCurve) else parent
        if isinstance(circle, Circle):
            _positive(circle.radius, kind)
        if isinstance(parent, PolyLine):
            points = [_xy(p) for p in parent.points]
            some = [list(ends) for ends in zip(points[:-1], points[1:])]
        elif isinstance(parent, TrimmedCurve) and isinstance(parent.basis_curve, Line):
            some = [[_on_line(parent.basis_curve, t) for t in (parent.trim1, parent.trim2)]]
        elif isinstance(parent, TrimmedCurve) and isinstance(parent.basis_curve, Circle):
            some = _arcs(parent)
        elif isinstance(parent, Circle) and len(curve.segments) == 1:
            x, y = _xy(parent.position.location)
            r = float(parent.radius)
            some = [[(x + r, y), (x, y + r), (x - r, y)], [(x - r, y), (x, y - r), (x + r, y)]]
        else:
            return None
        pieces.extend(some if segment.same_sense else [piece[::-1] for piece in reversed(some)])
    if not pieces:
        return None
    everywhere = np.array([p for piece in pieces for p in piece])
    gap = 1e-5 * float(np.ptp(everywhere, axis=0).max())
    for i, piece in enumerate(pieces):
        end = pieces[i - 1][-1]
        if np.linalg.norm(np.subtract(piece[0], end)) > gap:
            return None
        piece[0] = end
    return [Edge(*piece) if len(piece) == 2 else ArcLine(*piece) for piece in pieces]


def _xy(p) -> tuple[float, float]:
    return float(p[0]), float(p[1])


def _on_line(line: Line, trim) -> tuple[float, float]:
    if not isinstance(trim, float):
        return _xy(trim)
    (x, y), (dx, dy) = _xy(line.pnt), _xy(line.dir)
    return x + trim * dx, y + trim * dy


def _arcs(arc: TrimmedCurve) -> list[list[tuple[float, float]]]:
    """The start, middle and end of a trimmed circle; of either half of one that goes all the way round"""
    centre, radius = np.array(_xy(arc.basis_curve.position.location)), float(arc.basis_curve.radius)
    x = np.array(_xy(arc.basis_curve.position.ref_direction))
    x = x / np.linalg.norm(x)
    y = np.array((-x[1], x[0]))

    def angle(trim) -> float:
        if isinstance(trim, float):
            return trim
        d = np.array(_xy(trim)) - centre
        return float(np.arctan2(d @ y, d @ x))

    def at(a: float) -> tuple[float, float]:
        return _xy(centre + radius * (np.cos(a) * x + np.sin(a) * y))

    start, end = angle(arc.trim1), angle(arc.trim2)
    turn = (end - start if arc.sense_agreement else start - end) % (2.0 * np.pi)
    # A whole turn is stated by two parameters 2 pi apart, of which rounding leaves a little more or less than nothing,
    # or by the same point twice. Two points beside each other are the ends of a short arc.
    points = [np.array(_xy(t)) for t in (arc.trim1, arc.trim2) if not isinstance(t, float)]
    apart = len(points) == 2 and np.linalg.norm(points[1] - points[0]) > 1e-9 * abs(radius)
    if not apart and min(turn, 2.0 * np.pi - turn) < 1e-6:
        turn = 2.0 * np.pi
    halves = 2 if turn > 2.0 * np.pi - 1e-6 else 1
    step = (turn if arc.sense_agreement else -turn) / (2 * halves)
    return [[at(start + (2 * i + j) * step) for j in range(3)] for i in range(halves)]


def _points_in_order(curve, kind: str) -> list[tuple[float, float]]:
    """The points of an IfcIndexedPolyCurve of straight lines as its segments go through them, or as they are listed
    where it has no segments"""
    listed = [_xy(p) for p in curve.Points.CoordList]
    if not curve.Segments:
        return listed
    points = []
    for segment in curve.Segments:
        part = [listed[i - 1] for i in segment.wrappedValue]
        if points and not np.allclose(points[-1], part[0]):
            raise _NotRead(f"profile {kind} of segments that do not follow each other", kind)
        points.extend(part[1:] if points else part)
    return points


def _positive(radius, kind: str) -> float:
    if radius <= 0.0:
        raise _NotRead(f"{kind} without a Radius", kind)
    return float(radius)


def _polygon(pts: list[tuple[float, ...]], kind: str) -> list[tuple[float, ...]] | _Circle:
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    if len(pts) < 3:
        raise _NotRead(f"{kind} of {len(pts)} points", kind)
    return _circle(pts) or pts


def _straight_corners(segments) -> list[tuple[float, ...]] | None:
    if any(isinstance(s, ArcLine) for s in segments):
        return None
    return [(float(s.start[0]), float(s.start[1])) for s in segments]


def _circle_of_arcs(segments) -> _Circle | None:
    """The circle that arcs alone go once round, else None."""
    if not segments or not all(isinstance(s, ArcLine) for s in segments):
        return None
    turned, circles = 0.0, []
    for arc in segments:
        s, m, e = (np.asarray(p, dtype=float)[:2] for p in arc)
        a, b = m - s, e - s
        cross = 2.0 * float(a[0] * b[1] - a[1] * b[0])
        if cross == 0.0:
            return None
        centre = s + np.array([b[1] * (a @ a) - a[1] * (b @ b), a[0] * (b @ b) - b[0] * (a @ a)]) / cross
        circles.append((*centre, np.linalg.norm(s - centre)))
        # The angle at the middle point is half of what the arc leaves of the whole turn
        u, v = s - m, e - m
        inside = np.arctan2(abs(u[0] * v[1] - u[1] * v[0]), u @ v)
        turned += np.sign(cross) * 2.0 * (np.pi - inside)
    x, y, radius = np.mean(circles, axis=0)
    if np.ptp(circles, axis=0).max() > 1e-6 * radius or abs(abs(turned) - 2.0 * np.pi) > 1e-6:
        return None
    return _Circle((float(x), float(y)), float(radius))


def _circle(pts: list[tuple[float, ...]]) -> _Circle | None:
    """The circle of a polygon of 16 or more points evenly round it, else None: also for one with a rounded corner,
    which is no such polygon. The writer once drew a cylinder's cut as such a polygon."""
    if len(pts) < 16 or any(len(p) > 2 for p in pts):
        return None
    a = np.asarray(pts, dtype=float)
    c = a.mean(axis=0)
    r = np.linalg.norm(a - c, axis=1)
    if r.mean() <= 0 or np.ptp(r) > 1e-6 * max(1.0, r.mean()):
        return None
    chords = np.linalg.norm(np.roll(a, -1, axis=0) - a, axis=1)
    if np.ptp(chords) > 1e-3 * chords.mean():
        return None
    return _Circle((float(c[0]), float(c[1])), float(r.mean()))


def _axis2_matrix_2d(pos) -> np.ndarray:
    m = np.eye(3)
    if pos is None:
        return m
    loc = np.asarray(pos.Location.Coordinates, dtype=float)
    x = (
        np.asarray(pos.RefDirection.DirectionRatios, dtype=float)
        if getattr(pos, "RefDirection", None)
        else np.array([1.0, 0.0])
    )
    x = x / np.linalg.norm(x)
    m[:2, 0], m[:2, 1], m[:2, 2] = x, np.array([-x[1], x[0]]), loc
    return m


def _loss(product, opening, kind: str, why) -> None:
    """Say that ``product`` is without the cut of ``opening``: in the log, and to whoever collects what a conversion
    leaves out. ``kind`` is the entity that was not read."""
    element = product.Name or product.GlobalId
    name = (opening.Name or opening.GlobalId) if opening is not None else ""
    logger.warning(f'opening "{name}" of "{element}": {why}; left out')
    if conversion_report.is_collecting():
        conversion_report.current().omitted(
            "ifc reader", kind, f'opening "{name}" of "{element}"', f"the element is without this opening: {why}"
        )


class _NotRead(Exception):
    """Why an opening has no primitive that stands for it. ``kind``: the entity that is the reason."""

    def __init__(self, why: str, kind: str = "IfcOpeningElement"):
        super().__init__(why)
        self.kind = kind


class _Frame:
    """The 4x4 matrix ``m`` from the coordinates of an opening's solid to those the host's body is stated in: a rotation
    and a translation, one scale (the length unit, and that of a mapped body), and a mirror image where the body itself
    is a mirrored one."""

    def __init__(self, m: np.ndarray):
        from ada.cadit.ifc.plan.places import axis_scales, is_left_handed

        scales = axis_scales(m)
        if np.ptp(scales) > 1e-6 * scales.max():
            raise _NotRead("the body of its element is scaled unequally")
        self.m = m
        self.scale = float(scales.mean())
        self.mirrored = is_left_handed(m)

    def raised(self, z: float) -> _Frame:
        return _Frame(self.m @ np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, z], [0, 0, 0, 1]], dtype=float))

    def point(self, x: float, y: float, z: float) -> tuple[float, ...]:
        return tuple(float(c) for c in self.m[:3, :3] @ (x, y, z) + self.m[:3, 3])

    def axis(self, i: int) -> tuple[float, ...]:
        v = self.m[:3, i]
        return tuple(float(c) for c in v / np.linalg.norm(v))

    def corners(self, pts: list[tuple]) -> list[tuple]:
        """The corners of a profile in the right-handed plane of the axes x and z"""
        k = self.scale
        if self.mirrored:
            return [(x * k, -y * k, *(r * k for r in radius)) for x, y, *radius in reversed(pts)]
        return [tuple(v * k for v in p) for p in pts]

    def rigid(self) -> np.ndarray:
        m = self.m.copy()
        m[:3, :3] /= self.scale
        return m


def _read_opening(opening, m: np.ndarray, units):
    """The primitive of one opening, in the frame of its host, to which ``m`` takes the coordinates of the opening.
    Raises :class:`_NotRead` for a body no primitive stands for."""
    from ada import Placement, PrimBox, PrimCyl, PrimExtrude, Shape
    from ada.geom import Geometry
    from ada.geom.rigid import move_geometry
    from ada.geom.scaling import scale_geometry

    name = opening.Name or opening.GlobalId
    representations = opening.Representation.Representations
    body = [r for r in representations if r.RepresentationIdentifier == "Body"] or representations
    items = [i for r in body for i in r.Items]
    if len(items) != 1:
        raise _NotRead(f"it has {len(items)} body items")
    item = items[0]
    flat = [k for k in ("Depth", "Height", "Radius", "XLength", "YLength", "ZLength") if getattr(item, k, 1.0) <= 0.0]
    if flat:
        # no kernel builds it, and the element would fail with it
        raise _NotRead(f"{item.is_a()} without a {flat[0]}", item.is_a())
    position = getattr(item, "Position", None)
    frame = _Frame(m if position is None else m @ rigid_axis2placement(position))

    if item.is_a() == "IfcExtrudedAreaSolid":
        depth = float(item.Depth)
        profile = item.SweptArea
        direction = np.asarray(item.ExtrudedDirection.DirectionRatios, dtype=float)
        direction = direction / np.linalg.norm(direction)
        if not np.allclose(np.abs(direction), (0.0, 0.0, 1.0), atol=1e-9):
            raise _NotRead("an extrusion not along its profile normal", item.is_a())
        if direction[2] < 0.0:
            frame = frame.raised(-depth)
        outline = _profile_outline(profile)
        if isinstance(outline, _Circle):
            (x, y), radius = outline.centre, outline.radius
            ends = frame.point(x, y, 0.0), frame.point(x, y, depth)
            return PrimCyl(name, *ends, radius * frame.scale, units=units)
        if isinstance(outline, list):
            return PrimExtrude(
                name,
                frame.corners(outline),
                depth * frame.scale,
                normal=frame.axis(2),
                origin=frame.point(0.0, 0.0, 0.0),
                xdir=frame.axis(0),
                units=units,
            )
        # Arcs that round no corner: no corner points state them, so the cut is the solid itself
        z = Direction(0, 0, 1)
        solid = ExtrudedAreaSolid(outline, Axis2Placement3D(Point(0, 0, 0), z, Direction(1, 0, 0)), depth, z)
        solid = scale_geometry(Geometry(opening.GlobalId, solid), frame.scale)
        return Shape(name, geom=move_geometry(solid, frame.rigid()), units=units)
    if item.is_a("IfcRightCircularCylinder"):
        ends = frame.point(0.0, 0.0, 0.0), frame.point(0.0, 0.0, float(item.Height))
        return PrimCyl(name, *ends, float(item.Radius) * frame.scale, units=units)
    if item.is_a("IfcBlock"):
        x, y, z = (float(v) * frame.scale for v in (item.XLength, item.YLength, item.ZLength))
        y0, y1 = (-y, 0.0) if frame.mirrored else (0.0, y)
        place = Placement(origin=frame.point(0.0, 0.0, 0.0), xdir=frame.axis(0), zdir=frame.axis(2))
        return PrimBox(name, (0.0, y0, 0.0), (x, y1, z), placement=place, units=units)
    raise _NotRead(f"body {item.is_a()} not read", item.is_a())


def openings_are_read(product) -> bool:
    """Whether each opening of ``product`` has a primitive that stands for it, so that none is left out"""
    try:
        for rel in product.HasOpenings:
            _read_opening(rel.RelatedOpeningElement, np.eye(4), "m")
    except Exception:  # noqa: BLE001 - whatever it is, attach_openings leaves that opening out and reports it
        return False
    return True


def _to_body_of(obj) -> np.ndarray:
    """The 4x4 matrix from the world to the coordinates the body of ``obj`` is stated in, both in the model's unit.

    What is added to an object as a boolean is in the frame of the object, not in the world: its own placement, and the
    transform of a mapped body, carry the cut along with the body."""
    from ada import Shape
    from ada.cadit.ifc.plan.places import body_transforms

    m = obj.world_matrix()
    m = np.eye(4) if m is None else np.asarray(m, dtype=float)
    transforms = body_transforms(obj) if isinstance(obj, Shape) else None
    if transforms:
        if len(transforms) > 1:
            raise _NotRead("the body of its element is in several places", "IfcMappedItem")
        m = m @ transforms[0]
    return m


def _relative(frame: np.ndarray, m: np.ndarray) -> np.ndarray:
    """``inv(frame) @ m``. The two places are subtracted first, so that nothing is lost far from the origin."""
    back = np.linalg.inv(frame[:3, :3])
    out = np.eye(4)
    out[:3, :3] = back @ m[:3, :3]
    out[:3, 3] = back @ (m[:3, 3] - frame[:3, 3])
    return out


def attach_openings(product, obj, ifc_store: IfcStore) -> None:
    """Give ``obj`` (read from ``product``) the booleans its openings were written from. An opening that cannot be read
    is left out and reported: the element is read without that cut."""
    if obj is None or not hasattr(obj, "add_boolean") or not getattr(product, "HasOpenings", None):
        return
    if product.id() in ifc_store.cut_bodies:
        return  # its openings are cut out of its body
    import ifcopenshell.util.unit as uu

    from ada.base.units import Units

    scale = float(uu.calculate_unit_scale(ifc_store.f))  # file length unit -> metres
    units = getattr(getattr(ifc_store, "assembly", None), "units", Units.M)
    if units == Units.MM:
        scale *= 1000.0
    body = None  # the same for all openings of the element
    for rel in product.HasOpenings:
        opening = rel.RelatedOpeningElement
        try:
            body = _to_body_of(obj) if body is None else body
            world = np.diag([scale, scale, scale, 1.0]) @ get_local_placement(opening.ObjectPlacement)
            obj.add_boolean(_read_opening(opening, _relative(body, world), units))
        except Exception as why:  # noqa: BLE001 - one bad opening does not lose the element
            kind = why.kind if isinstance(why, _NotRead) else "IfcOpeningElement"
            why = why if isinstance(why, _NotRead) else f"could not be read ({why})"
            _loss(product, opening, kind, why)
