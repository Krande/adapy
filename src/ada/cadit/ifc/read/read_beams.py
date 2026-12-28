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

from .geom.geom_reader import import_geometry_from_ifc_geom
from .geom.placement import placement_from_ifc_4x4
from .geom.solids import revolved_solid_frame
from .read_beam_section import import_section_from_ifc
from .read_materials import read_material
from .reader_utils import get_associated_material, get_beam_body, get_ifc_body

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
        beam = import_polyline_beam(ifc_elem, axis, name, sec, mat, ifc_store)
    else:
        # IfcExtrudedAreaSolid (straight) or IfcExtrudedAreaSolidTapered (→ BeamTapered)
        beam = import_straight_beam(ifc_elem, axis, name, sec, mat, ifc_store, body_solid)

    for i, clip in enumerate(clips):
        beam.add_boolean(half_space_from_ifc(clip, f"{name}_cut{i}"))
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


def import_straight_beam(ifc_elem, axis, name, sec, mat, ifc_store: IfcStore, body_solid=None) -> Beam:
    if body_solid is None:
        body_solid = get_ifc_body(ifc_elem)
    body = import_geometry_from_ifc_geom(body_solid)

    extra_opts = {}
    obj_placement = ifc_elem.ObjectPlacement
    if obj_placement is not None:
        # n1/n2 stay in the beam's LOCAL frame (the extrusion's own position/direction — this is
        # also where the cardinal-point offset lives, baked into ExtrudedAreaSolid.Position by the
        # authoring tool), and the FULL ObjectPlacement world transform becomes the beam placement.
        # get_local_placement composes the whole chain, so this covers BOTH a parent chain
        # (beam-standard-case.ifc) AND a bare RelativePlacement with no parent
        # (beam-varying-cardinal-points.ifc) — the old no-parent path baked rel_place into the
        # extrude DIRECTION but left the location + origin untransformed, dropping the placement
        # entirely and rendering the beam at the wrong spot. placement_from_ifc_4x4 reconciles the
        # column<->row transpose in Placement.get_matrix4x4 so the scene applies the intended matrix.
        extra_opts["placement"] = placement_from_ifc_4x4(get_local_placement(obj_placement))
    extrude_dir = unit_vector(body.position.axis)
    ref_dir = unit_vector(body.position.ref_direction)
    p1 = body.position.location
    local_y = calc_yvec(ref_dir, extrude_dir)
    # The extrusion is placed at the profile's ORIGIN. A beam read here states no offset, so its centroid is on its
    # node line (OffsetHelper.curve_offset_local): for an angle or a T, whose origin is not its centroid, the node line
    # is the origin moved by the centroid's place against it. The solid is drawn where the file has it either way;
    # taking the origin as the node line put the members' axes (and the joints a clash check finds) one centroid shift
    # off the file's own Axis representation. Under ``geom_beam_no_offset_reference = "origin"`` the origin is the
    # node line, and there is nothing to move.
    from ada.api.beams.justification import no_offset_node_line_local

    shift = float(no_offset_node_line_local(sec, strict=False)[2])
    if shift != 0.0:
        p1 = np.asarray(p1, dtype=float) + shift * np.asarray(local_y, dtype=float)
    p2 = p1 + extrude_dir * body.depth

    common = dict(
        sec=sec,
        mat=mat,
        up=local_y,
        guid=ifc_elem.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
        **extra_opts,
    )

    # A tapered extrusion (IfcExtrudedAreaSolidTapered) carries an EndSweptArea — reconstruct
    # the BeamTapered subtype with its end section rather than collapsing to a prismatic Beam.
    if body_solid.is_a("IfcExtrudedAreaSolidTapered"):
        from ada import BeamTapered

        end_sec = import_section_from_ifc(body_solid.EndSweptArea, units=ifc_store.assembly.units)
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
    origin, profile_x, profile_z = _profile_frame(body_solid.SweptArea, position)

    if axis is not None:
        _warn_where_axis_differs(name, axis, _Arc.of(origin, foot, rot_axis, angle))

    # The beam runs where the origin of its section does, which is not always the origin of the file's profile
    dx, dy = _section_offset(body_solid.SweptArea, sec)
    origin = origin + dx * profile_x + dy * np.cross(profile_z, profile_x)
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
    from ada.cadit.ifc.plan.model import APPLICATION

    from .reader_utils import get_parent

    owner = ifc_elem.OwnerHistory
    placement = ifc_elem.ObjectPlacement
    if owner is None or owner.OwningApplication.ApplicationFullName != APPLICATION["full_name"]:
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


def _profile_frame(profile, position) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """The origin, x axis and normal of a swept profile: the ``position`` of the solid and, for a parametric
    profile, the profile's own 2D ``Position`` in it."""
    origin = np.asarray(position.location, dtype=float)
    x = np.asarray(unit_vector(position.ref_direction), dtype=float)
    z = np.asarray(unit_vector(position.axis), dtype=float)
    own = getattr(profile, "Position", None)
    if own is not None:
        y = np.cross(z, x)
        u, v = (float(c) for c in own.Location.Coordinates[:2])
        origin = origin + u * x + v * y
        if own.RefDirection is not None:
            c, s = unit_vector(np.asarray(own.RefDirection.DirectionRatios[:2], dtype=float))
            x = c * x + s * y
    return origin, x, z


