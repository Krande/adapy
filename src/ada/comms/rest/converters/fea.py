"""FEA result decks → GLB (one (step, field) pair), FEA input-deck cross-conversion and the SIN
input-deck extraction.
"""

from __future__ import annotations

import pathlib
import re
from typing import TYPE_CHECKING

from ada.core.file_system import new_temp_path

from .keys import _FEA_RESULT_EXTS
from .registry import ConverterRegistry, ProgressFn, UnsupportedFormat, converter

if TYPE_CHECKING:
    from ada.fem.results.common import FEAResult


def _pick_default_step_field(result: "FEAResult") -> tuple[int, str]:
    """Choose a reasonable default (step, field) for a fresh SIF render.

    First step from the result's step list, first field name from the
    grouping. Caller surfaces a clean error when either list is empty
    (no result data → nothing to colorize)."""
    steps = result.get_steps()
    fields = result.get_results_grouped_by_field_value()
    if not steps:
        raise UnsupportedFormat("SIF contains no result steps to render")
    if not fields:
        raise UnsupportedFormat("SIF contains no nodal/element fields to render")
    return int(steps[0]), next(iter(fields.keys()))


def compute_fea_meta(src_path: pathlib.Path) -> dict:
    """Inspect a result deck and return a JSON-serializable description.

    Shape::
        {
            "steps": [int, ...],
            "fields": [{"name": str, "steps": [int, ...]}, ...],
            "default_step": int,
            "default_field": str,
        }

    Each field carries the list of steps it has data for, so the picker
    can disable invalid combinations. Sesam SIF typically reports every
    field at every step, but we don't assume.

    Caller is expected to run this in a threadpool — read_sif_file is
    synchronous and CPU-heavy on large decks.
    """
    from ada.fem.formats.sesam.results.read_sif import read_sif_file

    result = read_sif_file(str(src_path))
    grouped = result.get_results_grouped_by_field_value()
    steps_global = [int(s) for s in result.get_steps()]
    if not steps_global:
        raise UnsupportedFormat("SIF contains no result steps to render")
    if not grouped:
        raise UnsupportedFormat("SIF contains no nodal/element fields to render")

    fields_payload = []
    for name, datas in grouped.items():
        per_field_steps = sorted({int(d.step) for d in datas})
        fields_payload.append({"name": name, "steps": per_field_steps})

    default_step, default_field = _pick_default_step_field(result)
    return {
        "steps": steps_global,
        "fields": fields_payload,
        "default_step": int(default_step),
        "default_field": default_field,
    }


def _via_fea_result(
    src_path: pathlib.Path,
    target_format: str,
    on_progress: ProgressFn,
    *,
    step: int | None = None,
    field: str | None = None,
    source_uri: str | None = None,
    sin_index_path: str | pathlib.Path | None = None,
    sin_index_out: str | pathlib.Path | None = None,
) -> bytes:
    """Sesam SIF / SIN result deck → GLB tessellated visualisation.

    Routes by extension: ``.sif`` (text) → :func:`read_sif_file`;
    ``.sin`` (Norsam binary) → :func:`read_sin_file` (the pure-Python
    direct path, no SIF text intermediate). Both yield the same
    :class:`FEAResult` shape, then :meth:`FEAResult.to_gltf` writes a
    coloured/warped GLB. When the caller leaves step/field unset we
    fall back to the first available pair so an auto-convert at
    upload time still produces something viewable.

    ``source_uri`` (SIN only): a range-fetchable URI for the deck —
    ``open_sin`` reads pages of it straight from object storage, so a
    multi-GB deck is never downloaded in full and ``src_path`` may be an
    empty stub. The suffix routing still keys off ``src_path``.

    The SIN is opened once: the step and field are picked from the open
    file and the step is read from it. ``sin_index_path`` (SIN only): a
    local copy of the source's record index (``fea.sin_index.bin``); the
    file is opened from it without walking its pointer tables, or scanned
    when it is not this source's. ``sin_index_out``: where to write the
    index when the file was scanned from ``source_uri`` (a remote read),
    so the next read can skip the scan; a failure to write it is logged,
    never a failed conversion.
    """
    if target_format != "glb":
        raise UnsupportedFormat(f"Sesam results can only target glb, got {target_format!r}")

    on_progress("parsing", 0.10)
    is_sin = src_path.suffix.lower() == ".sin"
    if not is_sin:
        from ada.fem.formats.sesam.results.read_sif import read_sif_file

        # Bound peak RSS to one step the way the SIN path does: load only the
        # requested step (or the first step in the file when the caller didn't
        # pick one) instead of materialising every step's RV* records. The GLB
        # render only colours one (step, field); a 20-mode eigen SIF that used
        # to hit multi-GB now stays at one step's footprint.
        result = read_sif_file(str(src_path), step=(int(step) if step is not None else "first"))
        return _glb_of(result, step, field, False, on_progress)

    # ``open_sin`` routes by scheme, so a presigned URI reads pages of
    # the deck straight from object storage instead of a local copy.
    sin_src = source_uri or str(src_path)
    read = _read_sin_case(
        sin_src,
        src_path.name,
        step,
        field,
        index_path=sin_index_path,
        index_out=sin_index_out if source_uri else None,
    )
    try:
        glb = _glb_of(read.result, read.step, read.field, True, on_progress)
    except BaseException:
        read.sin.close()
        raise
    # The index, when one is to be written, only once the result and its GLB are gone: the
    # peak is the larger of the two, not their sum.
    read.finish()
    return glb


