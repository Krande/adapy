from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

import numpy as np

from ada import Beam, Direction, Point
from ada.api.beams import BeamRevolve
from ada.api.curves import CurveRevolve
from ada.cadit.ifc.read.geom.placement import get_local_placement
from ada.cadit.ifc.utils import plane_angle_scale
from ada.config import logger
from ada.core.vector_utils import calc_yvec, unit_vector
from ada.geom.placement import Axis2Placement3D
from ada.sections.categories import BaseTypes

from .geom.placement import axis3d, placement_from_ifc_4x4
from .geom.solids import revolved_solid_frame
from .read_beam_section import import_section_from_ifc, place_in_profile
from .read_materials import read_material
from .reader_utils import (
    get_associated_material,
    get_beam_body,
    get_ifc_body,
    written_by_adapy,
)
from .section_place import (
    CENTRED,
    HALF_TURN,
    ProfilePlace,
    SectionOnLine,
    beam_line,
    node_line_shift,
    stated_axis,
)

if TYPE_CHECKING:
    from ada.cadit.ifc.store import IfcStore


def import_ifc_beam(ifc_elem, name, ifc_store: IfcStore) -> Beam:
    from .exceptions import NoIfcAxesAttachedError

    mat_ref = get_associated_material(ifc_elem)

    mat_name = mat_ref.Material.Name if hasattr(mat_ref, "Material") else mat_ref.Name
    mat = ifc_store.assembly.get_by_name(mat_name)
    if mat is None:
        mat = read_material(mat_ref, ifc_store)

    # A cut beam's body is its swept solid inside one half-space clip per cut (the writer's
    # `create_ifc_openings`): the member is read from the solid, and the cuts are put back on it.
    body_solid, clips = get_beam_body(ifc_elem)
    if body_solid.is_a("IfcRevolvedAreaSolid"):
        # Before anything that can fail: it is as true of the generic shape the element then becomes
        _warn_where_rotation_is_lost(ifc_elem, name)
    unnamed = None
    if body_solid.is_a("IfcRevolvedAreaSolid") and body_solid.SweptArea.ProfileName is None:
        # A section needs a name: the native writer states it only as the element's description
        unnamed = ifc_elem.Description or "section"
    sec = import_section_from_ifc(body_solid.SweptArea, units=ifc_store.assembly.units, default_name=unnamed)
    if unnamed is not None:
        # Sections are kept by name, and nothing says that profiles with one description are the same
        known = ifc_store.unnamed_sections.setdefault(unnamed, sec)
        if not known.equal_props(sec):
            sec.name = f"{unnamed}_{body_solid.SweptArea.id()}"

    axes = [rep for rep in ifc_elem.Representation.Representations if rep.RepresentationIdentifier == "Axis"]

    if body_solid.is_a("IfcRevolvedAreaSolid"):
        # The body states the whole arc, so the axis is not needed
        axis = axes[0].Items[0] if len(axes) == 1 and len(axes[0].Items) == 1 else None
        beam = import_revolved_beam(ifc_elem, axis, name, sec, mat, ifc_store, body_solid)
        # The beam is in world coordinates, the clips are in the system of the element
        world = _world_matrix(ifc_elem)
        for i, clip in enumerate(clips):
            beam.add_boolean(half_space_from_ifc(clip, f"{name}_cut{i}", world))
        return beam

    if len(axes) != 1:
        raise NoIfcAxesAttachedError("Number of axis objects attached to IfcBeam is not 1")
    if len(axes[0].Items) != 1:
        raise ValueError("Number of items objects attached to axis is not 1")

    axis = axes[0].Items[0]

    # Dispatch on the body solid type — the authoritative discriminator. (The axis curve type
    # is unreliable: a swept beam's axis is an IfcIndexedPolyCurve, not an IfcPolyline.)
    body_type = body_solid.is_a()
    if body_type == "IfcFixedReferenceSweptAreaSolid":
        place = _place_on_path(sec, _place_in(ifc_store, body_solid.SweptArea, sec).place)
        if place not in (CENTRED, HALF_TURN):
            raise ValueError("a swept beam cannot state where its profile is")
        beam = import_polyline_beam(ifc_elem, axis, name, sec, mat, ifc_store, upside_down=place == HALF_TURN)
    else:
        # IfcExtrudedAreaSolid (straight) or IfcExtrudedAreaSolidTapered (→ BeamTapered)
        beam = import_straight_beam(ifc_elem, axis, name, sec, mat, ifc_store, body_solid)

    # A beam with an eccentricity is in world coordinates, the clips are in the system of the element
    world = _world_matrix(ifc_elem) if clips and beam.e1 is not None else None
    for i, clip in enumerate(clips):
        beam.add_boolean(half_space_from_ifc(clip, f"{name}_cut{i}", world))
    return beam


