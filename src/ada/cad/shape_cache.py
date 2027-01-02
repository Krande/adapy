"""Process-global cache for CAD bodies derived from parametric adapy objects.

The point of the cache is twofold:

* **Performance** — building a body through the active CAD backend walks the
  parametric description through the kernel's builder API; repeating that on
  every ``solid_occ()`` call adds up fast when tessellator / IFC writer /
  clash checker all want the same body.
* **Serialisability** — adapy objects must stay picklable across process
  boundaries (multiprocessing, joblib, cache layers, plain ``copy.deepcopy``).
  Storing kernel handles on the object itself breaks that. The cache lives
  here, tied to each live Python object by identity (never by ``guid`` alone)
  and cleaned up via a weak reference callback when the object is
  garbage-collected — the object carries only its parametric description and
  rebuilds the body on demand in any process, while two distinct objects that
  share a GlobalId (such as two revisions of one IFC file, or a copy and its
  original) never alias each other's cached bodies.

Two caches share the same machinery: one for solid bodies (most shapes) and
one for shell bodies (Plate / Beam where a thin-shell representation is
sometimes preferred).

Invalidation: each live object receives a unique monotonic token held beside a
``weakref.ref`` to the object, indexed by ``id(obj)`` with identity check
(``ref() is obj``) and by ``guid`` for :func:`invalidate`. The geometry
setters of an object call its ``_geometry_changed()``, which drops its bodies
here with :func:`invalidate`. What a body is built from but the object shares
with others (the position of a node, the dimensions of a section) changes
without a setter of the object: ``_shared_inputs()`` lists it, and a body
built from other values is dropped when it is asked for. The distances between
two bodies are kept beside them and dropped with either. When an object is
garbage-collected, its solid, shell, shared-inputs snapshot and distances are
evicted automatically so no body outlives its model.

The body is built through the active CAD backend
(``ada.cad.active_backend().build(...)``) rather than calling the OCC builders
directly — this is the construction seam for the backend abstraction. Cache
keys are namespaced by backend name so a mid-run backend switch can never mix
handle types.
"""

from __future__ import annotations

import itertools
import sys
import weakref
from typing import TYPE_CHECKING, Dict

from ada.cad import active_backend

if TYPE_CHECKING:
    from collections.abc import Iterable

    from OCC.Core.TopoDS import TopoDS_Shape

    from ada.base.physical_objects import BackendGeom

_CacheKey = tuple[str, int]

_next_token = itertools.count(1).__next__
_is_finalizing = sys.is_finalizing


class _EvictOnGC:
    """Weakref callback that drops every cache entry belonging to a collected object."""

    __slots__ = ("oid", "token", "guid")

    def __init__(self, oid: int, token: int, guid: str) -> None:
        self.oid = oid
        self.token = token
        self.guid = guid

    def __call__(self, ref: weakref.ref) -> None:
        if _is_finalizing is None or _is_finalizing() or _live_objects is None or _evict_token is None:
            return
        entry = _live_objects.get(self.oid)
        if entry is not None and entry[0] is ref:
            _live_objects.pop(self.oid, None)
        _evict_token(self.token, self.guid)


# — module-level dicts so cached bodies stay alive while their object does —
occ_solid_cache: Dict[_CacheKey, TopoDS_Shape] = {}
occ_shell_cache: Dict[_CacheKey, TopoDS_Shape] = {}
# token -> the object's ``_shared_inputs()`` when its bodies were built
_built_from: dict[int, tuple] = {}
# solid key -> {solid key: distance}, each pair under both of its keys
_distances: dict[_CacheKey, dict[_CacheKey, float]] = {}
# Every backend name a key was made with, so one object's keys are found without a scan of the caches
_backend_names: set[str] = set()
# id(obj) -> (weakref to obj, GC evictor holding oid/token/guid)
_live_objects: dict[int, tuple[weakref.ref, _EvictOnGC]] = {}
# guid -> tokens of live cached objects currently carrying that guid (for invalidate(guid))
_guid_tokens: dict[str, set[int]] = {}
# token -> id(obj), so invalidate(guid) drops the corresponding _live_objects entry without a scan
_token_to_oid: dict[int, int] = {}


def _drop_distances(key: _CacheKey) -> None:
    for other in _distances.pop(key, ()):
        if other != key:
            peers = _distances.get(other)
            if peers is not None:
                peers.pop(key, None)
                if not peers:
                    _distances.pop(other, None)


def _drop_bodies(token: int) -> None:
    for name in tuple(_backend_names):
        key = (name, token)
        occ_solid_cache.pop(key, None)
        occ_shell_cache.pop(key, None)
        _drop_distances(key)


def _evict_token(token: int, guid: str) -> None:
    _token_to_oid.pop(token, None)
    tokens = _guid_tokens.get(guid)
    if tokens is not None:
        tokens.discard(token)
        if not tokens:
            _guid_tokens.pop(guid, None)
    _built_from.pop(token, None)
    _drop_bodies(token)


def _rebind_guid(evictor: _EvictOnGC, new_guid: str) -> None:
    old_tokens = _guid_tokens.get(evictor.guid)
    if old_tokens is not None:
        old_tokens.discard(evictor.token)
        if not old_tokens:
            _guid_tokens.pop(evictor.guid, None)
    evictor.guid = new_guid
    tokens = _guid_tokens.get(new_guid)
    if tokens is None:
        _guid_tokens[new_guid] = {evictor.token}
    else:
        tokens.add(evictor.token)


def rebind_guid(occ_object: "BackendGeom", new_guid: str) -> None:
    """Update the GUID index for a live cached object after its ``guid`` changes. No-op if not tracked."""
    entry = _live_objects.get(id(occ_object))
    if entry is not None and entry[0]() is occ_object and entry[1].guid != new_guid:
        _rebind_guid(entry[1], new_guid)


