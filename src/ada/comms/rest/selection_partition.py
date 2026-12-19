"""A selection of a loaded model as the bodies of a FEM > Partition run.

The selection is assembled exactly as a several-element export assembles it
(``selection_export.group_selection_model``): a file core reads or a provider's published node,
re-read and found again by the names the viewer's tree showed. Every physical object in it with a
solid body becomes one :class:`ada.fem.hexpipe.models.SolidSpec` -- its B-rep as BREP text, in
world coordinates, named after the object -- so the partition's bodies carry the scene's names.

Leaf module on purpose: no FastAPI, so the worker, the queue-less local transport and the tests
all call the same function.
"""

from __future__ import annotations

from typing import Any

from .selection_export import SelectionExportError

__all__ = ["SPECS_PREFIX", "solid_specs_from_model", "specs_key_for"]

#: Where a selection's specs document is kept, beside (not inside) the run it feeds: a run
#: folder holds only ``partition_feed.RUN_FILES``.
SPECS_PREFIX = "_derived/fem_partition_specs"


def specs_key_for(run_id: str) -> str:
    return f"{SPECS_PREFIX}/{run_id}.specs.json"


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


def solid_specs_from_model(model: Any) -> tuple[dict[str, Any], list[str]]:
    """``({"plates": [], "solids": [...]}, warnings)`` for every physical object of ``model``.

    One SolidSpec per object with a solid body, named after it (a repeated name gets ``#2``,
    ``#3``, ... since the partition keys bodies by name); its metadata keeps the object's own
    name, type and guid. Objects without a solid body (a mass point, a line or face body) are
    named in the warnings. Raises :class:`SelectionExportError` when nothing has a solid body.
    """
    from ada import MassPoint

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
        solids.append({"name": body, "brep": brep, "metadata": metadata})
    if not solids:
        detail = "; ".join(warnings[:5])
        raise SelectionExportError(
            "nothing in the selection has a solid body to partition" + (f" ({detail})" if detail else "")
        )
    return {"plates": [], "solids": solids}, warnings
