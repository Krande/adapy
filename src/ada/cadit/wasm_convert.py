"""Single-source conversion dispatch for the WASM / pyodide engine.

The browser Web Worker (``src/frontend/.../pyodide_worker.js``) and the node
sweep driver (``scripts/testing/pyodide-test/wasm_sweep_driver.js``) used to each carry
their own copy of this logic in embedded Python strings — and drifted (the same
bugs had to be fixed in both). The conversion logic is adapy's, not the host's,
so it lives here, shipped in the pyodide wheel. Each host now only does the
genuinely host-specific work — boot pyodide, install the wheels/packages, move
bytes — then calls :func:`run`.

The host is responsible for having installed the right stack before calling
(numpy/Pillow always; trimesh+pyquaternion for any ada import; adacpp+adapy for
CAD; ifcopenshell for ifc source/target; h5py for FEA). ``run`` assumes its
dependencies are importable and raises a normal Python exception otherwise,
which the host surfaces as a failed conversion.

Everything is lazily imported so importing this module is cheap and safe.

Progress: :func:`run` and :func:`run_stream` take ``on_progress(stage, fraction)``, which
the browser worker posts to the page as it goes (reading → building the scene →
tessellating N objects → writing the output → done). See :mod:`ada.cadit.wasm_progress`
for the throttling and monotonic rules every report goes through.
"""

from __future__ import annotations

import io
import os
import pathlib
import tempfile

from ada.cadit.wasm_progress import ConversionProgress, as_progress

# Mesh containers trimesh round-trips (glb is a valid source too: glb→obj/stl).
_MESH_EXTS = {"obj", "stl", "ply", "gltf", "dae", "off", "glb"}
_FEA_EXTS = {"rmed", "med", "sif", "sin", "sqlite"}
_DECK_TARGETS = {"inp", "fem", "med"}

# Where the stages of an ada-loaded conversion sit on the 0..1 bar: reading the source is
# one opaque step (the readers have no hook), tessellation counts objects, and the GLB
# write closes it.
_READ_END = 0.3
_TESS_END = 0.9

_FORMAT_LABELS = {
    "sat": "SAT",
    "ifc": "IFC",
    "step": "STEP",
    "stp": "STEP",
    "fem": "FEM deck",
    "genie": "Genie XML",
    "mesh": "mesh",
    "fea": "FEA result",
    "fea_glb": "FEA result",
}


def _label(fmt: str) -> str:
    return _FORMAT_LABELS.get((fmt or "").lower(), (fmt or "source").upper())


def _read_source(fmt: str, src: str, prog: ConversionProgress, ext: str | None = None):
    """:func:`_load_assembly` between a "reading" and a "building scene" report."""
    prog(f"reading {_label(fmt)}", 0.02)
    asm = _load_assembly(fmt, src, ext)
    prog("building scene", _READ_END)
    return asm


# The extension a source class reads as when the caller has none (the class names one format; a
# FEM deck's own extension -- .inp or .fem -- comes with the source and takes precedence).
_CLASS_EXT = {"sat": ".sat", "ifc": ".ifc", "step": ".step", "stp": ".stp", "fem": ".fem", "genie": ".xml"}


def _load_assembly(fmt: str, src: str, ext: str | None = None):
    """Materialise an ada Assembly from a source file, through the loader the worker uses.

    :func:`ada.cadit.load.load_source` reads every format the same way here as on the worker. STEP
    is read with the browser's reader, ``kernel_free`` (adacpp's C++ parser, then the pure-Python
    reader, never a whole-file OCC read in the wasm heap) -- the loader's own pick under Pyodide,
    named here so a native run of this dispatcher (its tests, the parity sweeps) reads as the
    browser does.

    A FEM deck is the one format whose model differs: the browser's CAD targets (the only callers
    for a deck) get one concept object per element on top of the mesh, built here.
    """
    from ada.cadit.load import load_source, normalize_ext
    from ada.cadit.step.read.runtime import BROWSER_STEP_READER

    if fmt not in _CLASS_EXT:
        raise RuntimeError(f"wasm_convert: no loader for source format {fmt!r}")
    asm = load_source(src, normalize_ext(ext) or _CLASS_EXT[fmt], step_reader=BROWSER_STEP_READER)
    if fmt == "fem":
        asm.create_objects_from_fem()
    return asm


_NO_GEOMETRY_MSG = (
    "source contains no renderable geometry — no surfaces or solids to mesh "
    "(e.g. a wireframe/points-only or empty model)"
)


def _is_empty_scene(exc: Exception) -> bool:
    # trimesh raises ValueError("Can't export empty scenes!") when the tessellated scene has zero geometry (the
    # source had no faces/solids) and is exported straight through trimesh (OBJ/STL). The GLB path does not raise:
    # see ada.visit.glb_export.is_empty_glb.
    return isinstance(exc, ValueError) and "empty scene" in str(exc).lower()


# The native NGEOM route: serializing each object's record (counted) fills the bar to here,
# then adacpp tessellates and writes the GLB in one call that reports nothing until it returns.
_RECORDS_END = 0.6

# The worker converter's stage codes, as the browser tells them.
_WORKER_STAGE_NAMES = {"parsing": "reading", "native-ngeom-tessellating": "tessellating (native)"}


def _worker_progress(prog: ConversionProgress, lo: float, hi: float):
    """The worker converter's ``on_progress(stage, fraction)`` onto ``[lo, hi]`` of the bar,
    its stage codes told the browser's way and its own ``"ready"`` dropped (:func:`run`
    closes with ``"done"``)."""
    scaled = prog.scaled(lo, hi)

    def _report(stage, fraction=0.0, *_a, **_k) -> None:
        stage = str(stage)
        if stage != "ready":
            scaled(_WORKER_STAGE_NAMES.get(stage, stage), fraction)

    return _report


def _assembly_glb(asm, prog: ConversionProgress | None = None, meshopt: bool = True) -> bytes:
    """GLB of a loaded Assembly through adapy's one GLB export path.

    :func:`ada.visit.glb_export.export_glb` is what the worker's converter (``_export_with_ada``)
    and ``to_gltf`` call too, with the same engine selection (libtess2 wherever adacpp imports)
    and the native NGEOM-record writer first, so the browser's GLB and the worker's agree by
    construction. A bare backend tessellation is not that: a thick curved shell went through the
    backend's face sewing, which kept one face of six and left the plate to a flat fallback.

    Progress: a per-object count either way -- the record writer's walk ("preparing geometry",
    then "tessellating (native)" for adacpp's one opaque call), or the scene writer's
    tessellation when the export takes that leg instead.
    """
    from ada.cadit.ngeom.export import report_record_progress
    from ada.visit.glb_export import export_glb, is_empty_glb
    from ada.visit.render_params import RenderParams
    from ada.visit.tessellate import report_tessellation_progress

    prog = as_progress(prog)
    counted = prog.counter("preparing geometry", _READ_END, _RECORDS_END, "objects")

    def records(done: int, total: int) -> None:
        # Every record serialized: adacpp's tessellate + GLB write runs next, in one call.
        if done >= total:
            prog("tessellating (native)", _RECORDS_END)
        else:
            counted(done, total)

    with report_tessellation_progress(_tessellation_reporter(prog)), report_record_progress(records):
        out = export_glb(asm, None, params=RenderParams(stream_from_ifc_store=False), meshopt=meshopt)
    # export_glb writes a model with nothing to draw as an empty GLB. A FILE conversion of such a source is refused
    # instead: an empty file handed back, with only a log line to say why, is a silent loss.
    if is_empty_glb(out):
        raise RuntimeError(_NO_GEOMETRY_MSG)
    prog("writing GLB", _TESS_END)
    return out


