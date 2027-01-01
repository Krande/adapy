import math

import OCC.Core.BRepPrimAPI as occBrep
from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_RoundCorner, BRepBuilderAPI_Transform
from OCC.Core.BRepOffsetAPI import (
    BRepOffsetAPI_MakePipeShell,
    BRepOffsetAPI_ThruSections,
)
from OCC.Core.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec
from OCC.Core.TopoDS import TopoDS_Shape, TopoDS_Solid
from OCC.Extend.TopologyUtils import TopologyExplorer

import ada.geom.solids as geo_so
from ada.config import logger
from ada.geom.direction import Direction
from ada.geom.points import Point
from ada.occ.geom.curves import make_wire_from_curve
from ada.occ.geom.surfaces import make_profile_from_geom
from ada.occ.utils import transform_shape_to_pos


def make_box_from_geom(box: geo_so.Box) -> TopoDS_Shape:
    axis1 = box.position.axis
    axis2 = box.position.ref_direction
    vec1 = gp_Dir(0, 0, 1) if axis1 is None else gp_Dir(*axis1)
    vec2 = gp_Dir(0, 1, 0) if axis2 is None else gp_Dir(*axis2)

    box_maker = occBrep.BRepPrimAPI_MakeBox(
        gp_Ax2(
            gp_Pnt(*box.position.location),
            vec1,
            vec2,
        ),
        box.x_length,
        box.y_length,
        box.z_length,
    )
    return box_maker.Shape()


def make_sphere_from_geom(sphere: geo_so.Sphere) -> TopoDS_Shape:
    return occBrep.BRepPrimAPI_MakeSphere(gp_Pnt(*sphere.center), sphere.radius).Shape()


def make_rectangular_pyramid_from_geom(rp: geo_so.RectangularPyramid) -> TopoDS_Shape:
    """Build an IfcRectangularPyramid: a rectangular base in the local XY plane with the apex
    centred above it at the given height. Built from its 4 triangular sides + base, sewn into a
    solid, then placed."""
    from OCC.Core.BRepBuilderAPI import (
        BRepBuilderAPI_MakeFace,
        BRepBuilderAPI_MakePolygon,
        BRepBuilderAPI_MakeSolid,
        BRepBuilderAPI_Sewing,
    )

    x, y, z = rp.x_length, rp.y_length, rp.z_length
    base = [gp_Pnt(0, 0, 0), gp_Pnt(x, 0, 0), gp_Pnt(x, y, 0), gp_Pnt(0, y, 0)]
    apex = gp_Pnt(x / 2.0, y / 2.0, z)

    sewing = BRepBuilderAPI_Sewing(1e-7)
    base_poly = BRepBuilderAPI_MakePolygon(base[0], base[1], base[2], base[3], True)
    sewing.Add(BRepBuilderAPI_MakeFace(base_poly.Wire(), True).Face())
    for i in range(4):
        tri = BRepBuilderAPI_MakePolygon(base[i], base[(i + 1) % 4], apex, True)
        sewing.Add(BRepBuilderAPI_MakeFace(tri.Wire(), True).Face())
    sewing.Perform()

    solid = BRepBuilderAPI_MakeSolid(sewing.SewedShape()).Solid()
    return transform_shape_to_pos(solid, rp.position.location, rp.position.axis, rp.position.ref_direction)


def make_cylinder_from_geom(cylinder: geo_so.Cylinder) -> TopoDS_Shape:
    axis = cylinder.position.axis
    vec = gp_Dir(0, 0, 1) if axis is None else gp_Dir(*axis)
    place = gp_Ax2(gp_Pnt(*cylinder.position.location), vec)
    cylinder_maker = occBrep.BRepPrimAPI_MakeCylinder(place, cylinder.radius, cylinder.height)
    return cylinder_maker.Shape()


def make_cone_from_geom(cone: geo_so.Cone) -> TopoDS_Shape:
    axis = cone.position.axis
    vec = gp_Dir(0, 0, 1) if axis is None else gp_Dir(*axis)
    cone_maker = occBrep.BRepPrimAPI_MakeCone(
        gp_Ax2(gp_Pnt(*cone.position.location), vec), cone.bottom_radius, 0, cone.height
    )
    return cone_maker.Shape()


