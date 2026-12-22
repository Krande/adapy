"""A selection of a loaded model as the bodies of a FEM > Partition run.

The selection is assembled exactly as a several-element export assembles it
(``selection_export.group_selection_model``): a file core reads or a provider's published node,
re-read and found again by the names the viewer's tree showed. A flat plate becomes a
:class:`ada.fem.hexpipe.models.PlateSpec` -- its own outline, thickness and cutters -- because the
partition lines up, trims and fillets plates from that description and cannot from a bare solid. Any
other physical object with a solid body becomes a :class:`ada.fem.hexpipe.models.SolidSpec`, its
B-rep as BREP text. Both are in world coordinates and named after the object, so the partition's
bodies carry the scene's names.

Worker side: it builds geometry. The API needs only where the document goes, ``selection_partition``.
"""

from __future__ import annotations

import math
from typing import Any

import numpy as np

from ada.config import logger

from ..selection_export import SelectionExportError

__all__ = ["specs_from_model"]


def _world_brep(obj: Any) -> str | None:
    """``obj``'s solid body as BREP text in world coordinates, or None when it has none.

    The body is serialised by the kernel that built it (a STEP/IFC reader may hand back an OCC
    body under the adacpp backend); BREP text is what both kernels read.
    """
    from ada.cad import active_backend, backend_for_body

    shape = obj.solid_occ()
    if shape is None:
        return None
    backend = backend_for_body(shape) or active_backend()
    matrix = obj.world_matrix()
    if matrix is not None:
        shape = backend.transform(shape, matrix, copy=True)
    if backend.solids(shape) or backend.shape_type(shape) == "solid":
        return backend.serialize(shape)
    # A STEP or IFC body read back is often a CLOSED SHELL (the export writes B-rep faces): its
    # faces sewn into a solid are the same body. An open shell, a face or a wire stays no solid.
    faces = backend.faces(shape)
    if not faces:
        return None
    try:
        solid = backend.solid_from_faces(faces)
    except Exception:  # noqa: BLE001 - not closed: no solid to give
        return None
    if solid is None or abs(float(backend.volume(solid))) <= 1e-12:
        return None
    return backend.serialize(solid)


#: A plate described by its outline must have the volume (relative) and the centre of mass (m) of its
#: solid, and lie inside its box (m).
_PLATE_VOLUME_RTOL = 2e-3
_PLATE_TOL = 1e-3


#: The widest arc one centre stands for: the marker means the SHORTER way round between its neighbours.
_MAX_CENTRE_ARC = math.radians(170)
#: An outline's built arcs are good to about 1e-5 m: two whose centres and radii differ by less than this are
#: on one circle, and a corner this close to a given one is that one.
_ARC_TOL = 5e-5
#: A line further (rad) than this from an arc's tangent makes a corner with it.
_TANGENT_TOL = 2e-3


