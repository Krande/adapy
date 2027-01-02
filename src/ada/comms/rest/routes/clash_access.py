"""Who may see a stored clash run, its line in an index, and a detail model made from it.

Each was made from files -- the one that was checked and the GLB that was measured, or those of a saved
group -- so the question is the one about those files (:mod:`.run_access`). ``ContactRun.files`` names
them. A line and a detail model's record keep that list; one stored before they did is completed from its
run's document, which is read once (:func:`_measured`). Without a database nothing is asked and nothing
is read for it.
"""

from __future__ import annotations

import json
from collections import OrderedDict
from typing import Any, Iterable, Mapping

from fastapi import HTTPException, Request

from ada.clash.result import ClashResultError, parse_clash_result
from ada.clash.sidecar import SidecarError, files_of_group, parse_run

from ..auth import User
from ..scope import Scope
from .deps import RestContext, optional_pool
from .run_access import kept, require_keys

#: How many runs are remembered by what their document says.
_REMEMBERED = 20_000


async def read_stored_run(ctx: RestContext, scope: Scope, key: str):
    """The run at ``key``; None when it is gone or damaged."""
    try:
        return parse_run(await ctx.storage.get_bytes(scope, key))
    except (FileNotFoundError, KeyError, SidecarError, ValueError):
        return None


async def _measured(ctx: RestContext, request: Request, scope: Scope, key: str) -> tuple[dict | None, Any]:
    """What the run at ``key`` adds to a line stored without it (``target``, ``label``, ``files``), and the
    run, if it was read for that: the first time only, since none of the three changes. ``(None, None)``
    when it is gone or damaged."""
    held = getattr(request.app.state, "clash_runs_measured", None)
    if held is None:
        held = request.app.state.clash_runs_measured = OrderedDict()
    marker = (scope.prefix(), key)
    if marker in held:
        held.move_to_end(marker)
        return held[marker], None
    run = await read_stored_run(ctx, scope, key)
    if run is None:
        return None, None
    held[marker] = {"target": dict(run.target), "label": run.label(), "files": run.files()}
    while len(held) > _REMEMBERED:
        held.popitem(last=False)
    return held[marker], run


async def visible_lines(
    ctx: RestContext,
    request: Request,
    user: User,
    scope: Scope,
    lines: Iterable[dict],
    *,
    limit: int | None = None,
    complete: bool = False,
) -> list[dict]:
    """The first ``limit`` of some index lines whose run the caller may see, in their order. ``complete``
    fills in the ``target`` and ``label`` a line written before it carried them lacks. A line whose run
    has to be read and can't be is left out."""
    gated = optional_pool(request) is not None

    async def seen(line: dict) -> dict:
        files = line.get("files")
        unnamed = complete and ("target" not in line or "label" not in line)
        if unnamed or (gated and not isinstance(files, list)):
            said, _ = await _measured(ctx, request, scope, str(line.get("key") or ""))
            if said is None:
                raise HTTPException(status_code=404, detail=f"no clash run at {line.get('key')!r}")
            files = said["files"]
            if unnamed:
                line = {**line, "target": said["target"], "label": said["label"]}
        await require_keys(ctx, request, user, scope, line.get("target"), files)
        return line

    return await kept(lines, seen, limit)


async def require_source(ctx: RestContext, request: Request, user: User, scope: Scope, source: Any):
    """Refuse when the caller may not see what a detail model was made from (its record's ``source``).
    Answers with the run it read for that, if it read one.

    For a record without ``files``, 403 when its run can't be read any more, but for an administrator: it
    alone says what was measured. A clash result over a group is a temporary file, and its model is kept
    when it is cleared: then such a record is all there is to ask with."""
    if optional_pool(request) is None or not isinstance(source, Mapping):
        return None
    await require_keys(ctx, request, user, scope, source)
    if isinstance(source.get("files"), list):
        return None
    if source.get("run_key"):
        said, run = await _measured(ctx, request, scope, str(source["run_key"]))
        if said is not None:
            await require_keys(ctx, request, user, scope, said["files"])
        elif not user.is_admin:
            raise HTTPException(status_code=403, detail="the run this detail model was made from can't be read")
        return run
    target = source.get("target")
    if source.get("result_key") and not (isinstance(target, Mapping) and target.get("kind") in ("file", "node")):
        try:
            result = parse_clash_result(await ctx.storage.get_bytes(scope, str(source["result_key"])))
        except (FileNotFoundError, KeyError, ClashResultError, json.JSONDecodeError):
            return None
        files = files_of_group(result.provenance.get("group"))
        await require_keys(ctx, request, user, scope, result.source_key, files)
    return None
