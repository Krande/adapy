"""DEPRECATED location. Moved to ``ada.visit.mesh_utils``.

A visit-layer helper that happened to live under ``ada.occ``; it builds ObjectMesh from a
tessellation and never touched OCC directly.

Kept as a re-export so out-of-tree consumers that import the old path keep working while
``ada.occ`` is being wound down. New code should import from ``ada.visit.mesh_utils``; this shim goes when
the package does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.deprecation import lazy_reexport

if TYPE_CHECKING:  # tooling still sees the names; nothing is imported at run time
    from ada.visit.mesh_utils import occ_geom_to_poly_mesh  # noqa: F401

__all__ = [
    "occ_geom_to_poly_mesh",
]

# The first access of each name warns with the new path (``ada.deprecation.lazy_reexport``).
__getattr__, __dir__ = lazy_reexport(__name__, "ada.visit.mesh_utils", __all__)
