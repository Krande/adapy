"""Fully-native STEP->GLB via adacpp (the ``adacpp-native`` viewer pipeline).

Unlike the default ``libtess2`` pipeline (Python streaming reader + a multiprocess worker pool that
tessellates through adacpp), this calls a single adacpp C++ entry point that does EVERYTHING natively
and in-process: a Part-21 reader (offset index + per-statement pread, bounded memory) -> per-solid
resolve -> libtess2 tessellation across a C++ thread pool -> a merge-by-colour GLB writer with on-disk
spill. No Python reader, no pickle, no worker pool, no GIL.

On the large reference assembly (778 MB, 7291 solids, 26 M tris) this is ~2.9x faster than the Python 6-worker path at
~20% lower peak memory, in one process. It honours the same ``ADA_STREAM_TESS_DEFLECTION`` /
``ADA_STREAM_TESS_ANGULAR`` env as the streaming path so deflection options carry over.

The native GLB carries the full viewer picking contract: merge-by-colour materials + per-material
``draw_ranges_node<matidx>`` and a per-instance, product-named ``id_hierarchy`` in
``scenes[0].extras``, plus an ``ADA_EXT_data`` extension. Each placement is individually pickable and
the assembly tree is reconstructed from the reader's instance paths — validated 1:1 with the Python
streaming path on the large reference assembly (same products, placements, triangle counts, names, and full tree).
"""

from __future__ import annotations

import functools
import itertools
import pathlib
from typing import TYPE_CHECKING

from ada.cad.registry import (
    native_track_selection_available as _native_track_selection_available,
)
from ada.config import logger

if TYPE_CHECKING:
    from ada.cad.tess_settings import TessSettings

# The track the native binding runs when ``pipeline`` is left unset — adacpp's own default
# ("" parses to libtess2). Named here only so the capability probe and the refusal below agree on
# which single track an older, pipeline-less build can still be trusted to deliver.
_NATIVE_DEFAULT_TRACK = "libtess2"


# The first adacpp whose native STEP reader resolves a CONVERSION_BASED_UNIT length unit itself
# (adacpp#113): from here on the kernel is the one source of truth for the file's length unit.
_NATIVE_LENGTH_UNITS_MIN = (0, 58, 5)


class NativeStepUnitUnsupported(RuntimeError):
    """The file has a unit adacpp's native STEP reader does not take right: a length unit that this build does not
    convert to metres, or more than one unit for plane angles."""


class NativeStepKnotsUnsupported(RuntimeError):
    """The file has B-splines whose knots are implied by their type, which adacpp's native STEP reader misreads."""


def _refuse_misread(step_path) -> None:
    """adacpp's STEP reader takes BEZIER_, UNIFORM_ and QUASI_UNIFORM_ curves and surfaces without an error, but
    makes the edges straight and the surfaces planes. It reads every plane angle in one unit, where each
    representation has its own, and makes a cone of another angle. Refuse such a file before the native writer
    starts, so that the callers' fallbacks (the pure-Python reader) convert it."""
    from ada.cadit.step.write._solid_source import (
        file_census,
        implied_knots_in,
        misread_by_native,
    )

    census = file_census(step_path)
    if entity := implied_knots_in(census):
        raise NativeStepKnotsUnsupported(
            f"{pathlib.Path(step_path).name}: has B-splines whose knots are implied ({entity}); adacpp's native STEP "
            "reader would write straight edges and planes for them, and report nothing as left out"
        )
    if misread := misread_by_native(census):
        raise NativeStepUnitUnsupported(
            f"{pathlib.Path(step_path).name}: has {misread}; adacpp's native STEP reader takes one for the whole file"
        )


