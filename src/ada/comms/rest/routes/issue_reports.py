"""User-reported issues (Help > Report an issue) and the admin issue-report log.

* ``POST /api/issue-reports`` -- any signed-in user files a report. It must carry the minimum
  information (:func:`ada.comms.rest.issue_report.validate_report`, a 422 naming what is missing).
  The report is stored in the admin-only log, its attachments as files in an admin-only corpus, and
  it is posted to the configured issue tracker in the background as a short summary with a deep
  link back here. The reporter is told the report's id, never the tracker's.
* ``GET /api/admin/issue-reports`` and ``/{id}`` -- the log, for admins only (the admin router's
  ``require_admin``): a member gets a 403.
* ``GET /api/admin/issue-reports/{id}/assets/{name}`` -- an attachment (screenshot, recorded
  sequence) or the whole record as JSON.
* ``GET /api/admin/issue-reports/{id}/models`` -- per model the report refers to, whether this admin
  can open it now, and if not why (:func:`ada.comms.rest.report_model.model_states`).
* ``POST /api/admin/issue-reports/{id}/post`` -- post it to the tracker again (after configuring
  one, or after a failure).
"""

from __future__ import annotations

import json
import uuid
from importlib import metadata

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response

from ada.config import logger

from .. import auth as auth_module
from .. import db as db_module
from .. import issue_report as ir
from .. import report_model as rm
from ..auth import User
from ..scope import Scope
from .deps import RestContext, require_pool, rest_context

router = APIRouter()
admin_router = APIRouter()

#: The largest request body accepted (attachments are base64 / JSON text inside it).
MAX_REQUEST_BYTES = 32 * 1024 * 1024

_CONTENT_TYPES = {
    ir.SCREENSHOT_NAME: "image/png",
    ir.SEQUENCE_NAME: "application/json",
    ir.RECORD_NAME: "application/json",
}


def _report_scope() -> Scope:
    return Scope.corpus(ir.corpus_slug())


def _server_version() -> str | None:
    try:
        return metadata.version("ada-py")
    except metadata.PackageNotFoundError:
        return None


async def _ensure_corpus(pool) -> None:
    """Register the corpus so an admin can also browse the attachments in the Storage panel."""
    slug = ir.corpus_slug()
    try:
        if await db_module.get_corpus_by_slug(pool, slug) is None:
            await db_module.create_corpus(
                pool,
                slug=slug,
                name="Issue reports",
                description="Attachments of the issues users reported from the viewer.",
                created_by=None,
            )
    except Exception:  # noqa: BLE001 - losing the insert race is fine; the files are what matter
        logger.debug("issue reports: could not ensure corpus row %r", slug, exc_info=True)


async def public_url(pool) -> str:
    """The instance's public URL: the admin setting, else ``ADA_VIEWER_PUBLIC_URL``."""
    configured = None
    if pool is not None:
        try:
            configured = await db_module.get_setting(pool, ir.PUBLIC_URL_SETTING)
        except Exception:  # noqa: BLE001 - a settings read failing must not lose the report
            configured = None
    return (configured or "").strip() or ir.env_public_url()


def _error_id() -> str:
    """A short id that ties a generic error answer to its server log line."""
    return uuid.uuid4().hex[:12]


def _refused(exc: ir.ReportRejected) -> JSONResponse:
    """The 422 for a refused report: the fields to fix (names from :data:`ir.REPORT_FIELDS` only)
    and an error id. The exception's own text is logged, not returned."""
    error_id = _error_id()
    logger.info("issue reports: report refused (error id %s): %s", error_id, exc)
    missing = [name for name in ir.REPORT_FIELDS if name in exc.fields]
    detail = "the report is missing or has malformed: " + ", ".join(missing) if missing else "the report is malformed"
    return JSONResponse(
        {"detail": f"{detail} (error id {error_id})", "missing": missing, "error_id": error_id}, status_code=422
    )