def make_extruded_area_shape_tapered_from_geom(eas: geo_so.ExtrudedAreaSolidTapered):
    """Loft between the start and end profiles, `depth` apart along `extruded_direction`.

    THE END PROFILE FOLLOWS `extruded_direction`, which is what makes an
    OBLIQUE frustum expressible: the two sections stay parallel (both normal to
    the profile plane) while the second is displaced along a direction that
    need not be the profile normal. A truncated cone whose top circle is offset
    sideways from its base is the common case, and there is no other attribute
    in the IFC model to carry that offset -- `IfcExtrudedAreaSolidTapered`
    inherits `ExtrudedDirection` from `IfcExtrudedAreaSolid` precisely so it
    can be something other than the normal.

    It used to be hardcoded to +Z, so the attribute was accepted and silently
    ignored: a caller asking for an oblique loft got a right one, with no
    error. An axial direction reproduces the previous behaviour exactly.

    A section that collapses is rejected rather than guessed at -- see
    `ada.geom.solids.reject_degenerate_section` for what to build instead.
    """
    unit = geo_so.resolve_extrusion_direction(eas.extruded_direction)

    geo_so.reject_degenerate_section(eas.swept_area, "swept_area")
    geo_so.reject_degenerate_section(eas.end_swept_area, "end_swept_area")

    o = Point(0, 0, 0)
    z = Direction(0, 0, 1)
    p2 = o + eas.depth * unit

    profile1 = make_profile_from_geom(eas.swept_area)
    _profile2 = make_profile_from_geom(eas.end_swept_area)
    # Placed with the profile's own normal (z), not with `unit`: an oblique
    # loft displaces the end section, it does not tilt it. Both sections stay
    # parallel to the profile plane.
    profile2 = transform_shape_to_pos(_profile2, p2, z, Direction(1, 0, 0))

    wires1 = list(TopologyExplorer(profile1).wires())
    wires2 = list(TopologyExplorer(profile2).wires())
    geo_so.reject_unmatched_holes(len(wires1) - 1, len(wires2) - 1)
    shape = None
    for wire1, wire2 in zip(wires1, wires2):  # the outline first, then its holes
        ts = BRepOffsetAPI_ThruSections(True)
        ts.AddWire(wire1)
        ts.AddWire(wire2)
        ts.Build()
        shape = ts.Shape() if shape is None else BRepAlgoAPI_Cut(shape, ts.Shape()).Shape()
    return transform_shape_to_pos(shape, eas.position.location, eas.position.axis, eas.position.ref_direction)


def make_extruded_area_shape_from_geom(eas: geo_so.ExtrudedAreaSolid) -> TopoDS_Shape | TopoDS_Solid:
    profile = make_profile_from_geom(eas.swept_area)

    # Build direction is always Z
    vec = Direction(0, 0, 1) * eas.depth
    eas_shape = occBrep.BRepPrimAPI_MakePrism(profile, gp_Vec(*vec)).Shape()

    # Transform to correct position before returning
    return transform_shape_to_pos(eas_shape, eas.position.location, eas.position.axis, eas.position.ref_direction)


def make_revolved_area_shape_from_geom(ras: geo_so.RevolvedAreaSolid) -> TopoDS_Shape | TopoDS_Solid:
    profile = make_profile_from_geom(ras.swept_area)

    # Transform 2d profile to position before revolving the shape
    profile = transform_shape_to_pos(profile, ras.position.location, ras.position.axis, ras.position.ref_direction)

    rev_axis = gp_Ax1(gp_Pnt(*ras.axis.location), gp_Dir(*ras.axis.axis))
    ras_shape = occBrep.BRepPrimAPI_MakeRevol(profile, rev_axis, math.radians(ras.angle)).Shape()

    return ras_shape


