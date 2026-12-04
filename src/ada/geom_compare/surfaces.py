"""Surface-by-surface check that adapy's exact solids and their tessellation agree.

For each object the exact side is the B-rep STEP export writes (``OCCStore.shape_iterator``: the
active backend's ``build(obj.solid_geom())``, moved to the world), read face by face: surface kind,
exact area and centroid (the backend's ``area`` / ``center_of_mass``), box, the analytic surface
itself (read from the face's BREP text, :func:`ada.cad.brep_text.read_face_surface`) and its wires.

The mesh side is what the viewer and the GLB export ship: ``BatchTessellator.batch_tessellate``
under a chosen tessellation *profile* (:class:`TessProfile`: the CAD backend plus, for adacpp's
NGEOM stream kernels, the pipeline). No tessellator keeps B-rep face ids, so every triangle is put
back on the face it lies on: the nearest face by distance to a fine reference triangulation of that
face, among the faces whose box holds the triangle, with a heavy penalty for a normal that does not
lie along the face's (a flipped triangle still lands on its face and is reported as flipped).

Per face it then compares area, centroid, normal (planar faces), how far the mesh vertices sit off
the analytic surface, the number of boundary loops against the face's wires (planar faces: a
dropped hole), and flags faces the mesh misses or flips. Per object: total area, volume (signed, for
a closed mesh), triangles on no face, and whether the mesh is watertight, manifold and consistently
oriented.

Run it from the command line (``python -m ada.geom_compare.surfaces --help``) or through
:func:`compare_objects`.
"""

from __future__ import annotations

import argparse
import csv
import importlib
import json
import math
import os
import pathlib
import sys
import time
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Iterator

import numpy as np

__all__ = [
    "ExactFace",
    "FaceResult",
    "ObjectResult",
    "TessProfile",
    "Tolerances",
    "available_profiles",
    "compare_object",
    "compare_objects",
    "kind_of",
    "main",
    "summarize",
    "synthetic_cases",
    "use_profile",
    "write_report",
]

_EPS32 = 2.0**-24  # float32 relative precision: the GLB positions are float32


# --- profiles ------------------------------------------------------------------------------------


@dataclass(frozen=True)
class TessProfile:
    """One tessellation path of the viewer / GLB export.

    ``backend`` is the CAD backend (``ADAPY_CAD_BACKEND``); ``pipeline`` the adacpp NGEOM stream
    kernel (``ADA_STREAM_TESS_PIPELINE``), None for the backend's own mesher (adacpp's native
    ``tessellate``, or pythonocc's ``ShapeTesselator``). ``max_angle`` is the coarsest facet angle
    (radians) the profile is expected to produce on a curved surface; the curved-face tolerances
    are derived from it.
    """

    name: str
    backend: str
    pipeline: str | None
    max_angle: float


def available_profiles() -> list[TessProfile]:
    """The profiles this environment can run: adacpp's native mesher and its stream kernels when
    adacpp is installed, pythonocc's mesher when pythonocc is."""
    from ada.cad.registry import (
        CadBackendName,
        available_tess_tracks,
        backend_available,
        stream_tess_defaults,
    )

    out: list[TessProfile] = []
    _defl, ang_deg = stream_tess_defaults()
    if backend_available(CadBackendName.ADACPP):
        # adacpp's ShapeTesselator port: BRepMesh with a 0.5 rad angular deflection at worst.
        out.append(TessProfile("adacpp", "adacpp", None, 0.5))
        for track in available_tess_tracks():
            if track.backend is CadBackendName.ADACPP and track.pipeline:
                # libtess2 / cdt honour the stream's angular step; the taxonomy kernels (occ, cgal,
                # hybrid) mesh with ifcopenshell's own deflection -- bound them as BRepMesh.
                ang = 1.5 * math.radians(ang_deg) if track.pipeline in ("libtess2", "cdt") else 0.5
                out.append(TessProfile(f"adacpp:{track.pipeline}", "adacpp", track.pipeline, ang))
    if backend_available(CadBackendName.OCC):
        out.append(TessProfile("occ", "occ", None, 0.5))
    return out


def _profile_by_name(name: str) -> TessProfile:
    for p in available_profiles():
        if p.name == name or (name == "libtess2" and p.name == "adacpp:libtess2"):
            return p
    raise ValueError(f"tessellation profile {name!r} is not available here: {[p.name for p in available_profiles()]}")


_PROFILE_ENV = ("ADAPY_CAD_BACKEND", "ADA_STREAM_TESS_PIPELINE")


@contextmanager
def use_profile(profile: TessProfile) -> Iterator[TessProfile]:
    """Select ``profile``'s backend and pipeline for the block, restoring the environment after."""
    from ada.cad import reset_active_backend

    saved = {k: os.environ.get(k) for k in _PROFILE_ENV}
    os.environ["ADAPY_CAD_BACKEND"] = profile.backend
    if profile.pipeline:
        os.environ["ADA_STREAM_TESS_PIPELINE"] = profile.pipeline
    else:
        os.environ.pop("ADA_STREAM_TESS_PIPELINE", None)
    reset_active_backend()
    try:
        yield profile
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        reset_active_backend()


# --- tolerances ----------------------------------------------------------------------------------


@dataclass
class Tolerances:
    """What counts as agreement. Relative values are of the face's (object's) own measure."""

    #: Area of a planar face bounded by straight edges: the mesh covers it exactly, up to float32.
    planar_area_rtol: float = 1e-4
    #: Planar normal: the mesh's mean normal against the plane's, in degrees.
    planar_normal_deg: float = 0.05
    #: A face whose mesh covers less than this fraction of its area is "missing".
    missing_fraction: float = 0.5
    #: Mesh area on no face, of the object's area, that is reported.
    orphan_rtol: float = 1e-4
    #: Mesh vertices off the analytic surface, of the object's box diagonal (plus float32 noise).
    vertex_rtol: float = 1e-5
    #: A face with less area than this fraction of the object's area squared-diagonal is not judged.
    tiny_face: float = 1e-10

    def curved_rtol(self, profile: TessProfile, double_curved: bool = False) -> float:
        """Area tolerance of a curved face (or a planar face with curved edges): a chord of angle
        ``a`` under-measures an arc's area by about ``a^2/6``; double curvature twice that."""
        t = 1.5 * profile.max_angle**2 / 6.0
        return max(1e-3, 2.0 * t if double_curved else t)


# --- geometry helpers ----------------------------------------------------------------------------


def _unit(v: np.ndarray) -> np.ndarray:
    n = np.linalg.norm(v, axis=-1, keepdims=True)
    return np.divide(v, n, out=np.zeros_like(v), where=n > 0)


def _frame_sign(s) -> float:
    """+1 for a right-handed frame, -1 for a left-handed one (whose surface normal is reversed)."""
    if getattr(s, "y_dir", None) is None:
        return 1.0
    return 1.0 if float(np.dot(np.cross(s.x_dir, s.y_dir), s.axis)) >= 0 else -1.0


