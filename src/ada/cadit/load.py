"""Read any supported source file into an ada Assembly, chosen by extension.

:func:`load_source` is the one "read this file" function for every caller that turns a stored
source into a model: the worker's converters and jobs, the local server, the clash code, and the
browser (Pyodide) conversion dispatcher (:mod:`ada.cadit.wasm_convert`) and core jobs. The
browser and the worker used to carry their own copies, and those drifted: they read STEP with
different readers, which showed up as different meshes for the same file.

What it decides, and nothing more:

* the reader per extension (IFC, STEP, Genie XML/GNX, Sesam/Abaqus decks, ACIS SAT);
* the STEP reader for this runtime (:func:`ada.cadit.step.read.runtime.runtime_step_reader`:
  ``"kernel_free"`` under Pyodide, the configured default elsewhere), unless the caller names one;
* the members-only IFC read for callers that work on structural members;
* the content-hashed parse cache (``ADA_ASSEMBLY_CACHE``), so a source exported to several targets
  is parsed once.

What a caller then does with the model (rebuilding concept objects from a FEM mesh, the writer it
picks) stays with the caller.

Light at import: stdlib only; the readers load when a file is read.
"""

from __future__ import annotations

import os
import pathlib
import tempfile
from typing import TYPE_CHECKING

# Re-exported: the formats live in ada.core so the REST API can use them without the CAD package.
from ada.core.source_formats import (  # noqa: F401
    ACIS_SOURCE_EXTS,
    FEM_DECK_SOURCE_EXTS,
    GENIE_SOURCE_EXTS,
    IFC_SOURCE_EXTS,
    SOURCE_EXTS,
    STEP_SOURCE_EXTS,
    UnsupportedFormat,
)

if TYPE_CHECKING:
    from ada import Assembly


_FALSE = frozenset({"0", "false", "no", "off"})

#: A Sesam results file, read by the input deck Sestra keeps in it.
RESULTS_DECK_EXT = ".sin"

# Bumped when the pickled Assembly schema changes incompatibly, so stale cache entries from
# older code are ignored rather than mis-loaded.
ASSEMBLY_CACHE_VERSION = "2"  # 2: ConceptFEM carries equipment


def normalize_ext(ext: str | None, path: str | os.PathLike | None = None) -> str:
    """``".stp"`` from ``"STP"``, ``"stp"`` or ``".stp"``; the path's suffix when ``ext`` is empty."""
    ext = (ext or "").strip().lower()
    if not ext and path is not None:
        ext = pathlib.Path(path).suffix.lower()
    if ext and not ext.startswith("."):
        ext = "." + ext
    return ext


def assembly_cache_path(src_path: pathlib.Path, ext: str, variant: str = "") -> pathlib.Path | None:
    """Local pickle-cache path for a parsed source, keyed by content hash, or None when the cache
    is disabled (``ADA_ASSEMBLY_CACHE`` unset/falsy). Same content, same key, so every export
    target of one audit source reuses the first parse instead of re-reading the file.
    ``variant`` keys a read that differs from the default one (the members-only IFC read, a
    non-default STEP reader)."""
    if (os.environ.get("ADA_ASSEMBLY_CACHE") or "").strip().lower() in _FALSE | {""}:
        return None
    import hashlib

    h = hashlib.sha1(usedforsecurity=False)  # noqa: S324 - cache key, not security
    h.update(ASSEMBLY_CACHE_VERSION.encode())
    h.update(ext.encode())
    h.update(variant.encode())
    with open(src_path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    cache_dir = pathlib.Path(os.environ.get("ADA_ASSEMBLY_CACHE_DIR") or (tempfile.gettempdir() + "/ada_asm_cache"))
    return cache_dir / f"{h.hexdigest()}.pkl"


def load_source(
    path: str | os.PathLike,
    ext: str | None = None,
    *,
    members: bool = False,
    step_reader: str | None = None,
) -> "Assembly":
    """The source at ``path`` as an ada Assembly.

    ``ext``: the source's extension (``".stp"``, ``"STP"`` and ``"stp"`` all work); defaults to the
    path's suffix, for callers whose file on disk has lost it.

    ``members``: the caller works on the structural members only (clash detail, contacts, a member
    rebuild), so an IFC is read by the native reader where it rebuilds every member, with
    ifcopenshell as the fallback (``ada.cadit.ifc.backend.read_ifc_members_model``). No effect on
    other formats.

    ``step_reader``: the STEP reader (``ada.from_step``'s ``reader``). Default: the runtime's
    (``"kernel_free"`` under Pyodide, else the configured ``CadConfig.step_reader``).

    A Sesam results file (``.sin``) is read by the input deck Sestra keeps in it, as a ``.fem`` is.
    It isn't in ``SOURCE_EXTS``: it is a results source, which the callers offer for other targets.

    Raises :class:`UnsupportedFormat` for an extension it has no reader for.
    """
    import ada
    from ada.cadit.step.read.runtime import runtime_step_reader
    from ada.config import logger

    src_path = pathlib.Path(path)
    ext = normalize_ext(ext, src_path)
    if ext not in SOURCE_EXTS and ext != RESULTS_DECK_EXT:
        raise UnsupportedFormat(f"ada path does not handle {ext!r}")

    members_read = members and ext in IFC_SOURCE_EXTS
    if ext in STEP_SOURCE_EXTS and step_reader is None:
        step_reader = runtime_step_reader()
    if members_read:
        variant = "ifc-members"
    elif ext in STEP_SOURCE_EXTS and step_reader:
        variant = f"step-{step_reader}"
    else:
        variant = ""

    # Reuse a previously-parsed Assembly (read-once-export-many). Each hit returns a fresh deep copy
    # via from_pickle, so per-target mutation never cross-contaminates.
    cache_path = assembly_cache_path(src_path, ext, variant)
    if cache_path is not None and cache_path.exists():
        try:
            return ada.from_pickle(cache_path)
        except Exception as exc:  # noqa: BLE001 - corrupt / version-mismatched cache -> re-parse
            logger.debug("assembly cache miss (unreadable %s): %s", cache_path, exc)

    if members_read:
        from ada.cadit.ifc.backend import read_ifc_members_model

        model = read_ifc_members_model(src_path)
    elif ext in IFC_SOURCE_EXTS:
        model = ada.from_ifc(src_path)
    elif ext in STEP_SOURCE_EXTS:
        model = ada.from_step(src_path, reader=step_reader)
    elif ext in GENIE_SOURCE_EXTS:
        model = ada.from_genie_xml(src_path)
    elif ext in FEM_DECK_SOURCE_EXTS:
        model = ada.from_fem(src_path)
    elif ext == RESULTS_DECK_EXT:
        # The format by name: the file on disk may have lost its suffix.
        model = ada.from_fem(src_path, "sesam")
    else:  # ACIS_SOURCE_EXTS
        model = ada.from_acis(src_path)

    if cache_path is not None:
        lost = model.shapes_losing_geometry_on_pickle() if hasattr(model, "shapes_losing_geometry_on_pickle") else []
        if lost:
            # A cached copy would hand back empty shapes on the next load: read the source again instead.
            logger.debug("assembly not cached (%s): %d shape(s) would lose their geometry", cache_path, len(lost))
            cache_path = None
    if cache_path is not None:
        try:
            model.to_pickle(cache_path)
        except Exception as exc:  # noqa: BLE001 - caching is best-effort; never fail the read
            logger.debug("assembly cache store failed (%s): %s", cache_path, exc)
    return model
