"""Bake orchestrator: stream a result source into the on-disk artefact set."""

from __future__ import annotations

import os
import pathlib
from collections import defaultdict
from dataclasses import dataclass
from dataclasses import field as dc_field
from typing import Callable, Iterable

import numpy as np

from .beam_compact import (
    BEAM_SOLID_FORMATS,
    BeamSolidInstances,
    write_beam_solids_compact,
)
from .beam_solids import (
    write_beam_solids_elements,
    write_beam_solids_glb,
    write_beam_solids_warp,
)
from .fields import (
    ElementFieldBlobWriter,
    FieldBlobWriter,
    write_element_field_blob_streaming,
    write_field_blob_streaming,
)
from .manifest import _infer_analysis_kind, build_manifest, write_manifest_tree
from .mesh import (
    _compute_topology,
    write_element_properties,
    write_mesh_edges,
    write_mesh_elements,
    write_mesh_glb,
    write_mesh_line_edges,
)
from .mode_normalization import (
    DEFAULT_TARGET_FRACTION,
    is_translation_free,
    mode_scale_factor,
    peak_translation,
    reference_length,
    translation_columns,
)
from .protocol import FEAStreamReader
from .readers import make_stream_reader
from .specs import ElementFieldArtefactMeta, FieldArtefactMeta
from .statics import STATICS_FILENAME, Statics, check_model, write_statics
from .step_subset import normalize_steps, restrict_to_steps


def _normalization_fraction(normalize_modes: bool | float) -> float | None:
    """``normalize_modes`` as a target fraction, or None when off."""
    if normalize_modes is True:
        return DEFAULT_TARGET_FRACTION
    if normalize_modes is False or normalize_modes is None:
        return None
    fraction = float(normalize_modes)
    if not fraction > 0.0:
        raise ValueError(f"normalize_modes must be True, False or a positive fraction, got {normalize_modes!r}")
    return fraction


def _try_solid_beams(reader: FEAStreamReader, method: str, fmt: str = "mesh"):
    """Ask a reader for beam solids, naming the extruder and the artefact
    format only if it listens.

    ``try_solid_beams`` is an optional part of the reader protocol and readers
    live outside this package (a third-party one registered via
    ``register_stream_reader``). Introspecting rather than passing blind keeps
    a reader that predates ``method`` -- or ``format`` -- working on its own
    default instead of failing the whole bake on an unexpected keyword.

    A reader that ignores ``format`` hands back a
    :class:`~.specs.SolidBeamMesh` whatever was asked for, so the caller
    branches on what it GOT rather than on what it wanted; the warning here
    is so the smaller artefact's absence is not a silent one.
    """

    import inspect

    fn = reader.try_solid_beams
    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):  # builtins / C callables have no signature
        params = {}
    var_kw = any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values())
    takes_method = "method" in params or var_kw
    takes_format = "format" in params or var_kw

    kwargs = {}
    if takes_method:
        kwargs["method"] = method
    elif method != "procedural":
        from ada.config import get_logger

        get_logger().warning(
            "beam-solid method %r ignored: %s.try_solid_beams takes no method",
            method,
            type(reader).__name__,
        )
    if takes_format:
        kwargs["format"] = fmt
    elif fmt != "mesh":
        from ada.config import get_logger

        get_logger().warning(
            "beam-solid format %r ignored: %s.try_solid_beams takes no format; baking the mesh artefacts",
            fmt,
            type(reader).__name__,
        )
    return fn(**kwargs)


def bake_fea_artefacts_from_source(
    src_path: os.PathLike,
    out_dir: os.PathLike,
    *,
    src_key: str = "",
    source_sha256: str | None = None,
    legacy_glb_url_template: str | None = None,
    include_beam_solids: bool = True,
    beam_solid_method: str = "procedural",
    beam_solid_format: str = "compact",
    steps: Iterable[int | float] | None = None,
    on_progress: "ProgressCallback | None" = None,
    steps_hint: str | None = None,
    lazy_combinations: bool = True,
    on_artefact: Callable[[pathlib.Path], None] | None = None,
    partial_manifests: bool = False,
    stamp_extra: dict | None = None,
    write_source_index: bool = True,
) -> "BakeResult":
    """End-to-end bake from a source file path. Picks the right
    reader for the extension and drives the streaming bake. Raises
    ``ValueError`` for unsupported extensions; the caller (REST
    endpoint, CLI, tests) is responsible for the policy decision of
    when to surface that vs route to a different code path.

    ``steps``, ``on_progress``, ``steps_hint``, ``on_artefact``, ``partial_manifests``
    and ``stamp_extra``: see :func:`bake_artefacts`. The reader is opened on ``steps`` already, so a SIN is
    read for those cases only.

    ``lazy_combinations`` (default on), with ``steps`` None: a source that stores
    its basic load cases and leaves its combinations as recipes (see
    :func:`~.readers.lazy_base_steps`) is baked for the stored cases only -- the
    "base bake" -- and the manifest lists the combinations as
    ``combination_steps`` for :mod:`.combine` to materialise on request. Off, or
    for any other source, every step is baked as before.

    ``write_source_index`` (default on): a ``.sin`` source's record index is written beside
    the bake and listed as the manifest's ``source_index`` (see :func:`_write_source_index`)."""

    from .readers import open_sin_source

    src_path = pathlib.Path(src_path)
    src = src_key or src_path.stem
    # A SIN is opened once: its record index, its lazy-case plan and the reader all come from
    # this one open file (the reader owns and closes it).
    sin = open_sin_source(src_path)
    try:
        source_index = _write_source_index(src_path, out_dir, on_artefact, sin=sin) if write_source_index else None
        if steps is None and lazy_combinations:
            from .readers import lazy_base_steps

            base = lazy_base_steps(src_path, sin=sin)
            if base is not None:
                steps = base
                steps_hint = steps_hint or LAZY_BASE_HINT
        reader = make_stream_reader(src_path, steps=steps, sin=sin)
    except BaseException:
        if sin is not None:
            sin.close()
        raise
    with reader:
        return bake_artefacts(
            reader,
            out_dir,
            src=src,
            source_sha256=source_sha256,
            legacy_glb_url_template=legacy_glb_url_template,
            include_beam_solids=include_beam_solids,
            beam_solid_method=beam_solid_method,
            beam_solid_format=beam_solid_format,
            steps=steps,
            on_progress=on_progress,
            steps_hint=steps_hint,
            on_artefact=on_artefact,
            partial_manifests=partial_manifests,
            stamp_extra=stamp_extra,
            source_index=source_index,
        )


