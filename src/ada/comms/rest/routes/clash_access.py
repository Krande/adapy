"""Who may see a stored clash run, its line in an index, and a detail model made from it.

Each was made from the files its stored document names, so the question is the one about those files
(:mod:`.run_access`). A run over a saved group names them in its own document alone: its index line and
a detail model's record hold the group's id or name. That document is read here for a group, and only
then: a file's or a node's line and record say it themselves. Without a database nothing is asked and
nothing is read for it.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping

from fastapi import HTTPException, Request

from ada.clash.result import ClashResultError, parse_clash_result
from ada.clash.sidecar import SidecarError, parse_run

from ..auth import User
from ..scope import Scope
from .deps import RestContext, optional_pool
from .run_access import kept, require_keys


def measured_on(run) -> tuple:
    """What a stored run was measured on: its target, its geometry and, for a group, the members."""
    return dict(run.target), dict(run.geometry), run.group


async def read_stored_run(ctx: RestContext, scope: Scope, key: str):
    """The run at ``key``; None when it is gone or damaged."""
    try:
        return parse_run(await ctx.storage.get_bytes(scope, key))
    except (FileNotFoundError, KeyError, SidecarError, ValueError):
        return None


async def visible_lines(
    ctx: RestContext,
    request: Request,
    user: User,
    scope: Scope,
    lines: Iterable[dict],
    *,
    target: Mapping[str, Any] | None = None,
    limit: int | None = None,
    complete: bool = False,
) -> list[dict]:
    """The first ``limit`` of some index lines whose run the caller may see, in their order. ``target``
    is the one all of them are of, when it is known. ``complete`` fills in the ``target`` and ``label`` a
    line written before it carried them lacks. A line whose run has to be read and can't be is left out."""
    gated = optional_pool(request) is not None

    async def seen(line: dict) -> dict:
        of = line.get("target") or target
        unsaid = gated and (not isinstance(of, Mapping) or of.get("kind") not in ("file", "node"))
        if unsaid or (complete and ("target" not in line or "label" not in line)):
            run = await read_stored_run(ctx, scope, str(line.get("key") or ""))
            if run is None:
                raise HTTPException(status_code=404, detail=f"no clash run at {line.get('key')!r}")
            await require_keys(ctx, request, user, scope, *measured_on(run))
            return {**line, "target": dict(run.target), "label": run.label()} if complete else line
        await require_keys(ctx, request, user, scope, of)
        return line

    return await kept(lines, seen, limit)


async def require_source(ctx: RestContext, request: Request, user: User, scope: Scope, source: Any):
    """Refuse when the caller may not see what a detail model was made from (its record's ``source``).
    Answers with the run it read for that, if it read one.

    403 when the run over a group can't be read any more, but for an administrator: it alone says what
    the group held. A clash result over a group is a temporary file, and its model is kept when it is
    cleared: then the record is all there is to ask with."""
    if optional_pool(request) is None or not isinstance(source, Mapping):
        return None
    await require_keys(ctx, request, user, scope, source)
    target = source.get("target")
    if isinstance(target, Mapping) and target.get("kind") in ("file", "node"):
        return None
    if source.get("run_key"):
        run = await read_stored_run(ctx, scope, str(source["run_key"]))
        if run is not None:
            await require_keys(ctx, request, user, scope, *measured_on(run))
        elif not user.is_admin:
            raise HTTPException(status_code=403, detail="the run this detail model was made from can't be read")
        return run
    if source.get("result_key"):
        try:
            result = parse_clash_result(await ctx.storage.get_bytes(scope, str(source["result_key"])))
        except (FileNotFoundError, KeyError, ClashResultError, json.JSONDecodeError):
            return None
        await require_keys(ctx, request, user, scope, result.source_key, result.provenance.get("group"))
    return None