def _worker_mesh(src: str, fmt: str, target: str, prog: ConversionProgress | None = None) -> bytes:
    """OBJ/STL of a Genie/SAT source through the worker's own mesh leg.

    Not via :func:`_glb_to_mesh`: the worker's Genie GLB is EXT_meshopt-compressed, which
    trimesh cannot read back, and the worker writes these targets with its own mesh leg
    anyway (the native record writer for Genie, ``to_trimesh_scene`` otherwise).
    """
    import os

    from ada.comms.rest.converters.mesh_step import _via_ada_to_trimesh

    prog = as_progress(prog)
    prog(f"reading {_label(fmt)}", 0.02)
    res = _via_ada_to_trimesh(
        pathlib.Path(src), _WORKER_GLB_SOURCE_EXT[fmt], target, _worker_progress(prog, 0.02, 0.98)
    )
    if isinstance(res, (bytes, bytearray)):
        return bytes(res)
    try:
        with open(res, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.remove(res)
        except OSError:
            pass


# Source formats whose OBJ/STL go through the worker's own mesh leg (their GLB: :func:`_assembly_glb`,
# :func:`_worker_mesh`), and the source extension those legs key their routes on.
_WORKER_GLB_SOURCE_EXT = {"genie": ".xml", "sat": ".sat"}


def _tessellation_reporter(prog: ConversionProgress):
    """The ``(done, total)`` tessellation callback: objects onto ``[_READ_END, _TESS_END]``,
    then "writing GLB" once every mesh is in the scene (the export runs after that)."""
    counted = prog.counter("tessellating", _READ_END, _TESS_END, "objects")

    def _report(done: int, total: int) -> None:
        if done >= total:
            prog("writing GLB", _TESS_END)
        else:
            counted(done, total)

    return _report


def _written_bytes(write, name: str) -> bytes:
    """What ``write(path)`` puts in a file called ``name``, in a folder of this call's own that
    is removed again (under Pyodide the file system is memory)."""
    with tempfile.TemporaryDirectory(prefix="wasm-out-") as tmp:
        path = os.path.join(tmp, name)
        write(path)
        with open(path, "rb") as fh:
            return fh.read()


#: What the last conversion of :func:`run` has to tell the user of its result (:func:`last_warnings`).
_WARNINGS: list[str] = []


def last_warnings() -> list[str]:
    """What the result of the last :func:`run` lacks of its source, or states less exactly, a line each."""
    return list(_WARNINGS)


def _write_step(asm, path: str, fmt: str | None, src: str | None) -> None:
    """``asm`` as STEP. One read from an IFC file is checked against it, as on the server: a file that lost every
    solid is an error, anything less a finding."""
    stats = asm.to_stp(path)
    if fmt == "ifc":
        from ada.cadit.ifc.store import source_ifc_file
        from ada.cadit.step.ifc_to_step_check import check_ifc_to_step

        check_ifc_to_step(source_ifc_file(asm, src), path, stats)


def _export_assembly(
    asm,
    target: str,
    fmt: str | None = None,
    prog: ConversionProgress | None = None,
    meshopt: bool = True,
    src: str | None = None,
) -> bytes:
    """Write an Assembly to a single-blob target. ``fmt``, ``src``: the source it was read from."""
    target = target.lower()
    prog = as_progress(prog)
    if target == "glb":
        out = _assembly_glb(asm, prog, meshopt=meshopt)
    elif target in ("obj", "stl"):
        prog(f"writing {target.upper()}", _READ_END)
        try:
            data = asm.to_trimesh_scene().export(file_type=target)
        except ValueError as exc:
            if _is_empty_scene(exc):
                raise RuntimeError(_NO_GEOMETRY_MSG) from exc
            raise
        out = data.encode() if isinstance(data, str) else bytes(data)
    elif target in ("step", "stp"):
        prog("writing STEP", _READ_END)
        out = _written_bytes(lambda path: _write_step(asm, path, fmt, src), "_wasm_out.step")
    elif target == "xml":
        prog("writing Genie XML", _READ_END)
        out = _written_bytes(asm.to_genie_xml, "_wasm_out.xml")
    elif target == "gnx":
        # The Genie workspace: the same concept XML zipped with its SAT body,
        # pure python on top of the xml writer, so the browser can make it too.
        prog("writing Genie workspace", _READ_END)
        out = _written_bytes(asm.to_gnx, "_wasm_out.gnx")
    elif target == "ifc":
        prog("writing IFC", _READ_END)
        out = _written_bytes(asm.to_ifc, "_wasm_out.ifc")
    else:
        raise RuntimeError(f"wasm_convert: unsupported target {target!r}")
    if not out:
        raise RuntimeError(f"wasm_convert: produced an empty {target}")
    return out


def _step_to_glb_native(src: str, meshopt: bool = True) -> bytes | None:
    """STEP→GLB through the worker's default STEP leg (``adacpp-native``: adacpp's C++ STEP reader,
    libtess2 and the record GLB writer), or None where this adacpp lacks it."""
    import os

    from ada.cadit.step.native_step_to_glb import (
        NativeStepKnotsUnsupported,
        NativeStepUnitUnsupported,
        native_adacpp_available,
        native_step_to_glb,
    )
    from ada.core.file_system import new_temp_path

    if not native_adacpp_available():
        return None
    out_path = new_temp_path(suffix=".glb")
    try:
        try:
            native_step_to_glb(src, out_path, meshopt=meshopt)
        except (NativeStepUnitUnsupported, NativeStepKnotsUnsupported) as exc:
            # B-splines whose knots are implied, which the native reader misreads. Or, only with an
            # adacpp older than 0.58.5 (the browser's base image ships 0.58.5+): a
            # length unit that native writer can't scale (inch, a conversion-based millimetre).
            # The streaming pipeline -- the worker's fallback too -- reads it and keeps the same
            # viewer GLB structure (the OCAF path below has no id_hierarchy).
            from ada.cadit.step.stream_to_glb import stream_step_to_glb
            from ada.config import logger

            logger.info("wasm_convert: %s; using the streaming STEP->GLB pipeline", exc)
            stream_step_to_glb(src, out_path, tolerant=True)
        with open(out_path, "rb") as fh:
            return fh.read()
    except Exception as exc:  # noqa: BLE001 - the OCAF path below is the fallback, as on the worker
        from ada.config import logger

        logger.warning("wasm_convert: native STEP->GLB failed (%r); using the OCAF path", exc)
        return None
    finally:
        try:
            os.remove(out_path)
        except OSError:
            pass


def _step_to_glb(data: bytes) -> bytes:
    """STEP→GLB fallback: straight through the backend's OCAF pipeline (no ada loader).

    NOT ``read_step_bytes`` + ``write_glb_bytes``: those drop every colour between them
    (the plain STEPControl_Reader has no XCAF layer, so STYLED_ITEM is never read, and the
    writer builds a document with no ColorTool), yielding a GLB with zero materials that the
    viewer paints in its own default grey. ``step_bytes_to_glb_bytes`` keeps the OCAF document
    from reader to writer, so names, the assembly tree and colours survive into the materials.
    """
    import ada.cad

    backend = ada.cad.select_backend(prefer="adacpp")
    return backend.step_bytes_to_glb_bytes(data)


def _ifc_to_glb(src: str, prog: ConversionProgress | None = None) -> bytes:
    """IFC→GLB fallback: ifcopenshell geometry iterator → trimesh GLB."""
    import ifcopenshell
    import ifcopenshell.geom
    import numpy as np
    import trimesh

    from ada.cadit.ifc.store import open_ifc_file

    prog = as_progress(prog)
    prog("reading IFC (ifcopenshell)", 0.02)
    ifc = open_ifc_file(src)
    settings = ifcopenshell.geom.settings()
    try:
        settings.set("use-world-coords", True)
    except Exception:
        pass
    iterator = ifcopenshell.geom.iterator(settings, ifc)
    scene = trimesh.Scene()
    n = 0
    if iterator.initialize():
        while True:
            try:
                shape = iterator.get()
                geom = shape.geometry
                verts = np.asarray(geom.verts, dtype=np.float32).reshape(-1, 3)
                faces = np.asarray(geom.faces, dtype=np.int32).reshape(-1, 3)
                if faces.size:
                    scene.add_geometry(
                        trimesh.Trimesh(vertices=verts, faces=faces, process=False),
                        node_name=(getattr(shape, "name", None) or shape.guid or f"m{n}"),
                    )
                    n += 1
            except Exception:
                pass
            try:
                # The iterator's own percentage of the products it walks.
                done = float(iterator.progress()) / 100.0
            except Exception:  # noqa: BLE001 - an iterator without progress() still converts
                done = 0.0
            prog("tessellating (ifcopenshell)", _READ_END + (_TESS_END - _READ_END) * done, f"{n} shapes")
            if not iterator.next():
                break
    if n == 0:
        raise RuntimeError("no meshable geometry produced from this IFC")
    prog("writing GLB", _TESS_END)
    buf = io.BytesIO()
    scene.export(buf, file_type="glb")
    return buf.getvalue()


def _to_glb(
    fmt: str, src: str, prog: ConversionProgress | None = None, meshopt: bool = True, ext: str | None = None
) -> bytes:
    """Produce GLB for a geometry source via its most reliable path."""
    prog = as_progress(prog)
    if fmt == "ifc":
        # The one GLB path, as the worker's IFC->GLB and to_gltf of an IFC-read model: the IFC
        # backend reads the file (adacpp's native reader where it covers it -- no ifcopenshell --
        # else ifcopenshell), then export_glb draws the model (the native record writer first). A
        # direct IFC->GLB tessellation here drew a different mesh from the worker's for the same
        # file. The bare ifcopenshell iterator writes no hierarchy, so it is only the fallback for
        # what adapy cannot load.
        try:
            return _export_assembly(_read_source("ifc", src, prog, ext), "glb", "ifc", prog, meshopt=meshopt)
        except Exception as exc:  # noqa: BLE001 -- any adapy failure falls back
            from ada.config import logger

            logger.warning("wasm_convert: adapy IFC path failed (%r); using the ifcopenshell fast path", exc)
            # The fallback starts over; its stages report on from where the bar is.
            return _ifc_to_glb(src, prog)
    if fmt in ("step", "stp"):
        # One call into adacpp (its native STEP->GLB, else its OCAF pipeline): it reports
        # nothing until it returns.
        prog("converting STEP → GLB (adacpp)", 0.05)
        native = _step_to_glb_native(src, meshopt=meshopt)
        if native is not None:
            return native
        with open(src, "rb") as fh:
            return _step_to_glb(fh.read())
    if fmt == "fem":
        # The worker's FEM->GLB draws the deck's mesh as read (``load_source``: no concept
        # objects; ``_apply_fem_to_objects`` skips mesh targets). Concept objects on top drew the
        # model twice over and named its elements differently from the worker's GLB.
        from ada.cadit.load import load_source, normalize_ext

        prog(f"reading {_label(fmt)}", 0.02)
        asm = load_source(src, normalize_ext(ext) or _CLASS_EXT[fmt])
        prog("building scene", _READ_END)
        return _export_assembly(asm, "glb", fmt, prog, meshopt=meshopt)
    return _export_assembly(_read_source(fmt, src, prog, ext), "glb", fmt, prog, meshopt=meshopt)


def _without_meshopt(glb: bytes) -> bytes:
    """``glb`` with its EXT_meshopt_compression buffers decoded (the record writer's GLB carries
    them; trimesh cannot read them)."""
    import os
    import struct

    n = struct.unpack_from("<I", glb, 12)[0] if len(glb) >= 20 else 0
    if b"EXT_meshopt_compression" not in glb[20 : 20 + n]:
        return glb
    from ada.core.file_system import new_temp_path
    from ada.visit.gltf.meshopt import meshopt_decompress_glb

    src, dst = new_temp_path(suffix=".glb"), new_temp_path(suffix=".glb")
    try:
        with open(src, "wb") as fh:
            fh.write(glb)
        meshopt_decompress_glb(src, dst)
        with open(dst, "rb") as fh:
            return fh.read()
    finally:
        for p in (src, dst):
            try:
                os.remove(p)
            except OSError:
                pass


def _glb_to_mesh(glb: bytes, target: str, prog: ConversionProgress | None = None) -> bytes:
    """Convert in-memory GLB to obj/stl via trimesh.

    OBJ/STL are produced through GLB rather than asm.to_trimesh_scene() because
    the latter trips trimesh's OBJ exporter on Path3D (beam wireframe) geometry
    and yields an empty scene for sources whose shapes only tessellate on the
    GLB path (e.g. the STEP stream reader). Going via GLB makes obj/stl as
    reliable as glb itself.
    """
    import trimesh

    as_progress(prog)(f"writing {target.upper()}", 0.95)
    glb = _without_meshopt(glb)
    scene = trimesh.load(io.BytesIO(glb), file_type="glb")
    if not isinstance(scene, trimesh.Scene):
        scene = trimesh.Scene(scene)
    # GLB can carry line primitives (FEM mesh edges, beam wireframes) which
    # trimesh loads as Path3D — the OBJ/STL surface exporters choke on those
    # ('Path3D' has no .visual). Drop every non-surface geometry first.
    for key in [k for k, g in scene.geometry.items() if not isinstance(g, trimesh.Trimesh)]:
        scene.delete_geometry(key)
    if len(scene.geometry) == 0:
        raise RuntimeError("no surface geometry to export (source has only line/point geometry)")
    data = scene.export(file_type=target)
    out = data.encode() if isinstance(data, str) else bytes(data)
    if not out:
        raise RuntimeError(f"produced an empty {target}")
    return out


def _convert_mesh(src: str, ext: str, target: str, prog: ConversionProgress | None = None) -> bytes:
    import trimesh

    prog = as_progress(prog)
    ext = ext.lower()
    target = (target or "glb").lower()
    prog(f"reading {ext.upper()} mesh", 0.05)
    loaded = trimesh.load(src, file_type=ext, process=False)
    scene = loaded if isinstance(loaded, trimesh.Scene) else trimesh.Scene(loaded)
    if len(scene.geometry) == 0:
        raise RuntimeError("no meshable geometry produced from this file")
    prog(f"writing {target.upper()}", 0.6)
    if target == "glb":
        buf = io.BytesIO()
        scene.export(buf, file_type="glb")
        out = buf.getvalue()
    else:
        data = scene.export(file_type=target)
        out = data.encode() if isinstance(data, str) else bytes(data)
    if not out:
        raise RuntimeError(f"mesh export produced an empty {target}")
    return out


def _zip_bake_dir(out_dir: str) -> bytes:
    """Zip a baked artefact directory (must contain fea.manifest.json)."""
    import zipfile

    names = sorted(n for n in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, n)))
    if "fea.manifest.json" not in names:
        raise RuntimeError("FEA bake produced no manifest")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for n in names:
            zf.write(os.path.join(out_dir, n), arcname=n)
    return buf.getvalue()


