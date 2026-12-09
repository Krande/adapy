"""Backend-agnostic CAD operations.

A thin abstraction layer that lets adapy swap between pythonocc-core
(native CPython) and adacpp's wasm-compatible kernel (pyodide). Each
backend is lazy-loaded — importing this module does not pull in either
kernel — so the same module file works in environments where only one
of the two is installable.

Selection order (in `select_backend()`):
1. Explicit `prefer` argument
2. `ADAPY_CAD_BACKEND` env var ("adacpp" or "occ")
3. adacpp if importable
4. pythonocc-core if importable
5. raise ImportError

Surface kept intentionally narrow — mirrors `adacpp.cad` (primitives +
tessellate + pyocc bridge). Grow as the migration progresses; do not
add operations here that don't have a working implementation in at
least one backend.

Two verbs answering the same question on the two kernels must answer it
the SAME way — a caller that has to know which backend is loaded gets no
portability out of the abstraction. That is asserted, not assumed: see
`tests/compat/test_backend_parity.py`, which runs each operation under
both kernels and compares.

For operations the abstraction has no verb for yet, `to_occ_shape()` is
the escape hatch — it carries a handle from either backend into a
pythonocc `TopoDS_Shape` (the direction `AdacppBackend.adopt_occ_shape`
does not go), so needing a raw pythonocc call no longer means pinning the
process to the OCC backend.
"""

from __future__ import annotations

import math
import os
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ada.cad.plan import (  # noqa: E402 - plan imports only registry + stdlib at module scope
    ConversionPlan,
    PlanError,
    Serializer,
    Tessellator,
)
from ada.cad.registry import (  # noqa: E402 - registry is stdlib-only, no ada.cad cycle
    DEFAULT_STREAM_TESS_ANGULAR_DEG,
    CadBackendName,
    CadConfig,
    StepReader,
    TessellationPath,
    available_backends,
    available_paths,
    backend_available,
)
from ada.config import logger

if TYPE_CHECKING:
    import numpy as np

    from ada.geom import Geometry
    from ada.geom.booleans import BoolOpEnum
    from ada.geom.direction import Direction
    from ada.geom.points import Point
    from ada.occ.backend import OccBackend  # re-exported at runtime via __getattr__

from ada.cad.partition import (  # noqa: E402 - partition imports nothing from ada.cad at module scope
    PARTITION_METHODS,
    POINT_IN,
    POINT_ON,
    POINT_OUT,
    POINT_UNKNOWN,
    EdgeInfo,
    FaceInfo,
    FragmentResult,
    GenericPartitionState,
    MassProps,
    PartitionOpsNotImplemented,
    PartitionState,
    SectionResult,
    ShapeCheck,
    SplitResult,
)


def _circle_param(pt, loc, axis, ref) -> float:
    """Angular parameter (radians) of ``pt`` on a circle at ``loc`` with normal ``axis``
    and angular origin ``ref`` — measured from ref about axis, matching OCC's gp_Circ. Used
    to recover a circular arc's trim extent from its endpoints for the adacpp edge encoder."""
    ax = [float(x) for x in axis]
    an = math.sqrt(sum(c * c for c in ax)) or 1.0
    ax = [c / an for c in ax]
    r0 = [float(x) for x in ref]
    dp = sum(r0[i] * ax[i] for i in range(3))
    r0 = [r0[i] - dp * ax[i] for i in range(3)]  # ref orthogonalised to axis
    rn = math.sqrt(sum(c * c for c in r0)) or 1.0
    r0 = [c / rn for c in r0]
    perp = [ax[1] * r0[2] - ax[2] * r0[1], ax[2] * r0[0] - ax[0] * r0[2], ax[0] * r0[1] - ax[1] * r0[0]]
    d = [float(pt[i]) - float(loc[i]) for i in range(3)]
    return math.atan2(sum(d[i] * perp[i] for i in range(3)), sum(d[i] * r0[i] for i in range(3)))


def _circle_point(loc, axis, ref, r: float, t: float) -> list[float]:
    """The point at parameter ``t`` on the circle :func:`_circle_param` measures (its inverse)."""
    ax = [float(x) for x in axis]
    an = math.sqrt(sum(c * c for c in ax)) or 1.0
    ax = [c / an for c in ax]
    r0 = [float(x) for x in ref]
    dp = sum(r0[i] * ax[i] for i in range(3))
    r0 = [r0[i] - dp * ax[i] for i in range(3)]
    rn = math.sqrt(sum(c * c for c in r0)) or 1.0
    r0 = [c / rn for c in r0]
    perp = [ax[1] * r0[2] - ax[2] * r0[1], ax[2] * r0[0] - ax[0] * r0[2], ax[0] * r0[1] - ax[1] * r0[0]]
    return [float(loc[i]) + r * (math.cos(t) * r0[i] + math.sin(t) * perp[i]) for i in range(3)]


def _reversed_face_bound(fb):
    """The same loop run the other way: edges in reverse order, each from its end to its start."""
    import ada.geom.curves as cu
    import ada.geom.surfaces as su

    edges = []
    for oe in reversed(fb.bound.edge_list):
        ec = oe.edge_element
        flipped = cu.EdgeCurve(start=oe.end, end=oe.start, edge_geometry=ec.edge_geometry, same_sense=not ec.same_sense)
        edges.append(
            cu.OrientedEdge(
                start=oe.end, end=oe.start, edge_element=flipped, orientation=True, t_start=oe.t_end, t_end=oe.t_start
            )
        )
    return su.FaceBound(bound=cu.EdgeLoop(edge_list=edges), orientation=fb.orientation)


def _loop_turn_on_cylinder(fb, position) -> float | None:
    """Twice the signed area a loop encloses in its cylinder's (angle, height), by the shoelace.

    Positive where it runs counter-clockwise there (angle about the axis from the ref
    direction, height along the axis). Each arc contributes points along it, from its trims
    where it has them, so no step between points turns half a revolution. 0.0 for a loop this
    cannot follow (not an edge loop, or one built from pcurves), which leaves it as given.

    ``None`` where an edge is neither a line nor a circle: a B-spline or ellipse arc can turn
    half a revolution between its ends, and its ends alone are all this would see (a GeniE
    half cylinder bounded by rational B-splines measured +12.57 run clockwise, 0.0 run the other
    way). The caller then lets the kernel's own check say which way the loop builds.
    """
    import ada.geom.curves as cu

    if not isinstance(fb.bound, cu.EdgeLoop):
        return 0.0
    if any(getattr(oe, "pcurve", None) is not None for oe in fb.bound.edge_list):
        # Built from its pcurves (kind-6 records), not the 3D edges this follows -- and the IFC
        # tube those come from builds as given (tests/core/fem/test_mesh_faces.py).
        return 0.0
    loc = [float(c) for c in position.location]
    axis = [float(c) for c in (position.axis if position.axis is not None else (0, 0, 1))]
    ref = [float(c) for c in (position.ref_direction if position.ref_direction is not None else (1, 0, 0))]
    an = math.sqrt(sum(c * c for c in axis)) or 1.0
    axis = [c / an for c in axis]
    pts = []
    for oe in fb.bound.edge_list:
        ec = getattr(oe, "edge_element", None)
        curve = ec.edge_geometry if isinstance(ec, cu.EdgeCurve) else None
        if not isinstance(curve, cu.Circle):
            if curve is not None and not isinstance(curve, cu.Line):
                return None
            pts.append([float(c) for c in oe.start])
            continue
        c_loc, c_axis = curve.position.location, curve.position.axis
        c_ref = curve.position.ref_direction if curve.position.ref_direction is not None else (1, 0, 0)
        t0, t1 = getattr(oe, "t_start", None), getattr(oe, "t_end", None)
        if t0 is None or t1 is None:
            t0, t1 = _circle_param(oe.start, c_loc, c_axis, c_ref), _circle_param(oe.end, c_loc, c_axis, c_ref)
            while t1 <= t0 + 1e-12:
                t1 += 2.0 * math.pi
        pts += [_circle_point(c_loc, c_axis, c_ref, float(curve.radius), t0 + (t1 - t0) * k / 16) for k in range(16)]
    uv, prev = [], None
    for p in pts:
        a = _circle_param(p, loc, axis, ref)
        if prev is not None:
            a = prev + (a - prev + math.pi) % (2.0 * math.pi) - math.pi
        prev = a
        uv.append((a, sum((p[i] - loc[i]) * axis[i] for i in range(3))))
    return sum(uv[i][0] * uv[(i + 1) % len(uv)][1] - uv[(i + 1) % len(uv)][0] * uv[i][1] for i in range(len(uv)))


class Containment(Enum):
    """Backend-neutral result of a point-in-solid classification.

    Mirrors OCCT's TopAbs_State without exposing the kernel enum."""

    IN = "in"
    OUT = "out"
    ON = "on"
    UNKNOWN = "unknown"


@runtime_checkable
class ShapeHandle(Protocol):
    """Opaque CAD shape handle. Concrete type is backend-private."""


@runtime_checkable
class Mesh(Protocol):
    """Triangle mesh produced by tessellation."""

    positions: Any  # flat float buffer, length = 3 * num_vertices
    indices: Any  # flat int buffer,   length = 3 * num_triangles


@dataclass(frozen=True)
class ImprintedEdge:
    """A straight edge of a :class:`PlanarImprint`, as indices into its ``vertices``."""

    start: int
    end: int


@dataclass(frozen=True)
class ImprintedFace:
    """A planar face of a :class:`PlanarImprint`.

    ``loops[0]`` is the outer boundary and the rest are holes. Each loop is an
    ordered list of ``(edge index, forward)`` pairs — ``forward`` False means the
    loop traverses that edge from its ``end`` vertex to its ``start`` vertex.
    Every loop is wound counter-clockwise about ``normal``.
    """

    origin: tuple[float, float, float]
    normal: tuple[float, float, float]
    ref_direction: tuple[float, float, float]
    loops: "list[list[tuple[int, bool]]]"


@dataclass(frozen=True)
class PlanarImprint:
    """The imprinted (mutually split, topologically shared) form of planar outlines.

    Backend-neutral plain data: no kernel handles cross this boundary, so one
    call covers a whole model rather than re-entering the backend per element
    (see the perf guardrail on ``vertex_points``). Coincident vertices are
    merged and an edge shared by several faces appears once, referenced by each
    — which is what lets a consumer emit shared topology.

    ``sources[i]`` lists the faces the i-th input outline became; an outline
    crossed by its neighbours splits into several, and one consumed entirely
    yields an empty list.

    ``curve_sources[i]`` likewise lists the edges the i-th imprint curve became.
    A beam axis lying on a plate is split wherever another plate crosses it, so
    it resolves to several edges — Genie's own export references up to 11 for one
    beam.

    ``free_edges`` indexes the edges that bound no face — an imprint curve with
    no face under it. They are still reported (and still reachable through
    ``curve_sources``) because a consumer needs geometry for them; ACIS carries
    them as wire bodies rather than as face boundaries.
    """

    vertices: "list[tuple[float, float, float]]"
    edges: "list[ImprintedEdge]"
    faces: "list[ImprintedFace]"
    sources: "list[list[int]]"
    curve_sources: "list[list[int]]" = field(default_factory=list)
    free_edges: "list[int]" = field(default_factory=list)


@dataclass(frozen=True)
class MeshGroup:
    """One input shape's slice of a combined :class:`BatchMesh`."""

    node_id: int  # index of the source shape in the batch
    start: int  # offset into BatchMesh.indices
    length: int  # number of indices (== 3 * triangles) for this shape
    vstart: int  # offset into BatchMesh.positions, in vertices (start*3 in floats)
    vlength: int  # number of vertices for this shape


@dataclass
class BatchMesh:
    """Several shapes tessellated into one combined buffer (``tessellate_batch``).

    ``positions`` / ``indices`` (and ``normals`` when the backend supplies them)
    are flat NumPy buffers covering every shape; ``groups`` demarcates each source
    shape's index AND vertex range, so callers can slice per-shape geometry out of
    the shared buffer — one GLB scene, or split back into per-object meshes while
    keeping each shape's colour.
    """

    positions: Any  # flat float32, length = 3 * num_vertices
    indices: Any  # flat uint32,  length = 3 * num_triangles
    groups: "list[MeshGroup]"
    normals: Any = None  # flat float32, len == positions, or None if not supplied
    mesh_type: int = 4  # glTF primitive mode of ``indices`` — 4=TRIANGLES (default),
    # 1=LINES for curve-only bodies (alignment axes, trimmed/segmented curves). A single
    # stream blob is one homogeneous root, so one mode covers the whole BatchMesh.


def _exact_fixed_reference_frames(directrix, fixed_reference):
    """``general_directrix_frames`` (profile x = ``tangent x fixed_reference``, y = the in-plane
    up) at the stations of ``sample_directrix``, i.e. with the exact path tangents."""
    import numpy as np

    from ada.geom.sweep_frames import sample_directrix

    pts, t = sample_directrix(directrix)
    f = np.asarray(list(fixed_reference) if fixed_reference is not None else (0, 0, 1), dtype=float)
    lateral = np.cross(t, f / (np.linalg.norm(f) or 1.0))
    n = np.linalg.norm(lateral, axis=1)
    ok = n >= 1e-6
    if not ok.any():
        raise ValueError("path tangent parallel to the fixed reference throughout")
    lateral[ok] /= n[ok, None]
    # Where the tangent runs along the fixed reference there is no lateral: carry the nearest
    # one, as general_directrix_frames does (re-projected normal to the tangent there).
    first = int(np.argmax(ok))
    for i in range(len(pts)):
        if not ok[i]:
            src = lateral[i - 1] if i > first else lateral[first]
            v = src - float(src @ t[i]) * t[i]
            lateral[i] = v / (np.linalg.norm(v) or 1.0)
    up = np.cross(lateral, t)
    up /= np.linalg.norm(up, axis=1, keepdims=True)
    return pts, lateral, up


def check_similarity_matrix(matrix, who: str = "transform"):
    """Return ``matrix`` as a 4x4 float array if its 3x3 part is a rotation times ONE scale.

    Both kernels store a transform as a gp_Trsf, which holds only that; and gp_Trsf.SetValues
    does not check -- handed a stretch it quietly makes it uniform by the cube root of the
    determinant (x2 in x alone comes back as x1.26 on every axis). adacpp (>=0.28) checks on
    its side; this is the same check for the pythonocc side, so both kernels refuse the same
    input instead of one of them building a different solid.
    """
    import numpy as np

    m = np.asarray(matrix, dtype=float)
    if m.shape == (3, 4):
        m = np.vstack([m, [0.0, 0.0, 0.0, 1.0]])
    if m.shape != (4, 4):
        raise ValueError(f"{who}: expected a 4x4 (or 3x4) matrix, got shape {m.shape}")
    a = m[:3, :3]
    g = a.T @ a
    s2 = np.trace(g) / 3.0
    if not s2 > 1e-24 or not np.allclose(g, s2 * np.eye(3), rtol=0.0, atol=1e-9 * s2):
        raise ValueError(f"{who}: matrix must be a rigid or uniform-scale transform")
    return m


def tessellate_batch_via_loop(backend, shapes, linear_deflection: float = -1.0) -> "BatchMesh":
    """Backend-neutral ``tessellate_batch`` fallback: tessellate each shape and
    concatenate into one combined :class:`BatchMesh`. Used by backends without a
    native batch path (OccBackend always; AdacppBackend when the loaded ada-cpp
    build predates ``tessellate_batch``). Indices are offset by the running
    vertex count so the merged buffer is self-consistent. Normals are carried
    through when every per-shape mesh has them."""
    import numpy as np

    pos_chunks: list = []
    idx_chunks: list = []
    nrm_chunks: list = []
    groups: list[MeshGroup] = []
    vbase = 0  # running vertex offset
    istart = 0  # running index offset
    have_normals = True
    for i, sh in enumerate(shapes):
        m = backend.tessellate(sh, linear_deflection)
        pos = np.asarray(m.positions, dtype=np.float32)
        raw = getattr(m, "indices", None)
        if raw is None:
            raw = m.faces  # OccBackend's TriangleMesh names it `faces`
        idx = np.asarray(raw, dtype=np.uint32)
        nrm = getattr(m, "normals", None)
        if nrm is None or len(nrm) != pos.size:
            have_normals = False
        elif have_normals:
            nrm_chunks.append(np.asarray(nrm, dtype=np.float32))
        nverts = pos.size // 3
        pos_chunks.append(pos)
        idx_chunks.append(idx + np.uint32(vbase))
        groups.append(MeshGroup(node_id=i, start=istart, length=int(idx.size), vstart=vbase, vlength=nverts))
        vbase += nverts
        istart += int(idx.size)
    positions = np.concatenate(pos_chunks) if pos_chunks else np.empty(0, np.float32)
    indices = np.concatenate(idx_chunks) if idx_chunks else np.empty(0, np.uint32)
    normals = np.concatenate(nrm_chunks) if (have_normals and nrm_chunks) else None
    return BatchMesh(positions=positions, indices=indices, groups=groups, normals=normals)


@dataclass
class StepShapeData:
    """One shape read from a STEP OCAF document, with its label name and colour.

    The portable mirror of adacpp's bound ``StepShapeData`` — same four fields, so
    ``read_step_shapes`` / ``write_glb_shapes_bytes`` are interchangeable across the
    adacpp and OCC backends. ``has_color`` distinguishes "no colour in the file" from
    "explicitly grey": only a shape with ``has_color`` gets a GLB material.
    """

    shape: ShapeHandle
    name: str = ""
    color: tuple[float, float, float] = (0.5, 0.5, 0.5)
    has_color: bool = False