def _glb_of(result: "FEAResult", step, field, is_sin: bool, on_progress: ProgressFn) -> bytes:
    """The GLB of ``result``'s ``(step, field)`` -- the first pair when either is None."""
    on_progress("selecting-field", 0.50)
    if step is None or field is None:
        step, field = _pick_default_step_field(result)
    else:
        # Guard against a stale picker selection — the user may have
        # uploaded a new SIF under the same name. Bail with an error
        # the worker will surface to the queued job's audit row.
        available = result.get_results_grouped_by_field_value()
        if field not in available:
            # On the SIN single-step path the field name may be the
            # SIN card name (RVNODDIS, RVFORCES, RVSTRESS) — let the
            # caller's picker remap to whatever the FEAResult emits.
            if is_sin and available:
                field = next(iter(available))
            else:
                raise UnsupportedFormat(f"field {field!r} not in SIF; available: {sorted(available)}")
        if int(step) not in {int(d.step) for d in available[field]}:
            avail_steps = sorted({int(d.step) for d in available[field]})
            raise UnsupportedFormat(f"field {field!r} has no data at step {step}; available: {avail_steps}")

    on_progress("tessellating", 0.65)
    out_path = new_temp_path(suffix=".glb")
    try:
        result.to_gltf(out_path, step=int(step), field=field)
        on_progress("ready", 1.0)
        return out_path.read_bytes()
    finally:
        try:
            out_path.unlink()
        except OSError:
            pass


class _SinCaseRead:
    """One step of a SIN read from an open file. The file is closed already, unless its record
    index is still to be written (``index_out``): then it stays open until :meth:`finish`."""

    def __init__(self, sin, result, step, field, index_out: "pathlib.Path | None", identity=None) -> None:
        self.sin = sin
        self.result = result
        self.step = step
        self.field = field
        self._index_out = index_out
        self._identity = identity

    def finish(self) -> None:
        """Drop the result, write the record index when one is to be written, close the file."""
        self.result = None
        try:
            if self._index_out is not None:
                import gc

                gc.collect()  # the result's fields and mesh refer to one another
                _write_sin_index(self.sin, self._index_out, identity=self._identity)
        finally:
            self.sin.close()


def _drop_cached_pages(source, keep: "list[tuple[int, int]]") -> None:
    """Let go of the pages a range source keeps (up to its resident cap) but those holding the
    byte ranges ``keep``: an open file held on to for its index needs no others (the index is
    built from what the read kept), and the GLB is made meanwhile."""
    cache = getattr(source, "_cache", None)
    bits = getattr(source, "page_bits", None)
    if cache is None or bits is None:
        return
    wanted = {pg for lo, hi in keep for pg in range(lo >> bits, ((hi - 1) >> bits) + 1)}
    for pg in [pg for pg in cache if pg not in wanted]:
        del cache[pg]


