"""FEM > Partition's server jobs: a partition run (``fem_partition``) and its mesh quality
(``fem_quality``).

The worker leg of the execution policy's ``fem_partition``, ``fem_mesh`` and ``fem_quality``
families. A queue-less server runs these very handlers in a job process (``local_runner``), so a
user's own computer needs neither a worker pool nor the browser's runtimes for them.

``fem_partition``
    The source is a specs document in the scope's storage (``{"plates": [...], "solids": [...]}``,
    JSON only, as ``hexpipe --specs`` reads it). ``conversion_options``: ``mesh`` (bool; the
    ``fem_mesh`` feature submits it true, ``fem_partition`` false), ``config`` (a
    ``HexPipeConfig`` overlay), ``subset`` (body names), ``excludes`` (an ``excludes@1``
    document), ``tag``, ``write_step`` / ``write_glb``. :mod:`ada.fem.hexpipe` partitions (and
    meshes) the bodies and publishes the run's contract files (``partition_feed.RUN_FILES``) next
    to ``job.derived_key``, which is the run's ``report.json``; ``DONE`` is written last.

``fem_partition_selection``
    The same run, its bodies taken from a SELECTION of loaded models: ``conversion_options``
    carries a normalised ``group`` (``ada.clash.group.normalise_group``), ``geometry_provider``
    and ``specs_key`` beside the run options. The members are assembled as a selection export
    assembles them, each solid body written into the specs document at ``specs_key``
    (``selection_partition``), then partitioned as above.

``fem_quality``
    The source is a run's ``mesh.vol.bin``. The job writes, at ``job.derived_key``, every element's
    scaled Jacobian, aspect ratio and inverted flag, in the mesh-vol element order the browser's
    inspector numbers them in (``ada.hexpipe/mesh-quality@1``), computed by adacpp's native module
    -- the same code as the browser's ``adacpp_meshq`` -- with a numpy fallback.
"""

from __future__ import annotations

import asyncio
import json
import posixpath
import traceback as tb_module
from typing import Any, Callable, Mapping

from ada.config import logger

from ..queue import JOB_STATUS_DONE, JOB_STATUS_ERROR, Job
from ..worker.audit import _audit_done
from ..worker.source_nodes import _SyncStorageFacade
from .registry import JobContext, SyntheticFormatHandler

FEM_PARTITION_KIND = "fem_partition"
FEM_QUALITY_KIND = "fem_quality"
#: A partition run of a selection of loaded models (``routes/fem_jobs.py``'s ``from-selection``).
FEM_PARTITION_SELECTION_KIND = "fem_partition_selection"
MESH_QUALITY_SCHEMA = "ada.hexpipe/mesh-quality@1"


class _ScopeRunStore:
    """A partition run's files in the scope's storage, beside the job's derived key: the part of
    :class:`ada.fem.hexpipe.store.FeedStore` that publishing a run writes through."""

    def __init__(self, put: Callable[[str, bytes], None], prefix: str) -> None:
        self._put = put
        self._prefix = prefix.rstrip("/")
        self.files: list[str] = []

    def put_run_file(self, run_id: str, name: str, data: bytes) -> None:
        from ..partition_feed import RUN_FILES

        if name not in RUN_FILES:
            raise ValueError(f"not a run file: {name!r}")
        self._put(f"{self._prefix}/{name}", bytes(data))
        self.files.append(name)

    def finish_run(self, run_id: str) -> None:
        from ..partition_feed import DONE

        self._put(f"{self._prefix}/{DONE}", b"")