def surface_distance_normal(surface, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
    """``(signed distance, surface's own unit normal)`` at each point of ``pts`` (n, 3) for an
    analytic surface of :mod:`ada.cad.brep_text`, None for any other kind. The distance is along
    the surface's normal; the normal is the parametric one (``dP/du x dP/dv``)."""
    from ada.cad import brep_text as bt

    pts = np.asarray(pts, dtype=float).reshape(-1, 3)
    sgn = _frame_sign(surface)
    if isinstance(surface, bt.Plane):
        n = _unit(np.cross(surface.x_dir, surface.y_dir)) if surface.y_dir is not None else _unit(surface.axis)
        d = (pts - surface.location) @ n
        return d, np.broadcast_to(n, pts.shape).copy()
    if isinstance(surface, (bt.Cylinder, bt.Cone, bt.Sphere, bt.Torus)):
        ax = _unit(np.asarray(surface.axis, dtype=float))
        rel = pts - surface.location
        h = rel @ ax
        radial = rel - np.outer(h, ax)
        rho = np.linalg.norm(radial, axis=1)
        e_r = _unit(radial)
        if isinstance(surface, bt.Cylinder):
            return sgn * (rho - surface.radius), sgn * e_r
        if isinstance(surface, bt.Cone):
            a = surface.semi_angle
            d = (rho - surface.radius) * math.cos(a) - h * math.sin(a)
            n = math.cos(a) * e_r - math.sin(a) * ax
            return sgn * d, sgn * n
        if isinstance(surface, bt.Sphere):
            dist = np.linalg.norm(rel, axis=1)
            return sgn * (dist - surface.radius), sgn * _unit(rel)
        centre = surface.location + surface.major_radius * e_r
        rel_c = pts - centre
        return sgn * (np.linalg.norm(rel_c, axis=1) - surface.minor_radius), sgn * _unit(rel_c)
    return None


def _point_triangles_distance(p: np.ndarray, tris: np.ndarray, chunk: int = 400_000) -> tuple[np.ndarray, np.ndarray]:
    """``(distance, index of the nearest triangle)`` of each point ``p`` (m, 3) to a triangle set
    ``tris`` (k, 3, 3)."""
    m, k = len(p), len(tris)
    best = np.full(m, np.inf)
    arg = np.zeros(m, dtype=np.int64)
    if m == 0 or k == 0:
        return best, arg
    a, b, c = tris[:, 0][None], tris[:, 1][None], tris[:, 2][None]
    n = np.cross(b - a, c - a)
    nn = np.einsum("...i,...i", n, n)
    step = max(1, chunk // k)
    for s in range(0, m, step):
        q = p[s : s + step][:, None, :]
        inside = np.ones((len(q), k), dtype=bool)
        for u, v in ((a, b), (b, c), (c, a)):
            inside &= np.einsum("...i,...i", np.cross(v - u, q - u), n) >= 0
        with np.errstate(divide="ignore", invalid="ignore"):
            d_plane = np.where(nn > 0, np.einsum("...i,...i", q - a, n) ** 2 / nn, np.inf)
        d_edges = np.full((len(q), k), np.inf)
        for u, v in ((a, b), (b, c), (c, a)):
            e = v - u
            ee = np.einsum("...i,...i", e, e)
            with np.errstate(divide="ignore", invalid="ignore"):
                t = np.clip(np.where(ee > 0, np.einsum("...i,...i", q - u, e) / ee, 0.0), 0.0, 1.0)
            r = q - (u + t[..., None] * e)
            d_edges = np.minimum(d_edges, np.einsum("...i,...i", r, r))
        d2 = np.where(inside & (nn > 0), d_plane, d_edges)
        i = np.argmin(d2, axis=1)
        best[s : s + step] = np.sqrt(d2[np.arange(len(q)), i])
        arg[s : s + step] = i
    return best, arg


def _weld(points: np.ndarray, q: float) -> np.ndarray:
    """Vertex id of each point, points within one quantum ``q`` of each other sharing an id."""
    keys = np.round(points / q).astype(np.int64)
    _u, inv = np.unique(keys, axis=0, return_inverse=True)
    return inv.reshape(-1)


def _edge_stats(tri_ids: np.ndarray) -> dict:
    """Edge-use counts of welded triangles (m, 3): boundary (used once), non-manifold (used by
    more than two) and misoriented (two uses running the same way)."""
    if len(tri_ids) == 0:
        return dict(edges=0, boundary_edges=0, nonmanifold_edges=0, misoriented_edges=0)
    e = np.concatenate([tri_ids[:, [0, 1]], tri_ids[:, [1, 2]], tri_ids[:, [2, 0]]])
    lo, hi = np.minimum(e[:, 0], e[:, 1]), np.maximum(e[:, 0], e[:, 1])
    fwd = (e[:, 0] < e[:, 1]).astype(np.int64)
    key = lo * (int(tri_ids.max()) + 1) + hi
    _u, inv, counts = np.unique(key, return_inverse=True, return_counts=True)
    nfwd = np.bincount(inv, weights=fwd).astype(np.int64)
    two = counts == 2
    return dict(
        edges=int(len(counts)),
        boundary_edges=int((counts == 1).sum()),
        nonmanifold_edges=int((counts > 2).sum()),
        misoriented_edges=int((two & (nfwd != 1)).sum()),
    )


def _boundary_loops(tri_ids: np.ndarray) -> int:
    """How many boundary loops (connected runs of edges used once) welded triangles have."""
    if len(tri_ids) == 0:
        return 0
    e = np.concatenate([tri_ids[:, [0, 1]], tri_ids[:, [1, 2]], tri_ids[:, [2, 0]]])
    e = np.sort(e, axis=1)
    u, counts = np.unique(e, axis=0, return_counts=True)
    b = u[counts == 1]
    if len(b) == 0:
        return 0
    parent: dict[int, int] = {}

    def find(x: int) -> int:
        while parent.setdefault(x, x) != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for v0, v1 in b:
        r0, r1 = find(int(v0)), find(int(v1))
        if r0 != r1:
            parent[r0] = r1
    return len({find(int(v)) for v in np.unique(b)})


# --- the exact side ------------------------------------------------------------------------------


@dataclass
class ExactFace:
    """One face of the exact solid, in world coordinates."""

    index: int
    kind: str
    area: float
    centroid: np.ndarray
    bbox: np.ndarray  # xmin, ymin, zmin, xmax, ymax, zmax
    reversed: bool
    n_wires: int
    curved_edges: bool
    surface: Any = None
    normal: np.ndarray | None = None  # planar faces: the outward normal
    axis: np.ndarray | None = None  # cylinder / cone / sphere / torus
    radius: float | None = None
    ref_tris: np.ndarray | None = None  # (k, 3, 3) fine reference triangulation
    ref_normals: np.ndarray | None = None  # (k, 3) its outward normals
    ref_deflection: float = 0.0  # the chord the reference triangulation was meshed to

    @property
    def analytic(self) -> bool:
        return self.kind in ("plane", "cylinder", "cone", "sphere", "torus")

    def distance_normal(self, pts: np.ndarray) -> tuple[np.ndarray, np.ndarray] | None:
        """Signed distance off this face's surface and its OUTWARD normal at ``pts``; None when the
        surface is not analytic."""
        dn = surface_distance_normal(self.surface, pts) if self.surface is not None else None
        if dn is None:
            return None
        d, n = dn
        return (-d, -n) if self.reversed else (d, n)


def exact_faces(shape, backend, ref_deflection: float) -> list[ExactFace]:
    """The faces of ``shape`` (a backend handle) with their exact measures."""
    from ada.cad import brep_text as bt

    faces: list[ExactFace] = []
    for i, f in enumerate(backend.faces(shape)):
        try:
            fs = bt.read_face_surface(backend.serialize(f))
            surface, rev, n_wires, curved_edges = fs.surface, fs.reversed, fs.n_wires, fs.curved_edges
            kind = bt.surface_kind(surface)
        except Exception:  # noqa: BLE001 - an unreadable face is still measured, by the backend
            surface, rev, n_wires, curved_edges = None, False, 0, True
            kind = str(backend.face_surface_type(f))
        area = float(backend.area(f))
        try:
            centroid = np.asarray(tuple(backend.center_of_mass(f)), dtype=float)
        except Exception:  # noqa: BLE001
            centroid = np.full(3, np.nan)
        bbox = np.asarray(backend.bbox(f), dtype=float)
        ef = ExactFace(i, kind, area, centroid, bbox, rev, n_wires, curved_edges, surface)
        if isinstance(surface, bt.Plane):
            ef.normal = surface_distance_normal(surface, centroid[None])[1][0] * (-1.0 if rev else 1.0)
        elif isinstance(surface, (bt.Cylinder, bt.Cone, bt.Sphere)):
            ef.axis, ef.radius = _unit(np.asarray(surface.axis, float)), float(surface.radius)
        elif isinstance(surface, bt.Torus):
            ef.axis, ef.radius = _unit(np.asarray(surface.axis, float)), float(surface.minor_radius)
        try:
            # Fine for the FACE, not just the object: a 5 mm fillet along a 6 m member meshed
            # at the member's deflection is one chord, too coarse to tell it from its flat
            # neighbour.
            ext = np.sort(bbox[3:] - bbox[:3])
            small = ext[ext > 1e-9]
            defl = min(ref_deflection, 2e-3 * float(small[0])) if len(small) else ref_deflection
            # ...but not so fine a long curved face meshes to millions of triangles.
            defl = max(defl, 1e-4 * float(np.linalg.norm(ext)), 1e-7)
            ef.ref_deflection = defl
            m = backend.tessellate(f, defl)
            p = np.asarray(m.positions, dtype=float).reshape(-1, 3)
            t = np.asarray(m.indices, dtype=np.int64).reshape(-1, 3)
            ef.ref_tris = p[t]
            ef.ref_normals = _unit(
                np.cross(ef.ref_tris[:, 1] - ef.ref_tris[:, 0], ef.ref_tris[:, 2] - ef.ref_tris[:, 0])
            )
        except Exception:  # noqa: BLE001 - classified by its surface alone
            ef.ref_tris = None
        faces.append(ef)
    return faces


def exact_shape(obj):
    """The world-placed solid of ``obj`` exactly as the STEP export builds it, freshly built (no
    triangulation a viewer pass left on a cached body)."""
    from ada.cad import shape_cache
    from ada.occ.store import OCCStore

    shape_cache.invalidate(obj.guid)
    _obj, shape = next(iter(OCCStore.shape_iterator(obj)))
    if shape is None:
        raise RuntimeError("the STEP export skips this object (no solid)")
    return shape


# --- the mesh side -------------------------------------------------------------------------------


def viewer_mesh(obj) -> tuple[np.ndarray, np.ndarray, list[str]]:
    """``(positions (n, 3), triangles (m, 3), failures)``: the object's triangles as the viewer /
    GLB export tessellates them (world coordinates, float32 positions as shipped)."""
    from ada.visit.gltf.meshes import MeshType
    from ada.visit.tessellate import BatchTessellator, collect_tessellation_failures

    with collect_tessellation_failures() as fails:
        stores = list(BatchTessellator().batch_tessellate([obj]))
    pos, tri, off = [], [], 0
    for ms in stores:
        if ms.type != MeshType.TRIANGLES:
            continue
        p = np.asarray(ms.position, dtype=np.float32).astype(float).reshape(-1, 3)
        t = np.asarray(ms.indices, dtype=np.int64).reshape(-1, 3)
        pos.append(p)
        tri.append(t + off)
        off += len(p)
    errors = [f"{f.stage}: {f.error_type}: {f.error}" for f in fails]
    if not pos:
        return np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), errors
    return np.concatenate(pos), np.concatenate(tri), errors


# --- comparison ----------------------------------------------------------------------------------


@dataclass
class FaceResult:
    index: int
    kind: str
    exact_area: float
    mesh_area: float
    area_rel: float | None
    area_tol: float
    exact_centroid: list
    mesh_centroid: list | None
    centroid_dev: float | None
    centroid_tol: float
    normal_dev_deg: float | None
    radius: float | None
    vertex_dev_max: float | None
    centroid_sag_max: float | None
    flipped_area: float
    n_wires: int
    mesh_loops: int | None
    n_tris: int
    exact_bbox: list
    mesh_bbox: list | None
    issues: list = field(default_factory=list)


@dataclass
class ObjectResult:
    name: str
    kind: str
    profile: str
    status: str = "ok"  # ok | findings | exact_failed | mesh_failed | mesh_empty
    error: str = ""
    exact_area: float | None = None
    exact_volume: float | None = None
    mesh_area: float | None = None
    mesh_volume: float | None = None
    area_rel: float | None = None
    volume_rel: float | None = None
    n_faces: int = 0
    n_tris: int = 0
    degenerate_tris: int = 0
    orphan_area: float = 0.0
    orphan_tris: int = 0
    watertight: bool | None = None
    boundary_edges: int = 0
    nonmanifold_edges: int = 0
    misoriented_edges: int = 0
    seconds: float = 0.0
    faces: list = field(default_factory=list)
    findings: list = field(default_factory=list)

    def add(self, check: str, detail: str, face: int | None = None, severity: str = "error") -> None:
        self.findings.append(dict(check=check, severity=severity, face=face, detail=detail))


def kind_of(obj) -> str:
    """A label to group results by: the class, a beam's section family, and ``+bool`` when the
    object carries boolean cuts."""
    import ada

    name = type(obj).__name__
    if isinstance(obj, ada.Beam):
        sec = getattr(obj, "section", None)
        st = getattr(getattr(sec, "type", None), "value", None) or "?"
        name = f"{name}[{st}]"
    if getattr(obj, "booleans", None):
        name += "+bool"
    return name


def _float_atol(points: np.ndarray) -> float:
    """Position noise of float32 coordinates at this distance from the origin."""
    return 4.0 * _EPS32 * float(np.abs(points).max()) if len(points) else 0.0


def compare_object(
    obj,
    profile: TessProfile,
    tol: Tolerances | None = None,
    kind: str | None = None,
    name: str | None = None,
) -> ObjectResult:
    """Tessellate ``obj`` under ``profile`` (the caller has selected it, see :func:`use_profile`)
    and compare the mesh with the exact solid, face by face."""
    from ada.cad import active_backend, shape_cache

    tol = tol or Tolerances()
    res = ObjectResult(name or getattr(obj, "name", "?"), kind or kind_of(obj), profile.name)
    t0 = time.perf_counter()
    try:
        _compare_into(res, obj, profile, tol, active_backend())
    finally:
        shape_cache.invalidate(obj.guid)
        res.seconds = round(time.perf_counter() - t0, 4)
        if res.status == "ok" and any(f["severity"] == "error" for f in res.findings):
            res.status = "findings"
    return res


def _compare_into(res: ObjectResult, obj, profile: TessProfile, tol: Tolerances, be) -> None:
    # Mesh first: the exact analysis triangulates the faces finely, and a body that kept that
    # triangulation would hand it to the next mesher instead of its own.
    try:
        P, T, mesh_errors = viewer_mesh(obj)
    except Exception as e:  # noqa: BLE001
        P, T, mesh_errors = np.zeros((0, 3)), np.zeros((0, 3), dtype=np.int64), [f"{type(e).__name__}: {e}"]
    try:
        shape = exact_shape(obj)
        res.exact_volume = float(be.volume(shape))
        res.exact_area = float(be.area(shape))
        xmin, ymin, zmin, xmax, ymax, zmax = be.bbox(shape)
    except Exception as e:  # noqa: BLE001
        res.status, res.error = "exact_failed", f"{type(e).__name__}: {e}"
        res.add("exact_build", res.error)
        if len(T):
            res.n_tris = len(T)
            res.add("mesh_without_solid", f"the viewer meshed {len(T)} triangles of a solid STEP cannot build")
        if mesh_errors:
            res.add("tessellation", "; ".join(mesh_errors))
        return
    if len(T) == 0:
        res.status = "mesh_failed" if mesh_errors else "mesh_empty"
        res.error = "; ".join(mesh_errors) or "the tessellation is empty"
        res.add("tessellation", res.error)
        return

    diag = float(np.linalg.norm([xmax - xmin, ymax - ymin, zmax - zmin])) or 1e-9
    atol = _float_atol(P) + 1e-7  # float32 + the B-rep's own 1e-7 tolerance
    faces = exact_faces(shape, be, ref_deflection=max(diag * 2e-4, 1e-7))
    res.n_faces = len(faces)

    tris = P[T]
    cr = np.cross(tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 0])
    area2 = np.linalg.norm(cr, axis=1)
    A = 0.5 * area2
    emax2 = np.max(
        [
            np.einsum("ij,ij->i", e, e)
            for e in (tris[:, 1] - tris[:, 0], tris[:, 2] - tris[:, 1], tris[:, 0] - tris[:, 2])
        ],
        axis=0,
    )
    # A triangle's normal means something only if it has area for its size: a needle sliver (as
    # BRepMesh leaves at a cone's apex) has a normal that is rounding noise.
    good = (A > 1e-14 * diag * diag) & (2.0 * A > 1e-5 * emax2)
    res.degenerate_tris = int((~good).sum())
    N = _unit(cr)
    C = tris.mean(axis=1)
    res.n_tris = len(T)
    res.mesh_area = float(A.sum())
    rc = P.mean(axis=0)
    res.mesh_volume = float(
        np.einsum("ij,ij->i", tris[:, 0] - rc, np.cross(tris[:, 1] - rc, tris[:, 2] - rc)).sum() / 6
    )

    # Watertightness on welded vertices.
    q = max(diag * 1e-7, atol)
    vid = _weld(P, q)
    # Zero-area triangles stay in: a sliver of three collinear points (libtess2 leaves some where
    # loops share a line) still closes the surface it sits in.
    W = vid[T]
    W = W[(W[:, 0] != W[:, 1]) & (W[:, 1] != W[:, 2]) & (W[:, 2] != W[:, 0])]
    es = _edge_stats(W)
    res.boundary_edges, res.nonmanifold_edges, res.misoriented_edges = (
        es["boundary_edges"],
        es["nonmanifold_edges"],
        es["misoriented_edges"],
    )
    res.watertight = es["boundary_edges"] == 0 and es["nonmanifold_edges"] == 0

    # Put each triangle on a face.
    n_t = len(T)
    best_score = np.full(n_t, np.inf)
    best_face = np.full(n_t, -1, dtype=np.int64)
    best_dist = np.full(n_t, np.inf)
    best_align = np.zeros(n_t)
    penalty = 0.1 * diag
    in_box = []
    for f in faces:
        pad = 0.02 * float(np.linalg.norm(f.bbox[3:] - f.bbox[:3])) + 1e-3 * diag + atol
        in_box.append(np.all((C >= f.bbox[:3] - pad) & (C <= f.bbox[3:] + pad), axis=1))
    n_cand = np.sum(in_box, axis=0) if in_box else np.zeros(n_t, dtype=int)
    for f, inb in zip(faces, in_box):
        idx = np.nonzero(inb)[0]
        if len(idx) == 0:
            continue
        dn = f.distance_normal(C[idx])
        if dn is not None:
            # Off the surface exactly; outside the face's bounds by what the reference mesh says
            # beyond its own chord -- asked only where another face is a candidate too.
            # (A plane bounded by straight lines meshes exactly: no chord to forgive.)
            d_ref, ns = np.abs(dn[0]), dn[1]
            shared = n_cand[idx] > 1
            if f.ref_tris is not None and len(f.ref_tris) and shared.any():
                d_in, _near = _point_triangles_distance(C[idx[shared]], f.ref_tris)
                chord = 0.0 if (f.kind == "plane" and not f.curved_edges) else 1.5 * f.ref_deflection
                d_ref[shared] += np.maximum(0.0, d_in - chord)
        elif f.ref_tris is not None and len(f.ref_tris):
            d_ref, near = _point_triangles_distance(C[idx], f.ref_tris)
            ns = f.ref_normals[near]
        else:
            continue
        align = np.einsum("ij,ij->i", N[idx], ns)
        # A zero-area triangle has no normal: placed by where it lies alone.
        # Only a gross mismatch costs: a long sliver's normal in float32 world coordinates wanders
        # by a few degrees, and that must not outweigh where it lies.
        score = d_ref + np.where(good[idx], penalty, 0.0) * np.maximum(0.0, 0.95 - np.abs(align))
        if dn is not None:
            # A triangle of this face has all three corners on its surface. That, not its normal,
            # places a sliver (whose normal is noise) that touches this face along a shared edge.
            dv = f.distance_normal(tris[idx].reshape(-1, 3))[0].reshape(-1, 3)
            score = score + np.abs(dv).max(axis=1)
        better = score < best_score[idx]
        sel = idx[better]
        best_score[sel], best_face[sel] = score[better], f.index
        best_dist[sel], best_align[sel] = d_ref[better], align[better]

    assign_tol = 1e-2 * diag + atol
    orphan = (best_face < 0) | (best_dist > assign_tol) | (good & (np.abs(best_align) < 0.5))
    best_face[orphan] = -1
    res.orphan_tris = int(orphan.sum())
    res.orphan_area = float(A[orphan].sum())
    if res.exact_area and res.orphan_area > tol.orphan_rtol * res.exact_area:
        oc = C[orphan]
        res.add(
            "orphan_triangles",
            f"{res.orphan_tris} triangles ({res.orphan_area:.4g} m2, {res.orphan_area / res.exact_area:.2%} of the "
            f"area) lie on no face; their centroids span {np.round(oc.min(0), 4).tolist()}..{np.round(oc.max(0), 4).tolist()}",
        )

    any_curved = False
    vol_rtol = tol.planar_area_rtol
    for f in faces:
        sel = np.nonzero(best_face == f.index)[0]
        fr = _face_result(f, sel, P, T, vid, A, C, N, good, profile, tol, diag, atol)
        res.faces.append(fr)
        if f.kind != "plane" or f.curved_edges:
            any_curved = True
            vol_rtol = max(vol_rtol, tol.curved_rtol(profile, f.kind in ("sphere", "torus")))
        for check, detail, sev in fr.issues:
            res.add(check, detail, face=f.index, severity=sev)

    area_tol = (tol.curved_rtol(profile) if any_curved else tol.planar_area_rtol) * res.exact_area + atol * diag * 4
    if res.exact_area:
        res.area_rel = (res.mesh_area - res.exact_area) / res.exact_area
        if abs(res.mesh_area - res.exact_area) > area_tol:
            res.add("total_area", f"mesh {res.mesh_area:.6g} vs exact {res.exact_area:.6g} m2 ({res.area_rel:+.3%})")
    if res.exact_volume:
        res.volume_rel = (res.mesh_volume - res.exact_volume) / res.exact_volume
        vtol = vol_rtol * abs(res.exact_volume) + atol * res.exact_area * 4
        if res.watertight and abs(res.mesh_volume - res.exact_volume) > vtol:
            res.add(
                "volume",
                f"mesh {res.mesh_volume:.6g} vs exact {res.exact_volume:.6g} m3 ({res.volume_rel:+.3%}, tol {vol_rtol:.2%})",
            )
    # A spike: any vertex outside the solid's box. (The backend's box of a curved face can be
    # loose, never tight, so this never fires on a sound mesh.)
    used = P[np.unique(T.reshape(-1))]
    lo, hi = np.array([xmin, ymin, zmin]), np.array([xmax, ymax, zmax])
    reach = float(max((lo - used.min(0)).max(), (used.max(0) - hi).max()))
    if reach > tol.vertex_rtol * diag + atol:
        res.add("spike", f"the mesh reaches {reach:.4g} m outside the solid's box")
    if not res.watertight:
        res.add(
            "watertight",
            f"{res.boundary_edges} boundary and {res.nonmanifold_edges} non-manifold edges",
            severity="warning",
        )
    if res.misoriented_edges:
        res.add("orientation", f"{res.misoriented_edges} edges shared by triangles running the same way")