def make_torus_from_geom(torus: geo_so.Torus) -> TopoDS_Shape | TopoDS_Solid:
    """A full torus about ``position.axis``, of ``major_radius`` and ``minor_radius``.

    STEP AP242 ``torus``; there is no IFC CSG equivalent, which is why the
    solid carries the STEP attribute names.

    ``Axis1Placement`` fixes the axis but not a direction in the plane normal
    to it, and a full revolution does not need one: every starting direction
    gives the same solid. A PARTIAL sweep does need one, and that is a
    ``RevolvedAreaSolid`` of a ``CircleProfileDef`` rather than this -- its
    ``position`` says where the arc starts, which is exactly the information a
    torus has nowhere to put.

    ``minor_radius`` may equal or exceed ``major_radius``; OCC builds the
    self-intersecting spindle form rather than refusing, and that is the
    surface STEP describes.
    """
    axis = torus.position.axis
    direction = gp_Dir(0, 0, 1) if axis is None else gp_Dir(*axis)
    frame = gp_Ax2(gp_Pnt(*torus.position.location), direction)
    return occBrep.BRepPrimAPI_MakeTorus(frame, torus.major_radius, torus.minor_radius).Shape()


def make_faceted_brep_from_geom(brep: geo_so.FacetedBrep) -> TopoDS_Shape | TopoDS_Solid:
    """Build a faceted B-rep: the outer closed shell becomes a solid, and each inner void shell
    is made solid and cut out."""
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut

    solid = _closed_solid_from_shell(brep.outer)
    for void in brep.voids:
        solid = BRepAlgoAPI_Cut(solid, _closed_solid_from_shell(void)).Shape()
    return solid


def make_advanced_brep_from_geom(brep: geo_so.AdvancedBrep) -> TopoDS_Shape | TopoDS_Solid:
    """An AdvancedBrep's outer shell, sewn and made an outward solid (see _closed_solid_from_shell)."""
    return _closed_solid_from_shell(brep.outer)


def _closed_solid_from_shell(shell) -> TopoDS_Solid:
    """A ClosedShell as a SOLID a boolean can use: its faces SEWN (shared edges, not one free
    edge per face, which is what the shell builder alone gives), made a solid and oriented
    outward whichever way the faces were wound. Unsewn and unoriented, a box minus a faceted
    cube came out inside out and a faceted cube with a reversed winding measured -1."""
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_Sewing
    from OCC.Core.BRepCheck import BRepCheck_Analyzer
    from OCC.Core.BRepLib import breplib
    from OCC.Core.TopAbs import TopAbs_SHELL
    from OCC.Core.TopExp import TopExp_Explorer
    from OCC.Core.TopoDS import topods

    from ada.occ.geom.surfaces import make_closed_shell_from_geom

    sewing = BRepBuilderAPI_Sewing(1e-7)
    sewing.Add(make_closed_shell_from_geom(shell))
    sewing.Perform()
    explorer = TopExp_Explorer(sewing.SewedShape(), TopAbs_SHELL)
    if not explorer.More():
        raise ValueError("faceted B-rep: its faces do not sew into a shell")
    solid = BRepBuilderAPI_MakeSolid(topods.Shell(explorer.Current())).Solid()
    breplib.OrientClosedSolid(solid)
    if (
        any(len(getattr(face, "bounds", ())) > 1 for face in shell.cfs_faces)
        and not BRepCheck_Analyzer(solid).IsValid()
    ):
        return _solid_from_partition(shell, solid)
    return solid


def _solid_from_partition(shell, sewn) -> TopoDS_Shape | TopoDS_Solid:
    """The solid the faces of ``shell`` bound, found by splitting them against each other, or ``sewn`` when they bound
    none. Sewing joins whole edges: where a hole runs along the outline of its face, or walls overlap, it leaves a
    solid that is invalid and has a wrong volume."""
    from ada.geom.booleans import BoolOpEnum
    from ada.occ.backend import OccBackend
    from ada.occ.geom.surfaces import make_closed_shell_from_geom

    backend = OccBackend()
    cells = backend.make_volumes_from_faces(backend.faces(make_closed_shell_from_geom(shell)))
    if not cells:
        return sewn
    solid = cells[0]
    for other in cells[1:]:
        solid = backend.boolean(BoolOpEnum.UNION, solid, other)
    return solid


