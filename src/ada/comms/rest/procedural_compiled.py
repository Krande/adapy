"""The stored compile of a procedural model: read, write (in order) and clean up.

Every compile of a model, on a worker or in the browser, lands at the ONE key of its
variant (:func:`~ada.comms.rest.procedural.procedural_compiled_glb_key`) with a
``.meta.json`` sidecar saying what it was compiled from. This module is the one
place that writes them, so the rules hold for both writers:

* **ordered** -- a compile whose ``(revision, issued_at)`` is older than the stored
  one's is refused (``"superseded"``), so a compile that finishes late never
  overwrites a newer one; equal order is last-write-wins;
* **no stale sidecars** -- the take-off stats and catalog fingerprint of the bytes
  being replaced are removed first, so they can never be read as the new GLB's;
* **bounded** -- once a compile is stored, the model's artifacts of the old
  per-revision / per-preview scheme are deleted (:func:`sweep_legacy_compiles`),
  which is how existing storage migrates without a separate step.
"""

from __future__ import annotations

import json

from ada.config import logger

from .procedural import (
    PROCEDURAL_PREFIX,
    compile_supersedes,
    is_legacy_compile_key,
    procedural_catalog_fp_key,
    procedural_compiled_meta_key,
    procedural_run_pointer_key,
    procedural_stats_key,
)

STORED = "stored"
SUPERSEDED = "superseded"


async def read_compiled_meta(storage, scope, glb_key: str) -> dict | None:
    """The sidecar of the stored compile at ``glb_key``, or None (none stored, or unreadable)."""
    try:
        raw = await storage.get_bytes(scope, procedural_compiled_meta_key(glb_key))
    except Exception:
        return None
    try:
        meta = json.loads(raw)
    except ValueError:
        return None
    return meta if isinstance(meta, dict) else None


async def write_compiled_meta(storage, scope, glb_key: str, meta: dict) -> None:
    await storage.put_bytes(scope, procedural_compiled_meta_key(glb_key), json.dumps(meta).encode("utf-8"))


async def stored_compile_matches(storage, scope, glb_key: str, fingerprint: str | None) -> bool:
    """Whether the stored compile at ``glb_key`` is a compile with exactly this
    :func:`~ada.comms.rest.procedural.compile_fingerprint` -- the cache hit of the
    compile routes and of the worker's redelivery short-circuit. A key merely
    existing says nothing any more: it holds whatever was compiled last."""
    if not fingerprint:
        return False
    meta = await read_compiled_meta(storage, scope, glb_key)
    if not meta or meta.get("fingerprint") != fingerprint:
        return False
    try:
        return await storage.exists(scope, glb_key)
    except Exception:
        return False


async def _delete_quietly(storage, scope, key: str) -> None:
    try:
        await storage.delete(scope, key)
    except Exception:
        pass


async def store_compiled(
    storage,
    scope,
    glb_key: str,
    data: bytes,
    meta: dict,
    *,
    model_id: str | None = None,
    clear_run_pointer: bool = False,
) -> str:
    """Overwrite the stored compile at ``glb_key`` with ``data`` and its ``meta``.

    Returns :data:`STORED`, or :data:`SUPERSEDED` (nothing written) when the stored
    compile is newer than this one. ``clear_run_pointer`` drops the ``.run`` pointer
    of the replaced compile -- for a writer that has no run of its own (the browser),
    so the compile-log lookup never attributes the old run's log to new bytes."""
    stored = await read_compiled_meta(storage, scope, glb_key)
    if compile_supersedes(stored, meta):
        logger.info(
            "procedural: compile of %s (r%s) not stored -- a newer one (r%s) is already there",
            glb_key,
            meta.get("revision"),
            (stored or {}).get("revision"),
        )
        return SUPERSEDED
    stale = [procedural_stats_key(glb_key), procedural_catalog_fp_key(glb_key)]
    if clear_run_pointer:
        stale.append(procedural_run_pointer_key(glb_key))
    for key in stale:
        await _delete_quietly(storage, scope, key)
    await storage.put_bytes(scope, glb_key, data, content_encoding="gzip")
    await write_compiled_meta(storage, scope, glb_key, meta)
    if model_id:
        await sweep_legacy_compiles(storage, scope, model_id)
    return STORED


async def sweep_legacy_compiles(storage, scope, model_id: str | None = None) -> list[str]:
    """Delete the old per-revision / per-preview compile artifacts of one model (or,
    with no ``model_id``, of every model in the scope). Returns the keys deleted.

    Best effort and idempotent: run lazily after every stored compile (so a model's
    old objects go the first time it is compiled again) and by the admin sweep (for
    models nobody compiles any more). Never touches the stored compile, the model
    record, its source workbook, its run logs or its exports."""
    prefix = f"{PROCEDURAL_PREFIX}{model_id}/" if model_id else PROCEDURAL_PREFIX
    try:
        entries = await storage.list_prefix(scope, prefix)
    except Exception:
        logger.warning("procedural: could not list %s for the legacy-compile sweep", prefix)
        return []
    doomed = [e.key for e in entries if is_legacy_compile_key(e.key)]
    if not doomed:
        return []
    delete_many = getattr(storage, "delete_many", None)
    if delete_many is not None:
        try:
            failed = set(await delete_many(scope, doomed))
        except Exception:
            logger.warning("procedural: legacy-compile sweep of %s failed", prefix)
            return []
    else:
        failed = set()
        for key in doomed:
            try:
                await storage.delete(scope, key)
            except Exception:
                failed.add(key)
    deleted = [k for k in doomed if k not in failed]
    if deleted:
        logger.info("procedural: removed %d per-revision compile artifact(s) under %s", len(deleted), prefix)
    return deleted
