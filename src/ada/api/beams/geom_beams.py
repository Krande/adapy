from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

import numpy as np

import ada.geom.curves
import ada.geom.solids as geo_so
import ada.geom.surfaces as geo_su
from ada.config import logger
from ada.core.vector_transforms import transform_csys_to_csys
from ada.geom import Geometry
from ada.geom.curves import Circle, Edge
from ada.geom.direction import Direction
from ada.geom.placement import Axis1Placement, Axis2Placement3D
from ada.geom.points import Point

if TYPE_CHECKING:
    from ada import PipeSegStraight, Section
    from ada.api.beams import Beam, BeamSweep, BeamTapered


def _cross3(a: np.ndarray, b: np.ndarray) -> np.ndarray:
    """``np.cross`` for two 3-vectors, without its axis bookkeeping.

    ``np.cross`` spends more time normalising axes than multiplying three
    pairs of floats. Immaterial per CAD call; the dominant term once a beam's
    frame is the whole of the per-beam work.
    """

    return np.array(
        [
            a[1] * b[2] - a[2] * b[1],
            a[2] * b[0] - a[0] * b[2],
            a[0] * b[1] - a[1] * b[0],
        ],
        dtype=float,
    )


class BeamFrame(NamedTuple):
    """Where a straight beam's profile is placed, and how it is swept.

    A profile point ``(u, v)`` at axial fraction ``s`` in [0, 1] lands at
    ``origin + u * yvec + v * up + s * length * xvec``. That is exactly the
    ``Axis2Placement3D(location=origin, axis=xvec, ref_direction=yvec)``
    that :func:`straight_beam_to_geom` hands to ``ExtrudedAreaSolid``, so a
    non-OCC extruder reading this frame reproduces the kernel's solid.
    """

    origin: np.ndarray  # p1 after the curve offset
    end: np.ndarray  # p2 after the curve offset
    xvec: np.ndarray  # extrusion direction (NOT the element axis when e1 != e2)
    yvec: np.ndarray  # profile local +y
    up: np.ndarray  # profile local +z
    length: float


def straight_beam_frame(beam: Beam | PipeSegStraight) -> BeamFrame:
    """Resolve the placement, curve offsets and rebuilt axes of a straight beam.

    Split out of :func:`straight_beam_to_geom` so the OCC path and the
    procedural extruder consume the SAME endpoint and frame maths. The ``-e``
    sign convention lives in three places already (``curve_offset_local``,
    ``line_elem_to_beam``, the SIF stream adapter) and each carries a comment
    about the bug that getting it wrong caused; a fourth copy in an extruder
    would be a fourth chance to drift, and the drift would be invisible -- both
    paths would render, just not the same solid.
    """

    xvec = beam.xvec
    yvec = beam.yvec
    up = beam.up
    p1 = beam.n1.p
    p2 = beam.n2.p

    # The frame is in the local system of the beam. Consumers that need world coordinates apply the absolute
    # placement of the beam (see BackendGeom.world_matrix).

    # Plain float arrays from here on. Point / Direction are ndarray subclasses
    # whose arithmetic re-enters an interning cache on every operation; that is
    # invisible when a CAD kernel dominates the cost and is most of it once the
    # kernel is gone (the procedural extruder calls this once per beam).
    xvec = np.asarray(xvec, dtype=float)
    yvec = np.asarray(yvec, dtype=float)
    up = np.asarray(up, dtype=float)
    p1 = np.asarray(p1, dtype=float)
    p2 = np.asarray(p2, dtype=float)

    # ---- Apply Genie-equivalent curve_offset at BOTH ends ----
    data = beam.offset_helper.curve_offset_local()

    ox1, oy1, oz1 = map(float, data.end1)
    ox2, oy2, oz2 = map(float, data.end2)

    # ---- Section-specific visual corrections (apply to both ends consistently) ----
    if beam.section.type == beam.section.TYPES.ANGULAR:
        cgz = float(getattr(beam.section.properties, "Cgz", 0.0) or 0.0)
        oz1 = oz1 - cgz + float(beam.section.h)
        oz2 = oz2 - cgz + float(beam.section.h)

    if beam.section.type == beam.section.TYPES.TPROFILE:
        cgz = float(getattr(beam.section.properties, "Cgz", 0.0) or 0.0)
        oz1 = oz1 - cgz + float(beam.section.h) / 2.0
        oz2 = oz2 - cgz + float(beam.section.h) / 2.0

    # Offset endpoints in GLOBAL space along the beam's LOCAL axes. ``beam.up`` is the up the beam was
    # given, which need not be square to an inclined member's axis (a brace with up = global Z), so the
    # local z is rebuilt square to it: a local-z offset -- the centroid shift of an angle or a T among
    # them -- along the raw up would also slide the member along its own axis and leave its centroid
    # off the node line (an inclined HP200x10 at 30 degrees: 61 mm along the axis, 16 mm off the line).
    up_local = _cross3(xvec, yvec)
    n_up = np.linalg.norm(up_local)
    up_local = up_local / n_up if n_up > 1e-12 else up
    p1_off = p1 + ox1 * xvec + oy1 * yvec + oz1 * up_local
    p2_off = p2 + ox2 * xvec + oy2 * yvec + oz2 * up_local
    frame = _frame_between(beam, p1_off, p2_off)
    if beam.section.type != beam.section.TYPES.CHANNEL:
        return frame
    # Its offsets run to its centroid. From there back to the origin of its outline, in the plane that is swept: with
    # two different offsets that is not square to the line between the nodes.
    from ada.api.beams.justification import end_centroid_offsets_local

    add1, add2 = end_centroid_offsets_local(beam)
    back1 = back2 = add1[1] * frame.yvec + add1[2] * frame.up
    if add2 is not add1:
        back2 = add2[1] * frame.yvec + add2[2] * frame.up
    return frame._replace(origin=frame.origin - back1, end=frame.end - back2)


