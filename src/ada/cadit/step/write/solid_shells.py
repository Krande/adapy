"""What a STEP reader yields for a solid, as the shells the kernel-free writer can state.

The readers give one face set for a solid: they drop the pole a full sphere is bounded by, and put the
faces of its cavities in with the outer ones. An extrusion or a boolean stays what it is in the file,
which the B-rep writer has no entity for.
"""

from __future__ import annotations

import dataclasses
import math

import numpy as np

import ada.geom.curves as cu
import ada.geom.solids as so
import ada.geom.surfaces as su
from ada.geom.points import Point

from .cut_solids import CutNotEvaluated, cut_solid_to_shells, has_cuts


def solids_of(geom) -> tuple[list[tuple[object, list[su.ClosedShell]]], str | None]:
    """``geom`` (a ``Geometry`` or its geometry) as ``[(shell or solid, shells of its cavities), ...]``: one, or
    several when a boolean cut it apart. Empty, with the reason, when it cannot be stated."""
    from ada.geom import Geometry
    from ada.geom.sweep_brep import SweepUnsupported, extrusion_to_shell

    if not isinstance(geom, Geometry):
        geom = Geometry("solid", geom)
    g = geom.geometry
    if has_cuts(geom):
        try:
            return [(s, []) for s in cut_solid_to_shells(geom)], None
        except CutNotEvaluated as exc:
            return [], str(exc)
    if type(g) is so.ExtrudedAreaSolid:
        try:
            return [(extrusion_to_shell(g).outer, [])], None
        except SweepUnsupported as exc:
            return [], f"an extrusion: {exc}"
    if not isinstance(g, (su.ClosedShell, su.ConnectedFaceSet)):
        return [(g, [])], None
    faces = [_with_pole(f) for f in g.cfs_faces]
    outer, voids = _cavities_apart(faces)
    return [(dataclasses.replace(g, cfs_faces=outer), [su.ClosedShell(v) for v in voids])], None


def _with_pole(face):
    """A face without a boundary is a whole sphere or torus: STEP bounds it by one of its points."""
    if any(not isinstance(b.bound, cu.EdgeLoop) or b.bound.edge_list for b in face.bounds):
        return face
    surface = face.face_surface
    if isinstance(surface, su.SphericalSurface):
        out, along = 0.0, float(surface.radius)
    elif isinstance(surface, su.ToroidalSurface):
        out, along = float(surface.major_radius) + float(surface.minor_radius), 0.0
    else:
        return face
    p = surface.position
    at = [float(c) + out * float(x) + along * float(z) for c, x, z in zip(p.location, p.ref_direction, p.axis)]
    return dataclasses.replace(face, bounds=[su.FaceBound(cu.VertexLoop(Point(*at)), True)])


