"""Who uploaded the file stored at a key (migration 071): the rows only. What they decide is
:mod:`ada.comms.rest.replacing`. ``scope`` is ``Scope.prefix()``, ``version`` the stored object's ETag."""

from __future__ import annotations

import asyncpg


async def stored_file_uploader(pool: asyncpg.Pool, scope: str, key: str, version: str) -> str | None:
    """Who uploaded ``version`` of the file; None when that is not known."""
    return await pool.fetchval(
        "SELECT user_sub FROM stored_file_uploads WHERE scope = $1 AND key = $2 AND version = $3", scope, key, version
    )


async def record_stored_file_upload(pool: asyncpg.Pool, scope: str, key: str, version: str, user_sub: str) -> None:
    """``user_sub`` uploaded ``version`` of the file, in place of whoever was recorded for it. The user gets
    a placeholder row when it has none yet, as in ``set_user_preference``."""
    await pool.execute(
        """
        WITH known AS (INSERT INTO users (sub) VALUES ($4) ON CONFLICT (sub) DO NOTHING)
        INSERT INTO stored_file_uploads (scope, key, version, user_sub) VALUES ($1, $2, $3, $4)
        ON CONFLICT (scope, key) DO UPDATE
            SET version = EXCLUDED.version, user_sub = EXCLUDED.user_sub, uploaded_at = NOW()
        """,
        scope,
        key,
        version,
        user_sub,
    )


async def stored_files_recorded(pool: asyncpg.Pool, scope: str, keys: list[str]) -> dict[str, str]:
    """Those of ``keys`` that have an uploader, with the version each record is about."""
    rows = await pool.fetch(
        "SELECT key, version FROM stored_file_uploads WHERE scope = $1 AND key = ANY($2::text[])", scope, keys
    )
    return {r["key"]: r["version"] for r in rows}


async def stored_files_uploaders(pool: asyncpg.Pool, scope: str, keys: list[str]) -> dict[str, tuple[str, str]]:
    """``{key: (version, user_sub)}`` for those of ``keys`` that have a recorded uploader."""
    if not keys:
        return {}
    rows = await pool.fetch(
        "SELECT key, version, user_sub FROM stored_file_uploads WHERE scope = $1 AND key = ANY($2::text[])",
        scope,
        keys,
    )
    return {r["key"]: (r["version"], r["user_sub"]) for r in rows}


async def stored_file_renamed(pool: asyncpg.Pool, scope: str, old_key: str, old: str, new_key: str, new: str) -> None:
    """Version ``old`` of the file at ``old_key`` lies at ``new_key`` now, as version ``new``: its uploader goes
    with it, in place of whoever was recorded there."""
    await pool.execute(
        """
        WITH moved AS (
            DELETE FROM stored_file_uploads WHERE scope = $1 AND key = $2 AND version = $3
            RETURNING user_sub, uploaded_at
        )
        INSERT INTO stored_file_uploads (scope, key, version, user_sub, uploaded_at)
        SELECT $1, $4, $5, user_sub, uploaded_at FROM moved
        ON CONFLICT (scope, key) DO UPDATE
            SET version = EXCLUDED.version, user_sub = EXCLUDED.user_sub, uploaded_at = EXCLUDED.uploaded_at
        """,
        scope,
        old_key,
        old,
        new_key,
        new,
    )


async def stored_file_rewritten(pool: asyncpg.Pool, scope: str, key: str, old: str, new: str) -> None:
    """The server wrote the file again (compressed, a run added): its uploader stays."""
    await pool.execute(
        "UPDATE stored_file_uploads SET version = $4 WHERE scope = $1 AND key = $2 AND version = $3",
        scope,
        key,
        old,
        new,
    )


async def delete_stored_file_uploads(pool: asyncpg.Pool, scope: str, keys: list[str]) -> None:
    """Remove recorded uploader rows for ``keys`` in ``scope`` (e.g. after deleting the objects)."""
    if not keys:
        return
    await pool.execute(
        "DELETE FROM stored_file_uploads WHERE scope = $1 AND key = ANY($2::text[])",
        scope,
        keys,
    )