def _frame_between(beam: Beam | PipeSegStraight, p1_off: np.ndarray, p2_off: np.ndarray) -> BeamFrame:
    """The frame of ``beam`` swept from ``p1_off`` to ``p2_off``, with the axes of its section as near its own as that
    direction allows."""
    yvec = np.asarray(beam.yvec, dtype=float)
    up = np.asarray(beam.up, dtype=float)

    # New axis & length derived from offset endpoints (this is what fixes Bm3/Bm4/Bm6 visuals)
    v = p2_off - p1_off
    L = float(np.linalg.norm(v))
    if L <= 1e-12:
        raise ValueError(f"Beam {getattr(beam, 'name', beam.guid)} has ~zero length after offsets")

    xvec2 = v / L

    # Rebuild y/up to stay orthonormal & close to original 'up'
    up0 = up / (np.linalg.norm(up) + 1e-30)
    ytmp = _cross3(up0, xvec2)
    yn = np.linalg.norm(ytmp)
    if yn <= 1e-12:
        # up parallel to x -> fall back to original yvec
        y0 = yvec / (np.linalg.norm(yvec) + 1e-30)
        ytmp = _cross3(y0, xvec2)
        yn = np.linalg.norm(ytmp)
        if yn <= 1e-12:
            # last resort: pick any perpendicular vector
            a = np.array([1.0, 0.0, 0.0])
            if abs(np.dot(a, xvec2)) > 0.9:
                a = np.array([0.0, 1.0, 0.0])
            ytmp = _cross3(a, xvec2)
            yn = np.linalg.norm(ytmp)

    yvec2 = ytmp / (yn + 1e-30)
    up2 = _cross3(xvec2, yvec2)
    up2 = up2 / (np.linalg.norm(up2) + 1e-30)

    return BeamFrame(
        origin=p1_off,
        end=p2_off,
        xvec=xvec2,
        yvec=yvec2,
        up=up2,
        length=L,
    )