def make_swept_disk_solid_from_geom(sds: geo_so.SweptDiskSolid) -> TopoDS_Shape | TopoDS_Solid:
    """Sweep a circular (or annular) disk along the directrix — the pipe/rod primitive.

    The disk profile is placed at the spine start, normal to the start tangent; PipeShell
    keeps it perpendicular along the spine. An inner radius is swept the same way and cut out
    to leave a tube."""
    from OCC.Core.BRep import BRep_Tool
    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCC.Core.BRepBuilderAPI import BRepBuilderAPI_MakeEdge, BRepBuilderAPI_MakeWire
    from OCC.Core.BRepTools import BRepTools_WireExplorer
    from OCC.Core.gp import gp_Ax2, gp_Circ, gp_Dir, gp_Pnt, gp_Vec

    spine = make_wire_from_curve(sds.directrix)

    # Start point + tangent of the spine (a circle is rotationally symmetric, so the
    # tangent's sign is irrelevant — only the plane it defines matters).
    first_edge = BRepTools_WireExplorer(spine).Current()
    curve, f0, _ = BRep_Tool.Curve(first_edge)
    p0 = gp_Pnt()
    d0 = gp_Vec()
    curve.D1(f0, p0, d0)
    disk_axis = gp_Ax2(p0, gp_Dir(d0))

    def _disk_wire(r: float):
        edge = BRepBuilderAPI_MakeEdge(gp_Circ(disk_axis, r)).Edge()
        return BRepBuilderAPI_MakeWire(edge).Wire()

    def _sweep(profile_wire):
        pipe_builder = BRepOffsetAPI_MakePipeShell(spine)
        pipe_builder.SetTransitionMode(BRepBuilderAPI_RoundCorner)
        pipe_builder.Add(profile_wire, True, False)
        pipe_builder.Build()
        pipe_builder.MakeSolid()
        return pipe_builder.Shape()

    solid = _sweep(_disk_wire(sds.radius))
    if sds.inner_radius:
        solid = BRepAlgoAPI_Cut(solid, _sweep(_disk_wire(sds.inner_radius))).Shape()
    return solid


def _swept_area_profile_is_2d(profile) -> bool:
    """True when the swept profile is a genuine 2D section living in its own local XY plane
    (its boundary points are 2D). That is the :class:`BeamCurved` case, where the profile is a
    flat section and ``fixed_reference`` frames it upright along the directrix.

    :class:`PrimSweep` instead bakes the profile's orientation into 3D boundary points (len 3,
    e.g. the section rotated into the YZ plane) — those are already placed in space, so they
    must be swept as authored (PipeShell), not reframed. Reframing a pre-oriented 3D profile
    double-orients it and yields a torn, non-watertight shell.

    A centred ``Circle`` outline (a tube or a round bar) is a flat section too."""
    from ada.geom.sweep_frames import swept_area_is_planar_2d

    return swept_area_is_planar_2d(profile)


def _make_fixed_ref_pipeshell_shape(frs: geo_so.FixedReferenceSweptAreaSolid) -> TopoDS_Shape:
    """Fixed-reference sweep via PipeShell — the historical path, retained for sweeps whose
    profile is already oriented in 3D (``PrimSweep``, whose ``swept_area`` carries 3D boundary
    points) and for alignment (``GradientCurve`` directrix) road/rail sweeps. ``position``
    places the whole body. A flat 2D ``BeamCurved`` section instead goes through
    :func:`make_fixed_reference_swept_area_shape_from_geom`'s framed loft."""
    spine = make_wire_from_curve(frs.directrix)

    profile_face = make_profile_from_geom(frs.swept_area)

    # Extract the outer wire from the profile face
    profile_wire = list(TopologyExplorer(profile_face).wires())[0]

    # Use PipeShell for better handling of 90-degree bends
    pipe_builder = BRepOffsetAPI_MakePipeShell(spine)

    # Set frenet frame algorithm for better orientation around bends
    # BRepBuilderAPI_RoundCorner
    # BRepBuilderAPI_RightCorner
    pipe_builder.SetTransitionMode(BRepBuilderAPI_RoundCorner)

    # Add the wire profile (not the face)
    pipe_builder.Add(profile_wire, True, False)  # with contact and correction

    pipe_builder.Build()
    try:
        pipe_builder.MakeSolid()
    except RuntimeError as e:
        # An open/non-closable sweep (e.g. a sampled alignment spine) still
        # yields a valid shell — renderable and exportable — so degrade to it
        # rather than dropping the body.
        logger.warning(f"FixedReferenceSweptAreaSolid: MakeSolid failed ({e}); exporting the swept shell")
    swept_solid = pipe_builder.Shape()

    location = frs.position.location.tolist()

    # Then translate to final position
    trsf_to_pos = gp_Trsf()
    trsf_to_pos.SetTranslation(gp_Vec(*location))
    transformed_solid = BRepBuilderAPI_Transform(swept_solid, trsf_to_pos, True, True).Shape()
    return transformed_solid


