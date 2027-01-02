"""Generic plugin seams on a MODEL (plugin API 1.46.0): model actions, client uploads, the submitter.

Core names no plugin. A backend plugin's spec (``register_plugin_backend(..., **extra)``) may
declare, every path relative to its OWN namespace ``_derived/<plugin_id>/``:

``model_actions``
    Buttons ADA Studio shows for a selected model::

        {"id", "label", "title"?, "options": {...},
         "visible_when"?: {"has_keys": "<rel prefix>"},
         "enabled_when"?: {"has_keys": "<rel prefix>", "reason": "<why it is disabled>"},
         "result"?: "report",               # the job summary's ``report`` is an ``ada.report@1``
         "reports"?: "<rel prefix>"}         # earlier ``ada.report@1`` documents, one per key

    ``{model_ref}`` in a path is the selected model: ``procedural/<id>`` for a procedural model,
    ``file/<storage key>`` for a model file. ``GET /scopes/{scope}/model-actions?model=<ref>``
    evaluates the preconditions by key presence and answers each action's state; running one is
    an ordinary ``POST /plugins/{id}/jobs`` with ``options`` plus ``model_ref``.

``client_uploads``
    ``[{"prefix": "<rel prefix>", "suffixes": [".x", ...], "max_bytes"?: int}]``: the ordinary blob
    PUT accepts a client's file under ``_derived/<plugin_id>/<prefix>`` (otherwise 403 for every
    ``_derived/`` key) -- for a plugin whose job takes files a desktop client produces.

``stamp_user``
    ``true``: a job's ``options`` get ``_submitted_by: {sub, display}`` of the user who submitted
    it, so a plugin can record who. Part of the options, so of the job's cache key.
"""

from __future__ import annotations

import posixpath
import re

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse

from .. import auth as auth_module
from ..auth import User
from ..plugin_registry import locally_registered_spec, locally_registered_specs
from ..scope import Scope
from .deps import RestContext, rest_context, scope_from_path

router = APIRouter()

_REF = re.compile(r"^(procedural/[A-Za-z0-9_.\-]{1,128}|file/[^\\]{1,1024})$")
MAX_REPORTS = 50


# ------------------------------------------------------------------------------------ specs


async def all_plugin_specs(ctx: RestContext) -> dict[str, dict]:
    """Every backend-plugin spec this API knows: advertised by a worker, else registered here."""
    out: dict[str, dict] = {}
    for spec in locally_registered_specs():
        pid = spec.get("slug") or spec.get("id")
        if pid:
            out[pid] = spec
    try:
        advertised = (await ctx.jobs.advertised_specs("plugin_specs")).values()
    except Exception:  # noqa: BLE001 - no queue: the local registrations are all there is
        advertised = ()
    for spec in advertised:
        pid = spec.get("slug") or spec.get("id")
        if pid:
            out[pid] = spec
    return out


async def plugin_spec(ctx: RestContext, plugin_id: str) -> dict | None:
    try:
        for spec in (await ctx.jobs.advertised_specs("plugin_specs")).values():
            if plugin_id in (spec.get("slug"), spec.get("id")):
                return spec
    except Exception:  # noqa: BLE001
        pass
    return locally_registered_spec(plugin_id)


def _safe_rel(rel: str) -> bool:
    if not isinstance(rel, str) or not rel or rel.startswith("/") or "\\" in rel:
        return False
    parts = rel.split("/")
    if parts[-1] == "":
        parts = parts[:-1]
    return bool(parts) and all(p not in ("", ".", "..") for p in parts)


def plugin_key(plugin_id: str, rel: str, model_ref: str | None = None) -> str | None:
    """``rel`` (``{model_ref}`` filled in) under ``_derived/<plugin_id>/``; None when it would leave it."""
    if model_ref is not None:
        rel = rel.replace("{model_ref}", model_ref)
    if not _safe_rel(rel):
        return None
    return f"_derived/{plugin_id}/{rel}"


# ------------------------------------------------------------------------------------ uploads


def client_upload_allowed(spec: dict | None, plugin_id: str, key: str, size: int | None) -> str | None:
    """None when ``spec`` lets a client PUT ``key``; otherwise why not (for the 403)."""
    rules = (spec or {}).get("client_uploads")
    if not isinstance(rules, list) or not rules:
        return "cannot write to _derived/"
    root = f"_derived/{plugin_id}/"
    if not key.startswith(root) or not _safe_rel(key[len(root) :]) or key.endswith("/"):
        return "cannot write to _derived/"
    low = key.lower()
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        prefix = plugin_key(plugin_id, str(rule.get("prefix") or ""))
        if not prefix or not key.startswith(prefix if prefix.endswith("/") else prefix + "/"):
            continue
        suffixes = [str(s).lower() for s in rule.get("suffixes") or []]
        if suffixes and not any(low.endswith(s) for s in suffixes):
            return f"{posixpath.basename(key)}: plugin {plugin_id!r} takes {', '.join(suffixes)} here"
        cap = rule.get("max_bytes")
        if isinstance(cap, int) and size is not None and size > cap:
            return f"larger than plugin {plugin_id!r} takes here ({cap} bytes)"
        return None
    return f"plugin {plugin_id!r} takes no client uploads at {key}"


