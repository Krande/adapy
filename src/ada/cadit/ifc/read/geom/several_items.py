"""The items of a representation as one body.

IFC states the body of a product as a set of items, and what two of them share is in the body once. One ``Geometry`` is
one body, so several solids are their union: the first, and the others united with it, each as it is stated. Solids
apart from each other stay solids of their own when a CAD backend builds that.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, get_args

import numpy as np

from ada.geom import Geometry
from ada.geom import surfaces as su
from ada.geom.booleans import BooleanOperation, BooleanResult, BoolOpEnum
from ada.geom.solids import SOLID_GEOM_TYPES, AdvancedBrep, FacetedBrep

if TYPE_CHECKING:
    import ifcopenshell

__all__ = ["is_union", "one_body", "solid_operand"]

_FACE_SETS = (su.PolygonalFaceSet, su.TriangulatedFaceSet)


def one_body(items: list[ifcopenshell.entity_instance], geometries: list, ident: int | str) -> Geometry | None:
    """One geometry of all ``geometries``, each read from the one of ``items`` beside it, or None where that would not
    be their body: one of them is no closed solid (a surface, a curve, faces that do not close), or is placed by a
    transform it cannot take on (scales that differ)."""
    if all(isinstance(g, _FACE_SETS) for g in geometries):
        return _one_face_set(geometries, ident)
    solids = []
    for item, geometry in zip(items, geometries, strict=True):
        found = _solids_of(item, geometry, ident)
        if not found:
            return None
        solids += found
    first, *others = solids
    return replace(
        first, bool_operations=[*first.bool_operations, *(BooleanOperation(s, BoolOpEnum.UNION) for s in others)]
    )


def solid_operand(item: ifcopenshell.entity_instance, read) -> Geometry:
    """An operand of a boolean result as a geometry. The reader gives the outer shell of an IfcAdvancedBrep: here it is
    the solid in it, as a cut of faces is not the cut of that."""
    if item.is_a("IfcAdvancedBrep"):
        return _advanced_brep(item, read, item.id())
    return read if isinstance(read, Geometry) else Geometry(item.id(), read)


def is_union(geometry) -> bool:
    """Whether a geometry is a solid that others are united with"""
    return any(op.operator == BoolOpEnum.UNION for op in getattr(geometry, "bool_operations", None) or ())


def _one_face_set(face_sets: list, ident) -> Geometry | None:
    """Closed face sets of one kind as one of them, which stays a mesh: to cut a large one costs far more than to draw
    it. Only where no two are in the same place: there, one could be taken for a cavity of the other, and what they
    share would count twice."""
    from ada.geom.face_sets import says_closed

    from .geom_reader import _merge_face_sets

    if not all(says_closed(g) for g in face_sets) or _boxes_overlap([g.coordinates for g in face_sets]):
        return None
    try:
        return Geometry(ident, _merge_face_sets(face_sets))
    except NotImplementedError:
        return None


def _boxes_overlap(clouds: list) -> bool:
    """Whether the boxes round any two sets of points share more than a side"""
    from ada.cadit.ngeom.faceted import boxes_overlap

    points = [np.array([(float(p[0]), float(p[1]), float(p[2])) for p in cloud]) for cloud in clouds]
    return boxes_overlap(np.array([p.min(axis=0) for p in points]), np.array([p.max(axis=0) for p in points]))


def _solids_of(item, geometry, ident) -> list[Geometry]:
    """The solids an item states, in the coordinates of its representation; none where it states no closed solid."""
    while True:  # to the item that states the solid
        if item.is_a("IfcCsgSolid"):
            item = item.TreeRootExpression
        elif item.is_a("IfcMappedItem") and len(item.MappingSource.MappedRepresentation.Items) == 1:
            item = item.MappingSource.MappedRepresentation.Items[0]
        else:
            break
    if item.is_a("IfcAdvancedBrep"):  # read as its outer shell
        geometry = _advanced_brep(item, geometry, ident)
    elif isinstance(geometry, _FACE_SETS):
        return _solids_of_face_set(geometry, ident)
    wrapped = geometry if isinstance(geometry, Geometry) else Geometry(ident, geometry)
    if isinstance(wrapped.geometry, _FACE_SETS):  # a mapped one
        found = [replace(s, transforms=wrapped.transforms) for s in _solids_of_face_set(wrapped.geometry, ident)]
    else:
        solid = _as_solid(wrapped)
        found = [] if solid is None else [solid]
    placed = [_in_place(s) for s in found]
    return [] if None in placed else placed


def _advanced_brep(item, read, ident) -> Geometry:
    """The solid of an IfcAdvancedBrep, ``read`` as its outer shell, with its cavities cut out of it"""
    from .surfaces import closed_shell

    voids = item.Voids if item.is_a("IfcAdvancedBrepWithVoids") else ()

    wrapped = read if isinstance(read, Geometry) else Geometry(ident, read)
    cavities = [Geometry(ident, AdvancedBrep(closed_shell(v))) for v in voids]
    cuts = [BooleanOperation(c, BoolOpEnum.DIFFERENCE) for c in cavities]
    return replace(wrapped, geometry=AdvancedBrep(wrapped.geometry), bool_operations=[*cuts, *wrapped.bool_operations])


def _solids_of_face_set(face_set, ident) -> list[Geometry]:
    from ada.geom.curves import PolyLoop
    from ada.geom.face_sets import closed_bodies, says_closed
    from ada.geom.points import Point

    if not says_closed(face_set):
        return []
    found = closed_bodies(face_set)
    points = [Point(*p) for p in found.points.tolist()]

    def shell(faces) -> su.ClosedShell:
        return su.ClosedShell(
            [su.Face([su.FaceBound(PolyLoop([points[i] for i in lp]), True) for lp in f]) for f in faces]
        )

    return [
        _with_cavities(Geometry(ident, FacetedBrep(shell(body.shells[0]), [shell(s) for s in body.shells[1:]])))
        for body in found.bodies
    ]


def _with_cavities(geometry: Geometry) -> Geometry:
    """A faceted solid with its cavities cut out of it: not every writer takes the voids of an operand."""
    brep = geometry.geometry
    if not brep.voids:
        return geometry
    cuts = [BooleanOperation(Geometry(geometry.id, FacetedBrep(v)), BoolOpEnum.DIFFERENCE) for v in brep.voids]
    return replace(geometry, geometry=FacetedBrep(brep.outer), bool_operations=[*cuts, *geometry.bool_operations])


def _as_solid(geometry: Geometry) -> Geometry | None:
    """``geometry`` if it is a solid whose shells close: one that does not is drawn as the faces it has, but no solid
    can be united with it."""
    from ada.cadit.ngeom.deserialize import connected_face_set_is_closed

    solid = geometry.geometry
    if isinstance(solid, BooleanResult) or not isinstance(solid, get_args(SOLID_GEOM_TYPES)):
        return None
    if isinstance(solid, (AdvancedBrep, FacetedBrep)):
        shells = [solid.outer, *getattr(solid, "voids", ())]
        if not all(connected_face_set_is_closed(s) for s in shells):
            return None
        if isinstance(solid, FacetedBrep):
            return _with_cavities(geometry)
    return geometry


def _in_place(geometry: Geometry) -> Geometry | None:
    """A solid that a transform places, moved there itself; None where it is in several places or its axes are scaled
    differently."""
    from ada.cadit.ifc.plan.places import axis_scales
    from ada.geom.rigid import move_geometry
    from ada.geom.scaling import scale_geometry

    if not geometry.transforms:
        return geometry
    if len(geometry.transforms) > 1:
        return None
    matrix = np.array(geometry.transforms[0], dtype=float).reshape(4, 4)
    try:
        scales = axis_scales(matrix)
    except ValueError:  # it shears
        return None
    if np.ptp(scales) > 1e-6 * scales.max():
        return None
    scale = float(scales.mean())
    geometry = replace(geometry, transforms=None)
    if abs(scale - 1.0) > 1e-12:
        geometry = scale_geometry(geometry, scale)
        matrix[:3, :3] /= scale
    return move_geometry(geometry, matrix)