def _outline_measures(sec) -> tuple[list[float], np.ndarray | None]:
    """The ``[xmin, ymin, xmax, ymax]`` and the area centroid of the outline ``sec`` is drawn with."""
    from ada.api.beams.geom_beams import section_to_arbitrary_profile_def_with_voids

    return _curve_measures(section_to_arbitrary_profile_def_with_voids(sec).outer_curve)


def _curve_measures(curve) -> tuple[list[float], np.ndarray | None]:
    from ada.geom import curves as geo_cu

    if isinstance(curve, geo_cu.Circle):
        x, y = (float(c) for c in list(curve.position.location)[:2])
        r = float(curve.radius)
        return [x - r, y - r, x + r, y + r], np.array([x, y])
    if isinstance(curve, geo_cu.IndexedPolyCurve):
        pts = []
        for seg in curve.segments:
            if isinstance(seg, geo_cu.ArcLine):
                pts += [seg.start, seg.midpoint, seg.end]
            elif isinstance(seg, geo_cu.Edge):
                pts += [seg.start, seg.end]
            else:
                raise ValueError(f"the outline of its section has a {type(seg).__name__}")
    elif isinstance(curve, geo_cu.PolyLine):
        pts = list(curve.points)
    else:
        raise ValueError(f"the outline of its section is a {type(curve).__name__}")
    xy = np.array([[float(c) for c in list(p)[:2]] for p in pts])
    nxt = np.roll(xy, -1, axis=0)
    cross = xy[:, 0] * nxt[:, 1] - nxt[:, 0] * xy[:, 1]
    area = cross.sum() / 2
    centroid = ((xy + nxt) * cross[:, None]).sum(axis=0) / (6 * area) if area != 0 else None
    return [*xy.min(axis=0), *xy.max(axis=0)], centroid


def _section_offset(profile, sec) -> tuple[float, float]:
    """Where the origin of ``sec`` is in the coordinates of ``profile``: a section keeps the shape of a profile, not
    where its outline lies. Raise ValueError when the outline ``sec`` is drawn with is another one."""
    from .geom.surfaces import arbitrary_closed_profile_def

    box, centroid = _outline_measures(sec)
    size = max(box[2] - box[0], box[3] - box[1])
    file_centroid = None
    if profile.is_a("IfcArbitraryClosedProfileDef"):
        file_box, file_centroid = _curve_measures(arbitrary_closed_profile_def(profile).outer_curve)
    elif profile.is_a("IfcCircleProfileDef"):
        r = float(profile.Radius)
        file_box = [-r, -r, r, r]
    else:
        # The origin of the other parametric profiles is the middle of their bounding box
        def first(*names):
            return next((float(v) for n in names if (v := getattr(profile, n, None)) is not None), None)

        h = first("OverallDepth", "Depth", "YDim")
        w = first("OverallWidth", "FlangeWidth", "Width", "XDim")
        if w is None and profile.is_a("IfcLShapeProfileDef"):
            w = h  # an equal angle leaves its width out
        if w is None or h is None:
            raise ValueError(f"the outline of an {profile.is_a()} is not known")
        file_box = [-w / 2, -h / 2, w / 2, h / 2]

    offset = np.subtract(file_box[:2], box[:2])
    same = np.allclose(np.subtract(file_box[2:], box[2:]), offset, rtol=0, atol=1e-3 * size)
    if same and centroid is not None and file_centroid is not None:
        same = np.allclose(file_centroid - centroid, offset, rtol=0, atol=1e-2 * size)
    if not same:
        raise ValueError(f'section "{sec.name}" does not have the outline of the profile of its body')
    if float(np.linalg.norm(offset)) <= 1e-6 * size:
        return 0.0, 0.0
    return float(offset[0]), float(offset[1])


def _warn_where_axis_differs(name, axis, arc: _Arc) -> None:
    """Log one warning when the trimmed circle ``axis`` is not ``arc``, that of the body."""
    if not (axis.is_a("IfcTrimmedCurve") and axis.BasisCurve.is_a("IfcCircle")):
        logger.info(f'Beam "{name}": its axis is an {axis.is_a()}, not compared with the arc of its body')
        return

    from .geom.placement import axis2d_as_3d, axis3d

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


def import_polyline_beam(ifc_elem, axis, name, sec, mat, ifc_store: IfcStore) -> Beam:
    """A beam swept along a multi-point polyline directrix (IfcFixedReferenceSweptAreaSolid) →
    BeamSweep. The Axis polyline is the sweep curve (written from beam.curve)."""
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
                up_kw = dict(up=tuple(float(c) for c in up / np.linalg.norm(up)))
    else:
        curve = CurvePoly2d.from_3d_points(coords)

    return BeamSweep(
        name,
        curve=curve,
        sec=sec,
        mat=mat,
        guid=ifc_elem.GlobalId,
        ifc_store=ifc_store,
        units=ifc_store.assembly.units,
        **up_kw,
    )
