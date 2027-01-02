"""STEP / IFC exports that bypass the whole-model OCC Assembly: per-solid native NGEOM streams
into the AP242 / IFC4 / Genie XML writers and the native IFC → GLB pipeline.
"""

from __future__ import annotations

import pathlib
import re
from collections import Counter
from typing import TYPE_CHECKING

from ada.core.file_system import new_temp_path

from . import engine_record
from .ada_export import _via_ada
from .mesh_step import _via_ada_to_step
from .pipelines import _native_track_for_engine
from .registry import ConverterRegistry, ProgressFn
from .serializers import (
    _apply_glb_serializer,
    _brep_writer_is_python,
    _conversion_path_options,
)

if TYPE_CHECKING:
    pass


#: The largest STEP file the B-rep writer re-exports: it holds the whole model in memory, many times the file.
_BREP_REEXPORT_LIMIT = 64_000_000

_NATIVE_WRITER, _PYTHON_WRITER, _BREP_WRITER = "adacpp:native STEP writer", "python STEP writer", "occ STEP writer"


#: The statements of a STEP file that are a body.
_BODY = re.compile(
    rb"=\s*(?:MANIFOLD_SOLID_BREP|BREP_WITH_VOIDS|SHELL_BASED_SURFACE_MODEL|TESSELLATED_SOLID|TESSELLATED_SHELL)\s*\("
)


def _copy_step_shapes(src_path: pathlib.Path, out_path: pathlib.Path) -> tuple[int, int]:
    """Every shape of a STEP file, with its name and colour, to a new one by the CAD kernel's own reader and writer.

    Not by way of ``ada.from_step``: a solid it reads comes out of ``to_stp`` as a shell. Returns how many solids the
    kernel read, as one whose faces it cannot close is copied as loose faces, and how many bodies are in the new file,
    each face without a solid being one. Raises ``RuntimeError`` when it reads no
    shape."""
    from ada.cad import active_backend

    backend = active_backend()
    shapes = backend.read_step_shapes(src_path.read_bytes(), "M")
    if not shapes:
        raise RuntimeError("the CAD kernel finds no shape in the STEP file")
    names = [s.name or f"solid_{i}" for i, s in enumerate(shapes)]
    colors = [tuple(s.color) for s in shapes]
    backend.write_step_solids([s.shape for s in shapes], names, colors, str(out_path))
    return sum(len(backend.solids(s.shape)) for s in shapes), len(_BODY.findall(out_path.read_bytes()))