def run_partition(
    specs: Mapping[str, Any],
    options: Mapping[str, Any],
    *,
    put: Callable[[str, bytes], None],
    run_prefix: str,
    on_progress: Callable[[str, float], None] | None = None,
) -> dict[str, Any]:
    """Partition (and, with ``options["mesh"]``, mesh) the bodies of a specs document and publish
    the run's files under ``run_prefix`` through ``put(key, bytes)``. Returns
    ``{"run_id", "files", "report"}`` (:func:`ada.fem.hexpipe.report.publish.publish_run`)."""
    from ada.fem.hexpipe import HexPipeConfig, run
    from ada.fem.hexpipe.cli import _coerce_plate, _coerce_solid
    from ada.fem.hexpipe.geom.facade import Kernel
    from ada.fem.hexpipe.report.publish import publish_run

    progress = on_progress or (lambda stage, frac: None)
    plates = [_coerce_plate(dict(x)) for x in specs.get("plates") or ()]
    solids = [_coerce_solid(dict(x)) for x in specs.get("solids") or ()]
    if not plates and not solids:
        raise ValueError("the specs document has no plates and no solids")
    cfg = HexPipeConfig.from_dict(dict(options["config"])) if options.get("config") else HexPipeConfig()
    subset = [str(s) for s in options.get("subset") or ()] or None
    mesh = bool(options.get("mesh"))
    kernel = Kernel(cfg.kernel.backend)

    progress("partition" if not mesh else "partition + mesh", 0.1)
    output = run(
        plates,
        solids,
        cfg,
        kernel=kernel,
        excludes=options.get("excludes") or None,
        subset=subset,
        mesh=mesh,
    )
    progress("publish", 0.8)
    store = _ScopeRunStore(put, run_prefix)
    run_id = posixpath.basename(run_prefix.rstrip("/")) or None
    return publish_run(
        output,
        store,  # type: ignore[arg-type] -- publishing writes through put_run_file / finish_run only
        str(options.get("tag") or "run"),
        kernel=kernel,
        run_id=run_id,
        write_step=bool(options.get("write_step", True)),
        write_glb=bool(options.get("write_glb", True)),
        scope_kind="subset" if subset else "full",
    )


def mesh_quality_doc(mesh_vol: bytes) -> dict[str, Any]:
    """Every element's quality in a ``mesh.vol.bin``, as ``ada.hexpipe/mesh-quality@1``: per block
    (file order) its type, cell, first global element and count, and the flat ``sj`` / ``ar`` /
    ``inverted`` lists over all elements."""
    import numpy as np

    from ada.fem.hexpipe.mesh.quality import element_quality
    from ada.fem.hexpipe.report.glb import decode_mesh_vol

    vol = decode_mesh_vol(mesh_vol)
    nodes = vol["nodes"]
    sj: list[np.ndarray] = []
    ar: list[np.ndarray] = []
    inv: list[np.ndarray] = []
    blocks: list[dict[str, Any]] = []
    first = 0
    for b in vol["blocks"]:
        q = element_quality(nodes, b["conn"], b["type"])
        sj.append(q["sj"])
        ar.append(q["ar"])
        inv.append(q["inverted"])
        blocks.append({"type": b["type"], "cell": b["cell"], "first": first, "count": b["count"]})
        first += b["count"]

    def cat(xs: list, dt) -> np.ndarray:
        return np.concatenate(xs).astype(dt) if xs else np.zeros(0, dtype=dt)

    sj_all, ar_all, inv_all = cat(sj, np.float64), cat(ar, np.float64), cat(inv, np.uint8)
    return {
        "schema": MESH_QUALITY_SCHEMA,
        "build": vol["header"].get("build"),
        "elements": int(first),
        "nodes": int(len(nodes)),
        "blocks": blocks,
        "sj": sj_all.tolist(),
        "ar": ar_all.tolist(),
        "inverted": inv_all.tolist(),
        "summary": {
            "inverted": int(inv_all.sum()),
            "sj_min": float(sj_all.min()) if len(sj_all) else None,
            "ar_max": float(ar_all.max()) if len(ar_all) else None,
        },
    }


async def _fail(ctx: JobContext, job: Job, stage: str, msg: str, trace: str | None = None) -> None:
    await ctx.queue.update(job.job_id, status=JOB_STATUS_ERROR, stage=stage, error=msg)
    await _audit_done(ctx.db_pool, job.job_id, "error", msg, ctx.started_at, traceback=trace)


