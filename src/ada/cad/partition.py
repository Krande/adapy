"""Kernel verbs for cell partitioning and hex meshing, and the ``PartitionState`` they drive.

The partition and hex-mesh code (``ada.fem.hexpipe``) asks every geometric question through
``ada.cad.CadBackend``: it never imports gmsh's OCC API, pythonocc or ``adacpp.cad``. This
module holds what those verbs return (plain dataclasses and numpy arrays, never kernel types),
the :class:`PartitionState` protocol, and :class:`GenericPartitionState`, a reference
implementation written only in backend verbs so any backend with ``fragment`` can run it.

Verbs a backend cannot answer raise ``NotImplementedError`` naming the backend and the missing
kernel feature, never a silent fallback to another kernel. :data:`PARTITION_METHODS` lists them
all; the contract test (``tests/core/cad/test_backend_partition_contract.py``) runs each one on
every available backend and lists each backend's gaps explicitly.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, Sequence, runtime_checkable

if TYPE_CHECKING:
    import numpy as np

    from ada.cad import CadBackend, ShapeHandle

#: Point classification codes returned by ``CadBackend.classify_points`` (int8).
POINT_OUT, POINT_IN, POINT_ON, POINT_UNKNOWN = 0, 1, 2, 3
#: OCCT's TopAbs_State order (IN=0, OUT=1, ON=2, UNKNOWN=3) mapped to the codes above.
TOPABS_TO_POINT = (POINT_IN, POINT_OUT, POINT_ON, POINT_UNKNOWN)

#: The CadBackend verbs added for the partition and hex mesher (hexpipe stage 1).
PARTITION_METHODS = (
    "deserialize_brep",
    "fragment",
    "split_by_plane",
    "plane_section",
    "extrude",
    "face_from_loops",
    "solid_from_faces",
    "mass_props",
    "classify_points",
    "face_infos",
    "edge_infos",
    "edge_samples",
    "check_shape",
    "shares_face",
    "shell_closed",
    "max_tolerance",
    "heal",
    "tighten_tolerance",
    "defeature",
    "partition_state",
    # hexpipe stage 5 (conformity)
    "copy_shapes",
    "fuse_unify",
    "serialize_cells",
    "deserialize_cells",
    # hexpipe adjustments (coplanar snap)
    "rebuild_planar_solid",
    "replace_face_plane",
    "replace_face_planes",
    # hexpipe input (faces and edges a boolean left split)
    "unify_same_domain",
)


@dataclass
class FragmentResult:
    """A general fuse of shapes: the distinct solid pieces, and for each piece the indices of the
    arguments it came from (more than one where arguments overlap)."""

    pieces: list
    origins: list[tuple[int, ...]]
    #: per argument, its pieces' indices in the kernel's image order (None: piece order). The order
    #: decides the ids a PartitionState issues when it adopts the images.
    per_arg: "list[list[int]] | None" = None

    def images(self, arg: int) -> list:
        """The pieces argument ``arg`` became."""
        return [self.pieces[k] for k in self.image_ids(arg)]

    def image_ids(self, arg: int) -> list[int]:
        """The indices (into ``pieces``) of the pieces argument ``arg`` became."""
        if self.per_arg is not None:
            return list(self.per_arg[arg]) if arg < len(self.per_arg) else []
        return [k for k, o in enumerate(self.origins) if arg in o]


@dataclass
class SectionResult:
    """A plane clipped to a solid: its faces, each face's boundary loops as (n, 3) vertex arrays
    (outer loop first), and the total area. Sliver faces are kept."""

    faces: list
    loops: list[list["np.ndarray"]]
    area: float


@dataclass
class MassProps:
    """Batched mass properties: ``volumes`` (n,), ``centroids`` (n, 3), ``bboxes`` (n, 6) as
    (xmin, ymin, zmin, xmax, ymax, zmax)."""

    volumes: "np.ndarray"
    centroids: "np.ndarray"
    bboxes: "np.ndarray"


@dataclass
class FaceInfo:
    """One face of a shape, by its index in ``CadBackend.faces(shape)``.

    ``kind`` is ``"plane"``, ``"cylinder"`` or ``"other"``. ``origin``/``normal`` are set for a
    plane; ``axis_origin``/``axis``/``radius`` for a cylinder when the backend can read them."""

    index: int
    kind: str
    area: float
    centroid: tuple[float, float, float]
    origin: tuple[float, float, float] | None = None
    normal: tuple[float, float, float] | None = None
    axis_origin: tuple[float, float, float] | None = None
    axis: tuple[float, float, float] | None = None
    radius: float | None = None


@dataclass
class EdgeInfo:
    """One edge of a shape, by its index in ``CadBackend.edges(shape)``. ``kind`` is ``"line"``,
    ``"circle"`` or ``"other"``; ``centre``/``radius`` are set for a circle."""

    index: int
    kind: str
    start: tuple[float, float, float]
    end: tuple[float, float, float]
    length: float
    mid: tuple[float, float, float]
    centre: tuple[float, float, float] | None = None
    radius: float | None = None


@dataclass
class ShapeCheck:
    """Validity summary: kernel validity, every shell closed (no free edge), the largest
    sub-shape tolerance, and the solid/shell/face counts."""

    valid: bool
    closed: bool
    max_tolerance: float
    solids: int
    shells: int
    faces: int

    @property
    def ok(self) -> bool:
        return self.valid and self.closed


@dataclass
class SplitResult:
    """The outcome of ``PartitionState.split``.

    ``status``: ``"ok"`` (adopted, or for a trial would be), ``"nosec"`` (the tool misses the
    cell), ``"refused"`` (a piece has an open shell or the volume is not conserved) or
    ``"failed"`` (the kernel raised). ``pieces`` are the new cell ids (empty unless adopted),
    ``volume_err`` the relative volume change, ``shapes`` the piece shapes when known."""

    status: str
    pieces: list[int] = field(default_factory=list)
    closed: bool = False
    volume_err: float = 0.0
    why: str = ""
    shapes: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@runtime_checkable
class PartitionState(Protocol):
    """A set of cells (solids) under stable integer ids, split and imprinted locally.

    Id rule: a cell keeps its id unless it splits; the pieces of a split cell take new ids
    continuing from the highest id issued. Operations touch a cell and its face neighbours (the
    cells sharing a face with it, the same face rather than a copy) only. ``min_rel`` > 0 refuses a
    split whose smallest piece is below ``min_rel`` x the cell's volume (no sliver piece).

    ``replace(olds, images)`` adopts a general fuse's images under the same rule (an old cell with
    one unshared image keeps its id; other images take new ids in order, once each); an old cell
    with no image is removed. ``face_count``/``face_area`` count the distinct faces of the cells
    (a shared face once; no ids: all cells); ``shared_face_area`` maps each face neighbour to the
    area of the faces the cell shares with it."""

    def ids(self) -> list[int]: ...
    def add(self, shape: "ShapeHandle") -> int: ...
    def shape(self, id: int) -> "ShapeHandle": ...
    def volume(self, id: int) -> float: ...
    def neighbours(self, id: int) -> list[int]: ...
    def split(
        self, id: int, tool: "ShapeHandle | Sequence[ShapeHandle]", trial: bool = False, min_rel: float = 0.0
    ) -> SplitResult: ...
    def split_plane(self, id: int, origin, normal, trial: bool = False, min_rel: float = 0.0) -> SplitResult: ...
    def imprint(self, ids: "Sequence[int] | None" = None, tolerance: float | None = None) -> dict[int, list[int]]: ...
    def tighten(self, id: int, target: float = 1e-7) -> float: ...
    def export(self) -> list[tuple[int, "ShapeHandle"]]: ...

    # conformity (hexpipe stage 5)
    def has(self, id: int) -> bool: ...
    def remove(self, id: int) -> None: ...
    def replace(self, olds: "Sequence[int]", images: "Sequence[Sequence[ShapeHandle]]") -> list[list[int]]: ...
    def bbox(self, id: int) -> tuple[float, ...]: ...
    def centroid(self, id: int) -> tuple[float, float, float]: ...
    def shared_face_area(self, id: int) -> dict[int, float]: ...
    def face_count(self, ids: "Sequence[int]" = ()) -> int: ...
    def face_area(self, ids: "Sequence[int]" = ()) -> float: ...


def unsupported(backend: Any, method: str, feature: str = "") -> NotImplementedError:
    """The ``NotImplementedError`` for a verb ``backend`` cannot answer, naming what is missing."""
    name = getattr(backend, "name", type(backend).__name__)
    detail = f" ({feature})" if feature else ""
    return NotImplementedError(f"{name}: {method} is not available{detail}")


class PartitionOpsNotImplemented:
    """Mixin for a backend without the partition verbs (solidcore until they land): every verb
    in :data:`PARTITION_METHODS` raises ``NotImplementedError`` naming the backend."""


def _make_unsupported(method: str):
    def _raise(self, *args, **kwargs):
        raise unsupported(self, method, "no partition verbs in this backend yet")

    _raise.__name__ = method
    return _raise


for _m in PARTITION_METHODS:
    setattr(PartitionOpsNotImplemented, _m, _make_unsupported(_m))


# --- helpers shared by the backends -------------------------------------------------------------


def _vec(p) -> tuple[float, float, float]:
    return (float(p[0]), float(p[1]), float(p[2]))


def segment_points(seg) -> tuple[str, list[tuple[float, float, float]]]:
    """A loop segment as ``("line", [a, b])`` or ``("arc", [start, mid, end])``.

    A segment is a pair of points (a line), a triple (an arc through its middle point) or an
    ``ada.geom.curves.ArcLine``."""
    if hasattr(seg, "midpoint"):
        return "arc", [_vec(seg.start), _vec(seg.midpoint), _vec(seg.end)]
    pts = [_vec(p) for p in seg]
    if len(pts) == 2:
        return "line", pts
    if len(pts) == 3:
        return "arc", pts
    raise ValueError(f"a loop segment is 2 points (line) or 3 (arc through its middle), got {len(pts)}")


def loops_plane(loops) -> tuple["np.ndarray", "np.ndarray", "np.ndarray"]:
    """(origin, unit normal, unit in-plane x) of planar loops (Newell's normal of the outer loop)."""
    import numpy as np

    pts = np.array([p for seg in loops[0] for p in segment_points(seg)[1]], dtype=float)
    n = np.zeros(3)
    for a, b in zip(pts, np.roll(pts, -1, axis=0)):
        n += np.cross(a, b)
    norm = np.linalg.norm(n)
    if norm < 1e-14:
        raise ValueError("face_from_loops: the outer loop is degenerate (no plane)")
    n /= norm
    x = pts[1] - pts[0]
    x -= n * np.dot(x, n)
    x /= np.linalg.norm(x)
    return pts[0], n, x


def rect_points(extent) -> list[tuple[float, float, float]]:
    """The 4 corners of the rectangle swept by segment [a, b] along v (``extent = (a, b, v)``)."""
    a, b, v = (_vec(p) for p in extent)
    return [a, b, tuple(b[i] + v[i] for i in range(3)), tuple(a[i] + v[i] for i in range(3))]


def generic_split_by_plane(backend, solid, origin, normal, extent=None, tolerance: float = 0.0) -> list:
    """``split_by_plane`` in backend verbs: fragment the solid with the plane clipped to it (or
    the rectangle ``extent``), keep the solid's pieces. A miss returns ``[solid]``."""
    if extent is not None:
        corners = rect_points(extent)
        off = max(abs(sum((c[i] - float(origin[i])) * float(normal[i]) for i in range(3))) for c in corners)
        if off > 1e-6 * (1.0 + max(abs(v) for c in corners for v in c)):
            raise ValueError("split_by_plane: the extent rectangle does not lie in the plane")
        tools = [backend.polygon_face(corners)]
    else:
        tools = backend.plane_section(solid, origin, normal).faces
    if not tools:
        return [solid]
    return backend.fragment([solid, *tools], tolerance).images(0)


def section_result(backend, faces: list) -> SectionResult:
    import numpy as np

    loops = [[np.array(backend.wire_points(w), dtype=float).reshape(-1, 3) for w in backend.wires(f)] for f in faces]
    return SectionResult(faces=list(faces), loops=loops, area=float(sum(backend.area(f) for f in faces)))


def generic_mass_props(backend, shapes: list) -> MassProps:
    import numpy as np

    n = len(shapes)
    vols = np.empty(n)
    cens = np.empty((n, 3))
    boxes = np.empty((n, 6))
    for i, s in enumerate(shapes):
        vols[i] = backend.volume(s)
        c = backend.center_of_mass(s)
        cens[i] = (float(c[0]), float(c[1]), float(c[2]))
        boxes[i] = backend.bbox(s)
    return MassProps(volumes=vols, centroids=cens, bboxes=boxes)


def generic_check_shape(backend, shape) -> ShapeCheck:
    shells = backend.shells(shape)
    return ShapeCheck(
        valid=bool(backend.is_valid(shape)),
        closed=bool(shells) and all(backend.shell_closed(s) for s in shells),
        max_tolerance=float(backend.max_tolerance(shape)),
        solids=len(backend.solids(shape)),
        shells=len(shells),
        faces=len(backend.faces(shape)),
    )


def surface_kind(type_name: str) -> str:
    t = str(type_name).lower()
    if "plan" in t:
        return "plane"
    if "cylind" in t:
        return "cylinder"
    return "other"


def generic_face_infos(backend, shape) -> list[FaceInfo]:
    out = []
    for i, f in enumerate(backend.faces(shape)):
        kind = surface_kind(backend.face_surface_type(f))
        c = backend.center_of_mass(f)
        info = FaceInfo(index=i, kind=kind, area=float(backend.area(f)), centroid=_vec(c))
        if kind == "plane":
            pl = backend.face_plane(f)
            if pl is not None:
                info.origin, info.normal = _vec(pl[0]), _vec(pl[1])
        out.append(info)
    return out


def edge_info_from_points(index: int, start, end, mid, length: float, rtol: float = 1e-7) -> EdgeInfo:
    """An EdgeInfo from an edge's ends, parametric midpoint and length: a ``line`` when the length is the
    chord and the midpoint lies on it, a ``circle`` when the arc through the three points has the edge's
    length (a closed edge: the circle with the start and the midpoint diametrically opposite), else ``other``."""
    import numpy as np

    a, b, m = (np.asarray(p, float) for p in (start, end, mid))
    tol = rtol * max(1.0, length)
    info = EdgeInfo(index, "other", _vec(a), _vec(b), float(length), _vec(m))
    chord = float(np.linalg.norm(b - a))
    if chord > tol and abs(length - chord) <= tol and np.linalg.norm(m - 0.5 * (a + b)) <= tol:
        info.kind = "line"
        return info
    if chord <= tol:  # closed: a full circle has its parametric midpoint opposite its start
        r, c = 0.5 * float(np.linalg.norm(m - a)), 0.5 * (a + m)
        arc = 2 * np.pi * r
    else:
        u, v = m - a, b - a
        w = np.cross(u, v)
        ww = float(w @ w)
        if ww <= tol * tol * max(1.0, chord) ** 2:
            return info
        c = a + (np.cross(w, u) * (v @ v) + np.cross(v, w) * (u @ u)) / (2 * ww)
        r = float(np.linalg.norm(a - c))
        half = np.arcsin(min(1.0, chord / (2 * r)))
        major = float((m - c) @ (0.5 * (a + b) - c)) < 0  # the midpoint beyond the centre: the long way round
        arc = r * (2 * np.pi - 2 * half if major else 2 * half)
    if r > tol and abs(arc - length) <= 1e-6 * max(1.0, length):
        info.kind, info.centre, info.radius = "circle", _vec(c), r
    return info


def samples_from_info(info: EdgeInfo, n: int, axis=None) -> "np.ndarray":
    """``n`` points at equal parameter steps along a line or circle edge, start to end (through its
    midpoint), from its :class:`EdgeInfo`. A line's and a circle's parameters are proportional to
    arc length, so the points are those of the curve's own parameter. Other curves raise."""
    import numpy as np

    a, b, m = (np.asarray(p, float) for p in (info.start, info.end, info.mid))
    t = np.linspace(0.0, 1.0, int(n))
    if info.kind == "line":
        return a[None, :] + t[:, None] * (b - a)[None, :]
    if info.kind == "circle" and info.centre is not None:
        c = np.asarray(info.centre, float)
        u, v = a - c, m - c
        r = float(np.linalg.norm(u))
        ax = np.cross(u, v)
        if float(np.linalg.norm(ax)) <= 1e-12 * max(r, 1e-9) ** 2:  # a closed circle: the midpoint opposite
            if axis is None:
                raise NotImplementedError("edge samples of a closed circle need its axis")
            ax = np.asarray(axis, float)
            ax = ax - (ax @ u) / (u @ u) * u
            ax = ax / np.linalg.norm(ax)
            w = np.cross(ax, u)
            ang = t * 2.0 * np.pi
        else:
            ax = ax / np.linalg.norm(ax)
            w = np.cross(ax, u)
            half = float(np.arctan2(v @ w, v @ u))  # start -> midpoint, the way the edge runs
            ang = t * 2.0 * half
        return c[None, :] + np.cos(ang)[:, None] * u[None, :] + np.sin(ang)[:, None] * w[None, :]
    raise NotImplementedError(f"edge samples of a {info.kind!r} curve need the backend's curve evaluator")


def generic_edge_samples(backend, shape, n: int = 5) -> list:
    """``CadBackend.edge_samples`` from ``edge_infos`` (lines and circles only). A closed circle takes
    its axis from the shape's planar face that holds it (or the cylinder it bounds)."""
    import numpy as np

    infos = backend.edge_infos(shape)
    faces = None
    out = []
    for info in infos:
        axis = None
        if info.kind == "circle" and np.linalg.norm(np.subtract(info.start, info.end)) <= 1e-9:
            faces = backend.face_infos(shape) if faces is None else faces
            c, a = np.asarray(info.centre, float), np.asarray(info.start, float)
            for f in faces:
                if f.kind == "plane" and f.normal is not None:
                    nn = np.asarray(f.normal, float)
                    o = np.asarray(f.origin if f.origin is not None else f.centroid, float)
                    if abs((c - o) @ nn) <= 1e-7 and abs((a - o) @ nn) <= 1e-7:
                        axis = nn
                        break
                if f.kind == "cylinder" and f.axis is not None and abs((a - c) @ np.asarray(f.axis, float)) <= 1e-7:
                    axis = np.asarray(f.axis, float)
                    break
        out.append(samples_from_info(info, n, axis))
    return out


def generic_solid_from_faces(backend, faces: list, tolerance: float = 1e-6):
    """The one solid a closed set of faces bounds (BOPAlgo_MakerVolume on either OCCT backend)."""
    vols = backend.make_volumes_from_faces(list(faces), tolerance)
    if len(vols) != 1:
        raise ValueError(f"solid_from_faces: the faces bound {len(vols)} volumes, expected exactly 1")
    return vols[0]


def polygon_newell(points) -> "np.ndarray":
    """Newell's (area-weighted) normal of a closed polygon: its length is twice the polygon's area."""
    import numpy as np

    p = np.asarray(points, dtype=float).reshape(-1, 3)
    return np.cross(p, np.roll(p, -1, axis=0)).sum(axis=0)


def generic_rebuild_planar_solid(backend, solid, moves, tolerance: float = 1e-7):
    """``CadBackend.rebuild_planar_solid`` in backend verbs.

    Every vertex of ``solid`` within ``tolerance`` of a move's old point goes to its new point. A face
    with a moved vertex must be a plane; it is rebuilt from its loops (outer first, holes kept) through
    the new positions: a straight edge follows its moved ends, a circular edge whose ends do not move
    is kept (as arcs through its own points). The faces without a moved vertex are kept as they are,
    and the solid is the one volume all the faces bound (``solid_from_faces``). A moved face that is
    not a plane, or a curved edge with a moved end, raises ``ValueError``: a surface or a curve would
    have to change shape."""
    import numpy as np

    old = np.asarray([m[0] for m in moves], dtype=float).reshape(-1, 3)
    new = np.asarray([m[1] for m in moves], dtype=float).reshape(-1, 3)
    if not len(old):
        return solid

    def _moved(p):
        d = np.linalg.norm(old - p, axis=1)
        k = int(np.argmin(d))
        return new[k] if d[k] <= tolerance else None

    def _near(a, b) -> bool:
        return float(np.linalg.norm(np.asarray(a, float) - np.asarray(b, float))) <= tolerance

    faces = []
    for i, f in enumerate(backend.faces(solid)):
        loops = [np.asarray(backend.wire_points(w), dtype=float).reshape(-1, 3) for w in backend.wires(f)]
        loops = [lp[:-1] if len(lp) > 1 and _near(lp[0], lp[-1]) else lp for lp in loops]
        hits = [[_moved(p) for p in lp] for lp in loops]
        if not any(h is not None for hl in hits for h in hl):
            faces.append(f)
            continue
        if surface_kind(backend.face_surface_type(f)) != "plane":
            raise ValueError(f"rebuild_planar_solid: face {i} has a moved vertex and is not a plane")
        pl = backend.face_plane(f)
        axis = None if pl is None else np.asarray([float(x) for x in pl[1]])
        edges = list(backend.edge_infos(f))
        used: set[int] = set()
        seg_loops = []
        for lp, hl in zip(loops, hits):
            segs = []
            for j in range(len(lp)):
                a, b = lp[j], lp[(j + 1) % len(lp)]
                ha, hb = hl[j], hl[(j + 1) % len(lp)]
                pick = None
                for ei, e in enumerate(edges):
                    if ei in used:
                        continue
                    if len(lp) == 1 and _near(e.start, a) and _near(e.end, a):
                        pick, rev = ei, False
                    elif _near(e.start, a) and _near(e.end, b):
                        pick, rev = ei, False
                    elif _near(e.start, b) and _near(e.end, a):
                        pick, rev = ei, True
                    if pick is not None:
                        break
                if pick is None:
                    raise ValueError(f"rebuild_planar_solid: face {i} has no edge between two of its vertices")
                used.add(pick)
                e = edges[pick]
                if e.kind == "line":
                    segs.append((ha if ha is not None else a, hb if hb is not None else b))
                    continue
                if e.kind != "circle" or ha is not None or hb is not None:
                    raise ValueError(f"rebuild_planar_solid: face {i} has a moved vertex on a curved edge")
                pts = samples_from_info(e, 5, axis)  # start, quarter, middle, three quarters, end
                if rev:
                    pts = pts[::-1]
                if len(lp) == 1:  # a closed circle: two half arcs
                    segs += [(pts[0], pts[1], pts[2]), (pts[2], pts[3], pts[4])]
                else:
                    segs.append((pts[0], pts[2], pts[4]))
            seg_loops.append(segs)
        order = sorted(
            range(len(seg_loops)),
            key=lambda li: -float(np.linalg.norm(polygon_newell([p for s in seg_loops[li] for p in s[:-1]]))),
        )
        faces.append(backend.face_from_loops([seg_loops[li] for li in order]))
    return backend.solid_from_faces(faces, tolerance)


def replace_face_plane_steps(
    backend, shape, face_index: int, plane, tolerance: float = 1e-7, min_turn: float = 0.0
) -> list[tuple]:
    """The turns that take planar face ``face_index`` of ``shape`` onto ``plane`` = (origin, normal),
    for a kernel that turns a face about the line where its plane meets another (a draft): a list of
    ``(origin_a, normal_a, origin_b, normal_b)``, each turn from plane a onto plane b (normals
    sensed like the face's). Empty when the face already lies on the plane. A target that is
    (almost) parallel to the face, whose meeting line would lie far away, takes two turns: about a
    line at one end of the face onto an intermediate plane, then about a line at the other end.
    ``min_turn`` (rad): a kernel that ignores smaller turns gets two turns of at least that much."""
    import numpy as np

    face = backend.faces(shape)[face_index]
    pl = backend.face_plane(face)
    if pl is None:
        raise ValueError(f"replace_face_plane: face {face_index} is not a plane")
    p0 = np.array([float(x) for x in pl[0]], float)
    n0 = np.array([float(x) for x in pl[1]], float)
    n0 /= np.linalg.norm(n0)
    o1 = np.array([float(x) for x in plane[0]], float)
    n1 = np.array([float(x) for x in plane[1]], float)
    n1 /= np.linalg.norm(n1)
    if n1 @ n0 < 0:
        n1 = -n1
    pts = np.asarray(backend.vertex_points(face), float).reshape(-1, 3)
    if not len(pts):
        pts = p0[None]
    c = pts.mean(0)
    c = c - (n0 @ (c - p0)) * n0  # on the face's plane
    radius = max(float(np.linalg.norm(pts - c, axis=1).max()), 1e-9)
    if float(np.max(np.abs((pts - o1) @ n1))) <= tolerance:
        return []
    s = float(np.linalg.norm(np.cross(n0, n1)))
    h = float(n1 @ (c - o1))
    if min_turn > 0.0 and s < min_turn:
        # a turn this small is lost in the kernel's angular precision: turn by min_turn about a
        # line through the face's centre (across the target's own turn), then onto the target
        # (an angle of at least min_turn, about a line near the centre)
        axis = np.cross(n0, n1) / s if s > 1e-12 else np.cross(n0, np.eye(3)[int(np.argmin(np.abs(n0)))])
        axis = np.cross(n0, axis / np.linalg.norm(axis))
        nm = np.cos(min_turn) * n0 + np.sin(min_turn) * np.cross(axis, n0)
        return [(p0, n0, c, nm), (c, nm, o1, n1)]
    if s > 1e-12 and abs(h) / s <= 100.0 * radius:
        return [(p0, n0, o1, n1)]
    # two turns: plane m holds a line of the face's plane at one end and a line of the target at
    # the other end (both along `u`, across the face)
    t = np.cross(n0, np.eye(3)[int(np.argmin(np.abs(n0)))])
    t /= np.linalg.norm(t)
    u = np.cross(n0, t)
    a = c - radius * t
    b = c + radius * t
    b = b - (n1 @ (b - o1)) * n1
    nm = np.cross(u, b - a)
    nm /= np.linalg.norm(nm)
    if nm @ n0 < 0:
        nm = -nm
    return [(p0, n0, a, nm), (a, nm, o1, n1)]


# --- the reference PartitionState ---------------------------------------------------------------


class GenericPartitionState:
    """:class:`PartitionState` written only in ``CadBackend`` verbs (``fragment``, ``shares_face``,
    ``shell_closed``, ``volume``, ``plane_section``, ``tighten_tolerance``, ``max_tolerance``).

    The reference behaviour, and the state the OCC backend runs. A split fragments the cell, its
    face neighbours and the tool together (the neighbours take the imprint so faces stay shared),
    refuses pieces with an open shell or a relative volume change above ``rtol``, and adopts the
    images under the id rule. A trial does the same without adopting (``fragment`` is
    non-destructive)."""

    def __init__(self, backend: "CadBackend", cells: Sequence = (), tolerance: float = 0.0, rtol: float = 5e-5):
        self._bk = backend
        self.tolerance = float(tolerance)
        self.rtol = float(rtol)
        self._cells: dict[int, Any] = {}
        self._next = 1
        for c in cells:
            self.add(c)

    # storage primitives (overridden by a backend-native state)
    def add(self, shape) -> int:
        cid = self._next
        self._next += 1
        self._cells[cid] = shape
        return cid

    def ids(self) -> list[int]:
        return sorted(self._cells)

    def shape(self, id: int):
        return self._cells[id]

    def volume(self, id: int) -> float:
        return float(self._bk.volume(self.shape(id)))

    def neighbours(self, id: int) -> list[int]:
        s = self.shape(id)
        return [j for j in self.ids() if j != id and self._bk.shares_face([s], [self.shape(j)])]

    def _adopt(self, olds: list[int], images: list[list]) -> list[list[int]]:
        # A cell with one image used by no other cell keeps its id; every other image takes a new
        # id, once even when several cells share it. A cell with no image is left as it was.
        uses: dict[int, int] = {}
        for imgs in images:
            for s in imgs:
                uses[id(s)] = uses.get(id(s), 0) + 1
        out: list[list[int]] = []
        issued: dict[int, int] = {}
        for old, imgs in zip(olds, images):
            if not imgs:
                out.append([old])
            elif len(imgs) == 1 and uses[id(imgs[0])] == 1:
                self._cells[old] = imgs[0]
                out.append([old])
            else:
                del self._cells[old]
                ids_ = []
                for s in imgs:
                    if id(s) not in issued:
                        issued[id(s)] = self.add(s)
                    ids_.append(issued[id(s)])
                out.append(ids_)
        return out

    # operations
    def split(self, id: int, tool, trial: bool = False, min_rel: float = 0.0) -> SplitResult:
        tools = list(tool) if isinstance(tool, (list, tuple)) else [tool]
        if not tools:
            return SplitResult("nosec", why="no tool")
        cell = self.shape(id)
        if not self._bk.shell_closed(cell):
            return SplitResult("refused", closed=False, why="the cell has an open shell")
        nbs = self.neighbours(id)
        v0 = self.volume(id)
        try:
            fr = self._bk.fragment([cell, *(self.shape(n) for n in nbs), *tools], self.tolerance)
        except Exception as e:  # noqa: BLE001 - a kernel failure is a result of the split, reported
            return SplitResult("failed", why=f"{type(e).__name__}: {e}")
        pieces = fr.images(0)
        if len(pieces) < 2:
            return SplitResult("nosec", closed=True, why="the tool does not divide the cell", shapes=pieces)
        closed = all(self._bk.shell_closed(p) for p in pieces)
        vol = sum(float(self._bk.volume(p)) for p in pieces)
        err = abs(vol - v0) / v0 if v0 else 0.0
        if not closed:
            return SplitResult("refused", closed=False, volume_err=err, why="a piece has an open shell", shapes=pieces)
        if err > self.rtol:
            return SplitResult(
                "refused", closed=True, volume_err=err, why=f"volume changed by {err:.2e}", shapes=pieces
            )
        if min_rel > 0 and v0 > 0:
            small = min(float(self._bk.volume(p)) for p in pieces) / v0
            if small < min_rel:
                why = f"smallest piece {small:.2e} of the cell"
                return SplitResult("refused", closed=True, volume_err=err, why=why, shapes=pieces)
        if trial:
            return SplitResult("ok", closed=True, volume_err=err, shapes=pieces)
        ids_ = self._adopt([id, *nbs], [fr.images(i) for i in range(1 + len(nbs))])
        return SplitResult("ok", pieces=ids_[0], closed=True, volume_err=err, shapes=pieces)

    def split_plane(self, id: int, origin, normal, trial: bool = False, min_rel: float = 0.0) -> SplitResult:
        faces = self._bk.plane_section(self.shape(id), origin, normal).faces
        if not faces:
            return SplitResult("nosec", closed=True, why="the plane misses the cell")
        return self.split(id, faces, trial, min_rel)

    def imprint(self, ids: "Sequence[int] | None" = None, tolerance: float | None = None) -> dict[int, list[int]]:
        olds = list(ids) if ids is not None else self.ids()
        if len(olds) < 2:
            return {o: [o] for o in olds}
        tol = self.tolerance if tolerance is None else float(tolerance)
        fr = self._bk.fragment([self.shape(o) for o in olds], tol)
        return dict(zip(olds, self._adopt(olds, [fr.images(i) for i in range(len(olds))])))

    def tighten(self, id: int, target: float = 1e-7) -> float:
        """Replace the cell by a copy with tolerances recomputed down from ``target``, imprinted
        again with its neighbours so their faces stay shared. Returns its largest tolerance."""
        nbs = self.neighbours(id)
        new, _ = self._bk.tighten_tolerance(self.shape(id), target)
        self._adopt([id], [[new]])
        ids_ = self.imprint([id, *nbs], 0.0)[id] if nbs else [id]
        return max(float(self._bk.max_tolerance(self.shape(i))) for i in ids_)

    def export(self) -> list[tuple[int, Any]]:
        return [(i, self.shape(i)) for i in self.ids()]

    # conformity
    def has(self, id: int) -> bool:
        return id in self._cells

    def remove(self, id: int) -> None:
        del self._cells[id]

    def replace(self, olds: Sequence[int], images: Sequence[Sequence]) -> list[list[int]]:
        olds, images = list(olds), [list(x) for x in images]
        keep = [i for i, x in enumerate(images) if x]
        got = self._adopt([olds[i] for i in keep], [images[i] for i in keep]) if keep else []
        out: list[list[int]] = [[] for _ in olds]
        for i, ids_ in zip(keep, got):
            out[i] = ids_
        for i, x in enumerate(images):
            if not x:
                self.remove(olds[i])
        return out

    def bbox(self, id: int) -> tuple[float, ...]:
        return tuple(float(x) for x in self._bk.mass_props([self.shape(id)]).bboxes[0])

    def centroid(self, id: int) -> tuple[float, float, float]:
        c = self._bk.mass_props([self.shape(id)]).centroids[0]
        return float(c[0]), float(c[1]), float(c[2])

    def _faces(self, ids: Sequence[int]) -> dict:
        # distinct faces by kernel identity (a shared face is the same face, not a copy) and place
        import numpy as np

        out = {}
        for i in ids:
            for f in self._bk.faces(self.shape(i)):
                b = np.round(np.asarray([float(x) for x in self._bk.bbox(f)]), 9)
                out.setdefault((self._bk.face_id(f), tuple(b)), f)
        return out

    def shared_face_area(self, id: int) -> dict[int, float]:
        mine = self._faces([id])
        out = {}
        for j in self.neighbours(id):
            a = sum(float(self._bk.area(f)) for k, f in self._faces([j]).items() if k in mine)
            if a > 0:
                out[j] = a
        return out

    def face_count(self, ids: Sequence[int] = ()) -> int:
        return len(self._faces(list(ids) or self.ids()))

    def face_area(self, ids: Sequence[int] = ()) -> float:
        return float(sum(float(self._bk.area(f)) for f in self._faces(list(ids) or self.ids()).values()))


class AdacppPartitionState(GenericPartitionState):
    """:class:`PartitionState` on adacpp's native ``PlateState`` (cells and the face -> cells table
    in C++; a split touches the cell and its face neighbours only). Trials run the generic,
    non-destructive path; adopted splits run natively with the open-shell check on."""

    def __init__(self, backend, cells: Sequence = (), tolerance: float = 0.0, rtol: float = 5e-5):
        self._ps = backend._cad.PlateState()
        self._ps.closed_check = True
        super().__init__(backend, cells, tolerance, rtol)

    def add(self, shape) -> int:
        return int(self._ps.add(shape))

    def ids(self) -> list[int]:
        return sorted(int(i) for i in self._ps.ids())

    def shape(self, id: int):
        if not self._ps.has(id):
            raise KeyError(id)
        return self._ps.shape(id)

    def volume(self, id: int) -> float:
        return float(self._ps.volume(id))

    def neighbours(self, id: int) -> list[int]:
        return sorted(int(i) for i in self._ps.face_neighbours(id))

    def has(self, id: int) -> bool:
        return bool(self._ps.has(id))

    def remove(self, id: int) -> None:
        self._ps.remove(id)

    def replace(self, olds: Sequence[int], images: Sequence[Sequence]) -> list[list[int]]:
        return [[int(x) for x in ids_] for ids_ in self._ps.replace(list(olds), [list(x) for x in images])]

    def bbox(self, id: int) -> tuple[float, ...]:
        return tuple(float(x) for x in self._ps.bbox(id))

    def centroid(self, id: int) -> tuple[float, float, float]:
        c = self._ps.centroid(id)
        return float(c[0]), float(c[1]), float(c[2])

    def shared_face_area(self, id: int) -> dict[int, float]:
        try:
            return {int(k): float(v) for k, v in self._ps.shared_face_area(id).items()}
        except TypeError:  # (ada-cpp <= 0.56: the binding cannot convert its std::map result)
            return super().shared_face_area(id)

    def face_count(self, ids: Sequence[int] = ()) -> int:
        return int(self._ps.face_count(list(ids)))

    def face_area(self, ids: Sequence[int] = ()) -> float:
        return float(self._ps.face_area(list(ids)))

    def _adopt(self, olds: list[int], images: list[list]) -> list[list[int]]:
        keep = [i for i, imgs in enumerate(images) if imgs]
        res = self._ps.replace([olds[i] for i in keep], [list(images[i]) for i in keep]) if keep else []
        out = [[o] for o in olds]
        for i, ids_ in zip(keep, res):
            out[i] = [int(x) for x in ids_]
        return out

    def split(self, id: int, tool, trial: bool = False, min_rel: float = 0.0) -> SplitResult:
        if trial:
            return super().split(id, tool, True, min_rel)
        tools = list(tool) if isinstance(tool, (list, tuple)) else [tool]
        mr = float(min_rel)
        return self._native_split(id, lambda: self._ps.split_faces(id, tools, mr, self.tolerance, 1, self.rtol))

    def split_plane(self, id: int, origin, normal, trial: bool = False, min_rel: float = 0.0) -> SplitResult:
        if trial:
            return super().split_plane(id, origin, normal, True, min_rel)
        o, n, mr = [float(c) for c in origin], [float(c) for c in normal], float(min_rel)
        return self._native_split(id, lambda: self._ps.split_plane(id, o, n, mr, self.tolerance, 1, self.rtol))

    def _native_split(self, id: int, run) -> SplitResult:
        v0 = self.volume(id)
        try:
            out = run()
        except Exception as e:  # noqa: BLE001 - a kernel failure is a result of the split, reported
            return SplitResult("failed", why=f"{type(e).__name__}: {e}")
        status, why = str(out.status), str(out.why)
        err = float(out.volume_lost) / v0 if v0 else 0.0
        if status == "ok":
            pieces = [int(p) for p in out.pieces]
            return SplitResult("ok", pieces, True, err, why, [self._ps.shape(p) for p in pieces])
        if status == "nosec":
            return SplitResult("nosec", closed=True, why=why or "the tool misses the cell")
        # PlateState names the refusal but not the pieces: closed unless it says so or the cell
        # itself is open (its pieces cannot then be closed).
        closed = "open" not in (status + why).lower() and self._bk.shell_closed(self.shape(id))
        return SplitResult("refused", closed=closed, volume_err=err, why=f"{status}: {why}")