def straight_beam_to_geom(beam: Beam | PipeSegStraight, is_solid=True) -> Geometry:
    frame = straight_beam_frame(beam)
    p1_off, xvec2, yvec2, L = frame.origin, frame.xvec, frame.yvec, frame.length

    if is_solid:
        profile = section_to_arbitrary_profile_def_with_voids(beam.section)
        # NOTE: in your convention Axis2Placement3D(axis=Z) is using xvec as "axis" (extrusion direction)
        place = Axis2Placement3D(location=p1_off, axis=xvec2, ref_direction=yvec2)
        solid = geo_so.ExtrudedAreaSolid(profile, place, L, Direction(0, 0, 1))
        geom = Geometry(beam.guid, solid, beam.color)
    else:
        # If you want shells/lines to match varying end offsets too,
        # you should update the downstream helpers similarly (use p1_off/p2_off and xvec2/yvec2/up2).
        if beam.section.type in (
            beam.section.TYPES.IPROFILE,
            beam.section.TYPES.TPROFILE,
            beam.section.TYPES.ANGULAR,
            beam.section.TYPES.CHANNEL,
            beam.section.TYPES.FLATBAR,
        ):
            geom = profile_disconnected_to_face_geom(beam)
        elif beam.section.type == beam.section.TYPES.BOX:
            geom = box_to_face_geom(beam)
        elif beam.section.type in (beam.section.TYPES.TUBULAR, beam.section.TYPES.CIRCULAR):
            geom = circ_to_face_geom(beam)
        else:
            raise NotImplementedError(f"Beam section type {beam.section.type} not implemented")

    geom.bool_operations = [x.operation(beam) for x in beam.booleans]
    return geom


def straight_tapered_beam_to_geom(beam: BeamTapered, is_solid=True) -> Geometry:
    if beam.section.type == beam.section.TYPES.IPROFILE:
        if is_solid:
            return ibeam_taper_to_geom(beam)
        else:
            return ibeam_taper_to_face_geom(beam)
    elif beam.section.type == beam.section.TYPES.TPROFILE:
        if is_solid:
            return tbeam_taper_to_geom(beam)
        else:
            return ibeam_taper_to_face_geom(beam)
    elif beam.section.type == beam.section.TYPES.CHANNEL:
        return channel_taper_to_geom(beam, is_solid)
    elif beam.section.type in (
        beam.section.TYPES.BOX,
        beam.section.TYPES.POLY,
        beam.section.TYPES.TUBULAR,
        beam.section.TYPES.CIRCULAR,
    ):
        if is_solid:
            return arbitrary_section_profile_taper_to_geom(beam)
        elif beam.section.r is not None and beam.taper.r is not None:
            return tube_taper_to_face_geom(beam)
        else:
            raise NotImplementedError("Arbitrary section profile beam taper to face geometry not implemented")
    else:
        raise NotImplementedError(f"Beam section type {beam.section.type} not implemented")


def swept_beam_to_geom(beam: BeamSweep, is_solid=True) -> Geometry:
    if not is_solid:
        raise NotImplementedError("BeamSweep has no shell representation; use its solid_geom()")
    return swept_beam_to_solid_geom(beam)


def swept_beam_to_solid_geom(beam: BeamSweep) -> Geometry:
    """The section swept along the beam's path, as a ``FixedReferenceSweptAreaSolid``.

    The 2D section (with its voids -- a tube stays hollow) is placed at stations along the exact
    line/arc directrix by a rotation-minimising frame, carried as ``precomputed_frames`` so every
    builder (NGEOM stream, OCC, adacpp) places it identically. ``position`` is the start station,
    ``fixed_reference`` the start ``up``: the IFC reading of the same solid."""
    from ada.geom.sweep_frames import orient_profile_ccw

    origins, dir_x, dir_y = beam.sweep_frames()
    # Right-handed stations + counter-clockwise loops -> outward-facing swept surfaces.
    profile = orient_profile_ccw(profile_on_path(beam.section))
    tangent = _cross3(dir_x[0], dir_y[0])
    position = Axis2Placement3D(
        location=Point(*origins[0]), axis=Direction(*tangent), ref_direction=Direction(*dir_x[0])
    )
    solid = geo_so.FixedReferenceSweptAreaSolid(
        profile,
        position,
        beam.directrix,
        fixed_reference=Direction(*dir_y[0]),
        precomputed_frames=(origins, dir_x, dir_y),
    )
    booleans = [x.operation(beam) for x in beam.booleans]
    return Geometry(beam.guid, solid, beam.color, bool_operations=booleans)