def outline_corners(segments, given=()) -> list[tuple[float, ...]] | None:
    """A plate's outline, a closed loop of 2D line and arc ``segments``, as a PlateSpec's corners.

    An arc that rounds the corner between two lines is that corner with its fillet radius ``(x, y, r)``; any
    other arc is its centre ``(cx, cy, -r)`` between its two ends, so it is the same circle in the partition
    as on the plate. Lines are their ends. An outline drawn as chords stays as drawn. ``given`` are the
    corners the plate was made with, ``(x, y, r)`` where one has a fillet: a fillet found is given back as
    exactly that corner, and the outline begins at the first of them. None for an outline with a segment that is neither line nor arc (a spline).
    """
    from ada.api.curves import ArcSegment, SplineSegment
    from ada.core.curve_utils import arc_circle

    parts: list[tuple[np.ndarray, np.ndarray, tuple | None]] = []
    for s in segments:
        if isinstance(s, SplineSegment):
            return None
        a, b = np.asarray(s.p1, float)[:2], np.asarray(s.p2, float)[:2]
        parts.append((a, b, arc_circle(s) if isinstance(s, ArcSegment) else None))
    # Arcs that run on along one circle are one arc.
    k = next((i for i, part in enumerate(parts) if part[2] is None), 0)
    joined: list = []
    for a, b, arc in parts[k:] + parts[:k]:
        last = joined[-1][2] if joined else None
        if arc and last and arc[3] * last[3] > 0 and math.dist(arc[:3], last[:3]) <= _ARC_TOL:
            joined[-1] = (joined[-1][0], b, (*last[:3], last[3] + arc[3]))
        else:
            joined.append((a, b, arc))
    n = len(joined)

    def meets(line, p, arc) -> bool:
        """Whether the straight ``line`` runs tangent into the arc at its end ``p``."""
        along = line[1] - line[0]
        return line[2] is None and abs(along @ (p - arc[:2])) <= _TANGENT_TOL * np.linalg.norm(along) * arc[2]

    def fillet_corner(i: int) -> tuple[tuple[float, ...], float, bool, bool] | None:
        """The corner arc ``i`` rounds, how far it is from the arc's ends, and which of its two edges are
        left beside the arc. None for an arc that rounds no corner."""
        a, b, arc = joined[i]
        if arc is None or n < 3 or abs(arc[3]) > _MAX_CENTRE_ARC:
            return None
        x, y, r, sweep = arc
        reach, mid = r * math.tan(0.5 * abs(sweep)), math.atan2(a[1] - y, a[0] - x) + 0.5 * sweep
        d = math.hypot(r, reach)
        corner = (x + d * math.cos(mid), y + d * math.sin(mid), r)
        near = min((c for c in given if len(c) > 2), key=lambda c: math.dist(c, corner), default=None)
        as_given = near is not None and math.dist(near, corner) <= 4 * _ARC_TOL
        before, after = meets(joined[i - 1], a, arc), meets(joined[(i + 1) % n], b, arc)
        # A given fillet may use up its edges, and then meets what comes after them at an angle.
        if not (before and after) and not as_given:
            return None
        return tuple(map(float, near)) if as_given else corner, reach, before, after

    corners = [fillet_corner(i) for i in range(n)]
    # Two fillets share the edge between them half and half in the partition: a longer one is its centre.
    for i in [i for i in range(n) if corners[i]]:
        reach = corners[i][1]
        for line, other in ((joined[i - 1], corners[i - 2]), (joined[(i + 1) % n], corners[(i + 2) % n])):
            if line[2] is None and other and reach > other[1] + float(np.linalg.norm(line[1] - line[0])):
                corners[i] = None
                break

    out: list[tuple[float, ...]] = []
    for i, (a, _, arc) in enumerate(joined):
        last = corners[i - 1]
        if arc is None:
            if last is None or not last[3]:
                out.append((float(a[0]), float(a[1])))
            continue
        if corners[i]:
            if not corners[i][2] and not (last and last[3]):
                out.append((float(a[0]), float(a[1])))
            out.append(corners[i][0])
            continue
        x, y, r, sweep = arc
        start = math.atan2(a[1] - y, a[0] - x)
        pieces = math.ceil(abs(sweep) / _MAX_CENTRE_ARC)
        for j in range(pieces):
            at = start + sweep * j / pieces
            out.append((float(a[0]), float(a[1])) if j == 0 else (x + r * math.cos(at), y + r * math.sin(at)))
            out.append((x, y, -r))
    if given:  # begin where the plate does
        k = min(range(len(out)), key=lambda i: math.dist(out[i][:2], given[0][:2]))
        out = out[k:] + out[:k]
    return out


def _is_the_solid(kernel: Any, spec: Any, solid: Any) -> bool:
    """Whether the partition builds ``spec`` to the body ``solid``: its volume and centre of mass, in its box."""
    from ada.fem.hexpipe.input.build import build_bodies
    from ada.fem.hexpipe.pipeline import DefeatureOptions, OutlineOptions

    backend = kernel.backend
    built = build_bodies(kernel, [spec], [], DefeatureOptions(outline=OutlineOptions(negative_radius="center")))
    brep = next((b.shape_brep for b in built.bodies if b.shape_brep), None)
    if brep is None:
        return False
    plate = backend.deserialize_brep(brep)
    volume = abs(float(backend.volume(solid)))
    if abs(abs(float(backend.volume(plate))) - volume) > _PLATE_VOLUME_RTOL * volume:
        return False
    if math.dist(backend.center_of_mass(plate), backend.center_of_mass(solid)) > _PLATE_TOL:
        return False
    # Inside the solid's box, not equal to it: a cutter that ends microns off a corner leaves the solid
    # a sliver millimetres long, which is no part of the plate and no reason to refuse it.
    inner, outer = np.asarray(backend.bbox(plate), float), np.asarray(backend.bbox(solid), float)
    return bool((inner[:3] >= outer[:3] - _PLATE_TOL).all() and (inner[3:] <= outer[3:] + _PLATE_TOL).all())


