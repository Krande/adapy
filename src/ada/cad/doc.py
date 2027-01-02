"""Backend-neutral handle for OCAF/XCAF assembly *document* I/O.

Kept separate from :mod:`ada.cad` ``CadBackend`` on purpose. This surface —
``STEPCAFControl`` reader/writer (names/colors/layers), the multi-shape
``RWGltf_CafWriter`` and the XCAF document model — is OCAF-heavy and is **not**
portable to adacpp's wasm build, which has no OCAF. So it lives behind an
optional, capability-gated ``DocBackend`` rather than the always-present shape
algebra of ``CadBackend``.

Selection mirrors ``ada.cad.select_backend``: explicit ``prefer`` →
``ADAPY_DOC_BACKEND`` env → auto-detect. Today only the OCC/XCAF backend
exists; an adacpp-wasm runtime would supply a *degraded* backend that omits
the ``"xcaf_doc"`` capability and steers callers to the portable per-shape
``write_glb_bytes`` + client-side scene assembly path instead. Use
:func:`require_capability` to gate the OCAF-only operations explicitly.

See the internal design notes (Phase 6).
"""

from __future__ import annotations

import os
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from ada.cad.registry import (
    CAD_BACKEND_NAMES,
    PYTHONOCC_BACKEND_NAMES,
    cad_backend_from_env,
    unknown_cad_backend,
)

if TYPE_CHECKING:
    from ada.occ.doc_backend import (
        OccDocBackend,  # re-exported at runtime via __getattr__
    )
    from ada.occ.step.store import StepStore
    from ada.occ.step.writer import StepWriter

# Capability tokens (string-keyed so a backend can advertise a subset).
XCAF_DOC = "xcaf_doc"


@runtime_checkable
class DocBackend(Protocol):
    """Assembly document I/O contract. ``capabilities`` advertises which
    OCAF-dependent operations a concrete backend actually supports."""

    name: str
    capabilities: frozenset[str]

    def step_writer(self, schema: str | None = None) -> "StepWriter": ...
    def step_reader(self, filepath: Any, matrix: Any = None) -> "StepStore": ...
    def write_gltf(self, *args: Any, **kwargs: Any) -> Any: ...


class AdacppDocBackend:
    """OCAF/XCAF document I/O via adacpp's bundled (native) OCCT. Lets STEP
    export run with no pythonocc installed — the native adacpp build links the
    full OCCT, so OCAF names/colors are available (unlike the wasm build).

    The RWGltf XCAF writer is not routed here yet; callers needing it should use
    the portable per-shape ``CadBackend.write_glb_bytes`` path or the OCC doc
    backend."""

    name = "adacpp-xcaf"
    capabilities = frozenset({XCAF_DOC})

    def __init__(self) -> None:
        # Import adacpp.cad via adacpp_caps.require_adacpp so NoCadKernelError preserves the
        # real missing-package vs shared-library-load-failure distinction, then gate on xcaf_step_io.
        from ada.cad.adacpp_caps import adacpp_caps, require_adacpp
        from ada.cad.no_kernel import NoCadKernelError

        try:
            require_adacpp()
        except ImportError as e:
            raise NoCadKernelError.from_adacpp(e) from e
        if not adacpp_caps().xcaf_step_io:
            raise NoCadKernelError.from_adacpp(
                ImportError("adacpp build lacks cad.write_step / read_step_shapes (upgrade ada-cpp)")
            )

    def step_writer(self, schema: str | None = None) -> "StepWriter":
        from ada.cadit.step.write.adacpp_writer import AdacppStepWriter

        return AdacppStepWriter("AdaStep", schema=schema) if schema else AdacppStepWriter("AdaStep")

    def step_reader(self, filepath: Any, matrix: Any = None) -> "StepStore":
        from ada.cadit.step.read.adacpp_store import AdacppStepStore

        return AdacppStepStore(filepath, matrix=matrix)

    def write_gltf(self, *args: Any, **kwargs: Any) -> Any:
        raise NotImplementedError(
            "AdacppDocBackend.write_gltf: use the portable per-shape "
            "CadBackend.write_glb_bytes path under the adacpp backend."
        )