def section_to_arbitrary_profile_def_with_voids(section: Section, solid=True) -> geo_su.ArbitraryProfileDef:
    inner_curves = []
    if section.type == section.TYPES.TUBULAR:
        outer_curve = Circle(Axis2Placement3D(), section.r)
        # Tolerance, not exact `<`: real data models solid circular bars as pipes
        # with th = od/2 up to float noise (r - wt ~ 5e-12), and a near-zero inner
        # circle is a degenerate edge that aborts the whole solid build downstream
        # (edge_from_record: degenerate circle radius). Below 1 µm there is no void.
        if section.r - section.wt > 1e-6:
            inner_curves += [Circle(Axis2Placement3D(), section.r - section.wt)]
    elif section.type == section.TYPES.CIRCULAR:
        outer_curve = Circle(Axis2Placement3D(), section.r)
    elif section.type == section.TYPES.GENERAL:
        # GENERAL sections (e.g. Sesam GBEAMG) carry no cross-section curve, only
        # integrated properties. Mirror the IFC profile-def fallback and draw an
        # equivalent-area circle (r = sqrt(Ax/pi)) so the beam still gets a solid
        # for visual inspection instead of crashing the whole export.
        ax = getattr(section.properties, "Ax", None)
        r = float(np.sqrt(ax / np.pi)) if ax not in (None, 0) else 0.05
        outer_curve = Circle(Axis2Placement3D(), r)
    else:
        sec_profile = section.get_section_profile(is_solid=solid)
        try:
            outer_curve = sec_profile.outer_curve.curve_geom()
        except ValueError as exc:
            outer_curve = _hull_outline_fallback(section, sec_profile.outer_curve, exc)
        if sec_profile.inner_curve is not None:
            try:
                inner_curves += [sec_profile.inner_curve.curve_geom()]
            except ValueError as exc:
                logger.warning(f"{_section_users(section)}: the void of section {section.name!r} is dropped: {exc}")

    if solid:
        profile_type = geo_su.ProfileType.AREA
    else:
        profile_type = geo_su.ProfileType.CURVE

    return geo_su.ArbitraryProfileDef(profile_type, outer_curve, inner_curves, profile_name=section.name)


def _section_users(section: Section) -> str:
    """The objects drawn with ``section``, by name, for a warning: who it is that is drawn differently."""
    names = [str(getattr(r, "name", r)) for r in (getattr(section, "refs", None) or [])]
    if not names:
        return f"section {section.name!r}"
    more = f" (+{len(names) - 3} more)" if len(names) > 3 else ""
    return ", ".join(repr(n) for n in names[:3]) + more


def _convex_hull_2d(points: np.ndarray) -> np.ndarray:
    """The counter-clockwise convex hull of 2D ``points`` (Andrew's monotone chain), collinear points dropped."""
    pts = sorted(set(map(tuple, np.round(points, 12))))
    if len(pts) < 3:
        return np.asarray(pts, dtype=float)

    def turn(o, a, b):
        return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])

    lower, upper = [], []
    for p in pts:
        while len(lower) >= 2 and turn(lower[-2], lower[-1], p) <= 0:
            lower.pop()
        lower.append(p)
    for p in reversed(pts):
        while len(upper) >= 2 and turn(upper[-2], upper[-1], p) <= 0:
            upper.pop()
        upper.append(p)
    return np.asarray(lower[:-1] + upper[:-1], dtype=float)


def _hull_outline_fallback(section: Section, curve, exc: Exception):
    """The convex hull of ``curve``'s points, straight-edged, for an outline the segment builder could not make
    a closed curve of -- so the member is drawn, a little fuller than it is, instead of dropped from the whole
    export. Raises ``exc`` again when the points enclose no area: there is nothing to draw then."""
    from ada.geom.curves import IndexedPolyCurve

    pts = np.asarray([np.asarray(p, dtype=float)[:2] for p in curve.points2d])
    hull = _convex_hull_2d(pts)
    if len(hull) >= 3:
        x, y = hull[:, 0], hull[:, 1]
        area = 0.5 * abs(float(np.dot(x, np.roll(y, -1)) - np.dot(y, np.roll(x, -1))))
    else:
        area = 0.0
    diag = float(np.linalg.norm(pts.max(axis=0) - pts.min(axis=0))) if len(pts) else 0.0
    if area <= 1e-12 * diag**2:
        raise exc
    logger.warning(
        f"{_section_users(section)}: the outline of section {section.name!r} could not be built ({exc}); "
        f"drawn as its convex hull ({len(hull)} corners) instead"
    )
    edges = [Edge(Point(*hull[i]), Point(*hull[(i + 1) % len(hull)])) for i in range(len(hull))]
    return IndexedPolyCurve(edges)