def _plate_spec(obj: Any, name: str, solid_brep: str, metadata: dict[str, Any]) -> dict[str, Any] | None:
    """``obj`` as a PlateSpec document, or None when it is no flat plate of lines and arcs, or
    when that description does not give the body ``obj`` has (``solid_brep``)."""
    from ada import Plate
    from ada.fem.hexpipe.geom.facade import Kernel
    from ada.fem.hexpipe.models import PlateSpec
    from ada.geom.booleans import BoolOpEnum

    if type(obj) is not Plate:
        return None
    matrix = obj.world_matrix()
    m = np.eye(4) if matrix is None else np.asarray(matrix, float)
    kernel = Kernel()
    backend = kernel.backend
    cutters = []
    for op in obj.solid_geom().bool_operations:
        if op.operator != BoolOpEnum.DIFFERENCE:
            return None
        cutter = backend.build(op.second_operand)
        if matrix is not None:
            cutter = backend.transform(cutter, m, copy=True)
        cutters.append(backend.serialize(cutter))
    solid = backend.deserialize_brep(solid_brep)
    poly = obj.poly
    given = [(*p, poly.radiis[i]) if i in poly.radiis else tuple(p) for i, p in enumerate(poly.points2d)]
    # The partition merges a short edge of an outline of corners and fillets, and leaves one that has an arc's
    # centre as it is: a plate whose given corners do not come out as its body may with its arcs' centres.
    for corners in (outline_corners(poly.segments, given), outline_corners(poly.segments)):
        if corners is None:
            return None
        spec = PlateSpec(
            name=name,
            origin=tuple(float(x) for x in m[:3, :3] @ np.asarray(poly.origin, float) + m[:3, 3]),
            xdir=tuple(float(x) for x in m[:3, :3] @ np.asarray(poly.xdir, float)),
            normal=tuple(float(x) for x in m[:3, :3] @ np.asarray(poly.normal, float)),
            thickness=float(obj.t),
            corners=tuple(corners),
            cutters=tuple(cutters),
            metadata=metadata,
        )
        if _is_the_solid(kernel, spec, solid):
            return spec.to_dict()
    return None


def specs_from_model(model: Any) -> tuple[dict[str, Any], list[str]]:
    """``({"plates": [...], "solids": [...]}, warnings)`` for every physical object of ``model``.

    One spec per object with a solid body: a PlateSpec for a flat plate, else a SolidSpec. A plate
    whose description does not reproduce its solid is given as the solid. Each is named after its
    object (a repeated name gets ``#2``, ``#3``, ... since the partition keys bodies by name); its
    metadata keeps the object's own name, type and guid. Objects without a solid body (a mass point, a line or face body) are
    named in the warnings. Raises :class:`SelectionExportError` when nothing has a solid body.
    """
    from ada import MassPoint

    plates: list[dict[str, Any]] = []
    solids: list[dict[str, Any]] = []
    warnings: list[str] = []
    seen: dict[str, int] = {}
    for obj in model.get_all_physical_objects():
        if isinstance(obj, MassPoint):
            continue
        name = str(obj.name)
        try:
            brep = _world_brep(obj)
        except NotImplementedError:
            brep = None
        except Exception as exc:  # noqa: BLE001 - one body that cannot be built is not the run's failure
            warnings.append(f"{name}: no solid body ({type(exc).__name__}: {exc}); left out")
            continue
        if not brep:
            warnings.append(f"{name}: no solid body; left out")
            continue
        seen[name] = seen.get(name, 0) + 1
        body = name if seen[name] == 1 else f"{name}#{seen[name]}"
        metadata = {"source_name": name, "type": type(obj).__name__}
        guid = getattr(obj, "guid", None)
        if guid:
            metadata["guid"] = str(guid)
        try:
            plate = _plate_spec(obj, body, brep, metadata)
        except Exception:  # noqa: BLE001 - its solid is as good an answer as it was before
            logger.debug("partition: %s is given as a solid", name, exc_info=True)
            plate = None
        if plate is not None:
            plates.append(plate)
            continue
        solids.append({"name": body, "brep": brep, "metadata": metadata})
    if not plates and not solids:
        detail = "; ".join(warnings[:5])
        raise SelectionExportError(
            "nothing in the selection has a solid body to partition" + (f" ({detail})" if detail else "")
        )
    return {"plates": plates, "solids": solids}, warnings
