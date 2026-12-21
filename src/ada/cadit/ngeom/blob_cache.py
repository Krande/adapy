"""Encoded NGEOM blobs of plain beams and flat plates, kept between exports.

:func:`ada.cadit.ngeom.export.collect_ngeom_records` runs ``solid_geom()`` and encodes every object
on every export. For the bulk of a frame model -- straight beams of a parametric section and
polygonal plates -- the blob is a function of a small set of values, so it is kept here under a key
made of every one of them and handed back while they are all unchanged.

Cached: an exact :class:`ada.Beam` (no subclass) with no booleans and a section whose outline is
built from its dimensions (not POLY), and an exact :class:`ada.Plate` with no booleans whose outline
is only line segments (no arcs, no fillet radii); in both cases only while the object's absolute
placement does not rotate (a beam's curve offsets are resolved in its absolute axes). Anything else
is encoded as before.

The key holds everything ``solid_geom()`` and the encoder read for those objects:

* both: the object's name (the blob's root id), the encoder's ``mesh_kinds`` flag and the
  rounding of new points and directions (``Point.precision``, ``Direction.precision``);
* a beam: its node points, ``xvec``/``yvec``/``up``, ``e1``/``e2``, ``justification``,
  ``metadata["aligned_curve_offset_alignment"]``, ``Config().geom_beam_no_offset_reference``, and
  its section's type, name, units and dimensions (``h``, ``w_top``, ``w_btn``, ``t_w``, ``t_ftop``,
  ``t_fbtn``, ``r``, ``r_inner``, ``wt``), plus ``properties.Cgz`` for an angle or a T (the
  centroid shift) and ``properties.Ax`` for a GENERAL section (its equivalent circle);
* a plate: its outline's built 2D segments (which carry the points and the build tolerance), the
  outline's ``origin``/``normal``/``xdir``, the thickness ``t`` and
  ``Config().geom_thickness_anchor``.

Numbers are keyed by their exact bytes, so ``-0.0`` and ``0.0`` (which encode differently) do not
share an entry. The cache is bounded by the total size of the cached blobs (least recently used
first out), is thread-safe, and is switched on and sized by ``Config().cad_ngeom_blob_cache`` and
``Config().cad_ngeom_blob_cache_mb``. :func:`clear_ngeom_blob_cache` empties it.
"""

from __future__ import annotations

import threading
from collections import OrderedDict
from typing import Any

import numpy as np


def default_cache_mb() -> float:
    """The default byte cap in MB (``Config().cad_ngeom_blob_cache_mb``): 256, 32 in a browser."""
    from ada.config import _default_ngeom_blob_cache_mb

    return _default_ngeom_blob_cache_mb()


class NgeomBlobCache:
    """``key -> (blob, kind name)``, least recently used first out once the blobs exceed ``max_bytes``."""

    def __init__(self, max_bytes: int) -> None:
        self._entries: OrderedDict[Any, tuple[bytes, str]] = OrderedDict()
        self._lock = threading.Lock()
        self._bytes = 0
        self._max_bytes = int(max_bytes)
        self.hits = 0
        self.misses = 0

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    @max_bytes.setter
    def max_bytes(self, value: int) -> None:
        with self._lock:
            self._max_bytes = int(value)
            self._evict()

    @property
    def nbytes(self) -> int:
        return self._bytes

    def __len__(self) -> int:
        return len(self._entries)

    def __contains__(self, key) -> bool:
        return key in self._entries

    def get(self, key) -> tuple[bytes, str] | None:
        with self._lock:
            hit = self._entries.get(key)
            if hit is None:
                self.misses += 1
                return None
            self._entries.move_to_end(key)
            self.hits += 1
            return hit

    def put(self, key, blob: bytes, kind: str) -> None:
        size = len(blob)
        with self._lock:
            old = self._entries.pop(key, None)
            if old is not None:
                self._bytes -= len(old[0])
            if size > self._max_bytes:
                return
            self._entries[key] = (blob, kind)
            self._bytes += size
            self._evict()

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()
            self._bytes = 0
            self.hits = 0
            self.misses = 0

    def _evict(self) -> None:
        while self._bytes > self._max_bytes and self._entries:
            _, (blob, _) = self._entries.popitem(last=False)
            self._bytes -= len(blob)


_CACHE = NgeomBlobCache(int(default_cache_mb() * 1024 * 1024))


def ngeom_blob_cache() -> NgeomBlobCache | None:
    """The process' blob cache, sized from ``Config()``; None when ``Config().cad_ngeom_blob_cache`` is off."""
    from ada.config import Config

    cfg = Config()
    if not getattr(cfg, "cad_ngeom_blob_cache", True):
        return None
    mb = getattr(cfg, "cad_ngeom_blob_cache_mb", None)
    max_bytes = int(float(default_cache_mb() if mb is None else mb) * 1024 * 1024)
    if max_bytes != _CACHE.max_bytes:
        _CACHE.max_bytes = max_bytes
    return _CACHE