@functools.lru_cache(maxsize=1)
def _native_resolves_conversion_based_units() -> bool:
    """True when the installed adacpp converts every declared length unit to metres itself.

    adapy's own environments (pixi.toml) and the browser's wasm base image both pin ada-cpp
    >= 0.58.5, so there this is always True and nothing is pre-scanned. It stays a check, not an
    assumption, because adapy can still be installed next to an older ada-cpp (its packages do not
    pin a kernel floor), and that kernel would silently write an inch file 25.4x too small. A
    version that cannot be read (a source build without package metadata) is trusted."""
    from importlib.metadata import PackageNotFoundError, version

    try:
        raw = version("ada-cpp")
    except PackageNotFoundError:
        return True
    parts = []
    for piece in raw.split(".")[:3]:
        digits = "".join(itertools.takewhile(str.isdigit, piece))
        if not digits:
            break
        parts.append(int(digits))
    if not parts:
        return True
    return tuple(parts) >= _NATIVE_LENGTH_UNITS_MIN


def _refuse_conversion_based_length_unit(step_path) -> None:
    """Before adacpp 0.58.5 the native STEP->GLB scaled by the file's SI length unit only: a
    ``CONVERSION_BASED_UNIT`` length (inch, foot, a named millimetre defined through a
    ``LENGTH_MEASURE_WITH_UNIT``) was ignored or mis-read, so the GLB came out in the wrong
    size (glTF is metres). With such a kernel, refuse the file so the callers' fallbacks (the
    streaming pipeline, the OCAF reader) convert it. With 0.58.5 or later this does nothing."""
    if _native_resolves_conversion_based_units():
        return
    from ada.cadit.step.read.stream_reader import (
        detect_step_length_unit_scale,
        step_length_unit_is_conversion_based,
    )

    if not step_length_unit_is_conversion_based(step_path):
        return
    scale = detect_step_length_unit_scale(step_path)
    if scale != 1.0:
        raise NativeStepUnitUnsupported(
            f"{pathlib.Path(step_path).name}: length unit is a CONVERSION_BASED_UNIT "
            f"({scale:g} m), which the adacpp native STEP->GLB does not convert to metres"
        )


def native_adacpp_available() -> bool:
    """True if the adacpp native STEP->GLB entry point is importable."""
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "stream_step_to_glb")
    except Exception:
        return False


# Re-exported from ada.cad.registry, which owns the adacpp capability questions and is the only
# part of this stack the slim viewer image ships (ada.comms.rest.converter asks this at module level
# to build the published vocabulary, and that image has no ada.cadit). Kept importable from here
# because this is the module whose binding the answer is about.
native_track_selection_available = _native_track_selection_available


