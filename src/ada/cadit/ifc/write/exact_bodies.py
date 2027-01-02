"""Round solids as the native IFC writer states them without loss.

adacpp writes the profile of a swept solid in an NGEOM blob as the polygon it samples the edges at: a cylinder, or any
circle or arc in a profile or along a path, comes out with flat faces. Two forms keep them:

- the body keys of a product record (``profile`` / ``extrusion`` / ``revolve`` / ``sweep`` / ``items``, writer records
  >= 4), which a product has in the place of a blob (:func:`exact_body`);
- in a blob, which a solid with cuts has to be: a circle swept along its axis, and a cone, as the rectangle or triangle
  that is turned about that axis (:func:`with_turned_circles`). A full turn of straight edges is written as it is.

:func:`body_form` picks the form of a body. What neither can state is written as the polygon, and the caller is told.

Free of ifcopenshell.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field, replace

import numpy as np

from ada.geom import Geometry
from ada.geom import curves as geo_cu
from ada.geom import solids as geo_so
from ada.geom import surfaces as geo_su
from ada.geom.booleans import BooleanResult

__all__ = ["BodyForm", "body_form", "exact_body", "is_sampled", "reads_as_boolean", "with_turned_circles"]

#: The writer records whose products take an ``items`` entity with typed values, and exact bodies for openings
EXACT_BODY_RECORDS = 4


@dataclass(frozen=True)
class BodyForm:
    """A body as a record states it: a blob, or the ``keys`` of its product record. ``sampled``: with its circles and
    arcs as polygons."""

    blob: bytes = b""
    keys: dict = field(default_factory=dict)
    sampled: bool = False


def body_form(geometry: Geometry, name: str) -> BodyForm:
    """The most exact form of ``geometry`` the installed adacpp writes. A solid with nothing round in it is the blob it
    always was. Raises what the NGEOM encoder raises for a solid it does not know."""
    from ada.cadit.ngeom.serialize import _Encoder

    sampled = is_sampled(geometry)
    if sampled and not geometry.bool_operations:
        keys = exact_body(geometry.geometry)
        if keys is not None:
            return BodyForm(keys=keys)
    if sampled:
        geometry = with_turned_circles(geometry)
        sampled = is_sampled(geometry)
    enc = _Encoder()
    return BodyForm(bytes(enc.finish([(enc.root(geometry), name)])), sampled=sampled)


# --------------------------------------------------------------------------------------------- #
# What a blob loses
# --------------------------------------------------------------------------------------------- #
def is_sampled(solid) -> bool:
    """Whether the blob of ``solid`` (a solid, or a ``Geometry`` with its cuts) is written with a circle, an arc or any
    other curve of it as a polygon, or not at all (a cone)."""
    if isinstance(solid, Geometry):
        return is_sampled(solid.geometry) or any(is_sampled(op.second_operand) for op in solid.bool_operations)
    if isinstance(solid, BooleanResult):
        return is_sampled(solid.first_operand) or is_sampled(solid.second_operand)
    if isinstance(solid, (geo_so.Cylinder, geo_so.Cone, geo_so.SweptDiskSolid)):
        return True
    if isinstance(solid, geo_so.FixedReferenceSweptAreaSolid):
        return _is_round(solid.directrix) or _area_is_round(solid.swept_area)
    return isinstance(solid, (geo_so.ExtrudedAreaSolid, geo_so.RevolvedAreaSolid)) and _area_is_round(solid.swept_area)


def _area_is_round(area) -> bool:
    if isinstance(area, geo_su.ArbitraryProfileDef):
        return any(_is_round(c) for c in _loops(area))
    return isinstance(area, geo_su.CircleProfileDef)


def _is_round(curve) -> bool:
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        return any(type(s) is not geo_cu.Edge for s in curve.segments)
    return not isinstance(curve, (geo_cu.PolyLine, geo_cu.Edge))


def _loops(area) -> list:
    return [area.outer_curve, *(area.inner_curves or [])]


def reads_as_boolean(opening: Geometry) -> bool:
    """Whether adapy's readers make a cut again of an IfcOpeningElement with this solid: a cylinder, a box, or lines and
    arcs without a void extruded along their normal (``read.read_openings``).

    A hole of any other form comes back only out of the body of its host, so that has to keep the cut, also where its
    arcs become polygons by that. True for a form they do not read loses the hole; False costs no more than the arcs."""
    solid = opening.geometry
    if opening.bool_operations:
        return False
    if isinstance(solid, (geo_so.Cylinder, geo_so.Box)):
        return True
    if type(solid) is not geo_so.ExtrudedAreaSolid:
        return False
    x, y, z = (float(c) for c in solid.extruded_direction)
    if math.hypot(x, y) > 1e-9 * abs(z):
        return False
    area = solid.swept_area
    if isinstance(area, geo_su.ArbitraryProfileDef):
        return not area.inner_curves and _has_lines_and_arcs(area.outer_curve) and _is_flat(area.outer_curve)
    return isinstance(area, geo_su.CircleProfileDef)


# --------------------------------------------------------------------------------------------- #
# In a blob
# --------------------------------------------------------------------------------------------- #
def with_turned_circles(solid):
    """``solid`` (a solid, or a ``Geometry`` with its cuts) with every cylinder, tube and cone in it as the same solid
    made by turning a rectangle or a triangle about the axis."""
    if isinstance(solid, Geometry):
        cuts = [replace(op, second_operand=with_turned_circles(op.second_operand)) for op in solid.bool_operations]
        return replace(solid, geometry=with_turned_circles(solid.geometry), bool_operations=cuts)
    if isinstance(solid, BooleanResult):
        first, second = with_turned_circles(solid.first_operand), with_turned_circles(solid.second_operand)
        return replace(solid, first_operand=first, second_operand=second)
    if isinstance(solid, geo_so.Cylinder):
        return _turned(
            solid.position, [(0.0, 0.0), (solid.radius, 0.0), (solid.radius, solid.height), (0.0, solid.height)]
        )
    if isinstance(solid, geo_so.Cone):
        return _turned(solid.position, [(0.0, 0.0), (solid.bottom_radius, 0.0), (0.0, solid.height)])
    if type(solid) is geo_so.ExtrudedAreaSolid:
        ring = _ring(solid.swept_area)
        x, y, z = (float(c) for c in solid.extruded_direction)
        if ring is not None and z > 0.0 and math.hypot(x, y) <= 1e-9 * z:
            centre, outer, inner = ring
            position = replace(solid.position, location=_moved(solid.position, centre))
            return _turned(position, [(inner, 0.0), (outer, 0.0), (outer, solid.depth), (inner, solid.depth)])
    return solid


def _turned(position, corners) -> geo_so.RevolvedAreaSolid:
    """The outline of ``corners`` (distance from the axis, height) turned about the z axis of ``position``"""
    from ada.geom.direction import Direction
    from ada.geom.placement import Axis1Placement, Axis2Placement3D
    from ada.geom.points import Point

    rot = _axes(position)
    points = [Point(float(r), float(h)) for r, h in corners]
    area = geo_su.ArbitraryProfileDef(geo_su.ProfileType.AREA, geo_cu.PolyLine([*points, points[0]]), [])
    plane = Axis2Placement3D(position.location, Direction(*-rot[:, 1]), Direction(*rot[:, 0]))
    return geo_so.RevolvedAreaSolid(area, plane, Axis1Placement(position.location, Direction(*rot[:, 2])), 360.0)


def _ring(area) -> tuple[tuple[float, float], float, float] | None:
    """Centre, radius and inner radius (0: none) of a profile that is one circle or two about one centre"""
    if isinstance(area, geo_su.CircleProfileDef):
        return (0.0, 0.0), float(area.radius), 0.0
    if not isinstance(area, geo_su.ArbitraryProfileDef):
        return None
    loops = _loops(area)
    if len(loops) > 2 or not all(isinstance(c, geo_cu.Circle) and _is_flat(c) for c in loops):
        return None
    (x, y), radius = (float(c) for c in loops[0].position.location[:2]), float(loops[0].radius)
    if len(loops) == 1:
        return (x, y), radius, 0.0
    at = loops[1].position.location
    if math.hypot(float(at[0]) - x, float(at[1]) - y) > 1e-9 * radius:
        return None
    return (x, y), radius, float(loops[1].radius)


# --------------------------------------------------------------------------------------------- #
# As the body keys of a product record
# --------------------------------------------------------------------------------------------- #
def exact_body(solid) -> dict | None:
    """The body keys of a product record that state the round ``solid`` exactly, or None where there are none (or the
    installed adacpp reads none)."""
    from ada.cadit.ifc.native_caps import writer_records_version

    if writer_records_version() < EXACT_BODY_RECORDS:
        return None
    if isinstance(solid, geo_so.Cylinder):
        # A circle swept along its axis: ifcopenshell's geometry engine cannot build an IfcRightCircularCylinder
        profile = {"kind": "circle", "name": None, "radius": float(solid.radius)}
        extrusion = {**_position(solid.position), "direction": (0.0, 0.0, 1.0), "depth": float(solid.height)}
        return {"profile": profile, "extrusion": extrusion}
    if isinstance(solid, geo_so.Cone):  # the same of an IfcRightCircularCone
        return _revolve(with_turned_circles(solid))
    if type(solid) is geo_so.ExtrudedAreaSolid:
        made = _profile(solid.swept_area)
        if made is None:
            return None
        place = {**_position(solid.position), "origin": _v3(_moved(solid.position, made[1]))}
        return {
            "profile": made[0],
            "extrusion": {**place, "direction": _v3(solid.extruded_direction), "depth": float(solid.depth)},
        }
    if isinstance(solid, geo_so.RevolvedAreaSolid):
        return _revolve(solid)
    if isinstance(solid, geo_so.FixedReferenceSweptAreaSolid):
        return _sweep(solid)
    if isinstance(solid, geo_so.SweptDiskSolid):
        return _swept_disk(solid)
    return None


def _v3(v) -> tuple[float, float, float]:
    return float(v[0]), float(v[1]), float(v[2])


def _position(pos) -> dict:
    return {"origin": _v3(pos.location), "axis": _v3(pos.axis), "ref": _v3(pos.ref_direction)}


def _axes(pos) -> np.ndarray:
    """The axes of a placement as the columns of a matrix"""
    z, x = np.asarray(pos.axis, dtype=float), np.asarray(pos.ref_direction, dtype=float)
    z = z / np.linalg.norm(z)
    x = x - z * float(x @ z)
    x = x / np.linalg.norm(x)
    return np.column_stack([x, np.cross(z, x), z])


def _moved(pos, by: tuple[float, float]):
    """The origin of ``pos``, moved ``by`` in its own plane"""
    from ada.geom.points import Point

    if by == (0.0, 0.0):
        return pos.location
    return Point(*(np.asarray(pos.location, dtype=float) + _axes(pos)[:, :2] @ np.asarray(by)))


def _is_flat(curve) -> bool:
    """Whether a profile curve is in the plane z = 0: a profile record has no z, and would drop it without a word"""
    if isinstance(curve, geo_cu.Circle):
        x, y, z = (float(c) for c in curve.position.axis)
        points, upright = [curve.position.location], math.hypot(x, y) <= 1e-9 * abs(z)
    elif isinstance(curve, geo_cu.PolyLine):
        points, upright = curve.points, True
    else:
        points, upright = [p for s in curve.segments for p in (s.start, s.end)], True
    return upright and all(len(p) < 3 or abs(float(p[2])) <= 1e-12 for p in points)


def _profile(area) -> tuple[dict, tuple[float, float]] | None:
    """The record of a profile, and where its origin is: a circle profile has no position of its own"""
    from ada.cadit.ifc.write.native_member_records import _area_record

    ring = _ring(area)
    if ring is not None:
        centre, radius, inner = ring
        record = {"kind": "circle", "name": getattr(area, "profile_name", None), "radius": radius}
        return ({**record, "kind": "circle_hollow", "wall_thickness": radius - inner} if inner else record), centre
    if not isinstance(area, geo_su.ArbitraryProfileDef):
        return None
    loops = _loops(area)
    if not all(_has_lines_and_arcs(c) and _is_flat(c) for c in loops):
        return None
    loops = [_two_arcs(c) if isinstance(c, geo_cu.Circle) else c for c in loops]
    record = _area_record(replace(area, outer_curve=loops[0], inner_curves=loops[1:]))
    return None if record is None else (record, (0.0, 0.0))


def _has_lines_and_arcs(curve) -> bool:
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        return all(isinstance(s, geo_cu.ArcLine) or type(s) is geo_cu.Edge for s in curve.segments)
    return isinstance(curve, (geo_cu.Circle, geo_cu.PolyLine))


def _two_arcs(circle) -> geo_cu.IndexedPolyCurve:
    """A circle of a profile as its two halves: a curve record has no circle"""
    (x, y), r = (float(c) for c in circle.position.location[:2]), float(circle.radius)
    right, top, left, bottom = (x + r, y), (x, y + r), (x - r, y), (x, y - r)
    return geo_cu.IndexedPolyCurve([geo_cu.ArcLine(right, top, left), geo_cu.ArcLine(left, bottom, right)])


def _entity(ifc_class: str, **attributes) -> dict:
    return {"ifc_class": ifc_class, "attributes": attributes}


def _revolve(solid) -> dict | None:
    from ada.cadit.ngeom.serialize import local_revolution_axis

    made = _profile(solid.swept_area)
    if made is None:
        return None
    position = replace(solid.position, location=_moved(solid.position, made[1]))
    at, about = local_revolution_axis(position, solid.axis)
    return {
        "revolve": {
            "profile": made[0],
            "axis": (_v3(at), _v3(about)),
            "angle": math.radians(float(solid.angle)),
            "position": _position(position),
        }
    }


def _sweep(solid) -> dict | None:
    from ada.cadit.ifc.write.native_member_records import sweep_record
    from ada.geom.sweep_frames import placed_profile_to_planar, swept_area_is_planar_2d

    area = solid.swept_area
    if not isinstance(area, geo_su.ArbitraryProfileDef):
        return None
    if solid.precomputed_frames is None and not swept_area_is_planar_2d(area):
        # Placed in space at the start of the path: in its own plane, with the frames that carry that plane
        try:
            flat, *frames = placed_profile_to_planar(area, solid.directrix)
        except NotImplementedError:
            return None
        if _area_is_round(area):  # that outline is sampled: the same plane, with the arcs kept
            flat = _in_plane(area, *(np.asarray(v[0], dtype=float) for v in frames))
            if flat is None:
                return None
        solid = replace(solid, swept_area=flat, precomputed_frames=frames)
    record = sweep_record(solid)
    return None if record is None else {"sweep": record}


def _in_plane(area, origin, ex, ey) -> geo_su.ArbitraryProfileDef | None:
    """A profile of lines and arcs placed in space, in the plane (ex, ey) at ``origin``, counter-clockwise"""

    def flat(p) -> tuple[float, float]:
        d = np.asarray([float(c) for c in p], dtype=float) - origin
        return float(d @ ex), float(d @ ey)

    def loop(curve):
        if not isinstance(curve, geo_cu.IndexedPolyCurve):
            return None
        segments = []
        for s in curve.segments:
            if not isinstance(s, (geo_cu.ArcLine, geo_cu.Edge)):
                return None
            points = (s.start, s.midpoint, s.end) if isinstance(s, geo_cu.ArcLine) else (s.start, s.end)
            segments.append([flat(p) for p in points])
        x, y = np.array([p for s in segments for p in s[:-1]]).T
        if float(x @ np.roll(y, -1) - y @ np.roll(x, -1)) < 0.0:
            segments = [s[::-1] for s in reversed(segments)]
        return geo_cu.IndexedPolyCurve([geo_cu.ArcLine(*s) if len(s) == 3 else geo_cu.Edge(*s) for s in segments])

    loops = [loop(c) for c in _loops(area)]
    if any(c is None for c in loops):
        return None
    return geo_su.ArbitraryProfileDef(area.profile_type, loops[0], loops[1:], area.profile_name)


def _swept_disk(solid) -> dict | None:
    from ada.cadit.ifc.write.native_member_records import _curve3d_record

    if solid.start_param is not None or solid.end_param is not None or solid.fillet_radius:
        return None
    path = _curve3d_record(solid.directrix)
    if path is None:
        return None
    points = _entity("IfcCartesianPointList3D", CoordList=[list(p) for p in path["points"]])
    curve = {"Points": points, "SelfIntersect": False}
    if path["segments"]:
        kinds = {"line": "IfcLineIndex", "arc": "IfcArcIndex"}
        curve["Segments"] = [{"type": kinds[kind], "value": list(index)} for kind, index in path["segments"]]
    attributes = {"Directrix": _entity("IfcIndexedPolyCurve", **curve), "Radius": float(solid.radius)}
    if solid.inner_radius:
        attributes["InnerRadius"] = float(solid.inner_radius)
    return {"items": [{"kind": "entity", "entity": _entity("IfcSweptDiskSolid", **attributes)}]}