def half_space_from_ifc(half_space, name: str, world: np.ndarray | None = None):
    """An ``IfcHalfSpaceSolid`` over a plane as the ``BoolHalfSpace`` the writer made it from: its
    plane's location and axis, and the agreement flag that is the cutter's ``flip``. In the frame
    of the element's own placement, which is the frame the clipped body is in, or moved by ``world``."""
    from ada import BoolHalfSpace

    position = half_space.BaseSurface.Position
    normal = position.Axis.DirectionRatios if position.Axis is not None else (0.0, 0.0, 1.0)
    origin = [float(c) for c in position.Location.Coordinates]
    normal = [float(c) for c in normal]
    if world is not None:
        origin = [float(c) for c in world[:3, :3] @ origin + world[:3, 3]]
        normal = [float(c) for c in world[:3, :3] @ normal]
    return BoolHalfSpace(
        origin=origin,
        normal=normal,
        flip=bool(half_space.AgreementFlag),
        name=name,
    )


def _place_on_path(sec, place: ProfilePlace) -> ProfilePlace:
    """Where a curved or a tapered beam has its path in the profile that ``sec`` has the ``place`` in, turned as ``sec``
    is: a channel has its centroid there (``geom_beams.profile_on_path``), any other section its origin. ``CENTRED`` or
    ``HALF_TURN`` where the file sweeps the profile along that path."""
    if sec.type != BaseTypes.CHANNEL:
        return place
    from ada.api.beams.justification import section_centroid_offset_local

    _, x, y = map(float, section_centroid_offset_local(sec))
    place = place.moved(x, y)  # in the axes of the section, which a half turn has the other way
    return place._replace(x=0.0, y=0.0) if float(np.hypot(place.x, place.y)) <= 1e-5 * sec.h else place


def _place_in(ifc_store: IfcStore, profile_def, sec) -> SectionOnLine:
    """Where ``sec`` is in ``profile_def``, worked out once for a profile that many beams share."""
    from ada.cadit.ifc.sections_props import read_profile_section_params

    places = ifc_store.profile_places
    key = profile_def.id()
    if key not in places:
        try:
            by_adapy = read_profile_section_params(profile_def) is not None
            places[key] = SectionOnLine(place_in_profile(profile_def, sec), node_line_shift(sec), by_adapy)
        except ValueError as exc:
            places[key] = exc
    if isinstance(places[key], ValueError):
        raise ValueError(str(places[key]))
    return places[key]


