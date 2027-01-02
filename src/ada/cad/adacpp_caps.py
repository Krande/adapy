"""Cached capability snapshot for the ``adacpp`` companion library.

This module is stdlib-only at import time: importing ``ada``, ``ada.cad`` or
``ada.cad.adacpp_caps`` never imports ``adacpp`` and succeeds in slim runtimes
where ``adacpp`` is not installed.

Callers across ``ada`` ask :func:`adacpp_caps` (or the small helpers here)
rather than probing ``adacpp`` directly with ``hasattr`` / ``getattr`` or
inspecting nanobind ``__doc__`` signatures. Capabilities are decided from:

- whether ``adacpp`` imports,
- its installed version from ``importlib.metadata`` (``ada-cpp``) compared
  against :data:`ADACPP_FLOOR` and post-floor feature thresholds,
- the build target (``"emscripten"`` vs ``"native"``), so wasm stubs such as
  ``glb_diff`` or native-only extensions such as ``_render`` are never mistaken
  for working implementations, and
- the small set of kernel-declared capability queries (IFC record levels,
  tessellation tracks, NGEOM mesh record tags).
"""

from __future__ import annotations

import importlib.metadata
import importlib.util
import itertools
import sys
from contextlib import contextmanager
from dataclasses import dataclass, replace
from types import MappingProxyType
from typing import Any, Iterator, Mapping

#: Minimum ``ada-cpp`` version whose baseline entry points and kwargs adapy assumes.
ADACPP_FLOOR: tuple[int, int, int] = (0, 44, 0)

#: First ``ada-cpp`` release whose native STEP reader converts ``CONVERSION_BASED_UNIT``
#: length units to metres itself.
_NATIVE_LENGTH_UNITS_MIN: tuple[int, int, int] = (0, 58, 5)

#: The writer-records version from which the native writer is the default IFC writer
#: (``to_ifc()`` with no ``writer``), or ``None`` for never. Level 3 (ada-cpp 0.53:
#: CSG primitives, mapped instances, face sets) is where the native writer covers
#: typed models cleanly, with ``backend.write_requirements`` and
#: ``plan.model.native_writer_gaps`` routing unsupported options and models to
#: ifcopenshell where installed.
WRITE_TYPED_MIN_WRITER_RECORDS: int | None = 3


def parse_version(raw: str) -> tuple[int, int, int] | None:
    """Parse the leading numeric components of a version string into ``(major, minor, patch)``.

    Returns ``None`` when ``raw`` has no leading integer component.
    """
    if not raw:
        return None
    parts: list[int] = []
    for piece in raw.strip().split(".")[:3]:
        digits = "".join(itertools.takewhile(str.isdigit, piece))
        if not digits:
            break
        parts.append(int(digits))
    if not parts:
        return None
    while len(parts) < 3:
        parts.append(0)
    return (parts[0], parts[1], parts[2])


def adacpp_spec_available() -> bool:
    """True when ``adacpp`` is findable on ``sys.path``, without importing it."""
    try:
        return importlib.util.find_spec("adacpp") is not None
    except (ImportError, ValueError):
        return False


def require_adacpp() -> Any:
    """Import ``adacpp.cad`` or raise the original ``ImportError`` (preserving missing vs load failure)."""
    from adacpp import cad

    return cad


def _current_target() -> str:
    return "emscripten" if sys.platform == "emscripten" else "native"


def _resolve_version(adacpp_mod: Any) -> tuple[str, tuple[int, int, int] | None]:
    """Read the installed ``ada-cpp`` version via distribution metadata, falling back to ``__version__``."""
    try:
        raw = str(importlib.metadata.version("ada-cpp")).strip()
        if raw:
            return raw, parse_version(raw)
    except importlib.metadata.PackageNotFoundError:
        pass
    except Exception:  # noqa: BLE001 - corrupt metadata must not break capability probing
        pass

    mod_ver = getattr(adacpp_mod, "__version__", None)
    if isinstance(mod_ver, str) and mod_ver.strip():
        raw = mod_ver.strip()
        return raw, parse_version(raw)

    return "unknown", None