def _via_step_stream_to_step(
    src_path: pathlib.Path,
    on_progress: ProgressFn,
) -> pathlib.Path:
    """STEP → STEP (AP242) via the per-solid NGEOM stream — **no OCC**.

    The native adacpp NGEOM reader (pure-Python stream reader as a drop-in
    fallback) yields one analytic ``ada.geom.Geometry`` per solid — full B-rep
    incl. B-spline surfaces/curves and swept surfaces, plus colour, world
    placement and name — and each is hand-authored straight to STEP Part-21 by
    the kernel-free :class:`Ap242StreamWriter`. Peak memory is O(one solid), so
    the multi-GB assemblies that OOM/timed out through ``ada.from_step`` →
    ``to_stp`` now stream through. No tessellation, no OCC anywhere in the path.

    adacpp's own writer goes first only when the installed build is seen to write solids a CAD kernel
    reads back. Its result is kept when the way below would write no more bodies, and also when whole bodies are all
    it lacks and that way ends without a result, or with fewer bodies. What goes on from there is
    :func:`_python_step_to_step`. The report has the findings of the writer whose result it is, and no others.
    """
    from ada.cadit.step._native_audit import BodiesLeftOut
    from ada.cadit.step.native_step_to_step import (
        native_step_to_step,
        native_step_to_step_available,
    )
    from ada.config import logger
    from ada.fem.formats import conversion_report

    out_path = new_temp_path(suffix=".step")
    brep_writer_follows = src_path.stat().st_size <= _BREP_REEXPORT_LIMIT

    def native(**how) -> pathlib.Path:
        stats = native_step_to_step(src_path, out_path, on_progress=on_progress, **how)
        logger.info("native STEP->STEP: %s", stats)
        engine_record.ran(_NATIVE_WRITER, stats)
        return out_path

    refused: BodiesLeftOut | None = None
    if native_step_to_step_available():
        try:
            return native(brep_writer_follows=brep_writer_follows)
        except Exception as exc:  # noqa: BLE001 - degrade to the Python AP242 writer
            logger.warning("native STEP->STEP failed (%s); falling back to per-solid Python", exc)
            engine_record.fell_back(_NATIVE_WRITER, _PYTHON_WRITER, exc)
            refused = exc if isinstance(exc, BodiesLeftOut) else None

    writer = _PYTHON_WRITER
    try:
        with conversion_report.collect() as findings:
            writer, written, stats = _python_step_to_step(src_path, out_path, on_progress, brep_writer_follows)
        # The native file has at least one solid, if only as a definition, so an empty one never replaces it.
        keep_native = refused is not None and written < max(refused.written, 1)
        why = f"it wrote {written} bodies, fewer than the {refused.written} of the native writer" if keep_native else ""
        if keep_native and not refused.written:
            why = "it wrote no body"
    except Exception as exc:  # noqa: BLE001 - the reader stops at the first entity it does not know
        if refused is None:
            conversion_report.current().absorb(findings)
            raise
        keep_native, why = True, exc
    if keep_native:
        logger.warning("STEP->STEP by way of Python failed (%s); keeping the native result", why)
        engine_record.fell_back(writer, _NATIVE_WRITER, why)
        return native(refuse_missing_bodies=False)
    conversion_report.current().absorb(findings)
    engine_record.ran(writer, stats)
    return out_path


def _python_step_to_step(
    src_path: pathlib.Path, out_path: pathlib.Path, on_progress: ProgressFn, brep_writer_follows: bool
) -> tuple[str, int, dict]:
    """Write ``out_path`` with the Python STEP writer, or, for a solid that has no form in it, with the B-rep writer.

    That one leaves out what the Python writer does write, primitives and booleans among it. So it takes over only
    when it can copy as many bodies as the Python writer wrote, and never when ``brep_writer_follows`` is False, as for
    a file too large to hold in memory. It writes to a file of its own, which replaces the one of the Python writer
    only when it has no fewer bodies.

    Returns the writer whose result it is, how many bodies that wrote, each counted once however often it is placed,
    and ``skipped``, ``total`` and ``reasons``: the bodies it left out, by kind. The findings of that writer, and of
    the reader it used, are in the report. Raises what the readers and writers raise."""
    from ada.cadit.step._not_kept import (
        bodies_for_brep_writer,
        bodies_of,
        in_words,
        left_out_by_python_writer,
    )
    from ada.cadit.step.write.stream_step_to_step import stream_step_to_step
    from ada.config import logger
    from ada.fem.formats import conversion_report

    with conversion_report.collect() as findings:
        stats = stream_step_to_step(src_path, out_path, on_progress=on_progress)
    logger.info("stream STEP->STEP (python): %s", stats)
    written = stats["emitted"]
    no_form = left_out_by_python_writer(stats, src_path) if stats.get("skipped") else {}
    if no_form:
        why = f"{stats['skipped']} of {stats['total']} solid(s) have no form in it: {stats['reasons']}"
        not_the_brep_writer = "the file is too large for the B-rep writer"
        if brep_writer_follows:
            can_copy = bodies_for_brep_writer(src_path)
            if can_copy is None or can_copy >= written:
                logger.warning("STEP->STEP: %s; falling back to the B-rep writer", why)
                engine_record.fell_back(_PYTHON_WRITER, _BREP_WRITER, why)
                # Without a number to hold it to, each placement counts as a body of its own in the copy.
                least = written if can_copy is not None else max(written, stats.get("instances", 0))
                copy = new_temp_path(suffix=".step")
                try:
                    with conversion_report.collect() as of_copy:
                        copied, lacks = _brep_step_to_step(src_path, copy, can_copy)
                    if copied >= least:
                        copy.replace(out_path)
                        conversion_report.current().absorb(of_copy)
                        return _BREP_WRITER, copied, lacks
                    not_the_brep_writer = f"the B-rep writer copied {copied} bodies, and {least} are written"
                except Exception as exc:  # noqa: BLE001 - what the Python writer wrote is still there
                    if not written:
                        raise
                    not_the_brep_writer = f"the B-rep writer failed ({exc})"
                finally:
                    copy.unlink(missing_ok=True)
                engine_record.fell_back(_BREP_WRITER, _PYTHON_WRITER, not_the_brep_writer)
            else:
                not_the_brep_writer = f"the B-rep writer would copy {can_copy} bodies, and {written} are written"
        logger.warning("STEP->STEP: %s; left out %s, as %s", why, in_words(no_form), not_the_brep_writer)
    report = conversion_report.current()
    report.absorb(findings)
    for kind, n in no_form.items():
        report.omitted("python step writer", kind, str(src_path), "the writer has no form for it", count=n)
    # A kind can be in both: a set of meshes that no reader takes, and one the writer has no form for.
    lacks = Counter(stats.get("not_read", {}))
    lacks.update(no_form)
    return _PYTHON_WRITER, written, _lacking(written, bodies_of(lacks, src_path))