def _face_result(f: ExactFace, sel, P, T, vid, A, C, N, good, profile, tol: Tolerances, diag, atol) -> FaceResult:
    fa = float(A[sel].sum())
    face_diag = float(np.linalg.norm(f.bbox[3:] - f.bbox[:3]))
    curved = f.kind != "plane" or f.curved_edges
    rtol = tol.curved_rtol(profile, f.kind in ("sphere", "torus")) if curved else tol.planar_area_rtol
    perimeter = 2.0 * float(np.sort(f.bbox[3:] - f.bbox[:3])[-2:].sum())
    area_tol = rtol * f.area + atol * perimeter * 2
    cen_tol = (profile.max_angle**2 / 4.0 if curved else 1e-4) * face_diag + atol
    fr = FaceResult(
        index=f.index,
        kind=f.kind,
        exact_area=f.area,
        mesh_area=fa,
        area_rel=(fa - f.area) / f.area if f.area > 0 else None,
        area_tol=area_tol,
        exact_centroid=np.round(f.centroid, 9).tolist(),
        mesh_centroid=None,
        centroid_dev=None,
        centroid_tol=cen_tol,
        normal_dev_deg=None,
        radius=f.radius,
        vertex_dev_max=None,
        centroid_sag_max=None,
        flipped_area=0.0,
        n_wires=f.n_wires,
        mesh_loops=None,
        n_tris=int(len(sel)),
        exact_bbox=np.round(f.bbox, 9).tolist(),
        mesh_bbox=None,
    )
    tiny = f.area <= tol.tiny_face * diag * diag
    if len(sel) == 0:
        if not tiny:
            fr.issues.append(("missing_face", f"{f.kind} face of {f.area:.4g} m2 has no triangles", "error"))
        return fr
    w = A[sel]
    mc = (C[sel] * w[:, None]).sum(0) / fa
    fr.mesh_centroid = np.round(mc, 9).tolist()
    fr.centroid_dev = float(np.linalg.norm(mc - f.centroid)) if np.all(np.isfinite(f.centroid)) else None
    # Box and off-surface distance from triangles with a shape: a needle sliver along an edge
    # (where a kernel left a T-junction) is placed by a noisy normal; a spike that leaves the
    # body is caught on the whole object instead.
    sel_firm = sel[good[sel]] if good[sel].any() else sel
    vtx = np.unique(T[sel_firm].reshape(-1))
    vp = P[vtx]
    fr.mesh_bbox = np.round(np.r_[vp.min(0), vp.max(0)], 9).tolist()

    # Flipped triangles: against the face's outward normal where its surface is analytic, else its
    # reference triangulation's.
    dn_c = f.distance_normal(C[sel])
    if dn_c is not None:
        ns = dn_c[1]
        fr.centroid_sag_max = float(np.abs(dn_c[0]).max())
        dv = f.distance_normal(vp)
        fr.vertex_dev_max = float(np.abs(dv[0]).max())
    elif f.ref_tris is not None and len(f.ref_tris):
        _d, near = _point_triangles_distance(C[sel], f.ref_tris)
        ns = f.ref_normals[near]
    else:
        ns = None
    if ns is not None:
        # Only a well-shaped triangle's winding is judged: a sliver's normal is rounding noise.
        flipped = (np.einsum("ij,ij->i", N[sel], ns) < -0.5) & good[sel]
        fr.flipped_area = float(w[flipped].sum())

    if f.kind == "plane" and f.normal is not None:
        mn = (N[sel] * w[:, None]).sum(0)
        if np.linalg.norm(mn) > 0:
            c = float(np.clip(np.dot(_unit(mn), f.normal), -1.0, 1.0))
            fr.normal_dev_deg = math.degrees(math.acos(c))
        fr.mesh_loops = _boundary_loops(vid[T[sel]])

    if tiny:
        return fr
    if fa < tol.missing_fraction * f.area:
        fr.issues.append(
            ("missing_face", f"{f.kind} face covered {fa / f.area:.1%} ({fa:.4g} of {f.area:.4g} m2)", "error")
        )
    elif abs(fa - f.area) > area_tol:
        fr.issues.append(
            (
                "face_area",
                f"{f.kind} face: mesh {fa:.6g} vs exact {f.area:.6g} m2 ({fr.area_rel:+.3%}, tol {area_tol:.3g})",
                "error",
            )
        )
    if fr.flipped_area > 0.5 * fa:
        fr.issues.append(
            ("flipped_face", f"{f.kind} face: {fr.flipped_area / fa:.0%} of its mesh faces inward", "error")
        )
    elif fr.flipped_area > 1e-6 * fa:
        # A few inverted slivers (a hair of the area) are noise to the eye; more is a fault.
        sev = "error" if fr.flipped_area > 1e-3 * fa else "warning"
        fr.issues.append(("flipped_triangles", f"{f.kind} face: {fr.flipped_area / fa:.3%} of its area flipped", sev))
    if fr.centroid_dev is not None and fr.centroid_dev > cen_tol:
        fr.issues.append(
            ("centroid", f"{f.kind} face centroid off by {fr.centroid_dev:.4g} m (tol {cen_tol:.3g})", "error")
        )
    # float32 vertices tilt a narrow face's mesh by up to (position noise / width).
    width = float(np.sort(f.bbox[3:] - f.bbox[:3])[-2]) or face_diag
    normal_tol = max(tol.planar_normal_deg, math.degrees(4.0 * atol / max(width, 1e-12)))
    if fr.normal_dev_deg is not None and fr.normal_dev_deg > normal_tol and fr.flipped_area <= 0.5 * fa:
        fr.issues.append(("normal", f"plane normal off by {fr.normal_dev_deg:.3f} deg", "error"))
    vtol = tol.vertex_rtol * diag + atol
    if fr.vertex_dev_max is not None and fr.vertex_dev_max > vtol:
        fr.issues.append(
            (
                "off_surface",
                f"{f.kind} face: a mesh vertex {fr.vertex_dev_max:.4g} m off the surface (tol {vtol:.3g})",
                "error",
            )
        )
    if fr.mesh_loops is not None and f.n_wires and fr.mesh_loops != f.n_wires:
        # With the area right, the loops differ by topology alone: a T-junction (a vertex on
        # another triangle's edge) joins two loops without opening or closing a hole.
        area_ok = abs(fa - f.area) <= area_tol
        fr.issues.append(
            (
                "loops",
                f"planar face has {f.n_wires} wire(s), its mesh {fr.mesh_loops} boundary loop(s)"
                + (" (area right: a T-junction, not a lost hole)" if area_ok else ""),
                "warning" if area_ok else "error",
            )
        )
    pad = vtol + 1e-6 * face_diag
    mb = np.asarray(fr.mesh_bbox)
    if np.any(mb[:3] < f.bbox[:3] - pad) or np.any(mb[3:] > f.bbox[3:] + pad):
        over = float(max((f.bbox[:3] - mb[:3]).max(), (mb[3:] - f.bbox[3:]).max()))
        fr.issues.append(("bbox", f"{f.kind} face mesh reaches {over:.4g} m outside the face's box", "error"))
    return fr


