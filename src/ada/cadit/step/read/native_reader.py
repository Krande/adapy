"""Native STEP reader: parse via adacpp's C++ NGEOM reader, hydrate to ada.geom Geometry.

A drop-in for ``stream_read_step`` that uses the OCC-free native parser
(``adacpp.cad.stream_step_to_ngeom``) + ``deserialize_geometries``, yielding the same
``ada.geom.Geometry`` stream — so the import-to-Assembly path (Part/Shape tree) gets the native parse
instead of the pure-Python tokenizer. Geometry, names, colours, world-placement transforms (incl. the
per-representation mixed-unit scaling), and assembly instance paths match the Python stream reader.

The C++ side emits one NGEOM root per solid plus a parallel ``StepRootMeta`` (id / has_color / color /
transforms / instance_paths); this rebuilds each as a ``Geometry``. NOTE ``stream_step_to_ngeom``
currently full-parses the file (not memory-bounded) — fine for small/medium models; large files (a
multi-GB reference assembly) need the streaming GLB path until the ngeom emitter is made streaming too.
"""

from __future__ import annotations

import pathlib
from dataclasses import dataclass
from typing import Callable, Iterator

from ada.cadit.step.read.native_names import native_text, with_plain_strings
from ada.geom import Geometry


@dataclass
class NativeReadStats:
    """What one native read of a file produced, filled in while the stream is consumed.

    ``StepNgeomStream`` reports nothing about the roots it indexes or skips (a root it cannot
    resolve is passed over inside the C++ iterator), so these are the counts that can be
    taken on this side of the boundary. ``_solid_source.report_native_losses`` sets them against
    a census of the file's roots."""

    #: NGEOM buffers the stream yielded (one per root it resolved).
    buffers: int = 0
    #: Buffers that decoded to no geometry, and so produced no ``Geometry``.
    undecodable: int = 0
    #: Buffers that decoded to a face set with no faces (counted where every buffer is decoded).
    empty: int = 0


def native_adacpp_step_available() -> bool:
    """True if adacpp's native streaming STEP->NGEOM iterator is importable."""
    try:
        import adacpp  # noqa: F401

        return hasattr(adacpp.cad, "StepNgeomStream")
    except Exception:
        return False


def native_roots(step_path: str | pathlib.Path) -> Iterator[tuple]:
    """``(ngeom_blob, StepRootMeta)`` of each solid of a file, as adacpp's reader gives them."""
    import adacpp

    return iter(adacpp.cad.StepNgeomStream(str(step_path)))


def native_stream_read_step_blobs(step_path: str | pathlib.Path) -> Iterator[tuple]:
    """Yield ``(ngeom_blob, gid, color, world_matrices, instance_paths)`` per solid WITHOUT
    hydrating the geometry — the foundation of the lazy ``ShapeStore`` import path.

    The blob is yielded exactly as it crosses the adacpp boundary (today ``bytes``; a
    buffer view once the zero-copy binding lands) so the consumer can retain it with
    no further copies. Hydration, when a consumer eventually wants the ``ada.geom``
    tree, is ``deserialize_geometries(blob)``."""
    with with_plain_strings(step_path) as source:
        for nbytes, meta in native_roots(source):
            gid, color, mats, paths = decode_step_root_meta(meta)
            yield nbytes, gid, color, mats, paths


def native_stream_read_step(
    step_path: str | pathlib.Path, stats: NativeReadStats | None = None, *, report: bool = True
) -> Iterator[Geometry]:
    """Yield one ``ada.geom.Geometry`` per solid, parsed natively — the inverse-serialized B-rep plus
    its colour, world-placement matrices and assembly paths. A drop-in for ``stream_read_step``.

    Uses the streaming ``StepNgeomStream`` iterator (one solid's NGEOM buffer at a time, bounded
    memory), so it scales to large assemblies instead of materialising the whole parsed model.

    The native reader is solid-only and passes over roots it cannot resolve. Nothing is dropped
    without a record: when the stream is exhausted, the roots of the file that produced no
    ``Geometry`` are counted and logged once at WARNING (and recorded in the conversion report
    being collected, if any) -- see ``_solid_source.report_native_losses``. ``stats`` receives
    the counts; ``report=False`` leaves the accounting to the caller."""
    from ada.cadit.ngeom.deserialize import deserialize_geometries

    if stats is None:
        stats = NativeReadStats()
    for nbytes, gid, color, mats, paths in native_stream_read_step_blobs(step_path):
        stats.buffers += 1
        decoded = deserialize_geometries(nbytes)  # exactly one root per streamed buffer
        if not decoded:
            stats.undecodable += 1
            continue
        if getattr(decoded[0][1], "cfs_faces", None) == []:
            # Yielded as before (the root exists), and counted: a shell the native reader
            # resolved to no face at all is a solid with nothing to show.
            stats.empty += 1
        # Roots are yielded as decoded (bare ConnectedFaceSet). The ClosedShell
        # promotion (edge-pairing closedness check) costs ~17% of this loop on a
        # large B-rep assembly and only matters where shells are re-exported or
        # solid-built — the Assembly import paths apply promote_closed_shell at
        # wrap/hydration; the streaming exporters (obj/stl/step emit) don't need it.
        yield Geometry(
            id=gid, geometry=decoded[0][1], color=color, transforms=(mats or None), instance_paths=(paths or None)
        )
    if report:
        from ada.cadit.step.write._solid_source import report_native_losses

        report_native_losses(step_path, stats)


def decode_step_root_meta(meta, name_text: Callable[[str], str] = native_text):
    """Decode a ``StepRootMeta`` (one streamed solid) into ``(id, color, world
    matrices, instance_paths)`` — shared by :func:`native_stream_read_step` (full
    hydrate) and the bounded streaming STEP→IFC/STEP emit (which streams faces and
    needs only the metadata, not a hydrated Geometry). ``name_text`` gives the text of a
    name the reader gave (the IFC reader gives the text itself)."""
    import numpy as np

    from ada.visit.colors import Color

    ip = [[(rep_id, name_text(name)) for rep_id, name in path] for path in meta.instance_paths]
    # The solid is named after its owning product (the deepest assembly-path level), matching the
    # Python reader's _solid_name; fall back to the solid's own id when it has no named product.
    rep_id, product = ip[0][-1] if (ip and ip[0]) else (None, None)
    if product == f"asm_{rep_id}":  # what the reader calls a level whose product has no name
        product = None
    gid = product or name_text(str(meta.id))
    color = Color(meta.color[0], meta.color[1], meta.color[2]) if meta.has_color else None
    # column-major (glTF) 16-float -> 4x4 (order='F'); a lone identity collapses to no transform,
    # matching the Python reader so single-instance/flat solids stay byte-identical downstream.
    mats = [np.asarray(t, dtype=float).reshape(4, 4, order="F") for t in meta.transforms]
    if len(mats) == 1 and np.allclose(mats[0], np.eye(4), atol=1e-12):
        mats = []
    # The reader couples paths to transforms (the Python reader yields instance_paths only for
    # placed solids); a no-transform solid is a flat child, so drop its path too.
    paths = [tuple(p) for p in ip] if mats else []
    return gid, color, mats, paths