def _write_source_index(src_path: pathlib.Path, out_dir, on_artefact, sin=None) -> dict | None:
    """A Sesam SIN's record index beside the bake (``fea.sin_index.bin``), emitted first: a
    browser that later bakes one case of this source on request opens it from there instead
    of scanning the whole file (:mod:`ada.fem.formats.sesam.results.sin_index`). Other
    formats have none; a SIN whose index cannot be built bakes without one.

    ``sin``: the file the bake reads, open already: the index is built from it (and it is
    left open, as it was) instead of from another open of the file."""
    if src_path.suffix.lower() != ".sin":
        return None
    try:
        from ada.fem.formats.sesam.results.sin_index import write_index_artefact
        from ada.fem.formats.sesam.results.sin_reader import open_sin

        pathlib.Path(out_dir).mkdir(parents=True, exist_ok=True)
        if sin is not None:
            written = _index_of_open(sin, out_dir, write_index_artefact)
        else:
            with open_sin(str(src_path)) as opened:
                written = write_index_artefact(opened, out_dir)
    except Exception:  # noqa: BLE001 - an optimisation for later readers, never a failed bake
        from ada.config import get_logger

        get_logger().warning("SIN record index not written for %s", src_path.name, exc_info=True)
        return None
    if written is None:
        return None
    path, entry = written
    if on_artefact is not None:
        on_artefact(path)
    return entry


def _index_of_open(sin, out_dir, write):
    """``write(sin, out_dir)``, leaving ``sin`` with the superelements it had decoded: indexing
    decodes every one (when adacpp does not build the index), and a bake that reads one
    superelement should not hold every other one's pointer tables while it runs."""
    decoded = set(sin.super_elements)
    active = sin._active_iref
    try:
        return write(sin, out_dir)
    finally:
        for iref in set(sin.super_elements) - decoded:
            if iref != active:
                del sin.super_elements[iref]


#: The ``baked_steps_hint`` of a lazy base bake: what a viewer that does not
#: know ``combination_steps`` shows beside the cases it cannot find.
LAZY_BASE_HINT = "Load combinations are computed on request; open the result in a current viewer to see them."


#: The ``baked_steps_hint`` of a bake that holds its first stored case only and
#: lists the others (``lazy_steps``) to be baked on request.
LAZY_STEPS_HINT = "Other result cases are baked on request: select one in the step picker of a current viewer."


def _combination_steps(reader, baked_steps, step_names, result_cases, lazy_steps=None) -> list[dict] | None:
    """The ``combination_steps`` entries for the combinations ``baked_steps`` left out,
    and for the stored cases in ``lazy_steps`` (see :func:`~.combine.stored_case_entry`),
    in case-number order."""
    if baked_steps is None:
        return None
    from .combine import combination_entry, stored_case_entry

    baked = {float(v) for v in baked_steps}
    entries = []
    for n in lazy_steps or ():
        if float(n) not in baked:
            entries.append(stored_case_entry(n, name=(step_names or {}).get(int(n))))
    try:
        offered = reader.try_combination_recipes()
    except (AttributeError, NotImplementedError):
        offered = None
    if offered and offered.get("recipes"):
        makeups = {
            int(c["n"]): c.get("makeup") for c in (result_cases or []) if isinstance(c, dict) and c.get("combination")
        }
        stored = {float(n) for n in lazy_steps or ()}
        for n, (complex_, terms) in sorted(offered["recipes"].items()):
            if float(n) in baked or float(n) in stored or not terms:
                continue
            entries.append(
                combination_entry(
                    n,
                    complex_,
                    terms,
                    complex_basics=offered.get("complex_cases") or (),
                    baked=baked_steps,
                    name=(step_names or {}).get(int(n)),
                    makeup=makeups.get(int(n)),
                )
            )
    entries.sort(key=lambda e: int(e["n"]))
    return entries or None


def _write_statics_of(reader, geom, path: pathlib.Path) -> dict:
    """Write what acts on the model in each static case (:mod:`.statics`), checked, and return its manifest entry; a
    file that says why not for a reader that has none, or when it could not be read or written down."""
    read = getattr(reader, "try_statics", None)
    statics = None
    if read is not None:
        try:
            statics = read(geom)
            if statics is not None:
                check_model(statics, geom)
                return write_statics(statics, path)
        except Exception as why:  # noqa: BLE001 - a source this cannot be read from is still a result to show
            from ada.config import get_logger

            get_logger().warning("statics not read: %s", why, exc_info=True)
            reason = f"the loads and masses could not be read: {type(why).__name__}: {why}"
            return write_statics(Statics(not_covered=reason), path)
    return write_statics(Statics(not_covered="not read from this kind of result"), path)


