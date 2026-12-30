from __future__ import annotations

import math
from typing import TYPE_CHECKING

import numpy as np

from ada import Wall
from ada.config import logger
from ada.geom.curves import Line, TrimmedCurve

from .exceptions import NoIfcAxesAttachedError, NotStatedByWallError
from .geom.curves import get_curve
from .geom.geom_reader import get_product_definitions
from .geom.placement import (
    get_local_placement,
    placement_from_ifc_4x4,
    rigid_axis2placement,
)
from .read_materials import read_material
from .read_openings import _NotRead, _profile_outline
from .reader_utils import get_axis_polyline_points_from_product, get_ifc_property_sets

if TYPE_CHECKING:
    from ada import Shape
    from ada.cadit.ifc.store import IfcStore

#: How far a corner of the wall may be from that of the body, as a part of the size of the outline
_SAME = 1e-6
_XY = tuple[float, float]


def import_ifc_wall(ifc_elem, name, ifc_store: IfcStore) -> Wall:
    """The Wall of an IfcWall: by the properties ``write_ifc_wall`` attaches, or else by its body.

    Without those properties, thickness, offset, height and ends are what the body says, and the outline of the Wall is
    compared with that of the body. Raises :class:`NoIfcAxesAttachedError` for a wall without an axis, which no
    direction can be told of, and :class:`NotStatedByWallError` for a body that no Wall states exactly."""
    props = get_ifc_property_sets(ifc_elem).get("Properties", {})
    if props.get("thickness") is not None and props.get("offset") is not None:
        return _wall_by_properties(ifc_elem, name, ifc_store, float(props["thickness"]), float(props["offset"]))
    return _wall_by_body(ifc_elem, name, ifc_store)


def set_wall_material(shape: Shape, ifc_elem, ifc_store: IfcStore) -> None:
    """Give the shape of an IfcWall the material of the file, also that of its type. A shape has one: of several, such
    as those of layers, it is the first, as in the native reader."""
    from ifcopenshell.util.element import get_materials

    materials = [m for m in get_materials(ifc_elem) if m is not None]
    if not materials:
        return
    shape.material = read_material(materials[0], ifc_store)
    if others := sorted({m.Name for m in materials} - {materials[0].Name}):
        logger.info(f'wall "{shape.name}" has the material "{materials[0].Name}", the first of several; not {others}')


def _wall_by_properties(ifc_elem, name, ifc_store: IfcStore, thickness: float, offset: float) -> Wall:
    """The Wall ``write_ifc_wall`` wrote: points of the Axis polyline, height of the extrusion"""
    points = [tuple(p) for p in get_axis_polyline_points_from_product(ifc_elem)]
    if len(points) < 2:
        raise NoIfcAxesAttachedError(f"IfcWall {name} has no usable Axis polyline")

    height = None
    for body in get_product_definitions(ifc_elem):
        depth = getattr(body, "depth", None)
        if depth is not None:
            height = float(depth)
            break
    if height is None:
        raise NoIfcAxesAttachedError(f"IfcWall {name} has no extruded body to read the height from")
    return _wall(ifc_elem, name, ifc_store, points, height, thickness, offset)


def _wall(ifc_elem, name, ifc_store: IfcStore, points, height, thickness, offset, base: float = 0.0) -> Wall:
    # The whole chain, with the storey the wall stands in: the parts read from a file have no placement of their own
    place = get_local_placement(ifc_elem.ObjectPlacement)
    if base:
        place = place @ np.array([[1, 0, 0, 0], [0, 1, 0, 0], [0, 0, 1, base], [0, 0, 0, 1]], dtype=float)
    return Wall(
        name,
        points,
        height=height,
        thickness=thickness,
        offset=offset,
        placement=placement_from_ifc_4x4(place),
        guid=ifc_elem.GlobalId,
        units=ifc_store.assembly.units,
    )