def client_upload_max_bytes(spec: dict | None, plugin_id: str, key: str) -> int | None:
    """The matching ``client_uploads`` rule's ``max_bytes`` cap for ``key``, or None."""
    rules = (spec or {}).get("client_uploads")
    if not isinstance(rules, list):
        return None
    root = f"_derived/{plugin_id}/"
    if not key.startswith(root) or not _safe_rel(key[len(root) :]) or key.endswith("/"):
        return None
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        prefix = plugin_key(plugin_id, str(rule.get("prefix") or ""))
        if not prefix or not key.startswith(prefix if prefix.endswith("/") else prefix + "/"):
            continue
        cap = rule.get("max_bytes")
        return cap if isinstance(cap, int) else None
    return None


def derived_plugin_id(key: str) -> str | None:
    parts = key.split("/")
    return parts[1] if len(parts) > 2 and parts[0] == "_derived" and parts[1] != "plugin_jobs" else None


# ------------------------------------------------------------------------------------ the submitter


def stamp_submitter(options: dict, spec: dict | None, user: User) -> dict:
    """``options`` with ``_submitted_by`` when ``spec`` asks for it (``stamp_user``); else as given."""
    if not (spec or {}).get("stamp_user"):
        return options
    who = {
        "sub": getattr(user, "sub", None),
        "display": getattr(user, "display_name", None) or getattr(user, "email", None),
    }
    return {**options, "_submitted_by": who}


# ------------------------------------------------------------------------------------ model actions


async def _has_keys(ctx: RestContext, scope_obj: Scope, key_prefix: str) -> bool:
    return bool(await ctx.storage.list_prefix(scope_obj, key_prefix))


async def _report_keys(ctx: RestContext, scope_obj: Scope, key_prefix: str) -> list[str]:
    entries = await ctx.storage.list_prefix(scope_obj, key_prefix)
    keys = sorted((e.key for e in entries if e.key.endswith(".json")), reverse=True)
    return keys[:MAX_REPORTS]


async def model_action_states(ctx: RestContext, scope_obj: Scope, model_ref: str) -> list[dict]:
    """Every plugin's model actions for ``model_ref`` that are visible, with ``enabled`` / ``reason``."""
    out: list[dict] = []
    for pid, spec in sorted((await all_plugin_specs(ctx)).items()):
        for action in spec.get("model_actions") or []:
            if not isinstance(action, dict) or not action.get("id") or not isinstance(action.get("options"), dict):
                continue
            vis = (action.get("visible_when") or {}).get("has_keys")
            if vis:
                key = plugin_key(pid, vis, model_ref)
                if key is None or not await _has_keys(ctx, scope_obj, key):
                    continue
            enabled, reason = True, None
            cond = action.get("enabled_when") or {}
            if cond.get("has_keys"):
                key = plugin_key(pid, cond["has_keys"], model_ref)
                if key is None or not await _has_keys(ctx, scope_obj, key):
                    enabled, reason = False, str(cond.get("reason") or "not available for this model yet")
            reports: list[str] = []
            if action.get("reports"):
                key = plugin_key(pid, action["reports"], model_ref)
                if key is not None:
                    reports = await _report_keys(ctx, scope_obj, key)
            out.append(
                {
                    "plugin_id": pid,
                    "id": action["id"],
                    "label": str(action.get("label") or action["id"]),
                    "title": action.get("title"),
                    "enabled": enabled,
                    "reason": reason,
                    "options": {**action["options"], "model_ref": model_ref},
                    "result": action.get("result"),
                    "reports": reports,
                    "online": spec.get("online", True),
                }
            )
    return out


@router.get("/scopes/{scope}/model-actions")
async def api_model_actions(
    request: Request,
    model: str,
    scope_obj: Scope = Depends(scope_from_path),
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    """The model actions plugins offer for ``model`` (``procedural/<id>`` or ``file/<key>``)."""
    if not _REF.match(model) or ".." in model.split("/"):
        raise HTTPException(status_code=400, detail="model is procedural/<id> or file/<key>")
    return JSONResponse({"model": model, "actions": await model_action_states(ctx, scope_obj, model)})
