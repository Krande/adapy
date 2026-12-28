"""Where a shape is whose geometry carries transforms beside its body (``Geometry.transforms``).

The body and what is cut out of it are in the system of the geometry: each transform puts the cut body in the system of
the shape, and the placement of the shape puts that in the world. An IFC writer states the cuts apart from the body (an
opening is a product of its own), so they are carried by the same transforms here.

Free of ifcopenshell.
"""

from __future__ import annotations

import copy

import numpy as np

__all__ = ["axis_scales", "body_transforms", "carried_primitive", "in_one_product", "is_left_handed"]


def body_transforms(shape) -> list[np.ndarray] | None:
    """The 4x4 transforms of the geometry of ``shape``, None when they leave the body where it is."""
    if hasattr(shape, "_shape_store") and shape._pinned_geom is None:
        transforms = shape._shape_store.record(shape._store_index).transforms
    else:
        transforms = getattr(getattr(shape, "geom", None), "transforms", None)
    if not transforms:
        return None
    transforms = [np.asarray(m, dtype=float).reshape(4, 4) for m in transforms]
    return None if all(np.allclose(m, np.eye(4)) for m in transforms) else transforms


def is_left_handed(matrix) -> bool:
    return bool(np.linalg.det(np.asarray(matrix, dtype=float)[:3, :3]) < 0.0)


def axis_scales(matrix) -> np.ndarray:
    """What the 4x4 ``matrix`` scales the three axes by. Raises ValueError for one that shears: no placement and no
    transformation operator states it."""
    linear = np.asarray(matrix, dtype=float)[:3, :3]
    scales = np.linalg.norm(linear, axis=0)
    if not scales.all() or not np.allclose((linear / scales).T @ (linear / scales), np.eye(3), atol=1e-5):
        raise ValueError("the transform that places its body shears it")
    return np.where(np.abs(scales - 1.0) < 1e-5, 1.0, scales)


def in_one_product(shape, transforms: list) -> bool:
    """Whether a shape that is in several places is one product of as many mapped items. Its openings cut all that a
    product has, so with openings each place is a product of its own; and so it is where the one place takes the body
    and the other its mirror image."""
    from ada import BoolHalfSpace

    if len({is_left_handed(m) for m in transforms}) > 1:
        return False
    return len(transforms) == 1 or all(isinstance(b.primitive, BoolHalfSpace) for b in shape.booleans)


def carried_primitive(primitive, host, transform) -> tuple:
    """A primitive that cuts ``host``, where ``transform``, one of those of the body of ``host``, puts it; and what its
    three axes are scaled by, which a placement does not hold. Raises ValueError where the primitive would be sheared.
    """
    from ada import Placement

    system, world = (np.eye(4) if m is None else m for m in (host.world_matrix(), primitive.world_matrix()))
    matrix = system @ np.asarray(transform, dtype=float) @ np.linalg.inv(system) @ world
    scales = axis_scales(matrix)
    axes = matrix[:3, :3] / scales
    carried = copy.copy(primitive)
    # Without a parent: it is a placement in the world
    carried._placement = Placement(matrix[:3, 3], xdir=axes[:, 0], ydir=axes[:, 1], zdir=axes[:, 2])
    return carried, scales