def _lacking(written: int, bodies: dict[str, int]) -> dict:
    """The statistics of a result with ``written`` bodies and without ``bodies``, for the engine record."""
    skipped = sum(bodies.values())
    return {"skipped": skipped, "total": written + skipped, "reasons": bodies}


def _brep_step_to_step(src_path: pathlib.Path, out_path: pathlib.Path, can_copy: int | None) -> tuple[int, dict]:
    """Write ``out_path`` with the B-rep writer, which says nothing itself of what it leaves out: that is counted and
    reported here. ``can_copy`` is how many bodies of the source it can copy, None when that is not known.
    Returns the last two of :func:`_python_step_to_step`."""
    from ada.cadit.step._not_kept import (
        bodies_of,
        in_words,
        left_out_by_brep_writer,
        no_solids,
    )
    from ada.config import logger
    from ada.fem.formats import conversion_report

    report, subject = conversion_report.current(), str(src_path)
    solids, bodies = _copy_step_shapes(src_path, out_path)
    # A placement is a body of its own in the file, and so is each face of a B-rep that does not close.
    written = bodies if can_copy is None else min(bodies, can_copy)
    for kind, n in no_solids(src_path, solids).items():
        why = "faces that do not close, written as surfaces"
        logger.warning("STEP->STEP: %d %s of %s: %s", n, kind, src_path, why)
        report.approximated("b-rep step writer", kind, subject, why, count=n)
    if lacks := left_out_by_brep_writer(src_path):
        logger.warning("STEP->STEP: the B-rep writer left out %s of %s", in_words(lacks), src_path)
    for kind, n in lacks.items():
        report.omitted("b-rep step writer", kind, subject, "the CAD kernel does not read this", count=n)
    return written, _lacking(written, bodies_of(lacks, src_path))