def _wall_by_body(ifc_elem, name, ifc_store: IfcStore) -> Wall:
    axis = _axis_points(ifc_elem)
    outline, base, height = _upright_extrusion(ifc_elem)
    tol = _SAME * max(max(c) - min(c) for c in zip(*outline))
    axis, outline = _without_straight_corners(axis, tol, closed=False), _without_straight_corners(outline, tol)
    if len(axis) < 2:
        raise NotStatedByWallError("its axis has no length")
    if len(outline) != 2 * len(axis):
        raise NotStatedByWallError(f"an outline of {len(outline)} corners on an axis of {len(axis)} points")

    for points, thickness, offset in _by_ends(axis, outline, tol):
        wall = _wall(ifc_elem, name, ifc_store, points, height, thickness, offset, base)
        if _same_outline([(float(p[0]), float(p[1])) for p in wall.extrusion_area()], outline, tol):
            if max(math.dist(points[0], axis[0]), math.dist(points[-1], axis[-1])) > tol:
                logger.info(f'wall "{name}" ends where its body does, not its axis')
            return wall
    raise NotStatedByWallError("its outline is not the axis with one thickness and square ends")


def _axis_points(ifc_elem) -> list[_XY]:
    """The points of the straight lines the axis of a wall consists of, in the plane it stands on"""
    representations = ifc_elem.Representation.Representations
    items = [i for r in representations if r.RepresentationIdentifier == "Axis" for i in r.Items]
    if not items:
        raise NoIfcAxesAttachedError("it has no axis")
    if len(items) > 1:
        raise NotStatedByWallError(f"an axis of {len(items)} items")
    pieces = _lines_of(items[0])
    points = [p for piece in pieces for p in piece]
    if not points:
        raise NotStatedByWallError("an axis of no points")
    heights = [p[2] for p in points]
    if max(heights) > min(heights):
        raise NotStatedByWallError("an axis that is not level")
    tol = _SAME * math.dist([min(c) for c in zip(*points)], [max(c) for c in zip(*points)])
    if any(math.dist(end[-1], start[0]) > tol for end, start in zip(pieces, pieces[1:])):
        raise NotStatedByWallError("an axis whose lines are not connected")
    return [(x, y) for x, y, _ in points]


def _lines_of(item) -> list[list[tuple[float, ...]]]:
    """The points of each piece of a curve of straight lines, in space"""
    try:
        if item.is_a("IfcIndexedPolyCurve"):
            listed = item.Points.CoordList or ()
            # Without segments it is the straight lines from each of its points to the next
            runs = [[listed[i - 1] for i in s.wrappedValue] for s in item.Segments or ()] or [listed]
            straight = not any(s.is_a("IfcArcIndex") for s in item.Segments or ())
        elif item.is_a("IfcPolyline"):
            runs, straight = [[p.Coordinates for p in item.Points or ()]], True
        else:
            curve = get_curve(item)
            straight = isinstance(curve, TrimmedCurve) and isinstance(curve.basis_curve, Line)
            runs = [[_on_line(curve.basis_curve, t) for t in (curve.trim1, curve.trim2)]] if straight else []
    except NotImplementedError as why:
        raise NotStatedByWallError(f"its axis: {why}") from None
    if not straight:
        raise NotStatedByWallError(f"an axis that is not of straight lines ({item.is_a()})")
    return [[_in_space(p) for p in run] for run in runs if len(run)]


def _in_space(p) -> tuple[float, float, float]:
    return float(p[0]), float(p[1]), float(p[2]) if len(p) > 2 else 0.0


def _on_line(line: Line, trim):
    """The point where a line is trimmed: by its parameter, or by the point itself"""
    if not isinstance(trim, float):
        return trim
    return [p + trim * d for p, d in zip(_in_space(line.pnt), _in_space(line.dir))]