def import_straight_beam(ifc_elem, axis, name, sec, mat, ifc_store: IfcStore, body_solid=None) -> Beam:
    if body_solid is None:
        body_solid = get_ifc_body(ifc_elem)
    # Of the body, only its place and its depth: the profile is read as the section
    position = axis3d(body_solid.Position) if body_solid.Position is not None else Axis2Placement3D()
    depth = body_solid.Depth

    extra_opts = {}
    world = _world_matrix(ifc_elem)
    if ifc_elem.ObjectPlacement is not None:
        # n1/n2 stay in the beam's LOCAL frame (the extrusion's own position/direction — this is
        # also where the cardinal-point offset lives, baked into ExtrudedAreaSolid.Position by the
        # authoring tool), and the FULL ObjectPlacement world transform becomes the beam placement.
        # get_local_placement composes the whole chain, so this covers BOTH a parent chain
        # (beam-standard-case.ifc) AND a bare RelativePlacement with no parent
        # (beam-varying-cardinal-points.ifc) — the old no-parent path baked rel_place into the
        # extrude DIRECTION but left the location + origin untransformed, dropping the placement
        # entirely and rendering the beam at the wrong spot. placement_from_ifc_4x4 reconciles the
        # column<->row transpose in Placement.get_matrix4x4 so the scene applies the intended matrix.
        extra_opts["placement"] = placement_from_ifc_4x4(world)
    extrude_dir = unit_vector(position.axis)
    ref_dir = unit_vector(position.ref_direction)
    local_y = calc_yvec(ref_dir, extrude_dir)
    # The solid is drawn where the file has it; the node line is that of ``section_place.beam_line``
    known = _place_in(ifc_store, body_solid.SweptArea, sec)
    tapered = body_solid.is_a("IfcExtrudedAreaSolidTapered")
    ends = None
    if sec.type == BaseTypes.CHANNEL:
        if not known.by_adapy:
            # a profile has no link to adapy's parameters in IFC2X3
            known = known._replace(by_adapy=written_by_adapy(ifc_elem))
        if known.by_adapy and axis is not None and axis.is_a("IfcPolyline"):
            ends = [p.Coordinates for p in axis.Points]
    along = np.asarray(extrude_dir, dtype=float) * depth
    at_end = None
    if tapered:
        end_sec = import_section_from_ifc(body_solid.EndSweptArea, units=ifc_store.assembly.units)
        at_end = end_sec, _place_in(ifc_store, body_solid.EndSweptArea, end_sec)
        on_path = _place_on_path(sec, known.place)
        other_kind = BaseTypes.CHANNEL in (sec.type, end_sec.type) and sec.type != end_sec.type
        if other_kind or on_path not in (CENTRED, HALF_TURN) or _place_on_path(end_sec, at_end[1].place) != on_path:
            raise ValueError("a tapered beam cannot state where its profiles are")
    line = beam_line(sec, known, position.location, ref_dir, local_y, along, stated_axis(ends, along), at_end)
    p1, p2 = line.start, line.end
    up = local_y if known.place == CENTRED and line.e1 is None else line.up
    if line.e1 is not None:
        # In world coordinates, as a revolved beam: the solid takes an eccentricity in the axes of the world and the
        # FE mesh in those of the placement, which are the same without one
        rot = world[:3, :3]
        extra_opts = {"e1": rot @ line.e1, "e2": rot @ line.e2}
        p1, p2 = (rot @ p + world[:3, 3] for p in (p1, p2))
        up = rot @ up

    common = dict(
        sec=sec,
        mat=mat,
        up=up,
        guid=ifc_elem.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
        **extra_opts,
    )

    # A tapered extrusion (IfcExtrudedAreaSolidTapered) carries an EndSweptArea — reconstruct
    # the BeamTapered subtype with its end section rather than collapsing to a prismatic Beam.
    if tapered:
        from ada import BeamTapered

        if sec.type == BaseTypes.CHANNEL:
            return BeamTapered(name, p1, p2, tap=end_sec, **common)
        if sec.type == BaseTypes.ANGULAR:
            raise ValueError("a tapered beam has no solid with an angle")
        # Its solid has the origins of its sections on the node line, not their centroids
        p1 = np.asarray(position.location, dtype=float)
        p2 = p1 + np.asarray(extrude_dir, dtype=float) * depth
        return BeamTapered(name, p1, p2, tap=end_sec, **common)

    return Beam(name, p1, p2, **common)


def import_revolved_beam(ifc_elem, axis, name, sec, mat, ifc_store: IfcStore, body_solid) -> BeamRevolve:
    """The beam of an ``IfcRevolvedAreaSolid``, in world coordinates.

    The arc and the direction of the section are those of the body. ``axis``, the curve of the Axis
    representation (None when there is none), is only compared with it: a difference is logged.

    Raises ValueError when no ``BeamRevolve`` has this body: the caller then keeps the file's own geometry.
    """
    position, solid_axis, angle = revolved_solid_frame(body_solid)
    rot_axis = np.asarray(unit_vector(solid_axis.axis), dtype=float)
    foot = np.asarray(solid_axis.location, dtype=float)
    origin = np.asarray(position.location, dtype=float)
    profile_x = np.asarray(unit_vector(position.ref_direction), dtype=float)
    profile_z = np.asarray(unit_vector(position.axis), dtype=float)
    profile_y = np.cross(profile_z, profile_x)

    if axis is not None:
        _warn_where_axis_differs(name, axis, _Arc.of(origin, foot, rot_axis, angle))

    # The beam runs where the origin of its section does, which is not always the origin of the file's profile
    place = _place_on_path(sec, _place_in(ifc_store, body_solid.SweptArea, sec).place)
    origin = origin + place.x * profile_x + place.y * profile_y
    profile_x = place.cos * profile_x + place.sin * profile_y
    arc = _Arc.of(origin, foot, rot_axis, angle)
    radial = (arc.p1 - arc.center) / arc.radius
    along = float(profile_z @ np.cross(rot_axis, radial))
    if abs(along) < 1 - 1e-6:
        raise ValueError("its section is not across the arc")
    if along < 0:
        # The section faces away from the sweep. The same turn, stated about the opposite axis, has it facing along
        # the tangent of that axis, as the section of a BeamRevolve does.
        rot_axis, angle = -rot_axis, -angle

    world = _world_matrix(ifc_elem)
    p1, p2, rot_origin = (Point(*(world[:3, :3] @ p + world[:3, 3])) for p in (arc.p1, arc.p2, arc.center))
    curve = CurveRevolve(
        p1, p2, radius=arc.radius, rot_axis=Direction(*(world[:3, :3] @ rot_axis)), rot_origin=rot_origin, angle=angle
    )
    turned = float(profile_x @ radial) < 1 - 1e-9
    return BeamRevolve(
        name,
        curve=curve,
        sec=sec,
        mat=mat,
        profile_xdir=world[:3, :3] @ profile_x if turned else None,
        guid=ifc_elem.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
    )