def select_doc_backend(prefer: str | None = None) -> DocBackend:
    """Pick a document backend. ``prefer`` overrides everything, then
    ``ADAPY_DOC_BACKEND``; otherwise align with the CAD backend choice
    (``ADAPY_CAD_BACKEND``) and fall back to whichever kernel is importable.

    An empty or white-space-only ``ADAPY_CAD_BACKEND`` is the same as not set, and an unknown
    name in it raises the same ValueError as ``select_backend``. It is not read when ``prefer``
    or ``ADAPY_DOC_BACKEND`` decides."""
    # OccDocBackend lives in ada.occ (the OCC backend's home); import lazily so
    # ada.cad.doc never pulls the OCC closure at module load.
    from ada.cad.no_kernel import NoCadKernelError
    from ada.occ.doc_backend import OccDocBackend

    choice = prefer or os.environ.get("ADAPY_DOC_BACKEND")
    if choice in ("adacpp", "adacpp-xcaf"):
        return AdacppDocBackend()
    if choice in ("occ", "pythonocc-core", "pythonocc-xcaf", "xcaf"):
        return OccDocBackend()
    if choice is not None:
        raise ValueError(f"Unknown ADAPY_DOC_BACKEND: {choice!r}")

    # No explicit doc backend: follow the CAD backend, in select_backend's order -- adacpp
    # first, pythonocc only when asked for or when adacpp is absent. With both kernels
    # installed, an OCC-first order here paired an adacpp CAD backend with an OCC document
    # backend, whose shapes the CAD backend cannot read.
    cad_choice = cad_backend_from_env()
    if cad_choice is not None and cad_choice not in CAD_BACKEND_NAMES:
        raise unknown_cad_backend("ADAPY_CAD_BACKEND", cad_choice)
    if cad_choice in PYTHONOCC_BACKEND_NAMES:
        order = (OccDocBackend, AdacppDocBackend)
    else:
        order = (AdacppDocBackend, OccDocBackend)

    no_kernel: ImportError | None = None
    for cls in order:
        try:
            return cls()
        except ImportError as e:
            if no_kernel is None or isinstance(e, NoCadKernelError):
                no_kernel = e  # adacpp's: pythonocc is not needed, so its absence explains nothing
    raise no_kernel


_ACTIVE_DOC_BACKEND: DocBackend | None = None


def active_doc_backend() -> DocBackend:
    """Return the process-wide document backend, selecting and memoizing one
    on first use. Override with ``ADAPY_DOC_BACKEND`` or
    :func:`reset_active_doc_backend`."""
    global _ACTIVE_DOC_BACKEND
    if _ACTIVE_DOC_BACKEND is None:
        _ACTIVE_DOC_BACKEND = select_doc_backend()
    return _ACTIVE_DOC_BACKEND


def reset_active_doc_backend() -> None:
    """Drop the memoized document backend (tests / runtime env switch)."""
    global _ACTIVE_DOC_BACKEND
    _ACTIVE_DOC_BACKEND = None


def require_capability(backend: DocBackend, capability: str) -> None:
    """Raise if ``backend`` does not advertise ``capability``. The explicit
    gate for OCAF-only operations — under a degraded (adacpp-wasm) backend the
    caller should fall back to the portable per-shape path instead."""
    if capability not in backend.capabilities:
        raise NotImplementedError(
            f"Document backend {backend.name!r} lacks the {capability!r} capability "
            "(OCAF/XCAF is unavailable here — use the portable per-shape path)."
        )


def __getattr__(name: str):
    # Back-compat: OccDocBackend moved to ada.occ.doc_backend. Re-export lazily
    # so ``from ada.cad.doc import OccDocBackend`` keeps working without
    # ada.cad.doc eagerly importing OCC (and avoids the circular import —
    # ada.occ.doc_backend imports ada.cad.doc for XCAF_DOC).
    if name == "OccDocBackend":
        from ada.occ.doc_backend import OccDocBackend

        return OccDocBackend
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "XCAF_DOC",
    "DocBackend",
    "OccDocBackend",
    "AdacppDocBackend",
    "active_doc_backend",
    "require_capability",
    "reset_active_doc_backend",
    "select_doc_backend",
]
