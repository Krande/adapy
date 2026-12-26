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
from ada.fem.hexpipe.extract.corners import outline_corners

from ..selection_export import SelectionExportError

__all__ = ["specs_from_model"]


#: A solid made from the faces of a shell must have the volume the shell encloses (relative).
_SHELL_VOLUME_RTOL = 1e-4


class _NoValidSolid(ValueError):
    """An object has a body, and no valid solid could be made of it; the message says why."""


def _fault(backend: Any, solid: Any) -> str | None:
    """Why ``solid`` is no body to partition, or None when it is one."""
    if not backend.is_valid(solid):
        return "the CAD kernel finds its solid invalid"
    volume = sum(float(backend.volume(s)) for s in backend.solids(solid) or [solid])
    if abs(volume) <= 1e-12:
        return "its solid has no volume"
    return "its solid is inside out" if volume < 0.0 else None


def _solid_of_shell(obj: Any, shape: Any, backend: Any) -> Any | None:
    """The solid inside ``shape``, the faces of ``obj``, in its local system; None when they do not close.

    A STEP or IFC body read back is often a CLOSED SHELL (the readers keep the faces of a solid). Raises
    :class:`_NoValidSolid` for faces that do close and make no valid solid.
    """
    from ada.api.plates import PlateCurved
    from ada.cadit.step.write.cut_solids import SHELLS, shell_solid, with_cuts

    try:
        geom = obj.solid_geom()
    except Exception:  # noqa: BLE001 - a body of its own, without a geometry: its faces are all there is
        geom = None
    if geom is not None and isinstance(geom.geometry, SHELLS):
        solid = shell_solid(geom.geometry, backend, thickened=isinstance(obj, PlateCurved))
        if solid is not None:
            solid = with_cuts(solid, geom.bool_operations, backend)
            fault = _fault(backend, solid)
            if fault is None:
                return solid
            raise _NoValidSolid(fault)
    faces = backend.faces(shape)
    if not faces:
        return None
    try:
        solid = backend.solid_from_faces(faces)
    except Exception:  # noqa: BLE001 - not closed: no solid to give
        if geom is not None and type(geom.geometry).__name__ == "ClosedShell":
            raise _NoValidSolid("its faces are stated as closed and bound no solid") from None
        return None
    fault = _fault(backend, solid)
    if fault is None:
        # A face built wrong can still bound something with the others.
        enclosed, volume = abs(float(backend.volume(shape))), float(backend.volume(solid))
        if abs(volume - enclosed) > _SHELL_VOLUME_RTOL * max(volume, enclosed):
            fault = f"its faces enclose {enclosed:.6g} m3 and the solid made of them has {volume:.6g} m3"
    if fault is None and isinstance(obj, PlateCurved) and geom is not None:
        solid = with_cuts(solid, geom.bool_operations, backend)  # its body is made without them
        fault = _fault(backend, solid)
    if fault is not None:
        raise _NoValidSolid(fault)
    return solid


def _world_brep(obj: Any) -> str | None:
    """``obj``'s solid body as BREP text in world coordinates, or None when it has none.

    The body is serialised by the kernel that built it (a STEP/IFC reader may hand back an OCC
    body under the adacpp backend); BREP text is what both kernels read. Raises :class:`_NoValidSolid`
    when the body is no valid solid: a wrong one would be meshed and weighed without a word.
    """
    from ada.cad import active_backend, backend_for_body

    shape = obj.solid_occ()
    if shape is None:
        return None
    backend = backend_for_body(shape) or active_backend()
    if backend.solids(shape) or backend.shape_type(shape) == "solid":
        fault = _fault(backend, shape)
        if fault is not None:
            raise _NoValidSolid(fault)
    else:
        shape = _solid_of_shell(obj, shape, backend)
        if shape is None:
            return None
    matrix = obj.world_matrix()
    if matrix is not None:
        shape = backend.transform(shape, matrix, copy=True)
    return backend.serialize(shape)


#: A plate described by its outline must have the volume (relative) and the centre of mass (m) of its
#: solid, and lie inside its box (m).
_PLATE_VOLUME_RTOL = 2e-3
_PLATE_TOL = 1e-3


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


def _recognised_spec(name: str, brep: str, metadata: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """``("plate" | "solid", document)`` of a body that is geometry only (read from a STEP file): the plate its
    faces say it is, else its solid with the direction a constant profile runs along."""
    from ada.fem.hexpipe.extract.body import (
        NotRecognised,
        plate_of_solid,
        sweep_of_solid,
    )
    from ada.fem.hexpipe.geom.facade import Kernel

    kernel = Kernel()
    found = kernel.backend.solids(kernel.backend.deserialize_brep(brep))
    document = {"name": name, "brep": brep, "metadata": metadata}
    if len(found) != 1:
        return "solid", document
    try:
        return "plate", plate_of_solid(kernel, found[0], name, metadata)[0].to_dict()
    except NotRecognised as exc:
        swept = sweep_of_solid(kernel, found[0])
        document["metadata"] = {**metadata, "not_a_plate": str(exc)}
        return "solid", {**document, "sweep_dir": list(swept[0])} if swept else document


def _plain_solid(name: str, exc: Exception) -> str:
    """The warning, logged too, that the check of the body ``name`` failed and it is given as a plain solid."""
    warning = f"{name}: given as a plain solid, the plate check failed ({type(exc).__name__}: {exc})"
    logger.warning("partition: %s", warning, exc_info=exc)
    return warning


def specs_from_model(model: Any) -> tuple[dict[str, Any], list[str]]:
    """``({"plates": [...], "solids": [...]}, warnings)`` for every physical object of ``model``.

    One spec per object with a solid body: a PlateSpec for a flat plate, else a SolidSpec. A plate
    whose description does not reproduce its solid is given as the solid; a body that is geometry only (from a
    STEP file) is a plate when its faces say so. Each is named after its object (a repeated name gets ``#2``,
    ``#3``, ... since the partition keys bodies by name); its metadata keeps the object's own name, type and
    guid. Objects without a solid body (a mass point, a line or face body), or whose body is no valid solid, are
    named in the warnings. Raises :class:`SelectionExportError` when nothing has a solid body.
    """
    from ada import MassPoint, Shape
    from ada.api.shapes.proxies import ShapeProxy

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
        except _NoValidSolid as exc:
            warnings.append(f"{name}: no valid solid, {exc}; left out")
            logger.warning("partition: %s", warnings[-1])
            continue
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
        except Exception as exc:  # noqa: BLE001 - its solid is as good an answer as it was before
            warnings.append(_plain_solid(name, exc))
            plate = None
        if plate is not None:
            plates.append(plate)
            continue
        if type(obj) in (Shape, ShapeProxy):  # not a primitive, which says itself what it is
            try:
                kind, document = _recognised_spec(body, brep, metadata)
                (plates if kind == "plate" else solids).append(document)
                continue
            except Exception as exc:  # noqa: BLE001 - as above
                warnings.append(_plain_solid(name, exc))
        solids.append({"name": body, "brep": brep, "metadata": metadata})
    if not plates and not solids:
        detail = "; ".join(warnings[:5])
        raise SelectionExportError(
            "nothing in the selection has a solid body to partition" + (f" ({detail})" if detail else "")
        )
    return {"plates": plates, "solids": solids}, warnings