@dataclass(frozen=True)
class AdacppCaps:
    """Immutable capability snapshot of the installed ``adacpp`` extension."""

    installed: bool = False
    version: str = "unknown"
    version_tuple: tuple[int, int, int] | None = None
    target: str = "native"
    meets_floor: bool = False

    # Floor capabilities (present in ada-cpp >= 0.44.0 on all targets)
    step_ngeom_stream: bool = False
    ifc_ngeom_stream: bool = False
    ifc_member_scan: bool = False
    stream_step_to_glb: bool = False
    stream_step_to_glb_pipeline: bool = False
    stream_step_to_glb_face_regions: bool = False
    stream_step_to_glb_model_scale: bool = False
    stream_ifc_to_glb: bool = False
    stream_ifc_to_glb_pipeline: bool = False
    stream_ifc_to_glb_face_regions: bool = False
    stream_ifc_to_glb_include_guids: bool = False
    stream_step_to_mesh: bool = False
    stream_step_to_mesh_model_scale: bool = False
    stream_step_to_ifc: bool = False
    stream_step_to_step: bool = False
    stream_ifc_to_step: bool = False
    stream_ngeom_to_step: bool = False
    stream_ngeom_to_ifc: bool = False
    stream_ngeom_to_glb: bool = False
    stream_ngeom_to_mesh: bool = False
    ngeom_to_ifc_body_spf: bool = False
    step_parity: bool = False
    find_beam_joints: bool = False
    build_extruded_section: bool = False
    xcaf_step_io: bool = False
    find_glb_contacts: bool = False
    glb_members: bool = False
    find_convex_contacts: bool = False
    fea_sin: bool = False

    # Target-gated capabilities (native only; absent or stubbed on emscripten/wasm)
    glb_diff: bool = False
    offscreen_render: bool = False

    # Post-floor versioned and kernel-declared capabilities
    conversion_based_step_length_units: bool = False
    member_records_version: int = 0
    writer_records_version: int = 0
    ifc_to_glb_report: bool = False
    mesh_record_tags: frozenset[int] = frozenset()
    tess_tracks: tuple[Mapping[str, Any], ...] = ()


def _probe_int(cad: Any, name: str) -> int:
    fn = getattr(cad, name, None)
    if fn is None:
        return 0
    try:
        return int(fn())
    except Exception:  # noqa: BLE001
        return 0


def _probe_tracks(cad: Any) -> tuple[Mapping[str, Any], ...]:
    decl = getattr(cad, "tess_tracks", None)
    if decl is None:
        return ()
    try:
        return tuple(MappingProxyType(dict(t)) for t in decl())
    except Exception:  # noqa: BLE001
        return ()


def _probe_mesh_record_tags(cad: Any) -> frozenset[int]:
    fn = getattr(cad, "ngeom_mesh_record_tags", None)
    if fn is None:
        return frozenset()
    try:
        return frozenset(int(t) for t in fn())
    except Exception:  # noqa: BLE001
        return frozenset()


def _probe_offscreen_render(is_wasm: bool) -> bool:
    if is_wasm:
        return False
    try:
        from adacpp import _render  # noqa: F401
    except Exception:  # noqa: BLE001
        return False
    return True


