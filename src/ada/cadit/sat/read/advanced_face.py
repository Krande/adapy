from __future__ import annotations

import ada.geom.curves as geo_cu
import ada.geom.surfaces as geo_su
from ada import Direction, Point
from ada.cadit.sat.exceptions import ACISReferenceDataError, ACISUnsupportedSurfaceType
from ada.cadit.sat.read.bsplinesurface import create_bsplinesurface_from_sat
from ada.cadit.sat.read.curves import iter_loop_coedges
from ada.cadit.sat.read.sat_entities import AcisRecord
from ada.geom.inner_edges import edge_key, loops_apart, without_inner_edges


def _face_world_bbox(face_record: AcisRecord) -> tuple[float, float, float, float, float, float] | None:
    """Extract the SAT face record's declared 3D world bbox.

    ACIS face records carry a bbox flagged by ``T`` followed by 6 floats
    (xmin ymin zmin xmax ymax zmax). Returns ``None`` if the flag isn't
    present or the 6 floats can't be parsed — caller treats that as
    "no bbox" and skips the sanity check rather than failing.
    """
    chunks = face_record.chunks
    try:
        idx = chunks.index("T")
    except ValueError:
        return None
    nums = chunks[idx + 1 : idx + 7]
    if len(nums) != 6:
        return None
    try:
        f = [float(x) for x in nums]
    except (TypeError, ValueError):
        return None
    return (f[0], f[1], f[2], f[3], f[4], f[5])


def _spline_surface_cp_bbox(surface) -> tuple[float, float, float, float, float, float] | None:
    cps = getattr(surface, "control_points_list", None)
    if not cps:
        return None
    xs, ys, zs = [], [], []
    for row in cps:
        for cp in row:
            xs.append(cp[0])
            ys.append(cp[1])
            zs.append(cp[2])
    if not xs:
        return None
    return (min(xs), min(ys), min(zs), max(xs), max(ys), max(zs))


def _bboxes_disjoint(a, b, tol: float = 1e-3) -> bool:
    """Two AABBs are disjoint when they don't overlap on at least one axis.

    Uses a small tolerance to absorb floating-point edge cases where the
    surface and face bboxes touch exactly (legitimate — surface trimmed
    to the face's perimeter).
    """
    return (
        a[3] < b[0] - tol
        or b[3] < a[0] - tol
        or a[4] < b[1] - tol
        or b[4] < a[1] - tol
        or a[5] < b[2] - tol
        or b[5] < a[2] - tol
    )


def get_face_bound(acis_record: AcisRecord) -> list[geo_su.FaceBound]:
    """Gets the outer edge loop from the SAT object data.

    A face's loops are a linked list — ``loop.chunks[6]`` points to the next loop, ``chunks[7]``
    to the loop's first coedge, and ``chunks[16]`` is the loop kind (``periphery`` = outer boundary,
    ``hole`` = inner). The outer boundary is usually first, but ACIS sometimes orders a *degenerate*
    hole loop ahead of it: a single zero-length, curve-less coedge marking a surface singularity
    (its two vertices are the same point). ``iter_loop_coedges`` correctly steps over that coedge, so
    reading only the face's first loop then yields an empty wire and the whole plate fails to build
    (``build_advanced_face: wire build failed``) — dropping a valid plate.

    Walk the chain and take every loop that carries edges: the outer boundary first -- the
    ``periphery`` loop if one is marked, else the loop whose box encloses all the others -- then
    the holes, each as authored (ACIS runs a hole against the outer loop, which is the winding the
    face builders expect of an inner bound). A face with one real loop is the single bound it
    always was. Measured on a GeniE V9.3 plate with a circular hole: the face is a ``periphery``
    loop of 4 lines plus an ``unknown`` loop of one closed NURBS edge, and reading only the first
    dropped the hole. Several loops with none marked and none enclosing the others is refused
    (:class:`ACISReferenceDataError`) rather than guessed.

    An edge inside the face, where another plate stands on it, is in a loop there and back. It bounds
    nothing and is left out; the writer finds it again from the plate that stands there.
    """
    loop_ptr = acis_record.chunks[7]
    seen: set[str] = set()
    loops: list[tuple[AcisRecord | None, list]] = []
    is_flat = acis_record.sat_store.get(acis_record.chunks[10]).type == "plane-surface"

    while loop_ptr and loop_ptr != "$-1" and loop_ptr not in seen:
        seen.add(loop_ptr)
        loop_rec = acis_record.sat_store.get(loop_ptr)
        if loop_rec is None:
            break
        edges = list(iter_loop_coedges(loop_rec))
        if is_flat:
            apart = [[edges[i] for i in loop] for loop in loops_apart([edge_key(oe) for oe in edges])]
        else:
            apart = [without_inner_edges(edges)]
        # what the record says of its loop (kind, box) holds for the whole of it only
        rec = loop_rec if len(apart) == 1 else None
        loops += [(rec, loop) for loop in apart if loop]
        loop_ptr = loop_rec.chunks[6]

    if len(loops) <= 1:
        return [geo_su.FaceBound(bound=geo_cu.EdgeLoop(loops[0][1] if loops else []), orientation=True)]

    outer = next((i for i, (rec, _e) in enumerate(loops) if rec is not None and _loop_kind(rec) == "periphery"), None)
    if outer is None:
        boxes = [_loop_box(rec, edges) for rec, edges in loops]
        enclosing = [i for i, b in enumerate(boxes) if all(_box_encloses(b, o) for o in boxes)]
        if len(enclosing) != 1:
            raise ACISReferenceDataError(
                f"face {acis_record.chunks[0]}: {len(loops)} loops, none marked periphery and none enclosing the others"
            )
        outer = enclosing[0]
    ordered = [loops[outer]] + [lp for i, lp in enumerate(loops) if i != outer]
    return [geo_su.FaceBound(bound=geo_cu.EdgeLoop(edges), orientation=True) for _rec, edges in ordered]


