from __future__ import annotations

from typing import TYPE_CHECKING

import numpy as np
from ifcopenshell.util.placement import get_local_placement

from ada import ArcSegment, Direction, Node, Pipe, PipeSegElbow, PipeSegStraight, Point

from .geom.placement import axis3d, placement_from_ifc_4x4
from .geom.solids import revolved_solid_area
from .read_beam_section import import_section_from_ifc
from .read_materials import read_material
from .reader_utils import get_associated_material

if TYPE_CHECKING:
    import ifcopenshell

    from ada import Placement, Section
    from ada.cadit.ifc.store import IfcStore

PIPE_SEGMENT_CLASSES = ("IfcPipeSegment", "IfcPipeFitting")

# How far (radians) the profile of a swept body may lean from the plane normal to its sweep. Room for rounded
# coordinates and directions; a body that leans more has slanted ends, which no pipe segment states.
_NORMAL_TOL = 1e-3


def is_pipe_zone(element: ifcopenshell.entity_instance | None) -> bool:
    """Whether ``element`` is an IfcSpatialZone standing for one pipe: it holds pipe segments and nothing else.
    Earlier versions wrote a pipe this way, instead of as an IfcDistributionSystem."""
    if element is None or not element.is_a("IfcSpatialZone"):
        return False
    contained = contained_elements(element)
    return len(contained) > 0 and all(e.is_a() in PIPE_SEGMENT_CLASSES for e in contained)


def contained_elements(spatial: ifcopenshell.entity_instance) -> list[ifcopenshell.entity_instance]:
    return [e for rel in spatial.ContainsElements or [] for e in rel.RelatedElements]


def world_matrix(product: ifcopenshell.entity_instance) -> np.ndarray:
    """The 4x4 from the coordinates of the product's representation to the world."""
    if product.ObjectPlacement is None:
        return np.eye(4)
    return np.asarray(get_local_placement(product.ObjectPlacement), dtype=float)


def common_placement(products: list[ifcopenshell.entity_instance]) -> Placement | None:
    """The placement all the products have, or None when they do not share one."""
    matrices = [world_matrix(p) for p in products]
    if any(not np.allclose(m, matrices[0], rtol=0.0, atol=1e-9) for m in matrices[1:]):
        return None
    return placement_from_ifc_4x4(matrices[0])


def pipe_from_segments(
    name: str, segments: list[PipeSegStraight | PipeSegElbow], units, guid: str = None, placement: Placement = None
) -> Pipe:
    """A Pipe of exactly these segments. ``Pipe.from_segments`` builds new ones from their end points, which loses
    the straights and elbows; the points here are only the two ends, the segments carry the geometry."""
    last = segments[-1]
    points = [segments[0].p1, last.p3 if isinstance(last, PipeSegElbow) else last.p2]
    pipe = Pipe(name, points, segments[0].section, segments[0].material, guid=guid, units=units, place=placement)
    pipe._segments = segments
    for seg in segments:
        seg.parent = pipe
    return pipe


def import_pipe_segment(
    segment: ifcopenshell.entity_instance, name: str, ifc_store: IfcStore, to_world: bool = False
) -> PipeSegStraight | PipeSegElbow:
    """The pipe segment whose body is the one of ``segment``: an extrusion is a straight, a revolution an elbow.

    Everything is read from the body. Its lengths are in the unit of the file and are converted with it, which the
    plain numbers of a property set are not, and a file need not have an "Axis" representation.

    The coordinates are those of the body, in the frame of the product, or in the world with ``to_world``. Raises
    ValueError for a body that is not such a segment."""
    body = _get_body(segment)
    matrix = world_matrix(segment) if to_world else np.eye(4)

    if body.is_a() == "IfcExtrudedAreaSolid":
        ends = _straight_ends(body, matrix)
        arc = None
    elif body.is_a() == "IfcRevolvedAreaSolid":
        ends = None
        arc = _elbow_arc(body, matrix)
    else:
        raise ValueError(f"a body of type {body.is_a()} is neither a straight pipe segment nor an elbow")

    units = ifc_store.assembly.units
    section = _read_section(segment, body.SweptArea, ifc_store)
    material = read_material(get_associated_material(segment), ifc_store)
    props = dict(guid=segment.GlobalId, units=units)

    if arc is None:
        pipe_segment = PipeSegStraight(name, *(Node(p, units=units) for p in ends), section, material, **props)
    else:
        pipe_segment = PipeSegElbow.from_arc_segment(name, arc, section, material, **props)

    pipe_segment.section.parent = pipe_segment
    pipe_segment.material.parent = pipe_segment

    return pipe_segment