def _via_ifc_to_step(
    src_path: pathlib.Path,
    on_progress: ProgressFn,
) -> pathlib.Path:
    """IFC → AP242 STEP via the native adacpp IFC B-rep reader → ng:: → STEP writer — **no OCC**.

    Only with an adacpp whose own output passes ``native_ifc_to_step_fault``, and a file it writes completely;
    otherwise the B-rep writer (``_via_ada_to_step``), which keeps exact faces, and says what it could not write.

    A native IFC advanced-B-rep reader (analytic surfaces/curves + IfcMappedItem instancing) builds
    ng:: neutral geometry which the AP242 STEP emitter re-writes (instances baked). The declared length
    unit is preserved. Falls back to the OCC path (``_via_ada_to_step``) when the native reader can't
    fully cover the file — IFC with IfcExtrudedAreaSolid / CSG / tessellated geometry, or any
    product/face left behind — so no geometry is silently lost.
    """
    from ada.cadit.step.native_ifc_to_step import (
        native_ifc_to_step,
        native_ifc_to_step_available,
    )
    from ada.config import logger

    if native_ifc_to_step_available():
        out_path = new_temp_path(suffix=".step")
        try:
            stats = native_ifc_to_step(src_path, out_path, on_progress=on_progress)
            logger.info("native IFC->STEP: %s", stats)
            engine_record.ran("adacpp:native IFC->STEP", stats)
            return out_path
        except Exception as exc:  # noqa: BLE001 - native can't cover this IFC; use the OCC writer
            logger.warning("native IFC->STEP failed or left solids out (%s); falling back to the B-rep writer", exc)
            engine_record.fell_back("adacpp:native IFC->STEP", "occ STEP writer", exc)
            pathlib.Path(out_path).unlink(missing_ok=True)
    engine_record.ran("occ STEP writer")
    return _via_ada_to_step(src_path, ".ifc", on_progress)


def _via_step_stream_to_ifc(
    src_path: pathlib.Path,
    on_progress: ProgressFn,
) -> pathlib.Path:
    """STEP → IFC4X3_ADD2 advanced B-rep — **no OCC, no ada Assembly**, bounded memory.

    Prefers the fully-native adacpp writer (``stream_step_to_ifc``): the same C++ reader the GLB/mesh
    paths use resolves each solid's analytic B-rep, emits it as an IfcAdvancedBrep (cones →
    IfcSurfaceOfRevolution, splines → IfcBSplineSurface, …) and places instances via IfcMappedItem,
    parallel across the cgroup-aware thread allotment. Lossless (every solid/face/edge analytic) and
    ifcopenshell-valid. Falls back to the per-solid Python writer (``stream_step_to_ifc``: hand-authors
    one ``ada.geom.Geometry`` per solid) when adacpp's native IFC entry point is absent. Either way the
    ifcopenshell.file only ever holds the spatial preamble, so the multi-GB assemblies that OOM/timed
    out through ``ada.from_step`` → ``to_ifc`` now stream through.
    """
    from ada.config import logger

    out_path = new_temp_path(suffix=".ifc")
    from ada.cadit.step.native_step_to_ifc import (
        native_ifc_available,
        native_step_to_ifc,
    )

    if native_ifc_available():
        try:
            stats = native_step_to_ifc(src_path, out_path, on_progress=on_progress)
            logger.info("native STEP->IFC: %s", stats)
            engine_record.ran("adacpp:native IFC writer", stats)
            return out_path
        except Exception as exc:  # noqa: BLE001 - degrade to the Python writer
            logger.warning("native STEP->IFC failed (%s); falling back to per-solid Python", exc)
            engine_record.fell_back("adacpp:native IFC writer", "python IFC writer", exc)

    from ada.cadit.step.write._solid_source import file_census, mapped_need_python
    from ada.cadit.step.write.stream_step_to_ifc import stream_step_to_ifc

    stats = stream_step_to_ifc(src_path, out_path, on_progress=on_progress)
    logger.info("stream STEP->IFC (python): %s", stats)
    census = file_census(src_path)
    # Said by the native reader, and not in its counts. The pure-Python one places them.
    if (mapped_items := getattr(census, "mapped_items", 0)) and not mapped_need_python(census):
        stats = {
            "skipped": stats["skipped"] + mapped_items,
            "total": stats["total"] + mapped_items,
            "reasons": {**stats["reasons"], "not read:MAPPED_ITEM": mapped_items},
        }
    engine_record.ran("python IFC writer", stats)
    return out_path


