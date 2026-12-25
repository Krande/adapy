"""Process-global cache for OCC bodies derived from parametric
adapy objects.

The point of the cache is twofold:

* **Performance** — ``geom_to_occ_geom`` walks the parametric
  description through OCCT's builder API; repeating that on every
  ``solid_occ()`` call adds up fast when tessellator / IFC writer /
  clash checker all want the same body.
* **Serialisability** — adapy objects must stay picklable across
  process boundaries (multiprocessing fork in the audit worker,
  joblib, cache layers, plain ``copy.deepcopy``). Storing OCC
  bodies on the object itself breaks that. The cache lives here,
  keyed by ``obj.guid`` — the object carries only its parametric
  description and rebuilds the OCC body on demand in any process.

Two caches share the same machinery: one for solid bodies (most
shapes) and one for shell bodies (Plate / Beam where a thin-shell
representation is sometimes preferred).

Invalidation: keyed by ``guid`` which never changes for the life
of an object. The geometry setters of an object call its
``_geometry_changed()``, which drops its bodies here with
:func:`invalidate`. What a body is built from but the object shares
with others (the position of a node, the dimensions of a section)
changes without a setter of the object: ``_shared_inputs()`` lists
it, and a body built from other values is dropped when it is asked
for. The distances between two bodies are kept beside them and
dropped with either.

The body is built through the active CAD backend
(``ada.cad.active_backend().build(...)``) rather than calling the
OCC builders directly — this is the construction seam for the
backend abstraction. The returned handle is a ``TopoDS_Shape`` under
the (default) pythonocc backend. Cache keys are namespaced by backend
name so a mid-run backend switch can never mix handle types.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Dict

from ada.cad import active_backend

if TYPE_CHECKING:
    from collections.abc import Iterable

    from OCC.Core.TopoDS import TopoDS_Shape

    from ada.base.physical_objects import BackendGeom

# — module-level dicts so the objects stay alive —
occ_solid_cache: Dict[str, TopoDS_Shape] = {}
occ_shell_cache: Dict[str, TopoDS_Shape] = {}
# guid -> the object's ``_shared_inputs()`` when its bodies were built
_built_from: dict[str, tuple] = {}
# solid key -> {solid key: distance}, each pair under both of its keys
_distances: dict[str, dict[str, float]] = {}
# Every backend name a key was made with, so one object's keys are found without a scan of the caches
_backend_names: set[str] = set()


def _key(occ_object: "BackendGeom") -> str:
    name = active_backend().name
    _backend_names.add(name)
    return f"{name}:{occ_object.guid}"


def _current_key(occ_object: "BackendGeom") -> str:
    """The key of ``occ_object``, after dropping bodies built from shared inputs that have changed since."""
    guid = occ_object.guid
    inputs = occ_object._shared_inputs()
    if _built_from.get(guid, inputs) != inputs:
        invalidate(guid)
    _built_from[guid] = inputs
    return _key(occ_object)


def _store_solid(key: str, shape: TopoDS_Shape) -> TopoDS_Shape:
    _drop_distances(key)
    occ_solid_cache[key] = shape
    return shape


def _drop_distances(key: str) -> None:
    for other in _distances.pop(key, ()):
        if other != key:
            _distances[other].pop(key, None)


def get_solid_occ(occ_object: "BackendGeom") -> TopoDS_Shape:
    """Return (and cache) the OCC solid body for any parametric
    ``BackendGeom`` — ``solid_geom()`` is the contract this leans
    on. ``Plate``, ``Beam``, ``PrimBox``, ``PrimCyl``, ``PrimSphere``,
    ``PrimCone``, ``PrimExtrude``, ``PrimRevolve``, ``PrimSweep``,
    ``Wall``, ``Pipe*`` all implement it.
    """
    key = _current_key(occ_object)
    if key not in occ_solid_cache:
        _store_solid(key, active_backend().build(occ_object.solid_geom()))
    return occ_solid_cache[key]


def get_solid_distance(object1: "BackendGeom", object2: "BackendGeom") -> float:
    """Return (and cache) the smallest distance between the solid bodies of two objects, each in its own local
    system. The distance is kept as long as both bodies are."""
    solids = {_key(o): get_solid_occ(o) for o in (object1, object2)}
    key1, key2 = min(solids), max(solids)
    dist = _distances.get(key1, {}).get(key2)
    if dist is None:
        dist = active_backend().distance(solids[key1], solids[key2])
        _distances.setdefault(key1, {})[key2] = dist
        _distances.setdefault(key2, {})[key1] = dist
    return dist


def prebuild_solids(objects: "Iterable[BackendGeom]", threads: int = 0) -> "list[str | None]":
    """Build and cache the solid bodies of many objects in one go, so a later
    :func:`get_solid_occ` / ``obj.solid_occ()`` (and everything built on it: ``to_gltf``, the
    clash checks, the IFC/STEP writers) finds them already built.

    Faceted B-rep bodies (weld beads and other ``FacetedBrep`` shapes of plain polygons) are
    built together, in parallel on ``threads`` threads (0: every core) and outside the GIL, when
    the active backend is adacpp and its ada-cpp has ``solids_from_polygons_batch``; every other
    body is built one by one through the backend, exactly as :func:`get_solid_occ` would. Objects
    whose body is already cached are skipped.

    Returns one entry per object, in order: None where the body is cached (now or before), else
    the reason it could not be built -- nothing is cached for that object, and a later
    ``solid_occ()`` on it raises as it always did. Never raises for one object's failure.
    """
    from ada.cad import build_solids

    objects = list(objects)
    errors: list[str | None] = [None] * len(objects)
    todo: dict[str, list[int]] = {}  # cache key -> the objects sharing it (same guid)
    geometries = []
    for i, obj in enumerate(objects):
        key = _current_key(obj)
        if key in occ_solid_cache:
            continue
        if key in todo:
            todo[key].append(i)
            continue
        try:
            geometries.append(obj.solid_geom())
        except Exception as exc:  # noqa: BLE001 - reported per object, by design
            errors[i] = f"{type(exc).__name__}: {exc}"
            continue
        todo[key] = [i]
    if not geometries:
        return errors
    shapes, build_errors = build_solids(geometries, threads=threads)
    for (key, idx), shape, err in zip(todo.items(), shapes, build_errors):
        if shape is not None:
            _store_solid(key, shape)
        else:
            for i in idx:
                errors[i] = err
    return errors


def cached_solid_by_guid(guid: str) -> TopoDS_Shape:
    """Look up an already-built solid body by raw object ``guid`` for the
    active backend. Raises ``KeyError`` if it has not been built yet (call
    :func:`get_solid_occ` first). Keeps the backend-namespaced key format
    encapsulated for callers that only hold a guid."""
    return occ_solid_cache[f"{active_backend().name}:{guid}"]


def get_shell_occ(occ_object: "BackendGeom") -> TopoDS_Shape:
    """Same for shell geometry. Requires the object to implement
    ``shell_geom()`` — currently ``Plate``, ``Beam``, ``Pipe*``,
    ``Wall``."""
    key = _current_key(occ_object)
    if key not in occ_shell_cache:
        occ_shell_cache[key] = active_backend().build(occ_object.shell_geom())
    return occ_shell_cache[key]


def invalidate(guid: str) -> None:
    """Drop the cached solid + shell for one object across all backends, and
    the distances measured from the solid, to force a rebuild on the next
    ``solid_occ()`` / ``shell_occ()`` call. The geometry setters do this
    through ``_geometry_changed()``."""
    if _built_from.pop(guid, None) is None:
        return  # nothing was built for it
    for name in _backend_names:
        key = f"{name}:{guid}"
        occ_solid_cache.pop(key, None)
        occ_shell_cache.pop(key, None)
        _drop_distances(key)


def clear_all() -> None:
    """Drop the entire cache. Test isolation + long-running daemon
    pruning."""
    occ_solid_cache.clear()
    occ_shell_cache.clear()
    _built_from.clear()
    _distances.clear()
