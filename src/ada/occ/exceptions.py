"""DEPRECATED location. Moved to ``ada.cad.exceptions``.

These exception types describe a failure to BUILD geometry, which is a CAD-backend concern
rather than an OCC one -- the adacpp backend raises them too. They carry OCC in their names for
back-compat; renaming is a separate decision.

Kept as a re-export so out-of-tree consumers that import the old path keep working while
``ada.occ`` is being wound down. New code should import from ``ada.cad.exceptions``; this shim will go
when the package does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.deprecation import lazy_reexport

if TYPE_CHECKING:  # tooling still sees the names; nothing is imported at run time
    from ada.cad.exceptions import (  # noqa: F401
        UnableToCreateCurveOCCGeom,
        UnableToCreateSolidOCCGeom,
        UnableToCreateSurfaceOCCGeom,
        UnableToCreateTesselationFromSolidOCCGeom,
    )

__all__ = [
    "UnableToCreateCurveOCCGeom",
    "UnableToCreateSolidOCCGeom",
    "UnableToCreateSurfaceOCCGeom",
    "UnableToCreateTesselationFromSolidOCCGeom",
]

# The first access of each name warns with the new path (``ada.deprecation.lazy_reexport``).
__getattr__, __dir__ = lazy_reexport(__name__, "ada.cad.exceptions", __all__)