def _ensure_token(occ_object: "BackendGeom") -> int:
    oid = id(occ_object)
    entry = _live_objects.get(oid)
    if entry is not None:
        ref, evictor = entry
        if ref() is occ_object:
            guid = occ_object.guid
            if evictor.guid != guid:
                _rebind_guid(evictor, guid)
            return evictor.token
        _live_objects.pop(oid, None)
        _evict_token(evictor.token, evictor.guid)
    token = _next_token()
    guid = occ_object.guid
    evictor = _EvictOnGC(oid, token, guid)
    _live_objects[oid] = (weakref.ref(occ_object, evictor), evictor)
    _token_to_oid[token] = oid
    tokens = _guid_tokens.get(guid)
    if tokens is None:
        _guid_tokens[guid] = {token}
    else:
        tokens.add(token)
    return token


def _key(occ_object: "BackendGeom") -> _CacheKey:
    name = active_backend().name
    _backend_names.add(name)
    entry = _live_objects.get(id(occ_object))
    if entry is not None and entry[0]() is occ_object:
        return (name, entry[1].token)
    return (name, 0)


def _current_key(occ_object: "BackendGeom") -> _CacheKey:
    """The key of ``occ_object``, after dropping bodies built from shared inputs that have changed since."""
    token = _ensure_token(occ_object)
    inputs = occ_object._shared_inputs()
    if _built_from.get(token, inputs) != inputs:
        _drop_bodies(token)
    _built_from[token] = inputs
    name = active_backend().name
    _backend_names.add(name)
    return (name, token)


def _store_solid(key: _CacheKey, shape: TopoDS_Shape) -> TopoDS_Shape:
    _drop_distances(key)
    occ_solid_cache[key] = shape
    return shape


def _get_solid_with_key(occ_object: "BackendGeom") -> tuple[_CacheKey, TopoDS_Shape]:
    key = _current_key(occ_object)
    shape = occ_solid_cache.get(key)
    if shape is None:
        shape = _store_solid(key, active_backend().build(occ_object.solid_geom()))
    return key, shape


def get_solid_occ(occ_object: "BackendGeom") -> TopoDS_Shape:
    """Return (and cache) the OCC solid body for any parametric
    ``BackendGeom`` — ``solid_geom()`` is the contract this leans
    on. ``Plate``, ``Beam``, ``PrimBox``, ``PrimCyl``, ``PrimSphere``,
    ``PrimCone``, ``PrimExtrude``, ``PrimRevolve``, ``PrimSweep``,
    ``Wall``, ``Pipe*`` all implement it.
    """
    return _get_solid_with_key(occ_object)[1]


def get_solid_distance(object1: "BackendGeom", object2: "BackendGeom") -> float:
    """Return (and cache) the smallest distance between the solid bodies of two objects, each in its own local
    system. The distance is kept as long as both bodies are."""
    key1, solid1 = _get_solid_with_key(object1)
    key2, solid2 = _get_solid_with_key(object2)
    if key1 > key2:
        key1, key2 = key2, key1
        solid1, solid2 = solid2, solid1
    dist = _distances.get(key1, {}).get(key2)
    if dist is None:
        dist = active_backend().distance(solid1, solid2)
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
    todo: dict[_CacheKey, list[int]] = {}  # cache key -> indices of the same object in ``objects``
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
    active backend. Raises ``KeyError`` if no live object with that ``guid``
    has a cached solid, or if more than one live object shares ``guid`` and
    has a cached solid (call :func:`get_solid_occ` with the object instead)."""
    name = active_backend().name
    tokens = _guid_tokens.get(guid)
    if not tokens:
        raise KeyError(guid)
    matches = [occ_solid_cache[(name, token)] for token in tuple(tokens) if (name, token) in occ_solid_cache]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise KeyError(guid)
    raise KeyError(f"ambiguous guid {guid!r}: {len(matches)} live objects cached")


def get_shell_occ(occ_object: "BackendGeom") -> TopoDS_Shape:
    """Same for shell geometry. Requires the object to implement
    ``shell_geom()`` — currently ``Plate``, ``Beam``, ``Pipe*``,
    ``Wall``."""
    key = _current_key(occ_object)
    shape = occ_shell_cache.get(key)
    if shape is None:
        shape = occ_shell_cache[key] = active_backend().build(occ_object.shell_geom())
    return shape


def invalidate(guid: str | "BackendGeom") -> None:
    """Drop the cached solid + shell across all backends, and the distances
    measured from the solid, to force a rebuild on the next ``solid_occ()`` /
    ``shell_occ()`` call.

    Accepts either a ``str`` GUID (evicting every live object carrying that
    GUID, for backward compatibility with callers that only hold a GUID) or a
    specific :class:`BackendGeom` instance (evicting only that object).
    """
    if isinstance(guid, str):
        tokens = _guid_tokens.pop(guid, None)
        if not tokens:
            return
        for token in tuple(tokens):
            oid = _token_to_oid.pop(token, None)
            if oid is not None:
                entry = _live_objects.get(oid)
                if entry is not None and entry[1].token == token:
                    _live_objects.pop(oid, None)
            _built_from.pop(token, None)
            _drop_bodies(token)
        return

    oid = id(guid)
    entry = _live_objects.get(oid)
    if entry is not None and entry[0]() is guid:
        _live_objects.pop(oid, None)
        _evict_token(entry[1].token, entry[1].guid)


def clear_all() -> None:
    """Drop the entire cache. Test isolation + long-running daemon
    pruning."""
    occ_solid_cache.clear()
    occ_shell_cache.clear()
    _built_from.clear()
    _distances.clear()
    _live_objects.clear()
    _guid_tokens.clear()
    _token_to_oid.clear()