def _indexable(sin) -> bool:
    """Whether ``sin``'s index can be built from what its read decoded. Indexing describes every
    superelement: one this read did not decode would be decoded for the index alone -- on a range
    source another pass over its pointer tables, fetched, and its tables held. A bake of the
    source writes the index instead."""
    from ada.config import logger

    undecoded = [ir for ir, b in sin.super_element_refs if sin._is_ptab(b) and ir not in sin.super_elements]
    if undecoded:
        logger.info(
            "SIN record index not written: superelement(s) %s were not read by this conversion; "
            "a bake of the source writes it",
            ", ".join(str(i) for i in undecoded),
        )
    return not undecoded


def _read_sin_case(
    sin_src: str,
    name: str,
    step: int | None,
    field: str | None,
    *,
    index_path: "str | pathlib.Path | None" = None,
    index_out: "str | pathlib.Path | None" = None,
) -> _SinCaseRead:
    """One step of a SIN, from ONE open of it, which is left open (see :class:`_SinCaseRead`).

    When the caller didn't pick a step, the cheap metadata of the open file picks one --
    avoids materialising every step's records just to throw them away (a hundreds-of-modes
    eigen deck would blow the 4 GiB worker budget). Then only that step is read, from the same
    open file: opening it again would walk its pointer tables again, which over a range source
    is most of the file. The first case's records are kept as the open passes them, so the
    usual pick (the first step) fetches nothing more.

    ``index_out`` is kept for :meth:`_SinCaseRead.finish` only when the file was scanned (not
    opened from an index)."""
    from ada.fem.formats.sesam.results.read_sin import _read_streamed, sin_metadata
    from ada.fem.formats.sesam.results.sin_index import (
        IndexMismatch,
        open_sin_once,
        read_index,
    )

    index = None
    if index_path is not None:
        try:
            index = read_index(pathlib.Path(index_path).read_bytes())
        except (OSError, IndexMismatch) as why:
            from ada.config import logger

            logger.warning("SIN record index not used (%s); scanning the source", why)
    sin, from_index = open_sin_once(sin_src, index=index, prefetch_case="first")
    # The open file holds what it took from the index; the index's own bytes are not needed.
    del index
    try:
        if step is None or field is None:
            meta = sin_metadata(sin)
            if not meta.fields or not meta.steps:
                raise UnsupportedFormat(f"SIN {name} has no RV* result fields")
            if step is None:
                step = meta.steps[0]
            if field is None:
                # Map SIN type name → FEAResult field name. read_sin
                # exposes the SIN names verbatim; the downstream
                # display layer remaps them.
                field = meta.fields[0]
        out = pathlib.Path(index_out) if index_out is not None and not from_index else None
        # Kept open past the read only to be indexed (after the GLB, see _SinCaseRead): a file
        # held open keeps its tables and cached pages while the GLB is made.
        result = _read_streamed(sin, int(step), 0.0, None, close=out is None)
        identity = None
        if out is not None:
            if _indexable(sin):
                from ada.fem.formats.sesam.results.sin_index import source_identity

                identity = source_identity(sin.source)  # its first and last pages are cached now
                # Indexing reads each superelement's PTAB preamble again: keep those pages only.
                ptabs = [(b, b + 12 + 6 * 8 + 4) for _, b in sin.super_element_refs]
                _drop_cached_pages(sin.source, ptabs)
            else:
                out = None
                sin.close()
    except BaseException:
        sin.close()
        raise
    return _SinCaseRead(sin, result, step, field, out, identity)


def _write_sin_index(sin, out: pathlib.Path, *, identity: "dict | None" = None) -> None:
    """``sin``'s record index at ``out``, from what its open read (no byte of the source is
    read again). An index is an optimisation for later reads: one that cannot be built or
    written is logged and the conversion goes on."""
    from ada.config import logger
    from ada.fem.formats.sesam.results.sin_index import build_index

    if not _indexable(sin):
        return
    # The first case's records, kept by the open for the read just done, are not in the index.
    for blocks in sin.super_elements.values():
        for block in blocks.values():
            if getattr(block, "_case_cache", None) is not None:
                block._case_cache = None
    try:
        out.write_bytes(build_index(sin, identity=identity))
    except Exception:  # noqa: BLE001 - see the docstring
        logger.warning("SIN record index not written", exc_info=True)
        try:
            out.unlink(missing_ok=True)
        except OSError:
            pass


