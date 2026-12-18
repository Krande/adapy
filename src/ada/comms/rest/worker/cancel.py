"""Whether a job has been cancelled: the one check every worker-side cancel poll makes.

A cancel is recorded in two places. The cancel route marks the AUDIT ROW, the source of truth on a
deployment with a database, and the job transport marks the job's QUEUE RECORD (the KV entry the
progress poll reads). A worker without a database is a supported setup (``worker/loop.py``), and on
it the queue record is all there is -- so a check that only read the audit row let a cancelled job
run to the end there.

Best-effort in the same direction everywhere: a lookup that fails reads as "not cancelled", so a
database or KV hiccup never stops a job nobody cancelled.
"""

from __future__ import annotations

import logging
from typing import Any

from .. import db as db_module
from ..queue import JOB_STATUS_CANCELLED as CANCELLED

logger = logging.getLogger(__name__)

__all__ = ["CANCELLED", "is_cancelled"]


async def is_cancelled(queue: Any, db_pool: Any, job_id: str) -> bool:
    """True when the job's audit row (with a database) or its queue record says it was cancelled.

    ``queue`` may be None, or a queue without records (a queue-less server's job process, whose
    server stops the process itself on a cancel)."""
    if db_pool is not None:
        try:
            if await db_module.audit_is_cancelled(db_pool, job_id):
                return True
        except Exception:  # noqa: BLE001 - see the module docstring
            logger.debug("worker: audit cancel check failed for %s", job_id, exc_info=True)
    local = getattr(queue, "is_job_cancelled", None)
    if local is not None:
        # A queue-less server's own job (``local_jobs._LocalJobQueue``): its cancel is an event on the job.
        try:
            if local(job_id):
                return True
        except Exception:  # noqa: BLE001 - see the module docstring
            logger.debug("worker: local cancel check failed for %s", job_id, exc_info=True)
    if queue is not None and getattr(queue, "enabled", False):
        try:
            job = await queue.get(job_id)
        except Exception:  # noqa: BLE001 - see the module docstring
            logger.debug("worker: queue cancel check failed for %s", job_id, exc_info=True)
            return False
        return job is not None and getattr(job, "status", None) == CANCELLED
    return False