@dataclass
class _Arc:
    """The arc a point is swept along: right-handed about ``axis`` by ``angle`` radians, which is not negative"""

    p1: np.ndarray
    p2: np.ndarray
    center: np.ndarray
    axis: np.ndarray
    radius: float
    angle: float

    @staticmethod
    def of(p1, foot, axis, degrees: float) -> _Arc:
        if degrees < 0:
            axis, degrees = -axis, -degrees
        center = foot + axis * float(axis @ (p1 - foot))
        radius = float(np.linalg.norm(p1 - center))
        if radius <= 1e-9 * max(1.0, float(np.linalg.norm(p1))):
            raise ValueError("the origin of its section is on the axis of revolution")
        angle = float(np.deg2rad(degrees))
        p2 = center + np.cos(angle) * (p1 - center) + np.sin(angle) * np.cross(axis, p1 - center)
        return _Arc(p1, p2, center, axis, radius, angle)


def _warn_where_rotation_is_lost(ifc_elem, name) -> None:
    """Log a warning when ``ifc_elem``, a revolved beam, has the placement adapy once wrote for one in a rotated part:
    the place of the part in the world without its rotation, relative to nothing. The rotation the body should have
    cannot be told from the file, so the place is left as it is."""
    from .reader_utils import get_parent

    placement = ifc_elem.ObjectPlacement
    if not written_by_adapy(ifc_elem):
        return
    if placement is None or placement.PlacementRelTo is not None or _is_rotated(ifc_elem):
        return
    parent = get_parent(ifc_elem)
    if parent is None or getattr(parent, "ObjectPlacement", None) is None or not _is_rotated(parent):
        return
    logger.warning(
        f'Beam "{name}": its place may be wrong. The file lacks the rotation of the part it is in, "{parent.Name}": '
        "an earlier version of adapy left it out for revolved beams. Writing the file again from the source model "
        "puts it right."
    )


def _is_rotated(product) -> bool:
    return not np.allclose(_world_matrix(product)[:3, :3], np.eye(3), rtol=0, atol=1e-6)


def _world_matrix(ifc_elem) -> np.ndarray:
    if ifc_elem.ObjectPlacement is None:
        return np.eye(4)
    return np.asarray(get_local_placement(ifc_elem.ObjectPlacement), dtype=float)