# --- driving it ----------------------------------------------------------------------------------


def compare_objects(
    cases: Iterable,
    profiles: Iterable[TessProfile] | None = None,
    tol: Tolerances | None = None,
    progress: Callable[[ObjectResult], None] | None = None,
) -> list[ObjectResult]:
    """Compare every case under every profile. A case is an adapy object, or a ``(kind, object)``
    pair, or a zero-argument callable returning either (so a case that fails to construct is
    reported, not raised)."""
    profiles = list(profiles) if profiles is not None else available_profiles()
    cases = list(cases)
    out: list[ObjectResult] = []
    for profile in profiles:
        with use_profile(profile):
            for case in cases:
                kind, name, obj, err = None, None, None, None
                try:
                    c = case() if callable(case) and not hasattr(case, "solid_geom") else case
                    if isinstance(c, tuple):
                        kind, obj = c
                    else:
                        obj = c
                except Exception as e:  # noqa: BLE001
                    err = f"{type(e).__name__}: {e}"
                    kind = getattr(case, "kind", None) or getattr(case, "__name__", "?")
                if obj is None:
                    r = ObjectResult(getattr(case, "case_name", kind or "?"), kind or "?", profile.name)
                    r.status, r.error = "exact_failed", err or "no object"
                    r.add("construct", r.error)
                else:
                    r = compare_object(obj, profile, tol, kind=kind, name=name)
                out.append(r)
                if progress is not None:
                    progress(r)
    return out