#: ``on_progress(done, total, label)``: ``done`` of ``total`` units of work
#: finished, ``label`` naming the one that just did.
ProgressCallback = Callable[[int, int, str], None]


class _Progress:
    """Counts finished units and hands each one to the caller's callback."""

    def __init__(self, callback: ProgressCallback | None, total: int) -> None:
        self._callback = callback
        self.total = int(total)
        self.count = 0

    def done(self, label: str) -> None:
        self.count += 1
        if self._callback is not None:
            self._callback(self.count, self.total, label)


def _value(step_value: float) -> str:
    """A step value as a label: ``12`` rather than ``12.0``."""
    v = float(step_value)
    return str(int(v)) if v.is_integer() else f"{v:g}"


@dataclass
class _NodalJob:
    """One nodal field to write, with its mode-normalization state if it has one."""

    spec: object
    path: pathlib.Path
    transform: Callable | None = None
    factors: dict = dc_field(default_factory=dict)
    peaks: dict = dc_field(default_factory=dict)


def _finish_nodal(job: _NodalJob, meta, target_fraction, ref_length, reference_peak):
    if job.transform is not None:
        factors = job.factors
        meta.mode_normalization = {
            "method": "max_translation",
            "target_fraction": target_fraction,
            "reference_length": ref_length,
            "reference_peak": reference_peak,
            "factors": [factors[i] for i in sorted(factors)],
            # Modes with no translation of their own (e.g. beam torsion), scaled like the
            # largest mode so their round-off stays invisible.
            "translation_free": sorted(i for i, p in job.peaks.items() if is_translation_free(p, reference_peak)),
        }
    return meta


def _write_fields_step_major(reader, nodal_jobs, elem_specs, elem_paths, progress: _Progress):
    """Write every field blob at once, one step of all of them at a time.

    Each field's own iterator is advanced one step per round, so a reader that
    decodes a step for all its fields (and keeps it until the next step is
    asked for) decodes each step once. Every blob receives exactly the steps it
    would have received field by field, in the same order: the files are
    byte-identical to the field-major bake's. A field with fewer steps than the
    others (a property field has one) simply finishes early.
    """
    writers: list = []
    try:
        for job in nodal_jobs:
            writers.append(FieldBlobWriter(job.spec, job.path, job.transform))
        for es, path in zip(elem_specs, elem_paths):
            writers.append(ElementFieldBlobWriter(es, path))
        iters = [iter(reader.iter_field_steps(job.spec.name)) for job in nodal_jobs]
        iters += [iter(reader.iter_element_field_steps(es)) for es in elem_specs]
        live = list(zip(writers, iters))
        while live:
            label = None
            still = []
            for writer, it in live:
                sv = next(it, None)
                if sv is None:
                    continue
                writer.add(sv)
                if label is None:
                    label = f"step {_value(sv.step_value)}"
                still.append((writer, it))
            live = still
            if label is not None:
                progress.done(label)
        metas = [w.finish() for w in writers]
    finally:
        for w in writers:
            w.close()
    return metas[: len(nodal_jobs)], metas[len(nodal_jobs) :]


@dataclass
class BakeResult:
    out_dir: pathlib.Path
    manifest_path: pathlib.Path
    mesh_glb_path: pathlib.Path
    field_blob_paths: list[pathlib.Path] = dc_field(default_factory=list)