async def post_report_issue(pool, row: dict, client=None) -> dict:
    """Open the tracker issue for the stored report ``row`` and record the outcome on it.

    ``client`` is the forge client (:mod:`ada.comms.rest.issue_client`); built from the configured
    issue target when not given. Never raises: the outcome is stored on the row and returned."""
    from .admin_audit_perf import load_issue_target_config

    report_id = row["id"]
    try:
        if client is None:
            cfg = await load_issue_target_config(pool)
            if cfg is None:
                await db_module.set_issue_report_post(
                    pool, report_id, status="skipped", error="no issue target configured"
                )
                return {"status": "skipped"}
            from .. import issue_client

            client = issue_client.build_client(
                cfg["kind"], repo=cfg["repo"], token=cfg["token"], base_url=cfg["base_url"]
            )
        link = ir.report_link(await public_url(pool), report_id)
        created = await client.create_issue(
            title=ir.report_issue_title(report_id, row["summary"]),
            body=ir.report_issue_body(
                report_id=report_id,
                created_at=row.get("created_at"),
                facts=ir.ReportFacts.of_row(row),
                link=link,
            ),
            labels=[ir.REPORT_LABEL],
        )
    except Exception as exc:  # noqa: BLE001 - recorded on the row, shown in Admin > Reports
        error_id = _error_id()
        logger.warning("issue reports: posting %s failed (error id %s): %s", report_id, error_id, exc)
        # The row keeps the (redacted) reason for Admin > Reports; the response names only the id.
        await db_module.set_issue_report_post(
            pool, report_id, status="failed", error=f"{ir.redact(str(exc))[:480]} (error id {error_id})"
        )
        return {"status": "failed", "error": f"posting the issue failed (error id {error_id})", "error_id": error_id}
    await db_module.set_issue_report_post(
        pool, report_id, status="posted", issue_number=created.number, issue_url=created.html_url
    )
    return {"status": "posted", "number": created.number, "url": created.html_url}


@router.post("/issue-reports")
async def file_issue_report(
    request: Request,
    background_tasks: BackgroundTasks,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    raw = await request.body()
    if len(raw) > MAX_REQUEST_BYTES:
        raise HTTPException(status_code=413, detail=f"the report is over {MAX_REQUEST_BYTES} bytes")
    try:
        body = json.loads(raw or b"{}")
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="the report must be JSON") from exc
    try:
        report = ir.validate_report(body)
    except ir.ReportRejected as exc:
        return _refused(exc)

    report_id = str(uuid.uuid4())
    env = dict(report.env)
    server = _server_version()
    if server:
        env["server_adapy_version"] = server
    for key in ("viewer_image_tag", "worker_image_tag"):
        value = getattr(ctx.settings, key, None)
        if value and not env.get(key):
            env[key] = value

    scope = _report_scope()
    assets: dict[str, dict] = {}
    files = [(ir.SCREENSHOT_NAME, report.screenshot), (ir.SEQUENCE_NAME, report.sequence)]
    if any(data for _, data in files):
        await _ensure_corpus(pool)
    for name, data in files:
        if data is None:
            continue
        key = ir.asset_key(report_id, name)
        await ctx.storage.put_bytes(scope, key, data)
        assets[name] = {"key": key, "size": len(data)}
        if name == ir.SEQUENCE_NAME and report.sequence_meta:
            assets[name].update(report.sequence_meta)

    row = await db_module.insert_issue_report(
        pool,
        report_id=report_id,
        user_sub=user.sub,
        user_name=user.display_name or None,
        user_email=user.email or None,
        summary=report.summary,
        what_happened=report.what_happened,
        expected=report.expected,
        steps=report.steps,
        trail=report.trail,
        console_errors=report.console_errors,
        env=env,
        model=report.model,
        assets=assets,
    )
    background_tasks.add_task(post_report_issue, pool, row)
    return JSONResponse({"id": report_id, "created_at": row.get("created_at")}, status_code=201)


