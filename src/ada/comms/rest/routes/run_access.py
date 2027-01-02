"""Who may open a simulation run's files, asked for every route in one place.

A run of a scope-gated plugin is seen only where the plugin is on for the caller
(:class:`~..plugin_access.RunAccess`). Its files, and what was made from them (``_derived/`` and
``_reconvert/``), are under the same rule, whichever route is handed their key. The question itself is
``routes.storage._require_run_access``; this module finds the runs a request names and asks it, once a
run and request:

* ``deps.scope_from_path`` -- the dependency that resolves a route's scope -- asks for every run named
  in the request's path, query and JSON body (:func:`require_request`), so a route that takes a key
  anywhere asks before its handler runs, a new one too. A route whose body is a file's bytes takes its
  scope from ``deps.scope_of_upload``, which leaves the body alone.
* a route that gets a key another way -- out of a stored document, a job, a binary message -- calls
  :func:`require_keys` with it before it reads, starts or answers anything.

A request that names no run asks nothing: no query and no read from storage. Without a database no
plugin is gated, and nothing is asked either.
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import (
    TYPE_CHECKING,
    Any,
    Awaitable,
    Callable,
    Coroutine,
    Iterable,
    Iterator,
    TypeVar,
)

from fastapi import HTTPException, Request

from ada.config import logger

from ..auth import User
from ..scope import Scope

if TYPE_CHECKING:
    from .deps import RestContext

T = TypeVar("T")

_RUNS = "_simulations"
#: What is made from a file is kept under one of these, followed by the file's own key.
_MADE_FROM = ("_derived", "_reconvert")
#: What may stand before a key inside a longer text: a list, an element key (``file:<key>#...``), JSON.
_SEPARATORS = re.compile(r"[\s,;|:\"'=()\[\]{}<>?&#]+")
#: How many runs one request asks about at once.
_CONCURRENCY = 8
#: How many records a listing of files reads at once.
_RECORDS_AT_ONCE = 16


def _parts(key: str) -> list[str]:
    """The parts of a key as a path on a disk has them: no empty one, no ``.``, and ``..`` taken with the
    part before it. A last empty one says that the key ends in a slash."""
    parts: list[str] = []
    for part in key.split("/"):
        if part == "..":
            parts[-1:] = []
        elif part not in ("", "."):
            parts.append(part)
    return [*parts, ""] if key.endswith("/") else parts


def run_id_of_key(key: str) -> str | None:
    """The run a storage key belongs to: ``_simulations/<run id>/...``, what was made from such a file,
    and a plugin's own result for one (``_derived/<plugin>/.../file/<key>/...``). What a result was made
    from may be a result itself, of either form and to any depth. None for any other key."""
    if _RUNS not in key:
        return None
    parts = _parts(key)
    made = False
    begins = True  # a key begins at this part: the whole one, or that of the file a result was made from
    for at, part in enumerate(parts):
        if begins and part == _RUNS:
            run_id = parts[at + 1] if at + 2 < len(parts) else ""
            return run_id if run_id and not run_id.startswith("_") else None
        result = begins and part in _MADE_FROM
        made = made or result
        begins = result or (made and part == "file")
    return None


def _texts(value: Any) -> Iterator[str]:
    """Every string in a JSON value, names of fields too, and those of JSON kept in a string."""
    todo = [value]
    while todo:
        item = todo.pop()
        if isinstance(item, str):
            yield item
            # Only an escape can hide a key from a search of the text itself.
            if "\\" in item and item.lstrip()[:1] in ("{", "[", '"'):
                try:
                    todo.append(json.loads(item))
                except (ValueError, RecursionError):
                    pass
        elif isinstance(item, dict):
            todo.extend(item.keys())
            todo.extend(item.values())
        elif isinstance(item, (list, tuple)):
            todo.extend(item)


def run_keys_in(*values: Any) -> dict[str, str]:
    """``{run id: a key of it}`` for every run that ``values`` (strings or JSON values) name."""
    found: dict[str, str] = {}
    for text in _texts(list(values)):
        if _RUNS not in text:
            continue
        for token in _SEPARATORS.split(text):
            if _RUNS not in token:
                continue
            # A model reference is ``file/<key>``; a folder may be named without its last slash.
            parts = _parts(f"{token}/")
            key = "/".join(parts[1:] if parts[0] == "file" else parts)
            run_id = run_id_of_key(key)
            if run_id is not None:
                found.setdefault(run_id, key)
    return found


async def run_record(ctx: RestContext, request: Request, user: User, scope: Scope, key: str) -> dict | None:
    """``_require_run_access`` for ``key``, asked once a run and request: the run's record, None for a
    key of no run, or the refusal."""
    from .storage import _require_run_access

    run_id = run_id_of_key(key)
    if run_id is None:
        return None
    asked = getattr(request.state, "run_access", None)
    if asked is None:
        asked = request.state.run_access = {}
    marker = (scope.prefix(), run_id)
    if marker not in asked:
        # Kept before it is answered: what asks at the same time waits for this one.
        asked[marker] = asyncio.ensure_future(_require_run_access(ctx, request, user, scope, key))
    return await asked[marker]


async def _some_at_once(questions: list[Coroutine]) -> None:
    """Every question answered, a few at a time; the first refusal in their order is raised."""
    gate = asyncio.Semaphore(_CONCURRENCY)

    async def one(question: Coroutine) -> None:
        async with gate:
            await question

    for answer in await asyncio.gather(*(one(q) for q in questions), return_exceptions=True):
        if isinstance(answer, BaseException):
            raise answer


async def require_keys(ctx: RestContext, request: Request, user: User, scope: Scope, *values: Any) -> None:
    """Refuse, as the file route does (403 ``plugin_access_off``), when ``values`` -- keys, or JSON
    values that hold some -- name a file of a run the caller may not see in ``scope``."""
    if getattr(request.app.state, "db_pool", None) is None:
        return
    await _some_at_once([run_record(ctx, request, user, scope, key) for key in run_keys_in(*values).values()])


async def require_runs(ctx: RestContext, request: Request, user: User, scope: Scope, run_ids: Iterable[str]) -> None:
    """:func:`require_keys` for runs named by id, or by a document stored before a run was deleted. One
    whose record is gone is left to the route, which says what becomes of it."""
    if getattr(request.app.state, "db_pool", None) is None:
        return

    async def ask(run_id: str) -> None:
        try:
            await run_record(ctx, request, user, scope, run_file(run_id))
        except HTTPException as exc:
            if exc.status_code != 404:
                raise

    await _some_at_once([ask(run_id) for run_id in run_ids])


async def kept(items: Iterable[T], seen: Callable[[T], Awaitable[T]], limit: int | None = None) -> list[T]:
    """What ``seen`` answers for each of ``items``, in their order, without those it refuses (403) or does
    not find (404): the first ``limit`` of them. A few are asked at once, and no more than are needed."""
    todo, out, size = list(items), [], 0
    want = len(todo) if limit is None else limit
    while todo and len(out) < want:
        size = min(_CONCURRENCY, max(want - len(out), 2 * size))
        batch, todo = todo[:size], todo[size:]
        for answer in await asyncio.gather(*map(seen, batch), return_exceptions=True):
            if isinstance(answer, HTTPException) and answer.status_code in (403, 404):
                continue
            if isinstance(answer, BaseException):
                raise answer
            out.append(answer)
    return out[:want]


async def only_visible(
    ctx: RestContext, request: Request, user: User, scope: Scope, items: Iterable[T], named=lambda item: item
) -> list[T]:
    """``items`` without those made from a file of a run the caller may not see. ``named(item)`` is
    what says where an item came from."""

    async def seen(item: T) -> T:
        await require_keys(ctx, request, user, scope, named(item))
        return item

    return await kept(items, seen)


async def hidden_runs(ctx: RestContext, request: Request, user: User, scope: Scope, keys: Iterable[str]) -> set[str]:
    """The runs among those of ``keys`` the caller may not see, for a listing: the switches are read once,
    the record of a run that has ended only the first time (``simulation_runs.SETTLED``), and a run the
    request has asked about already is not asked about again.

    Files with no record belong to no provider and are not hidden. A damaged record hides its run from
    everybody but an administrator, and one the storage does not hand over hides it from everybody."""
    from ada.simulation.runs import RunRecordError

    from ..plugin_access import RunAccess
    from ..simulation_runs import SETTLED, read_run

    pool = getattr(request.app.state, "db_pool", None)
    runs = {run_id for run_id in map(run_id_of_key, keys) if run_id is not None} if pool is not None else set()
    asked = getattr(request.state, "run_access", None) or {}
    answers = getattr(request.state, "hidden_runs", None)
    if answers is None:
        answers = request.state.hidden_runs = {}
    for run_id in runs:
        answer = asked.get((scope.prefix(), run_id))
        if answer is not None and answer.done():
            refused = answer.exception()
            answers[(scope.prefix(), run_id)] = refused is not None and getattr(refused, "status_code", 0) != 404
    unasked = sorted(run_id for run_id in runs if (scope.prefix(), run_id) not in answers)
    access = await RunAccess.load(pool, user, scope) if unasked else None
    gate = asyncio.Semaphore(_RECORDS_AT_ONCE)

    async def hidden(run_id: str) -> bool:
        record = SETTLED.get(scope, run_id)
        if record is None:
            try:
                async with gate:
                    record = await read_run(ctx.storage, scope, run_id)
            except RunRecordError:
                return not user.is_admin
            except Exception as exc:  # noqa: BLE001 - not known whose run it is: not shown
                logger.warning(
                    "the files of simulation run %s are not listed, its record was not read: %s", run_id, exc
                )
                return True
            if record is None:
                return False
            SETTLED.keep(scope, record)
        return not access.allows(record)

    for run_id, no in zip(unasked, await asyncio.gather(*map(hidden, unasked))):
        answers[(scope.prefix(), run_id)] = no
    return {run_id for run_id in runs if answers[(scope.prefix(), run_id)]}


def run_file(run_id: str) -> str:
    """A key of a run that is known by its id."""
    return f"{_RUNS}/{run_id}/run.json"


async def require_local_job(ctx: RestContext, request: Request, user: User, scope: Scope, job) -> None:
    """:func:`require_keys` for what a job kept on this server (``local_jobs.LocalJob``) was given and
    what it writes, as for a queued one."""
    await require_keys(ctx, request, user, scope, job.derived_key, job.run_keys)


async def _json_body(request: Request) -> Any:
    """The request's JSON body when it may name a run, else None. Read whatever its content type says,
    since the routes do, and kept by the request, so that the route reads it again for nothing."""
    raw = await request.body()
    # A key is spelled out, or has escaped characters, or the text is UTF-16 or UTF-32.
    if _RUNS.encode() not in raw and b"\\u" not in raw and b"\x00" not in raw:
        return None
    try:
        return await request.json()
    except (ValueError, RecursionError):
        return None  # no JSON: the route refuses it, or reads none


async def require_request(request: Request, user: User, scope: Scope, *, body: bool = True) -> None:
    """:func:`require_keys` for everything the request names: its path, its query and, unless ``body``
    is false, its JSON body."""
    if getattr(request.app.state, "db_pool", None) is None:
        return
    values: list[Any] = [*request.path_params.values(), *(v for _, v in request.query_params.multi_items())]
    if body and request.method not in ("GET", "HEAD"):
        values.append(await _json_body(request))
    await require_keys(request.app.state.rest, request, user, scope, *values)
