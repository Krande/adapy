"""Fully-native IFC->GLB via adacpp (no ifcopenshell, no OCC).

Calls a single adacpp C++ entry (``stream_ifc_to_glb``) that does everything in-process: the pure-C++
IfcResolver resolves each product's geometry + presentation colour + spatial-structure path, libtess2
tessellates (welded, crease-angle smooth normals), and the merge-by-colour GLB writer bakes it to
metres. The GLB carries the same viewer picking contract as the native STEP path — merge-by-colour
materials + per-material ``draw_ranges_node<matidx>`` and a per-product ``id_hierarchy`` in
``scenes[0].extras`` — validated field-for-field against ``from_ifc`` -> GLB (geometry + colour +
hierarchy + names; IFC property sets never live in the GLB, they are fetched on selection).

Single-threaded v1 (IfcResolver's colour/rel maps are built per instance); curve-only bodies
(alignment axes) are skipped. Honours the same ``ADA_STREAM_TESS_DEFLECTION`` / ``ADA_STREAM_TESS_
ANGULAR`` env as the STEP native path.
"""

from __future__ import annotations

import pathlib

from ada.cad.registry import native_ifc_subset_available as _native_ifc_subset_available
from ada.cad.registry import (
    native_ifc_track_selection_available as _native_ifc_track_selection_available,
)

# The track an unset ``pipeline`` runs (adacpp's own default). Shared with the STEP path rather than
# restated: both forward the same token to the same neutral tessellator.
from ada.cadit.step.native_step_to_glb import _NATIVE_DEFAULT_TRACK
from ada.config import logger


def native_ifc_glb_available() -> bool:
    """True if the adacpp native IFC->GLB entry point is importable."""
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "stream_ifc_to_glb")
    except Exception:
        return False


# Re-exported from ada.cad.registry, which owns the adacpp capability questions and is the only part
# of this stack the slim viewer image ships (the REST converter asks it at module level to build the
# published vocabulary, and that image has no ada.cadit). Kept importable from here because this is
# the module whose binding the answer is about.
native_ifc_track_selection_available = _native_ifc_track_selection_available
native_ifc_subset_available = _native_ifc_subset_available


