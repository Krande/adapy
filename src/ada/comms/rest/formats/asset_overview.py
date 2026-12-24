"""Make the overview of a published collection (``asset_overview``): asked for by the API when files of
a collection were removed (``overview_requests``). A publish makes its own (``asset_publish``).

Synthetic: the job names the collection, everything read lies in the job's scope. One that comes
soon after another of the same collection is done at once, and the overview made later, once, when the
worker has nothing else to do (``collection_overview.OverviewMaker``).

A worker that does not know this kind refuses it as misrouted, and the server makes the overview when
it is asked for.
"""

from __future__ import annotations

from ada.assets.keys import is_valid_segment

from ..queue import JOB_STATUS_DONE, JOB_STATUS_ERROR, Job
from ..worker.audit import _audit_done
from ..worker.overviews import overview_maker
from .registry import JobContext, SyntheticFormatHandler

ASSET_OVERVIEW_KIND = "asset_overview"


class AssetOverviewHandler(SyntheticFormatHandler):
    kind = ASSET_OVERVIEW_KIND
    #: What it makes is named by the collection's listing, not by the job.
    skip_cached_short_circuit = True

    async def run(self, job: Job, ctx: JobContext) -> None:
        collection = str((job.conversion_options or {}).get("collection") or "")
        if not is_valid_segment(collection):
            error = f"conversion_options names no collection for an {self.kind} job"
        else:
            await ctx.queue.update(job.job_id, stage="overview", progress=0.10)
            outcome = await overview_maker(ctx.storage).written(ctx.scope, collection)
            error = outcome.get("warning")
        if error:
            await ctx.queue.update(job.job_id, status=JOB_STATUS_ERROR, stage="overview", error=error)
            await _audit_done(ctx.db_pool, job.job_id, "error", error, ctx.started_at)
            return
        await ctx.queue.update(job.job_id, status=JOB_STATUS_DONE, stage=outcome["status"], progress=1.0, error=None)
        await _audit_done(ctx.db_pool, job.job_id, "done", None, ctx.started_at)
