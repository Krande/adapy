"""DEPRECATED location. Moved to ``ada.core.clash_distance``.

The distance itself comes from ``active_backend().distance()``; only the module's location
tied it to OCC. It sits beside ada.core.clash_check, which was already its only in-tree caller.

Kept as a re-export so out-of-tree consumers that import the old path keep working while
``ada.occ`` is being wound down. New code should import from ``ada.core.clash_distance``; this shim goes when
the package does.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ada.deprecation import lazy_reexport

if TYPE_CHECKING:  # tooling still sees the names; nothing is imported at run time
    from ada.core.clash_distance import plates_min_distance  # noqa: F401

__all__ = [
    "plates_min_distance",
]

# The first access of each name warns with the new path (``ada.deprecation.lazy_reexport``).
__getattr__, __dir__ = lazy_reexport(__name__, "ada.core.clash_distance", __all__)
