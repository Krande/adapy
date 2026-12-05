"""An element's IfcOpeningElements (``HasOpenings`` / ``IfcRelVoidsElement``) back as its booleans.

The writer (``write_openings``) turns each DIFFERENCE boolean of a plate, beam or wall into an
IfcOpeningElement carrying the cut's own parametric solid; reading it back skipped them, so a plate
read from IFC came back without its holes. Here each opening whose body is one parametric solid
becomes the primitive it was written from, in world coordinates:

- ``IfcExtrudedAreaSolid`` of a closed profile (a polyline / indexed poly curve) -> ``PrimExtrude``
  (a rectangle profile -> the same, as its four corners);
- ``IfcRightCircularCylinder`` -> ``PrimCyl``;
- ``IfcBlock`` -> ``PrimBox``.

Any other body is left out and logged: the element is read, without that cut.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada.config import logger

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


def _axis2_matrix(pos) -> np.ndarray:
    """An IfcAxis2Placement3D as a 4x4 (file units)."""
    m = np.eye(4)
    if pos is None:
        return m
    loc = np.asarray(pos.Location.Coordinates, dtype=float)
    z = np.asarray(pos.Axis.DirectionRatios, dtype=float) if getattr(pos, "Axis", None) else np.array([0.0, 0.0, 1.0])
    x = (
        np.asarray(pos.RefDirection.DirectionRatios, dtype=float)
        if getattr(pos, "RefDirection", None)
        else np.array([1.0, 0.0, 0.0])
    )
    z = z / np.linalg.norm(z)
    x = x - np.dot(x, z) * z
    x = x / np.linalg.norm(x)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, np.cross(z, x), z, loc
    return m


def _profile_points(profile) -> list[tuple[float, float]] | None:
    """A closed profile's corner points (profile frame, file units), or None."""
    if profile.is_a("IfcRectangleProfileDef"):
        hx, hy = float(profile.XDim) / 2, float(profile.YDim) / 2
        pts = [(-hx, -hy), (hx, -hy), (hx, hy), (-hx, hy)]
        m = _axis2_matrix_2d(getattr(profile, "Position", None))
        return [tuple((m @ np.array([x, y, 1.0]))[:2]) for x, y in pts]
    if not profile.is_a("IfcArbitraryClosedProfileDef"):
        return None
    curve = profile.OuterCurve
    if curve.is_a("IfcPolyline"):
        pts = [tuple(float(c) for c in p.Coordinates[:2]) for p in curve.Points]
    elif curve.is_a("IfcIndexedPolyCurve"):
        pts = [tuple(float(c) for c in p[:2]) for p in curve.Points.CoordList]
    else:
        return None
    if len(pts) > 1 and np.allclose(pts[0], pts[-1]):
        pts = pts[:-1]
    return pts if len(pts) >= 3 else None


def _circle(pts: list[tuple[float, float]]) -> tuple[tuple[float, float], float] | None:
    """``(centre, radius)`` of a polygon of 16 or more points evenly round one circle, else None."""
    if len(pts) < 16:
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
    model's)."""
    import ifcopenshell.util.placement as up

    from ada import Placement, PrimBox, PrimCyl, PrimExtrude

    out = []
    for rel in getattr(product, "HasOpenings", None) or []:
        opening = rel.RelatedOpeningElement
        name = opening.Name or opening.GlobalId
        try:
            obj = np.asarray(up.get_local_placement(opening.ObjectPlacement), dtype=float)
            items = [i for r in opening.Representation.Representations for i in r.Items]
        except Exception as e:  # noqa: BLE001 - an opening that cannot be placed is left out, said
            logger.warning(f'opening "{name}" of "{product.Name}" could not be read ({e}); left out')
            continue
        if len(items) != 1:
            logger.warning(f'opening "{name}" of "{product.Name}" has {len(items)} body items; left out')
            continue
        item = items[0]
        m = obj @ _axis2_matrix(getattr(item, "Position", None))

        def w(p, m=m):
            return tuple((m @ np.append(np.asarray(p, dtype=float), 1.0))[:3] * scale)

        def d(v, m=m):
            v = m[:3, :3] @ np.asarray(v, dtype=float)
            return tuple(v / np.linalg.norm(v))

        if item.is_a("IfcExtrudedAreaSolid"):
            pts = _profile_points(item.SweptArea)
            if pts is None:
                logger.warning(f'opening "{name}": profile {item.SweptArea.is_a()} not read; left out')
                continue
            ext = np.asarray(item.ExtrudedDirection.DirectionRatios, dtype=float)
            if not np.allclose(ext / np.linalg.norm(ext), (0.0, 0.0, 1.0), atol=1e-9):
                logger.warning(f'opening "{name}": an extrusion not along its profile normal; left out')
                continue
            circle = _circle(pts)
            if circle is not None:
                # the writer draws a cylinder's cut as an extruded polygon circle: read it back as one
                (cx, cy), rad = circle
                out.append(PrimCyl(name, w((cx, cy, 0.0)), w((cx, cy, float(item.Depth))), rad * scale))
                continue
            out.append(
                PrimExtrude(
                    name,
                    [(x * scale, y * scale) for x, y in pts],
                    float(item.Depth) * scale,
                    normal=d((0.0, 0.0, 1.0)),
                    origin=w((0.0, 0.0, 0.0)),
                    xdir=d((1.0, 0.0, 0.0)),
                )
            )
        elif item.is_a("IfcRightCircularCylinder"):
            h = float(item.Height)
            out.append(PrimCyl(name, w((0.0, 0.0, 0.0)), w((0.0, 0.0, h)), float(item.Radius) * scale))
        elif item.is_a("IfcBlock"):
            lx, ly, lz = (float(item.XLength) * scale, float(item.YLength) * scale, float(item.ZLength) * scale)
            out.append(
                PrimBox(name, (0.0, 0.0, 0.0), (lx, ly, lz),
                        placement=Placement(origin=w((0.0, 0.0, 0.0)), xdir=d((1, 0, 0)), zdir=d((0, 0, 1))))  # fmt: skip
            )
        else:
            logger.warning(f'opening "{name}" of "{product.Name}": body {item.is_a()} not read; left out')
    return out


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