def _via_step_stream_to_xml(
    src_path: pathlib.Path,
    on_progress: ProgressFn,
) -> pathlib.Path:
    """STEP → Genie XML via the per-solid stream — **no OCC, no whole-model load**.

    Raw CAD B-rep has no Genie-XML concept representation, so the XML is the empty
    structural scaffold. We stream-parse the STEP to validate it reads (bounded,
    native C++ parser, no ada.geom hydrate) rather than the full ``ada.from_step``
    load that timed out the multi-GB assemblies for an empty output.
    """
    from ada.cadit.step.write.stream_step_to_xml import stream_step_to_xml
    from ada.config import logger

    out_path = new_temp_path(suffix=".xml")
    stats = stream_step_to_xml(src_path, out_path, on_progress=on_progress)
    logger.info("stream STEP->XML: %s", stats)
    return out_path


def _via_step_stream_to_mesh(
    src_path: pathlib.Path,
    source_ext: str,
    target_ext: str,
    on_progress: ProgressFn,
    *,
    step_glb_pipeline: str | None = None,
) -> pathlib.Path:
    """STEP → mesh container (``.obj`` / ``.stl``) **without building an ada
    Assembly**, bounded memory, no OCC.

    Prefers the fully-native adacpp pipeline (``stream_step_to_mesh``): the same C++
    reader + parallel libtess2 as the native GLB path, baking each placement and
    streaming triangles straight to disk — ~2.5x faster than per-solid Python on
    giant-solid / FEM-export STEP. Falls back to the per-solid Python writer
    (``stream_step_to_mesh``: tessellate one solid at a time via the active backend,
    transform per triangle-batch) when adacpp's native mesh entry point is absent.
    Either way peak memory is O(one solid's mesh), never a whole-model buffer.
    ``step_glb_pipeline`` is accepted for signature compatibility but unused.
    """
    out_path = new_temp_path(suffix=target_ext)
    fmt = target_ext.lstrip(".")
    from ada.cadit.step.native_step_to_mesh import (
        native_mesh_available,
        native_step_to_mesh,
    )
    from ada.config import logger

    if native_mesh_available():
        try:
            stats = native_step_to_mesh(src_path, out_path, fmt, on_progress=on_progress)
            engine_record.ran(f"adacpp:native {fmt} writer", stats)
            return out_path
        except Exception as exc:  # noqa: BLE001 - degrade to the Python writer
            logger.warning("native STEP->%s failed (%s); falling back to per-solid Python", fmt, exc)
            engine_record.fell_back(f"adacpp:native {fmt} writer", f"python {fmt} writer", exc)

    from ada.cadit.step.write.stream_step_to_mesh import stream_step_to_mesh

    stats = stream_step_to_mesh(src_path, out_path, fmt, on_progress=on_progress)
    engine_record.ran(f"python {fmt} writer", stats)
    return out_path


def _readable_by_ada(src_path: pathlib.Path, dropped: list[dict]) -> list[str]:
    """The names of those products the native pipeline left out that have several body items ``from_ifc`` reads"""
    names = {d["guid"]: d.get("name") or d["guid"] for d in dropped if d.get("guid")}
    if not names:
        return []
    from ada.cadit.ifc.read.left_out_products import products_of_several_items

    several = products_of_several_items(src_path, set(names))
    return [names[guid] for guid in names if guid in several]


