"""Shares of a collection or a provider between scopes."""

from __future__ import annotations

from typing import Optional

import asyncpg

from .base import _iso

# --- shares (migration 039) ---------------------------------------------------------------------


async def readable_share_origins(pool: asyncpg.Pool, *, scope: str, user_sub: str, is_admin: bool = False) -> list[str]:
    """The origin scopes of the shares into ``scope`` that ``user_sub`` may read -- what a request
    passes as ``shared_from``.

    One query per request, and the access rule is :func:`..scope.can_access`'s, applied to the
    ORIGIN: the shared scope is everyone's, a personal scope its owner's, a project its members'
    (while it is not archived), a corpus an admin's. Asked afresh every time rather than recorded
    on the share, so leaving a project hides everything shared from it at once. Per-collection
    shares (039) and group shares (040) alike."""
    rows = await pool.fetch(
        """
        SELECT DISTINCT s.scope FROM (
            SELECT scope FROM attr_shares WHERE target_scope = $1
            UNION SELECT scope FROM attr_provider_shares WHERE target_scope = $1
        ) s
        WHERE (
            s.scope = 'shared'
            OR s.scope = 'users/' || $2
            OR (s.scope LIKE 'projects/%' AND EXISTS (
                SELECT 1 FROM project_members m JOIN projects p ON p.id = m.project_id
                WHERE m.user_sub = $2 AND p.archived_at IS NULL AND 'projects/' || p.id::text = s.scope))
            OR ($3 AND s.scope LIKE 'corpus/%'))
        ORDER BY 1
        """,
        scope,
        user_sub,
        is_admin,
    )
    return [r["scope"] for r in rows]


async def admin_search_origins(pool: asyncpg.Pool, *, scope: str) -> list[str]:
    """Every scope but ``scope`` whose attribute partitions an ADMIN may search from ``scope`` without
    a share (``all_scopes`` on a search) -- what a request passes as ``read_from``.

    The provider scopes: the shared scope, every project that is not archived (membership or not:
    this is the admin's view of every provider collection) and the corpora. NOT another user's
    personal scope: admin status is for administering the providers' data, not for reading what a
    user indexed for themselves (:func:`..scope.can_access` draws the same line). The caller checks
    that the user is an admin; this only lists."""
    rows = await pool.fetch(
        """
        SELECT DISTINCT c.scope FROM attr_collections c
        WHERE c.scope <> $1
          AND (c.scope = 'shared'
               OR c.scope = 'providers'
               OR c.scope LIKE 'corpus/%'
               OR (c.scope LIKE 'projects/%' AND EXISTS (
                   SELECT 1 FROM projects p WHERE p.archived_at IS NULL AND 'projects/' || p.id::text = c.scope)))
        ORDER BY 1
        """,
        scope,
    )
    return [r["scope"] for r in rows]


def _share_row(r) -> dict:
    return {
        "scope": r["scope"],
        "provider": r["provider"],
        "collection": r["collection"],
        "target_scope": r["target_scope"],
        "shared_at": _iso(r["shared_at"]),
        "shared_by": r["shared_by"],
    }


async def share_attr_collection(
    pool: asyncpg.Pool,
    *,
    scope: str,
    provider: str,
    collection: str,
    target_scope: str,
    shared_by: Optional[str] = None,
) -> Optional[dict]:
    """Make one partition searchable from ``target_scope`` too. Idempotent: sharing it again
    answers the share that exists (its first ``shared_at`` / ``shared_by`` kept). None when the
    partition does not exist. Sharing a partition into its own scope is refused (ValueError)."""
    collection = collection.lower()
    if target_scope == scope:
        raise ValueError("a partition is already searchable in its own scope")
    try:
        row = await pool.fetchrow(
            """
            INSERT INTO attr_shares (scope, provider, collection, target_scope, shared_by)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (scope, provider, collection, target_scope) DO UPDATE SET shared_by = attr_shares.shared_by
            RETURNING scope, provider, collection, target_scope, shared_at, shared_by
            """,
            scope,
            provider,
            collection,
            target_scope,
            shared_by,
        )
    except asyncpg.ForeignKeyViolationError:
        return None
    return _share_row(row)