def summarize(results: list[ObjectResult]) -> list[dict]:
    """One row per (profile, kind): object and face counts, failures, worst deviations."""
    rows: dict[tuple, dict] = {}
    for r in results:
        key = (r.profile, r.kind)
        row = rows.setdefault(
            key,
            dict(
                profile=r.profile,
                kind=r.kind,
                objects=0,
                ok=0,
                exact_failed=0,
                mesh_failed=0,
                with_findings=0,
                faces=0,
                faces_failed=0,
                worst_planar_area_rel=0.0,
                worst_curved_area_rel=0.0,
                worst_vertex_dev=0.0,
                worst_volume_rel=0.0,
                watertight=0,
                orphan_area=0.0,
            ),
        )
        row["objects"] += 1
        if r.status == "ok":
            row["ok"] += 1
        elif r.status == "exact_failed":
            row["exact_failed"] += 1
        elif r.status in ("mesh_failed", "mesh_empty"):
            row["mesh_failed"] += 1
        else:
            row["with_findings"] += 1
        row["faces"] += r.n_faces
        row["faces_failed"] += sum(1 for f in r.faces if any(i[2] == "error" for i in f.issues))
        for f in r.faces:
            if f.area_rel is None:
                continue
            k = "worst_planar_area_rel" if f.kind == "plane" else "worst_curved_area_rel"
            if abs(f.area_rel) > abs(row[k]):
                row[k] = f.area_rel
            if f.vertex_dev_max is not None:
                row["worst_vertex_dev"] = max(row["worst_vertex_dev"], f.vertex_dev_max)
        if r.volume_rel is not None and r.watertight and abs(r.volume_rel) > abs(row["worst_volume_rel"]):
            row["worst_volume_rel"] = r.volume_rel
        row["watertight"] += int(bool(r.watertight))
        row["orphan_area"] += r.orphan_area
    return sorted(rows.values(), key=lambda d: (d["profile"], d["kind"]))