def _warn_where_axis_differs(name, axis, arc: _Arc) -> None:
    """Log one warning when the trimmed circle ``axis`` is not ``arc``, that of the body."""
    if not (axis.is_a("IfcTrimmedCurve") and axis.BasisCurve.is_a("IfcCircle")):
        logger.info(f'Beam "{name}": its axis is an {axis.is_a()}, not compared with the arc of its body')
        return

    from .geom.placement import axis2d_as_3d

    placed = axis.BasisCurve.Position
    position = axis2d_as_3d(placed) if placed.is_a("IfcAxis2Placement2D") else axis3d(placed)
    z = np.asarray(unit_vector(position.axis), dtype=float)
    x = np.asarray(position.ref_direction, dtype=float)
    x = np.asarray(unit_vector(x - z * float(x @ z)), dtype=float)
    y = np.cross(z, x)
    origin = np.asarray(position.location, dtype=float)
    r = float(axis.BasisCurve.Radius)
    scale = plane_angle_scale(axis.file)
    sense = 1.0 if axis.SenseAgreement else -1.0

    def far(a, b):
        return float(np.linalg.norm(np.asarray(a, dtype=float) - b)) > 1e-4 * arc.radius

    differs = []
    if far(origin, arc.center):
        differs.append("centre")
    if abs(r - arc.radius) > 1e-4 * arc.radius:
        differs.append("radius")
    if float(np.linalg.norm(sense * z - arc.axis)) > 1e-4:
        differs.append("rotation axis")
    params = []
    for trim, p, what in ((axis.Trim1, arc.p1, "start"), (axis.Trim2, arc.p2, "end")):
        places = []
        for value in trim:
            if value.is_a("IfcCartesianPoint"):
                places.append([*value.Coordinates, 0.0][:3])
            else:
                t = float(value.wrappedValue) * scale
                params.append(t)
                places.append(origin + r * (np.cos(t) * x + np.sin(t) * y))
        if any(far(place, p) for place in places):
            differs.append(f"{what} point")
    if len(params) == 2:
        full = 2 * np.pi
        turn = sense * (params[1] - params[0])
        off = (turn - arc.angle) % full
        if min(off, full - off) > 1e-4:
            differs.append("angle")
    if differs:
        logger.warning(
            f'Beam "{name}": its Axis representation is not the arc of its revolved body (different: '
            f"{', '.join(differs)}). The beam is read from the body."
        )


def import_polyline_beam(ifc_elem, axis, name, sec, mat, ifc_store: IfcStore, upside_down: bool = False) -> Beam:
    """A beam swept along a multi-point polyline directrix (IfcFixedReferenceSweptAreaSolid) →
    BeamSweep. The Axis polyline is the sweep curve (written from beam.curve). ``upside_down``: its section is turned by
    half a turn in the profile of the body."""
    from ada import BeamSweep
    from ada.api.curves import CurvePoly2d

    # The sweep directrix is written by write_curve_poly as an IfcIndexedPolyCurve (points in
    # a CartesianPointList), not an IfcPolyline (list of CartesianPoints) — handle both.
    if axis.is_a("IfcIndexedPolyCurve"):
        coords = [tuple(float(c) for c in pt) for pt in axis.Points.CoordList]
    else:
        coords = [tuple(float(c) for c in p.Coordinates) for p in axis.Points]
    up_kw = {}
    segments = getattr(axis, "Segments", None) if axis.is_a("IfcIndexedPolyCurve") else None
    if segments and any(s.is_a("IfcArcIndex") for s in segments):
        # Exact arcs (a bent member): keep them as line/arc segments rather than reading the arc
        # mid points as polyline corners.
        from ada.geom import curves as geo_cu

        segs = []
        for s in segments:
            idx = [int(i) - 1 for i in s.wrappedValue]
            if s.is_a("IfcArcIndex"):
                segs.append(geo_cu.ArcLine(coords[idx[0]], coords[idx[1]], coords[idx[2]]))
            else:
                segs.extend(geo_cu.Edge(coords[a], coords[b]) for a, b in zip(idx[:-1], idx[1:]))
        curve = geo_cu.IndexedPolyCurve(segs)
        # FixedReference is the section's local y at the start; its up is tangent x that.
        fixed_ref = getattr(get_ifc_body(ifc_elem), "FixedReference", None)
        if fixed_ref is not None:
            from ada.geom.sweep_frames import sample_directrix

            t0 = sample_directrix(curve)[1][0]
            up = np.cross(t0, np.asarray(fixed_ref.DirectionRatios, dtype=float))
            if float(np.linalg.norm(up)) > 1e-9:
                up = (-up if upside_down else up) / np.linalg.norm(up)
                up_kw = dict(up=tuple(float(c) for c in up))
    else:
        curve = CurvePoly2d.from_3d_points(coords)

    beam = BeamSweep(
        name,
        curve=curve,
        sec=sec,
        mat=mat,
        guid=ifc_elem.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
        **up_kw,
    )
    if upside_down and not up_kw:
        beam.up = Direction(*(-np.asarray(beam.up, dtype=float)))
    return beam