async def _run_fem_partition(job: Job, ctx: JobContext) -> None:
    opts = dict(job.conversion_options or {})
    if not job.source_key.lower().endswith(".json"):
        await _fail(ctx, job, "read", f"a partition run reads a JSON specs document, not {job.source_key!r}")
        return
    if posixpath.basename(job.derived_key) != "report.json":
        await _fail(ctx, job, "build", "a partition run's derived key is its report.json")
        return
    try:
        specs = json.loads(await ctx.storage.get_bytes(ctx.scope, job.source_key))
    except Exception as exc:  # noqa: BLE001 -- a missing or malformed specs file is the user's to fix
        await _fail(ctx, job, "read", f"specs document {job.source_key} not readable: {exc}")
        return
    if not isinstance(specs, dict):
        await _fail(ctx, job, "read", "the specs document must be a JSON object with plates and solids")
        return

    loop = asyncio.get_running_loop()
    sync_storage = _SyncStorageFacade(ctx.storage, ctx.scope, loop)

    def _progress(stage: str, frac: float) -> None:
        try:
            asyncio.run_coroutine_threadsafe(ctx.queue.update(job.job_id, stage=stage, progress=frac), loop)
        except Exception:  # noqa: BLE001 -- progress must never sink the run
            pass

    run_prefix = posixpath.dirname(job.derived_key)
    try:
        published = await loop.run_in_executor(
            None,
            lambda: run_partition(
                specs, opts, put=lambda k, b: sync_storage.put_bytes(k, b), run_prefix=run_prefix, on_progress=_progress
            ),
        )
    except Exception as exc:  # noqa: BLE001 -- the engine's message is what the user needs
        logger.exception("worker: fem_partition failed for job %s", job.job_id)
        await _fail(ctx, job, "build", f"{type(exc).__name__}: {exc}", tb_module.format_exc())
        return
    await ctx.queue.update(
        job.job_id,
        status=JOB_STATUS_DONE,
        stage="ready",
        progress=1.0,
        error=None,
        result={"run_id": published.get("run_id"), "files": list(published.get("files") or ())},
    )
    await _audit_done(ctx.db_pool, job.job_id, "done", None, ctx.started_at)


def partition_selection(
    group: Mapping[str, Any],
    options: Mapping[str, Any],
    *,
    storage: Any,
    put: Callable[[str, bytes], None],
    run_prefix: str,
    specs_key: str,
    geometry_provider: str | None = None,
    attributes: Any = None,
    on_progress: Callable[[str, float], None] | None = None,
) -> dict[str, Any]:
    """Partition a selection: assemble the NORMALISED ``group``'s members as a selection export
    does, write each solid body into a specs document at ``specs_key``, then :func:`run_partition`
    it under ``run_prefix``. Returns ``run_partition``'s answer plus ``specs_key``, ``bodies`` and
    ``warnings`` (members and objects left out)."""
    from ..selection_export import group_selection_model
    from ..selection_partition import solid_specs_from_model

    progress = on_progress or (lambda stage, frac: None)
    progress("read selection", 0.02)
    built = group_selection_model(
        dict(group), storage=storage, geometry_provider=geometry_provider, attributes=attributes, action="try again"
    )
    progress("solids", 0.06)
    specs, solid_warnings = solid_specs_from_model(built.model)
    put(specs_key, json.dumps(specs).encode("utf-8"))
    published = run_partition(specs, options, put=put, run_prefix=run_prefix, on_progress=on_progress)
    return {
        **published,
        "specs_key": specs_key,
        "bodies": [s["name"] for s in specs["solids"]],
        "warnings": list(built.warnings) + solid_warnings,
    }


