"""The Feedback panel's routes (what is kept and what is sent: :mod:`ada.comms.rest.feedback`).

* ``GET  /api/feedback/config`` -- whether the panel is offered: the admin's switch is on AND an
  issue target is configured with its token present. Otherwise ``{"enabled": false}`` and the
  viewer hides the button. Says whether the user's notes go to the tracker (a private repository),
  never which repository, and with ``logs_to_tracker`` whether the console lines and the trace do
  (:mod:`ada.comms.rest.feedback_logs`): the panel then says so before sending. ``share`` says
  whether copies of models can be shared with the admins, why not (``no_database``,
  ``feedback_off``, ``off``, ``full``), how large they may be together, how many, whether one from
  disk goes ``direct`` to storage or as a ``stream`` through the server, and how many days a copy is
  kept (``kept_days``).
* ``POST /api/feedback`` -- file a feedback item: 404 while the panel is off, 422 naming what is
  missing, 413 / 429 for size / rate. Stored in the admin-only issue-report log (attachments in its
  corpus) with the version of each stored model it refers to, posted to the forge in the background.
  The answer never says whether a model it refers to exists. ``share``: the models the user chose to
  share with the admins, ``[{"model": <index in models>, "size": <bytes, of a local file>}]``; the answer
  then has what became of each (:func:`ada.comms.rest.report_share_files.start`). Without it nothing
  is shared, and nothing in it refuses the report. The issue of such a report waits for the files,
  two minutes at most (:mod:`ada.comms.rest.report_share_post`). ``logs_to_tracker``: true when the page
  told the reporter that the console lines and the trace are attached to the issue; without it they are not.
* ``GET  /api/feedback/mine`` -- the caller's own feedback and the automatic failure reports their
  conversions raised, each with its issue's status read from the forge (cached) and ``share``: null, or
  whether something is shared, how it ended, and how often others opened it and when last. ``?all=1``:
  an admin sees everyone's.
* ``GET  /api/feedback/{id}/assets/{name}`` -- an attachment, for its reporter or an admin.
* ``GET/PUT /api/admin/feedback/settings`` -- the switch, where items are posted, and whether the console
  lines and the trace are attached to the issue. A PUT takes ``enabled``, ``attach_logs`` or both.
"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse, Response

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from .. import feedback as fb
from .. import feedback_logs, issue_client
from .. import issue_report as ir
from .. import report_model as rm
from .. import report_share, report_share_files, report_share_post
from ..auth import User
from .body_limits import read_body_limited
from .deps import RestContext, require_pool, rest_context
from .issue_reports import (
    _ensure_corpus,
    _error_id,
    _refused,
    _report_id,
    _report_scope,
    _server_version,
    public_url,
)
from .report_shares import summary as share_summary

router = APIRouter()
admin_router = APIRouter()

#: What a refusal may name beside the report's own fields.
_FIELDS = frozenset({"images", "video", "trace", "category", "models", "view"})
_TRUE = ("1", "true", "yes", "on")
#: Server-set marker in a row's ``env``: filed from the Feedback panel (its issue body differs).
ORIGIN = "feedback"

# ── Forge reads, cached ─────────────────────────────────────────────────────────────────────────

#: Seconds a forge answer (an issue's state and labels, a repository's privacy) is reused.
CACHE_TTL_S = 300.0
_cache: dict[tuple, tuple[float, object]] = {}
#: At most this many forge reads at once for one log request.
_FORGE_CONCURRENCY = 4
#: At most this many items of a log get a live status per request (the newest).
STATUS_MAX = 40


def _cached(key: tuple):
    hit = _cache.get(key)
    if hit and time.monotonic() - hit[0] < CACHE_TTL_S:
        return True, hit[1]
    return False, None


def _remember(key: tuple, value) -> None:
    if len(_cache) > 2000:
        _cache.clear()
    _cache[key] = (time.monotonic(), value)


def clear_cache() -> None:
    _cache.clear()


def _client(cfg: dict):
    return issue_client.build_client(cfg["kind"], repo=cfg["repo"], token=cfg["token"], base_url=cfg["base_url"])


async def repo_private(cfg: dict, client=None) -> bool | None:
    """Whether the target repository is private (None: the forge could not say). Cached."""
    key = ("private", cfg["kind"], cfg["repo"], cfg.get("base_url"))
    hit, value = _cached(key)
    if hit:
        return value
    try:
        value = await (client or _client(cfg)).repo_is_private()
    except Exception as exc:  # noqa: BLE001 - unknown is treated as public
        logger.info("feedback: repository visibility unknown: %s", ir.redact(str(exc))[:200])
        value = None
    _remember(key, value)
    return value


async def _issue_by_number(cfg: dict, client, number: int):
    key = ("n", cfg["kind"], cfg["repo"], int(number))
    hit, value = _cached(key)
    if hit:
        return value
    try:
        value = await client.get_issue(int(number))
    except Exception as exc:  # noqa: BLE001 - shown as "status unknown"
        logger.debug("feedback: issue %s unreadable: %s", number, ir.redact(str(exc))[:200])
        value = None
    _remember(key, value)
    return value


async def _audit_issues(cfg: dict, client) -> list:
    """Every audit issue, open and closed. Cached: the log asks for many fingerprints at once."""
    key = ("audit", cfg["kind"], cfg["repo"], cfg.get("base_url"))
    hit, value = _cached(key)
    if hit:
        return value
    try:
        value = await client.list_issues_by_label("audit", state="all")
    except Exception as exc:  # noqa: BLE001 - shown as "status unknown"
        logger.debug("feedback: audit issues unreadable: %s", ir.redact(str(exc))[:200])
        value = []
    _remember(key, value)
    return value


async def _issue_by_fp(cfg: dict, client, fp: str):
    """The newest issue that tracks the fingerprint, or None."""
    from .. import audit_issue

    found = [i for i in await _audit_issues(cfg, client) if fp in audit_issue.issue_fps(i)]
    return max(found, key=lambda i: i.number) if found else None


# ── Settings ────────────────────────────────────────────────────────────────────────────────────


async def feedback_switch(pool) -> bool:
    return (await db_module.get_setting(pool, fb.ENABLED_SETTING) or "").strip().lower() in _TRUE


async def feedback_target(pool) -> dict | None:
    """The issue target (with its token) when the panel is offered, else None."""
    from .admin_audit_perf import load_issue_target_config

    if not await feedback_switch(pool):
        return None
    return await load_issue_target_config(pool)


@router.get("/feedback/config")
async def feedback_config(
    request: Request, _user: User = Depends(auth_module.current_user), ctx: RestContext = Depends(rest_context)
) -> JSONResponse:
    pool = getattr(request.app.state, "db_pool", None)
    cfg = await feedback_target(pool) if pool is not None else None
    if cfg is None:
        reason = "no_database" if pool is None else "feedback_off"
        return JSONResponse({"enabled": False, "share": {"enabled": False, "reason": reason}})
    private = await repo_private(cfg)
    return JSONResponse(
        {
            "enabled": True,
            "categories": [{"id": k, "label": v} for k, v in fb.CATEGORIES.items()],
            # The panel's warning: the title always goes to the tracker; the notes only to a
            # private repository.
            "notes_to_tracker": private is True,
            # So do the console lines and the trace, while an admin has switched that on.
            "logs_to_tracker": await feedback_logs.admin_state(pool, cfg, private) == "attached",
            # Whether copies of models can be shared with the admins (report_share.py), and how.
            "share": await report_share.public_config(pool, ctx.storage),
            "limits": {
                "images": fb.IMAGES_MAX,
                "image_bytes": fb.IMAGE_MAX_BYTES,
                "trace_bytes": fb.TRACE_MAX_BYTES,
                "video_bytes": fb.VIDEO_MAX_BYTES,
                "attachments_bytes": fb.ATTACHMENTS_MAX_BYTES,
                "per_hour": fb.RATE_LIMIT,
            },
        }
    )


# ── Filing ──────────────────────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Posted:
    """How posting a report went (``answer``, as an admin gets it) and, when its issue is there, where."""

    answer: dict
    cfg: dict | None = None
    client: object = None


async def attach_logs(pool, storage, row: dict, posted: Posted) -> None:
    """What follows once the issue of ``row`` is posted and saved as such
    (:func:`ada.comms.rest.feedback_logs.attach`). Never raises."""
    if posted.answer["status"] == "posted":
        number = posted.answer["number"]
        await feedback_logs.attach(pool, storage, row, cfg=posted.cfg, client=posted.client, number=number)


async def post_with_logs(pool, storage, row: dict) -> None:
    """Post the issue of a report just sent, and attach its logs."""
    await attach_logs(pool, storage, row, await post_feedback_issue(pool, row))


async def post_feedback_issue(
    pool, row: dict, client=None, cfg: dict | None = None, *, look_first: bool = False
) -> Posted:
    """Open the forge issue for the stored feedback ``row``; the outcome is stored on the row and
    returned. Its logs are attached by :func:`attach_logs`, afterwards. A forge that fails never raises.
    ``look_first``: an earlier attempt may have made the issue without saving its number, so one with this
    title (it has the report's id) is taken instead."""
    from .admin_audit_perf import load_issue_target_config

    report_id = row["id"]
    try:
        if cfg is None:
            cfg = await load_issue_target_config(pool)
        if cfg is None:
            await db_module.set_issue_report_post(pool, report_id, status="skipped", error="no issue target configured")
            return Posted({"status": "skipped"})
        if client is None:
            client = _client(cfg)
        private = await repo_private(cfg, client)
        assets = row.get("assets") or {}
        trace = assets.get(fb.TRACE_NAME) or {}
        text = (
            {"notes": row.get("what_happened"), "expected": row.get("expected"), "steps": row.get("steps")}
            if private is True
            else None
        )
        category = row.get("category") or "bug"
        title = fb.issue_title(category, report_id, row["summary"], row.get("model"))
        link = ir.report_link(await public_url(pool), report_id)
        # One that can't be looked for is not made either: the attempt fails, and can be repeated.
        since = datetime.fromisoformat(str(row["created_at"])) if look_first else None
        created = await client.find_issue_by_title(title, since=since) if look_first else None
        # Asked last: what the issue says is so when it is posted.
        shared = created is None and await db_module.report_has_shared_copy(pool, report_id)
        created = created or await client.create_issue(
            title=title,
            body=fb.issue_body(
                report_id=report_id,
                category=category,
                created_at=row.get("created_at"),
                facts=ir.ReportFacts.of_row(row),
                link=link,
                attachments={
                    "images": sum(1 for n in assets if n.startswith("image-")),
                    "trace": bool(trace),
                    "trace_events": trace.get("events", 0),
                    "video": any(n in assets for n in fb.VIDEO_NAMES.values()),
                },
                text=text,
                model=row.get("model"),
                shared=shared,
            ),
            labels=fb.issue_labels(category),
        )
    except Exception as exc:  # noqa: BLE001 - recorded on the row, shown in Admin > Reports
        error_id = _error_id()
        # A forge may quote what it was sent, and a store or a client an address.
        why = ir.redact(rm.hide_models(str(exc), rm.private_words(row.get("model"))))
        logger.warning("feedback: posting %s failed (error id %s): %s", report_id, error_id, why[:300])
        await db_module.set_issue_report_post(
            pool, report_id, status="failed", error=f"{why[:480]} (error id {error_id})"
        )
        answer = {"status": "failed", "error": f"posting the issue failed (error id {error_id})", "error_id": error_id}
        return Posted(answer)
    await db_module.set_issue_report_post(
        pool, report_id, status="posted", issue_number=created.number, issue_url=created.html_url
    )
    return Posted({"status": "posted", "number": created.number, "url": created.html_url}, cfg, client)


def is_feedback_row(row: dict) -> bool:
    return (row.get("env") or {}).get("origin") == ORIGIN


@router.post("/feedback")
async def file_feedback(
    request: Request,
    background_tasks: BackgroundTasks,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    if await feedback_target(pool) is None:
        raise HTTPException(status_code=404, detail="feedback is not enabled on this server")
    raw = await read_body_limited(
        request, fb.MAX_REQUEST_BYTES, detail=f"the feedback is over {fb.MAX_REQUEST_BYTES} bytes"
    )
    if await db_module.count_issue_reports_since(pool, user.sub, fb.RATE_WINDOW_S) >= fb.RATE_LIMIT:
        raise HTTPException(status_code=429, detail=f"at most {fb.RATE_LIMIT} feedback items an hour: try again later")
    try:
        body = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="the feedback must be JSON") from exc
    try:
        item = fb.validate_feedback(body)
    except ir.ReportRejected as exc:
        if set(exc.fields) & _FIELDS:
            error_id = _error_id()
            logger.info("feedback: refused (error id %s): %s", error_id, exc)
            bad = sorted(set(exc.fields) & _FIELDS)
            return JSONResponse(
                {
                    "detail": f"not accepted: {', '.join(bad)} (error id {error_id})",
                    "missing": bad,
                    "error_id": error_id,
                },
                status_code=422,
            )
        return _refused(exc)

    report = item.report
    report_id = str(uuid.uuid4())
    env = dict(report.env)
    env["origin"] = ORIGIN
    server = _server_version()
    if server:
        env["server_adapy_version"] = server
    for key in ("viewer_image_tag", "worker_image_tag"):
        value = getattr(ctx.settings, key, None)
        if value and not env.get(key):
            env[key] = value

    files: list[tuple[str, bytes, dict]] = []
    if report.screenshot is not None:
        files.append((ir.SCREENSHOT_NAME, report.screenshot, {}))
    if report.sequence is not None:
        files.append((ir.SEQUENCE_NAME, report.sequence, dict(report.sequence_meta)))
    for name, data, ctype in item.images:
        files.append((name, data, {"content_type": ctype}))
    if item.trace is not None:
        files.append((fb.TRACE_NAME, item.trace, dict(item.trace_meta)))
    if item.video is not None:
        name, data, ctype = item.video
        files.append((name, data, {"content_type": ctype}))

    scope = _report_scope()
    assets: dict[str, dict] = {}
    if files:
        await _ensure_corpus(pool)
    for name, data, meta in files:
        key = f"{report_id}/{name}"
        await ctx.storage.put_bytes(scope, key, data)
        assets[name] = {"key": key, "size": len(data), **meta}

    model = dict(report.model or {})
    if item.models:
        model["refs"] = await rm.stamp_models(item.models, user, ctx.storage, pool)
    if item.view:
        model["view"] = item.view

    # Only when the page says that it told the reporter, and while it is so: later changes of the setting make no
    # report go further than its reporter was told.
    told = body.get("logs_to_tracker") is True and await feedback_logs.switched_on(pool)
    share, now = report_share_files.wishes(body.get("share")), datetime.now(timezone.utc)
    row = await db_module.insert_issue_report(
        pool,
        report_id=report_id,
        user_sub=user.sub,
        user_name=user.display_name or None,
        # The reporter is recorded by their user id; the e-mail is not kept for feedback.
        user_email=None,
        summary=report.summary,
        what_happened=report.what_happened,
        expected=report.expected,
        steps=report.steps,
        trail=report.trail,
        console_errors=report.console_errors,
        env=env,
        model=model or None,
        assets=assets,
        category=item.category,
        **({"share": (now + report_share.MAX_AGE, now + report_share_post.WAIT)} if share else {}),
        **({"tracker_logs": {"told": True}} if told else {}),
    )
    answer = {"id": report_id, "created_at": row.get("created_at")}
    if share:
        # The report is stored; whatever happens to its files, it stays and its issue is due.
        started = await report_share_files.start(ctx, pool, user, report_id, item.models, share, now=now)
        answer["share"] = started.answers
        background_tasks.add_task(report_share_files.copy_stored, ctx, pool, report_id, started.copies)
        background_tasks.add_task(report_share_post.post_when_settled, pool, ctx.storage, report_id)
    else:
        background_tasks.add_task(post_with_logs, pool, ctx.storage, row)
    return JSONResponse(answer, status_code=201)


# ── The log ─────────────────────────────────────────────────────────────────────────────────────


def _status_view(issue, *, link_ok: bool) -> dict:
    status = fb.issue_status(issue.state, issue.state_reason, issue.labels)
    return {
        "number": issue.number,
        "state": issue.state,
        "url": issue.html_url if link_ok else None,
        "labels": [x for x in issue.labels if x.startswith(("triage:", "status:", "release:", "feedback:"))],
        "status": status,
    }


@router.get("/feedback/mine")
async def feedback_log(
    request: Request,
    everyone_q: int = Query(0, alias="all"),
    user: User = Depends(auth_module.current_user),
) -> JSONResponse:
    pool = require_pool(request)
    everyone = bool(everyone_q) and user.is_admin
    sub = None if everyone else user.sub
    reports = await db_module.list_issue_reports(pool, limit=100, user_sub=sub)
    failures = await db_module.list_user_failures(pool, user_sub=sub, days=90, limit=50)
    shares = await db_module.report_share_summaries(pool, [r["id"] for r in reports])

    items: list[dict] = []
    for r in reports:
        post = r.get("post_status") or "pending"
        code, words = fb.POST_STATUS_WORDS.get(post, ("stored", post))
        items.append(
            {
                "kind": "feedback",
                "id": r["id"],
                "at": r.get("created_at"),
                "title": r.get("summary") or "",
                "category": r.get("category") or "bug",
                "user": r.get("user_name") if everyone else None,
                "post_status": post,
                "attachments": sorted(n for n in (r.get("assets") or {}) if fb.content_type(n)),
                "issue_number": r.get("issue_number"),
                "share": (
                    {**share_summary(share, share["states"]), "opened": share["opened"]}
                    if (share := shares.get(r["id"]))
                    else None
                ),
                "issue": None,
                "status": {"code": code, "label": words, "release": [], "tags": []},
            }
        )
    for f in failures:
        items.append(
            {
                "kind": "crash",
                "id": f"fp:{f['fp']}",
                "at": f.get("ts"),
                "title": fb.crash_title(f.get("target_format"), f.get("key")),
                "category": "crash",
                "user": f.get("user_sub") if everyone else None,
                "occurrences": f.get("occurrences", 1),
                "fp": f["fp"],
                "issue": None,
                "status": {"code": "stored", "label": "Recorded automatically", "release": [], "tags": []},
            }
        )
    items.sort(key=lambda x: x.get("at") or "", reverse=True)

    from .admin_audit_perf import load_issue_target_config

    cfg = await load_issue_target_config(pool)
    if cfg is not None:
        client = _client(cfg)
        private = await repo_private(cfg, client)
        link_ok = user.is_admin or private is False
        sem = asyncio.Semaphore(_FORGE_CONCURRENCY)
        if any(i["kind"] == "crash" for i in items[:STATUS_MAX]):
            await _audit_issues(cfg, client)  # once, before the items ask for it side by side

        async def fill(item: dict) -> None:
            async with sem:
                if item["kind"] == "feedback" and item.get("issue_number"):
                    issue = await _issue_by_number(cfg, client, item["issue_number"])
                elif item["kind"] == "crash":
                    issue = await _issue_by_fp(cfg, client, item["fp"])
                else:
                    return
            if issue is not None:
                item["issue"] = _status_view(issue, link_ok=link_ok)
                item["status"] = item["issue"]["status"]

        await asyncio.gather(*(fill(i) for i in items[:STATUS_MAX]))
    for item in items:
        item.pop("issue_number", None)
        if not everyone:
            item.pop("fp", None)
    return JSONResponse({"items": items, "all": everyone, "configured": cfg is not None})


@router.get("/feedback/{report_id}/assets/{name}")
async def feedback_asset(
    report_id: str,
    name: str,
    request: Request,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> Response:
    pool = require_pool(request)
    ctype = fb.content_type(name)
    if ctype is None:
        raise HTTPException(status_code=404, detail="no such attachment")
    row = await db_module.get_issue_report(pool, _report_id(report_id))
    # Someone else's item reads as missing: its existence is not confirmed.
    if row is None or (row.get("user_sub") != user.sub and not user.is_admin):
        raise HTTPException(status_code=404, detail="no such feedback item")
    entry = (row.get("assets") or {}).get(name)
    if not entry:
        raise HTTPException(status_code=404, detail="no such attachment")
    try:
        data = await ctx.storage.get_bytes(_report_scope(), entry["key"])
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=404, detail="the attachment is gone from storage") from exc
    headers = {
        "Content-Disposition": f'inline; filename="feedback-{row["id"][:8]}-{name}"',
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "private, no-store",
    }
    return Response(data, media_type=ctype, headers=headers)


# ── Admin ───────────────────────────────────────────────────────────────────────────────────────


async def _settings_view(pool) -> dict:
    from .admin_audit_perf import load_issue_target_config

    cfg = await load_issue_target_config(pool)
    kind = await db_module.get_setting(pool, "audit.issue_target.kind") or "disabled"
    repo = await db_module.get_setting(pool, "audit.issue_target.repo") or ""
    enabled = await feedback_switch(pool)
    private = await repo_private(cfg) if cfg is not None else None
    return {
        "enabled": enabled,
        "target": {"kind": kind, "repo": repo, "ready": cfg is not None},
        # What users see: the switch AND a ready target.
        "offered": enabled and cfg is not None,
        "notes_to_tracker": private is True,
        "attach_logs": await feedback_logs.switched_on(pool),
        # What that does now: "off", "attached", or why nothing is attached.
        "logs_state": await feedback_logs.admin_state(pool, cfg, private),
        "categories": list(fb.CATEGORIES),
    }


@admin_router.get("/feedback/settings")
async def admin_feedback_settings(request: Request) -> JSONResponse:
    return JSONResponse(await _settings_view(require_pool(request)))


@admin_router.put("/feedback/settings")
async def admin_feedback_settings_set(request: Request, user: User = Depends(auth_module.current_user)) -> JSONResponse:
    pool = require_pool(request)
    body = await request.json() if await request.body() else {}
    keys = {"enabled": fb.ENABLED_SETTING, "attach_logs": feedback_logs.ENABLED_SETTING}
    if not isinstance(body, dict) or not body or not all(k in keys and isinstance(v, bool) for k, v in body.items()):
        raise HTTPException(
            status_code=400, detail='body must be {"enabled": true|false, "attach_logs": true|false}, or one of them'
        )
    for name, value in body.items():
        await db_module.set_setting(pool, keys[name], "true" if value else "false", updated_by=user.sub)
    return JSONResponse(await _settings_view(pool))