@admin_router.get("/issue-reports")
async def admin_list_issue_reports(request: Request, limit: int = 100, offset: int = 0) -> JSONResponse:
    pool = require_pool(request)
    limit = max(1, min(int(limit), 500))
    rows = await db_module.list_issue_reports(pool, limit=limit, offset=max(0, int(offset)))
    return JSONResponse({"reports": rows, "public_url_configured": bool(await public_url(pool))})


def _report_id(report_id: str) -> str:
    try:
        return str(uuid.UUID(report_id))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail="not a report id") from exc


async def _row_or_404(pool, report_id: str) -> dict:
    row = await db_module.get_issue_report(pool, _report_id(report_id))
    if row is None:
        raise HTTPException(status_code=404, detail="no such report")
    return row


@admin_router.get("/issue-reports/{report_id}")
async def admin_get_issue_report(report_id: str, request: Request) -> JSONResponse:
    pool = require_pool(request)
    return JSONResponse(await _row_or_404(pool, report_id))


@admin_router.get("/issue-reports/{report_id}/models")
async def admin_issue_report_models(
    report_id: str,
    request: Request,
    user: User = Depends(auth_module.current_user),
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    row = await _row_or_404(pool, report_id)
    return JSONResponse({"models": await rm.model_states(row.get("model"), user, ctx.storage, pool)})


@admin_router.get("/issue-reports/{report_id}/assets/{name}")
async def admin_issue_report_asset(
    report_id: str,
    name: str,
    request: Request,
    ctx: RestContext = Depends(rest_context),
) -> Response:
    from .. import feedback as fb

    pool = require_pool(request)
    if name not in ir.ASSET_NAMES and fb.content_type(name) is None:
        raise HTTPException(status_code=404, detail="no such attachment")
    row = await _row_or_404(pool, report_id)
    headers = {"Content-Disposition": f'attachment; filename="report-{row["id"][:8]}-{name}"'}
    if name == ir.RECORD_NAME:
        return Response(json.dumps(row, indent=2), media_type="application/json", headers=headers)
    entry = (row.get("assets") or {}).get(name)
    if not entry:
        raise HTTPException(status_code=404, detail="the report has no such attachment")
    try:
        data = await ctx.storage.get_bytes(_report_scope(), entry["key"])
    except Exception as exc:  # noqa: BLE001 - deleted from the corpus meanwhile
        raise HTTPException(status_code=404, detail="the attachment is gone from storage") from exc
    return Response(
        data,
        media_type=_CONTENT_TYPES.get(name) or fb.content_type(name),
        headers={**headers, "X-Content-Type-Options": "nosniff"},
    )


@admin_router.post("/issue-reports/{report_id}/post")
async def admin_repost_issue_report(
    report_id: str,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: RestContext = Depends(rest_context),
) -> JSONResponse:
    pool = require_pool(request)
    row = await _row_or_404(pool, report_id)
    if row.get("post_status") == "posted":
        raise HTTPException(
            status_code=409, detail=f"already posted: {row.get('issue_url') or row.get('issue_number')}"
        )
    from .feedback import attach_logs, is_feedback_row, post_feedback_issue

    if is_feedback_row(row):
        waits, attempts = await db_module.report_post_state(pool, report_id)
        if waits:
            raise HTTPException(
                status_code=409, detail="the server is about to post this report; try again in a few minutes"
            )
        # An attempt that broke off, or got no answer, may have made the issue. None was made only where there
        # was no tracker.
        look_first = attempts > 0 or row.get("post_status") != "skipped"
        posted = await post_feedback_issue(pool, row, look_first=look_first)
        await db_module.finish_report_post(pool, report_id)
        background_tasks.add_task(attach_logs, pool, ctx.storage, row, posted)
        return JSONResponse(posted.answer)
    return JSONResponse(await post_report_issue(pool, row))