def _profile_char_len(profile_wire) -> float:
    """The largest in-plane extent of the section wire — the length scale below which two
    swept sections are ~coincident and their ruled band degenerates. Used to size the
    station-decimation epsilon so it tracks the actual profile rather than a magic constant."""
    from OCC.Core.Bnd import Bnd_Box
    from OCC.Core.BRepBndLib import brepbndlib

    bb = Bnd_Box()
    brepbndlib.Add(profile_wire, bb)
    xmn, ymn, zmn, xmx, ymx, zmx = bb.Get()
    return max(xmx - xmn, ymx - ymn, zmx - zmn)


def _decimate_stations(origins, dir_x, dir_y, profile_char: float) -> list[int]:
    """Indices of the directrix stations to loft through, dropping the redundant
    near-coincident samples a dense-fillet directrix carries while keeping every real bend.

    A station is kept when it is more than ``eps`` from the last kept station (``eps`` a small
    fraction of the profile size — the scale at which a ruled band between two sections
    degenerates) OR the tangent has turned past ``angle_tol`` since the last kept station. The
    angle guard means a bend is always sampled (curved fillets survive any ``eps``); the
    distance guard removes the near-coincident arc samples that make ThruSections raise
    StdFail_NotDone. The endpoints are always kept. Shared with the adacpp builder
    (``ada.geom.sweep_frames.decimate_stations``)."""
    from ada.geom.sweep_frames import decimate_stations

    return decimate_stations(origins, dir_x, dir_y, profile_char)