def _cavities_apart(faces) -> tuple[list, list[list]]:
    """The faces that hang together with the outermost one, and those of each cavity. Faces hang together by the
    points their edges end in."""
    parent = list(range(len(faces)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    first: dict[tuple, int] = {}
    for i, face in enumerate(faces):
        for p in _corners(face):
            j = first.setdefault(tuple(round(float(c), 9) for c in p), i)
            parent[root(i)] = root(j)
    groups: dict[int, list] = {}
    for i, face in enumerate(faces):
        groups.setdefault(root(i), []).append(face)
    if len(groups) == 1:
        return faces, []
    boxes = sorted(((_box(group), group) for group in groups.values()), key=lambda b: -_diagonal(b[0]))
    (lo, hi), outer = boxes[0]
    size = _diagonal((lo, hi))
    for (a, b), _ in boxes[1:]:
        if any(a[k] < lo[k] - 1e-9 * size or b[k] > hi[k] + 1e-9 * size for k in range(3)):
            return faces, []  # beside each other, not inside: left as the file has it
    return outer, [_facing_inwards(group) for _, group in boxes[1:]]


def _facing_inwards(faces) -> list:
    """The faces of a cavity with their normals away from the material. The readers drop the flag a file states that
    with, so it is told by the volume the faces enclose: positive when they face out of the cavity."""
    if _signed_volume(faces) <= 0.0:
        return faces
    return [
        dataclasses.replace(
            f,
            same_sense=not f.same_sense,
            bounds=[dataclasses.replace(b, orientation=not b.orientation) for b in f.bounds],
        )
        for f in faces
    ]


def _signed_volume(faces) -> float:
    """The volume inside the polyhedron through the edges of ``faces``, for its sign."""
    if len(faces) == 1:  # a sphere or torus has no edges
        return 1.0 if faces[0].same_sense else -1.0
    total = 0.0
    for face in faces:
        for fb in face.bounds:
            pts = np.asarray(_outline(fb.bound))
            if len(pts) < 3:
                continue
            fan = np.einsum(
                "ij,ij->", np.cross(pts, np.roll(pts, -1, axis=0)), np.broadcast_to(pts.mean(axis=0), pts.shape)
            )
            total += float(fan) if fb.orientation else -float(fan)
    return total


def _outline(loop) -> list:
    """Points round a loop, a few on each curved edge."""
    if isinstance(loop, cu.VertexLoop):
        return []
    if isinstance(loop, cu.PolyLoop):
        return [np.asarray(p, dtype=float) for p in loop.polygon]
    out = []
    for oe in loop.edge_list:
        pts = _along(oe.edge_element)
        out.extend(pts[:-1] if oe.orientation else pts[:0:-1])
    return out


def _along(edge) -> list:
    start, end = (np.asarray(p, dtype=float) for p in (edge.start, edge.end))
    g = edge.edge_geometry
    if not isinstance(g, (cu.Circle, cu.Ellipse)):
        return [start, end]
    p = g.position
    c, x, z = (np.asarray(v, dtype=float) for v in (p.location, p.ref_direction, p.axis))
    y = np.cross(z, x) if edge.same_sense else -np.cross(z, x)
    rx, ry = (g.radius, g.radius) if isinstance(g, cu.Circle) else (g.semi_axis1, g.semi_axis2)
    a0, a1 = (math.atan2(float((q - c) @ y) / ry, float((q - c) @ x) / rx) for q in (start, end))
    sweep = (a1 - a0) % (2.0 * math.pi)
    sweep = 2.0 * math.pi if sweep < 1e-9 else sweep
    return [c + rx * math.cos(a) * x + ry * math.sin(a) * y for a in np.linspace(a0, a0 + sweep, 9)]


def _corners(face):
    for fb in face.bounds:
        loop = fb.bound
        if isinstance(loop, cu.VertexLoop):
            yield loop.loop_vertex
        elif isinstance(loop, cu.PolyLoop):
            yield from loop.polygon
        else:
            for edge in loop.edge_list:
                yield edge.start
                yield edge.end


def _box(faces) -> tuple[list[float], list[float]]:
    """A box round the corners, and round what a sphere or torus reaches at most."""
    lo, hi = [float("inf")] * 3, [float("-inf")] * 3
    for face in faces:
        for p in _corners(face):
            for k in range(3):
                lo[k], hi[k] = min(lo[k], float(p[k])), max(hi[k], float(p[k]))
    surface = faces[0].face_surface
    if len(faces) == 1 and isinstance(surface, (su.SphericalSurface, su.ToroidalSurface)):
        reach = (
            surface.radius if isinstance(surface, su.SphericalSurface) else surface.major_radius + surface.minor_radius
        )
        for k in range(3):
            c = float(surface.position.location[k])
            lo[k], hi[k] = min(lo[k], c - float(reach)), max(hi[k], c + float(reach))
    return lo, hi


def _diagonal(box) -> float:
    return sum((b - a) ** 2 for a, b in zip(*box)) ** 0.5