def _bake_dir() -> tempfile.TemporaryDirectory:
    """A bake's own output folder, removed with what is left in it when the bake ends, also on
    an error. Bakes running at the same time never see each other's files, and under Pyodide,
    where the file system is memory, nothing stays behind."""
    return tempfile.TemporaryDirectory(prefix="wasm-fea-")


#: Which result cases a browser SIN bake bakes up front (``bake_steps`` of :func:`run` /
#: :func:`run_stream`): ``"first"`` -- the mesh and the FIRST stored case, every other stored
#: case listed to be baked on request and every load combination left to be computed on
#: request (the default: a large deck's model is on screen in the time of one case, not of
#: all of them); ``"all"`` -- every stored case, the combinations left lazy, as the worker's
#: bake does; or a list of case numbers, the deck's other stored cases listed on request.
BROWSER_BAKE_STEPS = "first"


def _sin_bake_plan(reader, bake_steps=None) -> "tuple[list[int] | None, list[int], str | None]":
    """``(steps, lazy_steps, steps_hint)`` of a browser bake of a SIN stream reader.

    Cheap: the stored cases come from each RV* record's first word, read when the
    reader opened (:meth:`SinStreamReader.stored_steps`); no result value is read.
    ``steps`` None bakes every case (a deck without combinations, ``"all"``)."""
    from ada.fem.results.artefacts.bake import LAZY_BASE_HINT, LAZY_STEPS_HINT

    stored = list(reader.stored_steps())
    choice = BROWSER_BAKE_STEPS if bake_steps is None else bake_steps
    if choice == "all":
        unstored = [n for n in getattr(reader, "_offered", []) if n not in set(stored)]
        if not unstored:
            return None, [], None
        return stored, [], LAZY_BASE_HINT
    if choice == "first":
        steps = stored[:1]
    else:
        steps = sorted({int(s) for s in choice})
    lazy = [n for n in stored if n not in set(steps)]
    return steps, lazy, (LAZY_STEPS_HINT if lazy else LAZY_BASE_HINT)