def _upright_extrusion(ifc_elem) -> tuple[list[_XY], float, float]:
    """The corners, the level of the underside and the height of a body that is one upright extrusion of a polygon, in
    the frame of the wall"""
    representations = ifc_elem.Representation.Representations
    items = [i for r in representations if r.RepresentationIdentifier == "Body" for i in r.Items]
    if len(items) != 1:
        raise NotStatedByWallError(f"a body of {len(items)} items")
    solid = items[0]
    if solid.is_a() != "IfcExtrudedAreaSolid":
        raise NotStatedByWallError(f"its body is an {solid.is_a()}")
    height = float(solid.Depth)
    if height <= 0.0:
        raise NotStatedByWallError("an extrusion without a Depth")
    m = np.eye(4) if solid.Position is None else rigid_axis2placement(solid.Position)
    along = m[:3, :3] @ np.asarray(solid.ExtrudedDirection.DirectionRatios, dtype=float)
    along = along / np.linalg.norm(along)
    if max(np.abs(along[:2]).max(), np.abs(m[:2, 2]).max()) > 1e-9:
        raise NotStatedByWallError("an extrusion that is not upright")
    try:
        outline = _profile_outline(solid.SweptArea)
    except _NotRead as why:
        raise NotStatedByWallError(str(why)) from None
    if not isinstance(outline, list) or any(len(p) != 2 for p in outline):
        raise NotStatedByWallError("an outline that is not of straight lines")
    (xx, xy, _, x0), (yx, yy, _, y0) = m[:2].tolist()
    corners = [(xx * x + xy * y + x0, yx * x + yy * y + y0) for x, y in outline]
    return corners, float(m[2, 3]) - (height if along[2] < 0.0 else 0.0), height


def _without_straight_corners(points: list[_XY], tol: float, closed: bool = True) -> list[_XY]:
    """``points`` without those that are on the straight line through the ones beside them, or repeat one"""
    kept = [points[0]]
    for p in points[1:]:
        if math.dist(p, kept[-1]) > tol:
            kept.append(p)
    if closed and len(kept) > 1 and math.dist(kept[0], kept[-1]) <= tol:
        kept.pop()
    ends = 0 if closed else 1
    i = ends
    while len(kept) > 2 and i < len(kept) - ends:
        (x, y), after = kept[i - 1], kept[(i + 1) % len(kept)]
        length = math.dist((x, y), after)
        if length > tol:
            along, aside = _in_frame((x, y), ((after[0] - x) / length, (after[1] - y) / length), kept[i])
            if 0.0 < along < length and abs(aside) <= tol:
                kept.pop(i)
                continue
        i += 1
    return kept


def _by_ends(axis: list[_XY], outline: list[_XY], tol: float):
    """The points, thickness and offset of each wall along ``axis`` that has two sides of ``outline`` as its ends.

    An end is a side square to the axis: its length is the thickness, and its middle is off the axis by the offset."""
    n = len(axis)
    first, last = _direction(axis[0], axis[1]), _direction(axis[-2], axis[-1])
    sides = list(zip(outline, [*outline[1:], outline[0]]))
    for i, side in enumerate(sides):
        start = _end(axis[0], first, side, tol)
        stop = start and _end(axis[-1], last, sides[(i + n) % (2 * n)], tol)
        if not stop:
            continue
        points = [start[0], *axis[1:-1], stop[0]]
        # Not with its ends the wrong way round
        if _in_frame(points[0], first, points[1])[0] > 0.0 and _in_frame(points[-2], last, points[-1])[0] > 0.0:
            yield points, start[1], start[2]


def _direction(a: _XY, b: _XY) -> _XY:
    length = math.dist(a, b)
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


def _in_frame(origin: _XY, x: _XY, p: _XY) -> _XY:
    """How far ``p`` is from ``origin`` along the unit vector ``x``, and to the left of it"""
    dx, dy = p[0] - origin[0], p[1] - origin[1]
    return dx * x[0] + dy * x[1], dy * x[0] - dx * x[1]


def _end(point: _XY, x: _XY, side: tuple[_XY, _XY], tol: float) -> tuple[_XY, float, float] | None:
    """Where the wall ends, its thickness and its offset, if ``side`` is square to its axis: through ``point`` along
    ``x``"""
    (along_a, left_a), (along_b, left_b) = (_in_frame(point, x, p) for p in side)
    if abs(along_a - along_b) > tol:
        return None
    off = (along_a + along_b) / 2
    if abs(off) > tol:
        point = point[0] + off * x[0], point[1] + off * x[1]
    return point, abs(left_a - left_b), (left_a + left_b) / 2


def _same_outline(made: list[_XY], outline: list[_XY], tol: float) -> bool:
    """Whether two polygons have the same corners in the same order, wherever and whichever way round they start"""
    if len(made) != len(outline):
        return False
    return any(
        all(math.dist(p, q) <= tol for p, q in zip([*way[i:], *way[:i]], outline))
        for way in (made, made[::-1])
        for i in range(len(made))
    )