def parametric_profile_to_arbitrary(area: geo_su.ProfileDef) -> geo_su.ArbitraryProfileDef:
    """Convert a parametric profile def (I/T/...) to a buildable ArbitraryProfileDef.

    Backend-neutral: reuses the Section -> section_to_arbitrary_profile_def_with_voids path
    so both CAD backends get a concrete outline for profile types their generic extruded-
    solid builders don't handle directly. ``ArbitraryProfileDef`` is returned unchanged.
    """
    from ada import Section

    if isinstance(area, geo_su.ArbitraryProfileDef):
        return area

    solid = area.profile_type == geo_su.ProfileType.AREA
    if isinstance(area, geo_su.IShapeProfileDef):
        sec = Section(
            name=getattr(area, "profile_name", None) or "I",
            sec_type=Section.TYPES.IPROFILE,
            h=area.overall_depth,
            w_top=area.overall_width,
            w_btn=area.overall_width,
            t_w=area.web_thickness,
            t_ftop=area.flange_thickness,
            t_fbtn=area.flange_thickness,
        )
    elif isinstance(area, geo_su.TShapeProfileDef):
        sec = Section(
            name=getattr(area, "profile_name", None) or "T",
            sec_type=Section.TYPES.TPROFILE,
            h=area.depth,
            w_top=area.flange_width,
            t_w=area.web_thickness,
            t_ftop=area.flange_thickness,
        )
    elif isinstance(area, geo_su.RectangleProfileDef):
        # IFC semantics: the rectangle is centred on the profile position.
        # adapy's RectangleProfileDef carries no Position (readers only see
        # the default $), so an explicit centred outline is exact — no
        # Section detour needed.
        from ada.geom.curves import Edge, IndexedPolyCurve
        from ada.geom.points import Point

        dx, dy = area.x_dim / 2.0, area.y_dim / 2.0
        corners = [
            Point(-dx, -dy),
            Point(dx, -dy),
            Point(dx, dy),
            Point(-dx, dy),
        ]
        segments = [Edge(corners[i], corners[(i + 1) % 4]) for i in range(4)]
        return geo_su.ArbitraryProfileDef(
            area.profile_type,
            IndexedPolyCurve(segments),
            [],
            profile_name=getattr(area, "profile_name", None),
        )
    elif isinstance(area, geo_su.CircleProfileDef):
        # IFC semantics: the circle is centred on the profile position, which
        # like the rectangle above is always the default here, so this outline
        # is exact rather than an approximation.
        #
        # A single Circle curve rather than a polygon, deliberately: the
        # outline stays analytic, so a solid swept from it carries true
        # conical and cylindrical faces and its facet count is decided by the
        # mesher's tolerance rather than frozen when the profile was built.
        #
        # This is what lets the generic swept-solid builders handle a circular
        # section at all. Two of these make a truncated cone as an
        # ExtrudedAreaSolidTapered, and one of them revolved about an axis
        # makes a torus of any swept angle as a RevolvedAreaSolid -- neither
        # of which had a buildable path before.
        from ada.geom.curves import Circle
        from ada.geom.placement import Axis2Placement3D

        return geo_su.ArbitraryProfileDef(
            area.profile_type,
            Circle(Axis2Placement3D(), area.radius),
            [],
            profile_name=getattr(area, "profile_name", None),
        )
    else:
        raise NotImplementedError(f"Profile def {type(area).__name__} is not implemented")

    return section_to_arbitrary_profile_def_with_voids(sec, solid=solid)


def arbitrary_section_profile_taper_to_geom(beam: BeamTapered) -> Geometry:
    profile1 = section_to_arbitrary_profile_def_with_voids(beam.section)
    profile2 = section_to_arbitrary_profile_def_with_voids(beam.taper)

    place = Axis2Placement3D(location=beam.n1.p, axis=beam.xvec, ref_direction=beam.yvec)
    geom = geo_so.ExtrudedAreaSolidTapered(profile1, place, beam.length, Direction(0, 0, 1), profile2)
    return Geometry(beam.guid, geom, beam.color)