class _ActivityFetcher:
    """A range fetcher that tells ``prog`` about every fetch (:meth:`ConversionProgress.heartbeat`).

    Decoding one large result case is minutes of range reads with no bake unit
    finishing in between; each read is a heartbeat, so the browser's inactivity
    timer never takes a healthy bake for a hung one, and the page shows how much
    of the source has been read.

    ``band``: ``(lo, hi)`` of the bar that reading the source fills, by the bytes read
    against the source's size -- for a bake whose reading is most of its time (a base
    bake opening a large SIN), which would otherwise hold the bar still until the first
    field is written. Without one the bar does not move on a read."""

    def __init__(self, fetcher, prog: ConversionProgress, band: tuple[float, float] | None = None) -> None:
        self._fetcher = fetcher
        self._prog = prog
        self._band = band
        self.read_bytes = 0

    def size(self) -> int:
        return self._fetcher.size()

    def fetch(self, offset: int, length: int) -> bytes:
        data = self._fetcher.fetch(offset, length)
        self.read_bytes += len(data)
        size = self._fetcher.size() or 1
        fraction = None
        if self._band is not None:
            lo, hi = self._band
            fraction = lo + (hi - lo) * min(1.0, self.read_bytes / size)
        self._prog.heartbeat(f"{self.read_bytes / 1e6:.0f} MB read, {self.read_bytes / size:.2f}x the source", fraction)
        return data

    def close(self) -> None:
        close = getattr(self._fetcher, "close", None)
        if callable(close):
            close()

    def __getattr__(self, name: str):
        return getattr(self._fetcher, name)


class _Shipper:
    """``on_artefact`` of a bake that ships each file as it lands: ``upload(name, bytes)``,
    then the file is freed from MEMFS (the manifest is built from in-memory metas and never
    re-reads a blob). ``prefix`` goes before every uploaded name (``cases/<n>-<hash8>/``).

    ``upload`` returning ``False`` says the server already holds what is being shipped (a
    case another viewer or the server stored first: HTTP 409); :attr:`exists` is then set
    and nothing more is sent. Any other failure must raise, so the bake aborts rather than
    silently dropping a file.

    An ``upload`` with ``takes_path = True`` is handed the file's PATH instead of its bytes:
    the browser worker reads it straight from MEMFS on the JS side (``pyodide.FS.readFile``)
    and posts that. Handing bytes over meant converting every artefact Python -> JS
    (``to_js``), which Pyodide refused for some field blobs ("Unknown typed array type
    'Uint8Array'"), failing the bake on its first one."""

    def __init__(self, upload, prog: ConversionProgress | None = None, prefix: str = "") -> None:
        self._upload = upload
        self._prog = prog
        self._prefix = prefix
        self.shipped: list[str] = []
        self.bytes = 0
        self.exists = False

    def ship(self, path, *, remove: bool = True) -> None:
        import os

        if self.exists:
            return
        name = os.path.basename(str(path))
        if getattr(self._upload, "takes_path", False):
            size = os.path.getsize(path)
            status = self._upload(self._prefix + name, str(path))
        else:
            with open(path, "rb") as fh:
                data = fh.read()
            size = len(data)
            status = self._upload(self._prefix + name, data)
            del data
        if status is False:
            self.exists = True
            return
        self.shipped.append(name)
        self.bytes += size
        if self._prog is not None:
            self._prog.heartbeat(f"uploaded {name}")
        if remove:
            try:
                os.remove(path)
            except OSError:
                pass

    __call__ = ship


def _register_fea_reader(ext: str) -> None:
    if (ext or "").lower().lstrip(".") == "sqlite":
        from ada.fem.formats.abaqus.results.sqlite_stream import (
            register as _register_sqlite,
        )

        # .sqlite only: the .odb reader shells out to ``abaqus python``, which
        # no browser has — registering it here would only defer the failure.
        _register_sqlite(odb=False)


def _bake_summary(shipper: _Shipper) -> str:
    import json

    if "fea.manifest.json" not in shipper.shipped:
        raise RuntimeError("FEA bake produced no manifest")
    return json.dumps(
        {
            "count": len(shipper.shipped),
            "files": shipper.shipped,
            "manifest": "fea.manifest.json",
            "bytes": shipper.bytes,
        }
    )


