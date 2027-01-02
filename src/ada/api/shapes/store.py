"""Buffer-backed storage for imported shape geometry.

A large STEP/IFC import materialised as ``ada.geom`` object trees costs ~100x its
compact serialized form in resident memory (millions of small dataclass instances,
each with a ``__dict__``). ``ShapeStore`` keeps each solid as one compact blob and
hydrates the ``ada.geom.Geometry`` tree only when a consumer actually asks for it,
mirroring the FEM array-substrate design (``ada.api.mesh.store.MeshArrays``): flat
shared storage + transient proxies (``ada.api.shapes.proxies.ShapeProxy``), with a
``WeakValueDictionary`` cache so repeated access within a live scope is free and
memory returns to the blob floor when hydrated trees are dropped.

Two blob kinds:

- ``"ngeom"`` — an NGEOM buffer as produced by the adacpp native readers
  (``StepNgeomStream``). Retained exactly as it arrives (no ``bytes()`` round-trip,
  no arena append — the buffer crossing the C++ boundary is the stored object, so
  the transfer stays zero-copy). These blobs double as the tessellation/export
  fast path: adacpp consumes them directly, skipping hydrate + re-serialize.
- ``"pickle"`` — Python-built ``ada.geom`` geometry (the IFC reader, API shapes).
  The NGEOM solid encoders lower parametric solids (Box -> extruded rectangle,
  parametric profiles -> arbitrary outlines), so round-tripping Python-built
  geometry through NGEOM would be lossy; pickle keeps profiles, placements and
  ``bool_operations`` exact at a comparable byte size.

The small per-shape metadata that must stay eagerly queryable (id, color, instance
transforms/paths) lives in ``ShapeRecord`` next to the blob, not inside it — the
same split the native stream readers already make (``StepRootMeta``).

A record can carry a pending uniform ``scale`` (a length-unit change on an NGEOM
shape, e.g. a millimetre STEP file read into a metre model): the blob stays as read
and the scale is applied when the shape hydrates, so a unit change costs no decode.
A scaled record hands out no raw blob -- its consumers take ``solid_geom()`` instead.
"""

from __future__ import annotations

import pickle
import weakref
import zlib
from collections import OrderedDict
from dataclasses import dataclass
from typing import TYPE_CHECKING

from ada.geom.booleans import BooleanOperation, BoolOpEnum
from ada.geom.core import Geometry

if TYPE_CHECKING:
    import numpy as np

    from ada.visit.colors import Color

_NGEOM_MAGIC = b"ADANGEOM"


@dataclass(slots=True)
class ShapeRecord:
    """Eager per-shape metadata — one small record per stored solid."""

    gid: str
    kind: str  # "ngeom" | "pickle"
    color: Color | None = None
    transforms: list[np.ndarray] | None = None
    instance_paths: list[tuple] | None = None
    compressed: bool = False
    # The stored geometry is a bare curve (SAT wire body / open wireframe round-
    # tripped through IFC) — consumers render it as line geometry. Recorded at
    # store time so the tessellator's curve sniff never has to hydrate.
    curve: bool = False
    # Uniform scale applied at hydration (NGEOM kind only): the stored buffer is in
    # the source unit, the hydrated geometry and ``transforms`` are in the target one.
    scale: float = 1.0
    # NGEOM kind only: the number of faces of each faceted solid, where the face set in the buffer is that of several.
    # The shape hydrates to the first of them, united with the others.
    solids: tuple[int, ...] | None = None


def _scaled_transforms(transforms: list[np.ndarray] | None, factor: float) -> list[np.ndarray] | None:
    """Each instance transform ``M`` as ``S @ M @ S^-1``, for a shape scaled by ``factor`` about its local origin."""
    if not transforms or factor == 1.0:
        return transforms
    import numpy as np

    s, s_inv = np.diag([factor, factor, factor, 1.0]), np.diag([1 / factor, 1 / factor, 1 / factor, 1.0])
    return [s @ np.asarray(m, dtype=float) @ s_inv for m in transforms]


def _scaled(geometry, factor: float):
    if factor == 1.0:
        return geometry
    from ada.geom.scaling import scale_item

    return scale_item(geometry, factor)