def _jsonable(o):
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, float) and not math.isfinite(o):
        return None
    raise TypeError(type(o).__name__)


def write_report(results: list[ObjectResult], out_dir: str | os.PathLike, prefix: str = "surface_compare") -> dict:
    """Write ``<prefix>.json`` (everything), ``<prefix>_faces.csv`` (a row per face),
    ``<prefix>_objects.csv`` and ``<prefix>_summary.csv``; returns their paths."""
    out = pathlib.Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    summary = summarize(results)
    paths = dict(
        json=out / f"{prefix}.json",
        faces=out / f"{prefix}_faces.csv",
        objects=out / f"{prefix}_objects.csv",
        summary=out / f"{prefix}_summary.csv",
    )
    doc = dict(summary=summary, objects=[asdict(r) for r in results])
    paths["json"].write_text(json.dumps(doc, indent=1, default=_jsonable), encoding="utf-8")
    face_cols = [k for k in FaceResult.__dataclass_fields__ if k != "issues"]
    with paths["faces"].open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["profile", "object", "kind"] + face_cols + ["issues"])
        for r in results:
            for f in r.faces:
                d = asdict(f)
                w.writerow(
                    [r.profile, r.name, r.kind] + [d[k] for k in face_cols] + ["; ".join(i[1] for i in f.issues)]
                )
    obj_cols = [k for k in ObjectResult.__dataclass_fields__ if k not in ("faces", "findings")]
    with paths["objects"].open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(obj_cols + ["findings"])
        for r in results:
            d = asdict(r)
            w.writerow([d[k] for k in obj_cols] + [" | ".join(f"{x['check']}: {x['detail']}" for x in r.findings)])
    with paths["summary"].open("w", newline="", encoding="utf-8") as fh:
        if summary:
            w = csv.DictWriter(fh, fieldnames=list(summary[0]))
            w.writeheader()
            w.writerows(summary)
    return {k: str(v) for k, v in paths.items()}


def format_summary(results: list[ObjectResult]) -> str:
    rows = summarize(results)
    head = f"{'profile':<16} {'kind':<26} {'obj':>4} {'ok':>4} {'xfail':>5} {'mfail':>5} {'find':>5} {'faces':>6} {'ffail':>5} {'planar%':>9} {'curved%':>9} {'vtxdev':>9} {'vol%':>9} {'wt':>4}"
    lines = [head, "-" * len(head)]
    for d in rows:
        lines.append(
            f"{d['profile']:<16} {d['kind'][:26]:<26} {d['objects']:>4} {d['ok']:>4} {d['exact_failed']:>5} {d['mesh_failed']:>5} "
            f"{d['with_findings']:>5} {d['faces']:>6} {d['faces_failed']:>5} {100 * d['worst_planar_area_rel']:>9.4f} "
            f"{100 * d['worst_curved_area_rel']:>9.4f} {d['worst_vertex_dev']:>9.2e} {100 * d['worst_volume_rel']:>9.4f} {d['watertight']:>4}"
        )
    return "\n".join(lines)