def _read_section(
    segment: ifcopenshell.entity_instance, profile: ifcopenshell.entity_instance, ifc_store: IfcStore
) -> Section:
    units = ifc_store.assembly.units
    if profile.ProfileName:
        return import_section_from_ifc(profile, units=units)

    # A section needs a name, and is kept by it: unnamed profiles that differ must not get the same one
    name = segment.Description or "section"
    section = import_section_from_ifc(profile, units=units, default_name=name)
    if not ifc_store.unnamed_sections.setdefault(name, section).equal_props(section):
        section.name = f"{name}_{profile.id()}"
    return section


def _get_body(product: ifcopenshell.entity_instance) -> ifcopenshell.entity_instance:
    representations = product.Representation.Representations
    items = [i for r in representations if r.RepresentationIdentifier in ("Body", None) for i in r.Items]
    if len(items) != 1:
        raise ValueError(f"the body has {len(items)} items, not 1")
    return items[0]


def _profile_centre(profile: ifcopenshell.entity_instance) -> np.ndarray:
    """Where a parametric profile has its centre, in the plane it is swept from. The section read from it does not
    state this ``Position``, so the centreline of the segment has to."""
    position = getattr(profile, "Position", None)
    if position is None:
        return np.zeros(3)
    return np.array([*position.Location.Coordinates[:2], 0.0], dtype=float)


def _straight_ends(body: ifcopenshell.entity_instance, matrix: np.ndarray) -> tuple[Point, Point]:
    rot, origin = _frame(axis3d(body.Position) if body.Position is not None else None)
    direction = _unit(body.ExtrudedDirection.DirectionRatios)
    if np.hypot(direction[0], direction[1]) > _NORMAL_TOL:
        raise ValueError("the extrusion is not normal to its profile")

    p1 = origin + rot @ _profile_centre(body.SweptArea)
    p2 = p1 + rot @ direction * float(body.Depth)
    if np.allclose(p1, p2, rtol=0.0, atol=1e-12):
        raise ValueError("the extrusion has no length")
    return _transform_point(matrix, p1), _transform_point(matrix, p2)


def _elbow_arc(body: ifcopenshell.entity_instance, matrix: np.ndarray) -> ArcSegment:
    """The centreline of a revolved body, from its start (``Position``) about its ``Axis``."""
    from pyquaternion import Quaternion

    # Axis in the frame of the product and angle in degrees, whatever the plane angle unit of the file
    solid = revolved_solid_area(body)
    rot, origin = _frame(solid.position)
    start = origin + rot @ _profile_centre(body.SweptArea)
    axis = _unit(solid.axis.axis)
    location = np.asarray(solid.axis.location, dtype=float)
    centre = location + float((start - location) @ axis) * axis
    arm = start - centre
    radius = float(np.linalg.norm(arm))
    angle = float(solid.angle)
    if angle < 0.0:
        axis, angle = -axis, -angle

    # A bend has a corner, where its two legs meet: a half turn has none, and more than that is not one bend.
    if not 0.01 < angle < 179.9:
        raise ValueError(f"a revolution of {angle:g} degrees is not an elbow")
    if radius < 1e-9:
        raise ValueError("the profile is revolved about its own centre")

    tangent = rot[:, 2]
    along = np.cross(axis, arm / radius)
    if along @ tangent < 0.0:
        tangent = -tangent
    if np.linalg.norm(np.cross(along, tangent)) > _NORMAL_TOL:
        raise ValueError("the revolution is not normal to its profile")

    def turned(vector, degrees):
        return Quaternion(axis=axis, degrees=degrees).rotate(vector)

    half = turned(arm, angle / 2)
    m_rot = matrix[:3, :3]
    return ArcSegment(
        _transform_point(matrix, start),
        _transform_point(matrix, centre + turned(arm, angle)),
        midpoint=_transform_point(matrix, centre + half),
        radius=radius,
        center=_transform_point(matrix, centre),
        intersection=_transform_point(matrix, centre + half / np.cos(np.deg2rad(angle / 2))),
        # From the start to the corner, and from the end to it
        s_normal=Direction(*(m_rot @ tangent)),
        e_normal=Direction(*(m_rot @ -turned(tangent, angle))),
    )


def _frame(position) -> tuple[np.ndarray, np.ndarray]:
    """An Axis2Placement3D as the matrix with its axes as columns, and its origin"""
    if position is None:
        return np.eye(3), np.zeros(3)
    zdir = _unit(position.axis)
    xdir = np.asarray(position.ref_direction, dtype=float)
    xdir = _unit(xdir - (xdir @ zdir) * zdir)
    return np.column_stack([xdir, np.cross(zdir, xdir), zdir]), np.asarray(position.location, dtype=float)


def _unit(vector) -> np.ndarray:
    vector = np.asarray(vector, dtype=float)
    return vector / np.linalg.norm(vector)


def _transform_point(matrix: np.ndarray, point: np.ndarray) -> Point:
    return Point(*(matrix[:3, :3] @ point + matrix[:3, 3]))
