"""An element's IfcOpeningElements (``HasOpenings`` / ``IfcRelVoidsElement``) back as its booleans.

The writer (``write_openings``) turns each DIFFERENCE boolean of a plate, beam or wall into an
IfcOpeningElement carrying the cut's own parametric solid; reading it back skipped them, so a plate
read from IFC came back without its holes. Here each opening whose body is one parametric solid
becomes the primitive it was written from, in world coordinates:

- ``IfcExtrudedAreaSolid`` of a closed profile (a polyline / indexed poly curve) -> ``PrimExtrude``
  (a rectangle profile -> the same, as its four corners, rounded where it is);
- ``IfcRightCircularCylinder`` -> ``PrimCyl``;
- ``IfcBlock`` -> ``PrimBox``.

Any other body is left out and logged: the element is read, without that cut.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada.cadit.ifc.read.geom.curves import indexed_poly_curve
from ada.cadit.ifc.read.geom.placement import get_local_placement, rigid_axis2placement
from ada.cadit.ifc.read.read_beam_section import _filleted_corner_points
from ada.config import logger

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


def _profile_points(profile) -> list[tuple[float, ...]] | None:
    """A closed profile's corner points (profile frame, file units), with a radius where a corner is rounded, or
    None: also for one with a void, as the cut leaves standing what is in it."""
    if profile.is_a("IfcRectangleHollowProfileDef") or profile.is_a("IfcArbitraryProfileDefWithVoids"):
        return None
    if profile.is_a("IfcRectangleProfileDef"):
        hx, hy = float(profile.XDim) / 2, float(profile.YDim) / 2
        pts = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
        m = _axis2_matrix_2d(getattr(profile, "Position", None))
        radius = float(getattr(profile, "RoundingRadius", None) or 0.0)  # of an IfcRoundedRectangleProfileDef
        rounded = (min(radius, hx, hy),) if radius > 0.0 else ()
        return [(*map(float, (m @ np.array([x, y, 1.0]))[:2]), *rounded) for x, y in pts]
    if not profile.is_a("IfcArbitraryClosedProfileDef"):
        return None
    curve = profile.OuterCurve
    if curve.is_a("IfcPolyline"):
        pts = [tuple(float(c) for c in p.Coordinates[:2]) for p in curve.Points]
    elif curve.is_a("IfcIndexedPolyCurve"):
        if any(seg.is_a("IfcArcIndex") for seg in curve.Segments or ()):
            rounded = _filleted_corner_points(indexed_poly_curve(curve).segments)
            if rounded is not None:
                return rounded
            logger.warning(f"{profile.is_a()} #{profile.id()}: an arc of an opening is cut as straight lines")
        pts = [tuple(float(c) for c in p[:2]) for p in curve.Points.CoordList]
    else:
        return None
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    return pts if len(pts) >= 3 else None


def _circle(pts: list[tuple[float, ...]]) -> tuple[tuple[float, float], float] | None:
    """``(centre, radius)`` of a polygon of 16 or more points evenly round one circle, else None: also for one with a
    rounded corner, which is no such polygon."""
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
    return (float(c[0]), float(c[1])), float(r.mean())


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


def read_openings(product, ifc_store: IfcStore, scale: float) -> list:
    """The primitives of ``product``'s openings, world coordinates times ``scale`` (file units to the
    model's). An opening that cannot be read is left out, with a warning: the element is read without that cut."""
    out = []
    for rel in getattr(product, "HasOpenings", None) or []:
        opening = rel.RelatedOpeningElement
        name = f"#{rel.id()}"
        try:
            name = opening.Name or opening.GlobalId
            out.append(_read_opening(opening, name, scale))
        except _NotRead as why:
            logger.warning(f'opening "{name}" of "{product.Name}": {why}; left out')
        except Exception as e:  # noqa: BLE001 - one bad opening does not lose the element
            logger.warning(f'opening "{name}" of "{product.Name}" could not be read ({e}); left out')
    return out


class _NotRead(Exception):
    """Why an opening has no primitive that stands for it."""


def _read_opening(opening, name: str, scale: float):
    """The primitive of one opening. Raises :class:`_NotRead` for a body no primitive stands for."""
    from ada import Placement, PrimBox, PrimCyl, PrimExtrude

    obj = get_local_placement(opening.ObjectPlacement)
    items = [i for r in opening.Representation.Representations for i in r.Items]
    if len(items) != 1:
        raise _NotRead(f"it has {len(items)} body items")
    item = items[0]
    flat = [k for k in ("Depth", "Height", "Radius", "XLength", "YLength", "ZLength") if getattr(item, k, 1.0) <= 0.0]
    if flat:
        raise _NotRead(f"{item.is_a()} without a {flat[0]}")  # no kernel builds it, and the element would fail with it
    position = getattr(item, "Position", None)
    m = obj if position is None else obj @ rigid_axis2placement(position)

    def w(p):
        return tuple((m @ np.append(np.asarray(p, dtype=float), 1.0))[:3] * scale)

    def d(v):
        v = m[:3, :3] @ np.asarray(v, dtype=float)
        return tuple(v / np.linalg.norm(v))

    if item.is_a("IfcExtrudedAreaSolid"):
        pts = _profile_points(item.SweptArea)
        if pts is None:
            raise _NotRead(f"profile {item.SweptArea.is_a()} not read")
        ext = np.asarray(item.ExtrudedDirection.DirectionRatios, dtype=float)
        if not np.allclose(ext / np.linalg.norm(ext), (0.0, 0.0, 1.0), atol=1e-9):
            raise _NotRead("an extrusion not along its profile normal")
        circle = _circle(pts)
        if circle is not None:
            # the writer draws a cylinder's cut as an extruded polygon circle: read it back as one
            (cx, cy), rad = circle
            return PrimCyl(name, w((cx, cy, 0.0)), w((cx, cy, float(item.Depth))), rad * scale)
        return PrimExtrude(
            name,
            [tuple(v * scale for v in p) for p in pts],
            float(item.Depth) * scale,
            normal=d((0.0, 0.0, 1.0)),
            origin=w((0.0, 0.0, 0.0)),
            xdir=d((1.0, 0.0, 0.0)),
        )
    if item.is_a("IfcRightCircularCylinder"):
        return PrimCyl(name, w((0.0, 0.0, 0.0)), w((0.0, 0.0, float(item.Height))), float(item.Radius) * scale)
    if item.is_a("IfcBlock"):
        size = tuple(float(v) * scale for v in (item.XLength, item.YLength, item.ZLength))
        place = Placement(origin=w((0.0, 0.0, 0.0)), xdir=d((1, 0, 0)), zdir=d((0, 0, 1)))
        return PrimBox(name, (0.0, 0.0, 0.0), size, placement=place)
    raise _NotRead(f"body {item.is_a()} not read")


def attach_openings(product, obj, ifc_store: IfcStore) -> None:
    """Give ``obj`` (read from ``product``) the booleans its openings were written from."""
    if obj is None or not hasattr(obj, "add_boolean") or not getattr(product, "HasOpenings", None):
        return
    import ifcopenshell.util.unit as uu

    from ada.base.units import Units

    scale = float(uu.calculate_unit_scale(ifc_store.f))  # file length unit -> metres
    units = getattr(getattr(ifc_store, "assembly", None), "units", Units.M)
    if units == Units.MM:
        scale *= 1000.0
    for prim in read_openings(product, ifc_store, scale):
        try:
            obj.add_boolean(prim)
        except Exception as e:  # noqa: BLE001 - one bad cut does not lose the element
            logger.warning(f'opening "{prim.name}" could not be added to "{obj.name}" ({e})')