def clear_ngeom_blob_cache() -> None:
    """Empty the blob cache (memory only: a changed input never meets a stale entry)."""
    _CACHE.clear()


# --- keys ---------------------------------------------------------------------------------------


def _num(v) -> tuple | None:
    """A number, vector or point by its exact bytes (and shape), None for None."""
    if v is None:
        return None
    arr = np.asarray(v, dtype=float)
    return arr.shape, arr.tobytes()


def _hashable(v):
    try:
        hash(v)
    except TypeError:
        return repr(v)
    return v


def walk_context(mesh_kinds: bool) -> tuple:
    """The global inputs of every key in one walk, read once."""
    from ada.api.beams.justification import beam_no_offset_reference
    from ada.config import Config
    from ada.geom.direction import Direction
    from ada.geom.points import Point

    return (
        bool(mesh_kinds),
        Point.precision,
        Direction.precision,
        beam_no_offset_reference(),
        _hashable(getattr(Config(), "geom_thickness_anchor", None)),
    )


def _unrotated(obj) -> bool:
    from ada.api.beams.justification import _pure_translation

    placement = getattr(obj, "placement", None)
    if placement is None:
        return True
    return _pure_translation(placement.get_absolute_placement(include_rotations=True)) is not None


_SECTION_DIMS = ("h", "w_top", "w_btn", "t_w", "t_ftop", "t_fbtn", "r", "r_inner", "wt")


def _section_key(sec) -> tuple | None:
    from ada.sections.categories import BaseTypes

    t = sec.type
    if t not in _CACHED_SECTION_TYPES:
        return None
    extra = None
    if t in (BaseTypes.ANGULAR, BaseTypes.TPROFILE):
        extra = _num(getattr(sec.properties, "Cgz", None))
    elif t == BaseTypes.GENERAL:
        extra = _num(getattr(sec.properties, "Ax", None))
    return (t, str(sec.name), _hashable(sec.units), *(_num(getattr(sec, k, None)) for k in _SECTION_DIMS), extra)


def _cached_section_types() -> frozenset:
    from ada.sections.categories import BaseTypes

    return frozenset(
        {
            BaseTypes.IPROFILE,
            BaseTypes.TPROFILE,
            BaseTypes.ANGULAR,
            BaseTypes.BOX,
            BaseTypes.FLATBAR,
            BaseTypes.CHANNEL,
            BaseTypes.TUBULAR,
            BaseTypes.CIRCULAR,
            BaseTypes.GENERAL,
        }
    )


_CACHED_SECTION_TYPES = _cached_section_types()


def _beam_key(bm, context: tuple, memo: dict | None) -> tuple | None:
    if bm.booleans or not _unrotated(bm):
        return None
    section = bm.section
    if memo is None:
        sec = _section_key(section)
    else:
        hit = memo.get(id(section))
        if hit is None or hit[0] is not section:
            hit = memo[id(section)] = (section, _section_key(section))
        sec = hit[1]
    if sec is None:
        return None
    md = getattr(bm, "metadata", None) or {}
    return (
        "beam",
        str(bm.name),
        context,
        _num(bm.n1.p),
        _num(bm.n2.p),
        _num(bm.xvec),
        _num(bm.yvec),
        _num(bm.up),
        _num(bm.e1),
        _num(bm.e2),
        _hashable(bm.justification),
        _hashable(md.get("aligned_curve_offset_alignment")),
        sec,
    )


def _plate_key(pl, context: tuple) -> tuple | None:
    from ada.api.curves import LineSegment

    if pl.booleans or not _unrotated(pl):
        return None
    poly = pl.poly
    segments = poly.segments
    if not segments or any(type(s) is not LineSegment for s in segments):
        return None
    if any((getattr(poly, "_radiis", None) or {}).values()):
        return None  # a corner with a fillet radius
    outline = b"".join(np.asarray([s.p1, s.p2], dtype=float).tobytes() for s in segments)
    return (
        "plate",
        str(pl.name),
        context,
        len(segments),
        outline,
        _num(poly.origin),
        _num(poly.normal),
        _num(poly.xdir),
        _num(pl.t),
    )


def blob_key(obj, context: tuple, memo: dict | None = None) -> tuple | None:
    """The cache key of ``obj``'s blob in a walk with ``context`` (:func:`walk_context`), or None
    when ``obj`` is not of a kind the cache keeps. ``memo``: a dict local to one walk, in which a
    section's part of the key is made once for all the beams that share it."""
    from ada import Beam, Plate

    try:
        if type(obj) is Beam:
            return _beam_key(obj, context, memo)
        if type(obj) is Plate:
            return _plate_key(obj, context)
    except Exception:  # noqa: BLE001 - a key that cannot be made: encode as before
        return None
    return None
