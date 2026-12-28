from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np

from ada.cadit.ifc.plan.places import carried_primitive
from ada.cadit.ifc.utils import create_local_placement, write_elem_property_sets
from ada.cadit.ifc.write.write_shapes import generate_parametric_solid, scale_body
from ada.core.constants import O, X, Z
from ada.core.guid import create_guid
from ada.core.utils import Counter
from ada.geom.mirror import right_handed

if TYPE_CHECKING:
    from ada import Boolean, Shape

pen_counter = Counter(prefix="P")


def _has_guid(f, guid: str) -> bool:
    try:
        return f.by_guid(guid) is not None
    except RuntimeError:
        return False


def _in_part(primitive, part) -> np.ndarray | None:
    """The placement of a primitive in the placement of ``part``, both as they are written; None for the identity."""
    here, there = (
        np.eye(4) if m is None else right_handed(m)
        for m in (
            primitive.world_matrix(),
            part.placement.get_absolute_placement(include_rotations=True).get_matrix4x4(),
        )
    )
    if np.allclose(here, there):
        return None
    return np.linalg.inv(there) @ here


def generate_ifc_opening(primitive: Boolean | Shape, transform=None):
    """The opening element of a cut. ``transform``: the one of the geometry of the object it cuts that places this body
    of the object (``plan.places``)."""
    from ada import Boolean, Shape

    if primitive.parent is None:
        raise ValueError("This penetration has no parent")
    pen_name = f"{primitive.name}_{next(pen_counter)}"
    a = primitive.get_assembly()
    parent_part = primitive.parent.parent
    f = a.ifc_store.f

    geom_parent = f.by_guid(parent_part.guid)
    owner_history = a.ifc_store.owner_history

    # Create and associate an opening for the window in the wall
    if isinstance(primitive, Boolean):
        prim = primitive.primitive
    elif issubclass(type(primitive), Shape):
        prim = primitive
    else:
        raise NotImplementedError()
    scales = np.ones(3)
    if transform is not None:
        prim, scales = carried_primitive(prim, primitive.parent, transform)
    rel = _in_part(prim, parent_part)
    axes = (O, Z, X) if rel is None else (rel[:3, 3], rel[:3, 2], rel[:3, 0])
    opening_placement = create_local_placement(f, *axes, relative_to=geom_parent.ObjectPlacement)
    opening_shape = generate_parametric_solid(prim, f)
    scale_body(opening_shape, scales, f)

    from ada.cadit.ifc.plan.model import opening_guid

    # The boolean's own GlobalId (the one every IFC writer gives its opening); a fresh one only
    # where the file already holds it (an opening written again on a later sync).
    guid = opening_guid(primitive) if isinstance(primitive, Boolean) else None
    if guid is None or _has_guid(f, guid):
        guid = create_guid()

    opening_element = f.create_entity(
        "IfcOpeningElement",
        GlobalId=guid,
        OwnerHistory=owner_history,
        Name=pen_name,
        Description=pen_name + " (Opening)",
        ObjectPlacement=opening_placement,
        Representation=opening_shape,
    )

    write_elem_property_sets(primitive.metadata, opening_element, f, owner_history)

    return opening_element