def _loop_kind(loop_rec: AcisRecord) -> str | None:
    """``periphery`` / ``hole`` / ``unknown`` as the loop record states it, if it does."""
    for token in loop_rec.chunks[9:]:
        if token in ("periphery", "hole", "unknown"):
            return token
    return None


def _loop_box(loop_rec: AcisRecord | None, edges: list) -> tuple[float, ...]:
    """The loop's box: the record's own when it carries one (``T`` + 6 reals), else its corners'."""
    chunks = [] if loop_rec is None else loop_rec.chunks
    if len(chunks) > 16 and chunks[9] == "T":
        try:
            return tuple(float(x) for x in chunks[10:16])
        except ValueError:
            pass
    pts = [tuple(float(c) for c in p) for oe in edges for p in (oe.start, oe.end)]
    return (*(min(p[k] for p in pts) for k in range(3)), *(max(p[k] for p in pts) for k in range(3)))


def _box_encloses(a, b, tol: float = 1e-9) -> bool:
    return all(a[k] <= b[k] + tol for k in range(3)) and all(a[k + 3] >= b[k + 3] - tol for k in range(3))


class ConeRecord:
    """The fields of an ACIS ``cone-surface`` record (SAT R10 ``cone::restore_data``).

    ``cone-surface $-1 -1 -1 $-1 <centre> <axis> <major> <ratio> <range> <sine> <cosine>
    <u scale> <forward|reversed> <subset range>``: the base ellipse (centre, unit normal along
    the cone axis, major axis whose length is the base radius, minor/major ratio, and the
    curve's subset interval -- ``I I`` or ``F <real>`` per end), the sine and cosine of the half
    angle, the u parameter scale, whether u is reversed, and the surface's subset intervals.
    GeniE writes a rolled or swept cylindrical shell this way: ``cylinder_shell`` holds ``0 0 0
    0 0 1 1 0 0 1 I I 0 1 1 forward I I I I`` (radius 1 about +z), and a circular arc swept
    along a line ``1 -0.75 0 0 0 1 -1 0.75 0 1 I I 0 -1 1.25 forward I I I I`` (radius 1.25,
    cosine -1).
    """

    def __init__(self, record: AcisRecord):
        c = record.chunks
        self.centre = tuple(float(x) for x in c[6:9])
        self.axis = tuple(float(x) for x in c[9:12])
        self.major = tuple(float(x) for x in c[12:15])
        self.ratio = float(c[15])
        i = 16
        for _ in range(2):
            if c[i] == "F":
                i += 2
            elif c[i] == "I":
                i += 1
            else:
                raise ACISUnsupportedSurfaceType(f"cone-surface {c[0]}: unreadable curve interval at {c[i]!r}")
        self.sine = float(c[i])
        self.cosine = float(c[i + 1])
        self.u_scale = float(c[i + 2])
        self.u_sense = c[i + 3]


def get_cylindrical_surface(record: AcisRecord) -> geo_su.CylindricalSurface:
    """A circular-cylinder ``cone-surface`` as a :class:`~ada.geom.surfaces.CylindricalSurface`.

    A cylinder is the cone with a zero half angle (sine 0) on a circular base (ratio 1); the
    radius is the major axis' length and the reference direction its direction, so ``u = 0``
    is where ACIS has it. Anything else -- a true cone, an elliptic base, a reversed u -- is
    refused by name: no GeniE twin pins how those parameterise or which way they face.

    The cosine's sign is not geometry but the side the surface faces, and is carried by
    :func:`get_face_same_sense`.
    """
    cone = ConeRecord(record)
    name = record.chunks[0]
    if cone.sine != 0.0 or abs(cone.cosine) != 1.0:
        raise ACISUnsupportedSurfaceType(f"cone-surface {name}: a true cone (sine {cone.sine}) is not read")
    if cone.ratio != 1.0:
        raise ACISUnsupportedSurfaceType(f"cone-surface {name}: an elliptic cylinder (ratio {cone.ratio}) is not read")
    if cone.u_sense != "forward":
        raise ACISUnsupportedSurfaceType(f"cone-surface {name}: u parameter {cone.u_sense!r} is not read")
    major = Direction(*cone.major)
    return geo_su.CylindricalSurface(
        position=geo_su.Axis2Placement3D(
            location=Point(*cone.centre), axis=Direction(*cone.axis), ref_direction=major.get_normalized()
        ),
        radius=float(major.get_length()),
    )