def tube_taper_to_face_geom(beam: BeamTapered) -> Geometry:
    """The outer surface of a tapered tube or round bar: the line between its two radii, turned about the beam."""
    line = Edge(Point(beam.section.r, 0), Point(beam.taper.r, beam.length))
    profile = geo_su.ArbitraryProfileDef(geo_su.ProfileType.CURVE, line)

    # the profile's own x runs outwards and its y along the beam
    outwards = Direction(*beam.yvec)
    place = Axis2Placement3D(beam.n1.p, Direction(*np.cross(outwards, beam.xvec)), outwards)
    geom = geo_so.RevolvedAreaSolid(profile, place, Axis1Placement(beam.n1.p, beam.xvec), 360)
    return Geometry(beam.guid, geom, beam.color)


def ibeam_taper_to_geom(beam: BeamTapered) -> Geometry:
    profile1 = section_to_arbitrary_profile_def_with_voids(beam.section)
    profile2 = section_to_arbitrary_profile_def_with_voids(beam.taper)

    place = Axis2Placement3D(location=beam.n1.p, axis=beam.xvec, ref_direction=beam.yvec)
    geom = geo_so.ExtrudedAreaSolidTapered(profile1, place, beam.length, Direction(0, 0, 1), profile2)
    return Geometry(beam.guid, geom, beam.color)


def profile_on_path(section: Section, solid=True) -> geo_su.ArbitraryProfileDef:
    """The outline of ``section`` as it is swept along the line of a curved, swept or revolved beam.

    A channel has its centroid on that line. Every other section is swept with its own origin there. Neither depends on
    ``geom_beam_no_offset_reference``: such a beam states no offset, so a file could not say which of the two it is."""
    from ada.api.beams.justification import section_centroid_offset_local

    profile = section_to_arbitrary_profile_def_with_voids(section, solid=solid)
    if section.type != section.TYPES.CHANNEL:
        return profile
    _, dy, dz = map(float, section_centroid_offset_local(section))
    return _moved_profile(profile, -dy, -dz)


def _moved_profile(profile: geo_su.ArbitraryProfileDef, dx: float, dy: float) -> geo_su.ArbitraryProfileDef:
    """``profile``, an outline of straight edges and arcs with no voids, moved in its plane"""
    from ada.geom.curves import ArcLine, IndexedPolyCurve

    if dx == 0.0 and dy == 0.0:
        return profile

    def at(p) -> Point:
        return Point(float(p[0]) + dx, float(p[1]) + dy)

    segments = [
        ArcLine(at(s.start), at(s.midpoint), at(s.end)) if isinstance(s, ArcLine) else Edge(at(s.start), at(s.end))
        for s in profile.outer_curve.segments
    ]
    return geo_su.ArbitraryProfileDef(
        profile.profile_type, IndexedPolyCurve(segments), [], profile_name=profile.profile_name
    )


def channel_taper_to_geom(beam: BeamTapered, is_solid=True) -> Geometry:
    """A tapered channel, swept between the centroids of its two end sections, its offsets included."""
    from ada.api.beams.justification import end_centroid_offsets_local

    if not is_solid:
        raise NotImplementedError("A tapered channel has no shell representation; use its solid_geom()")
    if beam.taper.type != beam.section.type:
        raise ValueError(f'"{beam.name}": a channel cannot taper to a section of type {beam.taper.type}')
    frame = straight_beam_frame(beam)
    shifts = end_centroid_offsets_local(beam)
    profiles = [
        _moved_profile(section_to_arbitrary_profile_def_with_voids(sec), -float(y), -float(z))
        for sec, (_, y, z) in zip((beam.section, beam.taper), shifts)
    ]
    centroid = frame.origin + shifts[0][1] * frame.yvec + shifts[0][2] * frame.up
    place = Axis2Placement3D(location=centroid, axis=frame.xvec, ref_direction=frame.yvec)
    geom = geo_so.ExtrudedAreaSolidTapered(profiles[0], place, frame.length, Direction(0, 0, 1), profiles[1])
    return Geometry(beam.guid, geom, beam.color)