def _bake_sin_reader(
    reader,
    out_dir,
    src: str,
    prog: ConversionProgress,
    label: str,
    on_artefact=None,
    bake_steps=None,
    fields_from: float = 0.1,
    milestones: dict[str, float] | None = None,
):
    """A browser bake of a SIN stream reader, on par with the worker's: the mesh and a
    preliminary manifest first (``partial_manifests``), the fields as they land, the load
    combinations listed for on-request materialisation -- and, by default, the first stored
    case only, the others listed to be baked on request (:func:`_sin_bake_plan`).

    The source's record index goes out first (``fea.sin_index.bin``, the manifest's
    ``source_index``): what opening the SIN found, so a later bake of one case opens it from
    there instead of scanning the file again (:mod:`~ada.fem.formats.sesam.results.sin_index`).
    A reader opened from an index ships that index as it is, not one rebuilt from the file.

    ``fields_from``: where on the bar writing the fields starts (they fill it up to 0.98), and
    ``milestones`` where the parts before it start: a streamed bake's
    (:data:`STREAMED_SIN_MILESTONES`), whose fields are a sliver of its time."""
    milestones = milestones or {}
    from ada.fem.formats.sesam.results.sin_index import (
        INDEX_NAME,
        index_manifest_entry,
        write_index_artefact,
    )
    from ada.fem.results.artefacts import bake_artefacts

    steps, lazy, hint = _sin_bake_plan(reader, bake_steps)
    sin = getattr(reader, "sin", None)
    given = getattr(reader, "source_index", None)

    def source_index():
        # Called by the bake once the model is out (the mesh and a preliminary manifest).
        if sin is None:
            return None
        if given is not None:
            # Opened from an index (one a worker or the browser's native index builder made, or
            # an earlier bake's): the same bytes, without decoding every superelement to rebuild them.
            path = pathlib.Path(out_dir) / INDEX_NAME
            path.write_bytes(given.data)
            if on_artefact is not None:
                on_artefact(path)
            return index_manifest_entry(len(given.data))
        prog.phase("writing the record index", milestones.get("source_index"))
        written = write_index_artefact(sin, out_dir)
        if written is None:
            return None
        path, entry = written
        if on_artefact is not None:
            on_artefact(path)
        return entry

    return bake_artefacts(
        _PhasedReader(reader, prog, milestones),
        out_dir,
        src=src,
        steps=steps,
        lazy_steps=lazy,
        steps_hint=hint,
        partial_manifests=True,
        on_artefact=on_artefact,
        on_progress=prog.labelled(label, fields_from, 0.98),
        source_index=source_index,
        partial_manifest_interval=BROWSER_PARTIAL_MANIFEST_INTERVAL,
    )


#: The browser bake re-writes its preliminary manifest as fields land at most this often
#: (seconds): every field's was most of a large deck's writing time, for a viewer that adds
#: fields as fast as it can load them anyway.
BROWSER_PARTIAL_MANIFEST_INTERVAL = 3.0


def bake_fea(
    src: str, ext: str, src_key: str | None = None, on_progress=None, upload=None, bake_steps=None
) -> "bytes | str":
    """FEA result → streaming-viewer artefact tree, returned as a zip -- or, with ``upload``,
    shipped file by file as it lands (see :func:`_streamed_sin_bake_to`) and a JSON summary
    returned.

    Registers the pure-Python stdlib ``sqlite3`` stream reader for ``.sqlite``
    databases (already-converted Abaqus results) so they bake in-browser
    without a native Abaqus exporter. Native ``.odb`` conversion remains
    server-worker only (``abaqus`` capability).

    A ``.sin`` bakes like the streamed one: the mesh first, then (by default) the first
    stored case only, the others listed to be baked on request (``bake_steps``, see
    :data:`BROWSER_BAKE_STEPS`). Other formats bake every step, the load combinations of a
    deck that defines them left lazy.

    ``src_key``: the source's storage key, recorded as the manifest's ``src`` as the worker's
    bake records it. Without one the manifest names the staged file's stem, which in the
    browser is a temporary name (``input``).
    """
    from ada.fem.results.artefacts import bake_fea_artefacts_from_source

    _register_fea_reader(ext)
    prog = as_progress(on_progress)
    prog("reading FEA result", 0.02)
    with _bake_dir() as out_dir:
        shipper = _Shipper(upload, prog) if upload is not None else None
        label = "baking + uploading FEA artefacts" if shipper else "baking FEA artefacts"
        if (ext or "").lower().lstrip(".") == "sin":
            from ada.fem.formats.sesam.results.read_sin import SinStreamReader
            from ada.fem.formats.sesam.results.sin_reader import open_sin

            with SinStreamReader(open_sin(str(src))) as reader:
                _bake_sin_reader(reader, out_dir, src_key or pathlib.Path(src).stem, prog, label, shipper, bake_steps)
        else:
            bake_fea_artefacts_from_source(
                src,
                out_dir,
                src_key=src_key or "",
                on_progress=prog.labelled(label, 0.1, 0.95),
                on_artefact=shipper,
                partial_manifests=shipper is not None,
            )
        if shipper is not None:
            return _bake_summary(shipper)
        prog("zipping artefacts", 0.96)
        return _zip_bake_dir(out_dir)


def fea_result_to_glb(src: str, on_progress=None) -> bytes:
    """Sesam SIF / SIN result deck → single tessellated GLB.

    The FEAResult.to_gltf path the worker's ``_via_fea_result`` uses — distinct
    from :func:`bake_fea`, which emits the streaming-viewer artefact *tree*.
    This is the single-GLB conversion that the converter registry exposes as
    the lone target for ``.sif``/``.sin``, so the WASM engine (and the audit
    sweep) can serve those cells instead of falling back to the worker.

    Mirrors the worker's default (step, field) pick so an auto-convert produces
    something viewable. SIN uses the cheap metadata path to choose a step
    before loading, avoiding materialising every step of a many-mode deck,
    and reads that step from the same open file (keeping the first case's
    records as the open passes them), so the file is walked once.
    """
    import os

    prog = as_progress(on_progress)
    prog("reading FEA result", 0.02)
    is_sin = os.path.splitext(src)[1].lower() == ".sin"
    if is_sin:
        from ada.fem.formats.sesam.results.read_sin import read_sin_file, sin_metadata
        from ada.fem.formats.sesam.results.sin_index import open_sin_once

        sin, _ = open_sin_once(src, prefetch_case="first")
        try:
            meta = sin_metadata(sin)
            if not meta.fields or not meta.steps:
                raise RuntimeError("SIN result has no RV* result fields")
        except BaseException:
            sin.close()
            raise
        result = read_sin_file(sin, step=int(meta.steps[0]))  # closes sin
    else:
        from ada.fem.formats.sesam.results.read_sif import read_sif_file

        result = read_sif_file(src)

    return _fea_result_glb_bytes(result, prog)


def _fea_result_glb_bytes(result, prog: ConversionProgress | None = None) -> bytes:
    """Tessellate a :class:`FEAResult`'s first (step, field) to a single GLB.
    Shared by the path-based and streamed SIN→GLB entrypoints."""
    as_progress(prog)("tessellating result mesh", 0.6)
    steps = result.get_steps()
    fields = result.get_results_grouped_by_field_value()
    if not steps:
        raise RuntimeError("FEA result contains no steps to render")
    if not fields:
        raise RuntimeError("FEA result contains no nodal/element fields to render")

    field = next(iter(fields.keys()))
    out = _written_bytes(lambda path: result.to_gltf(path, step=int(steps[0]), field=field), "_wasm_fea_result.glb")
    if not out:
        raise RuntimeError("FEA result GLB export produced no bytes")
    return out


def _streamed_sin_result(fetcher, step: int | None = None, *, pick_first_step: bool = False):
    """Read a Sesam SIN into a :class:`FEAResult` over a *range fetcher*
    instead of a local file — the streaming path for the browser, where a
    multi-GB SIN can't be staged in wasm memory.

    ``fetcher`` is any object exposing ``size() -> int`` and
    ``fetch(offset, length) -> bytes`` (an HTTP-``Range`` / ``fetch`` reader
    bridged in by the host). It feeds a ``PagedByteSource`` so only touched
    pages are pulled — the 5.4 GB file never sits in wasm memory; only the
    materialised result does.

    ``step``: read just that IRES. ``pick_first_step``: when no explicit
    step, discover and read only the first RV* step (the single-GLB path).
    Otherwise (the bake) read **all** steps. One ``SinFile`` is reused for
    discovery and the read so the page cache stays warm.
    """
    from ada.fem.formats.sesam.results.byte_source import PagedByteSource
    from ada.fem.formats.sesam.results.read_sin import (
        _read_streamed,
        stored_result_cases,
    )
    from ada.fem.formats.sesam.results.sin_reader import SinFile

    sin = SinFile(source=PagedByteSource(fetcher))
    try:
        if step is None and pick_first_step:
            steps = stored_result_cases(sin)
            if not steps:
                raise RuntimeError("SIN result has no RV* result steps")
            step = min(steps)
        return _read_streamed(sin, None if step is None else int(step), 0.0, None)
    finally:
        sin.close()


