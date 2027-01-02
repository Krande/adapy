"""Lazy shape proxies over a :class:`~ada.api.shapes.store.ShapeStore`.

``ShapeProxy`` subclasses ``Shape`` so every ``isinstance`` check, container and
export path keeps working, but it does not hold an ``ada.geom`` tree: ``.geom``
hydrates from the store's compact blob on access (weakref-cached there), so a
7k-solid import costs blobs + small records instead of millions of resident
dataclass instances. Unlike the FEM ``NodeProxy`` (millions of rows, base init
skipped), shape counts are ~10k per model, so the proxy runs the normal
``Shape.__init__`` and keeps material/placement/guid/pickle behaviour intact.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from ada.api.primitives.base import Shape
from ada.base.units import Units

if TYPE_CHECKING:
    from ada.geom.core import Geometry
    from ada.visit.tessellate import BatchTessellator

    from .store import ShapeStore


class ShapeProxy(Shape):
    def __init__(self, name, store: ShapeStore, index: int, **shape_kwargs):
        super().__init__(name, geom=None, **shape_kwargs)
        self._shape_store = store
        self._store_index = int(index)
        self._pinned_geom = None

    @property
    def geom(self) -> Geometry:
        """The hydrated geometry. Transient unless pinned: edits to the returned tree
        are lost when the GC reclaims it — call :meth:`pin` (or assign ``.geom``)
        before mutating."""
        if self._pinned_geom is not None:
            return self._pinned_geom
        return self._shape_store.geometry(self._store_index)

    @geom.setter
    def geom(self, value: Geometry):
        # Pin, never re-serialize: the NGEOM encoder silently skips unsupported
        # kinds, so writing back into the store could lose geometry.
        self._pinned_geom = value

    def pin(self) -> Geometry:
        """Hydrate and hold a strong reference so subsequent mutation sticks."""
        if self._pinned_geom is None:
            self._pinned_geom = self._shape_store.geometry(self._store_index)
        return self._pinned_geom

    def ngeom_blob(self):
        """The stored NGEOM buffer, for consumers that feed adacpp directly
        (tessellation, stream export) without hydrating. ``None`` when the shape
        was stored from Python-built geometry (pickle kind) or carries a pending unit
        scale (the buffer is in the source unit; ``solid_geom()`` is scaled)."""
        return self._shape_store.ngeom_blob(self._store_index)

    def drawn_blob(self):
        """The NGEOM buffer to draw the shape from (:meth:`ShapeStore.drawn_blob`), also where :meth:`ngeom_blob` has
        none as the solids in it must be told apart. ``None`` where the shape itself has to be built."""
        if (self._pinned_geom is not None or self.booleans) and self._shape_store.record(self._store_index).solids:
            return self.ngeom_blob()
        return self._shape_store.drawn_blob(self._store_index)

    def drawn_by(self, tessellator: BatchTessellator) -> BatchTessellator:
        """The tessellator that makes the mesh of :meth:`drawn_blob`. A face set of several solids goes to the stream
        kernel also where no pipeline is selected, as ``tessellate_geom`` has it for the faces of any B-rep: a CAD
        backend takes far longer for a face of many corners."""
        from ada.cad import active_backend

        settings = tessellator.settings
        solids = self._shape_store.record(self._store_index).solids
        if settings.pipeline or not solids or active_backend().name != "adacpp":
            return tessellator
        return replace(tessellator, settings=settings.replace(pipeline="libtess2"))

    def is_bare_curve(self) -> bool:
        """The stored geometry is a bare curve (wire body) — render as line geometry.
        Answered from the record, no hydration."""
        return self._shape_store.record(self._store_index).curve

    @property
    def units(self):
        return self._units

    @units.setter
    def units(self, value):
        # Mirrors Shape.units but treats the proxy as always-having-geometry: the
        # base setter keys on ``self._geom is not None``, which is always False here.
        if isinstance(value, str):
            value = Units.from_str(value)
        if value != self._units:
            if self.metadata.get("ifc_source") is True:
                raise NotImplementedError()

            from ada.geom.scaling import scale_geometry

            scale_factor = Units.get_scale_factor(self._units, value)
            self.placement = self.placement.with_scaled_origin(scale_factor)
            if self._pinned_geom is None and self._shape_store.record(self._store_index).kind == "ngeom":
                # An NGEOM shape rescales lazily: a new entry sharing the buffer, scaled at
                # hydration -- no decode now (a millimetre STEP read into a metre model
                # rescales every solid on import).
                self._store_index = self._shape_store.add_scaled(self._store_index, scale_factor)
                self._convert_booleans(value)
                self._bbox = None
                self._units = value
                return
            scaled = scale_geometry(self.geom, scale_factor)
            # The store keeps the scaled tree as a new lossless (pickle-kind) entry and
            # this proxy moves to it: no NGEOM re-encode (which can lower geometry), and
            # another proxy still pointing at the old entry -- a copy -- is unaffected.
            # The new entry has no NGEOM buffer, so blob consumers fall back to
            # solid_geom() and see the scaled body.
            self._store_index = self._shape_store.add_geometry(scaled)
            if self._pinned_geom is not None:
                self._pinned_geom = scaled
            self._convert_booleans(value)
            self._bbox = None
            self._units = value

    def __repr__(self):
        return f'{self.__class__.__name__}("{self.name}", store_index={self._store_index})'