def make_fixed_reference_swept_area_shape_from_geom(frs: geo_so.FixedReferenceSweptAreaSolid) -> TopoDS_Shape:
    """Sweep ``swept_area`` along ``directrix`` keeping the profile un-twisted relative to
    ``fixed_reference`` (world "up"), so a box/channel section stays upright and follows the
    curve — the OCC analogue of :class:`BeamCurved`'s solid_geom.

    For a general (non-alignment) directrix — a plain IndexedPolyCurve / polyline / arc, e.g. a
    routed duct or cable-tray run — this frames the directrix with the SAME convention as the
    NGEOM/libtess2 stream path (``ada.cadit.ngeom.serialize.general_directrix_frames``): the
    sampled directrix points are absolute world-space station origins (``position`` is ignored,
    exactly as the stream serializer passes an identity placement), the profile's local +x maps
    to the lateral ``tangent x up`` and local +y to the in-plane up. The profile section is
    placed at every station via that frame and lofted (ruled ThruSections) into the swept solid,
    ringing straight between stations just like libtess2 does — so OCC and libtess2 agree.

    A pre-oriented 3D profile (``PrimSweep``) or an alignment ``GradientCurve`` directrix
    (clothoid/vertical-gradient road/rail sweep) keeps the historical PipeShell path, where
    ``position`` places the whole body."""
    import numpy as np
    from OCC.Core.BRepOffsetAPI import BRepOffsetAPI_ThruSections
    from OCC.Core.TopoDS import topods

    import ada.geom.curves as geo_cu
    from ada.cadit.ngeom.serialize import general_directrix_frames

    if isinstance(frs.directrix, geo_cu.GradientCurve) or not _swept_area_profile_is_2d(frs.swept_area):
        return _make_fixed_ref_pipeshell_shape(frs)

    pre = getattr(frs, "precomputed_frames", None)
    if pre is not None:
        # Frames computed CONTINUOUSLY across a segmented run (see
        # FixedReferenceSweptAreaSolid.precomputed_frames): use directly so OCC
        # frames each segment identically to the stream path.
        origins, dir_x, dir_y = (np.asarray(a, dtype=float) for a in pre)
    else:
        try:
            origins, dir_x, dir_y = general_directrix_frames(frs.directrix, frs.fixed_reference)
        except Exception as e:
            # A directrix the shared sampler can't turn into stations (e.g. a top-level
            # BSplineCurveWithKnots axis — unsupported on the libtess2 stream path too). Raise
            # NotImplementedError so the tessellator's documented stream fallback still fires,
            # matching the pre-existing control flow, rather than hard-failing the object.
            raise NotImplementedError(f"FixedReferenceSweptAreaSolid: unsupported directrix ({e})") from e
    if len(origins) < 2:
        raise NotImplementedError("FixedReferenceSweptAreaSolid: general directrix has < 2 stations")

    from OCC.Core.BRepAlgoAPI import BRepAlgoAPI_Cut
    from OCC.Core.BRepTools import breptools

    profile_face = make_profile_from_geom(frs.swept_area)
    # The outer wire is lofted into the solid; every other wire is a void (a tube's bore, a box
    # section's inside), lofted through the same stations and cut out below.
    profile_wire = breptools.OuterWire(topods.Face(profile_face))
    void_wires = [w for w in TopologyExplorer(profile_face).wires() if not w.IsSame(profile_wire)]

    # The shared sampler tessellates every arc of the directrix into many closely-spaced
    # stations (a tight fillet becomes dozens of points ~1 profile-thickness apart). Feeding
    # all of those to ThruSections as section wires makes the ruled loft raise StdFail_NotDone:
    # consecutive near-coincident sections form near-zero-area ruled patches that OCC cannot
    # fit through. libtess2 rings straight between the same dense stations without a global
    # surface fit, so it is unaffected — that is why the tray renders there but is skipped here.
    #
    # Decimate to well-separated sections before lofting: keep a station only if it is more
    # than ``eps`` (a fraction of the profile's own size — the scale that governs when a ruled
    # band degenerates) from the last kept station, OR the tangent has turned past a small
    # angle since then. The angle guard preserves every bend regardless of ``eps`` (so the
    # fillets stay curved and cannot collapse to a chord), while the distance guard drops the
    # redundant near-coincident arc samples that break the loft. The retained sections are the
    # same frames the stream path uses, so the swept extent/orientation is identical.
    char_len = _profile_char_len(profile_wire)
    keep = _decimate_stations(origins, dir_x, dir_y, char_len)
    stations = (origins[keep], dir_x[keep], dir_y[keep])

    # Loft the profile through a copy placed at every kept station. Placing local +z along the
    # station normal (dir_x x dir_y) and local +x along dir_x makes the gp_Ax3-derived local +y
    # come out as dir_y (up) — so local (u, v) -> u*dir_x + v*dir_y, matching the stream path.
    def loft(wire, o, dx, dy):
        thru = BRepOffsetAPI_ThruSections(True, True)  # isSolid=True (cap ends), isRuled=True
        for i in range(len(o)):
            normal = np.cross(dx[i], dy[i])
            section = transform_shape_to_pos(wire, Point(*o[i]), Direction(*normal), Direction(*dx[i]))
            thru.AddWire(topods.Wire(section))
        thru.Build()
        if not thru.IsDone():
            raise NotImplementedError(
                "FixedReferenceSweptAreaSolid: ruled loft could not build a valid solid "
                f"from {len(o)} sections (general directrix)"
            )
        return thru.Shape()

    shape = loft(profile_wire, *stations)
    if void_wires:
        from ada.geom.sweep_frames import extend_stations

        # Void cutters run past both ends so their caps are not coplanar with the solid's.
        cut_stations = extend_stations(*stations, 0.05 * char_len)
        for wire in void_wires:
            shape = BRepAlgoAPI_Cut(shape, loft(wire, *cut_stations)).Shape()
    return shape