# NOTE: _INCLUDE_RE / _inline_abaqus_includes / _find_writer_output /
# _FEM_TARGET_TO_FORMAT below are superseded by ada.fem.formats.deck_convert
# (the single source now shared with the WASM path) and are no longer called.
# Kept temporarily; safe to delete in a follow-up.
_INCLUDE_RE = re.compile(
    r"^\s*\*INCLUDE\s*,\s*INPUT\s*=\s*(.+?)\s*$",
    re.IGNORECASE,
)


def _inline_abaqus_includes(top_inp: pathlib.Path, max_depth: int = 4) -> bytes:
    """Walk an Abaqus deck and inline every ``*INCLUDE,INPUT=...``
    statement into a single self-contained ``.inp``.

    Adapy's Abaqus writer (``write_parts.py`` / ``write_main_inp.py``)
    emits a multi-file deck — the main ``model.inp`` references
    ``bulk_<part>/aba_bulk.inp`` for mesh data and
    ``core_input_files/<bc|materials|…>.inp`` for the analysis
    surfaces. That layout is correct for running an analysis; it's
    wrong for the /convert contract of "one bytes blob per derived
    key" because anyone who downloads the bytes can't satisfy the
    relative-path includes.

    Resolution is relative to the directory of the file currently
    being walked, so nested includes (a core_input_files/<step>.inp
    that itself references another file) resolve correctly. Missing
    include targets get a passthrough ``** [missing: <path>]`` line
    rather than a hard raise — the writer emits placeholders for
    sections with no data, and we don't want a missing optional
    section file to nuke the conversion.

    ``max_depth`` caps recursion in case the writer ever emits a
    pathological self-referential include chain. Four levels is
    deeper than any layout the writer produces today.
    """

    def _walk(path: pathlib.Path, depth: int) -> str:
        if depth > max_depth:
            return f"** [/convert: include depth cap reached at {path.name}]\n"
        try:
            text = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            text = path.read_text(encoding="latin-1")

        out_lines: list[str] = []
        for line in text.splitlines(keepends=True):
            m = _INCLUDE_RE.match(line.rstrip("\r\n"))
            if not m:
                out_lines.append(line)
                continue
            # Abaqus paths use backslash on Windows-style emit; both
            # POSIX (.split("/")) and backslash-only paths normalize
            # through pathlib if we replace backslashes first.
            inc_rel = m.group(1).replace("\\", "/").strip().strip('"')
            inc_path = (path.parent / inc_rel).resolve()
            if not inc_path.is_file():
                out_lines.append(f"** [/convert: missing include {inc_rel}]\n")
                continue
            out_lines.append(f"** ─── inlined: {inc_rel} ───\n")
            out_lines.append(_walk(inc_path, depth + 1))
            if not out_lines[-1].endswith("\n"):
                out_lines.append("\n")
        return "".join(out_lines)

    return _walk(top_inp, 0).encode("utf-8")


def _via_fea_to_fem(
    src_path: pathlib.Path,
    source_ext: str,
    target_ext: str,
    on_progress: ProgressFn,
) -> bytes:
    """FEA input deck → FEA input deck.

    Both sides use adapy's general FEM dispatch: ``ada.from_fem(src)``
    materialises an ``Assembly`` carrying the full ``Part.fem`` (nodes,
    elements, materials, sections, BCs, loads), then
    ``Assembly.to_fem(name, fem_format, scratch_dir)`` runs the matching
    writer.

    Caveats by target:

    * **.inp** (Abaqus) — the writer emits ``model.inp`` + a sibling
      ``bulk_<part>/aba_bulk.inp`` + ``core_input_files/<...>.inp``
      tree. We inline every ``*INCLUDE`` so the returned bytes are a
      single self-contained deck — running Abaqus on the download
      doesn't need the sibling files.
    * **.fem** (Sesam) — single-file deck; bytes are returned as-is.
    * **.med** (Code_Aster) — the mesh and its groups only. The
      ``.comm`` beside it (the analysis) is not written: the user
      didn't ask for one, and it refuses steps Code_Aster can't run.
      Honest mesh-export semantics; full multi-file deck packaging
      would be a separate zip-output target.
    """

    # Shared with the WASM path (ada.cadit.wasm_convert) — the deck-rewrite
    # logic (writer dispatch, output-file selection, *INCLUDE inlining) lives
    # in ada.fem.formats.deck_convert so server and browser can't diverge.
    from ada.fem.formats.deck_convert import fem_deck_to_bytes

    try:
        return fem_deck_to_bytes(src_path, target_ext, on_progress)
    except ValueError as exc:
        raise UnsupportedFormat(str(exc)) from exc