def _via_ifc_stream_to_glb(
    src_path: pathlib.Path,
    on_progress: ProgressFn,
    *,
    glb_tess_engine: str | None = None,
    strict_tess: bool | None = None,
    force_python: bool = False,
) -> bytes | pathlib.Path:
    """IFC → GLB, fully native (adacpp ``stream_ifc_to_glb``: pure-C++ IfcResolver → libtess2 →
    merge-by-colour GLB, no ifcopenshell/OCC), with a graceful fallback to the ifcopenshell
    ``from_ifc`` → GLB path. The native GLB carries geometry + per-mesh colour + the spatial tree +
    names — viewer-equivalent (IFC property sets never live in the GLB; they are fetched on selection).
    Falls back when adacpp's native entry is absent, the run raises, it produces 0 products (e.g. an
    IFC of only tessellated face-sets the analytic resolver skips), or it leaves out a product for the
    several items of its body, which ``from_ifc`` reads.

    ``force_python`` (serializer='python') bypasses the pure-native path entirely so the chosen
    ``glb_tess_engine`` kernel actually drives the ifcopenshell import + BatchTessellator."""
    from ada.cadit.ifc.native_ifc_to_glb import (
        native_ifc_glb_available,
        native_ifc_to_glb,
    )
    from ada.config import logger

    from .takeoff import record_takeoff_from_source

    if not force_python and native_ifc_glb_available():
        try:
            out_path = new_temp_path(suffix=".glb")
            # Same track plumbing as the STEP native path: the cpp serializer parks its chosen
            # track on the tess-engine axis, and this reverses it. Without forwarding it, picking a
            # track for an IFC source ran the default and reported the caller's choice back.
            stats = native_ifc_to_glb(
                src_path,
                out_path,
                on_progress=on_progress,
                pipeline=_native_track_for_engine(glb_tess_engine),
            )
            if lacking := _readable_by_ada(src_path, stats.get("dropped") or []):
                raise RuntimeError(
                    f"{len(lacking)} product(s) of several body items are not in it: {', '.join(lacking[:5])}"
                )
            if stats.get("solids", 0) > 0:
                logger.info("native IFC->GLB: %s", stats)
                # The native route never builds an ada model -- that is what makes it fast -- so
                # the viewer's take-off has to come from a second, semantic read. Bounded by
                # source size, and never a reason for the conversion to fail: see
                # `converters/takeoff.record_takeoff_from_source`.
                record_takeoff_from_source(src_path, ".ifc")
                engine_record.ran("adacpp:native IFC->GLB", stats)
                return out_path
            logger.info("native IFC->GLB produced 0 products; falling back to from_ifc")
            engine_record.fell_back("adacpp:native IFC->GLB", "from_ifc", "0 products")
        except Exception as exc:  # noqa: BLE001
            logger.info("native IFC->GLB failed (%s); falling back to from_ifc", exc)
            engine_record.fell_back("adacpp:native IFC->GLB", "from_ifc", exc)
    if not force_python:
        engine_record.ran("from_ifc")
    return _via_ada(src_path, ".ifc", "glb", on_progress, glb_tess_engine=glb_tess_engine, strict_tess=strict_tess)


