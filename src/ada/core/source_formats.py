"""The source formats :func:`ada.cadit.load.load_source` reads, and the error for one it does not.

Stdlib only, and apart from the loader itself, so the REST API (which ships without the CAD stack)
can check a source's extension and catch :class:`UnsupportedFormat` without importing
``ada.cadit``.
"""

from __future__ import annotations


class UnsupportedFormat(ValueError):
    """A source (or conversion) this library has no reader or route for."""


IFC_SOURCE_EXTS: frozenset[str] = frozenset({".ifc"})
STEP_SOURCE_EXTS: frozenset[str] = frozenset({".step", ".stp"})
#: The Genie sources: a concept XML, or the same XML zipped into a workspace with its ACIS body.
GENIE_SOURCE_EXTS: frozenset[str] = frozenset({".xml", ".gnx"})
FEM_DECK_SOURCE_EXTS: frozenset[str] = frozenset({".inp", ".fem"})
ACIS_SOURCE_EXTS: frozenset[str] = frozenset({".sat", ".acis"})
#: Every extension the loader reads.
SOURCE_EXTS: frozenset[str] = (
    IFC_SOURCE_EXTS | STEP_SOURCE_EXTS | GENIE_SOURCE_EXTS | FEM_DECK_SOURCE_EXTS | ACIS_SOURCE_EXTS
)