def tbeam_taper_to_geom(beam: BeamTapered) -> Geometry:
    profile1 = section_to_arbitrary_profile_def_with_voids(beam.section)
    profile2 = section_to_arbitrary_profile_def_with_voids(beam.taper)

    place = Axis2Placement3D(location=beam.n1.p, axis=beam.xvec, ref_direction=beam.yvec)
    geom = geo_so.ExtrudedAreaSolidTapered(profile1, place, beam.length, Direction(0, 0, 1), profile2)
    return Geometry(beam.guid, geom, beam.color)


def ibeam_taper_to_face_geom(beam: BeamTapered) -> Geometry:
    profile1 = section_to_arbitrary_profile_def_with_voids(beam.section, solid=False)
    profile2 = section_to_arbitrary_profile_def_with_voids(beam.taper, solid=False)

    place = Axis2Placement3D(location=beam.n1.p, axis=beam.xvec, ref_direction=beam.yvec)
    geom = geo_so.ExtrudedAreaSolidTapered(profile1, place, beam.length, Direction(0, 0, 1), profile2)

    return Geometry(beam.guid, geom, beam.color)


def profile_disconnected_to_face_geom(beam: Beam) -> Geometry:
    sec_profile = beam.section.get_section_profile(is_solid=False)
    connected_faces = []
    extrude_dir = Direction(0, 0, 1)
    x_dir = Direction(1, 0, 0)

    xvec, yvec, start, length = beam.xvec, beam.yvec, beam.n1.p, beam.length
    if beam.section.type == beam.section.TYPES.CHANNEL:
        frame = straight_beam_frame(beam)  # where its solid is
        xvec, yvec, start, length = frame.xvec, frame.yvec, frame.origin, frame.length
    rotation_matrix = transform_csys_to_csys(extrude_dir, x_dir, xvec, yvec)

    xv_l = extrude_dir * length
    for c in sec_profile.outer_curve_disconnected:
        edge = c.curve_geom()
        if not isinstance(edge, Edge):
            raise NotImplementedError("Only lines are supported for now")

        p1 = edge.start.get_3d()
        p2 = edge.end.get_3d()
        p3 = p2 + xv_l
        p4 = p1 + xv_l
        points = np.concatenate([p1, p2, p3, p4]).reshape(-1, 3)
        new_points = np.matmul(rotation_matrix, points.T).T + start
        poly_loop = ada.geom.curves.PolyLoop(polygon=[Point(*p) for p in new_points])
        # cfs_faces holds Faces (per IfcConnectedFaceSet), each carrying its FaceBound(s) — not a
        # bare FaceBound. Wrapping keeps this consistent with the IFC face-set reader so the shared
        # face-set OCC/NGEOM builders handle both.
        loop_face = geo_su.Face(bounds=[geo_su.FaceBound(bound=poly_loop, orientation=True)])
        connected_faces += [geo_su.ConnectedFaceSet([loop_face])]

    geom = geo_su.FaceBasedSurfaceModel(connected_faces)
    return Geometry(beam.guid, geom, beam.color)


def box_to_face_geom(beam: Beam) -> Geometry:
    sec_profile = beam.section.get_section_profile(is_solid=False)
    outer_curve = sec_profile.outer_curve.curve_geom()
    place = Axis2Placement3D(location=beam.n1.p, axis=beam.xvec, ref_direction=beam.yvec)
    profile = geo_su.ArbitraryProfileDef(geo_su.ProfileType.CURVE, outer_curve, [], profile_name=beam.section.name)
    solid = geo_so.ExtrudedAreaSolid(profile, place, beam.length, Direction(0, 0, 1))
    return Geometry(beam.guid, solid, beam.color)


def circ_to_face_geom(beam: Beam) -> Geometry:
    outer_curve = Circle(Axis2Placement3D(), beam.section.r)
    place = Axis2Placement3D(location=beam.n1.p, axis=beam.xvec, ref_direction=beam.yvec)
    profile = geo_su.ArbitraryProfileDef(geo_su.ProfileType.CURVE, outer_curve, [], profile_name=beam.section.name)
    solid = geo_so.ExtrudedAreaSolid(profile, place, beam.length, Direction(0, 0, 1))
    return Geometry(beam.guid, solid, beam.color)
