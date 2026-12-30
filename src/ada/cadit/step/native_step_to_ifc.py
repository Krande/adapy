"""Native (adacpp) STEP → IFC4X3_ADD2 advanced-B-rep writer — fully C++, no OCC, no ada Assembly.

Wraps ``adacpp.cad.stream_step_to_ifc`` (the parallel per-solid native writer): the same C++ STEP
reader the GLB/mesh paths use resolves each solid's analytic B-rep, emits it as an IfcAdvancedBrep
(IfcSurfaceOfRevolution for cones, IfcBSplineSurface for splines, etc.), and places instances via
IfcMappedItem. Geometry is lossless (every solid/face/edge analytic) and the output validates against
ifcopenshell.validate. Single global id space is handled internally (atomic-reserve + renumber), so
the writer parallelizes across the cgroup-aware thread allotment. Peak memory is O(one solid) per
worker. The per-solid Python ``stream_step_to_ifc`` stays as the fallback when adacpp lacks the verb.

Output is ifcopenshell.validate-clean (IFC4X3_ADD2) across flat + instanced models — verified on
fixtures, 469826 (1308 solids) and the instanced reference assembly (proxy/header GlobalIds are disjoint). The
file declares its real length unit (mm files → MILLIMETRE) and names instanced proxies by their
assembly path (navigable hierarchy in IFC viewers).
"""

from __future__ import annotations

import pathlib

from ada.cadit.step._native_audit import require_complete_native_output
from ada.cadit.step._not_kept import NextRoute, as_skipped
from ada.config import logger


def native_ifc_available() -> bool:
    """True if the adacpp native STEP -> IFC entry point is importable."""
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "stream_step_to_ifc")
    except Exception:  # noqa: BLE001
        return False


def native_step_to_ifc(
    step_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    schema: str = "IFC4X3_ADD2",
    deflection: float | None = None,
    angular_deg: float | None = None,
    num_threads: int = 0,
    on_progress=None,
) -> dict:
    """Convert ``step_path`` to an IFC file at ``out_path`` with the native adacpp writer.

    ``schema`` is ``"IFC4X3_ADD2"`` (default) or ``"IFC4"`` — the B-rep entities are identical in
    both. ``deflection`` / ``angular_deg`` (the ``ADA_STREAM_TESS_*`` envs) only drive the
    discretize→IfcPolyline fallback for curves with no analytic IFC entity (hyperbola/parabola/...).
    ``num_threads`` 0 = the cgroup-aware streaming allotment. Returns the losslessness audit dict
    (solids_in/out, faces_in/out/dropped, drop_reasons, and ``skipped``, ``total`` and ``reasons`` when solids or
    surface bodies are missing); raises if adacpp is unavailable, no solid
    converted, or the output is incomplete (dropped faces or fewer solids out than in; faces the reader
    passed over because they span no area, and solids of a kind the reader does not take, are reported instead), and
    ``NativeStepKnotsUnsupported`` for a file with B-splines whose knots are implied.
    """
    import adacpp

    from ada.cadit.step.native_step_to_glb import _refuse_implied_knots
    from ada.cadit.step.read.native_names import with_plain_strings
    from ada.cadit.step.write._solid_source import (
        RootCensus,
        _python_root_kinds,
        file_census,
    )

    _refuse_implied_knots(step_path)

    if deflection is None or angular_deg is None:
        from ada.cad.registry import stream_tess_defaults

        _defl, _ang = stream_tess_defaults()
        deflection = _defl if deflection is None else deflection
        angular_deg = _ang if angular_deg is None else angular_deg
    if num_threads <= 0:
        # Bound to the cgroup-aware allotment (not the node's core count) so we don't oversubscribe a
        # CPU-capped pod — same rule as the native GLB/mesh paths.
        try:
            from ada.visit.scene_handling.scene_from_step_stream import _stream_workers

            num_threads = _stream_workers()
        except Exception:  # noqa: BLE001
            num_threads = 0

    if on_progress is not None:
        on_progress("adacpp-native-ifc", 0.1)
    with with_plain_strings(step_path) as source:
        stats = adacpp.cad.stream_step_to_ifc(
            str(source),
            str(out_path),
            schema=schema,
            deflection=deflection,
            angular_deg=angular_deg,
            num_threads=num_threads,
        )
    if not stats or stats.get("solids_out", 0) <= 0:
        raise RuntimeError(f"adacpp native stream_step_to_ifc produced no solids for {step_path}: {stats}")
    # The statistics say nothing of a solid the reader does not take: the census does, taken already for the knots.
    # The Python writer has no form for any of those kinds, nor for the extrusions and booleans this one writes.
    census = file_census(step_path)
    if census is None:  # an empty one is another matter: it may still have mapped items
        census = RootCensus()
    require_complete_native_output(
        stats,
        "STEP->IFC",
        step_path,
        allow_faces_without_area=True,
        census=census,
        next_routes=[NextRoute(_python_root_kinds())],
    )
    stats.update(as_skipped(stats, step_path, census))
    logger.info(
        "adacpp-native STEP->IFC (%s): solids %s/%s faces %s/%s -> %s (threads=%s)",
        schema,
        stats.get("solids_out"),
        stats.get("solids_in"),
        stats.get("faces_out"),
        stats.get("faces_in"),
        out_path,
        num_threads,
    )
    return stats
