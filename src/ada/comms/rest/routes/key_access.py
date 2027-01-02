"""Shared storage-key access checks for file routes and routes that fetch referenced keys.

One function (:func:`require_key_access`) enforces every storage-key access rule before bytes,
metadata, hashes, or presigned URLs are read from storage:

1. Per-user preference keys (``_prefs/``, including leading slashes, dot segments, backslashes,
   ``.gz`` or derived variants) are refused with 404, never revealing whether a user has stored
   preferences.
2. Simulation run keys (``_simulations/<run>/`` and what was made from them) are checked via
   :func:`.run_access.run_record` (403 ``plugin_access_off`` when a gated plugin is off, 403 for
   a damaged record for non-admins, 404 for a deleted run unless ``allow_deleted_run`` is true,
   503 when storage fails).
3. Unsafe or traversal keys (``.``, ``..``, backslash, NUL) are refused via
   :func:`..storage.check_key` (:class:`~..storage.InvalidKey`, mapped to 400).
"""

from __future__ import annotations

from fastapi import HTTPException, Request

from ..auth import User
from ..converters.keys import is_preference_key
from ..scope import Scope
from ..storage import check_key
from .deps import RestContext
from .run_access import run_record


def reject_preference_key(key: str) -> None:
    """Refuse keys under ``_prefs/`` (including traversal/derived variants) with 404."""
    if is_preference_key(key):
        raise HTTPException(status_code=404, detail="not found")


async def require_key_access(
    ctx: RestContext,
    request: Request,
    user: User,
    scope: Scope,
    key: str,
    *,
    allow_deleted_run: bool = False,
) -> dict | None:
    """Check whether ``user`` may access storage ``key`` in ``scope``.

    Runs both the preference-key refusal (404) and the simulation-run access check (403/404/503),
    plus :func:`..storage.check_key` (400 via :class:`InvalidKey`). Returns the simulation run
    record when ``key`` belongs to a run, else ``None``.
    """
    reject_preference_key(key)
    try:
        record = await run_record(ctx, request, user, scope, key)
    except HTTPException as exc:
        if allow_deleted_run and exc.status_code == 404:
            record = None
        else:
            raise
    check_key(key)
    return record
