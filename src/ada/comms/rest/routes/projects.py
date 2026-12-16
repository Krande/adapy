"""User-facing project routes: ``GET /api/me`` (profile + scope picker,
including the caller's project memberships and, for admins, corpus
scopes) and ``GET /api/projects`` (the caller's own project list, the
bare-bones sibling ``/me`` also carries inline).

Admin project management (create / archive / member CRUD / CI-bot
provisioning) lives in :mod:`~.admin_projects` instead, mounted under
the admin router.

Extracted from ``create_app``; see ``routes/__init__`` for the pattern.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from ..auth import User
from ..execution_policy import default_policy as default_execution_policy
from ..execution_policy import load_effective_policy
from ..worker_access import default_policy, policy_from_row, serialize_me_worker_access
from .deps import RestContext, rest_context

router = APIRouter()


@router.get("/me")
async def api_me(
    request: Request,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    # Lazy upsert on first authenticated hit so the `users` table
    # tracks who has actually signed in. No-op when DB is off. The admin
    # flag and group claims ride along so the admin Users tab can show
    # them; they are otherwise derived per request and never stored.
    pool = getattr(request.app.state, "db_pool", None)
    projects: list[dict] = []
    if pool is not None:
        await db_module.upsert_user(
            pool,
            user.sub,
            user.email,
            user.display_name,
            is_admin=user.is_admin,
            groups=sorted(user.groups),
        )
        for p in await db_module.list_user_projects(pool, user.sub):
            projects.append({"id": p.id, "slug": p.slug, "name": p.name, "role": p.role})

    # Scopes the caller can pick from in the SPA's project picker.
    # Order matters — first entry is the default landing scope.
    scopes: list[dict] = [
        {"kind": "user", "id": "me", "name": "Personal"},
        {"kind": "shared", "id": None, "name": "Shared"},
    ]
    for p in projects:
        scopes.append({"kind": "project", "id": p["id"], "name": p["name"]})

    # Corpus scopes are admin-only (scope_can_access gates them). Advertise
    # them here so an admin can browse + visualise corpus files straight from
    # the main storage panel — the same list/convert flow every other scope
    # uses. Non-admins never see them; the backend rejects the scope anyway.
    if user.is_admin and pool is not None:
        try:
            for c in await db_module.list_corpora(pool):
                scopes.append({"kind": "corpus", "id": c["slug"], "name": c["name"]})
        except Exception:
            logger.exception("api_me: listing corpora failed")

    worker_policy = default_policy()
    if pool is not None:
        try:
            wa_row = await db_module.get_user_worker_access(pool, user.sub)
            worker_policy = policy_from_row(wa_row)
        except Exception:
            logger.exception("api_me: reading worker_access failed")

    # The engines each operation may run on, in order (execution_policy.py); the
    # defaults without a database or when the stored policy cannot be read. LOCAL mode
    # (no database AND this server's job transport is itself, no queue) picks the
    # local-first defaults for procedural_compile / procedural_io / plugin_job; a
    # database-backed deployment's defaults are unaffected by it.
    local = pool is None and ctx.jobs.kind == "local"
    try:
        execution = await load_effective_policy(pool, user.sub, local=local)
    except Exception:
        logger.exception("api_me: reading the execution policy failed")
        execution = default_execution_policy(local=local)

    return JSONResponse(
        {
            "sub": user.sub,
            "email": user.email,
            "displayName": user.display_name,
            "isAdmin": user.is_admin,
            "scopes": scopes,
            "projects": projects,
            "worker_access": serialize_me_worker_access(user, worker_policy),
            "execution_policy": execution,
        }
    )


@router.get("/projects")
async def api_projects(
    request: Request,
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    pool = getattr(request.app.state, "db_pool", None)
    if pool is None:
        return JSONResponse({"projects": []})
    rows = await db_module.list_user_projects(pool, user.sub)
    return JSONResponse({"projects": [{"id": p.id, "slug": p.slug, "name": p.name, "role": p.role} for p in rows]})