def _build_caps() -> AdacppCaps:
    target = _current_target()
    is_wasm = target == "emscripten"

    if "adacpp" not in sys.modules and not adacpp_spec_available():
        return AdacppCaps(installed=False, target=target)

    try:
        import adacpp
    except Exception:  # noqa: BLE001 - absent or broken adacpp => unavailable snapshot
        return AdacppCaps(installed=False, target=target)

    ver_str, ver_tuple = _resolve_version(adacpp)
    # A source/dev build without distribution metadata (ver_tuple is None) is trusted to meet
    # the floor and version gates; an explicit installed version below the floor is gated off.
    meets_floor = ver_tuple is None or ver_tuple >= ADACPP_FLOOR
    if not meets_floor:
        return AdacppCaps(
            installed=True,
            version=ver_str,
            version_tuple=ver_tuple,
            target=target,
            meets_floor=False,
        )

    cad = getattr(adacpp, "cad", None)
    has_cad = cad is not None
    has_fea = getattr(adacpp, "fea", None) is not None
    conversion_units = has_cad and (ver_tuple is None or ver_tuple >= _NATIVE_LENGTH_UNITS_MIN)

    return AdacppCaps(
        installed=True,
        version=ver_str,
        version_tuple=ver_tuple,
        target=target,
        meets_floor=True,
        # Floor capabilities (guaranteed on ada-cpp >= 0.44.0 when cad/fea submodules are present)
        step_ngeom_stream=has_cad,
        ifc_ngeom_stream=has_cad,
        ifc_member_scan=has_cad,
        stream_step_to_glb=has_cad,
        stream_step_to_glb_pipeline=has_cad,
        stream_step_to_glb_face_regions=has_cad,
        stream_step_to_glb_model_scale=has_cad,
        stream_ifc_to_glb=has_cad,
        stream_ifc_to_glb_pipeline=has_cad,
        stream_ifc_to_glb_face_regions=has_cad,
        stream_ifc_to_glb_include_guids=has_cad,
        stream_step_to_mesh=has_cad,
        stream_step_to_mesh_model_scale=has_cad,
        stream_step_to_ifc=has_cad,
        stream_step_to_step=has_cad,
        stream_ifc_to_step=has_cad,
        stream_ngeom_to_step=has_cad,
        stream_ngeom_to_ifc=has_cad,
        stream_ngeom_to_glb=has_cad,
        stream_ngeom_to_mesh=has_cad,
        ngeom_to_ifc_body_spf=has_cad,
        step_parity=has_cad,
        find_beam_joints=has_cad,
        build_extruded_section=has_cad,
        xcaf_step_io=has_cad,
        # Clash flags follow has_cad so probing caps does not eagerly import numpy via adacpp.clash
        find_glb_contacts=has_cad,
        glb_members=has_cad,
        find_convex_contacts=has_cad,
        fea_sin=has_fea,
        # Target-gated capabilities
        glb_diff=has_cad and not is_wasm,
        offscreen_render=_probe_offscreen_render(is_wasm),
        # Post-floor versioned and kernel-declared capabilities
        conversion_based_step_length_units=conversion_units,
        member_records_version=_probe_int(cad, "ifc_member_records_version") if has_cad else 0,
        writer_records_version=_probe_int(cad, "ifc_writer_records_version") if has_cad else 0,
        ifc_to_glb_report=has_cad and hasattr(cad, "last_stream_ifc_to_glb_report"),
        mesh_record_tags=_probe_mesh_record_tags(cad) if has_cad else frozenset(),
        tess_tracks=_probe_tracks(cad) if has_cad else (),
    )


_CACHED_CAPS: AdacppCaps | None = None
_OVERRIDE_STACK: list[AdacppCaps] = []


def adacpp_caps() -> AdacppCaps:
    """Return the cached :class:`AdacppCaps` snapshot (or the active test override)."""
    if _OVERRIDE_STACK:
        return _OVERRIDE_STACK[-1]
    global _CACHED_CAPS
    if _CACHED_CAPS is None:
        _CACHED_CAPS = _build_caps()
    return _CACHED_CAPS


def reset_adacpp_caps() -> None:
    """Clear the cached :class:`AdacppCaps` snapshot so the next call rebuilds it."""
    global _CACHED_CAPS
    _CACHED_CAPS = None


@contextmanager
def override_adacpp_caps(**overrides: Any) -> Iterator[AdacppCaps]:
    """Temporarily replace one or more fields of :func:`adacpp_caps` (for testing fallbacks)."""
    patched = replace(adacpp_caps(), **overrides)
    _OVERRIDE_STACK.append(patched)
    try:
        yield patched
    finally:
        _OVERRIDE_STACK.pop()


def tess_tracks() -> tuple[dict[str, Any], ...]:
    """Fresh copies of the tessellation-track declarations reported by ``adacpp.cad.tess_tracks()``."""
    return tuple(dict(t) for t in adacpp_caps().tess_tracks)


def member_records_version() -> int:
    """The member-description version the installed adacpp IFC writer reads (0: proxies only)."""
    return adacpp_caps().member_records_version


def writer_records_version() -> int:
    """The generic product / ``model=`` version the installed adacpp IFC writer reads (0: none)."""
    return adacpp_caps().writer_records_version


def native_writes_typed() -> bool:
    """Whether the native writer is complete enough to be the default IFC writer."""
    need = WRITE_TYPED_MIN_WRITER_RECORDS
    return need is not None and writer_records_version() >= need


__all__ = [
    "ADACPP_FLOOR",
    "WRITE_TYPED_MIN_WRITER_RECORDS",
    "AdacppCaps",
    "adacpp_caps",
    "adacpp_spec_available",
    "member_records_version",
    "native_writes_typed",
    "override_adacpp_caps",
    "parse_version",
    "require_adacpp",
    "reset_adacpp_caps",
    "tess_tracks",
    "writer_records_version",
]
