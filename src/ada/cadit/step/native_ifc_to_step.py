"""Native (adacpp) IFC → AP242 STEP — fully C++, no OCC, no ada Assembly.

Wraps ``adacpp.cad.stream_ifc_to_step``: a native IFC advanced-B-rep reader (IfcAdvancedBrep +
analytic surfaces/curves + IfcMappedItem instancing, reusing the STEP reader's Part-21 parser) builds
ng:: neutral geometry, which the native AP242 STEP emitter re-writes (instances baked). The declared
length unit is preserved. Scope: analytic-B-rep IFC (precise-geometry interop + this codebase's own
STEP->IFC output). Extrusions and revolves it copies in IFC's form, which is refused here.

Used only when the installed build passes a check of its own output (``_native_audit.native_ifc_to_step_fault``):
builds before 0.63.1 count solids as written that no CAD kernel reads back. A file with curved sweeps is also
refused when the build does not keep the exact shape of one of their kinds (``_native_audit.ifc_sweeps_not_kept``):
0.63.1 writes a hollow round profile as a row of flat faces, and says nothing. Callers fall back when it raises.
"""

from __future__ import annotations

import pathlib

from ada.cadit.step._native_audit import (
    bodies_out,
    ifc_entity_in_step,
    ifc_sweeps_not_kept,
    native_ifc_to_step_fault,
    report_what_is_missing,
    require_complete_native_output,
    surfaces_as_solids,
)
from ada.cadit.step._not_kept import report_surfaces_as_solids
from ada.cadit.step.ifc_to_step_check import (
    has_mapped_items,
    states_colours,
    step_content,
    surface_models,
)
from ada.config import logger


def native_ifc_to_step_available() -> bool:
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "stream_ifc_to_step")
    except Exception:  # noqa: BLE001
        return False


def native_ifc_to_step(
    ifc_path: str | pathlib.Path,
    out_path: str | pathlib.Path,
    deflection: float | None = None,
    angular_deg: float | None = None,
    on_progress=None,
) -> dict:
    """Convert ``ifc_path`` to AP242 STEP at ``out_path`` with the native adacpp reader+writer.
    Returns the losslessness audit dict; raises if adacpp is unavailable, the installed build writes solids that do
    not read back or lose their colour, or the output is not complete or has an open surface as a closed solid.
    What else is missing, as a second colour of a product, is reported, and so are surface models whose faces close,
    of which a build makes solids: the B-rep writer would give their faces one by one."""
    import adacpp

    if fault := native_ifc_to_step_fault():
        raise RuntimeError(f"the installed adacpp's own IFC to STEP writer cannot be used: {fault}")

    if deflection is None or angular_deg is None:
        from ada.cad.registry import stream_tess_defaults

        _defl, _ang = stream_tess_defaults()
        deflection = _defl if deflection is None else deflection
        angular_deg = _ang if angular_deg is None else angular_deg
    if on_progress is not None:
        on_progress("adacpp-native-ifc2step", 0.1)
    stats = adacpp.cad.stream_ifc_to_step(str(ifc_path), str(out_path), deflection=deflection, angular_deg=angular_deg)
    if not stats or bodies_out(stats) <= 0:
        raise RuntimeError(f"adacpp native stream_ifc_to_step produced no solids for {ifc_path}: {stats}")
    # NO GEOMETRY LEFT BEHIND: products the reader could not resolve (products_skipped), dropped faces, and
    # solids it read but did not write (solids_out < solids_in, which an adacpp without a sweep writer reports
    # with no drop reason) all leave the file incomplete -- raise so the caller falls back.
    skipped = stats.get("products_skipped", 0)
    if skipped:
        raise RuntimeError(
            f"native IFC->STEP incomplete for {ifc_path} (products_skipped={skipped}, "
            f"faces_dropped={stats.get('faces_dropped', 0)}, reasons={stats.get('drop_reasons')})"
        )
    # The B-rep writer keeps an open surface open, so one that became a solid is a reason to fall back. What a file
    # lacks is only said of one that is kept, after the last check.
    require_complete_native_output(
        stats,
        "IFC->STEP",
        ifc_path,
        refuse_open_shells=True,
        placed_often=lambda: has_mapped_items(ifc_path),
        report=False,
    )
    if entity := ifc_entity_in_step(out_path):
        raise RuntimeError(f"native IFC->STEP wrote IFC's {entity} for {ifc_path}: STEP readers find no solid in that")
    content = step_content(out_path)
    if not content.solids and not (stats.get("surfaces_out") and content.shells):
        raise RuntimeError(f"native IFC->STEP wrote no solid for {ifc_path}")
    if not content.colours and states_colours(ifc_path):
        raise RuntimeError(f"native IFC->STEP lost the colours of {ifc_path}")
    if changed := ifc_sweeps_not_kept(ifc_path):
        raise RuntimeError(
            "the installed adacpp does not keep the shape of every swept solid (flat faces for round ones, or corners "
            "left sharp): " + "; ".join(f"{kind}: {fault}" for kind, fault in changed.items())
        )
    report_what_is_missing(stats, "IFC->STEP", ifc_path)
    if changed := surfaces_as_solids(stats, surface_models(ifc_path)):
        report_surfaces_as_solids("native step writer", "IFC->STEP", ifc_path, "surface model", changed)
    logger.info(
        "adacpp-native IFC->STEP: solids %s/%s -> %s", stats.get("solids_out"), stats.get("solids_in"), out_path
    )
    return stats