def format_findings(results: list[ObjectResult], severity: str = "error") -> str:
    lines = []
    for r in results:
        for f in r.findings:
            if f["severity"] != severity:
                continue
            face = "" if f["face"] is None else f" face {f['face']}"
            lines.append(f"[{r.profile}] {r.kind} {r.name!r}{face}: {f['check']}: {f['detail']}")
    return "\n".join(lines)


# --- the synthetic set ---------------------------------------------------------------------------


def _case(kind: str, name: str, make: Callable):
    def build():
        return kind, make()

    build.case_name = name
    build.kind = kind
    return build


def synthetic_cases(include_slow: bool = True) -> list[Callable]:
    """Every primitive kind adapy builds, as lazily-constructed cases: the primitive solids, beams of
    every section family (and thin / small arbitrary profiles), tapered beams, booleans, plates and
    plates with holes. ``include_slow=False`` keeps a quick subset."""
    import ada
    from ada.sections.categories import BaseTypes

    def poly(points, origin=(0, 0, 0)):
        return ada.CurvePoly2d(points, origin=origin, xdir=(1, 0, 0), normal=(0, 0, 1))

    def chamfered_rect(w, h, c):
        hw, hh = w / 2, h / 2
        return [
            (-hw + c, -hh),
            (hw - c, -hh),
            (hw, -hh + c),
            (hw, hh - c),
            (hw - c, hh),
            (-hw + c, hh),
            (-hw, hh - c),
            (-hw, -hh + c),
        ]

    def rect(w, h, r=None):
        hw, hh = w / 2, h / 2
        if r:
            return [(-hw, -hh, r), (hw, -hh, r), (hw, hh, r), (-hw, hh, r)]
        return [(-hw, -hh), (hw, -hh), (hw, hh), (-hw, hh)]

    def poly_section(name, outer, inner=None):
        return ada.Section(
            name, sec_type=BaseTypes.POLY, outer_poly=poly(outer), inner_poly=poly(inner) if inner else None
        )

    def beam(name, sec, p2=(3, 0, 0), p1=(0, 0, 0), **kw):
        return lambda: ada.Beam(name, p1, p2, sec, **kw)

    def plate_with_holes():
        pl = ada.Plate("pl_holes", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.02)
        pl.add_boolean(ada.PrimCyl("hole1", (0.5, 0.5, -0.1), (0.5, 0.5, 0.1), 0.15))
        pl.add_boolean(ada.PrimBox("hole2", (1.2, 0.3, -0.1), (1.6, 0.7, 0.1)))
        return pl

    def plate_rounded():
        return ada.Plate("pl_round", [(0, 0, 0.1), (2, 0, 0.1), (2, 1, 0.1), (0, 1, 0.1)], 0.015)

    def box_minus_cyl():
        b = ada.PrimBox("box_cut", (0, 0, 0), (1, 1, 1))
        b.add_boolean(ada.PrimCyl("bore", (0.5, 0.5, -0.1), (0.5, 0.5, 1.1), 0.2))
        return b

    def beam_with_cut():
        bm = ada.Beam("bm_cut", (0, 0, 0), (3, 0, 0), "IPE300")
        bm.add_boolean(ada.PrimBox("notch", (1.0, -0.2, 0.05), (1.4, 0.2, 0.3)))
        return bm

    def beam_with_hole():
        bm = ada.Beam("bm_hole", (0, 0, 0), (3, 0, 0), "IPE400")
        bm.add_boolean(ada.PrimCyl("web_hole", (1.5, -0.2, 0.0), (1.5, 0.2, 0.0), 0.08))
        return bm

    def beam_clipped():
        bm = ada.Beam("bm_clip", (0, 0, 0), (2, 0, 0), "IPE300")
        bm.add_boolean(ada.BoolHalfSpace(origin=(1.5, 0, 0), normal=(1, 0, 0)))
        return bm

    def rhs_clipped_far():
        # A rounded hollow section, inclined and end-cut by a half space, some hundred metres
        # from the origin: where a kernel losing precision with distance from the origin shows.
        d = np.array([0.0, 0.6, -0.8])
        n1 = np.array([280.0, 100.0, 517.0])
        sec = poly_section("P6", rect(0.2, 0.2, 0.015), rect(0.18, 0.18, 0.005))
        bm = ada.Beam("bm_rhs_clip_far", n1, n1 + 1.3 * d, sec, up=(0.0, 0.8, 0.6))
        bm.add_boolean(ada.BoolHalfSpace(origin=tuple(n1 + (0.0, 0.14, 0.0)), normal=(0, 1, 0)))
        return bm

    R, LEG = 0.3, 1.0
    cases = [
        _case("PrimBox", "box", lambda: ada.PrimBox("box", (0.2, 0.2, 0.2), (1.2, 1.7, 2.2))),
        _case("PrimCyl", "cyl", lambda: ada.PrimCyl("cyl", (1, 1, 0), (1.5, 2, 2), 0.25)),
        _case("PrimCone", "cone", lambda: ada.PrimCone("cone", (0, 0, 0), (0, 0, 1.5), 0.4)),
        _case("PrimSphere", "sphere", lambda: ada.PrimSphere("sphere", (1, 2, 3), 0.5)),
        _case(
            "PrimExtrude",
            "extrude",
            lambda: ada.PrimExtrude("extrude", [(0, 0), (1, 0), (0.5, 1)], 2, (0, 0, 1), (2, 2, 2), (1, 0, 0)),
        ),
        _case(
            "PrimExtrude",
            "extrude_rounded",
            lambda: ada.PrimExtrude(
                "extrude_rounded", [(0, 0), (1, 0, 0.2), (1, 1), (0, 1, 0.1)], 0.5, (0, 1, 0), (0, 0, 0), (1, 0, 0)
            ),
        ),
        _case(
            "PrimRevolve",
            "revolve",
            lambda: ada.PrimRevolve(
                "revolve", [(0, 0), (1, 0), (0.5, 1)], 275, origin=(2, 2, 3), xdir=(0, 0, 1), normal=(1, 0, 0)
            ),
        ),
        _case(
            "PrimSweep",
            "sweep",
            lambda: ada.PrimSweep("sweep", [(0, 0, 0), (1, 0, 0), (1, 1, 0)], [(0, 0), (0.1, 0), (0.1, 0.1), (0, 0.1)]),
        ),
        _case(
            "PrimSweep",
            "sweep_bend",
            lambda: ada.PrimSweep(
                "sweep_bend",
                [(0, 0, 0), (LEG + R, 0, 0, R), (LEG + R, 0, LEG + R)],
                [(-0.05, -0.05), (0.05, -0.05), (0.05, 0.05), (-0.05, 0.05)],
            ),
        ),
        _case("Beam[I]", "bm_ipe", beam("bm_ipe", "IPE300")),
        _case("Beam[I]", "bm_ig_diag", beam("bm_ig_diag", "IG650x300x25x40", p1=(1, 2, 3), p2=(4, 0, 5))),
        _case("Beam[I]", "bm_heb_rot", beam("bm_heb_rot", "HEB300", angle=30)),
        _case("Beam[T]", "bm_tg", beam("bm_tg", "TG650x300x25x40")),
        _case("Beam[HP]", "bm_hp", beam("bm_hp", "HP180x10")),
        _case("Beam[HP]", "bm_angle", beam("bm_angle", "L150x10")),
        _case("Beam[UNP]", "bm_unp", beam("bm_unp", "UNP180x10")),
        _case("Beam[BOX]", "bm_box", beam("bm_box", "BG400x200x8x10")),
        _case("Beam[TUB]", "bm_tub", beam("bm_tub", "OD300x10")),
        _case("Beam[CIRC]", "bm_circ", beam("bm_circ", "CIRC100")),
        _case("Beam[FB]", "bm_fb", beam("bm_fb", "FB100x10")),
        _case(
            "Beam[poly]",
            "bm_poly",
            lambda: ada.Beam(
                "bm_poly",
                (0, 0, 0),
                (2, 0, 0),
                poly_section("P1", [(-0.1, -0.05), (0.1, -0.05), (0.15, 0.05), (-0.1, 0.08)]),
            ),
        ),
        _case(
            "Beam[poly]",
            "bm_poly_void",
            lambda: ada.Beam(
                "bm_poly_void",
                (0, 0, 0),
                (2, 0, 0),
                poly_section("P2", rect(0.08, 0.08, 0.01), rect(0.07, 0.07, 0.005)),
            ),
        ),
        _case(
            "Beam[poly]",
            "bm_poly_void_sharp",
            lambda: ada.Beam(
                "bm_poly_void_sharp", (0, 0, 0), (2, 0, 0), poly_section("P3", rect(0.1, 0.06), rect(0.08, 0.04))
            ),
        ),
        # Thin and small arbitrary profiles (in metres): a 12 x 300 mm strip with 0.5 mm chamfers,
        # and a 0.8 x 0.6 mm bar -- edges shorter than the profile builder's 1 mm tolerance.
        _case(
            "Beam[poly-thin]",
            "bm_strip_chamfered",
            lambda: ada.Beam(
                "bm_strip_chamfered", (0, 0, 0), (2, 0, 0), poly_section("P4", chamfered_rect(0.3, 0.012, 0.0005))
            ),
        ),
        _case(
            "Beam[poly-thin]",
            "bm_tiny",
            lambda: ada.Beam("bm_tiny", (0, 0, 0), (0.05, 0, 0), poly_section("P5", rect(0.0008, 0.0006))),
        ),
        _case(
            "BeamTapered",
            "bt_ipe",
            lambda: ada.BeamTapered("bt_ipe", (0, 2, 0), (5, 2, 0), "TG600x300x20x30", "TG400x300x20x30"),
        ),
        _case("BeamTapered", "bt_i", lambda: ada.BeamTapered("bt_i", (0, 0, 0), (0, 0, 1), "IPE400", "IPE300")),
        _case("BeamTapered", "bt_tub", lambda: ada.BeamTapered("bt_tub", (0, 0, 0), (1, 1, 1), "TUB300/200x20")),
        _case("Plate", "pl", lambda: ada.Plate("pl", [(0, 0), (2, 0), (2, 1), (0, 1)], 0.01)),
        _case("Plate", "pl_round", plate_rounded),
        _case(
            "Plate",
            "pl_tilted",
            lambda: ada.Plate(
                "pl_tilted",
                [(0, 0), (1.5, 0), (1.5, 0.8), (0.3, 1.0)],
                0.012,
                origin=(1, 2, 3),
                normal=(0, 1, 1),
                xdir=(1, 0, 0),
            ),
        ),
        _case("Plate+bool", "pl_holes", plate_with_holes),
        _case("PrimBox+bool", "box_cut", box_minus_cyl),
        _case("Beam[I]+bool", "bm_cut", beam_with_cut),
        _case("Beam[I]+bool", "bm_hole", beam_with_hole),
        _case("Beam[I]+bool", "bm_clip", beam_clipped),
        _case("Beam[poly]+bool", "bm_rhs_clip_far", rhs_clipped_far),
    ]
    if not include_slow:
        quick = {"box", "cyl", "cone", "sphere", "bm_ipe", "pl_holes", "bm_poly_void"}
        cases = [c for c in cases if c.case_name in quick]
    return cases