def _register_step_stream_exports() -> None:
    # STEP/STP exports that bypass the full-OCC Assembly (which OOM-kills / times
    # out on multi-GB CAD assemblies). Registered AFTER _register_ada_loadable so
    # these OVERRIDE the generic OCC registrations for STEP sources only; all other
    # ada-loadable sources keep their OCC paths.
    #
    #  • obj/stl → memory-bounded native streaming GLB, then trimesh transcode.
    #  • step    → per-solid native NGEOM stream straight into the AP242 writer
    #              (analytic B-rep incl. B-splines; no OCC, no tessellation).
    #  • ifc     → per-solid native NGEOM stream straight into the IFC4
    #              advanced-B-rep writer (analytic; no OCC, no tessellation).
    for ext in (".step", ".stp"):
        for tgt in ("stl", "obj"):

            def _h(src, on_progress, *, _ext=ext, _tgt=tgt, step_glb_pipeline=None, **_kw):
                return _via_step_stream_to_mesh(src, _ext, f".{_tgt}", on_progress, step_glb_pipeline=step_glb_pipeline)

            ConverterRegistry.register(ext, tgt, _h)

        def _h_step(src, on_progress, *, _ext=ext, **_kw):
            return _via_step_stream_to_step(src, on_progress)

        ConverterRegistry.register(ext, "step", _h_step)

        def _h_ifc(src, on_progress, *, _ext=ext, serializer=None, tessellator=None, **_kw):
            # serializer=python routes to the OCC/ifcopenshell writer; cpp (default) uses the native
            # streaming adacpp B-rep emitter. wasm serializers run client-side (never reach here).
            if _brep_writer_is_python(serializer):
                return _via_ada(src, _ext, "ifc", on_progress)
            return _via_step_stream_to_ifc(src, on_progress)

        ConverterRegistry.register(ext, "ifc", _h_ifc, options=_conversion_path_options(ext, "ifc"))

        def _h_xml(src, on_progress, *, _ext=ext, **_kw):
            return _via_step_stream_to_xml(src, on_progress)

        ConverterRegistry.register(ext, "xml", _h_xml)

        def _h_gnx(src, on_progress, *, _ext=ext, **_kw):
            # Same streamed scaffold, repacked as a workspace.
            from ada.cadit.gxml.write.write_gnx import gnx_from_genie_xml

            xml_path = _via_step_stream_to_xml(src, on_progress)
            return gnx_from_genie_xml(xml_path, new_temp_path(suffix=".gnx"))

        ConverterRegistry.register(ext, "gnx", _h_gnx)

    # IFC → STEP via the native adacpp IFC B-rep reader → ng:: → AP242 writer (no OCC). Overrides the
    # generic OCC ifc→step ONLY when the native verb is present, so older builds keep the OCC path.
    try:
        from ada.cadit.step.native_ifc_to_step import native_ifc_to_step_available

        _native_ifc2step = native_ifc_to_step_available()
    except Exception:  # noqa: BLE001
        _native_ifc2step = False
    if _native_ifc2step:

        def _h_ifc2step(src, on_progress, *, serializer=None, tessellator=None, **_kw):
            # serializer=python routes to the OCC ifc→step writer; cpp (default) uses the native
            # adacpp B-rep reader → AP242 writer where it is right, and the OCC one otherwise.
            if _brep_writer_is_python(serializer):
                return _via_ada_to_step(src, ".ifc", on_progress)
            return _via_ifc_to_step(src, on_progress)

        ConverterRegistry.register(".ifc", "step", _h_ifc2step, options=_conversion_path_options(".ifc", "step"))

    # IFC → GLB via the native adacpp IFC pipeline (no ifcopenshell/OCC), overriding the generic
    # from_ifc → GLB. Gated on the native verb; degrades to from_ifc per _via_ifc_stream_to_glb's
    # own fallback (absent verb / error / 0 products), so this is always safe to register.
    try:
        from ada.cadit.ifc.native_ifc_to_glb import native_ifc_glb_available

        _native_ifc2glb = native_ifc_glb_available()
    except Exception:  # noqa: BLE001
        _native_ifc2glb = False
    if _native_ifc2glb:

        def _h_ifc2glb(
            src, on_progress, *, glb_tess_engine=None, strict_tess=None, serializer=None, tessellator=None, **_kw
        ):
            _step_pipe, glb_tess_engine, force_python = _apply_glb_serializer(
                ".ifc",
                serializer,
                tessellator,
                step_glb_pipeline=None,
                glb_tess_engine=glb_tess_engine,
            )
            return _via_ifc_stream_to_glb(
                src,
                on_progress,
                glb_tess_engine=glb_tess_engine,
                strict_tess=strict_tess,
                force_python=force_python,
            )

        # Preserve the serializer/tessellator + engine options declared on the generic ifc→glb row.
        ConverterRegistry.register(".ifc", "glb", _h_ifc2glb, options=ConverterRegistry.options_for(".ifc", "glb"))
