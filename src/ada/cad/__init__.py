"""Backend-agnostic CAD operations.

A thin abstraction layer that lets adapy swap between pythonocc-core
(native CPython) and adacpp's wasm-compatible kernel (pyodide). Each
backend is lazy-loaded — importing this module does not pull in either
kernel — so the same module file works in environments where only one
of the two is installable.

Selection order (in `select_backend()`):
1. Explicit `prefer` argument
2. `ADAPY_CAD_BACKEND` env var ("adacpp" or "occ"); empty is the same as not set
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

from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ada.cad.no_kernel import NoCadKernelError  # noqa: E402 - stdlib-only
from ada.cad.plan import (  # noqa: E402 - plan imports only registry + stdlib at module scope
    ConversionPlan,
    PlanError,
    Serializer,
    Tessellator,
)
from ada.cad.polylines import edge_polylines  # noqa: E402 - as partition
from ada.cad.registry import (  # noqa: E402 - registry is stdlib-only, no ada.cad cycle
    PYTHONOCC_BACKEND_NAMES,
    CadBackendName,
    CadConfig,
    StepReader,
    TessellationPath,
    available_backends,
    available_paths,
    backend_available,
    cad_backend_from_env,
    check_settings_backend,
    unknown_cad_backend,
)

if TYPE_CHECKING:
    import numpy as np

    from ada.cad.adacpp_backend import (
        AdacppBackend,  # re-exported at runtime via __getattr__
    )
    from ada.cad.lines_on_face import FaceWithLines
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
    # Optional, so read it with getattr(mesh, "normals", None): ``normals``, a flat float buffer as
    # long as positions. Missing, None or empty where the kernel gives none
    # (ada.cad.mesh.vertex_normals computes them).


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
    def tessellate(
        self,
        shape: ShapeHandle,
        linear_deflection: float = -1.0,
        *,
        angular_deflection: float | None = None,
        relative: bool = False,
        quality: float = 1.0,
        edges: bool = False,
        parallel: bool = True,
        empty_ok: bool = False,
    ) -> Mesh:
        """Mesh a shape of this backend into triangles.

        ``linear_deflection``: the largest distance between mesh and surface, in the model's units.
        0 or less asks for the backend's default density, which it takes from the shape's size.
        ``angular_deflection``: the largest angle between neighbouring facets, in radians; None is the
        backend's own.
        ``relative``: ``linear_deflection`` is a fraction of the size of each edge, not a length.
        ``quality``: factor on the deflections of the default density; above 1 is coarser.
        ``edges``: also give the shape's edges, as ``edges`` of the mesh: a list of (n, 3) arrays.
        ``parallel``: the kernel may use several threads. A hint: it does not change the mesh, and a
        kernel without that choice ignores it.
        ``empty_ok``: a shape with nothing to mesh gives an empty mesh. Otherwise that is up to the
        kernel: adacpp raises RuntimeError at the default density, pythonocc gives an empty mesh.

        A face can have its boundary as 3D curves only. Where that leaves the whole shape without a
        triangle, the missing 2D curves are computed on a copy, and that is meshed. pythonocc's mesh then
        says so in ``repaired``; adacpp does it inside the kernel and does not tell. Where other faces of
        the shape do give triangles, such a face is missing from the mesh.

        Raises ValueError for ``angular_deflection`` or ``relative`` without a ``linear_deflection``
        above 0, and for a ``quality`` other than 1 with one. Raises NotImplementedError for an option
        the backend cannot honour: adacpp has no ``angular_deflection``, ``relative``, ``quality`` or
        ``edges``; pythonocc has ``quality`` and ``edges`` only at its own default density, not at a
        given one or at that of the ``occ_tess`` settings.
        """
        ...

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
    def write_step_solids(self, shapes: list, names: list, colors: list, filename: str) -> None: ...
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
    def face_over_parameter_box(self, face: ShapeHandle, thickness: float = 0.0) -> ShapeHandle:
        """The surface of ``face`` over the smallest box, in its two parameters, that holds the face's 2D
        boundary, moved by ``thickness`` along its normal at the middle of the box into a solid. 0 gives
        the bare face.

        An approximation: the boundary is dropped, with every hole and every edge that does not run along
        the box. It stands in for a face whose 2D boundary is broken (one that runs back on itself) and
        which is the whole box but for that. The kernel cannot tell, so compare the area with what the
        face should have.

        Raises RuntimeError where the face has no such box or no normal there, and NotImplementedError
        on adacpp, which has no such operation."""
        ...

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

    def add_lines_to_face(self, face, lines: list, tolerance: float = 1e-5) -> "FaceWithLines":
        # The face with lines inside it (OrientedEdges) as edges of its loops, run there and back,
        # where imprint_advanced_faces gives only what a curve cuts apart: the parts, and which
        # line each edge is. Each has its pcurve on a B-spline surface. A backend that cannot do it
        # to a face raises LoopsNotFound, and the caller says which plate is not connected.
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

    # conformity (hexpipe stage 5): copies a general fuse may not touch, the fuse of two cells
    # into one (same domains unified; None when they do not make one solid), and cells moved
    # between processes as one BREP text (a face two cells share stays one face)
    def copy_shapes(self, shapes: list[ShapeHandle]) -> list[ShapeHandle]: ...
    def fuse_unify(self, a: ShapeHandle, b: ShapeHandle) -> "ShapeHandle | None": ...
    def serialize_cells(self, shapes: list[ShapeHandle]) -> str: ...
    def deserialize_cells(self, text: str) -> list[ShapeHandle]: ...

    # adjustments (hexpipe coplanar snap): the solid with some vertices moved; every face with a
    # moved vertex is a planar polygon rebuilt through the new positions, the others are kept
    def rebuild_planar_solid(
        self, solid: ShapeHandle, moves: "list[tuple]", tolerance: float = 1e-7
    ) -> ShapeHandle: ...

    # the planar face ``face_index`` (``faces()`` order) moved onto ``plane`` = (origin, normal):
    # every other face keeps its surface and the edges are re-intersected (curved neighbours too);
    # the faces keep their order. NotImplementedError where the kernel has no such operation,
    # ValueError where the face is not a plane or the kernel cannot move it.
    def replace_face_plane(
        self, shape: ShapeHandle, face_index: int, plane: "tuple", tolerance: float = 1e-7
    ) -> ShapeHandle: ...

    # replace_face_plane for several faces at once: ``planes`` = [(face_index, (origin, normal)), ...]
    def replace_face_planes(
        self, shape: ShapeHandle, planes: "list[tuple]", tolerance: float = 1e-7
    ) -> ShapeHandle: ...

    # the solid with two faces on one plane, and two edges on one line or circle, joined where nothing
    # else meets them (off by at most ``tolerance``, a distance: it does not depend on how far from the
    # origin the solid lies); the solid itself when it has none. ValueError where the kernel cannot.
    def unify_same_domain(self, solid: ShapeHandle, tolerance: float = 1e-7) -> ShapeHandle: ...

    def partition_state(
        self, cells: list[ShapeHandle], tolerance: float = 0.0, rtol: float = 5e-5
    ) -> "PartitionState": ...


def select_backend(prefer: str | None = None) -> CadBackend:
    """Pick a CAD backend.

    `prefer` overrides everything; "adacpp" or "occ"/"pythonocc-core"/"pyocc".
    Otherwise consults ADAPY_CAD_BACKEND (the same names; empty or only white
    space is the same as not set), then auto-detects (adacpp first because
    pyodide-capable; pythonocc-core as native fallback).

    Raises ValueError for any other name, saying which of the two it came from,
    and ImportError when no backend can be imported."""
    # OccBackend lives in ada.occ (the OCC backend's home); import lazily so
    # ada.cad never pulls the OCC closure at module load.
    from ada.cad.adacpp_backend import AdacppBackend
    from ada.occ.backend import OccBackend

    choice = prefer or cad_backend_from_env()
    if choice in ("adacpp",):
        return AdacppBackend()
    if choice in PYTHONOCC_BACKEND_NAMES:
        return OccBackend()
    if choice is not None:
        source = "CAD backend in the `prefer` argument" if prefer else "ADAPY_CAD_BACKEND"
        raise unknown_cad_backend(source, choice)

    no_kernel: ImportError | None = None
    for cls in (AdacppBackend, OccBackend):
        try:
            return cls()
        except ImportError as e:
            if no_kernel is None or isinstance(e, NoCadKernelError):
                no_kernel = e  # adacpp's: pythonocc is not needed, so its absence explains nothing
    raise no_kernel


_ACTIVE_BACKEND: CadBackend | None = None


def active_backend() -> CadBackend:
    """Return the process-wide CAD backend, selecting and memoizing one on
    first use via :func:`select_backend`.

    Call sites that build or convert geometry should go through this rather
    than re-selecting a backend each time. Override the selection up front
    with the ``ADAPY_CAD_BACKEND`` env var, or call
    :func:`reset_active_backend` after changing it at runtime."""
    global _ACTIVE_BACKEND
    from ada.cad.tess_settings import scoped_settings

    scoped = scoped_settings()
    if scoped is not None and scoped.backend is not None:
        # A tess_settings_scope that names a backend selects it for this thread/task only.
        return _scoped_backend(scoped.backend)
    if _ACTIVE_BACKEND is None:
        _ACTIVE_BACKEND = select_backend()
    return _ACTIVE_BACKEND


_SCOPED_BACKENDS: dict[str, CadBackend] = {}


def _scoped_backend(name: str) -> CadBackend:
    """The backend a ``TessSettings.backend`` names, made once per name."""
    check_settings_backend(name)
    be = _SCOPED_BACKENDS.get(name)
    if be is None:
        be = _SCOPED_BACKENDS[name] = select_backend(prefer=name)
    return be


def reset_active_backend() -> None:
    """Drop the memoized backend so the next :func:`active_backend` call
    re-selects (and the backends used to recognise bodies are rebuilt). For tests and for switching ``ADAPY_CAD_BACKEND`` at
    runtime."""
    global _ACTIVE_BACKEND
    _ACTIVE_BACKEND = None
    _BODY_BACKENDS.clear()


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
    return backend_for_body(obj) is not None


_BODY_BACKENDS: dict[str, CadBackend] = {}


def backend_for_body(obj: Any) -> "CadBackend | None":
    """The available backend whose body type ``obj`` is (see :func:`is_cad_body`), or None."""
    from ada.cad.registry import CadBackendName, backend_available

    for name in (CadBackendName.OCC, CadBackendName.ADACPP):
        if not backend_available(name):
            continue  # not installed: nothing of this kind can be the body
        backend = _BODY_BACKENDS.get(name.value)
        if backend is None:
            # A backend that is installed but fails to construct is a real fault: let it raise.
            backend = _BODY_BACKENDS[name.value] = select_backend(prefer=name.value)
        if backend.is_handle(obj):
            return backend
    return None


def __getattr__(name: str):
    # Back-compat: OccBackend moved to ada.occ.backend. Re-export it lazily on
    # attribute access so ``from ada.cad import OccBackend`` still works without
    # ada.cad eagerly importing the OCC closure (which would also be circular —
    # ada.occ.backend imports ada.cad for the Containment enum).
    if name == "OccBackend":
        from ada.occ.backend import OccBackend

        return OccBackend
    # AdacppBackend lives in ada.cad.adacpp_backend, which imports this module's types; loaded on
    # first use like OccBackend.
    if name == "AdacppBackend":
        from ada.cad.adacpp_backend import AdacppBackend

        return AdacppBackend
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "AdacppBackend",
    "CadBackend",
    "Mesh",
    "OccBackend",
    "ShapeHandle",
    "active_backend",
    "build_solids",
    "edge_polylines",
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