def native_ifc_to_glb(
    ifc_path: str | pathlib.Path,
    glb_path: str | pathlib.Path,
    deflection: float | None = None,
    angular_deg: float | None = None,
    meshopt: bool = True,
    on_progress=None,
    pipeline: str | None = None,
    include_guids: list[str] | None = None,
) -> dict:
    """Convert ``ifc_path`` to a GLB at ``glb_path`` with the native adacpp IFC pipeline.

    ``deflection`` / ``angular_deg`` default to the ``ADA_STREAM_TESS_DEFLECTION`` /
    ``ADA_STREAM_TESS_ANGULAR`` env via ``ada.cad.registry.stream_tess_defaults`` (the single source
    of the corpus defaults), matching the streaming path. ``meshopt`` (default on) bakes
    ``EXT_meshopt_compression`` inline in the C++ writer. Returns ``{solids, total, skipped}``. Raises
    if adacpp is unavailable or the conversion fails (the converter falls back per its fallback chain).

    ``include_guids`` streams only the products whose IFC GlobalId is in the sequence — one branch of
    a published spatial tree, without slicing a subset IFC first. ``None``/empty is every product. Ids
    that match no body (containers, curve-only axes, ids absent from the file) are skipped by the C++
    side; a filter that matches NOTHING is an error there, so it surfaces here as a raise rather than
    a GLB of the whole model.
    """
    import adacpp

    if deflection is None or angular_deg is None:
        from ada.cad.registry import stream_tess_defaults

        _defl, _ang = stream_tess_defaults()
        deflection = _defl if deflection is None else deflection
        angular_deg = _ang if angular_deg is None else angular_deg

    if on_progress is not None:
        on_progress("adacpp-native-ifc", 0.1)

    # Same cgroup-aware worker count as the STEP streaming path (cpu quota - 1, capped at 3): bounds
    # peak RSS and reserves a core for the parent's JetStream heartbeat.
    try:
        from ada.visit.scene_handling.scene_from_step_stream import _stream_workers

        num_threads = _stream_workers()
    except Exception:
        num_threads = 0  # C++ falls back to cgroup-aware effective_concurrency()

    kwargs = dict(
        deflection=deflection,
        angular_deg=angular_deg,
        meshopt=meshopt,
        num_threads=num_threads,
    )
    # Track + per-face clickable regions, forwarded only to a build whose binding takes them
    # (nanobind embeds the signature in __doc__; an older extension raises on an unknown kwarg).
    # REFUSING a track it can't honour rather than running the default and reporting success is the
    # same contract as the STEP path — the caller has no other way to tell.
    if native_ifc_track_selection_available():
        from ada.cad.registry import stream_tess_face_regions

        if pipeline:
            kwargs["pipeline"] = pipeline
        if stream_tess_face_regions():
            kwargs["face_regions"] = True
    elif pipeline and pipeline != _NATIVE_DEFAULT_TRACK:
        raise RuntimeError(
            f"adacpp build predates native IFC track selection (stream_ifc_to_glb takes no "
            f"'pipeline'); cannot honour tessellator {pipeline!r} — it would silently run "
            f"{_NATIVE_DEFAULT_TRACK!r}"
        )

    # Subset streaming, same refuse-don't-widen contract as the track above, and for a sharper
    # reason: an older binding ignoring this kwarg would convert the WHOLE model and report success,
    # so a caller asking for one branch would silently get the file.
    if include_guids:
        if not native_ifc_subset_available():
            raise RuntimeError(
                f"adacpp build predates native IFC subset streaming (stream_ifc_to_glb takes no "
                f"'include_guids'); cannot stream the {len(include_guids)} requested GlobalId(s) — "
                f"it would silently convert the whole model"
            )
        kwargs["include_guids"] = list(include_guids)

    # An older ada-cpp returns -1 (and writes no GLB) when the conversion fails; a newer one raises
    # RuntimeError with its own reason. Both come out as the same adapy error, the native reason kept.
    try:
        n = adacpp.cad.stream_ifc_to_glb(str(ifc_path), str(glb_path), **kwargs)
        native_reason = None
    except RuntimeError as exc:
        n, native_reason = -1, exc
    if n < 0:
        if include_guids:
            # A filter that matches nothing is, for a subset build, the interesting failure: the spine
            # disagrees with the file.
            message = (
                f"adacpp native stream_ifc_to_glb failed for {ifc_path} — none of the "
                f"{len(include_guids)} requested GlobalId(s) matched a product with geometry"
            )
        else:
            message = f"adacpp native stream_ifc_to_glb failed for {ifc_path}"
        if native_reason is not None:
            raise RuntimeError(f"{message} ({native_reason})") from native_reason
        raise RuntimeError(message)

    logger.info(
        "adacpp-native IFC->GLB: %s products -> %s (deflection=%s, angular=%s, meshopt=%s)",
        n,
        glb_path,
        deflection,
        angular_deg,
        meshopt,
    )
    if on_progress is not None:
        on_progress("ready", 1.0)
    return _accounting(n, glb_path)


def _accounting(n: int, glb_path) -> dict:
    """``{solids, total, skipped, dropped}`` for the conversion just run.

    A product whose body tessellates to nothing (a boolean that failed, a profile that would not
    build) used to vanish from the GLB with ``total == solids`` and ``skipped == 0``. A build that
    accounts for its products (``last_stream_ifc_to_glb_report``) names every one: they are logged as a
    warning and returned in ``dropped`` ([{id, guid, name, type}]), ``skipped`` counts them. Curve-only
    bodies (alignment axes) are left out by design and not counted as skipped. An older build cannot
    tell, and reports what it wrote."""
    import adacpp

    report_fn = getattr(adacpp.cad, "last_stream_ifc_to_glb_report", None)
    if report_fn is None:
        return {"solids": n, "total": n, "skipped": 0, "dropped": []}
    rep = report_fn()
    dropped = [dict(d) for d in rep.get("dropped", [])]
    if dropped:
        shown = ", ".join(f"{d.get('type', '')} {d.get('name') or d.get('guid')!r}" for d in dropped[:20])
        logger.warning(
            "adacpp-native IFC->GLB: %d of %d product(s) tessellated to nothing and are NOT in %s: %s%s",
            len(dropped),
            rep.get("total", n),
            glb_path,
            shown,
            ", ..." if len(dropped) > 20 else "",
        )
    return {"solids": n, "total": int(rep.get("total", n)), "skipped": len(dropped), "dropped": dropped}
