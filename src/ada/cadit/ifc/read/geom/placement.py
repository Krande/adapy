from contextlib import contextmanager
from contextvars import ContextVar

import numpy as np
from ifcopenshell.util.placement import get_axis2placement

from ada import Direction, Point
from ada.api.transforms import Placement
from ada.core.vector_utils import fast_cross
from ada.geom.placement import Axis1Placement, Axis2Placement3D

_PARENT_MATRICES: "ContextVar[dict | None]" = ContextVar("parent_matrices", default=None)


@contextmanager
def shared_parent_placements():
    """While one file is read: keep the world matrix of each parent placement, by its id in the file."""
    token = _PARENT_MATRICES.set({})
    try:
        yield
    finally:
        _PARENT_MATRICES.reset(token)


def rigid_axis2placement(placement) -> np.ndarray:
    """``ifcopenshell.util.placement.get_axis2placement`` with axes that are a rotation.

    In a file ``Axis`` states the z axis exactly, and ``RefDirection`` only the side of it x is on: x is its projection
    onto the plane across z. ifcopenshell takes ``RefDirection`` itself, so directions written with a few decimals
    give a skewed matrix, which a CAD kernel refuses, and an axis along x without a ``RefDirection`` gives NaN.
    """
    if not placement.is_a("IfcAxis2Placement3D") or not placement.Location.is_a("IfcCartesianPoint"):
        return get_axis2placement(placement)
    axis, ref = placement.Axis, placement.RefDirection
    z = np.asarray(axis.DirectionRatios if axis is not None else (0.0, 0.0, 1.0), dtype=float)
    z = z / np.linalg.norm(z)
    x = np.asarray(ref.DirectionRatios if ref is not None else _default_ref_direction(z), dtype=float)
    x = x / np.linalg.norm(x)
    x = x - z * float(x @ z)
    x = x / np.linalg.norm(x)
    m = np.eye(4)
    m[:3, 0], m[:3, 1], m[:3, 2], m[:3, 3] = x, fast_cross(z, x), z, placement.Location.Coordinates
    return m


def get_local_placement(placement) -> np.ndarray:
    """``ifcopenshell.util.placement.get_local_placement`` of rigid axes, with the world matrix of each PARENT
    placement kept inside :func:`shared_parent_placements`: the storey, building and site a product stands in are shared
    by many."""
    if placement is None:
        return np.eye(4)
    rel_to = placement.PlacementRelTo
    if rel_to is None:
        parent = np.eye(4)
    else:
        known = _PARENT_MATRICES.get()
        parent = known.get(rel_to.id()) if known is not None else None
        if parent is None:
            parent = get_local_placement(rel_to)
            if known is not None:
                known[rel_to.id()] = parent
    return np.dot(parent, rigid_axis2placement(placement.RelativePlacement))


def placement_from_ifc_4x4(matrix) -> Placement:
    """Build a Placement from an IFC world transform (``get_local_placement`` / a standard 4x4
    ``IfcObjectPlacement``). Now that ``Placement.from_4x4_matrix`` is self-consistent (row-based,
    ``from_4x4_matrix(M).get_matrix4x4() == M``), this is a plain wrapper — the historic transpose
    workaround is gone. Kept as a named entry point for the IFC readers (and a home for any
    future IFC-specific placement handling)."""
    return Placement.from_4x4_matrix(np.asarray(matrix, dtype=float))


def ifc_direction(ifc_entity) -> Direction:
    return Direction(ifc_entity.DirectionRatios)


def ifc_point(ifc_entity) -> Point:
    return Point(ifc_entity.Coordinates)


def _default_ref_direction(axis: Direction) -> Direction:
    """The RefDirection of an IfcAxis2Placement3D that states none (IfcFirstProjAxis): x, or y for an axis along x.
    The function of the standard tests for +x only, and has no result for -x: y is taken there too."""
    x, y, z = (float(c) for c in axis)
    along_x = np.hypot(y, z) <= 1e-9 * abs(x)
    return Direction(0, 1, 0) if along_x else Direction(1, 0, 0)


def axis3d(ifc_entity) -> Axis2Placement3D:
    axis = ifc_direction(ifc_entity.Axis) if ifc_entity.Axis is not None else Direction(0, 0, 1)
    ref = ifc_entity.RefDirection
    ref_dir = ifc_direction(ref) if ref is not None else _default_ref_direction(axis)
    return Axis2Placement3D(
        location=ifc_point(ifc_entity.Location),
        axis=axis,
        ref_direction=ref_dir,
    )


def axis2d_as_3d(ifc_entity) -> Axis2Placement3D:
    """IfcAxis2Placement2D (Location + optional RefDirection, no Axis) lifted into the z=0 plane,
    so 2D curve placements (alignment line/circle/clothoid parents) reuse the 3D geom types."""
    loc = ifc_entity.Location.Coordinates
    rd = ifc_entity.RefDirection.DirectionRatios if ifc_entity.RefDirection is not None else (1.0, 0.0)
    return Axis2Placement3D(
        location=Point(float(loc[0]), float(loc[1]), 0.0),
        axis=Direction(0, 0, 1),
        ref_direction=Direction(float(rd[0]), float(rd[1]), 0.0),
    )


def axis1placement(ifc_entity) -> Axis1Placement:
    axis = ifc_direction(ifc_entity.Axis) if ifc_entity.Axis is not None else Direction(0, 0, 1)
    return Axis1Placement(
        location=ifc_point(ifc_entity.Location),
        axis=axis,
    )


def axis2placement(ifc_entity) -> Axis2Placement3D:
    axis = ifc_direction(ifc_entity.Axis) if ifc_entity.Axis is not None else Direction(0, 0, 1)
    ref = ifc_entity.RefDirection
    ref_dir = ifc_direction(ref) if ref is not None else _default_ref_direction(axis)
    return Axis2Placement3D(
        location=ifc_point(ifc_entity.Location),
        axis=axis,
        ref_direction=ref_dir,
    )
