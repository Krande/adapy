"""Files of a published collection were REMOVED through the API: have its overview made again.

A removal is over when the route answers, but the overview is a worker's to make
(``collection_overview``), so it is asked for as a job of its own, ``asset_overview``. Files often go
one request at a time, so the asking waits a moment and is done once per collection for all of them.
"""

from __future__ import annotations

import asyncio
import contextvars
import weakref
from typing import Iterable

from ada.config import logger

from .collection_overview import ROLLUP_PREFIX, CollectionOverview, collections_of_keys
from .job_transport import JobRequest
from .load_budget import ASSET_BUDGET
from .scope import Scope

__all__ = ["ask_for_overviews", "ask_for_overviews_of_keys"]

#: How long further removals from the same collection are waited for.
ASK_AFTER_S = 5.0

#: Per app (its job transport): the collections that are about to be asked for.
_ASKING: "weakref.WeakKeyDictionary[object, dict[tuple, asyncio.Task]]" = weakref.WeakKeyDictionary()


def ask_for_overviews(ctx, scope: Scope, collections: Iterable[str]) -> None:
    """Have the overviews of ``collections`` in ``scope`` made, soon. Never raises, never waits."""
    asking = _ASKING.setdefault(ctx.jobs, {})
    for collection in collections:
        key = (scope, collection)
        if key not in asking:
            # In a context of its own: whoever removed the files may not be allowed to choose a worker,
            # and this is not their job but the server's upkeep.
            asking[key] = asyncio.get_running_loop().create_task(
                _ask(ctx, asking, scope, collection), context=contextvars.Context()
            )


def ask_for_overviews_of_keys(ctx, scope: Scope, keys: Iterable[str]) -> None:
    ask_for_overviews(ctx, scope, collections_of_keys(keys))


async def _ask(ctx, asking: dict, scope: Scope, collection: str) -> None:
    try:
        await asyncio.sleep(ASK_AFTER_S)
    finally:
        del asking[(scope, collection)]  # before looking: what is removed from now on asks again
    try:
        overview = CollectionOverview(ctx.storage, scope, collection, ASSET_BUDGET)
        if not await overview.listing():
            await overview.drop_outdated()  # nothing to read: not worth a job
            return
        await ctx.jobs.submit(
            JobRequest(
                # No extension, whatever the collection is called: a job is routed by it.
                source_key=f"_synthetic/asset_overview/{collection}/overview",
                target_format="asset_overview",
                scope=scope,
                feature="asset_overview",
                derived_key=f"{ROLLUP_PREFIX}/{collection}/overview",
                conversion_options={"collection": collection},
            )
        )
    except Exception as exc:  # noqa: BLE001 - it is made when it is asked for
        logger.warning("the overview of %r was not asked for: %s", collection, getattr(exc, "detail", None) or exc)