class ShapeStore:
    """Holds many shapes' geometry as compact blobs; hydrates on demand.

    One store per import (``from_step``/``from_ifc`` call). Proxies keep a strong
    reference to the store, so a surviving proxy keeps the (compact) blobs alive;
    hydrated ``Geometry`` trees are only weakly cached and are reclaimed by the GC
    as soon as no consumer holds them.
    """

    __slots__ = ("_blobs", "_records", "_geom_cache", "_geom_lru", "hydration_cache_size", "compress", "__weakref__")

    def __init__(self, compress: bool = False, hydration_cache_size: int = 16):
        self._blobs: list[object] = []
        self._records: list[ShapeRecord] = []
        # Mirrors MeshArrays._proxy_cache: same live object for repeated access,
        # GC'd when the last outside reference drops.
        self._geom_cache: weakref.WeakValueDictionary[int, Geometry] = weakref.WeakValueDictionary()
        # Small strong LRU on top of the weak cache. Consumers touch ``.geom``
        # several times in one call (``solid_geom()`` alone reads it 3-5x) and each
        # temporary dies between property evaluations, so a purely weak cache
        # re-decodes the blob per access (~40% slower conversions on the audit).
        # A bounded strong window keeps the hot shape alive without giving up the
        # hydrate-all-then-drop memory floor (N x ~0.3 MB, evicted FIFO).
        self._geom_lru: OrderedDict[int, Geometry] = OrderedDict()
        self.hydration_cache_size = hydration_cache_size
        self.compress = compress

    def __len__(self) -> int:
        return len(self._records)

    # --- ingest -------------------------------------------------------------------------

    def add_blob(
        self,
        blob,
        *,
        gid: str,
        color: Color | None = None,
        transforms: list[np.ndarray] | None = None,
        instance_paths: list[tuple] | None = None,
        scale: float = 1.0,
        solids: tuple[int, ...] | None = None,
    ) -> int:
        """Retain an NGEOM buffer (bytes/memoryview/uint8 ndarray) as-arrived.

        The buffer object itself is stored — no copy — unless ``compress`` is on
        (compression inherently copies; that is the flag's accepted trade-off).

        ``scale`` takes the buffer's length unit to the model's. ``transforms`` are in the
        buffer's unit too, and scaled with it, as :meth:`add_scaled` does for a stored shape.

        ``solids``: the number of faces of each faceted solid whose faces the one face set in the buffer has.
        """
        head = bytes(memoryview(blob)[:8])
        if head != _NGEOM_MAGIC:
            raise ValueError(f"not an NGEOM buffer (magic={head!r}) for {gid!r}")
        compressed = False
        if self.compress:
            blob = zlib.compress(bytes(blob), 1)
            compressed = True
        self._blobs.append(blob)
        self._records.append(
            ShapeRecord(
                gid=gid,
                kind="ngeom",
                color=color,
                transforms=_scaled_transforms(transforms, scale),
                instance_paths=instance_paths,
                compressed=compressed,
                scale=float(scale),
                solids=solids,
            )
        )
        return len(self._records) - 1

    def add_geometry(self, geometry: Geometry) -> int:
        """Store a Python-built ``Geometry`` losslessly (pickle kind) and drop the tree.

        The wrapper's metadata moves to the record; the pickled payload is the inner
        geometry + ``bool_operations`` (which pickle round-trips exactly, including
        half-space operands and parametric profiles the NGEOM codec would lower).
        """
        from ada.geom.curves import CURVE_GEOM_TUPLE

        payload = pickle.dumps((geometry.geometry, geometry.bool_operations), protocol=pickle.HIGHEST_PROTOCOL)
        compressed = False
        if self.compress:
            payload = zlib.compress(payload, 1)
            compressed = True
        self._blobs.append(payload)
        self._records.append(
            ShapeRecord(
                gid=str(geometry.id),
                kind="pickle",
                color=geometry.color,
                transforms=geometry.transforms,
                instance_paths=geometry.instance_paths,
                compressed=compressed,
                curve=isinstance(geometry.geometry, CURVE_GEOM_TUPLE),
            )
        )
        return len(self._records) - 1

    def add_scaled(self, index: int, factor: float) -> int:
        """A new entry: shape ``index`` uniformly scaled by ``factor`` about its local
        origin, without decoding it. Shares the stored buffer (no copy); the record's
        instance ``transforms`` ``M`` become ``S @ M @ S^-1`` now (matching
        :func:`ada.geom.scaling.scale_geometry`) and the geometry is scaled when it
        hydrates. NGEOM kind only -- a pickle record is scaled by re-storing its tree."""
        rec = self._records[index]
        if rec.kind != "ngeom":
            raise ValueError(f"add_scaled: only NGEOM records scale lazily (got {rec.kind!r} for {rec.gid!r})")
        factor = float(factor)
        self._blobs.append(self._blobs[index])
        self._records.append(
            ShapeRecord(
                gid=rec.gid,
                kind=rec.kind,
                color=rec.color,
                transforms=_scaled_transforms(rec.transforms, factor),
                instance_paths=rec.instance_paths,
                compressed=rec.compressed,
                curve=rec.curve,
                scale=getattr(rec, "scale", 1.0) * factor,
                solids=getattr(rec, "solids", None),
            )
        )
        return len(self._records) - 1

    # --- access -------------------------------------------------------------------------

    def record(self, index: int) -> ShapeRecord:
        return self._records[index]

    def ngeom_blob(self, index: int):
        """The raw NGEOM buffer for adacpp fast-path consumers (tessellation, stream
        export) — no hydration. ``None`` for pickle-kind records (those consumers
        hydrate via :meth:`geometry` and serialize with booleans on the fly), and for
        a record with a pending ``scale`` (the buffer is in the source unit) or whose
        one face set is hydrated as several solids."""
        rec = self._records[index]
        if rec.kind != "ngeom" or getattr(rec, "scale", 1.0) != 1.0:
            return None
        if getattr(rec, "solids", None) and self.geometry(index).bool_operations:
            return None
        return self._raw_ngeom(index)

    def drawn_blob(self, index: int):
        """The NGEOM buffer a mesh of the shape is made from: :meth:`ngeom_blob`, or, where the one face set in the
        buffer is that of several solids that share no space, that face set, in the unit of the model. Its mesh is that
        of the solids, which a CAD backend need not build for it. Not for a writer of solids: it states none apart."""
        rec = self._records[index]
        if solids := getattr(rec, "solids", None):
            from ada.cadit.ngeom.faceted import drawn_buffer

            blob = drawn_buffer(self._raw_ngeom(index), solids, rec.scale)
            if blob is not None:
                return blob
        return self.ngeom_blob(index)

    def _raw_ngeom(self, index: int):
        """The stored NGEOM buffer as read (decompressed), ignoring any pending scale."""
        rec = self._records[index]
        blob = self._blobs[index]
        if rec.compressed:
            return zlib.decompress(blob)
        return blob

    def geometry(self, index: int) -> Geometry:
        """Hydrate the full ``ada.geom.Geometry`` for one shape (weakref-cached, with
        a small strong LRU window for back-to-back access)."""
        geom = self._geom_cache.get(index)
        if geom is not None:
            self._lru_touch(index, geom)
            return geom
        rec = self._records[index]
        bool_ops: list[BooleanOperation] = []
        scale = getattr(rec, "scale", 1.0)
        if solids := self._several_solids(index):
            inner, *others = (_scaled(solid, scale) for solid in solids)
            bool_ops = [BooleanOperation(Geometry(rec.gid, solid), BoolOpEnum.UNION) for solid in others]
        elif rec.kind == "ngeom":
            from ada.cadit.ngeom.deserialize import (
                deserialize_geometries,
                promote_closed_shell,
            )

            roots = deserialize_geometries(self._raw_ngeom(index))
            if not roots:
                raise ValueError(f"NGEOM blob for {rec.gid!r} decoded to zero roots")
            # NGEOM doesn't record shell closedness; restore ClosedShell for manifold
            # B-rep roots so hydration matches the Python stream reader's form.
            inner = _scaled(promote_closed_shell(roots[0][1]), scale)
        else:
            payload = self._blobs[index]
            if rec.compressed:
                payload = zlib.decompress(payload)
            inner, bool_ops = pickle.loads(payload)
        hydrated = Geometry(
            id=rec.gid,
            geometry=inner,
            color=rec.color,
            bool_operations=list(bool_ops),
            transforms=rec.transforms,
            instance_paths=rec.instance_paths,
        )
        self._geom_cache[index] = hydrated
        self._lru_touch(index, hydrated)
        return hydrated

    def _several_solids(self, index: int) -> list | None:
        """The solids a buffer of one face set is of, or None where it is of one body, or theirs do not close"""
        faces_of_each = getattr(self._records[index], "solids", None)
        if not faces_of_each:
            return None
        from ada.cadit.ngeom.faceted import faceted_solids

        return faceted_solids(self._raw_ngeom(index), faces_of_each)

    def _lru_touch(self, index: int, geom: Geometry) -> None:
        cap = self.hydration_cache_size
        if cap <= 0:
            return
        lru = self._geom_lru
        lru[index] = geom
        lru.move_to_end(index)
        while len(lru) > cap:
            lru.popitem(last=False)

    # --- diagnostics / pickling -----------------------------------------------------------

    @property
    def nbytes(self) -> int:
        """Total stored blob bytes (as-held, i.e. compressed size when compressed)."""
        return sum(memoryview(b).nbytes for b in self._blobs)

    def __getstate__(self):
        # Buffer views (e.g. capsule-backed ndarrays from adacpp) coerce to bytes —
        # the one accepted pickle-time copy. The hydration caches never travel.
        return {
            "blobs": [b if isinstance(b, bytes) else bytes(b) for b in self._blobs],
            "records": self._records,
            "compress": self.compress,
            "hydration_cache_size": self.hydration_cache_size,
        }

    def __setstate__(self, state):
        self._blobs = state["blobs"]
        self._records = state["records"]
        self.compress = state["compress"]
        self.hydration_cache_size = state.get("hydration_cache_size", 16)
        self._geom_cache = weakref.WeakValueDictionary()
        self._geom_lru = OrderedDict()