def _first_case_prefetch(bake_steps):
    """The `prefetch_case` of a base bake: its first stored case, when that is all it bakes."""
    choice = BROWSER_BAKE_STEPS if bake_steps is None else bake_steps
    return "first" if choice == "first" else None


def _stored_case_prefetch(manifest, case):
    """The `prefetch_case` of a one-case bake: that case, when it is a stored case (a
    combination is read from its basic cases' records, which it does not name)."""
    import json

    from ada.fem.results.artefacts.combine import find_combination

    try:
        doc = json.loads(manifest) if isinstance(manifest, (str, bytes, bytearray)) else manifest
        return int(case) if find_combination(doc, int(case)).get("stored") else None
    except Exception:  # noqa: BLE001 - a hint; the bake reports a bad manifest itself
        return None


def _open_streamed_sin(fetcher, prog: ConversionProgress, prefetch_case=None, index=None, read_band=None):
    """A :class:`SinStreamReader` over a range fetcher, every fetch a heartbeat.

    Opening it is one pass over the file's record index: every record's width and first
    word (its result case), read with the pointer tables and kept, so no later step sweeps
    the file for them again (see ``sin_reader._decode_type_block``).

    ``index``: the source's persisted record index (bytes, or a range fetcher of the
    ``fea.sin_index.bin`` a base bake wrote): opened from it, no pass at all. One that is
    not this source's (or unreadable) is logged and the file scanned as without one.

    ``read_band``: the part of the bar the reads fill (see :class:`_ActivityFetcher`)."""
    from ada.fem.formats.sesam.results.byte_source import PagedByteSource
    from ada.fem.formats.sesam.results.read_sin import SinStreamReader
    from ada.fem.formats.sesam.results.sin_index import read_index

    source = PagedByteSource(_ActivityFetcher(fetcher, prog, read_band), max_resident_bytes=BROWSER_PAGE_CACHE_BYTES)
    idx = None
    if index is not None:
        prog.phase("reading the record index")
        try:
            idx = read_index(index)
            # Checked here, not only where it is opened: one that is not this source's means a
            # walk, and the phase shown says so.
            idx.check(source)
        except Exception as why:  # noqa: BLE001 - IndexMismatch, or a failed fetch: scan instead
            from ada.config import logger

            logger.warning("SIN record index not used (%s); scanning the source", why)
            idx = None
    if idx is None:
        prog.phase("indexing the result records")
    return SinStreamReader(source, prefetch_case=prefetch_case, index=idx)


#: The page cache of a browser read (PagedByteSource), in the wasm heap. Small: a pass reads
#: each page about once (the pointer tables are walked in file order, a case's records page
#: by page), the worker keeps the source's pages in OPFS for the next pass, and the heap a
#: session keeps growing never shrinks.
BROWSER_PAGE_CACHE_BYTES = 64 << 20

# Where a streamed SIN base bake's parts sit on the bar. Its fields are a sliver of its time:
# timed natively on a 2.7 GB deck, walking the record index (opening the file) took ~70% of
# the bake, the mesh ~5%, writing the index ~4%, the beam solids ~17%, and the first case
# with all its fields ~2% -- so the bar no longer waits for the fields to move.

#: The part of the bar opening the source fills, by bytes read against its size (the walk
#: reads a little more than the file, so the bar reaches the top shortly before it ends).
STREAMED_SIN_READ_BAND = (0.02, 0.68)

#: Where each later part starts, by the reader call (or ``source_index``, the record index
#: written) that begins it.
STREAMED_SIN_MILESTONES = {
    "read_mesh_geometry": 0.70,
    "source_index": 0.74,
    "try_solid_beams": 0.77,
    "field_specs": 0.94,
    "element_field_specs": 0.94,
}

#: Where writing the fields starts (they fill the bar to 0.98).
STREAMED_SIN_FIELDS_FROM = 0.95


class _PhasedReader:
    """A stream reader that names, in ``prog``, the part of the bake each call is for --
    the mesh, the beam solids, the result case and field being read -- so the page (and
    every heartbeat) says what is running, not only how much has been read."""

    _PHASES = {
        "read_mesh_geometry": "reading the mesh",
        "try_solid_beams": "building the beam solids",
        "field_specs": "reading the first result case",
        "element_field_specs": "reading the first result case",
        "try_element_properties": "reading the element properties",
    }

    def __init__(self, reader, prog: ConversionProgress, milestones: dict[str, float] | None = None) -> None:
        self._reader = reader
        self._prog = prog
        # Where on the bar the part a call begins starts (STREAMED_SIN_MILESTONES).
        self._milestones = milestones or {}

    def __getattr__(self, name: str):
        import functools

        attr = getattr(self._reader, name)
        phase = self._PHASES.get(name)
        at = self._milestones.get(name)
        if name in ("iter_field_steps", "iter_element_field_steps"):

            def phase_of(arg):
                field = getattr(arg, "name", arg)
                cases = getattr(self._reader, "_steps", None) or []
                case = f"case {cases[0]}" if len(cases) == 1 else "the result cases"
                return f"reading {case}: {field}"

        elif phase is not None:

            def phase_of(_arg=None):
                return phase

        else:
            return attr

        @functools.wraps(attr)
        def call(*args, **kwargs):
            self._prog.phase(phase_of(args[0] if args else None), at)
            return attr(*args, **kwargs)

        return call

    def __enter__(self):
        return self

    def __exit__(self, *exc) -> None:
        self._reader.close()


def _streamed_sin_bake(
    fetcher, src_key: str | None = None, prog: ConversionProgress | None = None, bake_steps=None
) -> bytes:
    """Bake a SIN → streaming-viewer artefact tree (zip), reading the source
    over a range fetcher and **one step at a time**.

    Two compounding bounds keep this inside the wasm32 ceiling for an
    arbitrarily large deck: the source is range-streamed (the file never
    lands in wasm memory), and :class:`SinStreamReader` materialises only
    ~2 steps' worth of ``FEAResult`` at a time instead of the whole
    multi-step result. This buffered variant still gathers the whole
    artefact tree on MEMFS and zips it — see :func:`_streamed_sin_bake_to`
    for the per-file streaming-upload variant that bounds the output side
    too. Which cases are baked: see :data:`BROWSER_BAKE_STEPS`."""
    prog = as_progress(prog)
    prog("reading FEA result (streamed)", STREAMED_SIN_READ_BAND[0])
    with _bake_dir() as out_dir:
        with _open_streamed_sin(
            fetcher, prog, _first_case_prefetch(bake_steps), read_band=STREAMED_SIN_READ_BAND
        ) as reader:
            _bake_sin_reader(
                reader,
                out_dir,
                src_key or "remote",
                prog,
                "baking FEA artefacts",
                None,
                bake_steps,
                fields_from=STREAMED_SIN_FIELDS_FROM,
                milestones=STREAMED_SIN_MILESTONES,
            )
        prog("zipping artefacts", 0.96)
        return _zip_bake_dir(out_dir)