async def _run_fem_partition_selection(job: Job, ctx: JobContext) -> None:
    from ..selection_export import SelectionExportError
    from .export_selection import _attribute_lookup

    opts = dict(job.conversion_options or {})
    group = opts.get("group")
    specs_key = str(opts.get("specs_key") or "")
    if not isinstance(group, dict) or not group.get("members") or not specs_key.endswith(".json"):
        await _fail(ctx, job, "read", f"{FEM_PARTITION_SELECTION_KIND} needs 'group' and 'specs_key' in its options")
        return
    if posixpath.basename(job.derived_key) != "report.json":
        await _fail(ctx, job, "build", "a partition run's derived key is its report.json")
        return

    loop = asyncio.get_running_loop()
    # A group's provider-published members are read through the scope's grants.
    sync_storage = _SyncStorageFacade(ctx.storage, ctx.scope, loop, ctx.db_pool)
    attributes = _attribute_lookup(ctx)

    def _progress(stage: str, frac: float) -> None:
        try:
            asyncio.run_coroutine_threadsafe(ctx.queue.update(job.job_id, stage=stage, progress=frac), loop)
        except Exception:  # noqa: BLE001 -- progress must never sink the run
            pass

    try:
        published = await loop.run_in_executor(
            None,
            lambda: partition_selection(
                group,
                opts,
                storage=sync_storage,
                put=lambda k, b: sync_storage.put_bytes(k, b),
                run_prefix=posixpath.dirname(job.derived_key),
                specs_key=specs_key,
                geometry_provider=opts.get("geometry_provider") or None,
                attributes=attributes,
                on_progress=_progress,
            ),
        )
    except SelectionExportError as exc:
        # The selection's own problem (not found, no solid body): worded for the user.
        await _fail(ctx, job, "read", str(exc))
        return
    except Exception as exc:  # noqa: BLE001 -- the engine's message is what the user needs
        logger.exception("worker: %s failed for job %s", FEM_PARTITION_SELECTION_KIND, job.job_id)
        await _fail(ctx, job, "build", f"{type(exc).__name__}: {exc}", tb_module.format_exc())
        return
    await ctx.queue.update(
        job.job_id,
        status=JOB_STATUS_DONE,
        stage="ready",
        progress=1.0,
        error=None,
        result={
            "run_id": published.get("run_id"),
            "files": list(published.get("files") or ()),
            "specs_key": specs_key,
            "bodies": published.get("bodies") or [],
            "warnings": published.get("warnings") or [],
        },
    )
    await _audit_done(ctx.db_pool, job.job_id, "done", None, ctx.started_at)


async def _run_fem_quality(job: Job, ctx: JobContext) -> None:
    try:
        data = await ctx.storage.get_bytes(ctx.scope, job.source_key)
    except Exception as exc:  # noqa: BLE001
        await _fail(ctx, job, "read", f"mesh {job.source_key} not readable: {exc}")
        return
    loop = asyncio.get_running_loop()
    try:
        await ctx.queue.update(job.job_id, stage="quality", progress=0.3)
        doc = await loop.run_in_executor(None, lambda: mesh_quality_doc(data))
    except Exception as exc:  # noqa: BLE001
        logger.exception("worker: fem_quality failed for job %s", job.job_id)
        await _fail(ctx, job, "quality", f"{type(exc).__name__}: {exc}", tb_module.format_exc())
        return
    try:
        await ctx.queue.update(job.job_id, stage="upload", progress=0.9)
        await ctx.storage.put_bytes(
            ctx.scope, job.derived_key, json.dumps(doc).encode("utf-8"), content_encoding="gzip"
        )
    except Exception as exc:  # noqa: BLE001
        logger.exception("worker: fem_quality upload failed for job %s", job.job_id)
        await _fail(ctx, job, "upload", str(exc), tb_module.format_exc())
        return
    await ctx.queue.update(job.job_id, status=JOB_STATUS_DONE, stage="ready", progress=1.0, error=None)
    await _audit_done(ctx.db_pool, job.job_id, "done", None, ctx.started_at)


class FemPartitionHandler(SyntheticFormatHandler):
    kind = FEM_PARTITION_KIND

    async def run(self, job: Job, ctx: JobContext) -> None:
        await _run_fem_partition(job, ctx)


class FemPartitionSelectionHandler(SyntheticFormatHandler):
    """A partition run of a SELECTION: synthetic like ``export_selection_group``, the members'
    sources are read through the storage facade, each once."""

    kind = FEM_PARTITION_SELECTION_KIND

    async def run(self, job: Job, ctx: JobContext) -> None:
        await _run_fem_partition_selection(job, ctx)


class FemQualityHandler(SyntheticFormatHandler):
    kind = FEM_QUALITY_KIND

    async def run(self, job: Job, ctx: JobContext) -> None:
        await _run_fem_quality(job, ctx)