def get_face_surface(face_record: AcisRecord) -> geo_su.SURFACE_GEOM_TYPES | geo_su.Plane:
    face_surface_record = face_record.sat_store.get(face_record.chunks[10])
    if face_surface_record.type == "spline-surface":
        face_surface = create_bsplinesurface_from_sat(face_surface_record)
        # Sanity-check: when an exppc-wrapped spline-surface is peeled to
        # its inner exactsur, the inner surface can be a *neighbouring*
        # patch (sharing one edge with the actual face) rather than the
        # surface this face uses. The 3D bbox of the inner exactsur's
        # control points then doesn't overlap the face's declared bbox
        # at all. Building an OCC face on this mismatched surface yields
        # garbage when the wire's pcurves UV-evaluate outside the
        # surface's parameter domain (extrapolation produces a 10-30 m
        # blown-up mesh). Reject the AdvancedFace at the source so the
        # upstream flat-plate fallback path handles these — much cleaner
        # than trying to detect the corruption downstream.
        face_bbox = _face_world_bbox(face_record)
        surf_bbox = _spline_surface_cp_bbox(face_surface)
        if face_bbox is not None and surf_bbox is not None and _bboxes_disjoint(surf_bbox, face_bbox):
            raise ACISReferenceDataError(
                "spline surface CP bbox disjoint from face bbox " "(exppc peel landed on neighbouring surface)"
            )
    elif face_surface_record.type == "plane-surface":
        pos = Point(*[float(x) for x in face_surface_record.chunks[6:9]])
        normal = Direction(*[float(x) for x in face_surface_record.chunks[9:12]])
        ref_dir = Direction(*[float(x) for x in face_surface_record.chunks[12:15]])
        face_surface = geo_su.Plane(position=geo_su.Axis2Placement3D(location=pos, axis=normal, ref_direction=ref_dir))
    elif face_surface_record.type == "cone-surface":
        face_surface = get_cylindrical_surface(face_surface_record)
    else:
        raise NotImplementedError(f"Unsupported surface type: {face_surface_record.type}")

    if face_surface is None:
        raise NotImplementedError(f"Unabal to create surface from {face_surface_record}")

    return face_surface


def create_planar_face_from_sat(face_record: AcisRecord) -> geo_su.ClosedShell:
    """Creates a PlanarFace from the SAT object data."""
    bounds = get_face_bound(face_record)
    face_surface = get_face_surface(face_record)
    if len(bounds) < 1:
        raise NotImplementedError(f"No bounds found for {face_record}")

    if len(bounds) > 1:
        raise NotImplementedError(f"Multiple bounds found for {face_record}")

    return geo_su.ClosedShell([geo_su.FaceSurface(bounds, face_surface, same_sense=True)])


def get_face_same_sense(face_record: AcisRecord) -> bool:
    """Does the face's normal agree with its surface's natural one?

    ACIS splits this across two records: the ``face`` carries a
    forward/reversed sense, and a ``spline-surface`` carries one of its own,
    so the face normal is the composition of the two. IFC's ``SameSense`` is
    that composition, which is what the OCC builder and the IFC/STEP writers
    already consume.

    This used to be hardcoded True, which is a claim rather than a reading: a
    Genie export writes ``reversed`` on 1248 of 4532 spline surfaces and on 112
    plane faces, and every one of those came back with its normal flipped.
    """
    face_sense = face_record.chunks[11] if len(face_record.chunks) > 11 else "forward"
    surface_record = face_record.sat_store.get(face_record.chunks[10])
    # A plane-surface has no sense of its own (its normal is a vector it
    # states outright); a spline-surface carries one, and a cone-surface says it
    # with the sign of its cosine.
    surface_sense = "forward"
    if surface_record.type == "spline-surface" and len(surface_record.chunks) > 6:
        if surface_record.chunks[6] in ("forward", "reversed"):
            surface_sense = surface_record.chunks[6]
    elif surface_record.type == "cone-surface":
        # A negative cosine turns the normal towards the axis. Measured on GeniE V9.3
        # meshes of two forward faces with sense flag true: the cylinder with cosine 1
        # meshes with its element normals pointing away from the axis (1 of 1), the
        # swept arc with cosine -1 towards it (2 of 2).
        surface_sense = "forward" if ConeRecord(surface_record).cosine > 0 else "reversed"
    return (face_sense == "forward") == (surface_sense == "forward")


def create_advanced_face_from_sat(face_record: AcisRecord) -> geo_su.AdvancedFace:
    """Creates an AdvancedFace from the SAT object data."""
    same_sense = get_face_same_sense(face_record)
    bounds = get_face_bound(face_record)

    face_surface = get_face_surface(face_record)

    if len(bounds) < 1:
        raise NotImplementedError(f"No bounds found for {face_record}")

    if face_surface is None:
        raise NotImplementedError(f"No face surface found for {face_record}")

    return geo_su.AdvancedFace(
        bounds=bounds,
        face_surface=face_surface,
        same_sense=same_sense,
    )
