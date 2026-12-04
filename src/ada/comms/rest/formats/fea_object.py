"""An ADA Studio FEA object's input decks for one solver (``fea_object_export``).

``conversion_options``: ``{"key": <the .adafea>, "format": abaqus | sesam | code_aster | calculix}``. The
worker reads the object and the mesh it references from the scope, writes the format's deck(s) with
:func:`ada.fem.analysis.export_decks` (the same path a run takes, so an exported deck is what a run
solves), and stores them as one zip at ``job.derived_key``. A Sesam export of a mixed analysis is one
folder per analysis (a Sesam deck holds one). The zip also carries ``export.json``: the object's id and
revision, the format, and whether the mesh still matches the hash the object was saved with.
"""

from __future__ import annotations

import asyncio
import io
import json
import pathlib
import shutil
import tempfile
import traceback as tb_module
import zipfile

from ada.config import logger

from ..queue import JOB_STATUS_DONE, JOB_STATUS_ERROR, Job
from ..worker.audit import _audit_done
from .registry import JobContext, SyntheticFormatHandler

from ada.simulation.fea_object import KIND  # noqa: E402 -- shared with the API route


def export_zip(obj_bytes: bytes, mesh_path: pathlib.Path, fmt: str) -> bytes:
    """The zip of ``fmt``'s decks for the FEA object ``obj_bytes`` on the mesh at ``mesh_path``."""
    from ada.fem.analysis import FeaAnalysis, export_decks, file_sha256

    obj = FeaAnalysis.loads(obj_bytes)
    work = pathlib.Path(tempfile.mkdtemp(prefix="fea-export-"))
    try:
        files = export_decks(obj, mesh_path, fmt, work / "out")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            for f in files:
                zf.write(f, f.relative_to(work / "out").as_posix())
            sha = file_sha256(mesh_path)
            zf.writestr(
                "export.json",
                json.dumps(
                    {
                        "fea_object": obj.run_reference(),
                        "format": fmt,
                        "mesh_key": obj.mesh.key,
                        "mesh_sha256": sha,
                        "mesh_changed": bool(obj.mesh.sha256) and obj.mesh.sha256 != sha,
                        "files": [f.relative_to(work / "out").as_posix() for f in files],
                    },
                    indent=2,
                ),
            )
        return buf.getvalue()
    finally:
        shutil.rmtree(work, ignore_errors=True)


class FeaObjectExportHandler(SyntheticFormatHandler):
    kind = KIND
    skip_cached_short_circuit = True

    async def run(self, job: Job, ctx: JobContext) -> None:
        opts = job.conversion_options or {}
        key, fmt = opts.get("key"), opts.get("format")
        queue, db_pool, job_id = ctx.queue, ctx.db_pool, job.job_id

        async def fail(stage: str, msg: str, trace: str | None = None) -> None:
            await queue.update(job_id, status=JOB_STATUS_ERROR, stage=stage, error=msg)
            await _audit_done(db_pool, job_id, "error", msg, ctx.started_at, traceback=trace)

        if not key or not fmt or not job.derived_key:
            await fail("read", "conversion_options.key and format, and a derived_key, are required")
            return
        try:
            from ada.simulation.fea_object import FeaAnalysis

            obj_bytes = await ctx.storage.get_bytes(ctx.scope, key)
            mesh_key = FeaAnalysis.loads(obj_bytes).mesh.key
            mesh_bytes = await ctx.storage.get_bytes(ctx.scope, mesh_key)
        except Exception as exc:  # noqa: BLE001 - said in the job
            await fail("read", f"cannot read the FEA object or its mesh: {exc}")
            return
        work = pathlib.Path(tempfile.mkdtemp(prefix="fea-export-src-"))
        try:
            mesh_path = work / ("mesh" + pathlib.PurePosixPath(mesh_key).suffix)
            mesh_path.write_bytes(mesh_bytes)
            await queue.update(job_id, stage="writing", progress=0.3)
            data = await asyncio.get_running_loop().run_in_executor(None, export_zip, obj_bytes, mesh_path, fmt)
            await queue.update(job_id, stage="upload", progress=0.9)
            await ctx.storage.put_bytes(ctx.scope, job.derived_key, data)
        except Exception as exc:  # noqa: BLE001
            logger.exception("worker: fea_object_export failed for %s", key)
            await fail("writing", str(exc), tb_module.format_exc())
            return
        finally:
            shutil.rmtree(work, ignore_errors=True)
        await queue.update(job_id, status=JOB_STATUS_DONE, stage="ready", progress=1.0, error=None)
        await _audit_done(db_pool, job_id, "done", None, ctx.started_at)