def _streamed_sin_bake_to(
    fetcher,
    upload,
    src_key: str | None = None,
    prog: ConversionProgress | None = None,
    bake_steps=None,
    session: bool | str = False,
    index=None,
) -> str:
    """Bake a SIN → artefact tree, shipping **each file as it lands** via
    ``upload(name, bytes)`` and freeing it from MEMFS immediately.

    The third compounding bound on top of :func:`_streamed_sin_bake`:
    range-streamed source + per-step result materialisation + **per-file
    output**. The tree never resides whole on MEMFS and is never zipped
    into a single in-memory buffer, so peak output memory is one artefact
    file (the largest single ``.bin``/``.glb``) rather than the whole tree
    plus its zip. ``upload`` is a host (JS) callback doing a synchronous
    POST of one artefact; it must raise on failure so the bake aborts
    rather than silently dropping a file.

    On par with the worker's bake: the mesh and a PRELIMINARY manifest ship before
    any result record is decoded, then each field as it lands (``partial_manifests``),
    so the host can draw the model while the bake runs. By default only the first
    stored case is baked; the others and the load combinations are listed in
    ``combination_steps`` to be baked / computed on request (:data:`BROWSER_BAKE_STEPS`,
    :func:`run_stream`'s ``fea_case``).

    Returns a small JSON summary (file count + manifest filename) — there
    is no aggregate blob to hand back, the host already has every file.

    ``index``: the source's record index, when the host has one (bytes, or a range fetcher of
    it): the SIN is opened from it instead of walked, and it is the index shipped. One that is
    not this source's is logged and the file walked as without one.
    """
    with _bake_dir() as out_dir:
        prog = as_progress(prog)
        shipper = _Shipper(upload, prog)
        prog("reading FEA result (streamed)", STREAMED_SIN_READ_BAND[0])
        reader = _open_streamed_sin(
            fetcher, prog, _first_case_prefetch(bake_steps), index, read_band=STREAMED_SIN_READ_BAND
        )
        try:
            _bake_sin_reader(
                reader,
                out_dir,
                src_key or "remote",
                prog,
                "baking + uploading FEA artefacts",
                shipper,
                bake_steps,
                fields_from=STREAMED_SIN_FIELDS_FROM,
                milestones=STREAMED_SIN_MILESTONES,
            )
        except BaseException:
            reader.close()
            raise
        if session:
            # Kept open: the cases baked next (on request, or in the background) skip opening it.
            _keep_session(src_key, fetcher, reader, session)
        else:
            reader.close()
        return _bake_summary(shipper)


#: The reader of the source this (browser) worker baked last, kept open between bakes when
#: the host asks (``session``): ``{"key": (source key, size, session), "reader": SinStreamReader}``.
#: ``session`` is the source's version (its ETag) where the host knows it, else True: a file replaced
#: by one of the same size is another source.
#: Opening a large SIN -- even from its record index -- is most of a one-case bake (the
#: mesh of every superelement, the static tables); a kept reader bakes the next case from
#: the records alone. One source at a time; a bake of another replaces it.
_SESSION: dict = {}


def _session_reader(src_key, fetcher, prog: ConversionProgress, session: bool | str = True):
    """The kept reader of ``src_key``, its byte source now reading through ``fetcher`` (a
    new request's: the last one's presigned URL may have expired), or None."""
    key = (src_key, int(fetcher.size()), session)
    if not src_key or _SESSION.get("key") != key:
        return None
    reader = _SESSION["reader"]
    reader.sin.source._fetcher = _ActivityFetcher(fetcher, prog)
    return reader


def _keep_session(src_key, fetcher, reader, session: bool | str = True) -> None:
    old = _SESSION.get("reader")
    if old is not None and old is not reader:
        close_session()
    # What the last bake decoded is not kept: the next one selects its own case.
    reader._rep = None
    reader._step_cache = None
    _SESSION.clear()
    _SESSION.update(key=(src_key, int(fetcher.size()), session), reader=reader)


def close_session() -> None:
    """Close the kept reader, if any (the host is done with this source)."""
    reader = _SESSION.pop("reader", None)
    _SESSION.clear()
    if reader is not None:
        try:
            reader.close()
        except Exception:  # noqa: BLE001 - closing a kept reader is best-effort
            pass


def _bake_case(reader, upload, manifest, case, prog: ConversionProgress) -> str:
    """One lazy case of a base bake (a stored case it left out, or a combination needing the
    raw records) baked from ``reader`` and shipped under ``cases/<n>-<recipeHash8>/``: the
    single-step blobs first, ``fea.case.json`` last, so the server's case cache only ever
    holds complete cases. Returns ``{"overlay", "case_dir", "files", "bytes",
    "already_cached"}`` as JSON; ``already_cached``: the server held the case already
    (another viewer, or the server's own job, stored it first -- first writer wins) and the
    host reads that one instead."""
    import json

    from ada.fem.results.artefacts.combine import (
        CASE_OVERLAY_NAME,
        case_dir_name,
        find_combination,
        materialise_case_from_reader,
    )

    if isinstance(manifest, (str, bytes, bytearray)):
        manifest = json.loads(manifest)
    entry = find_combination(manifest, int(case))
    case_dir = case_dir_name(entry)
    with _bake_dir() as out_dir:
        prog(f"baking step {int(entry['n'])}", 0.05)
        overlay = materialise_case_from_reader(
            _PhasedReader(reader, prog),
            manifest,
            entry,
            out_dir,
            on_progress=prog.labelled(f"baking step {int(entry['n'])}", 0.1, 0.9),
        )
        shipper = _Shipper(upload, prog, prefix=f"cases/{case_dir}/")
        names = sorted(n for n in os.listdir(out_dir) if n != CASE_OVERLAY_NAME)
        prog("uploading the step", 0.92)
        for name in [*names, CASE_OVERLAY_NAME]:
            shipper.ship(os.path.join(out_dir, name))
            if shipper.exists:
                break
    return json.dumps(
        {
            "overlay": overlay,
            "case_dir": case_dir,
            "files": shipper.shipped,
            "bytes": shipper.bytes,
            "already_cached": shipper.exists,
        }
    )


def bake_fea_case(src: str, ext: str, upload, manifest, case: int, on_progress=None) -> str:
    """:func:`_bake_case` over a staged source file (the browser's buffered path)."""
    from ada.fem.formats.sesam.results.read_sin import SinStreamReader
    from ada.fem.formats.sesam.results.sin_reader import open_sin

    if (ext or "").lower().lstrip(".") != "sin":
        raise RuntimeError(f"wasm_convert: a lazy case is baked in the browser from a .sin only, not {ext!r}")
    prog = as_progress(on_progress)
    prog("reading FEA result", 0.02)
    with SinStreamReader(open_sin(str(src))) as reader:
        return _bake_case(reader, upload, manifest, case, prog)


