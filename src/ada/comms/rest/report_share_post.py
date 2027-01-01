"""The tracker's issue of a report that shares files, which waits for them for a short while.

The issue says whether a model is shared, so it is posted once every file is settled
(:func:`post_when_settled`, by the request that settled the last one), and otherwise when it is due,
:data:`WAIT` after the report was sent, whatever became of the files, the browser or the server
(:func:`post_due`, in every server process). The due time is stored with the report itself.

One process posts: it claims the report by moving the due time on. One that dies on the way leaves the report to
the next, which first looks whether the issue is there already. A tracker that refuses is not asked again: the
report is ``failed`` then, for an admin to post, as one without files is.

The console lines and the trace are attached to the issue after all that (:mod:`ada.comms.rest.feedback_logs`), so
that an upload can neither make the post fail nor be done twice."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from ada.config import logger

from . import db as db_module

#: How long the issue waits for the files.
WAIT = timedelta(minutes=2)
#: How long a claimed post is left to whoever claimed it. Longer than :data:`POST_TIMEOUT_S`.
CLAIM = timedelta(minutes=5)
#: How long the tracker has for the issue.
POST_TIMEOUT_S = 120.0
TICK_S = 30.0


async def loop(pool, storage) -> None:
    """The background task (app lifespan): once at the start, then every :data:`TICK_S`."""
    while True:
        try:
            await post_due(pool, storage, now=datetime.now(timezone.utc))
        except Exception as exc:  # noqa: BLE001 - the next round tries again
            logger.warning("report posts: a round failed (%s)", type(exc).__name__)
        await asyncio.sleep(TICK_S)


async def post_due(pool, storage, *, now: datetime) -> None:
    """Post every issue that is due, one after another; each is claimed just before."""
    while (claimed := await db_module.claim_report_post_due(pool, now, until=now + CLAIM)) is not None:
        report_id, attempt = claimed
        await _post(pool, storage, report_id, look_first=attempt > 1)


async def post_when_settled(pool, storage, report_id: str) -> None:
    """Post the report's issue now if it still waits and no file is on its way any more. Never raises: what
    fails here is due later."""
    try:
        if await db_module.claim_report_post(pool, report_id, until=datetime.now(timezone.utc) + CLAIM):
            await _post(pool, storage, report_id, look_first=False)
    except Exception as exc:  # noqa: BLE001
        logger.warning("report %s: its issue is not posted yet (%s)", report_id, type(exc).__name__)


async def _post(pool, storage, report_id: str, *, look_first: bool) -> None:
    from .routes.feedback import attach_logs, post_feedback_issue

    row = await db_module.get_issue_report(pool, report_id)
    posted = None
    if row is not None and row["post_status"] != "posted":
        try:
            posted = await asyncio.wait_for(post_feedback_issue(pool, row, look_first=look_first), POST_TIMEOUT_S)
        except TimeoutError:
            logger.warning("report %s: the tracker gave no answer in time", report_id)
            await db_module.set_issue_report_post(
                pool, report_id, status="failed", error="the tracker gave no answer in time"
            )
    await db_module.finish_report_post(pool, report_id)
    # Only now: the issue is posted and saved, and its time is up for nobody, however long an upload takes.
    if posted is not None:
        await attach_logs(pool, storage, row, posted)