def native_step_to_glb(
    step_path: str | pathlib.Path,
    glb_path: str | pathlib.Path,
    deflection: float | None = None,
    angular_deg: float | None = None,
    num_threads: int = 0,
    meshopt: bool = True,
    on_progress=None,
    pipeline: str | None = None,
    settings: "TessSettings | None" = None,
    count_skipped: bool = True,
) -> dict:
    """Convert ``step_path`` to a GLB at ``glb_path`` with the native adacpp pipeline.

    ``deflection`` / ``angular_deg`` default to the ``ADA_STREAM_TESS_DEFLECTION`` /
    ``ADA_STREAM_TESS_ANGULAR`` env via ``ada.cad.registry.stream_tess_defaults`` (the single source
    of the corpus defaults), matching the streaming path. ``num_threads`` 0 = auto
    (hardware concurrency). ``meshopt`` (default on) bakes ``EXT_meshopt_compression`` inline in the
    C++ writer — no Python re-pack of the (potentially GB-scale) GLB, and the worker's compress_glb
    detects the already-packed GLB and skips it (gzip-at-rest still applies on upload). Returns a
    stats dict ``{solids, total, skipped}``: solids written, solid roots in the file, and the
    difference (logged at WARNING when non-zero). The binding reports only what it wrote, so the
    total is counted with the same native reader after the GLB is written -- one extra parse, no
    tessellation; ``count_skipped=False`` skips it and reports ``total`` / ``skipped`` as None
    (unknown). Raises if adacpp is unavailable or the conversion fails (the converter then falls
    back per its fallback chain).

    ``settings`` (``ada.cad.tess_settings.TessSettings``) supplies the defaults for the density,
    adaptive and face-region choices; ``None`` resolves the current ones (the environment) once.
    Explicit ``deflection`` / ``angular_deg`` / ``pipeline`` arguments win over it.

    Raises :class:`NativeStepUnitUnsupported` for a file whose length unit is a
    ``CONVERSION_BASED_UNIT`` when the installed adacpp predates 0.58.5 (adacpp#113) and so
    would not scale it to metres; from 0.58.5 the kernel reads every length unit itself. The same for a file with
    plane angles in several units. Raises
    :class:`NativeStepKnotsUnsupported` for a file with B-splines whose knots are implied.
    """
    import adacpp

    _refuse_conversion_based_length_unit(step_path)
    _refuse_misread(step_path)

    from ada.cad.registry import DEFAULT_STREAM_TESS_ADAPTIVE_NATIVE
    from ada.cad.tess_settings import TessSettings
    from ada.cadit.step.read.native_names import with_plain_strings

    if settings is None:
        settings = TessSettings.current()
    deflection = settings.deflection if deflection is None else deflection
    angular_deg = settings.angular_deg if angular_deg is None else angular_deg

    # Adaptive per-surface angular density is ON BY DEFAULT for STEP->GLB: large curved CAD
    # assemblies (reference assembly: 7291 solids, thousands of sub-cm bolts/pins) over-tessellate at a fixed
    # fine angle, and the GLB is the transfer-size-sensitive product. We estimate a model reference
    # scale so adacpp coarsens tiny features while keeping large surfaces fine. ADA_STREAM_TESS_
    # ADAPTIVE=0/false forces the fixed-angle path (model_scale 0 => angular_deg governs everything).
    adaptive = settings.is_adaptive(DEFAULT_STREAM_TESS_ADAPTIVE_NATIVE)
    model_scale = 0.0
    if adaptive:
        from ada.cadit.step.model_scale import estimate_step_model_scale

        model_scale = estimate_step_model_scale(step_path)

    if num_threads <= 0:
        # ``num_threads=0`` lets the C++ pick std::thread::hardware_concurrency(), which reports the
        # NODE's core count (e.g. 16) — NOT the pod's cgroup CPU quota. 16 threads on a 4-CPU /
        # 3.2 GB-capped pod oversubscribes the CPUs AND bloats glibc's per-thread malloc arenas past
        # the RSS watchdog (observed: 3.12 GB peak → reaped at 31 s). Bound it to the streaming path's
        # cgroup-aware allotment (reads ADA_STEP_STREAM_WORKERS, else the cgroup cpu.max quota → cpu-1,
        # capped at 3) — the same allotment libtess2 runs the reference assembly under at ~1 GB. Falls back to the
        # C++ auto-pick only if that helper can't be imported.
        try:
            from ada.visit.scene_handling.scene_from_step_stream import _stream_workers

            num_threads = _stream_workers()
        except Exception:
            num_threads = 0

    if on_progress is not None:
        on_progress("adacpp-native", 0.1)

    glb_kwargs = dict(deflection=deflection, angular_deg=angular_deg, num_threads=num_threads, meshopt=meshopt)
    # Only forward model_scale to an adacpp build that accepts it (nanobind embeds the signature in
    # __doc__); an older extension would raise on the unknown kwarg. Off (0.0) behaves as before.
    if "model_scale" in (adacpp.cad.stream_step_to_glb.__doc__ or ""):
        glb_kwargs["model_scale"] = model_scale
    elif model_scale > 0.0:
        logger.warning("adacpp build predates adaptive tessellation (no model_scale); using fixed angular_deg")
    # Opt-in per-face clickable regions (scenes[0].extras face_ranges_node<m>): ADA_STREAM_TESS_FACE_REGIONS=1.
    # Off by default — it bloats the GLB and forces serial face tessellation. Only forward to an adacpp
    # build whose binding accepts it (older extensions would raise on the unknown kwarg).
    if settings.face_regions and "face_regions" in (adacpp.cad.stream_step_to_glb.__doc__ or ""):
        glb_kwargs["face_regions"] = True
    # Tessellation track (adacpp's own vocabulary — see adacpp.cad.tess_tracks()). Same __doc__
    # capability probe as above. REFUSING is deliberate when the build predates the parameter: it
    # ignores the kwarg's absence and runs libtess2, so quietly proceeding would render a 'cdt'
    # request as libtess2 and report success — the caller would have no way to tell. Only the
    # default track is safe to leave implicit.
    if pipeline:
        if "pipeline" not in (adacpp.cad.stream_step_to_glb.__doc__ or ""):
            if pipeline != _NATIVE_DEFAULT_TRACK:
                raise RuntimeError(
                    f"adacpp build predates native track selection (stream_step_to_glb takes no "
                    f"'pipeline'); cannot honour tessellator {pipeline!r} — it would silently run "
                    f"{_NATIVE_DEFAULT_TRACK!r}"
                )
        else:
            # Non-neutral (taxonomy) tracks need ifcopenshell geometry the C++ STEP reader never
            # builds. adacpp doesn't reject them here — it meshes as if no track were selected — so
            # refuse rather than return a GLB labelled with a kernel that never ran. The API filters
            # these out of the cpp dropdown; this catches a stored config or a direct call.
            from ada.cad.registry import tess_track_by_name

            track = tess_track_by_name(f"adacpp:{pipeline}")
            if track is not None and not track.neutral:
                raise RuntimeError(
                    f"tessellator {pipeline!r} is a taxonomy track and cannot run on the native "
                    f"STEP path (it would silently mesh as if untracked); use the 'python' "
                    f"serializer for it, or a neutral track here"
                )
            glb_kwargs["pipeline"] = pipeline
    # An older ada-cpp returns -1 when the conversion fails; a newer one raises RuntimeError with its own
    # reason. Both come out as the same adapy error, the native reason kept.
    try:
        with with_plain_strings(step_path) as source:
            n = adacpp.cad.stream_step_to_glb(str(source), str(glb_path), **glb_kwargs)
    except RuntimeError as exc:
        raise RuntimeError(f"adacpp native stream_step_to_glb failed for {step_path} ({exc})") from exc
    if n < 0:
        raise RuntimeError(f"adacpp native stream_step_to_glb failed for {step_path}")

    logger.info(
        "adacpp-native STEP->GLB: %s solids -> %s (threads=%s, deflection=%s, angular=%s, meshopt=%s, adaptive=%s)",
        n,
        glb_path,
        num_threads,
        deflection,
        angular_deg,
        meshopt,
        "off" if model_scale <= 0 else f"model_scale={model_scale:.0f}",
    )
    total = _count_solid_roots(step_path) if count_skipped else None
    skipped = None if total is None else max(total - n, 0)
    if skipped:
        logger.warning(
            "adacpp-native STEP->GLB: %d of %d solid(s) in %s were not written to %s",
            skipped,
            total,
            step_path,
            glb_path,
        )
    if on_progress is not None:
        on_progress("ready", 1.0)
    return {"solids": n, "total": total, "skipped": skipped}


def _count_solid_roots(step_path) -> int | None:
    """The solid roots the native reader finds in ``step_path`` (what stream_step_to_glb meshes),
    or None when they cannot be counted."""
    try:
        import adacpp

        return sum(1 for _ in adacpp.cad.StepNgeomStream(str(step_path)))
    except Exception as exc:  # noqa: BLE001 - the GLB is written; only the audit count is lost
        logger.warning("adacpp-native STEP->GLB: could not count the solids of %s (%s)", step_path, exc)
        return None
