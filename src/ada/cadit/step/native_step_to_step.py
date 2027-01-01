"""Native (adacpp) STEP → AP242 STEP re-export — fully C++, no OCC, no ada Assembly.

Wraps ``adacpp.cad.stream_step_to_step`` (the parallel per-solid native AP242 writer): the same C++
reader the GLB/IFC paths use resolves each solid's analytic B-rep and re-emits it as a
MANIFOLD_SOLID_BREP part (analytic surfaces incl. native CONICAL_SURFACE + rational B-splines;
instances baked). Round-trip-lossless (re-reading the output recovers the same geometry). The
per-solid Python ``Ap242StreamWriter`` stays as the fallback when adacpp lacks the verb, or writes
solids no CAD kernel reads back or loses a colour, a name, an assembly level or a cavity
(``_native_audit.native_step_to_step_fault``), and for a file whose B-splines leave their knots to be implied or
whose surface models it makes solids of.
"""

from __future__ import annotations

import pathlib
from typing import TYPE_CHECKING

from ada.cadit.step._native_audit import (
    bodies_out,
    ifc_entity_in_step,
    native_step_to_step_fault,
    require_complete_native_output,
    surfaces_as_solids,
)
from ada.cadit.step._not_kept import (
    BREP_WRITER_HAS,
    PYTHON_STEP_WRITER_LACKS,
    NextRoute,
    as_skipped,
    report_surfaces_as_solids,
)
from ada.config import logger

if TYPE_CHECKING:
    from ada.cadit.step.write._solid_source import RootCensus


def native_step_to_step_available() -> bool:
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "stream_step_to_step")
    except Exception:  # noqa: BLE001
        return False


def _routes_after(brep_writer_follows: bool, census: "RootCensus | None" = None) -> list[NextRoute]:
    from ada.cadit.step.write._solid_source import (
        NATIVE_ROOT_KINDS,
        _python_root_kinds,
        python_loses_none,
    )

    python = _python_root_kinds()
    routes = [NextRoute(PYTHON_STEP_WRITER_LACKS, NATIVE_ROOT_KINDS - python, maps=python_loses_none(census))]
    if brep_writer_follows:
        routes.append(NextRoute(python - BREP_WRITER_HAS, NATIVE_ROOT_KINDS - BREP_WRITER_HAS, maps=True))
    return routes


def native_step_to_step(
    step_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    deflection: float | None = None,
    angular_deg: float | None = None,
    num_threads: int = 0,
    on_progress=None,
    brep_writer_follows: bool = True,
    refuse_missing_bodies: bool = True,
) -> dict:
    """Re-export ``step_path`` to AP242 STEP at ``out_path`` with the native adacpp writer.
    ``num_threads`` 0 = the cgroup-aware allotment. Returns the losslessness audit dict, with
    ``skipped``, ``total`` and ``reasons`` when solids or surface bodies are missing; raises if
    adacpp is unavailable, the installed build writes solids that do not read back, the file has B-splines whose
    knots are implied (``NativeStepKnotsUnsupported``), nothing converted, or the output is incomplete (dropped
    faces/solids, or more bodies left out than the next writer would lose in turn) or has solids for surface models
    that the Python writer keeps. Reported instead are faces
    the reader passed over because they span no area, lost links, colours, properties and curves, bodies of a kind
    that no reader takes, solids written as a definition, unless a later writer makes faces of them (and loses no
    body, where this result has them all), and surfaces written as solids where the Python writer would do no better.

    ``brep_writer_follows`` False says that the caller does not go on to the B-rep writer after the Python one, as for
    a file too large for it: a body the Python writer has no form for (``PYTHON_STEP_WRITER_LACKS``) is then reported
    too, not refused. ``refuse_missing_bodies`` False has every missing body reported: for a caller whose other routes
    gave no result. When missing bodies, or surfaces that are solids, are all that is refused, the error is a
    ``BodiesLeftOut``."""
    import adacpp

    from ada.cadit.step.native_step_to_glb import _refuse_misread
    from ada.cadit.step.read.native_names import with_plain_strings
    from ada.cadit.step.read.stream_reader import uses_a_part_twice
    from ada.cadit.step.write._solid_source import (
        SURFACE_MODEL,
        RootCensus,
        file_census,
        python_loses_none,
        surfaces_python_tells,
    )

    if fault := native_step_to_step_fault():
        raise RuntimeError(f"the installed adacpp's own STEP to STEP writer cannot be used: {fault}")
    _refuse_misread(step_path)

    if deflection is None or angular_deg is None:
        from ada.cad.registry import stream_tess_defaults

        _defl, _ang = stream_tess_defaults()
        deflection = _defl if deflection is None else deflection
        angular_deg = _ang if angular_deg is None else angular_deg
    if num_threads <= 0:
        try:
            from ada.visit.scene_handling.scene_from_step_stream import _stream_workers

            num_threads = _stream_workers()
        except Exception:  # noqa: BLE001
            num_threads = 0
    if on_progress is not None:
        on_progress("adacpp-native-step", 0.1)
    with with_plain_strings(step_path) as source:
        stats = adacpp.cad.stream_step_to_step(
            str(source), str(out_path), deflection=deflection, angular_deg=angular_deg, num_threads=num_threads
        )
    if not stats or bodies_out(stats) <= 0:
        raise RuntimeError(f"adacpp native stream_step_to_step produced no solids for {step_path}: {stats}")
    if entity := ifc_entity_in_step(out_path):
        raise RuntimeError(
            f"native STEP->STEP wrote IFC's {entity} for {step_path}: STEP readers find no solid in that"
        )
    # Last of the checks: it reports what is left out, which must only be said of output that is kept.
    # The census has been taken already, for the knots.
    census = file_census(step_path)
    if census is None:  # an empty one is another matter: it may still have mapped items
        census = RootCensus()
    require_complete_native_output(
        stats,
        "STEP->STEP",
        step_path,
        allow_faces_without_area=True,
        census=census,
        next_routes=_routes_after(brep_writer_follows, census),
        refuse_missing_bodies=refuse_missing_bodies,
        allow_definitions=True,
        surfaces=surfaces_python_tells(census) if python_loses_none(census) else 0,
        placed_often=lambda: census.mapped_items > 0 or uses_a_part_twice(step_path),
    )
    if changed := surfaces_as_solids(stats, census.get(SURFACE_MODEL, 0)):
        report_surfaces_as_solids("native step writer", "STEP->STEP", step_path, SURFACE_MODEL, changed)
    stats.update(as_skipped(stats, step_path, census))
    logger.info(
        "adacpp-native STEP->STEP: solids %s/%s -> %s", stats.get("solids_out"), stats.get("solids_in"), out_path
    )
    return stats