async def unshare_attr_collection(
    pool: asyncpg.Pool, *, scope: str, provider: str, collection: str, target_scope: str
) -> bool:
    """Stop sharing one partition into ``target_scope``. True when it was shared there."""
    status = await pool.execute(
        "DELETE FROM attr_shares WHERE scope = $1 AND provider = $2 AND collection = $3 AND target_scope = $4",
        scope,
        provider,
        collection.lower(),
        target_scope,
    )
    return status.split()[-1] != "0"


async def list_attr_shares(
    pool: asyncpg.Pool,
    *,
    scope: Optional[str] = None,
    provider: Optional[str] = None,
    collection: Optional[str] = None,
    target_scope: Optional[str] = None,
) -> list[dict]:
    """Shares, narrowed by origin partition (any of ``scope`` / ``provider`` / ``collection``)
    and / or by ``target_scope``; ``None`` matches every one. No access check: this is the admin's
    view (a search reads shares through :func:`readable_share_origins`)."""
    rows = await pool.fetch(
        """
        SELECT scope, provider, collection, target_scope, shared_at, shared_by FROM attr_shares
        WHERE ($1::text IS NULL OR scope = $1) AND ($2::text IS NULL OR provider = $2)
          AND ($3::text IS NULL OR collection = $3) AND ($4::text IS NULL OR target_scope = $4)
        ORDER BY scope, provider, collection, target_scope
        """,
        scope,
        provider,
        collection.lower() if collection else None,
        target_scope,
    )
    return [_share_row(r) for r in rows]


# --- group shares (migration 040) ---------------------------------------------------------------


def _provider_share_row(r) -> dict:
    return {
        "scope": r["scope"],
        "provider": r["provider"],
        "target_scope": r["target_scope"],
        "shared_at": _iso(r["shared_at"]),
        "shared_by": r["shared_by"],
    }


async def share_attr_provider(
    pool: asyncpg.Pool,
    *,
    scope: str,
    provider: str,
    target_scope: str,
    shared_by: Optional[str] = None,
) -> Optional[dict]:
    """Make every partition of (``scope``, ``provider``) -- the ones there now and the ones a later
    sweep adds -- searchable from ``target_scope`` too. Idempotent, like a per-collection share.
    None when the scope holds nothing of that provider: a group share is made of a group that
    exists (it is kept when the group later empties, and then matches nothing)."""
    if target_scope == scope:
        raise ValueError("a partition is already searchable in its own scope")
    async with pool.acquire() as conn, conn.transaction():
        held = await conn.fetchval(
            "SELECT EXISTS (SELECT 1 FROM attr_collections WHERE scope = $1 AND provider = $2)", scope, provider
        )
        if not held:
            return None
        row = await conn.fetchrow(
            """
            INSERT INTO attr_provider_shares (scope, provider, target_scope, shared_by) VALUES ($1, $2, $3, $4)
            ON CONFLICT (scope, provider, target_scope) DO UPDATE SET shared_by = attr_provider_shares.shared_by
            RETURNING scope, provider, target_scope, shared_at, shared_by
            """,
            scope,
            provider,
            target_scope,
            shared_by,
        )
    return _provider_share_row(row)


async def unshare_attr_provider(pool: asyncpg.Pool, *, scope: str, provider: str, target_scope: str) -> bool:
    """Stop sharing the (scope, provider) group into ``target_scope``. Its collections' own
    shares (039) stay: what was shared one by one is still shared. True when it was shared there."""
    status = await pool.execute(
        "DELETE FROM attr_provider_shares WHERE scope = $1 AND provider = $2 AND target_scope = $3",
        scope,
        provider,
        target_scope,
    )
    return status.split()[-1] != "0"


async def list_attr_provider_shares(
    pool: asyncpg.Pool,
    *,
    scope: Optional[str] = None,
    provider: Optional[str] = None,
    target_scope: Optional[str] = None,
) -> list[dict]:
    """Group shares, each filter optional. The admin's view, like :func:`list_attr_shares`."""
    rows = await pool.fetch(
        """
        SELECT scope, provider, target_scope, shared_at, shared_by FROM attr_provider_shares
        WHERE ($1::text IS NULL OR scope = $1) AND ($2::text IS NULL OR provider = $2)
          AND ($3::text IS NULL OR target_scope = $3)
        ORDER BY scope, provider, target_scope
        """,
        scope,
        provider,
        target_scope,
    )
    return [_provider_share_row(r) for r in rows]