def run_stream(
    fmt: str,
    ext: str,
    target: str,
    fetcher,
    step: int | None = None,
    upload=None,
    src_key: str | None = None,
    on_progress=None,
    bake_steps=None,
    manifest=None,
    case: int | None = None,
    index=None,
    session: bool | str = False,
):
    """Streamed counterpart of :func:`run` — convert from a *range fetcher*
    rather than a fully-staged source file.

    Used by the browser worker for sources too large to hold in wasm memory:
    the host bridges an HTTP-``Range`` / ``fetch`` reader as ``fetcher``
    (``size()`` / ``fetch(offset, length) -> bytes``) and this streams over
    it. Supports ``fea_glb`` (Sesam ``.sin`` → single-step GLB), ``fea``
    (``.sin`` → artefact-tree bake) and ``fea_case`` (one lazy case of a base
    bake); other formats stay on the buffered :func:`run` path.

    For ``fea``: pass an ``upload(name, bytes)`` callback to stream each
    artefact file out as it bakes (returns a JSON summary string); omit it
    to get the whole tree back as a single zip (``bytes``). ``src_key``: the source's
    storage key, recorded as the manifest's ``src`` (see :func:`bake_fea`).
    ``bake_steps``: which cases are baked up front (:data:`BROWSER_BAKE_STEPS`; by
    default the first stored case, the rest listed to be baked on request).

    For ``fea_case``: ``manifest`` (the base manifest, JSON or a dict) and ``case`` (an
    entry of its ``combination_steps``: a stored case the bake left out, or a combination
    that needs the raw records) -- that one case is baked from the source records and
    shipped through ``upload`` as ``cases/<n>-<recipeHash8>/<file>``, its overlay last.
    ``upload`` returning ``False`` means the server already holds the case. Returns the
    JSON of :func:`_bake_case`. ``index``: the source's persisted record index (bytes, or a
    range fetcher of the ``fea.sin_index.bin`` the base bake wrote, its manifest's
    ``source_index``): the SIN is opened from it and only the case's records are read.
    ``session`` (True, or the source's version): keep the reader open after the bake (``fea``, ``fea_case``) and bake from the
    one kept for this source when there is one (``fea_case``): see :data:`_SESSION`.

    ``on_progress(stage, fraction)``: told as the conversion goes (see :func:`run`). Every
    range fetch is a heartbeat too (:meth:`ConversionProgress.heartbeat`), so a long
    decode of one case is never silent.
    """
    fmt = (fmt or "").lower()
    target = (target or "glb").lower()
    prog = as_progress(on_progress)
    from ada.core.heartbeat import listening

    # Long CPU-bound loops tick (ada.core.heartbeat): the page hears the bake is alive.
    with listening(prog.heartbeat):
        out = _run_stream(fmt, target, fetcher, step, upload, src_key, prog, bake_steps, manifest, case, index, session)
    prog("done", 1.0)
    return out


def _run_stream(
    fmt,
    target,
    fetcher,
    step,
    upload,
    src_key,
    prog: ConversionProgress,
    bake_steps,
    manifest,
    case,
    index=None,
    session=False,
):
    if fmt == "fea":
        if upload is not None:
            return _streamed_sin_bake_to(fetcher, upload, src_key, prog, bake_steps, session, index)
        return _streamed_sin_bake(fetcher, src_key, prog, bake_steps)
    if fmt == "fea_case":
        if upload is None or manifest is None or case is None:
            raise RuntimeError("wasm_convert: fea_case needs upload, manifest and case")
        prog("reading FEA result (streamed)", 0.02)
        reader = _session_reader(src_key, fetcher, prog, session) if session else None
        if reader is not None:
            prog.phase("reading from the open source")
        else:
            reader = _open_streamed_sin(fetcher, prog, _stored_case_prefetch(manifest, case), index)
        try:
            out = _bake_case(reader, upload, manifest, int(case), prog)
        except BaseException:
            if _SESSION.get("reader") is reader:
                _SESSION.clear()
            reader.close()
            raise
        if session:
            _keep_session(src_key, fetcher, reader, session)
        else:
            reader.close()
        return out
    if fmt == "fea_glb":
        prog("reading FEA result (streamed)", 0.02)
        return _fea_result_glb_bytes(_streamed_sin_result(fetcher, step=step, pick_first_step=True), prog)
    raise RuntimeError(f"wasm_convert: streaming source not supported for fmt={fmt!r} (only fea / fea_case / fea_glb)")


def _run(fmt: str, ext: str, target: str, src: str, src_key: str | None, prog: ConversionProgress, **fea):
    if fmt == "fea":
        return bake_fea(src, ext, src_key, on_progress=prog, upload=fea.get("upload"), bake_steps=fea.get("bake_steps"))
    if fmt == "fea_case":
        if fea.get("upload") is None or fea.get("manifest") is None or fea.get("case") is None:
            raise RuntimeError("wasm_convert: fea_case needs upload, manifest and case")
        return bake_fea_case(src, ext, fea["upload"], fea["manifest"], int(fea["case"]), on_progress=prog)
    if fmt == "fea_glb":
        return fea_result_to_glb(src, on_progress=prog)
    if fmt == "mesh":
        return _convert_mesh(src, ext, target, prog)
    if fmt == "fem" and target in _DECK_TARGETS:
        from ada.fem.formats.deck_convert import fem_deck_to_bytes

        return fem_deck_to_bytes(src, target, on_progress=prog.scaled(0.0, 0.99))
    if target == "glb":
        return _to_glb(fmt, src, prog, ext=ext)
    if target in ("obj", "stl"):
        if fmt in _WORKER_GLB_SOURCE_EXT:
            return _worker_mesh(src, fmt, target, prog)
        # obj/stl via the reliable GLB tessellation path (see _glb_to_mesh).
        # trimesh cannot decode EXT_meshopt_compression, so the GLB it re-reads stays uncompressed.
        return _glb_to_mesh(_to_glb(fmt, src, prog, meshopt=False, ext=ext), target, prog)
    # Structure-preserving writers (ifc / xml / step) keep the B-rep.
    if target not in ("step", "stp"):
        return _export_assembly(_read_source(fmt, src, prog, ext), target, prog=prog)
    from ada.cadit.step.ifc_to_step_check import findings_as_lines
    from ada.fem.formats import conversion_report

    with conversion_report.collect() as report:
        out = _export_assembly(_read_source(fmt, src, prog, ext), target, fmt, prog=prog, src=src)
    if fmt == "ifc":
        _WARNINGS.extend(findings_as_lines(report))
    return out


def run(
    fmt: str,
    ext: str,
    target: str,
    src: str,
    src_key: str | None = None,
    on_progress=None,
    upload=None,
    bake_steps=None,
    manifest=None,
    case: int | None = None,
) -> "bytes | str":
    """Convert ``src`` (a path on the pyodide FS) and return the output bytes.

    ``fmt`` is the wasm source-format class (sat/ifc/step/fem/genie/mesh/fea/
    fea_case/fea_glb); ``ext`` the source file extension; ``target`` the requested
    output format. ``src_key``: the source's storage key, which an FEA bake records as its
    manifest's ``src`` (see :func:`bake_fea`); the other formats ignore it.

    ``upload``, ``bake_steps``, ``manifest``, ``case``: an FEA bake's, as for
    :func:`run_stream` -- with ``upload`` the bake ships file by file and returns its JSON
    summary instead of a zip; ``fea_case`` bakes one lazy case.

    ``on_progress(stage, fraction)``: told as the conversion goes -- reading the source,
    building the scene, tessellating (with an ``i/N objects`` count), writing the output,
    and ``("done", 1.0)`` last. Fractions only grow and reports within a stage are
    throttled (:class:`~ada.cadit.wasm_progress.ConversionProgress`), so a host can post
    each one straight to its page.
    """
    fmt = (fmt or "").lower()
    target = (target or "glb").lower()
    prog = as_progress(on_progress)
    _WARNINGS.clear()
    from ada.core.heartbeat import listening

    with listening(prog.heartbeat):
        out = _run(
            fmt, ext, target, src, src_key, prog, upload=upload, bake_steps=bake_steps, manifest=manifest, case=case
        )
    prog("done", 1.0)
    return out