class CadBackend(Protocol):
    """Backend contract. Each method returns a kernel-native value; callers
    treat the returned ShapeHandle as opaque and only consume Mesh fields."""

    name: str

    def build(self, geometry: "Geometry") -> ShapeHandle: ...
    def make_wire(self, points: "list") -> ShapeHandle: ...
    def polygon_face(self, points: "list") -> ShapeHandle: ...
    def loft_profiles(
        self, profiles: "list[list[tuple[float, float, float]]]", ruled: bool = True, solid: bool = True
    ) -> ShapeHandle: ...
    def section_with_plane(self, shape: ShapeHandle, origin, normal, size: float = 1000.0) -> ShapeHandle: ...
    def make_box(self, dx: float, dy: float, dz: float) -> ShapeHandle: ...
    def make_cylinder(self, radius: float, height: float) -> ShapeHandle: ...
    def make_sphere(self, radius: float) -> ShapeHandle: ...
    def tessellate(self, shape: ShapeHandle, linear_deflection: float = -1.0) -> Mesh: ...
    def tessellate_batch(self, shapes: "list[ShapeHandle]", linear_deflection: float = -1.0) -> "BatchMesh": ...
    def bbox(
        self, shape: ShapeHandle, optimal: bool = True, use_mesh: bool = False
    ) -> tuple[float, float, float, float, float, float]: ...
    def obb(self, shape: ShapeHandle) -> "tuple[tuple[float, float, float], tuple[float, float, float]]": ...
    def read_step_bytes(self, data: bytes) -> ShapeHandle: ...
    def read_step_shapes(self, data: bytes, unit: str = "M", matrix: "np.ndarray | None" = None) -> list: ...
    def write_glb_bytes(self, shape: ShapeHandle, linear_deflection: float = 0.1) -> bytes: ...
    def step_bytes_to_glb_bytes(
        self, data: bytes, linear_deflection: float = 0.1, angular_deg: float = 20.0, unit: str = "M"
    ) -> bytes: ...
    def step_to_face_tagged_meshes(
        self,
        step_path: str,
        linear_deflection: float = 0.1,
        angular_deflection: float = 0.5,
        store_units: str = "m",
    ) -> "list[tuple]": ...
    def cells_topology(self, cells: list, linear_deflection: float = 0.0, angular_deflection: float = 0.5) -> dict: ...
    def write_step(
        self, shapes: list, names: list, colors: list, filename: str, unit: str = "m", schema: str = "AP214"
    ) -> None: ...
    def is_handle(self, obj: Any) -> bool: ...
    def boolean(self, op: "BoolOpEnum", a: ShapeHandle, b: ShapeHandle) -> ShapeHandle: ...
    def transform(self, shape: ShapeHandle, matrix: "np.ndarray", copy: bool = True) -> ShapeHandle: ...
    def distance(self, a: ShapeHandle, b: ShapeHandle) -> float: ...
    def serialize(self, shape: ShapeHandle) -> str: ...
    def is_valid(self, shape: ShapeHandle) -> bool: ...
    def volume(self, shape: ShapeHandle) -> float: ...
    def area(self, shape: ShapeHandle) -> float: ...
    def shape_type(self, shape: ShapeHandle) -> str: ...
    def face_surface_type(self, shape: ShapeHandle) -> str: ...
    def is_planar_face(self, shape: ShapeHandle, tol: float = 1e-6) -> bool: ...
    def extrude_face_along_normal(self, face: ShapeHandle, thickness: float) -> ShapeHandle: ...
    def face_to_advanced_face(self, shape: ShapeHandle): ...
    def build_bspline_advanced_face_from_grid(self, grid: "list", tol: float): ...
    def faces(self, shape: ShapeHandle) -> list[ShapeHandle]: ...
    def solids(self, shape: ShapeHandle) -> list[ShapeHandle]: ...
    def edges(self, shape: ShapeHandle) -> list[ShapeHandle]: ...
    def vertex_points(self, shape: ShapeHandle) -> list[tuple[float, float, float]]: ...
    def face_plane(self, face: ShapeHandle) -> "tuple[Point, Direction] | None": ...
    def to_topods_pointer(self, shape: ShapeHandle) -> int: ...
    def face_id(self, shape: ShapeHandle) -> "int | None": ...
    def adopt_occ_shape(self, occ_shape: Any) -> ShapeHandle: ...
    def make_halfspace(self, origin, normal, flip: bool) -> ShapeHandle: ...
    def cut_surfaces(self, solid: ShapeHandle, cutters: list, deflection: float, tol: float) -> list: ...

    # --- topology-kernel verbs (the non-manifold core for ada.topology) ---
    def make_volumes_from_faces(self, faces: list[ShapeHandle], tolerance: float = 1e-6) -> list[ShapeHandle]: ...
    def merge_cells(self, solids: list[ShapeHandle], tolerance: float = 0.0) -> list[ShapeHandle]: ...
    def non_manifold_merge(
        self, shapes: list[ShapeHandle], tolerance: float = 1e-6, glue: bool = True
    ) -> ShapeHandle: ...
    def free_faces(self, solids: list[ShapeHandle]) -> list[ShapeHandle]: ...
    def point_in_solid(self, solid: ShapeHandle, point, tolerance: float = 1e-6) -> "Containment": ...
    def center_of_mass(self, shape: ShapeHandle) -> "Point": ...
    def shells(self, shape: ShapeHandle) -> list[ShapeHandle]: ...
    def wires(self, shape: ShapeHandle) -> list[ShapeHandle]: ...
    def wire_points(self, shape: ShapeHandle) -> list[tuple[float, float, float]]: ...
    def unify_coplanar_faces(self, shape: ShapeHandle) -> ShapeHandle: ...
    def imprint_planar_faces(
        self,
        outlines: "list[list[tuple[float, float, float]]]",
        imprint_curves: "list[list[tuple[float, float, float]]] | None" = None,
        tolerance: float = 1e-6,
    ) -> "PlanarImprint": ...
    def imprint_advanced_faces(
        self,
        advanced_faces: "list[Geometry]",
        imprint_curves: "list[list[tuple[float, float, float]]]",
        tolerance: float = 1e-6,
    ) -> "tuple[list, list]":
        # Split curved plate faces (ada.geom AdvancedFace) along the beam axes touching them,
        # returning (sub_faces, beam_edges) as backend-neutral ada.geom data. Distinct from
        # imprint_planar_faces (planar-outline only). Used by the SAT curved-plate writer to
        # pre-split plates so Genie doesn't re-imprint + relink on import (ACIS 21013).
        ...

    # --- partition / hex-mesh verbs (hexpipe stage 1; types in ada.cad.partition) ----------
    # A backend that cannot answer one raises NotImplementedError naming itself and the
    # missing kernel feature. tests/core/cad/test_backend_partition_contract.py lists each
    # backend's gaps.
    def deserialize_brep(self, text: str) -> ShapeHandle: ...
    def fragment(self, shapes: list[ShapeHandle], tolerance: float = 0.0) -> "FragmentResult": ...
    def split_by_plane(
        self, solid: ShapeHandle, origin, normal, extent=None, tolerance: float = 0.0
    ) -> list[ShapeHandle]: ...
    def plane_section(self, solid: ShapeHandle, origin, normal) -> "SectionResult": ...
    def extrude(self, profile: ShapeHandle, vector) -> ShapeHandle: ...
    def face_from_loops(self, loops: list) -> ShapeHandle: ...
    def solid_from_faces(self, faces: list[ShapeHandle], tolerance: float = 1e-6) -> ShapeHandle: ...
    def mass_props(self, shapes: list[ShapeHandle]) -> "MassProps": ...
    def classify_points(self, solid: ShapeHandle, points, tol: float = 1e-7) -> "np.ndarray": ...
    def face_infos(self, shape: ShapeHandle) -> "list[FaceInfo]": ...
    def edge_infos(self, shape: ShapeHandle) -> "list[EdgeInfo]": ...
    def edge_samples(self, shape: ShapeHandle, n: int = 5) -> "list[np.ndarray]": ...
    def check_shape(self, shape: ShapeHandle) -> "ShapeCheck": ...
    def shares_face(self, a: list[ShapeHandle], b: list[ShapeHandle]) -> bool: ...
    def shell_closed(self, shape: ShapeHandle) -> bool: ...
    def max_tolerance(self, shape: ShapeHandle) -> float: ...
    def heal(self, shape: ShapeHandle, tolerance: float) -> ShapeHandle: ...
    def tighten_tolerance(self, shape: ShapeHandle, target: float = 1e-7) -> "tuple[ShapeHandle, float]": ...
    def defeature(self, shape: ShapeHandle, faces: list[ShapeHandle]) -> ShapeHandle: ...
    def partition_state(
        self, cells: list[ShapeHandle], tolerance: float = 0.0, rtol: float = 5e-5
    ) -> "PartitionState": ...