# --- command line --------------------------------------------------------------------------------


def _load_objects(spec: str) -> list:
    """Cases from ``module:callable`` (returning objects, ``(kind, object)`` pairs or a Part), or
    from an IFC file's physical objects."""
    import ada

    p = pathlib.Path(spec)
    if p.suffix.lower() == ".ifc" and p.exists():
        a = ada.from_ifc(p)
        return list(a.get_all_physical_objects())
    mod, _, fn = spec.partition(":")
    if not fn:
        raise SystemExit(f"--objects wants an .ifc file or module:callable, got {spec!r}")
    got = getattr(importlib.import_module(mod), fn)()
    if isinstance(got, (ada.Part, ada.Assembly)):
        return list(got.get_all_physical_objects())
    return list(got)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="python -m ada.geom_compare.surfaces",
        description="Compare adapy's exact B-rep solids with their viewer/GLB tessellation, face by face.",
    )
    ap.add_argument("--synthetic", action="store_true", help="the built-in set of every primitive kind")
    ap.add_argument("--quick", action="store_true", help="with --synthetic: a small subset")
    ap.add_argument("--objects", action="append", default=[], help="an .ifc file, or module:callable returning objects")
    ap.add_argument("--profiles", default=None, help="comma-separated profiles (default: all available)")
    ap.add_argument("--list-profiles", action="store_true")
    ap.add_argument("--limit", type=int, default=0, help="at most this many objects per source")
    ap.add_argument("--out", default=None, help="directory for the JSON / CSV report")
    ap.add_argument("--prefix", default="surface_compare")
    ap.add_argument("-q", "--quiet", action="store_true")
    args = ap.parse_args(argv)

    if args.list_profiles:
        for p in available_profiles():
            print(f"{p.name:<18} backend={p.backend:<7} pipeline={p.pipeline} max_angle={p.max_angle:.3f} rad")
        return 0
    cases: list = []
    if args.synthetic:
        cases += synthetic_cases(include_slow=not args.quick)
    for spec in args.objects:
        objs = _load_objects(spec)
        cases += objs[: args.limit] if args.limit else objs
    if not cases:
        ap.error("nothing to compare: pass --synthetic and/or --objects")
    profiles = [_profile_by_name(n.strip()) for n in args.profiles.split(",")] if args.profiles else None

    def progress(r: ObjectResult):
        if not args.quiet:
            print(f"[{r.profile}] {r.status:<12} {r.kind:<22} {r.name} ({r.seconds:.2f}s)", file=sys.stderr)

    results = compare_objects(cases, profiles, progress=progress)
    print(format_summary(results))
    errs = format_findings(results)
    if errs:
        print("\nFindings:\n" + errs)
    if args.out:
        paths = write_report(results, args.out, args.prefix)
        print("\nReport: " + ", ".join(f"{k}={v}" for k, v in paths.items()))
    return 1 if any(r.status != "ok" for r in results) else 0


if __name__ == "__main__":
    raise SystemExit(main())