def _find_writer_output(
    directory: pathlib.Path,
    name: str,
    target_ext: str,
) -> pathlib.Path | None:
    """Locate the deck file an FEA writer dropped into ``directory``.

    Looks first for the exact ``{name}{target_ext}`` (lowercase
    case), then for any sibling matching ``*{target_ext}``
    case-insensitively. The fallback covers the Sesam writer's
    ``{name}T1.FEM`` convention (uppercase extension + super-element
    ``T1`` suffix) without each format needing its own special
    case here.
    """
    if not directory.is_dir():
        return None
    canonical = directory / f"{name}{target_ext}"
    if canonical.is_file():
        return canonical
    ext_lower = target_ext.lower()
    for p in directory.iterdir():
        if p.is_file() and p.suffix.lower() == ext_lower:
            return p
    return None


# Map M3 target extensions to the ``fem_format`` strings adapy's
# write-dispatcher understands. Source-side ada.from_fem auto-detects
# from the file extension so no symmetric map is needed.
_FEM_TARGET_TO_FORMAT: dict[str, str] = {
    ".inp": "abaqus",
    ".fem": "sesam",
    ".med": "code_aster",
}


def _register_fea_result_to_glb() -> None:
    for ext in _FEA_RESULT_EXTS:

        def _h(
            src,
            on_progress,
            *,
            _ext=ext,
            step=None,
            field=None,
            source_uri=None,
            sin_index_path=None,
            sin_index_out=None,
            **_kw,
        ):
            return _via_fea_result(
                src,
                "glb",
                on_progress,
                step=step,
                field=field,
                source_uri=source_uri,
                sin_index_path=sin_index_path,
                sin_index_out=sin_index_out,
            )

        ConverterRegistry.register(ext, "glb", _h)


def _register_fea_deck_pairs() -> None:
    """The FEA input-deck pairs. Registered by :func:`ada.comms.rest.converters.populate` (first on
    its list, as they were when they were decorators at import time) rather than at import, so
    importing this module registers nothing."""
    converter(
        accepts=[".inp", ".fem", ".med"],
        exports=[".inp", ".fem", ".med"],
        exclude_identity=True,
        # Schema-shipping with no entries: confirms the wire format
        # round-trips an empty options list and stays additive. Real
        # per-pair knobs (e.g. ``mesh_only``) land in a follow-up CL
        # together with the worker plumbing that forwards
        # conversion_options into the handler's kwargs (today they're
        # consumed env-var-style before convert() is invoked).
        options=[],
    )(_fea_to_fea)
    converter(".sin", "fem")(_sin_to_fem)


def _fea_to_fea(src, on_progress, *, source_ext, target_ext, **_):
    """Abaqus ↔ Sesam ↔ Code_Aster input-deck cross-conversion.

    All three formats have readers AND writers in adapy; cells where
    both ends support the same constructs (nodes, elements,
    materials, sections, BCs, loads) round-trip cleanly. Writers
    fail with adapy-internal errors on sources missing constructs
    they expect — e.g. the Sesam writer raises on inputs without a
    populated ``fem.sections`` table. Those surface as job errors in
    the conversion toast rather than being caught here, since the
    failure mode is informative and silently degrading would hide
    real adapy regressions.

    Code_Aster output is the ``.med`` (mesh + groups) only, without
    the ``.comm`` (see :func:`_via_fea_to_fem` for the rationale).
    """

    return _via_fea_to_fem(src, source_ext, target_ext, on_progress)


def _sin_to_fem(src, on_progress, **_):
    """Extract the FEM input deck SESTRA echoed into a results file.

    A SIN carries the whole input deck beside its result records; this walks
    the binary record blocks, keeps every input record verbatim and drops the
    results — extraction, not reconstruction, so nothing an object-model
    writer fails to model can be silently lost. The product is a standard
    Input Interface File a Sesam tool (or this viewer) opens directly.
    """

    on_progress("extracting input deck", 0.2)
    # Worker-only import: the slim API container imports this module for the
    # registry but cannot carry ada.fem.
    from ada.fem.formats.sesam.results.export_fem import export_fem_text

    text = export_fem_text(src)
    on_progress("writing", 0.9)
    return text.encode("ascii")