class AdacppBackend:
    """Backend backed by adacpp.cad — works in native CPython AND pyodide.
    The wasm build is the only path that works under pyodide today; the
    native build links real OCCT and is functionally equivalent to OccBackend
    for the operations we support so far."""

    name = "adacpp"

    def __init__(self) -> None:
        from adacpp import cad

        self._cad = cad

    def build(self, geometry: "Geometry") -> ShapeHandle:
        # Native adacpp construction — NO pythonocc fallback. adacpp and the
        # pythonocc backend must work independently (adacpp also targets wasm,
        # where pythonocc does not exist). The ada.geom construction funnel is
        # being ported to adacpp C++ incrementally; types not yet ported raise
        # NotImplementedError rather than borrowing pythonocc. End goal: full
        # parity with OccBackend. See the internal design notes Phase 7.
        import ada.geom.curves as gcu
        import ada.geom.solids as so
        import ada.geom.surfaces as su
        from ada.api.beams.geom_beams import parametric_profile_to_arbitrary

        g = geometry.geometry

        def _axis(d, default):
            return list(d) if d is not None else list(default)

        def _arbitrary(area):
            # Parametric profile defs (I/T/...) -> buildable arbitrary outline. Shared with
            # the OCC backend; leaves ArbitraryProfileDef untouched.
            return parametric_profile_to_arbitrary(area) if isinstance(area, su.ProfileDef) else area

        if isinstance(g, so.Box):
            p = g.position
            shape = self._cad.build_box(
                list(p.location),
                _axis(p.axis, (0, 0, 1)),
                _axis(p.ref_direction, (1, 0, 0)),
                g.x_length,
                g.y_length,
                g.z_length,
            )
        elif isinstance(g, so.Cylinder):
            p = g.position
            shape = self._cad.build_cylinder(list(p.location), _axis(p.axis, (0, 0, 1)), g.radius, g.height)
        elif isinstance(g, so.Sphere):
            shape = self._cad.build_sphere(list(g.center), g.radius)
        elif isinstance(g, so.Cone):
            p = g.position
            shape = self._cad.build_cone(list(p.location), _axis(p.axis, (0, 0, 1)), g.bottom_radius, g.height)
        elif isinstance(g, so.ExtrudedAreaSolidTapered):
            # Must precede ExtrudedAreaSolid (subclass). Loft between the start
            # and end profiles' outer wires — matches OccBackend's
            # make_extruded_area_shape_tapered_from_geom (ThruSections).
            #
            # THE SAME TWO REFUSALS AS THE OCC PATH, from the shared rules in
            # `ada.geom.solids`: a collapsed section and a zero-length direction
            # are facts about the solid, not about the kernel, and a backend
            # that accepted what the other refused would be a difference nobody
            # could see from the outside.
            so.reject_degenerate_section(g.swept_area, "swept_area")
            so.reject_degenerate_section(g.end_swept_area, "end_swept_area")
            unit = so.resolve_extrusion_direction(g.extruded_direction)

            area = _arbitrary(g.swept_area)
            end_area = _arbitrary(g.end_swept_area)
            if not isinstance(area, su.ArbitraryProfileDef) or not isinstance(end_area, su.ArbitraryProfileDef):
                raise NotImplementedError(
                    f"AdacppBackend.build: ExtrudedAreaSolidTapered swept_area "
                    f"{type(area).__name__!r}/{type(end_area).__name__!r} not yet ported to adacpp."
                )
            p = g.position
            args = [
                self._encode_curve(area.outer_curve),
                self._encode_curve(end_area.outer_curve),
                self._xyz(p.location),
                _axis(p.axis, (0, 0, 1)),
                _axis(p.ref_direction, (1, 0, 0)),
                g.depth,
            ]
            try:
                shape = self._cad.build_extruded_area_solid_tapered(*args, [float(c) for c in unit])
            except TypeError:
                # AN OLDER adacpp, whose builder translates the end profile
                # along +Z and takes no direction. That is the RIGHT frustum and
                # nothing else, so an oblique request is refused rather than
                # quietly built as a right one -- the exact silent-wrong-shape
                # this parameter exists to end. An axial direction is what the
                # old signature already meant, so it goes through unchanged.
                if abs(unit[0]) > 1e-9 or abs(unit[1]) > 1e-9 or unit[2] <= 0:
                    raise NotImplementedError(
                        f"AdacppBackend.build: this ada-cpp builds only right frustums, so an "
                        f"ExtrudedAreaSolidTapered along {tuple(unit)} cannot be built. Upgrade "
                        f"ada-cpp, or select the OCC backend."
                    ) from None
                shape = self._cad.build_extruded_area_solid_tapered(*args)
        elif isinstance(g, so.Torus):
            # STEP AP242 `torus`; no IFC CSG equivalent. An Axis1Placement fixes
            # the axis but not a start direction in the plane normal to it, and
            # a full revolution does not need one.
            p = g.position
            shape = self._cad.build_torus(
                self._xyz(p.location), _axis(p.axis, (0, 0, 1)), g.major_radius, g.minor_radius
            )
        elif isinstance(g, so.ExtrudedAreaSolid):
            area = _arbitrary(g.swept_area)
            if not isinstance(area, su.ArbitraryProfileDef):
                raise NotImplementedError(
                    f"AdacppBackend.build: ExtrudedAreaSolid swept_area {type(area).__name__!r} "
                    f"not yet ported to adacpp."
                )
            is_area = area.profile_type == su.ProfileType.AREA
            outer = self._encode_curve(area.outer_curve)
            inners = [self._encode_curve(c) for c in area.inner_curves]
            p = g.position
            shape = self._cad.build_extruded_area_solid(
                outer,
                inners,
                self._xyz(p.location),
                _axis(p.axis, (0, 0, 1)),
                _axis(p.ref_direction, (1, 0, 0)),
                g.depth,
                is_area,
            )
        elif isinstance(g, so.RevolvedAreaSolid):
            area = _arbitrary(g.swept_area)
            if not isinstance(area, su.ArbitraryProfileDef):
                raise NotImplementedError(
                    f"AdacppBackend.build: RevolvedAreaSolid swept_area {type(area).__name__!r} "
                    f"not yet ported to adacpp."
                )
            is_area = area.profile_type == su.ProfileType.AREA
            outer = self._encode_curve(area.outer_curve)
            inners = [self._encode_curve(c) for c in area.inner_curves]
            p = g.position
            shape = self._cad.build_revolved_area_solid(
                outer,
                inners,
                self._xyz(p.location),
                _axis(p.axis, (0, 0, 1)),
                _axis(p.ref_direction, (1, 0, 0)),
                self._xyz(g.axis.location),
                _axis(g.axis.axis, (0, 0, 1)),
                float(g.angle),
                is_area,
            )
        elif isinstance(g, so.FixedReferenceSweptAreaSolid):
            area = _arbitrary(g.swept_area)
            if not isinstance(area, su.ArbitraryProfileDef):
                raise NotImplementedError(
                    f"AdacppBackend.build: FixedReferenceSweptAreaSolid swept_area "
                    f"{type(area).__name__!r} not yet ported to adacpp."
                )
            from ada.geom.sweep_frames import swept_area_is_planar_2d

            placed = None
            if not isinstance(g.directrix, gcu.GradientCurve) and not swept_area_is_planar_2d(area):
                # A profile already placed in 3D at the path start (PrimSweep): the native
                # PipeShell below would sweep it where it lies, but its contact mode moves any
                # section that does not touch the spine -- a profile centred on the path came out
                # shifted by half its width. Express it in its own plane and carry that plane
                # along the path instead, as the NGEOM stream does, so both sweep the same solid.
                from ada.geom.sweep_frames import placed_profile_to_planar

                try:
                    placed = placed_profile_to_planar(area, g.directrix)
                except NotImplementedError:
                    placed = None  # a path that is not lines and arcs: PipeShell below
            if swept_area_is_planar_2d(area) and not isinstance(g.directrix, gcu.GradientCurve):
                # A flat section (BeamSweep / BeamCurved) must be PLACED at every station of
                # the path; the native PipeShell below sweeps a wire where it lies (and its
                # contact mode moves a section centred on the spine off it).
                shape = self._loft_planar_sweep(g, area)
            elif placed is not None:
                flat, origins, dir_x, dir_y = placed
                shape = self._loft_planar_sweep(g, flat, frames=(origins, dir_x, dir_y))
            else:
                # MakePipeShell sweeps the profile *wire* (already positioned in 3D
                # at the directrix start) along the directrix spine.
                directrix = self._encode_curve(g.directrix)
                outer = self._encode_curve(area.outer_curve)
                shape = self._cad.build_fixed_reference_swept_area_solid(
                    directrix,
                    outer,
                    self._xyz(g.position.location),
                )
        elif isinstance(g, su.HalfSpaceSolid):
            # Infinite half-space cutter (boolean second operand, e.g. an IFC
            # IfcHalfSpaceSolid clipping a beam). ``flip`` selects which side is the solid
            # material that DIFFERENCE removes; verified against OccBackend (apply_geom_
            # booleans) by solid-volume parity on half_space_beam -> flip == agreement_flag.
            plane = g.base_surface
            pos = plane.position
            shape = self._cad.make_halfspace(
                self._xyz(pos.location),
                _axis(pos.axis, (0, 0, 1)),
                bool(g.agreement_flag),
            )
        elif isinstance(g, su.CurveBoundedPlane):
            import ada.geom.curves as cu

            if not isinstance(g.outer_boundary, cu.IndexedPolyCurve):
                raise NotImplementedError(
                    f"AdacppBackend.build: CurveBoundedPlane outer_boundary "
                    f"{type(g.outer_boundary).__name__!r} not yet ported to adacpp."
                )
            outer = self._encode_curve(g.outer_boundary)
            inners = [self._encode_curve(c) for c in g.inner_boundaries]
            pos = g.basis_surface.position
            shape = self._cad.build_planar_face(
                outer,
                inners,
                self._xyz(pos.location),
                _axis(pos.axis, (0, 0, 1)),
                _axis(pos.ref_direction, (1, 0, 0)),
            )
        elif isinstance(g, su.FaceBasedSurfaceModel):
            import ada.geom.curves as cu

            polygons = []
            for cfs in g.fbsm_faces:
                for face in cfs.cfs_faces:  # geo_su.Face, each carrying one or more FaceBound
                    for fb in face.bounds:
                        if not isinstance(fb.bound, cu.PolyLoop):
                            raise NotImplementedError(
                                f"AdacppBackend.build: FaceBasedSurfaceModel bound "
                                f"{type(fb.bound).__name__!r} not yet ported to adacpp."
                            )
                        polygons.append([self._xyz(p) for p in fb.bound.polygon])
            shape = self._cad.build_face_based_surface_model(polygons)
        elif isinstance(g, (su.ShellBasedSurfaceModel, su.OpenShell, su.ClosedShell, su.ConnectedFaceSet)):
            # Sew the member faces into one shell handle. Each face is built through the
            # AdvancedFace path; open shells (IfcShellBasedSurfaceModel) don't bound a
            # volume, so sew_faces (BRepBuilderAPI_Sewing) is used rather than
            # make_volumes_from_faces. Mirrors OccBackend's make_shell_from_shell_based_
            # surface_geom / make_open_shell_from_geom. Bare ConnectedFaceSet is the
            # native NGEOM reader's B-rep root form (closedness not recorded in the
            # buffer; hydration promotes verified-closed sets to ClosedShell, the rest
            # arrive here) — same face-sew as the shells.
            from ada.geom import Geometry as _Geometry

            boundary_shells = g.sbsm_boundary if isinstance(g, su.ShellBasedSurfaceModel) else [g]
            face_handles = [self.build(_Geometry(geometry.id, face)) for sh in boundary_shells for face in sh.cfs_faces]
            if not face_handles:
                raise NotImplementedError("AdacppBackend.build: shell model has no faces")
            shape = self._cad.sew_faces(face_handles)
        elif isinstance(g, (su.AdvancedFace, su.FaceSurface)):
            # B-spline (PlateCurved / loft-derived / SAT) faces. With bounds, the
            # surface is trimmed to the boundary wire(s) — each OrientedEdge with
            # a supplied pcurve drives its edge from surface(pcurve(t)) (the
            # SAT-pcurve path of OccBackend.make_face_from_geom). Without bounds,
            # the natural-UV face. Analytic surfaces aren't ported yet.
            # FaceSurface is AdvancedFace's structurally-identical sibling (same
            # face_surface/bounds/same_sense, NOT a subclass) — it is what NGEOM
            # hydration yields for native-read B-rep faces.
            surf = g.face_surface
            if isinstance(surf, su.Plane) and g.bounds:
                # Planar AdvancedFace (flat SAT/IFC plates): plane inferred from the boundary
                # wire. The bspline boundary edge now carries start/end so it's trimmed to the
                # real segment (see _encode_oriented_edge), giving a correctly-bounded face.
                pos = surf.position
                shape = self._cad.build_advanced_face_planar(
                    self._xyz(pos.location),
                    _axis(pos.axis, (0, 0, 1)),
                    _axis(pos.ref_direction, (1, 0, 0)),
                    [self._encode_face_bound(fb) for fb in g.bounds],
                )
            elif (
                isinstance(surf, su.CylindricalSurface)
                and g.bounds
                and hasattr(self._cad, "build_advanced_face_cylindrical")
            ):
                # Cylindrical AdvancedFace (tube/pipe walls). hasattr-guarded so an
                # older ada-cpp without the builder falls through to NotImplementedError
                # below (callers tessellating tubes use ADAPY_CAD_BACKEND=occ); it
                # activates automatically once ada-cpp ships build_advanced_face_cylindrical.
                pos = surf.position
                bounds = list(g.bounds)

                # The builder takes the loops as running clockwise in the cylinder's own
                # (angle, height) and does not turn them round: measured on ada-cpp 0.31.1,
                # GeniE's quarter cylinder (outline counter-clockwise there, face forward) built
                # invalid at -pi, the same loops run the other way valid at +pi, and GeniE's swept
                # arc (clockwise there) the reverse -- whatever the face's sense. pythonocc builds
                # both valid either way. The region is the loops', not their direction, so loops
                # that run counter-clockwise are handed over run the other way (Krande/adapy#435).
                def cylindrical(fbs):
                    return self._cad.build_advanced_face_cylindrical(
                        self._xyz(pos.location),
                        _axis(pos.axis, (0, 0, 1)),
                        _axis(pos.ref_direction, (1, 0, 0)),
                        float(surf.radius),
                        [self._encode_face_bound(fb) for fb in fbs],
                    )

                turn = _loop_turn_on_cylinder(bounds[0], pos)
                if turn is None:
                    # An edge the turn cannot follow (a B-spline or ellipse arc): built as given,
                    # and run the other way only where the kernel calls that face invalid and
                    # the other one valid.
                    shape = cylindrical(bounds)
                    if not self.is_valid(shape):
                        other = cylindrical([_reversed_face_bound(fb) for fb in bounds])
                        if self.is_valid(other):
                            shape = other
                else:
                    if turn > 0:
                        bounds = [_reversed_face_bound(fb) for fb in bounds]
                    shape = cylindrical(bounds)
            elif isinstance(surf, su.ConicalSurface) and g.bounds and hasattr(self._cad, "build_advanced_face_conical"):
                # Cone AdvancedFace (e.g. PrimCone). hasattr-guarded like the cylinder path.
                pos = surf.position
                shape = self._cad.build_advanced_face_conical(
                    self._xyz(pos.location),
                    _axis(pos.axis, (0, 0, 1)),
                    _axis(pos.ref_direction, (1, 0, 0)),
                    float(surf.radius),
                    float(surf.semi_angle),
                    [self._encode_face_bound(fb) for fb in g.bounds],
                )
            elif (
                isinstance(surf, su.ToroidalSurface) and g.bounds and hasattr(self._cad, "build_advanced_face_toroidal")
            ):
                # Torus AdvancedFace (pipe elbows). hasattr-guarded like the cylinder path.
                pos = surf.position
                shape = self._cad.build_advanced_face_toroidal(
                    self._xyz(pos.location),
                    _axis(pos.axis, (0, 0, 1)),
                    _axis(pos.ref_direction, (1, 0, 0)),
                    float(surf.major_radius),
                    float(surf.minor_radius),
                    [self._encode_face_bound(fb) for fb in g.bounds],
                )
            elif (
                isinstance(surf, su.SurfaceOfRevolution)
                and g.bounds
                and hasattr(self._cad, "build_advanced_face_surface_of_revolution")
            ):
                # Revolution AdvancedFace (e.g. Ventilator contoured surfaces): revolve the
                # generatrix (B-spline meridian) about the axis, trim to bounds. libtess2 covers
                # this OCC-free; this is the OCC build path for B-rep export (ifc/step).
                ax = surf.axis_position
                shape = self._cad.build_advanced_face_surface_of_revolution(
                    self._xyz(ax.location),
                    _axis(ax.axis, (0, 0, 1)),
                    self._encode_generatrix(surf.swept_curve),
                    [self._encode_face_bound(fb) for fb in g.bounds],
                )
            elif (
                isinstance(surf, su.SurfaceOfLinearExtrusion)
                and g.bounds
                and hasattr(self._cad, "build_advanced_face_surface_of_linear_extrusion")
            ):
                # Linear-extrusion AdvancedFace: extrude the swept curve along the direction, trim
                # to bounds. (OCC-free via libtess2's SURF_LIN_EXTRUSION; OCC path for B-rep export.)
                shape = self._cad.build_advanced_face_surface_of_linear_extrusion(
                    _axis(surf.extrusion_direction, (0, 0, 1)),
                    self._encode_generatrix(surf.swept_curve),
                    [self._encode_face_bound(fb) for fb in g.bounds],
                )
            elif not isinstance(surf, su.BSplineSurfaceWithKnots):
                raise NotImplementedError(
                    f"AdacppBackend.build: AdvancedFace surface {type(surf).__name__!r} "
                    "not yet ported to adacpp (only BSplineSurfaceWithKnots / Plane)."
                )
            else:
                cps = [[self._xyz(p) for p in row] for row in surf.control_points_list]
                weights = list(surf.weights_data) if isinstance(surf, su.RationalBSplineSurfaceWithKnots) else []
                surf_args = (
                    surf.u_degree,
                    surf.v_degree,
                    cps,
                    list(surf.u_knots),
                    list(surf.v_knots),
                    list(surf.u_multiplicities),
                    list(surf.v_multiplicities),
                    weights,
                )
                if g.bounds:
                    bounds = [self._encode_face_bound(fb) for fb in g.bounds]
                    shape = self._cad.build_advanced_face_bspline(*surf_args, bounds)
                else:
                    shape = self._cad.build_bspline_surface_face(*surf_args)
        elif isinstance(g, su.Face) and not isinstance(g, su.FaceSurface):
            # Plain polygonal face (faceted-brep / PolyLoop bound) — a single planar polygon.
            import ada.geom.curves as cu

            bound = g.bounds[0].bound
            if not isinstance(bound, cu.PolyLoop):
                raise NotImplementedError(
                    f"AdacppBackend.build: Face bound {type(bound).__name__!r} not yet ported to adacpp."
                )
            shape = self._cad.polygon_face([self._xyz(p) for p in bound.polygon])
        elif isinstance(g, su.PolygonalFaceSet):
            # n-gon mesh: a planar face per (1-based) index loop, sewn into a shell.
            faces = [
                self._cad.polygon_face([self._xyz(g.coordinates[i - 1]) for i in face_idx]) for face_idx in g.faces
            ]
            shape = self._cad.sew_faces(faces)
        elif isinstance(g, su.TriangulatedFaceSet):
            # Triangle mesh (IfcTriangulatedFaceSet): one planar face per 1-based
            # index triple, sewn into a shell — same treatment as PolygonalFaceSet.
            idx = [int(i) for i in g.indices]
            faces = [
                self._cad.polygon_face([self._xyz(g.coordinates[i - 1]) for i in idx[k : k + 3]])
                for k in range(0, len(idx), 3)
            ]
            shape = self._cad.sew_faces(faces)
        elif isinstance(g, so.RectangularPyramid):
            # Rectangular base + 4 triangular sides (apex centred above), placed at the frame.
            x, y, z = g.x_length, g.y_length, g.z_length
            base = [(0, 0, 0), (x, 0, 0), (x, y, 0), (0, y, 0)]
            apex = (x / 2.0, y / 2.0, z)
            world = [self._to_world(g.position, p) for p in base] + [self._to_world(g.position, apex)]
            faces = [self._cad.polygon_face(world[:4])]
            for i in range(4):
                faces.append(self._cad.polygon_face([world[i], world[(i + 1) % 4], world[4]]))
            shape = self._solid_from_faces(faces)
        elif isinstance(g, so.FacetedBrep):
            # A SOLID, not the sewn shell of its faces. Sewn, the outer shell is a surface: its
            # volume reads right, but a boolean with it is not a solid boolean -- a box minus a
            # faceted cube came out empty, and a faceted cube minus a cylinder lost only part of
            # the bore. The faces are made into the volume they bound, whichever way they wind.
            from ada.geom.booleans import BoolOpEnum

            shape = self._faceted_solid(geometry.id, g.outer)
            for void in g.voids:
                shape = self.boolean(BoolOpEnum.DIFFERENCE, shape, self._faceted_solid(geometry.id, void))
        elif isinstance(g, so.AdvancedBrep):
            # A solid bounded by B-rep faces (an oblique cone's two rational B-spline faces, say):
            # the volume they bound, as for a FacetedBrep -- a sewn shell is not a solid to a boolean.
            shape = self._solid_from_faces(self._shell_faces(geometry.id, g.outer))
        elif isinstance(g, so.SweptDiskSolid):
            # Disk swept along the directrix; the native verb extracts the start frame and
            # builds the circular profile in C++ (robust for any directrix kind).
            directrix = self._encode_curve(g.directrix)
            shape = self._cad.build_swept_disk_solid(
                directrix, float(g.radius), float(g.inner_radius) if g.inner_radius else 0.0
            )
        elif isinstance(g, su.WireFilledFace):
            # Interpolate a smooth surface through the boundary edges
            # (BRepOffsetAPI_MakeFilling) — the SAT exppc fallback face.
            import ada.geom.curves as cu

            if not g.bounds:
                raise NotImplementedError("AdacppBackend.build: WireFilledFace has no bounds")
            bound = g.bounds[0].bound
            edge_list = bound.edge_list if isinstance(bound, cu.EdgeLoop) else []
            if len(edge_list) < 3:
                raise NotImplementedError("AdacppBackend.build: WireFilledFace needs >=3 boundary edges")
            shape = self._cad.build_filled_face([self._encode_oriented_edge(oe) for oe in edge_list])
        elif isinstance(g, gcu.CURVE_GEOM_TUPLE):
            # Bare curve bodies (sectionless SAT wire bodies, construction
            # wireframes): build the wire so B-rep exports carry them — STEP
            # writes wires natively (GEOMETRIC_CURVE_SET). Mirrors
            # geom_to_occ_geom's CURVE_GEOM_TUPLE arm.
            shape = self._cad.build_wire(self._encode_curve(g))
        else:
            raise NotImplementedError(
                f"AdacppBackend.build: ada.geom type {type(g).__name__!r} is not yet ported to "
                "adacpp (no pythonocc fallback by design). Use ADAPY_CAD_BACKEND=occ for it, or "
                "extend adacpp.cad."
            )

        # Apply booleans natively (operands built recursively in adacpp).
        for op in geometry.bool_operations:
            shape = self.boolean(op.operator, shape, self.build(op.second_operand))
        return shape

    def _has_polygon_solids(self) -> bool:
        """Whether this ada-cpp builds a solid from point loops in one call (``solid_from_polygons``,
        ada-cpp 0.43). An older one builds each face from Python and partitions them with
        MakerVolume -- the same solid, at a hundred times the cost on a bead of a few hundred
        triangles."""
        return hasattr(self._cad, "solid_from_polygons")

    @classmethod
    def _faceted_loops(cls, shell) -> "list[list[list[float]]] | None":
        """The point loops of a shell whose every face is a plain polygon (one PolyLoop bound of at
        least three points), as plain [x, y, z] lists, or None for any other shell (a face with
        holes, a curved or FaceSurface face): those take the face-by-face route."""
        import numpy as np

        import ada.geom.curves as cu
        import ada.geom.surfaces as su

        loops = []
        for face in shell.cfs_faces:
            if not isinstance(face, su.Face) or isinstance(face, su.FaceSurface) or len(face.bounds) != 1:
                return None
            bound = face.bounds[0].bound
            if not isinstance(bound, cu.PolyLoop) or len(bound.polygon) < 3:
                return None
            loops.append(bound.polygon)
        if not loops:
            return None
        flat = [p for loop in loops for p in loop]
        try:
            pts = np.asarray(flat, dtype=float)  # one conversion, not one per point
        except ValueError:
            pts = None  # 2D and 3D points mixed
        if pts is None or pts.ndim != 2 or pts.shape[1] not in (2, 3):
            xyz = [cls._xyz(p) for p in flat]
        else:
            if pts.shape[1] == 2:
                pts = np.hstack([pts, np.zeros((len(pts), 1))])
            xyz = pts.tolist()
        out, start = [], 0
        for loop in loops:
            out.append(xyz[start : start + len(loop)])
            start += len(loop)
        return out

    def _faceted_solid(self, geometry_id, shell) -> ShapeHandle:
        """The solid a FacetedBrep shell bounds: straight from its point loops in C++ when the faces
        are all plain polygons and this ada-cpp can, else each face built and partitioned."""
        if self._has_polygon_solids():
            loops = self._faceted_loops(shell)
            if loops is not None:
                return self._cad.solid_from_polygons(loops)
        return self._solid_from_faces(self._shell_faces(geometry_id, shell))

    def build_many(self, geometries: "list[Geometry]", threads: int = 0) -> "tuple[list, list]":
        """:meth:`build` for many geometries at once. Returns ``(shapes, errors)``, both as long as
        ``geometries``: ``shapes[i]`` the handle and ``errors[i]`` None, or ``shapes[i]`` None and
        ``errors[i]`` why that one failed -- one failure does not stop the rest.

        FacetedBrep shells of plain polygons are built together in parallel on ``threads`` threads
        (0: every core) with the GIL released, when this ada-cpp has
        ``solids_from_polygons_batch``; their voids and boolean operations are then applied one by
        one. Everything else goes through :meth:`build`, in order."""
        import ada.geom.solids as so
        from ada.geom.booleans import BoolOpEnum

        n = len(geometries)
        shapes: list = [None] * n
        errors: list = [None] * n
        batched: dict[int, list[int]] = {}  # geometry index -> its items (outer, then voids)
        items: list = []
        if hasattr(self._cad, "solids_from_polygons_batch"):
            for i, geometry in enumerate(geometries):
                g = geometry.geometry
                if not isinstance(g, so.FacetedBrep):
                    continue
                loops = [self._faceted_loops(sh) for sh in [g.outer, *g.voids]]
                if any(lp is None for lp in loops):
                    continue
                batched[i] = list(range(len(items), len(items) + len(loops)))
                items.extend(loops)
        built, item_errors = self._cad.solids_from_polygons_batch(items, threads=threads) if items else ([], [])

        for i, geometry in enumerate(geometries):
            try:
                if i not in batched:
                    shapes[i] = self.build(geometry)
                    continue
                first, *voids = batched[i]
                failed = next((item_errors[k] for k in batched[i] if item_errors[k] is not None), None)
                if failed is not None:
                    raise ValueError(failed)
                shape = built[first]
                for k in voids:
                    shape = self.boolean(BoolOpEnum.DIFFERENCE, shape, built[k])
                for op in geometry.bool_operations:
                    shape = self.boolean(op.operator, shape, self.build(op.second_operand))
                shapes[i] = shape
            except Exception as exc:  # noqa: BLE001 - reported per geometry, by design
                shapes[i] = None
                errors[i] = f"{type(exc).__name__}: {exc}"
        return shapes, errors

    def _shell_faces(self, geometry_id, shell) -> list:
        """The face handles of a ClosedShell / OpenShell, each built on its own."""
        from ada.geom import Geometry as _Geometry

        faces = [self.build(_Geometry(geometry_id, face)) for face in shell.cfs_faces]
        if not faces:
            raise NotImplementedError("AdacppBackend.build: shell has no faces")
        return faces

    def _solid_from_faces(self, faces: list) -> ShapeHandle:
        """The solid a closed set of faces bounds (BOPAlgo_MakerVolume), independent of how the
        faces wind. More than one cell (faces that touch inside) is fused back into one solid."""
        from ada.geom.booleans import BoolOpEnum

        volumes = self._cad.make_volumes_from_faces(faces)
        if not volumes:
            raise ValueError("AdacppBackend.build: the faces bound no volume (the shell is not closed)")
        shape = volumes[0]
        for other in volumes[1:]:
            shape = self.boolean(BoolOpEnum.UNION, shape, other)
        return shape

    def _exact_planar_sweep(self, g, area, origins, dir_x, dir_y) -> ShapeHandle | None:
        """A flat section swept along a path of lines and circular arcs, built EXACTLY: a prism
        per straight leg and a revolve about the arc's axis per bend, fused into one solid (the
        leg joints share their faces, unified away); a sharp corner is a mitre, both legs cut by
        the bisector plane. The section frame is carried rigidly -- what the station frames
        ``(origins, dir_x, dir_y)`` do on such a path -- and checked against every station;
        ``None`` when the exact build does not apply (a path that is not lines and arcs, a corner
        turning back on itself, a section not normal to the path, frames that really twist), so
        the caller lofts through the stations instead."""
        import math

        import numpy as np

        import ada.geom.curves as cu
        import ada.geom.surfaces as su
        from ada.geom.booleans import BoolOpEnum
        from ada.geom.sweep_frames import (
            arc_center_normal,
            directrix_segments,
            profile_loops_2d,
        )

        if area.profile_type != su.ProfileType.AREA:
            return None
        try:
            segs = directrix_segments(g.directrix)
        except NotImplementedError:
            segs = None
        if not segs or not all(isinstance(s, (cu.Edge, cu.ArcLine)) for s in segs):
            logger.warning(
                "AdacppBackend: sweep path %s is not lines and arcs; lofting a faceted solid",
                type(g.directrix).__name__,
            )
            return None
        has_arc = any(isinstance(s, cu.ArcLine) for s in segs)

        def v3(p) -> np.ndarray:
            return np.asarray(self._xyz(p), dtype=float)

        def unit(v):
            n = float(np.linalg.norm(v))
            return v / n if n > 1e-15 else None

        def rotate(v, k, a):  # Rodrigues: v about the unit axis k by a radians
            return v * math.cos(a) + np.cross(k, v) * math.sin(a) + k * float(k @ v) * (1.0 - math.cos(a))

        scale = max(1.0, float(np.ptp(origins, axis=0).max()) if len(origins) else 1.0)
        tol = 1e-9 * scale

        def fallback(why: str):
            # Straight legs only: the ruled loft between their sections is exact, nothing is lost.
            (logger.warning if has_arc else logger.debug)("AdacppBackend: %s; lofting the sweep instead", why)
            return None

        # The legs: [kind, start, end, tangent at start, tangent at end, arc data].
        legs = []
        for s in segs:
            p0, p1 = v3(s.start), v3(s.end)
            if isinstance(s, cu.ArcLine):
                try:
                    c, k, r, ang = arc_center_normal(s.start, s.midpoint, s.end)
                except ValueError:
                    return fallback("a degenerate arc in the sweep path")
                legs.append(["arc", p0, p1, unit(np.cross(k, p0 - c)), unit(np.cross(k, p1 - c)), (c, k, r, ang)])
            else:
                t = unit(p1 - p0)
                if t is None:
                    continue  # zero-length leg
                legs.append(["line", p0, p1, t, t, None])
        # A near-zero-length straight leg (export round-off at a joint) has no meaningful direction:
        # merge it into a straight neighbour instead of reading it as two sharp corners.
        short = 1e-6 * scale
        for i in [i for i, lg in enumerate(legs) if lg[0] == "line" and np.linalg.norm(lg[2] - lg[1]) < short]:
            prev_, next_ = (legs[i - 1] if i > 0 else None), (legs[i + 1] if i + 1 < len(legs) else None)
            if prev_ is not None and prev_[0] == "line":
                prev_[2] = legs[i][2]
            elif next_ is not None and next_[0] == "line":
                next_[1] = legs[i][1]
            else:
                continue
            legs[i] = None
        legs = [lg for lg in legs if lg is not None]
        for lg in legs:
            if lg[0] == "line":
                lg[3] = lg[4] = unit(lg[2] - lg[1])
        # Sharp corners between legs: mitred (both legs cut by the bisector plane).
        kinks = {}  # leg index i -> (corner point, unit bisector) between legs i and i + 1
        for i in range(len(legs) - 1):
            t_in, t_out = legs[i][4], legs[i + 1][3]
            cos_turn = float(t_in @ t_out)
            if cos_turn < 1.0 - 1e-12:
                if cos_turn < math.cos(math.radians(150.0)):
                    return fallback("the sweep path turns back on itself at a corner")
                kinks[i] = (legs[i][2], unit(t_in + t_out))

        cur_x = unit(np.asarray(dir_x[0], dtype=float))
        y0 = unit(np.asarray(dir_y[0], dtype=float))
        if not legs or cur_x is None or y0 is None:
            return None
        t_start = legs[0][3]
        # +1: dir_x x dir_y runs along the path; -1: against it (the fixed-reference framing), the
        # section is then placed mirrored -- profile u negated against -dir_x, the same points.
        hand = float(np.cross(cur_x, y0) @ t_start)
        if abs(float(cur_x @ t_start)) > 1e-6 or abs(abs(hand) - 1.0) > 1e-6:
            return fallback("the section is not normal to the sweep path")
        hand = 1.0 if hand > 0 else -1.0

        # Frame of every leg at its start (an arc turns it about its axis, a corner by the minimal
        # rotation from the incoming to the outgoing tangent -- what the station frames do).
        starts, ends = [], []
        for i, (kind, p0, p1, t0, t1, arc) in enumerate(legs):
            starts.append(cur_x)
            if kind == "arc":
                cur_x = rotate(cur_x, arc[1], arc[3])
            ends.append(cur_x)
            if i in kinks:
                t_out = legs[i + 1][3]
                ax = unit(np.cross(t1, t_out))
                if ax is not None:
                    cur_x = rotate(cur_x, ax, math.acos(max(-1.0, min(1.0, float(t1 @ t_out)))))

        # Check every station against that carry. A station frame may differ from it by a half
        # turn about the path (a fixed reference parallel to the tangent somewhere flips the
        # frame) or by a mirror the section is symmetric under: the same placed section, so the
        # rigid carry is kept. Anything else is a real twist, which the loft follows.
        loops = profile_loops_2d(area)
        loop_tol = 1e-6 * max(1e-12, float(np.ptp(np.vstack(loops), axis=0).max()))

        def section_invariant(m) -> bool:
            for lp in loops:
                mapped = lp @ m
                if np.abs(mapped[:, None, :] - lp[None, :, :]).max(axis=2).min(axis=1).max() > loop_tol:
                    return False
            return True

        corner_pts = [kp for kp, _ in kinks.values()]
        for o, dx, dy in zip(np.asarray(origins, float), np.asarray(dir_x, float), np.asarray(dir_y, float)):
            if any(float(np.linalg.norm(o - kp)) < tol for kp in corner_pts):
                continue  # a mitre station: its section is stretched into the bisector plane
            for (kind, p0, p1, t0, t1, arc), x_leg in zip(legs, starts):
                if kind == "line":
                    d = p1 - p0
                    s_ = float((o - p0) @ d) / float(d @ d)
                    if -1e-9 <= s_ <= 1 + 1e-9 and float(np.linalg.norm(p0 + s_ * d - o)) < tol:
                        ex, t_here = x_leg, t0
                        break
                else:
                    c, k, r, ang = arc
                    rel = o - c
                    if abs(float(rel @ k)) > tol or abs(float(np.linalg.norm(rel)) - r) > tol:
                        continue
                    u = (p0 - c) / r
                    phi = math.atan2(float(rel @ np.cross(k, u)), float(rel @ u))
                    if phi < -1e-9:
                        phi += 2.0 * math.pi
                    if phi <= ang + 1e-9:
                        ex, t_here = rotate(x_leg, k, phi), rotate(t0, k, phi)
                        break
            else:
                return fallback("a sweep station lies off its path")
            dx, dy = unit(dx), unit(dy)
            if dx is None or dy is None:
                return fallback("a degenerate sweep station frame")
            ey = hand * np.cross(t_here, ex)
            # (u, v) at this station lands at (u, v) @ m in the carried frame
            m = np.array([[dx @ ex, dx @ ey], [dy @ ex, dy @ ey]])
            if np.abs(m - np.eye(2)).max() <= 1e-6:
                continue
            if np.abs(m @ m.T - np.eye(2)).max() > 1e-6 or not section_invariant(m):
                return fallback("the sweep frames twist along the path")

        def encode(curve):
            recs = self._encode_curve(curve)
            if hand < 0:  # mirror u: the x of every point record (a circle: its centre only)
                recs = [[-v if (i in (1, 4, 7) if r[0] < 2 else i == 1) else v for i, v in enumerate(r)] for r in recs]
            return recs

        outer = encode(area.outer_curve)
        inners = [encode(c) for c in area.inner_curves]
        fuse_unify = getattr(self._cad, "fuse_unify", None)

        def fuse(a, b):
            fused = fuse_unify(a, b) if fuse_unify is not None else None
            return fused if fused is not None else self.boolean(BoolOpEnum.UNION, a, b)

        def prism(p, t, x, depth):
            return self._cad.build_extruded_area_solid(
                outer, inners, p.tolist(), t.tolist(), (hand * x).tolist(), depth, True
            )

        extent = float(np.max(np.linalg.norm(np.vstack(loops), axis=1)))
        pieces = []
        for i, ((kind, p0, p1, t0, t1, arc), x_leg, x_end) in enumerate(zip(legs, starts, ends)):
            if kind == "line":
                piece = prism(p0, t0, x_leg, float(np.linalg.norm(p1 - p0)))
            else:
                c, k, r, ang = arc
                piece = self._cad.build_revolved_area_solid(
                    outer,
                    inners,
                    p0.tolist(),
                    t0.tolist(),
                    (hand * x_leg).tolist(),
                    c.tolist(),
                    k.tolist(),
                    math.degrees(ang),
                    True,
                )
            # Mitred ends: run the leg straight on past the corner, then cut it at the bisector.
            for j, at_end in ((i - 1, False), (i, True)):
                if j not in kinks:
                    continue
                kp, b = kinks[j]
                turn = math.acos(max(-1.0, min(1.0, float(legs[j][4] @ legs[j + 1][3]))))
                ext = extent * math.tan(0.5 * turn) + 0.1 * extent
                if at_end:
                    piece = fuse(piece, prism(p1, t1, x_end, ext))
                else:
                    piece = fuse(prism(p0 - ext * t0, t0, x_leg, ext), piece)
                # A block on the far side of the bisector plane, local to the corner (a half-space
                # would also cut a long bend that comes back round past the plane).
                n = b if at_end else -b
                h = 2.0 * (extent + ext)
                sq = [
                    [0.0, -h, -h, 0, h, -h, 0],
                    [0.0, h, -h, 0, h, h, 0],
                    [0.0, h, h, 0, -h, h, 0],
                    [0.0, -h, h, 0, -h, -h, 0],
                ]
                ref = np.cross(n, [1.0, 0.0, 0.0] if abs(n[0]) < 0.9 else [0.0, 1.0, 0.0])
                block = self._cad.build_extruded_area_solid(
                    sq, [], kp.tolist(), n.tolist(), unit(ref).tolist(), h, True
                )
                piece = self.boolean(BoolOpEnum.DIFFERENCE, piece, block)
            pieces.append(piece)
        shape = pieces[0]
        for piece in pieces[1:]:
            shape = fuse(shape, piece)
        if len(pieces) > 1 and fuse_unify is None and hasattr(self._cad, "unify_coplanar_faces"):
            shape = self._cad.unify_coplanar_faces(shape)
        if hasattr(self._cad, "tighten_tolerance"):
            tight, ok = self._cad.tighten_tolerance(shape)
            if ok:
                shape = tight
        if not self.is_valid(shape):
            return fallback("the exact sweep came out invalid")
        return shape

    def _loft_planar_sweep(self, g, area, frames=None) -> ShapeHandle:
        """A flat section swept along a path: built exactly from prisms and revolves when the
        path is lines and arcs (:meth:`_exact_planar_sweep`); otherwise the section is placed at
        every station of the shared sweep frames (``ada.geom.sweep_frames.frames_for_solid`` -- the
        stations the NGEOM stream and OCC builders use -- or ``frames`` when given) and lofted
        (ruled) through them. Each void is lofted the same way and cut out, so a tube stays hollow."""
        import numpy as np

        from ada.geom.booleans import BoolOpEnum
        from ada.geom.sweep_frames import (
            decimate_stations,
            extend_stations,
            frames_for_solid,
            profile_loops_2d,
        )

        origins, dir_x, dir_y = frames_for_solid(g) if frames is None else (np.asarray(a, float) for a in frames)
        if len(origins) >= 2:
            check = (origins, dir_x, dir_y)
            if frames is None and getattr(g, "precomputed_frames", None) is None:
                # The fixed-reference framing at exact path tangents (frames_for_solid takes them
                # from finite differences, a few degrees off at the ends of a bend).
                try:
                    check = _exact_fixed_reference_frames(g.directrix, g.fixed_reference)
                except (NotImplementedError, ValueError):
                    pass
            try:
                exact = self._exact_planar_sweep(g, area, *check)
            except Exception as exc:  # noqa: BLE001 - a kernel refusal (an open profile, ...): loft
                logger.warning("AdacppBackend: exact sweep failed (%s); lofting the sweep instead", exc)
                exact = None
            if exact is not None:
                return exact
        if len(origins) < 2:
            raise NotImplementedError("FixedReferenceSweptAreaSolid: directrix has < 2 stations")
        loops = profile_loops_2d(area)
        extent = float(np.ptp(np.vstack(loops), axis=0).max())
        keep = decimate_stations(origins, dir_x, dir_y, extent)
        stations = origins[keep], dir_x[keep], dir_y[keep]
        # Void cutters run past both ends so their caps are not coplanar with the solid's.
        cut_stations = extend_stations(*stations, 0.05 * extent)

        def loft(loop: np.ndarray, o, dx, dy) -> ShapeHandle:
            sections = [o[i] + loop[:, :1] * dx[i] + loop[:, 1:2] * dy[i] for i in range(len(o))]
            return self.loft_profiles([s.tolist() for s in sections], ruled=True, solid=True)

        shape = loft(loops[0], *stations)
        for inner in loops[1:]:
            shape = self.boolean(BoolOpEnum.DIFFERENCE, shape, loft(inner, *cut_stations))
        return shape

    @staticmethod
    def _xyz(p) -> list[float]:
        c = list(p)
        return [float(c[0]), float(c[1]), float(c[2]) if len(c) > 2 else 0.0]

    @staticmethod
    def _to_world(position, local) -> list[float]:
        """Transform a point in an Axis2Placement3D's local frame to world coordinates."""
        import numpy as np

        loc = np.asarray(list(position.location), dtype=float)
        z = np.asarray(list(position.axis) if position.axis is not None else (0, 0, 1), dtype=float)
        x = np.asarray(list(position.ref_direction) if position.ref_direction is not None else (1, 0, 0), dtype=float)
        z = z / (np.linalg.norm(z) or 1.0)
        x = x / (np.linalg.norm(x) or 1.0)
        y = np.cross(z, x)
        lx, ly, lz = local
        w = loc + lx * x + ly * y + lz * z
        return [float(v) for v in w]

    @staticmethod
    def _arc_midpoint(circle, p_start, p_end, sense: bool = True) -> list[float]:
        """A point on ``circle`` at the angle bisecting start→end (along ``sense``) — the
        midpoint an arc edge record (kind 1) needs."""
        import numpy as np

        c = np.asarray(list(circle.position.location), dtype=float)
        z = np.asarray(list(circle.position.axis), dtype=float)
        x = np.asarray(list(circle.position.ref_direction), dtype=float)
        z = z / (np.linalg.norm(z) or 1.0)
        x = x / (np.linalg.norm(x) or 1.0)
        y = np.cross(z, x)
        r = float(circle.radius)

        def ang(p):
            d = np.asarray(list(p), dtype=float) - c
            return np.arctan2(float(d @ y), float(d @ x))

        a0, a1 = ang(p_start), ang(p_end)
        if sense and a1 <= a0:
            a1 += 2.0 * np.pi
        elif not sense and a1 >= a0:
            a1 -= 2.0 * np.pi
        am = 0.5 * (a0 + a1)
        m = c + r * (np.cos(am) * x + np.sin(am) * y)
        return [float(v) for v in m]

    def _encode_curve(self, curve) -> list[list[float]]:
        # Encode an ada.geom profile curve as adacpp edge records:
        #   line=[0, p1, p2], arc=[1, start, mid, end], circle=[2, centre, axis, r].
        import ada.geom.curves as cu

        if isinstance(curve, cu.IndexedPolyCurve):
            edges = []
            for seg in curve.segments:
                if isinstance(seg, cu.ArcLine):
                    edges.append([1.0, *self._xyz(seg.start), *self._xyz(seg.midpoint), *self._xyz(seg.end)])
                elif isinstance(seg, cu.BSplineCurveWithKnots):
                    # adacpp's edge-record vocabulary is line/arc/circle — an analytic B-spline
                    # boundary edge is sampled here, at the tessellation boundary (same policy as
                    # the NGEOM serializer's _loop_points_3d).
                    pts = seg.sample(max(16, int(seg.degree) * 8))
                    edges.extend([0.0, *self._xyz(a), *self._xyz(b)] for a, b in zip(pts[:-1], pts[1:]))
                else:  # Edge — straight line
                    edges.append([0.0, *self._xyz(seg.start), *self._xyz(seg.end)])
            return edges
        if isinstance(curve, cu.Circle):
            axis = self._xyz(curve.position.axis) if curve.position.axis is not None else [0.0, 0.0, 1.0]
            return [[2.0, *self._xyz(curve.position.location), *axis, float(curve.radius)]]
        if isinstance(curve, cu.Edge) and not isinstance(curve, cu.ArcLine):
            # Bare line segment (sectionless SAT wire body).
            return [[0.0, *self._xyz(curve.start), *self._xyz(curve.end)]]
        if isinstance(curve, cu.ArcLine):
            return [[1.0, *self._xyz(curve.start), *self._xyz(curve.midpoint), *self._xyz(curve.end)]]
        if isinstance(curve, cu.PolyLine):
            pts = curve.points
            return [[0.0, *self._xyz(a), *self._xyz(b)] for a, b in zip(pts[:-1], pts[1:])]
        if isinstance(curve, cu.TrimmedCurve):
            import numpy as _np

            from ada.geom.points import Point as _Point

            b, t1, t2 = curve.basis_curve, curve.trim1, curve.trim2
            if isinstance(b, cu.Line):
                # Parameter trims evaluate on P(t) = pnt + t*dir — the reader
                # keeps the IfcVector magnitude in ``dir`` so t is unscaled.
                def _line_pt(t):
                    if isinstance(t, _Point):
                        return self._xyz(t)
                    p = _np.asarray(self._xyz(b.pnt), dtype=float)
                    d = _np.asarray(self._xyz(b.dir), dtype=float)
                    return [float(v) for v in p + float(t) * d]

                return [[0.0, *_line_pt(t1), *_line_pt(t2)]]
            if isinstance(b, cu.Circle):
                # Parameter trims are angles (radians, normalized at read) in
                # the circle's own x/y frame — the same frame _arc_midpoint
                # measures in, so sense/wrap handling is shared.
                def _circle_pt(t):
                    if isinstance(t, _Point):
                        return self._xyz(t)
                    c = _np.asarray(self._xyz(b.position.location), dtype=float)
                    z = _np.asarray(
                        self._xyz(b.position.axis) if b.position.axis is not None else [0, 0, 1], dtype=float
                    )
                    x = _np.asarray(
                        self._xyz(b.position.ref_direction) if b.position.ref_direction is not None else [1, 0, 0],
                        dtype=float,
                    )
                    z = z / (_np.linalg.norm(z) or 1.0)
                    x = x / (_np.linalg.norm(x) or 1.0)
                    y = _np.cross(z, x)
                    w = c + float(b.radius) * (_np.cos(float(t)) * x + _np.sin(float(t)) * y)
                    return [float(v) for v in w]

                p1, p2 = _circle_pt(t1), _circle_pt(t2)
                mid = self._arc_midpoint(b, p1, p2, curve.sense_agreement)
                return [[1.0, *p1, *mid, *p2]]
            if isinstance(b, cu.Ellipse):
                # EXACT: the ellipse edge record (kind 4, the one _encode_oriented_edge writes),
                # trimmed between the arc's two points -- not a polyline of it. A dished end
                # revolved from a sampled quarter ellipse was a faceted solid with a volume
                # short by the chords. The record trims walking the parameter up from start to
                # end, so an arc run against the ellipse is the same point set about the
                # opposite axis (see _encode_oriented_edge).
                c = _np.asarray(self._xyz(b.position.location), dtype=float)
                z = _np.asarray(self._xyz(b.position.axis) if b.position.axis is not None else [0, 0, 1], dtype=float)
                x = _np.asarray(
                    self._xyz(b.position.ref_direction) if b.position.ref_direction is not None else [1, 0, 0],
                    dtype=float,
                )
                z = z / (_np.linalg.norm(z) or 1.0)
                x = x / (_np.linalg.norm(x) or 1.0)
                y = _np.cross(z, x)
                sa1, sa2 = float(b.semi_axis1), float(b.semi_axis2)

                def _param_of(t):
                    if not isinstance(t, _Point):
                        return float(t)
                    d = _np.asarray(self._xyz(t), dtype=float) - c
                    return float(_np.arctan2(float(d @ y) / sa2, float(d @ x) / sa1))

                a0, a1 = _param_of(t1), _param_of(t2)
                p0 = c + sa1 * _np.cos(a0) * x + sa2 * _np.sin(a0) * y
                p1 = c + sa1 * _np.cos(a1) * x + sa2 * _np.sin(a1) * y
                axis = z if curve.sense_agreement else -z
                # The kernel's ellipse takes its MAJOR radius first and refuses a minor one there
                # (gp_Elips: "invalid construction parameters"): a taller-than-wide quarter ellipse
                # is the same point set with its reference turned onto the longer semi-axis.
                if sa1 < sa2:
                    x, sa1, sa2 = y, sa2, sa1
                return [
                    [
                        4.0,
                        *[float(v) for v in c],
                        *[float(v) for v in axis],
                        *[float(v) for v in x],
                        sa1,
                        sa2,
                        1.0,
                        *[float(v) for v in p0],
                        *[float(v) for v in p1],
                    ]
                ]
            raise NotImplementedError(
                f"AdacppBackend.build: TrimmedCurve basis {type(b).__name__!r} not yet ported to adacpp."
            )
        if isinstance(curve, cu.CompositeCurve):
            edges = []
            for seg in curve.segments:
                edges.extend(self._encode_curve(seg.parent_curve))
            return edges
        if isinstance(curve, cu.GeometricCurveSet):
            # Loose curve collection (STEP wireframe body) — concatenate the
            # member encodings; the records stay independent edges.
            edges = []
            for element in curve.elements:
                edges.extend(self._encode_curve(element))
            return edges
        if isinstance(curve, cu.GradientCurve):
            # Alignment directrix (IFC4x3): clothoid segments have no analytic
            # edge record — encode the sampled polyline (shared with the
            # NGEOM SweepN tessellation path, which uses the same evaluator).
            import numpy as _np

            from ada.cadit.ngeom._alignment_sweep import gradient_curve_points

            pts = gradient_curve_points(curve, n_per=100)
            return [
                [0.0, *[float(v) for v in a], *[float(v) for v in b]]
                for a, b in zip(pts[:-1], pts[1:])
                if float(_np.linalg.norm(b - a)) > 1e-9
            ]
        raise NotImplementedError(
            f"AdacppBackend.build: profile curve {type(curve).__name__!r} not yet ported to adacpp."
        )

    def _encode_generatrix(self, curve) -> list[float]:
        """Encode a bare generatrix/swept curve (the meridian of a SurfaceOfRevolution or
        the swept curve of a SurfaceOfLinearExtrusion) as a single adacpp curve record
        (geom_curve_from_record layout). Full/untrimmed — the face bounds trim the surface.
        B-spline is the STEP case; circle handled too. Mirrors _encode_oriented_edge's curve arms."""
        import ada.geom.curves as cu

        if isinstance(curve, (cu.BSplineCurveWithKnots, cu.RationalBSplineCurveWithKnots)):
            poles = [self._xyz(p) for p in curve.control_points_list]
            knots = [float(k) for k in curve.knots]
            mults = [float(m) for m in curve.knot_multiplicities]
            rational = isinstance(curve, cu.RationalBSplineCurveWithKnots)
            # [kind=3, degree, rational, trim=0, t0, t1, pstart(3), pend(3), n_poles, poles..., n_knots, knots, mults, weights?]
            rec: list[float] = [
                3.0,
                float(curve.degree),
                1.0 if rational else 0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                0.0,
                float(len(poles)),
            ]
            for p in poles:
                rec += [float(p[0]), float(p[1]), float(p[2])]
            rec += [float(len(knots))] + knots + mults
            if rational:
                rec += [float(w) for w in curve.weights_data]
            return rec
        if isinstance(curve, cu.Circle):
            pos = curve.position
            return [2.0, *self._xyz(pos.location), *self._xyz(pos.axis), float(curve.radius)]
        raise NotImplementedError(
            f"AdacppBackend: surface generatrix {type(curve).__name__!r} not yet ported to adacpp"
        )

    def _encode_oriented_edge(self, oe) -> list[float]:
        """Encode an OrientedEdge / Edge as an adacpp edge record (the layout
        adacpp's edge_from_record consumes). Mirrors OccBackend's
        make_edge_from_edge: line / circle (full|trimmed) / ellipse / B-spline
        (rational, full|trimmed). Straight-line fallback when the underlying
        3D curve geometry isn't one of those."""
        import ada.geom.curves as cu

        start, end = self._xyz(oe.start), self._xyz(oe.end)
        closed = all(abs(a - b) <= 1e-6 for a, b in zip(start, end))
        t_start = getattr(oe, "t_start", None)
        t_end = getattr(oe, "t_end", None)
        has_trim = t_start is not None and t_end is not None and not closed

        ee = getattr(oe, "edge_element", None)
        curve = ee.edge_geometry if isinstance(ee, cu.EdgeCurve) else None
        # A closed curve built whole has no endpoints to say which way its loop runs it, so the
        # edge's sense has to (as OccBackend's make_edge_from_edge reads it): a round hole is the
        # curve run backwards. The record has no orientation field, so a backwards run is
        # encoded as the same point set parameterised the other way -- a circle or ellipse about
        # the opposite axis, a B-spline with its poles and knots reversed. Encoded forward, a
        # hole wound like its outline and the face measured the outline plus the hole
        # (Krande/adapy#435).
        backwards = closed and not bool(getattr(ee, "same_sense", True))

        if isinstance(curve, cu.Circle):
            pos = curve.position
            loc, axis = self._xyz(pos.location), self._xyz(pos.axis)
            if backwards:
                axis = [-c for c in axis]
            # ref_direction is the circle's angular origin (param 0). It MUST be carried so the
            # arc/closed-circle vertices land where the adjacent edges (e.g. a cylinder/torus
            # seam line) attach — without it adacpp placed them at OCC's default x-axis and the
            # boundary wire wouldn't close ("wire build failed"). Mirrors the Ellipse branch.
            ref = self._xyz(pos.ref_direction) if pos.ref_direction is not None else [1.0, 0.0, 0.0]
            r = float(curve.radius)
            if closed:
                # Full circle: anchor the edge vertex at the start point so a seam connects there.
                return [2.0, *loc, *axis, *ref, r, *start]
            if has_trim:
                t0, t1 = float(t_start), float(t_end)
                if t0 > t1:
                    # Run against the circle: the record's trim is taken increasing on a periodic
                    # curve, so (pi/2, 0) went the long way round (measured: GeniE's quarter
                    # cylinder built invalid at 3 pi). The arc through its middle runs start to
                    # end (Krande/adapy#435).
                    mid = _circle_point(loc, axis, ref, r, 0.5 * (t0 + t1))
                    return [1.0, *start, *mid, *end]
                return [5.0, *loc, *axis, *ref, r, t0, t1]
            # No explicit trim: recover the arc's angular extent from the endpoints (CCW from
            # start to end, matching OccBackend's two-point arc). WITHOUT this the arc collapsed
            # to a chord ([0, start, end]) → the face lost the surface and BRepMesh tessellated it
            # flat (a cylinder wall meshed toward its axis). Emitting the real arc keeps the
            # boundary on the cylinder so the analytic face meshes correctly on the adacpp backend.
            t0 = _circle_param(start, loc, axis, ref)
            t1 = _circle_param(end, loc, axis, ref)
            while t1 <= t0 + 1e-12:
                t1 += 2.0 * math.pi
            return [5.0, *loc, *axis, *ref, r, t0, t1]
        if isinstance(curve, cu.Ellipse):
            pos = curve.position
            loc, axis, ref = self._xyz(pos.location), self._xyz(pos.axis), self._xyz(pos.ref_direction)
            s1, s2 = float(curve.semi_axis1), float(curve.semi_axis2)
            # An arc run against the ellipse (t_start > t_end): the record trims between its points
            # walking the parameter up, which is the other arc between them (measured: a quarter
            # sector run backwards built as three quarters). About the opposite axis, up from start
            # to end is the arc the edge runs (Krande/adapy#435).
            if backwards or (has_trim and float(t_start) > float(t_end)):
                axis = [-c for c in axis]
            if closed:
                return [4.0, *loc, *axis, *ref, s1, s2, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]
            return [4.0, *loc, *axis, *ref, s1, s2, 1.0, *start, *end]
        if isinstance(curve, (cu.BSplineCurveWithKnots, cu.RationalBSplineCurveWithKnots)):
            poles = [self._xyz(p) for p in curve.control_points_list]
            knots = [float(k) for k in curve.knots]
            mults = [float(m) for m in curve.knot_multiplicities]
            rational = isinstance(curve, cu.RationalBSplineCurveWithKnots)
            weights = [float(w) for w in curve.weights_data] if rational else []
            if backwards:
                # t -> (first + last) - t: the same curve, run from its end to its start
                poles, weights, mults = poles[::-1], weights[::-1], mults[::-1]
                knots = [knots[0] + knots[-1] - k for k in reversed(knots)]
            rec = [
                3.0,
                float(curve.degree),
                1.0 if rational else 0.0,
                1.0 if has_trim else 0.0,
                float(t_start or 0.0),
                float(t_end or 0.0),
                # start/end points: when the edge carries no parametric trim, the curve is a
                # full b-spline and these points define the segment to keep — adacpp trims by
                # projecting them onto the curve (mirrors OccBackend.make_edge_from_edge).
                *start,
                *end,
                float(len(poles)),
            ]
            for p in poles:
                rec += p
            rec += [float(len(knots)), *knots, *mults]
            if rational:
                rec += weights
            return rec
        # Line, no geometry, or unsupported → straight segment.
        return [0.0, *start, *end]

    @staticmethod
    def _encode_pcurve(
        pc,
        t_start: float | None = None,
        t_end: float | None = None,
        p_start=None,
        p_end=None,
    ) -> list[float]:
        """Encode a Pcurve2dBSpline (2D UV curve on the face surface) as a
        kind-6 edge record for adacpp.cad.build_advanced_face_bspline.

        ``t_start``/``t_end`` are the owning edge's parametric trim on the
        underlying curve; ``p_start``/``p_end`` its declared 3D vertices. SAT
        pcurves typically span the FULL underlying curve, not just the edge's
        segment — without a trim adacpp built the edge over the whole pcurve,
        the wire endpoints landed metres apart and the face failed with "wire
        build failed". The t-params alone aren't enough either: an ACIS bs2
        pcurve is a fit approximation with its OWN parameterization, so the
        edge's curve-params land slightly off on the pcurve (cm-scale 3D error
        on this data). The 3D vertices let adacpp trim geometrically
        (point → surface UV → pcurve param). Appended as an optional
        [2.0, t0, t1, sx, sy, sz, ex, ey, ez] tail (flag-detected,
        back-compatible; flag 1.0 = params-only legacy tail)."""
        cps = pc.control_points_2d
        knots = [float(k) for k in pc.knots]
        mults = [float(m) for m in pc.knot_multiplicities]
        rational = bool(pc.weights)
        rec = [6.0, float(pc.degree), 1.0 if rational else 0.0, 1.0 if pc.closed else 0.0, float(len(cps))]
        for cp in cps:
            rec += [float(cp[0]), float(cp[1])]
        rec += [float(len(knots)), *knots, *mults]
        if rational:
            rec += [float(w) for w in pc.weights]
        if t_start is not None and t_end is not None:
            if p_start is not None and p_end is not None:
                rec += [2.0, float(t_start), float(t_end)]
                rec += [float(c) for c in list(p_start)[:3]] + [float(c) for c in list(p_end)[:3]]
            else:
                rec += [1.0, float(t_start), float(t_end)]
        return rec

    def _encode_face_bound(self, fb) -> list[list[float]]:
        """Encode a FaceBound's loop as adacpp edge records. An EdgeLoop maps each
        OrientedEdge (pcurve → kind-6, else its 3D edge); a PolyLoop (a polygon of
        points — how the analytic flat faces + their hole loops arrive) maps to straight
        line edges between consecutive points, closing the loop. Without the PolyLoop arm
        the bound encoded to an EMPTY edge list and build_advanced_face_planar failed the
        wire build (flat faces-with-holes were unbuildable on the adacpp backend)."""
        import ada.geom.curves as cu

        bound = fb.bound
        if isinstance(bound, cu.PolyLoop):
            pts = [self._xyz(p) for p in bound.polygon]
            n = len(pts)
            return [[0.0, *pts[i], *pts[(i + 1) % n]] for i in range(n)]
        edge_list = bound.edge_list if isinstance(bound, cu.EdgeLoop) else []
        out = []
        for oe in edge_list:
            pc = getattr(oe, "pcurve", None)
            if pc is not None:
                out.append(
                    self._encode_pcurve(
                        pc,
                        getattr(oe, "t_start", None),
                        getattr(oe, "t_end", None),
                        getattr(oe, "start", None),
                        getattr(oe, "end", None),
                    )
                )
            else:
                out.append(self._encode_oriented_edge(oe))
        return out

    def make_wire(self, points: "list") -> ShapeHandle:
        return self._cad.make_wire([[float(c) for c in self._xyz(p)] for p in points])

    def polygon_face(self, points: "list") -> ShapeHandle:
        return self._cad.polygon_face([[float(c) for c in self._xyz(p)] for p in points])

    def loft_profiles(
        self, profiles: "list[list[tuple[float, float, float]]]", ruled: bool = True, solid: bool = True
    ) -> ShapeHandle:
        return self._cad.loft_profiles(
            [[[float(c) for c in self._xyz(p)] for p in prof] for prof in profiles], ruled, solid
        )

    def section_with_plane(self, shape: ShapeHandle, origin, normal, size: float = 1000.0) -> ShapeHandle:
        return self._cad.section_with_plane(shape, self._xyz(origin), list(normal), float(size))

    def make_box(self, dx: float, dy: float, dz: float) -> ShapeHandle:
        return self._cad.make_box(dx, dy, dz)

    def make_cylinder(self, radius: float, height: float) -> ShapeHandle:
        return self._cad.make_cylinder(radius, height)

    def make_sphere(self, radius: float) -> ShapeHandle:
        return self._cad.make_sphere(radius)

    def tessellate(self, shape: ShapeHandle, linear_deflection: float = -1.0) -> Mesh:
        return self._cad.tessellate(shape, linear_deflection)

    def tessellate_batch(self, shapes: "list[ShapeHandle]", linear_deflection: float = -1.0) -> "BatchMesh":
        # Native single-call batch when the loaded ada-cpp build provides it
        # (returns one combined Mesh with a GroupReference per shape); otherwise
        # fall back to the per-shape loop so the API works on older builds.
        fn = getattr(self._cad, "tessellate_batch", None)
        if fn is None:
            return tessellate_batch_via_loop(self, shapes, linear_deflection)
        import numpy as np

        mesh = fn(list(shapes), linear_deflection)
        groups = [
            MeshGroup(node_id=g.node_id, start=g.start, length=g.length, vstart=g.vstart, vlength=g.vlength)
            for g in mesh.groups
        ]
        nrm = np.asarray(mesh.normals)
        # mesh_type: glTF primitive mode (4=TRIANGLES, 1=LINES for curve-only bodies). Older
        # adacpp builds' Mesh has no mesh_type attr → default TRIANGLES. The binding returns a
        # MeshType enum whose int value already equals the glTF mode.
        mt = getattr(mesh, "mesh_type", None)
        mesh_type = int(getattr(mt, "value", mt)) if mt is not None else 4
        return BatchMesh(
            positions=np.asarray(mesh.positions),
            indices=np.asarray(mesh.indices),
            groups=groups,
            normals=nrm if nrm.size else None,
            mesh_type=mesh_type,
        )

    def ifc_taxonomy_settings(self) -> "list[dict]":
        """Enumerate the ifcopenshell taxonomy ConversionSettings exposed by
        adacpp as ``[{name, type, default}, ...]`` — for tuning the occ/cgal/
        hybrid kernels (and for the frontend to render dynamically). Empty when
        the adacpp build predates the settings interface."""
        fn = getattr(self._cad, "ifc_taxonomy_settings", None)
        return list(fn()) if fn is not None else []

    def tessellate_stream(
        self,
        items: "list[tuple[str, object]]",
        pipeline: str = "libtess2",
        deflection: float = 0.0,
        angular_deg: float = DEFAULT_STREAM_TESS_ANGULAR_DEG,
        settings: "dict | None" = None,
        threads: int = 1,
        model_scale: float = 0.0,
    ) -> "BatchMesh":
        """Tessellate a stream of ``(id, ada.geom geometry)`` via adacpp's NGEOM pipeline.

        Serializes the geometry to the NGEOM buffer (the neutral-schema contract — no
        per-object ``build``/ShapeHandle round-trip) and tessellates it in one C++ call,
        returning a combined ``BatchMesh`` with a group per input id (``node_id`` = the
        item's position). ``pipeline``: ``libtess2`` (OCC-free) | ``occ`` | ``cgal``
        (ifcopenshell taxonomy kernels). ``geometry`` is an ``ada.geom`` solid/face-set,
        or a ``core.Geometry`` wrapper — the wrapper's ``bool_operations`` are folded
        into the buffer as a BOOLEAN_RESULT chain (unmappable items are skipped)."""
        from ada.cadit.ngeom import serialize_geometries

        return self.tessellate_stream_buffer(
            serialize_geometries(items),
            pipeline=pipeline,
            deflection=deflection,
            angular_deg=angular_deg,
            settings=settings,
            threads=threads,
            model_scale=model_scale,
        )

    def tessellate_stream_buffer(
        self,
        buffer,
        *,
        pipeline: str = "libtess2",
        deflection: float = 0.0,
        angular_deg: float = DEFAULT_STREAM_TESS_ANGULAR_DEG,
        settings: "dict | None" = None,
        threads: int = 1,
        model_scale: float = 0.0,
    ) -> "BatchMesh":
        """Tessellate a pre-encoded NGEOM buffer — the fast path for blobs already in
        the neutral form (a lazy ``ShapeStore``'s stored solid, a cached ``.ngeom``
        file): no hydration and no re-serialization, the buffer goes straight to the
        C++ kernel."""
        fn = getattr(self._cad, "tessellate_stream", None)
        if fn is None:
            raise NotImplementedError(
                "this adacpp build has no tessellate_stream — upgrade ada-cpp to a release that includes it"
            )
        import numpy as np

        if not isinstance(buffer, (bytes, bytearray)):
            # adacpp's binding currently takes nb::bytes only; drop this coercion once
            # the buffer-protocol/zero-copy adacpp change lands.
            buffer = bytes(buffer)
        # ``settings`` overrides the ifcopenshell ConversionSettings for the taxonomy paths
        # (occ/cgal/hybrid); ignored by libtess2. ``threads`` (>1) parallelises a root's faces
        # in the libtess2 path — opt-in, so the STEP->GLB process pool (which parallelises across
        # solids) stays serial per call and doesn't oversubscribe. The signature grew
        # (settings, then threads); try the fullest form and fall back for older adacpp builds.
        try:
            # model_scale (>0 => adaptive per-surface density) is the newest param; try it first
            # and fall back for older adacpp builds (which drop it along with threads/settings).
            try:
                mesh = fn(
                    buffer, pipeline, deflection, angular_deg, dict(settings or {}), int(threads), float(model_scale)
                )
            except TypeError:
                if float(model_scale) > 0.0:
                    logger.debug("adacpp build has no tessellate_stream model_scale param; fixed angular_deg")
                mesh = fn(buffer, pipeline, deflection, angular_deg, dict(settings or {}), int(threads))
        except TypeError:
            if int(threads) > 1:
                logger.debug("adacpp build has no tessellate_stream threads param; running serial")
            if settings:
                try:
                    mesh = fn(buffer, pipeline, deflection, angular_deg, dict(settings))
                except TypeError:
                    logger.warning("adacpp build has no taxonomy settings param; ignoring %r", settings)
                    mesh = fn(buffer, pipeline, deflection, angular_deg)
            else:
                mesh = fn(buffer, pipeline, deflection, angular_deg)
        groups = [
            MeshGroup(node_id=g.node_id, start=g.start, length=g.length, vstart=g.vstart, vlength=g.vlength)
            for g in mesh.groups
        ]
        nrm = np.asarray(mesh.normals)
        # mesh_type: glTF primitive mode (4=TRIANGLES, 1=LINES for curve-only bodies). Older
        # adacpp builds' Mesh has no mesh_type attr → default TRIANGLES. The binding returns a
        # MeshType enum whose int value already equals the glTF mode.
        mt = getattr(mesh, "mesh_type", None)
        mesh_type = int(getattr(mt, "value", mt)) if mt is not None else 4
        return BatchMesh(
            positions=np.asarray(mesh.positions),
            indices=np.asarray(mesh.indices),
            groups=groups,
            normals=nrm if nrm.size else None,
            mesh_type=mesh_type,
        )

    def bbox(
        self, shape: ShapeHandle, optimal: bool = True, use_mesh: bool = False
    ) -> tuple[float, float, float, float, float, float]:
        # adacpp.cad.bbox honors `optimal` (optimal=False = fast loose Add box,
        # skipping AddOptimal's per-face BSpline refinement — for rough-extent
        # probes like the empty-body guard). use_mesh doesn't apply (analytic).
        # Older adacpp builds without the `optimal` param fall back to their
        # default (tight) box.
        try:
            return tuple(self._cad.bbox(shape, optimal=optimal))
        except TypeError:
            return tuple(self._cad.bbox(shape))

    def obb(self, shape: ShapeHandle) -> "tuple[tuple[float, float, float], tuple[float, float, float]]":
        fn = getattr(self._cad, "obb", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.obb is not available in this build")
        # adacpp returns (center3, half_dims3) mirroring brepbndlib::AddOBB.
        center, half_dims = fn(shape)
        return tuple(center), tuple(half_dims)

    def read_step_bytes(self, data: bytes) -> ShapeHandle:
        return self._cad.read_step_bytes(data)

    def read_step_shapes(self, data: bytes, unit: str = "M", matrix: "np.ndarray | None" = None) -> list:
        # OCAF read — unlike read_step_bytes this resolves each shape's label name and
        # STEP presentation-style colour. Note it yields SUB-shapes too (a solid AND each
        # of its faces), so it is a metadata/introspection read, not a GLB source: use
        # step_bytes_to_glb_bytes for that, or the faces re-emit the solid's geometry.
        # `matrix` (4x4) is applied natively to every shape after its assembly locations and
        # the unit conversion, keeping names/colours (adacpp >= 0.28).
        if matrix is None:
            return list(self._cad.read_step_shapes(data, unit))
        m = check_similarity_matrix(matrix, "read_step_shapes")
        return list(self._cad.read_step_shapes(data, unit, matrix=[float(v) for v in m[:3, :].ravel()]))

    def write_glb_bytes(self, shape: ShapeHandle, linear_deflection: float = 0.1) -> bytes:
        # adacpp returns nb::bytes; bytes(...) coerces it cleanly to a CPython
        # bytes object so callers don't need to know about the underlying type.
        return bytes(self._cad.write_glb_bytes(shape, linear_deflection))

    def step_bytes_to_glb_bytes(
        self, data: bytes, linear_deflection: float = 0.1, angular_deg: float = 20.0, unit: str = "M"
    ) -> bytes:
        fn = getattr(self._cad, "step_bytes_to_glb_bytes", None)
        if fn is None:
            # Refuse rather than fall back to read_step_bytes + write_glb_bytes: that pair
            # returns a materialless GLB, i.e. a silently colourless model reported as success.
            raise NotImplementedError(
                "adacpp.cad.step_bytes_to_glb_bytes is not available in this build — it is what "
                "carries STEP colours into the GLB; the read_step_bytes + write_glb_bytes pair "
                "would silently produce a materialless (grey) model"
            )
        return bytes(fn(data, linear_deflection, angular_deg, unit))

    def step_to_face_tagged_meshes(
        self,
        step_path: str,
        linear_deflection: float = 0.1,
        angular_deflection: float = 0.5,
        store_units: str = "m",
    ) -> "list[tuple]":
        # OCC-only benchmark verb: returns per-face triangle SOUPS + STEP #ids + colours for the
        # Python OCC-clickable assembler (convert_step_to_occ_clickable_glb). adacpp doesn't expose
        # per-face mesh BUFFERS across the binding — but it doesn't need to: it produces the same
        # clickable GLB directly in C++ via stream_step_to_glb(face_regions=True) (the face ranges
        # and face->src_id are baked by the native writer, never round-tripped through Python). So
        # rather than a lossy shim, redirect to the native path.
        raise NotImplementedError(
            "step_to_face_tagged_meshes is an OCC-only benchmark verb (per-face triangle soups for "
            "the Python clickable-GLB assembler). On the adacpp backend, produce a clickable GLB "
            "directly with native_step_to_glb(step_path, glb_path) and ADA_STREAM_TESS_FACE_REGIONS=1 "
            "(adacpp.cad.stream_step_to_glb(face_regions=True)), which bakes face_ranges_node + the "
            "STEP entity id into the GLB in C++."
        )

    def cells_topology(self, cells: list, linear_deflection: float = 0.0, angular_deflection: float = 0.5) -> dict:
        # The ada.topo@1 topology GLB is to be written natively by adacpp (a topology GLB writer
        # from a compound plus locate()), in wasm and on the worker alike; until then this is an
        # OCC-only verb (ada.cadit.topo_glb documents the contract the native writer must match).
        raise NotImplementedError(
            "cells_topology is not available on the adacpp backend yet; the ada.topo@1 topology GLB "
            "is written by the OCC backend (ada.cadit.topo_glb.cells_to_topo_glb)"
        )

    def serialize_brep(self, shape: ShapeHandle) -> str:
        # OCCT BRepTools_ShapeSet text — the BREP string ifcopenshell.geom.serialise
        # consumes for the IFC tessellation fallback. Lets *→ifc work under the
        # adacpp backend / wasm (ifcopenshell's wasm wheel ships no occ_utils).
        return self._cad.serialize_brep(shape)

    def write_step(
        self, shapes: list, names: list, colors: list, filename: str, unit: str = "m", schema: str = "AP214"
    ) -> None:
        # OCAF/XCAF STEP write via adacpp's bundled OCCT — no pythonocc needed.
        rgb = [[float(c[0]), float(c[1]), float(c[2])] for c in colors]
        self._cad.write_step(list(shapes), [str(n) for n in names], rgb, str(filename), unit, schema)

    def is_handle(self, obj: Any) -> bool:
        # Recognise an adacpp-native shape so callers can keep handle-type
        # introspection out of their own code (e.g. the tessellator's
        # raw-import fast path). adacpp.cad exposes the concrete type as
        # `ShapeHandle`; if a build omits it we conservatively report False.
        handle_t = getattr(self._cad, "ShapeHandle", None)
        return handle_t is not None and isinstance(obj, handle_t)

    def boolean(self, op: "BoolOpEnum", a: ShapeHandle, b: ShapeHandle) -> ShapeHandle:
        fn = getattr(self._cad, "boolean", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.boolean is not available in this build")
        return fn(op.value, a, b)

    def _occ_fallback_for(self, shape: ShapeHandle):
        # A raw pyOCC TopoDS shape (e.g. produced by a STEP/OCC fallback path while adacpp is the active
        # backend) belongs to a different OCC instance than adacpp's embedded one and can't be passed to
        # adacpp.cad.* — return the OCC backend to route it through OCC instead. None => an adacpp shape.
        if not type(shape).__module__.startswith("OCC."):
            return None
        if getattr(self, "_occ_bk", None) is None:
            from ada.occ.backend import OccBackend

            self._occ_bk = OccBackend()
        return self._occ_bk

    def transform(self, shape: ShapeHandle, matrix: "np.ndarray", copy: bool = True) -> ShapeHandle:
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.transform(shape, matrix, copy)
        fn = getattr(self._cad, "transform", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.transform is not available in this build")
        # adacpp.cad.transform takes the top 3 rows of the 4x4 as 12 row-major
        # doubles (implicit bottom row [0,0,0,1]).
        m = [float(matrix[i][j]) for i in range(3) for j in range(4)]
        return fn(shape, m, copy)

    def distance(self, a: ShapeHandle, b: ShapeHandle) -> float:
        fn = getattr(self._cad, "distance", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.distance is not available in this build")
        return fn(a, b)

    def serialize(self, shape: ShapeHandle) -> str:
        fn = getattr(self._cad, "serialize", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.serialize is not available in this build")
        return fn(shape)

    def is_valid(self, shape: ShapeHandle) -> bool:
        fn = getattr(self._cad, "is_valid", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.is_valid is not available in this build")
        return fn(shape)

    def volume(self, shape: ShapeHandle) -> float:
        fn = getattr(self._cad, "volume", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.volume is not available in this build")
        return fn(shape)

    def area(self, shape: ShapeHandle) -> float:
        fn = getattr(self._cad, "area", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.area is not available in this build")
        return fn(shape)

    def shape_type(self, shape: ShapeHandle) -> str:
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.shape_type(shape)
        fn = getattr(self._cad, "shape_type", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.shape_type is not available in this build")
        return fn(shape)

    def face_surface_type(self, shape: ShapeHandle) -> str:
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.face_surface_type(shape)
        fn = getattr(self._cad, "face_surface_type", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.face_surface_type is not available in this build")
        return fn(shape)

    def is_planar_face(self, shape: ShapeHandle, tol: float = 1e-6) -> bool:
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.is_planar_face(shape, tol)
        fn = getattr(self._cad, "is_planar_face", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.is_planar_face is not available in this build")
        return bool(fn(shape, tol))

    def extrude_face_along_normal(self, face: ShapeHandle, thickness: float) -> ShapeHandle:
        fn = getattr(self._cad, "extrude_face_along_normal", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.extrude_face_along_normal is not available in this build")
        return fn(face, float(thickness))

    def build_bspline_advanced_face_from_grid(self, grid: "list", tol: float):
        # Native grid→NURBS fit not yet ported to adacpp. Raising here makes the
        # surface-reconstruction caller fall back to flat plates (the safe
        # default) rather than borrowing pythonocc. See the internal design notes Phase 7.
        raise NotImplementedError("adacpp.cad grid→bspline surface fit is not available yet")

    def face_to_advanced_face(self, shape: ShapeHandle):
        """Decompose a B-spline face handle into an ada.geom AdvancedFace
        (surface + FaceBound/EdgeLoop/OrientedEdge with supplied pcurves) —
        reconstructed from adacpp's AdvancedFaceData. Inverse of build()."""
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.face_to_advanced_face(shape)
        import ada.geom.curves as cu
        import ada.geom.surfaces as su
        from ada.geom.points import Point

        fn = getattr(self._cad, "face_to_advanced_face", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.face_to_advanced_face is not available in this build")
        d = fn(shape)

        common = dict(
            u_degree=d.u_degree,
            v_degree=d.v_degree,
            control_points_list=[[Point(*p) for p in row] for row in d.poles],
            surface_form=su.BSplineSurfaceForm.UNSPECIFIED,
            u_closed=d.u_closed,
            v_closed=d.v_closed,
            self_intersect=False,
            u_multiplicities=list(d.u_multiplicities),
            v_multiplicities=list(d.v_multiplicities),
            u_knots=list(d.u_knots),
            v_knots=list(d.v_knots),
            knot_spec=cu.KnotType.UNSPECIFIED,
        )
        if d.weights:
            surface = su.RationalBSplineSurfaceWithKnots(weights_data=[list(r) for r in d.weights], **common)
        else:
            surface = su.BSplineSurfaceWithKnots(**common)

        bounds = []
        for wire in d.bounds:
            edges = []
            for pc in wire:
                s, e = Point(*pc.start), Point(*pc.end)
                pcurve = None
                if pc.has_pcurve:
                    pcurve = cu.Pcurve2dBSpline(
                        degree=pc.degree,
                        control_points_2d=[tuple(c) for c in pc.control_points],
                        knots=list(pc.knots),
                        knot_multiplicities=list(pc.multiplicities),
                        weights=list(pc.weights) or None,
                        closed=pc.closed,
                    )
                # edge_element is a placeholder 3D edge — the rebuild path uses
                # the pcurve when present (matches OccBackend's drive-from-pcurve).
                oe = cu.OrientedEdge(s, e, edge_element=cu.Edge(s, e), orientation=True, pcurve=pcurve)
                edges.append(oe)
            bounds.append(su.FaceBound(bound=cu.EdgeLoop(edge_list=edges), orientation=True))
        return su.AdvancedFace(bounds=bounds, face_surface=surface)

    def faces(self, shape: ShapeHandle) -> list[ShapeHandle]:
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.faces(shape)
        fn = getattr(self._cad, "faces", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.faces is not available in this build")
        return list(fn(shape))

    def solids(self, shape: ShapeHandle) -> list[ShapeHandle]:
        fn = getattr(self._cad, "solids", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.solids is not available in this build")
        return list(fn(shape))

    def edges(self, shape: ShapeHandle) -> list[ShapeHandle]:
        # Passed through as the kernel reports it. adacpp.cad.edges used to walk the
        # shape face by face, so an edge shared by N faces came back N times (a box:
        # 24 entries for 12 edges), and this de-duplicated the incidences here to match
        # OccBackend's TopologyExplorer.edges() — an edge count is a topology answer,
        # and the two backends must agree on it. It collapsed them on `face_id`, whose
        # comment here called it a TShape+Location hash. It is not: the binding documents
        # and returns a bare TShape pointer, which is placement-BLIND — and a prism's top
        # rail IS its base rail instanced at another Location. So the de-duplication also
        # ate every located copy, turning 12 real edges into 8 and 24 into 16, silently,
        # on exactly the shapes a wire frame or a boundary export is built from.
        # ada-cpp 0.25.4 answers both halves at the source with TopExp::MapShapes, which
        # keys on TopoDS_Shape::IsSame (TShape AND Location, orientation-insensitive), so
        # there is nothing left to correct on this side.
        fn = getattr(self._cad, "edges", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.edges is not available in this build")
        return list(fn(shape))

    def to_topods_pointer(self, shape: ShapeHandle) -> int:
        fn = getattr(self._cad, "to_topods_pointer", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.to_topods_pointer is not available in this build")
        return fn(shape)

    def face_id(self, shape: ShapeHandle) -> "int | None":
        # Orientation-independent topological identity (see OccBackend.face_id).
        # Returns None when the native build lacks it, so the cell-graph extractor
        # falls back to geometric face matching.
        fn = getattr(self._cad, "face_id", None)
        return fn(shape) if fn is not None else None

    def vertex_points(self, shape: ShapeHandle) -> list[tuple[float, float, float]]:
        fn = getattr(self._cad, "vertex_points", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.vertex_points is not available in this build")
        return [tuple(p) for p in fn(shape)]

    def face_plane(self, face: ShapeHandle) -> "tuple[Point, Direction] | None":
        fn = getattr(self._cad, "face_plane", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.face_plane is not available in this build")
        res = fn(face)
        if res is None:
            return None
        # adacpp returns ((ox,oy,oz),(nx,ny,nz)); wrap into ada.geom types to
        # match OccBackend.face_plane.
        from ada.geom.direction import Direction
        from ada.geom.points import Point

        origin, normal = res
        return Point(*origin), Direction(*normal)

    def from_topods_pointer(self, ptr: int) -> ShapeHandle:
        """Wrap an OCCT TopoDS_Shape addressed by a raw pointer.
        Native-only; wasm builds do not expose this — adacpp.cad surface
        omits the function entirely there."""
        bridge = getattr(self._cad, "from_topods_pointer", None)
        if bridge is None:
            raise NotImplementedError(
                "from_topods_pointer is unavailable in this adacpp build "
                "(typical for wasm/pyodide — no OCCT to bridge to)"
            )
        return bridge(ptr)

    def adopt_occ_shape(self, occ_shape: Any) -> ShapeHandle:
        """Bring a raw pythonocc-core TopoDS_Shape (produced by the OCC
        DocBackend's STEP/SAT reader) into an adacpp handle. Safe because both
        kernels are the same OCCT version — the TopoDS_Shape ABI is identical,
        so the SWIG pointer can be re-wrapped natively."""
        return self.from_topods_pointer(int(occ_shape.this))

    def make_halfspace(self, origin, normal, flip: bool) -> ShapeHandle:
        fn = getattr(self._cad, "make_halfspace", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.make_halfspace is not available in this build")
        return fn([float(c) for c in origin], [float(c) for c in normal], bool(flip))

    def cut_surfaces(self, solid: ShapeHandle, cutters: list, deflection: float, tol: float) -> list:
        # Native adacpp cut + face/edge extraction (its own OCCT, no pythonocc).
        # Returns the same plain-data contract as OccBackend.cut_surfaces.
        fn = getattr(self._cad, "cut_surfaces", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.cut_surfaces is not available in this build")
        return fn(solid, list(cutters), float(deflection), float(tol))

    # --- topology-kernel verbs (native adacpp, its own OCCT) ---------------

    def make_volumes_from_faces(self, faces: list[ShapeHandle], tolerance: float = 1e-6) -> list[ShapeHandle]:
        fn = getattr(self._cad, "make_volumes_from_faces", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.make_volumes_from_faces is not available in this build")
        return list(fn(list(faces), float(tolerance)))

    def merge_cells(self, solids: list[ShapeHandle], tolerance: float = 0.0) -> list[ShapeHandle]:
        fn = getattr(self._cad, "merge_cells", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.merge_cells is not available in this build")
        # CellsBuilder is a general-fuse of >= 2 operands; handed a single solid (or
        # none) OCCT reports an error rather than a no-op. Merging one cell has
        # nothing to fuse, so return the operands unchanged. OccBackend.merge_cells
        # already guards this case, and the two backends must agree — without it a
        # one-space model builds on OCC and dies on native with OCCT's generic
        # "BOPAlgo_CellsBuilder reported errors".
        if len(solids) <= 1:
            return list(solids)
        try:
            return list(fn(list(solids), float(tolerance)))
        except RuntimeError as e:
            # OCCT's failure text names the algorithm but not the call that fed it.
            # Re-raise with the operand count and tolerance so a report of this is
            # actionable without a debugger attached to the worker.
            raise RuntimeError(f"{e} (operands={len(solids)}, tolerance={float(tolerance)!r})") from e

    def non_manifold_merge(self, shapes: list[ShapeHandle], tolerance: float = 1e-6, glue: bool = True) -> ShapeHandle:
        fn = getattr(self._cad, "non_manifold_merge", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.non_manifold_merge is not available in this build")
        return fn(list(shapes), float(tolerance), bool(glue))

    def free_faces(self, solids: list[ShapeHandle]) -> list[ShapeHandle]:
        fn = getattr(self._cad, "free_faces", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.free_faces is not available in this build")
        return list(fn(list(solids)))

    def point_in_solid(self, solid: ShapeHandle, point, tolerance: float = 1e-6) -> "Containment":
        fn = getattr(self._cad, "point_in_solid", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.point_in_solid is not available in this build")
        # adacpp returns an int matching OCCT TopAbs_State (IN=0, OUT=1, ON=2, UNKNOWN=3).
        state = fn(solid, [float(point[0]), float(point[1]), float(point[2])], float(tolerance))
        return (Containment.IN, Containment.OUT, Containment.ON, Containment.UNKNOWN)[int(state)]

    def center_of_mass(self, shape: ShapeHandle) -> "Point":
        fn = getattr(self._cad, "center_of_mass", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.center_of_mass is not available in this build")
        from ada.geom.points import Point

        return Point(*fn(shape))

    def shells(self, shape: ShapeHandle) -> list[ShapeHandle]:
        occ = self._occ_fallback_for(shape)
        if occ is not None:
            return occ.shells(shape)
        fn = getattr(self._cad, "shells", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.shells is not available in this build")
        return list(fn(shape))

    def wires(self, shape: ShapeHandle) -> list[ShapeHandle]:
        fn = getattr(self._cad, "wires", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.wires is not available in this build")
        return list(fn(shape))

    def wire_points(self, shape: ShapeHandle) -> list[tuple[float, float, float]]:
        fn = getattr(self._cad, "wire_points", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.wire_points is not available in this build")
        return [tuple(p) for p in fn(shape)]

    def unify_coplanar_faces(self, shape: ShapeHandle) -> ShapeHandle:
        fn = getattr(self._cad, "unify_coplanar_faces", None)
        if fn is None:
            raise NotImplementedError("adacpp.cad.unify_coplanar_faces is not available in this build")
        return fn(shape)

    def imprint_planar_faces(
        self,
        outlines: "list[list[tuple[float, float, float]]]",
        imprint_curves: "list[list[tuple[float, float, float]]] | None" = None,
        tolerance: float = 1e-6,
    ) -> "PlanarImprint":
        # adacpp.cad.imprint_planar_faces mirrors OccBackend's: BOPAlgo_Builder
        # General Fuse + Modified() history, returning plain topology data. An
        # older ada-cpp build without it raises rather than borrowing pythonocc
        # (see the no-fallback note on `build`).
        fn = getattr(self._cad, "imprint_planar_faces", None)
        if fn is None:
            raise NotImplementedError(
                "adacpp.cad.imprint_planar_faces is not available in this build — "
                "rebuild ada-cpp, or use ADAPY_CAD_BACKEND=occ for the imprinted Genie SAT export."
            )
        from ada.cad import ImprintedEdge, ImprintedFace, PlanarImprint

        def _pts(seq):
            return [[float(c) for c in p] for p in seq]

        raw = fn([_pts(o) for o in outlines], [_pts(c) for c in (imprint_curves or [])], float(tolerance))
        return PlanarImprint(
            vertices=[tuple(v) for v in raw.vertices],
            edges=[ImprintedEdge(start=e.start, end=e.end) for e in raw.edges],
            faces=[
                ImprintedFace(
                    origin=tuple(f.origin),
                    normal=tuple(f.normal),
                    ref_direction=tuple(f.ref_direction),
                    loops=[[(int(i), bool(fwd)) for i, fwd in loop] for loop in f.loops],
                )
                for f in raw.faces
            ],
            sources=[list(s) for s in raw.sources],
            curve_sources=[list(s) for s in getattr(raw, "curve_sources", [])],
            free_edges=list(getattr(raw, "free_edges", [])),
        )

    def imprint_advanced_faces(
        self,
        advanced_faces: "list",
        imprint_curves: "list[list[tuple[float, float, float]]]",
        tolerance: float = 1e-6,
    ) -> "tuple[list, list]":
        # Curved-plate imprint (General Fuse of an AdvancedFace against beam-axis edges, returning
        # ada.geom sub-faces). adacpp exposes imprint_planar_faces but not yet a curved-face imprint
        # binding, so refuse rather than borrow pythonocc — the SAT writer's caller degrades to the
        # OCC backend when pythonocc is installed, else authors plates monolithically.
        fn = getattr(self._cad, "imprint_advanced_faces", None)
        if fn is None:
            raise NotImplementedError(
                "adacpp.cad has no curved-face imprint binding yet — use ADAPY_CAD_BACKEND=occ (or "
                "keep pythonocc installed) for the imprinted Genie SAT curved-plate export."
            )
        return fn(advanced_faces, imprint_curves, tolerance)

    # --- partition / hex-mesh verbs (hexpipe stage 1; see ada.cad.partition) ----------------

    #: The adacpp.cad features each partition verb needs (all in ada-cpp 0.55). On a build
    #: without one the verb raises NotImplementedError naming it.
    PARTITION_NATIVE: dict[str, tuple[str, ...]] = {
        "deserialize_brep": ("shape_from_brep",),
        "fragment": ("general_fuse",),
        "split_by_plane": ("general_fuse", "plane_section"),
        "plane_section": ("plane_section",),
        "extrude": ("extrude_face_along_normal", "solid_from_polygons"),
        "face_from_loops": ("build_planar_face",),
        "solid_from_faces": ("make_volumes_from_faces",),
        "classify_points": ("SolidClassifier",),
        "check_shape": ("shell_closed", "max_tolerance"),
        "shares_face": ("shares_face",),
        "shell_closed": ("shell_closed",),
        "max_tolerance": ("max_tolerance",),
        "tighten_tolerance": ("tighten_tolerance", "max_tolerance"),
        "partition_state": ("PlateState", "general_fuse", "plane_section", "shell_closed"),
        "edge_infos": ("analyze_edge_validity",),
    }
    #: Partition verbs adacpp has no kernel binding for yet.
    PARTITION_UNSUPPORTED: dict[str, str] = {
        "heal": "needs a ShapeFix_Shape binding (adacpp.cad.heal)",
        "defeature": "needs a BRepAlgoAPI_Defeaturing binding (adacpp.cad.defeature)",
    }

    def _native(self, method: str, fn_name: str):
        fn = getattr(self._cad, fn_name, None)
        if fn is None:
            raise NotImplementedError(
                f"adacpp: {method} needs adacpp.cad.{fn_name}, which this ada-cpp build lacks (ada-cpp >= 0.55)"
            )
        return fn

    def deserialize_brep(self, text: str) -> ShapeHandle:
        return self._native("deserialize_brep", "shape_from_brep")(text)

    def fragment(self, shapes: list[ShapeHandle], tolerance: float = 0.0) -> FragmentResult:
        fuse = self._native("fragment", "general_fuse")
        shapes = list(shapes)
        if len(shapes) < 2:
            pieces = [p for s in shapes for p in (self.solids(s) or [s])]
            return FragmentResult(pieces=pieces, origins=[(0,)] * len(pieces))
        pieces, per_arg = fuse(shapes, float(tolerance))
        pieces = list(pieces)
        origins = [[] for _ in pieces]
        for i, idx in enumerate(per_arg):
            for k in idx:
                origins[int(k)].append(i)
        return FragmentResult(pieces=pieces, origins=[tuple(o) for o in origins])

    def split_by_plane(self, solid: ShapeHandle, origin, normal, extent=None, tolerance: float = 0.0) -> list:
        from ada.cad.partition import generic_split_by_plane

        return generic_split_by_plane(self, solid, origin, normal, extent, tolerance)

    def plane_section(self, solid: ShapeHandle, origin, normal) -> SectionResult:
        from ada.cad.partition import section_result

        fn = self._native("plane_section", "plane_section")
        faces = fn(solid, [float(c) for c in origin], [float(c) for c in normal])
        return section_result(self, list(faces))

    def extrude(self, profile: ShapeHandle, vector) -> ShapeHandle:
        # Along the face normal: the native prism. Oblique: exact for a polygonal face (its
        # bottom, top and side quads welded into a solid); anything else needs a prism binding.
        import numpy as np

        v = np.asarray([float(c) for c in vector])
        length = float(np.linalg.norm(v))
        if length == 0.0:
            raise ValueError("extrude: zero vector")
        plane = self.face_plane(profile)
        if plane is not None:
            n = np.asarray([float(c) for c in plane[1]])
        elif self.is_planar_face(profile):
            # face_plane answers polygon-bounded faces only: Newell's normal of the outer vertices.
            pts = np.asarray(self.wire_points(self.wires(profile)[0]), dtype=float)
            n = sum(np.cross(a, b) for a, b in zip(pts, np.roll(pts, -1, axis=0)))
            n = n / np.linalg.norm(n)
        else:
            raise ValueError("extrude: the profile is not a planar face")
        if abs(abs(float(np.dot(n, v))) / length - 1.0) < 1e-9:
            fn = self._native("extrude", "extrude_face_along_normal")
            c0 = np.asarray([float(c) for c in self.center_of_mass(profile)])
            for t in (length, -length):
                solid = fn(profile, t)
                if self.solids(solid):
                    c = np.asarray([float(x) for x in self.center_of_mass(solid)])
                    if float(np.dot(c - c0, v)) > 0.0:
                        return solid
            raise RuntimeError("extrude: adacpp.cad.extrude_face_along_normal gave no solid")
        if len(self.wires(profile)) == 1:
            pts = np.asarray(self.wire_points(self.wires(profile)[0]), dtype=float)
            newell = sum(np.cross(a, b) for a, b in zip(pts, np.roll(pts, -1, axis=0)))
            if abs(0.5 * float(np.linalg.norm(newell)) - float(self.area(profile))) <= 1e-9 * max(
                1.0, self.area(profile)
            ):
                top = pts + v
                m = len(pts)
                polys = [pts.tolist(), top[::-1].tolist()]
                polys += [
                    [pts[i].tolist(), pts[(i + 1) % m].tolist(), top[(i + 1) % m].tolist(), top[i].tolist()]
                    for i in range(m)
                ]
                return self._native("extrude", "solid_from_polygons")(polys, 1e-7)
        raise NotImplementedError(
            "adacpp: extrude of a curved or holed face along an oblique vector needs a prism binding (adacpp.cad.extrude)"
        )

    def face_from_loops(self, loops: list) -> ShapeHandle:
        # build_planar_face takes edge records (line [0, a, b], arc [1, start, mid, end]) in the
        # face's own frame: the loops are mapped into the plane Newell's normal gives.
        import numpy as np

        from ada.cad.partition import loops_plane, segment_points

        fn = self._native("face_from_loops", "build_planar_face")
        origin, n, x = loops_plane(loops)
        y = np.cross(n, x)

        def _records(loop):
            recs = []
            for seg in loop:
                kind, pts = segment_points(seg)
                loc = []
                for p in pts:
                    d = np.asarray(p) - origin
                    loc += [float(np.dot(d, x)), float(np.dot(d, y)), 0.0]
                recs.append([0.0 if kind == "line" else 1.0, *loc])
            return recs

        return fn(_records(loops[0]), [_records(lp) for lp in loops[1:]], origin.tolist(), n.tolist(), x.tolist())

    def solid_from_faces(self, faces: list[ShapeHandle], tolerance: float = 1e-6) -> ShapeHandle:
        from ada.cad.partition import generic_solid_from_faces

        return generic_solid_from_faces(self, faces, tolerance)

    def mass_props(self, shapes: list[ShapeHandle]) -> MassProps:
        from ada.cad.partition import generic_mass_props

        return generic_mass_props(self, list(shapes))

    def classify_points(self, solid: ShapeHandle, points, tol: float = 1e-7) -> "np.ndarray":
        import numpy as np

        from ada.cad.partition import TOPABS_TO_POINT

        clf = self._native("classify_points", "SolidClassifier")(solid)
        pts = np.asarray(points, dtype=float).reshape(-1, 3)
        states = clf.states(pts.tolist(), float(tol))
        return np.asarray([TOPABS_TO_POINT[int(s)] for s in states], dtype=np.int8)

    def face_infos(self, shape: ShapeHandle) -> list[FaceInfo]:
        from ada.cad.partition import generic_face_infos

        return generic_face_infos(self, shape)

    def edge_infos(self, shape: ShapeHandle) -> list[EdgeInfo]:
        # From the native edge analysis (length and parametric midpoint per edge, in TopExp::MapShapes
        # order, which is also the order of `edges`) and the edge's vertices. The curve kind is read off
        # those: a line when the length is the chord and the midpoint on it, a circle when the arc through
        # the ends and the midpoint has the edge's length, else "other".
        from ada.cad.partition import edge_info_from_points

        analyse = self._native("edge_infos", "analyze_edge_validity")
        edges = self.edges(shape)
        bodies = analyse(shape)
        rows = bodies[0]["edges"] if len(bodies) == 1 and len(bodies[0]["edges"]) == len(edges) else None
        out = []
        for i, e in enumerate(edges):
            row = rows[i] if rows is not None else analyse(e)[0]["edges"][0]
            ends = self.vertex_points(e)
            out.append(edge_info_from_points(i, ends[0], ends[-1], row["midpoint"], float(row["length"])))
        return out

    def edge_samples(self, shape: ShapeHandle, n: int = 5) -> "list[np.ndarray]":
        # n points at equal parameter steps per edge (``edges`` order), from the edge analysis: exact
        # for lines and circles; other curves raise (no curve evaluator binding in adacpp.cad yet).
        from ada.cad.partition import generic_edge_samples

        return generic_edge_samples(self, shape, n)

    def check_shape(self, shape: ShapeHandle) -> ShapeCheck:
        from ada.cad.partition import generic_check_shape

        return generic_check_shape(self, shape)

    def shares_face(self, a: list[ShapeHandle], b: list[ShapeHandle]) -> bool:
        return bool(self._native("shares_face", "shares_face")(list(a), list(b)))

    def shell_closed(self, shape: ShapeHandle) -> bool:
        return bool(self._native("shell_closed", "shell_closed")(shape))

    def max_tolerance(self, shape: ShapeHandle) -> float:
        return float(self._native("max_tolerance", "max_tolerance")(shape))

    def heal(self, shape: ShapeHandle, tolerance: float) -> ShapeHandle:
        raise NotImplementedError(f"adacpp: heal {self.PARTITION_UNSUPPORTED['heal']}")

    def tighten_tolerance(self, shape: ShapeHandle, target: float = 1e-7) -> "tuple[ShapeHandle, float]":
        new, _valid = self._native("tighten_tolerance", "tighten_tolerance")(shape, float(target))
        return new, self.max_tolerance(new)

    def defeature(self, shape: ShapeHandle, faces: list[ShapeHandle]) -> ShapeHandle:
        raise NotImplementedError(f"adacpp: defeature {self.PARTITION_UNSUPPORTED['defeature']}")

    def partition_state(self, cells: list[ShapeHandle], tolerance: float = 0.0, rtol: float = 5e-5) -> PartitionState:
        from ada.cad.partition import AdacppPartitionState

        for feature in self.PARTITION_NATIVE["partition_state"]:
            self._native("partition_state", feature)
        return AdacppPartitionState(self, cells, tolerance, rtol)


def select_backend(prefer: str | None = None) -> CadBackend:
    """Pick a CAD backend.

    `prefer` overrides everything; "adacpp" or "occ"/"pythonocc-core".
    Otherwise consults ADAPY_CAD_BACKEND, then auto-detects (adacpp first
    because pyodide-capable; pythonocc-core as native fallback)."""
    # OccBackend lives in ada.occ (the OCC backend's home); import lazily so
    # ada.cad never pulls the OCC closure at module load.
    from ada.occ.backend import OccBackend

    choice = prefer or os.environ.get("ADAPY_CAD_BACKEND")
    if choice in ("adacpp",):
        return AdacppBackend()
    if choice in ("occ", "pythonocc-core", "pyocc"):
        return OccBackend()
    if choice is not None:
        raise ValueError(f"Unknown ADAPY_CAD_BACKEND: {choice!r}")

    last_err: Exception | None = None
    for cls in (AdacppBackend, OccBackend):
        try:
            return cls()
        except ImportError as e:
            last_err = e
    raise ImportError(
        "No CAD backend available — install `adacpp` (preferred for "
        "pyodide) or `pythonocc-core`. "
        f"Last error: {last_err}"
    )


_ACTIVE_BACKEND: CadBackend | None = None


def active_backend() -> CadBackend:
    """Return the process-wide CAD backend, selecting and memoizing one on
    first use via :func:`select_backend`.

    Call sites that build or convert geometry should go through this rather
    than re-selecting a backend each time. Override the selection up front
    with the ``ADAPY_CAD_BACKEND`` env var, or call
    :func:`reset_active_backend` after changing it at runtime."""
    global _ACTIVE_BACKEND
    if _ACTIVE_BACKEND is None:
        _ACTIVE_BACKEND = select_backend()
    return _ACTIVE_BACKEND


def reset_active_backend() -> None:
    """Drop the memoized backend so the next :func:`active_backend` call
    re-selects. For tests and for switching ``ADAPY_CAD_BACKEND`` at
    runtime."""
    global _ACTIVE_BACKEND
    _ACTIVE_BACKEND = None


def build_solids(
    geometries: "list[Geometry]", threads: int = 0, backend: "CadBackend | None" = None
) -> "tuple[list, list]":
    """Build many ``ada.geom.Geometry`` at once with ``backend`` (default: the active one).

    Returns ``(shapes, errors)``, both as long as ``geometries``: ``shapes[i]`` the handle and
    ``errors[i]`` None, or ``shapes[i]`` None and ``errors[i]`` a message -- one failure does not
    stop the rest. A backend with a ``build_many`` verb (adacpp) builds faceted B-reps together in
    parallel there; any other backend builds them one by one, with the same result shape.
    """
    backend = backend or active_backend()
    many = getattr(backend, "build_many", None)
    if many is not None:
        return many(list(geometries), threads=threads)
    shapes: list = []
    errors: list = []
    for geometry in geometries:
        try:
            shapes.append(backend.build(geometry))
            errors.append(None)
        except Exception as exc:  # noqa: BLE001 - reported per geometry, by design
            shapes.append(None)
            errors.append(f"{type(exc).__name__}: {exc}")
    return shapes, errors


def is_shape_handle(obj: Any) -> bool:
    """True if ``obj`` is a shape handle produced by the active backend.

    The portable way to ask "does this object carry a pre-built CAD body?"
    without importing kernel types — the type check lives inside the
    backend (``CadBackend.is_handle``). Under the OCC backend this is an
    ``isinstance(obj, TopoDS_Shape)``; under adacpp it checks the native
    shape type."""
    return active_backend().is_handle(obj)


def minimal_distance_between_shapes(shp1, shp2) -> float:
    """Minimal distance between two shapes, whichever backend produced them.

    Dual-use in the same shape as ``ada.occ.utils.get_points_from_occ_shape``:
    callers pass either *final* backend handles (``plate.solid_occ()``) or
    *construction-internal* raw pythonocc shapes. Handles route to the active
    backend's ``distance`` verb; a raw ``TopoDS_Shape`` falls back to OCC.

    This exists because ``solid_occ()`` returns an active-backend handle -- an
    adacpp ``ShapeHandle`` under the default backend -- which the pythonocc
    ``BRepExtrema_DistShapeShape`` loaders reject outright with a bare
    ``TypeError`` naming ``TopoDS_Shape const &``. Passing one to
    ``compute_minimal_distance_between_shapes`` is a hard failure on the default
    backend, not a slow path.

    It lives here rather than beside that function because ``ada.occ.utils``
    imports pythonocc at module scope, so it cannot be imported at all in an
    adacpp-only install -- exactly the install where this helper matters most.
    The pythonocc fallback is therefore imported lazily, inside the branch.

    Returns the distance rather than a ``BRepExtrema_DistShapeShape``, since the
    adacpp path has no such object to hand back.
    """
    if is_shape_handle(shp1) or is_shape_handle(shp2):
        return float(active_backend().distance(shp1, shp2))

    from ada.occ.utils import compute_minimal_distance_between_shapes

    return float(compute_minimal_distance_between_shapes(shp1, shp2).Value())


def to_occ_shape(shape, backend: "CadBackend | None" = None):
    """Return ``shape`` as a pythonocc ``TopoDS_Shape``, whichever backend built it.

    The missing half of the kernel bridge. ``AdacppBackend.adopt_occ_shape`` already
    carries a pythonocc shape *into* adacpp (via ``from_topods_pointer``); nothing
    carried one back out, so any code holding a handle from ``solid_occ()`` or
    ``loft_profiles()`` and needing a pythonocc call had only one option: force the
    whole process onto the OCC backend. This is the way back, so the kernel choice
    stops being load-bearing for the caller.

    Reach for it only where the abstraction has no verb yet. Face and solid
    iteration, boolean cut, distance, and the area/volume/centroid diagnostics all
    have backend verbs that run natively on both kernels, and those stay both faster
    and portable: the crossing here goes through BREP text — the one serialisation
    both kernels agree on — so it costs a full write and re-parse of the shape and
    drops any triangulation cached on it.

    ``backend`` overrides the process-wide ``active_backend()`` and MUST be the
    backend that built ``shape``; a shape is only readable by its own kernel.

    Needs pythonocc-core, since a pythonocc object is what it returns — in an
    adacpp-only install (pyodide) instantiating the OCC backend raises ImportError,
    and that is the honest answer rather than a shape of the wrong kernel.
    """
    # Local import: ada.occ pulls the whole pythonocc closure at module scope, so an
    # adacpp-only install must not pay for it merely by importing ada.cad.
    from ada.occ.backend import OccBackend

    occ = OccBackend()
    if occ.is_handle(shape):
        return shape
    return occ.deserialize((backend or active_backend()).serialize(shape))


def is_cad_body(obj: Any) -> bool:
    """True if ``obj`` is a pre-built CAD body of ANY available backend, not just the
    active one.

    A STEP/IFC/SAT reader (the OCC OCAF loader) hands back a pythonocc ``TopoDS_Shape``
    even when ``ADAPY_CAD_BACKEND=adacpp`` is active. Such a body must still be routed to
    the transient OCC-body slot (``Shape._occ_cache``), never to ``_geom`` — which must
    stay an ``ada.geom.Geometry`` / ``None`` (else ``solid_geom()`` does ``self.geom.geometry``
    on a raw ``TopoDS_Compound`` → ``AttributeError``). ``is_shape_handle`` only checks the
    active backend, so it misclassifies a cross-backend body; this checks every importable one.
    """
    from ada.cad.registry import CadBackendName, backend_available

    for name in (CadBackendName.OCC, CadBackendName.ADACPP):
        if not backend_available(name):
            continue
        try:
            if select_backend(prefer=name.value).is_handle(obj):
                return True
        except Exception:
            continue
    return False


def __getattr__(name: str):
    # Back-compat: OccBackend moved to ada.occ.backend. Re-export it lazily on
    # attribute access so ``from ada.cad import OccBackend`` still works without
    # ada.cad eagerly importing the OCC closure (which would also be circular —
    # ada.occ.backend imports ada.cad for the Containment enum).
    if name == "OccBackend":
        from ada.occ.backend import OccBackend

        return OccBackend
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AdacppBackend",
    "CadBackend",
    "Mesh",
    "OccBackend",
    "ShapeHandle",
    "active_backend",
    "build_solids",
    "is_shape_handle",
    "minimal_distance_between_shapes",
    "reset_active_backend",
    "select_backend",
    "to_occ_shape",
    # partition / hex-mesh verbs (ada.cad.partition)
    "PARTITION_METHODS",
    "POINT_IN",
    "POINT_ON",
    "POINT_OUT",
    "POINT_UNKNOWN",
    "EdgeInfo",
    "FaceInfo",
    "FragmentResult",
    "GenericPartitionState",
    "MassProps",
    "PartitionOpsNotImplemented",
    "PartitionState",
    "SectionResult",
    "ShapeCheck",
    "SplitResult",
    # registry / config
    "CadBackendName",
    "CadConfig",
    "StepReader",
    "TessellationPath",
    "available_backends",
    "available_paths",
    "backend_available",
    # composable conversion plans (layer above CadConfig, which they lower to)
    "ConversionPlan",
    "PlanError",
    "Serializer",
    "Tessellator",
]
