"""What an IFC writer writes of an object whose placement in the world is left-handed.

An ``IfcAxis2Placement3D`` is right-handed: it states z and x, and y follows from them. The placement of a mirrored
part or object is therefore written with its y reversed, and what it places -- a body, an axis, a cut -- is written as
its mirror image in the local xz-plane (``ada.geom.mirror``), so that the two together put it where it is. The same for
every such object, so a child of a mirrored part is placed relative to it by the mirror image of its own placement.

An ``IfcMappedItem`` with a mirroring transformation operator would hold the body as it is, but a beam or a plate would
then have no swept solid of its own for a reader to find its profile in, and no half-space could clip it.

Free of ifcopenshell.
"""

from __future__ import annotations

import numpy as np

from ada.geom import Geometry
from ada.geom.mirror import mirror_geometry, mirror_item, mirror_point

__all__ = ["axes_in_parent", "axis_ends", "body_geometry", "cutting_half_space", "is_mirrored", "local_point"]


def is_mirrored(obj) -> bool:
    """Whether the placement of ``obj`` in the world is left-handed."""
    placement = getattr(obj, "placement", None)
    return placement is not None and placement.get_absolute_placement(include_rotations=True).is_mirrored


def body_geometry(obj, keep_profile: bool = False, mirrored: bool | None = None) -> Geometry:
    """The solid of ``obj`` in the system it is written in. ``keep_profile``: see ``mirror_geometry``. ``mirrored``:
    ``is_mirrored(obj)``, where it is known."""
    geometry = obj.solid_geom()
    return mirror_geometry(geometry, keep_profile) if _known(obj, mirrored) else geometry


def cutting_half_space(boolean, obj, mirrored: bool | None = None):
    """The half-space of ``boolean``, a cut of ``obj``, where it is in the system ``obj`` is written in."""
    half_space = boolean.operation(obj).second_operand.geometry
    return mirror_item(half_space) if _known(obj, mirrored) else half_space


def _known(obj, mirrored: bool | None) -> bool:
    return is_mirrored(obj) if mirrored is None else mirrored


def local_point(p, mirrored: bool):
    """A point or a direction of an object in the system the object is written in."""
    return mirror_point(p) if mirrored else p


def axis_ends(beam, geometry, mirrored: bool | None = None) -> tuple:
    """The ends of a straight beam in the system it is written in, in the order its body ``geometry`` is extruded."""
    if not _known(beam, mirrored):
        return beam.n1.p, beam.n2.p
    p1, p2 = mirror_point(beam.n1.p), mirror_point(beam.n2.p)
    if float(np.dot(p2 - p1, geometry.position.axis)) < 0.0:
        return p2, p1
    return p1, p2


def axes_in_parent(placement, parent) -> tuple:
    """Origin, z and x of ``placement`` in the system its ``parent`` is written in."""
    mirrored = parent is not None and is_mirrored(parent)
    return tuple(local_point(v, mirrored) for v in (placement.origin, placement.zdir, placement.xdir))