def bake_artefacts(
    reader: FEAStreamReader,
    out_dir: os.PathLike,
    *,
    src: str = "",
    source_sha256: str | None = None,
    legacy_glb_url_template: str | None = None,
    nodal_only: bool = True,
    include_element_fields: bool = True,
    include_beam_solids: bool = True,
    beam_solid_method: str = "procedural",
    beam_solid_format: str = "compact",
    on_artefact: Callable[[pathlib.Path], None] | None = None,
    normalize_modes: bool | float = False,
    steps: Iterable[int | float] | None = None,
    on_progress: ProgressCallback | None = None,
    steps_hint: str | None = None,
    partial_manifests: bool = False,
    stamp_extra: dict | None = None,
    lazy_steps: Iterable[int] | None = None,
    source_index: "dict | Callable[[], dict | None] | None" = None,
    mesh_artefacts: bool = True,
    partial_manifest_interval: float = 0.0,
) -> BakeResult:
    """Drive the streaming bake end-to-end.

    ``normalize_modes``: scale every eigenmode's displacement so its
    largest translation is a fixed fraction of the model's bounding-box
    diagonal, with a solver-independent sign (see
    :mod:`.mode_normalization`). ``True`` uses the default fraction
    (0.1); a float sets it. Solvers normalize eigenvectors differently,
    so without this one physical mode bakes at several different
    amplitudes -- and sometimes the opposite sign -- depending on which
    solver computed it. The per-mode factors go into the manifest
    (``mode_normalization``), so the raw values remain ``baked / factor``.
    Static fields and non-displacement fields are never touched.

    Nodal fields produce one AFBL blob each. Element fields (gauss /
    element_nodal) produce one AFEL blob per (field, element-type);
    these are grouped under one manifest record per logical field
    with ``per_type`` buckets. Set ``include_element_fields=False``
    to skip the element-field emission entirely — useful for tests
    that only exercise the nodal path.

    ``nodal_only`` is kept as a backwards-compat alias: when True,
    ``iter_field_steps`` callers still drop non-nodal specs (the
    nodal blob writer can't handle them). Element fields flow
    through the new ``iter_element_field_steps`` path instead.

    Set ``include_beam_solids=False`` to skip section-profile
    tessellation while retaining the line mesh and its result fields.
    This is useful for lightweight or headless bakes, and for native
    geometry environments where beam-solid generation is unavailable.

    ``beam_solid_method`` picks how those solids are built:
    ``"procedural"`` (default) sweeps the sampled section outline with
    numpy — no CAD kernel, ~2 orders of magnitude faster per beam —
    and falls back to OCC per beam for tapered / swept / revolved
    beams, beams with booleans, and profiles it cannot sample.
    ``"occ"`` puts every beam through the kernel. It is forwarded only
    to readers whose ``try_solid_beams`` accepts it, so a third-party
    reader that predates the kwarg keeps working on its own default.

    ``beam_solid_format`` picks what is WRITTEN once they are built:

    * ``"compact"`` (default) — one ``fea.beam_solids.compact.bin``
      (AFBS): the per-section outline table plus 56 bytes per beam,
      which the viewer expands in a worker into the same vertex,
      index, draw-range and warp buffers the mesh artefacts carry. An
      order of magnitude smaller, and the bake never builds the big
      buffers at all. Beams the procedural extruder cannot take have
      no generator to ship, so they are dropped (counted under
      ``compact-unsupported[...]``) and render as lines.
    * ``"mesh"`` — ``fea.beam_solids.glb`` + the AFBV warp and AFEM
      element sidecars, the pre-AFBS output, with every beam in it
      (tapered and boolean ones via the OCC fallback).

    Like ``beam_solid_method`` it is forwarded only to readers that
    accept it, and the bake branches on the object it gets back rather
    than on what it asked for.

    ``on_artefact``: optional sink invoked with each artefact file's
    path *immediately after it is fully written* (the manifest last).
    It lets a caller ship each file as it lands — e.g. the in-browser
    bake uploads and then unlinks each blob, so the output tree never
    has to reside whole in wasm memory before a zip. Manifest
    construction reads only in-memory metas (never the blob bytes), so
    a sink that deletes the file after shipping it is safe. The
    returned ``BakeResult`` still lists every path; whether those
    files survive on disk is the sink's choice.

    ``steps``: bake only these steps, named by value -- for a Sesam result the
    result-case numbers. None (the default) bakes every step. The fields then
    carry just those steps, in ascending order, and the manifest lists them
    under ``baked_steps`` (absent from a whole bake). The reader is narrowed by
    :func:`~.step_subset.restrict_to_steps`: a reader that can skip the other
    steps does (the SIN stream reader); any other still reads them and the bake
    passes on only the chosen ones. A step the source does not have is a
    ValueError. Case lists (``result_cases``), names and groups are not
    narrowed: they describe the source, not the bake. An empty ``steps`` bakes
    the geometry only: the mesh and its sidecars, the beam solids, the sets and
    the property fields, no result field, and ``baked_steps: []`` in the
    manifest; a reader that can (the SIN stream reader) then reads no result
    records at all.

    ``steps_hint``: with ``steps``, one line from the caller on how to get the
    steps it left out baked (a command, say), kept in the manifest as
    ``baked_steps_hint`` for the viewer to show where it says a step is not
    baked. Ignored for a whole bake.

    ``on_progress(done, total, label)``: called as each unit of field-writing
    work finishes, with ``total`` fixed before the first. The unit is a step of
    every field when the reader decodes whole steps (``step_major_bake``, see
    below) -- ``label`` is then ``"step 12"`` -- and one step of one field
    otherwise (``"<field> step 12"``). The mesh, edges and beam solids come
    before the first unit and are not counted.

    A reader that sets ``step_major_bake = True`` decodes a step once for all
    its fields; the bake then feeds every field blob a step at a time instead of
    completing them one field after another, so each step is decoded once
    rather than once per field. Skipped when ``on_artefact`` is given, since
    every blob then completes at the very end. The bytes written are the same
    either way.

    ``partial_manifests``: write (and emit) a PRELIMINARY manifest as soon as the
    mesh artefacts and beam solids are out -- before any field is read -- and
    again as each field completes: the compact index of what is written so far,
    ``preliminary: true``, ``pending_fields`` naming the rest, and a stamp saying
    ``preliminary`` with ``n_fields_ready`` / ``n_fields_total``. The final
    manifest replaces it at the end. With a deferred reader (the SIN materialise
    path, see ``readers._make_sin_reader``) the first one goes out before the
    fields are even decoded, so a caller shipping each emitted file (the worker's
    uploader) lets a viewer draw the model long before the bake ends. Implies the
    field-by-field order. ``stamp_extra``: merged into every stamp written (the
    worker records its job id, which the API reads to tell a running bake's
    preliminary manifest from an abandoned one).

    ``lazy_steps`` (with ``steps``): stored result cases the bake leaves out on
    purpose, to be baked on request. Each is listed in ``combination_steps`` as
    the trivial recipe ``1.0 x`` itself, ``stored: true`` and ``needs_raw`` (its
    values are in no baked stride), so whatever materialises a raw combination --
    the server's ``fea_case`` job, or a browser baking from the source -- bakes it
    from the source records into a case overlay (:func:`~.combine.stored_case_entry`).
    The base manifest is never rewritten for it: the overlay, written last, is the
    unit a viewer merges. A step in both ``steps`` and ``lazy_steps`` is baked.

    ``source_index``: the manifest's ``source_index`` entry, when the caller wrote the
    source's record index beside the bake (:mod:`ada.fem.formats.sesam.results.sin_index`) -- or a
    callable that writes it and returns that entry, called once the model (the mesh and the
    first preliminary manifest) is out, so writing it never delays the model.

    ``mesh_artefacts=False``: the fields only -- the mesh geometry is read, its artefacts (GLB,
    edge and element sidecars, element properties) are not written. For a bake of one case
    of a base bake that already shipped them (:func:~.combine.materialise_case_from_reader).

    ``partial_manifest_interval``: with ``partial_manifests``, re-write the manifest as a field
    completes at most once per this many seconds (0, the default: after every field)."""

    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    baked_steps: list[int | float] | None = None
    if steps is not None:
        reader = restrict_to_steps(reader, steps)
        baked_steps = [int(v) if v.is_integer() else v for v in normalize_steps(steps)]
    elif lazy_steps:
        raise ValueError("lazy_steps needs steps: a bake of every step leaves none to bake on request")

    def emit(path: pathlib.Path) -> None:
        if on_artefact is not None:
            on_artefact(path)

    geom = reader.read_mesh_geometry()

    # One topology walk feeds three writers (GLB faces, edge sidecar,
    # element sidecar). Each writer used to walk per-element shapes
    # independently — for a 100k-element mesh the savings from a
    # single pass are non-trivial and the AFEM ranges have to come
    # out of the same iteration order as the GLB faces or selection
    # would target the wrong triangles.
    if mesh_artefacts:
        topology = _compute_topology(geom)

        mesh_glb_path = out_dir / "fea.mesh.glb"
        write_mesh_glb(geom, mesh_glb_path, faces=topology.faces)
        emit(mesh_glb_path)

        # Element edges (deduped) — frontend renders them as a
        # LineSegments overlay sharing the mesh's position attribute,
        # so the wireframe shows actual element boundaries (not the
        # arbitrary diagonals from quad-face triangulation) and follows
        # the deformation automatically.
        #
        # Less the line elements whose node-to-node line is not the element: GeniE's
        # dummy-mass beams run, node to node, from each footprint node to one COG node,
        # and drawn that way they are a web of lines into a point that the model does
        # not have (the element is a short stub; the rest is a rigid offset).
        suppressed = getattr(reader, "try_suppressed_line_edges", lambda: None)()
        mesh_edges_path = out_dir / "fea.mesh.edges.bin"
        n_edges = write_mesh_edges(geom, mesh_edges_path, edges=topology.edges, drop=suppressed)
        emit(mesh_edges_path)

        # Which of those edges are beams, so the viewer can draw them in their own
        # colour instead of losing them in the shell grid. Omitted entirely when the
        # model has no line elements.
        mesh_line_edges_path = out_dir / "fea.mesh.line_edges.bin"
        n_line_edges = write_mesh_line_edges(geom, mesh_line_edges_path, drop=suppressed)
        if n_line_edges:
            emit(mesh_line_edges_path)
        else:
            mesh_line_edges_path.unlink(missing_ok=True)
            mesh_line_edges_path = None

        # Per-element draw ranges — frontend hydrates these into
        # userdata.id_hierarchy + userdata.draw_ranges_<meshName> so the
        # FEA mesh enters the existing CustomBatchedMesh pick + highlight
        # pipeline without a parallel selection path.
        mesh_elements_path = out_dir / "fea.mesh.elements.bin"
        n_elements = write_mesh_elements(geom, mesh_elements_path, element_ranges=topology.element_ranges)
        emit(mesh_elements_path)
    else:
        # A bake for its fields alone (one case of a base bake): the mesh it would write is
        # the base bake's, already shipped -- its geometry is read, not written again.
        mesh_glb_path = out_dir / "fea.mesh.glb"
        mesh_edges_path = out_dir / "fea.mesh.edges.bin"
        mesh_line_edges_path = None
        mesh_elements_path = out_dir / "fea.mesh.elements.bin"
        n_edges = n_line_edges = n_elements = 0

    def write_partial(field_metas_done, elem_metas_done, pending: list[str] | None, n_total: int | None) -> None:
        """A preliminary manifest: the mesh artefacts written so far plus the fields
        complete so far, ``preliminary: true``. Only with ``partial_manifests``."""
        partial = build_manifest(
            src=src,
            source_sha256=source_sha256,
            mesh_geom=geom,
            mesh_glb_filename=mesh_glb_path.name,
            field_metas=list(field_metas_done),
            elem_field_metas=list(elem_metas_done),
            mesh_edges_filename=mesh_edges_path.name,
            mesh_line_edges_filename=(mesh_line_edges_path.name if mesh_line_edges_path else None),
            n_edges=n_edges,
            mesh_elements_filename=mesh_elements_path.name,
            n_elements=n_elements,
            beam_solids_glb_filename=(beam_solids_glb_path.name if beam_solids_glb_path else None),
            beam_solids_elements_filename=(beam_solids_elements_path.name if beam_solids_elements_path else None),
            beam_solids_warp_filename=(beam_solids_warp_path.name if beam_solids_warp_path else None),
            beam_solids_compact_filename=(beam_solids_compact_path.name if beam_solids_compact_path else None),
            n_beam_solids=n_beam_solids,
            n_beam_solid_verts=n_beam_solid_verts,
            n_beam_total=(solid_beams.total_beams if solid_beams is not None else 0),
            beam_solids_skip_reasons=(solid_beams.skip_reasons if solid_beams is not None else None),
            legacy_glb_url_template=legacy_glb_url_template,
            baked_steps=baked_steps,
            baked_steps_hint=steps_hint if baked_steps is not None else None,
        )
        if source_index and not callable(source_index):
            partial["source_index"] = dict(source_index)
        # ``preliminary`` (and the bake's job id) right after the stamps at the top: a
        # server that finds this manifest without its stamp (the moment between the
        # two uploads) reads its first bytes only, and must still see what it is.
        head = {k: partial.pop(k) for k in ("version", "bake_version") if k in partial}
        job_id = (stamp_extra or {}).get("job_id")
        partial = {**head, "preliminary": True, **({"bake_job_id": str(job_id)} if job_id else {}), **partial}
        if pending is not None:
            partial["pending_fields"] = list(pending)
        extra = {**(stamp_extra or {}), "preliminary": True, "n_fields_ready": len(partial["fields"])}
        if n_total is not None:
            extra["n_fields_total"] = n_total
        for path in write_manifest_tree(partial, out_dir, stamp_extra=extra):
            emit(path)

    # Mesh first: with ``partial_manifests`` the model can be drawn from here on --
    # the mesh and its sidecars are written and emitted -- so a preliminary manifest
    # naming them goes out before a single field is read (with a deferred reader,
    # before the fields are even decoded), and before the beam solids are built.
    beam_solids_glb_path = beam_solids_elements_path = beam_solids_compact_path = None
    beam_solids_warp_path = None
    n_beam_solids = n_beam_solid_verts = 0
    solid_beams = None
    if partial_manifests:
        write_partial([], [], None, None)
    if callable(source_index):
        # Written now, the model already shipped: the manifests from here on list it.
        source_index = source_index()

    # Mass, loads and reactions of the static cases (AFST). Before the fields: a deferred
    # reader closes its source once it has read those. A bake of one case of a base bake
    # leaves it out like the mesh: the base bake's holds every case.
    statics_entry = None
    if mesh_artefacts:
        statics_path = out_dir / STATICS_FILENAME
        statics_entry = _write_statics_of(reader, geom, statics_path)
        emit(statics_path)

    # Beam-solid mesh — optional, depends on whether the reader has
    # section + axis info per beam (SIF via FEAResultStreamAdapter
    # today). Skipped silently when the reader returns None: the
    # frontend reads the manifest and falls back to line-only beam
    # rendering when ``beam_solids_url`` is absent.
    beam_solids_glb_path: pathlib.Path | None = None
    beam_solids_elements_path: pathlib.Path | None = None
    beam_solids_compact_path: pathlib.Path | None = None
    n_beam_solids = 0
    solid_beams = None
    if beam_solid_format not in BEAM_SOLID_FORMATS:
        raise ValueError(f"unknown beam-solid format {beam_solid_format!r}; expected one of {BEAM_SOLID_FORMATS}")
    if include_beam_solids:
        try:
            solid_beams = _try_solid_beams(reader, beam_solid_method, beam_solid_format)
        except (AttributeError, NotImplementedError):
            pass
    beam_solids_warp_path: pathlib.Path | None = None
    n_beam_solid_verts = 0
    if isinstance(solid_beams, BeamSolidInstances):
        # AFBS — the outline table plus one 56-byte record per beam. The
        # viewer's worker expands it into precisely the three buffers the
        # branch below writes out in full, so there is nothing else to emit:
        # the AFEM ranges and the AFBV triples both fall out of the expansion.
        beam_solids_compact_path = out_dir / "fea.beam_solids.compact.bin"
        n_beam_solids, n_beam_solid_verts = write_beam_solids_compact(solid_beams, beam_solids_compact_path)
        emit(beam_solids_compact_path)
    elif solid_beams is not None and solid_beams.triangles.size:
        beam_solids_glb_path = out_dir / "fea.beam_solids.glb"
        write_beam_solids_glb(solid_beams, beam_solids_glb_path)
        emit(beam_solids_glb_path)
        beam_solids_elements_path = out_dir / "fea.beam_solids.elements.bin"
        n_beam_solids = write_beam_solids_elements(solid_beams, beam_solids_elements_path)
        emit(beam_solids_elements_path)
        # AFBV warp mapping — every solid vertex's parent beam
        # endpoints + axial parameter. Skip when the reader didn't
        # populate the vertex_* arrays (defensive: the SIF adapter
        # always does, but a future reader might omit it).
        if solid_beams.vertex_node0.size:
            beam_solids_warp_path = out_dir / "fea.beam_solids.warp.bin"
            n_beam_solid_verts = write_beam_solids_warp(solid_beams, beam_solids_warp_path)
            emit(beam_solids_warp_path)
        # AFEG element-boundary wireframe for the solid mesh. Without
        # this the beam solids render as one continuous tube — see the
        # writer docstring for the boundary-edge rules.
        # No beam-solid section outline. It drew the perimeter and end seams of
        # each extruded section, which is tessellation rather than mesh: the FE
        # model has no such edges, and a beam's mesh line is its element line
        # whether or not a section is drawn around it. The viewer stopped
        # consuming it; writing it was ~58 KB per bake of nothing.
        pass

    # And again with the beam solids, which take a while on a deck of many beams:
    # the viewer swaps its beam lines for them when this one lands.
    if partial_manifests and (beam_solids_compact_path or beam_solids_glb_path):
        write_partial([], [], None, None)

    field_metas: list[FieldArtefactMeta] = []
    blob_paths: list[pathlib.Path] = []
    target_fraction = _normalization_fraction(normalize_modes)
    ref_length = reference_length(geom.points) if target_fraction else 0.0

    def _normalizes(spec) -> bool:
        return target_fraction is not None and spec.category == "displacement" and _infer_analysis_kind(spec) == "eigen"

    # A first, read-only pass: every mode's peak translation. A factor needs the largest of them to
    # tell a translation-free mode (round-off) from a real one -- across ALL the result's eigenmode
    # fields, since some readers (Code_Aster's) give each mode a field of its own, and within a
    # one-step field the largest mode is always the mode itself.
    mode_peaks: dict[str, dict[int, float]] = {}
    for spec in reader.field_specs():
        if (nodal_only and spec.support != "nodal") or not _normalizes(spec):
            continue
        columns = translation_columns(spec.components)
        mode_peaks[spec.name] = {
            sv.step_index: peak_translation(np.asarray(sv.values, dtype=float).reshape(spec.n_points, -1), columns)
            for sv in reader.iter_field_steps(spec.name)
        }
    reference_peak = max((p for peaks in mode_peaks.values() for p in peaks.values()), default=0.0) or None

    # What to write: one AFBL blob per nodal field, one AFEL blob per (element
    # field, element type). Planned in full before anything is written, so the
    # number of units of work is known before the first one finishes.
    nodal_jobs: list[_NodalJob] = []
    for spec in reader.field_specs():
        if nodal_only and spec.support != "nodal":
            continue
        job = _NodalJob(spec=spec, path=out_dir / f"fea.{spec.name}.bin")
        if _normalizes(spec):
            columns = translation_columns(spec.components)
            job.peaks = mode_peaks.get(spec.name, {})
            factors = job.factors

            def _normalize(step_index, values, _cols=columns, _factors=factors, _ref=reference_peak):
                factor = mode_scale_factor(values, geom.points, _cols, ref_length, target_fraction, _ref)
                _factors[step_index] = factor
                return values * factor

            job.transform = _normalize
        nodal_jobs.append(job)

    elem_specs: list = []
    if include_element_fields:
        # Best-effort: a reader that hasn't implemented the
        # element-field protocol yet (returns from a Protocol stub or
        # raises NotImplementedError) just contributes no element
        # buckets. Surface AttributeError as the explicit signal so
        # other failures still bubble up.
        try:
            elem_specs = list(reader.element_field_specs())
        except (AttributeError, NotImplementedError):
            elem_specs = []
    # Filename includes elem_type so each (field, type) bucket
    # gets a distinct file the frontend can range-fetch.
    elem_paths = [out_dir / f"fea.{es.name}.{es.elem_type}.elements.bin" for es in elem_specs]

    # Step by step, every field at once -- when the reader decodes a step for
    # all its fields together (``step_major_bake``) and no caller is waiting to
    # ship each blob the moment it is complete (``on_artefact``: all blobs are
    # completed together at the end this way, which would defeat a sink that
    # exists to keep only one on disk at a time). Otherwise field by field, as
    # the bake always did. The bytes are the same either way.
    step_major = bool(getattr(reader, "step_major_bake", False)) and on_artefact is None and not partial_manifests
    progress = _Progress(
        on_progress,
        (
            max((s.n_steps for s in [*(j.spec for j in nodal_jobs), *elem_specs]), default=0)
            if step_major
            else sum(j.spec.n_steps for j in nodal_jobs) + sum(es.n_steps for es in elem_specs)
        ),
    )

    elem_field_metas: list[ElementFieldArtefactMeta] = []
    if step_major:
        metas, elem_field_metas = _write_fields_step_major(reader, nodal_jobs, elem_specs, elem_paths, progress)
        for job, meta in zip(nodal_jobs, metas):
            field_metas.append(_finish_nodal(job, meta, target_fraction, ref_length, reference_peak))
            blob_paths.append(job.path)
            emit(job.path)
        for path in elem_paths:
            blob_paths.append(path)
            emit(path)
    else:
        # With ``partial_manifests``, the preliminary manifest is re-written as each
        # field completes (an element field once every one of its element-type
        # blobs has), so a viewer adds fields as they land. The index is small
        # (field metadata only; the per-element tables are content-addressed
        # sidecars written once), so re-writing it per field costs little.
        elem_count: dict[str, int] = defaultdict(int)
        for es in elem_specs:
            elem_count[es.name] += 1
        field_names = [j.spec.name for j in nodal_jobs] + list(dict.fromkeys(es.name for es in elem_specs))

        last_partial = [float("-inf")]

        def field_done() -> None:
            if not partial_manifests:
                return
            import time

            # At most one re-written manifest per ``partial_manifest_interval`` seconds: on a
            # large model the index, re-split and re-serialised per field, cost more than the
            # fields themselves. The final manifest follows regardless.
            now = time.monotonic()
            if now - last_partial[0] < partial_manifest_interval:
                return
            last_partial[0] = now
            seen: dict[str, int] = defaultdict(int)
            for em in elem_field_metas:
                seen[em.spec.name] += 1
            complete = [em for em in elem_field_metas if seen[em.spec.name] == elem_count[em.spec.name]]
            done = {m.spec.name for m in field_metas} | {em.spec.name for em in complete}
            write_partial(field_metas, complete, [n for n in field_names if n not in done], len(field_names))

        for job in nodal_jobs:
            meta = write_field_blob_streaming(
                reader,
                job.spec,
                job.path,
                step_transform=job.transform,
                on_step=lambda sv, _name=job.spec.name: progress.done(f"{_name} step {_value(sv.step_value)}"),
            )
            field_metas.append(_finish_nodal(job, meta, target_fraction, ref_length, reference_peak))
            blob_paths.append(job.path)
            emit(job.path)
            field_done()
        for es, blob_path in zip(elem_specs, elem_paths):
            em = write_element_field_blob_streaming(
                reader,
                es,
                blob_path,
                on_step=lambda sv, _name=es.name: progress.done(f"{_name} step {_value(sv.step_value)}"),
            )
            elem_field_metas.append(em)
            blob_paths.append(blob_path)
            emit(blob_path)
            field_done()

    # What each element IS (type, material, section, thickness), for the viewer's
    # Selected Object panel; the property tables go in the manifest. Only from a
    # reader that knows (the Sesam ones). After the fields, not with the mesh: the
    # thickness comes from a property field, and asking for it first would make a
    # deferred reader decode every field before the mesh could be shipped.
    element_props = getattr(reader, "try_element_properties", lambda: None)() if mesh_artefacts else None
    element_props_path = None
    if element_props is not None:
        element_props_path = out_dir / "fea.mesh.element_props.bin"
        write_element_properties(element_props, element_props_path)
        emit(element_props_path)

    # History output — time series at monitored points. Optional; the
    # bake tolerates readers that pre-date the method (AttributeError)
    # and readers that simply have no history data for this source
    # (None return).
    try:
        history = reader.try_history_records()
    except (AttributeError, NotImplementedError):
        history = None

    # CAD↔FEA lineage. Pulled from a format-specific sidecar (e.g.
    # ``<name>.adapy_fem.json`` for code_aster) that adapy's FEM
    # writer stamps at deck-write time. Readers that don't implement
    # the method, or sources without an adapy-written sidecar, just
    # produce no lineage and the manifest entry is omitted.
    try:
        lineage = reader.try_lineage()
    except (AttributeError, NotImplementedError):
        lineage = None

    # FEA input concepts (masses / BCs / load scenarios). Same sidecar
    # source as lineage — present only when adapy wrote the deck (the
    # .rmed itself has no inputs). Readers that pre-date the method, or
    # sources without a v5 sidecar, contribute nothing and the manifest
    # key is omitted.
    try:
        fem_concepts = reader.try_fem_concepts()
    except (AttributeError, NotImplementedError):
        fem_concepts = None

    # FEM node/element sets -> manifest groups (Scene > FEM groups picker, and the
    # Outliner's Groups branch). Sesam decks (SIF/SIN) report their TDSETNAM /
    # GSETMEMB sets; a reader without the method contributes nothing.
    try:
        groups = reader.try_groups()
    except (AttributeError, NotImplementedError):
        groups = None

    # What the deck calls each result case; a reader without the method leaves
    # the steps labelled by value, as before.
    try:
        step_names = reader.try_step_names()
    except (AttributeError, NotImplementedError):
        step_names = None

    # And every case it offers, stored or superposed.
    try:
        result_cases = reader.try_result_cases()
    except (AttributeError, NotImplementedError):
        result_cases = None

    manifest = build_manifest(
        src=src,
        source_sha256=source_sha256,
        mesh_geom=geom,
        mesh_glb_filename=mesh_glb_path.name,
        field_metas=field_metas,
        elem_field_metas=elem_field_metas,
        mesh_edges_filename=mesh_edges_path.name,
        mesh_line_edges_filename=(mesh_line_edges_path.name if mesh_line_edges_path else None),
        n_edges=n_edges,
        mesh_elements_filename=mesh_elements_path.name,
        n_elements=n_elements,
        element_props_filename=element_props_path.name if element_props_path is not None else None,
        element_props_tables=element_props["tables"] if element_props is not None else None,
        history=history,
        beam_solids_glb_filename=(beam_solids_glb_path.name if beam_solids_glb_path else None),
        beam_solids_elements_filename=(beam_solids_elements_path.name if beam_solids_elements_path else None),
        beam_solids_warp_filename=(beam_solids_warp_path.name if beam_solids_warp_path else None),
        beam_solids_compact_filename=(beam_solids_compact_path.name if beam_solids_compact_path else None),
        n_beam_solids=n_beam_solids,
        n_beam_solid_verts=n_beam_solid_verts,
        n_beam_total=(solid_beams.total_beams if solid_beams is not None else 0),
        beam_solids_skip_reasons=(solid_beams.skip_reasons if solid_beams is not None else None),
        lineage=lineage,
        fem_concepts=fem_concepts,
        groups=groups,
        step_names=step_names,
        result_cases=result_cases,
        legacy_glb_url_template=legacy_glb_url_template,
        baked_steps=baked_steps,
        baked_steps_hint=steps_hint if baked_steps is not None else None,
        combination_steps=_combination_steps(reader, baked_steps, step_names, result_cases, lazy_steps),
    )
    if source_index:
        # The source's record index, written beside the manifest (sesam.results.sin_index):
        # a later reader of the same source opens it from there instead of scanning it.
        manifest["source_index"] = dict(source_index)
    if statics_entry is not None:
        manifest["statics"] = statics_entry
    # The manifest goes out as a compact index plus its sidecars (per-field
    # element tables, sets, node ids, the freshness stamp), emitted in write
    # order: sidecars, manifest, stamp -- see write_manifest_tree. The inline
    # dict is dropped as soon as it is written; nothing below needs it.
    written = write_manifest_tree(manifest, out_dir, stamp_extra=stamp_extra)
    del manifest
    manifest_path = out_dir / "fea.manifest.json"
    for path in written:
        emit(path)

    return BakeResult(
        out_dir=out_dir,
        manifest_path=manifest_path,
        mesh_glb_path=mesh_glb_path,
        field_blob_paths=blob_paths,
    )
