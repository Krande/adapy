"""Audit issue debug bundle (``issue_bundle``): build the zip for one issue and upload it.

Submitted by the issue bot (``routes.admin_audit_perf.bundle_attacher``) for each issue it opens
or reopens with debug bundles switched on, so the zip is built and uploaded here on a worker, never
on the API. The work itself is :func:`ada.comms.rest.audit_bundle.run_bundle_job`.

No audit row is written for this job, on success or failure: a failed bundle must not become an
audit failure the issue bot would then open an issue about.
"""

from __future__ import annotations

from ada.config import logger

from ..queue import JOB_STATUS_DONE, JOB_STATUS_ERROR, Job
from .registry import JobContext, SyntheticFormatHandler


class IssueBundleHandler(SyntheticFormatHandler):
    kind = "issue_bundle"
    # The output is a forge upload, not a derived blob: never short-circuit on a cached one.
    skip_cached_short_circuit = True

    async def run(self, job: Job, ctx: JobContext) -> None:
        from .. import audit_bundle

        opts = job.conversion_options or {}
        try:
            await ctx.queue.update(job.job_id, stage="bundle", progress=0.1)
            url = await audit_bundle.run_bundle_job(opts, storage=ctx.storage, db_pool=ctx.db_pool)
        except Exception as exc:  # noqa: BLE001 - the job reports it; nothing else depends on it
            logger.warning("worker: issue bundle for issue %s failed: %s", opts.get("issue"), exc)
            await ctx.queue.update(job.job_id, status=JOB_STATUS_ERROR, stage="bundle", error=str(exc)[:1000])
            return
        logger.info("worker: issue bundle uploaded for issue %s: %s", opts.get("issue"), url)
        await ctx.queue.update(job.job_id, status=JOB_STATUS_DONE, stage="ready", progress=1.0, error=None)
