"""Debug bundles: the zip the audit issue bot attaches to an issue it opens or reopens.

A bundle holds what a developer needs to reproduce one failure fingerprint without access to the
instance:

* ``source/<file>`` -- the input that failed: the failure-corpus copy when capture took one (the
  exact bytes), else the file in its own scope; left out, with the reason in the README, when it
  is gone or larger than the configured cap;
* ``traces/<n>-audit-<id>.txt`` -- the full error and traceback of every failing row of the
  fingerprint in this sync (the issue body quotes only the last lines of the first);
* ``logs/audit-<id>.log`` -- each row's captured job log, its end when it is long;
* ``steps/audit-<id>.json`` -- what led up to the failure, for each distinct failing input: the
  earlier audit rows on that input (uploads, conversions, the conversion that produced the derived
  file a view then failed on, retries), and the cell's results across audit runs (when it last
  passed, on which worker image). The README renders the first as a timeline;
* ``manifest.json`` and ``README.md`` -- which rows, scopes, keys and worker images these are, with
  each row's ``convert_meta`` (the engine that ran and its effective non-default ``ADA_*``
  options), which a faithful reproduction needs.

What a user clicked in the browser before the failure is not recorded server-side, so it is not
here; a user report (``issue_report``) is where such steps are written down.

Errors, tracebacks and logs are redacted like the issue body (``issue_report.redact``): a failure
inside a presigned download quotes the link, signature included.

Opt-in per instance (Admin > Issue target), and only ever uploaded to a private repository, or to
a public one whose forge host is internal-only (asserted by the admin and verified by DNS, see
``host_exposure``): the input file may be proprietary. See
``routes.admin_audit_perf.bundle_attacher``.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import secrets
import zipfile
from datetime import datetime, timezone
from typing import Awaitable, Callable

from ada.config import logger

from .failure_capture import failure_scope
from .issue_report import redact
from .scope import Scope

#: Rows of one fingerprint a bundle carries traces for, and logs for.
MAX_TRACES = 50
MAX_LOGS = 10
#: Distinct failing inputs a bundle records the lead-up of.
MAX_STEP_INPUTS = 3

#: ``steps_for(job)`` -> ``{"before": [audit rows on the input, oldest first], "history": [the
#: cell's audit-run results, newest first]}``; the route wires it to the database.
StepsFor = Callable[[dict], Awaitable[dict]]
#: A job log longer than this is cut to its end, where the reason is.
MAX_LOG_BYTES = 4 * 1024 * 1024
#: The default cap on the source file, in MB (Admin > Issue target can change it).
DEFAULT_MAX_SOURCE_MB = 25

_UNSAFE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_name(name: str, fallback: str = "source") -> str:
    """A file name fit for a zip entry and an upload name: the basename, odd characters folded."""
    base = (name or "").replace("\\", "/").rsplit("/", 1)[-1]
    base = _UNSAFE.sub("_", base).strip("._")
    return base[:120] or fallback


def bundle_name(fp: str, run_id: str, *, issue: int | None = None, now: datetime | None = None) -> str:
    """``audit-<fp>-issue<n>-<run>-<utc stamp>-<random>.zip``.

    Every bundle shares one place on GitHub (the bundle draft release), so two must never share a
    name: the fingerprint and issue tell them apart across issues, the run and the stamp across a
    reopened issue's bundles, and the random suffix covers two uploads in one second. An upload
    that still meets a taken name retries with a fresh suffix (``upload_unique``)."""
    stamp = (now or datetime.now(timezone.utc)).strftime("%Y%m%dT%H%M%SZ")
    run = _safe_name(str(run_id), "run")[:40]
    issue_part = f"-issue{issue}" if issue is not None else ""
    return f"audit-{fp}{issue_part}-{run}-{stamp}-{secrets.token_hex(3)}.zip"


#: Upload attempts when the forge says the name is taken.
_NAME_RETRIES = 3


async def upload_unique(client, number: int, *, fp: str, run_id: str, data: bytes) -> tuple[str, str]:
    """Upload ``data`` for issue ``number`` under a fresh :func:`bundle_name`; on a name clash
    (GitHub answers 422 ``already_exists``) retry with a new one. Returns ``(name, url)``."""
    from .issue_client import IssueClientError

    last: Exception | None = None
    for _ in range(_NAME_RETRIES):
        name = bundle_name(fp, run_id, issue=number)
        try:
            return name, await client.upload_bundle(number, name=name, data=data)
        except IssueClientError as exc:
            if exc.status == 422 and "already_exists" in (exc.body or ""):
                last = exc
                continue
            raise
    raise last or RuntimeError("bundle upload: no free name")


# ── The issue body's bundle list ─────────────────────────────────────────────────────────────────

_BUNDLES_START = "<!-- ada-bundles:start -->"
_BUNDLES_END = "<!-- ada-bundles:end -->"
_BUNDLE_LINE = re.compile(r"^- \[`(?P<name>[^`]+)`\]\((?P<url>[^)]*)\)(?P<rest>.*)$")


def bundle_links(body: str | None) -> list[tuple[str, str]]:
    """The ``(name, url)`` bundles the issue body lists, oldest first."""
    if not body or _BUNDLES_START not in body:
        return []
    block = body.split(_BUNDLES_START, 1)[1].split(_BUNDLES_END, 1)[0]
    return [(m.group("name"), m.group("url")) for m in map(_BUNDLE_LINE.match, block.splitlines()) if m]


def with_bundle_link(body: str | None, name: str, url: str, when: str | None = None) -> str:
    """``body`` with the bundle ``name`` -> ``url`` added to its "Debug bundles" list (the list is
    added, just above the footer rule, when the body has none). Earlier bundles stay listed."""
    body = body or ""
    when_part = f" — {when}" if when else ""
    line = f"- [`{name}`]({url}){when_part}"
    if _BUNDLES_START in body and _BUNDLES_END in body:
        head, rest = body.split(_BUNDLES_START, 1)
        block, tail = rest.split(_BUNDLES_END, 1)
        lines = [ln for ln in block.strip("\n").splitlines() if ln.strip()]
        if not any(name in ln for ln in lines):
            lines.append(line)
        return head + _BUNDLES_START + "\n" + "\n".join(lines) + "\n" + _BUNDLES_END + tail
    block = (
        _BUNDLES_START
        + "\n**Debug bundles** (failing input, stack traces, job logs, lead-up; repository access required):\n"
        + line
        + "\n"
        + _BUNDLES_END
    )
    rule = "\n\n---\n"
    if rule in body:
        i = body.rindex(rule)
        return body[:i].rstrip() + "\n\n" + block + body[i:]
    return body.rstrip() + "\n\n" + block


def _scope_of_row(job: dict) -> Scope:
    kind = job.get("scope_kind")
    return Scope.shared() if kind == "shared" else Scope(kind=kind, id=job.get("scope_id"))  # type: ignore[arg-type]


async def _read_source(storage, jobs: list[dict], max_bytes: int) -> tuple[str | None, bytes | None, str]:
    """The first readable failing input among ``jobs``: ``(file name, bytes, note)``. The note says
    where it came from, or why there is none."""
    notes: list[str] = []
    for job in jobs:
        key = job.get("key")
        if not key:
            continue
        candidates: list[tuple[Scope, str, str]] = []
        if job.get("failure_key"):
            candidates.append((failure_scope(), job["failure_key"], "the failure-corpus copy"))
        candidates.append((_scope_of_row(job), key, "the file in its own scope"))
        for scope, k, what in candidates:
            try:
                head = await storage.head(scope, k)
            except Exception:  # noqa: BLE001 - try the next copy
                head = None
            if head is None:
                continue
            size = head.get("size")
            if isinstance(size, int) and size > max_bytes:
                notes.append(
                    f"audit row {job.get('id')}: the input is {size / 1e6:.1f} MB, over the "
                    f"{max_bytes / 1e6:.0f} MB cap set in Admin > Issue target; not included."
                )
                break
            try:
                data = await storage.get_bytes(scope, k)
            except Exception:  # noqa: BLE001
                continue
            if len(data) > max_bytes:
                notes.append(f"audit row {job.get('id')}: the input is over the size cap; not included.")
                break
            return _safe_name(key), data, f"audit row {job.get('id')}, from {what}."
        else:
            notes.append(f"audit row {job.get('id')}: the input is gone and no copy was preserved.")
    return None, None, " ".join(notes) or "No failing row names an input file."


async def _read_log(storage, job: dict) -> str | None:
    key = job.get("log_key")
    if not key:
        return None
    try:
        data = await storage.get_bytes(_scope_of_row(job), key)
    except Exception:  # noqa: BLE001 - the bundle is still worth having without it
        return None
    text = data[-MAX_LOG_BYTES:].decode("utf-8", errors="replace")
    if len(data) > MAX_LOG_BYTES:
        text = f"[… cut: only the last {MAX_LOG_BYTES // (1024 * 1024)} MB of the log …]\n" + text
    return redact(text)


def _trace_text(job: dict) -> str:
    parts = [
        f"audit row: {job.get('id')}",
        f"conversion: {job.get('key')} -> {job.get('target_format')}",
        f"scope: {job.get('scope_kind')}:{job.get('scope_id') or ''}",
        f"status: {job.get('status')}",
    ]
    if job.get("ts"):
        parts.append(f"failed at: {job['ts']}")
    if job.get("worker_image_tag"):
        parts.append(f"worker image: {job['worker_image_tag']}")
    if job.get("convert_meta"):
        parts.append("convert_meta: " + json.dumps(job["convert_meta"], default=str, sort_keys=True))
    parts += ["", "error:", redact(job.get("error")) or "(none recorded)", "", "traceback:"]
    parts.append(redact(job.get("traceback")) or "(none recorded)")
    return "\n".join(parts) + "\n"


def _first_line(text: str | None, n: int = 100) -> str:
    line = (redact(text) or "").strip().splitlines()[0] if text and text.strip() else ""
    return line if len(line) <= n else line[: n - 1] + "…"


def _timeline(job: dict, steps: dict) -> list[str]:
    """Markdown for the README: the input's lead-up to the failure, then the cell's run history."""
    out = [f"## What led up to the failure (audit row {job.get('id')})", ""]
    before = steps.get("before") or []
    if before:
        out += ["Earlier actions on the same input, oldest first:", ""]
        out += ["| row | when | action | target | status | worker image | note |", "|---|---|---|---|---|---|---|"]
        for s in before:
            out.append(
                f"| {s.get('id')} | {s.get('ts') or ''} | {s.get('action') or ''} | {s.get('target_format') or ''} "
                f"| {s.get('status') or ''} | {s.get('worker_image_tag') or ''} | {_first_line(s.get('error'))} |"
            )
        out.append(
            f"| **{job.get('id')}** | {job.get('ts') or ''} | {job.get('action') or ''} | {job.get('target_format') or ''} "
            f"| **{job.get('status')}** | {job.get('worker_image_tag') or ''} | {_first_line(job.get('error'))} |"
        )
    else:
        out.append("No earlier action on this input is recorded.")
    history = steps.get("history") or []
    if history:
        last_ok = next((h for h in history if h.get("status") in ("ok", "done")), None)
        out += ["", f"This cell's results across audit runs ({len(history)} shown, newest first):"]
        if last_ok:
            out.append(
                f"it last passed in audit row {last_ok.get('id')} at {last_ok.get('ts')} on worker image "
                f"`{last_ok.get('worker_image_tag') or 'unknown'}`."
            )
        else:
            out.append("it has not passed in any recorded run.")
    out.append("")
    return out


def _readme(
    fp: str,
    ctx: dict,
    run: dict,
    source_name: str | None,
    source_note: str,
    n_traces: int,
    n_logs: int,
    timeline: list[str] | None = None,
) -> str:
    lines = [
        f"# Debug bundle for audit fingerprint `{fp}`",
        "",
        f"- Conversion: `{ctx.get('source_ext')}` → `{ctx.get('target_format')}`",
        f"- Run: `{run.get('id')}`" + (f" (started {run['started_at']})" if run.get("started_at") else ""),
        f"- Failing rows in this bundle: {n_traces} (traces/), with {n_logs} job log(s) (logs/)",
        (
            f"- Source file: `source/{source_name}` — {source_note}"
            if source_name
            else f"- Source file: none. {source_note}"
        ),
        "",
        "manifest.json lists each row's scope, key, target and worker image. Errors, tracebacks",
        "and logs are redacted of URL query strings and credential-looking values.",
        "",
        "To reproduce: convert `source/<file>` to the target format with the worker image and the",
        "`convert_meta` options (the effective non-default `ADA_*` settings) named in the manifest.",
        "steps/ holds, per failing input, the earlier actions on it and the cell's run history.",
        "",
    ]
    lines += timeline or []
    return "\n".join(lines) + "\n"


def _zip(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for name, data in entries:
            zf.writestr(name, data)
    return buf.getvalue()


async def _collect_steps(jobs: list[dict], steps_for: StepsFor | None) -> list[tuple[dict, dict]]:
    """``(row, steps)`` for the first :data:`MAX_STEP_INPUTS` distinct failing inputs. A lookup that
    fails is skipped: the bundle is still worth having without it."""
    if steps_for is None:
        return []
    out: list[tuple[dict, dict]] = []
    seen: set[tuple] = set()
    for job in jobs:
        ident = (job.get("scope_kind"), job.get("scope_id"), job.get("key"))
        if not job.get("key") or ident in seen:
            continue
        seen.add(ident)
        try:
            steps = await steps_for(job)
        except Exception:  # noqa: BLE001
            continue
        out.append((job, steps or {}))
        if len(out) >= MAX_STEP_INPUTS:
            break
    return out


def _redacted_steps(steps: dict) -> dict:
    return {
        part: [{**s, "error": redact(s.get("error")) or None} for s in (steps.get(part) or [])]
        for part in ("before", "history")
    }


async def build_bundle(
    storage,
    *,
    fp: str,
    ctx: dict,
    run: dict,
    max_source_bytes: int,
    steps_for: StepsFor | None = None,
) -> tuple[bytes, dict]:
    """Build the bundle for fingerprint ``fp``: ``(zip bytes, info)``. The name is given at upload
    (:func:`upload_unique`), so a retry after a clash gets a fresh one.

    ``ctx`` is the sync's per-fingerprint context (``audit_issue.sync_run_issues``); its ``jobs``
    are the failing rows. ``steps_for`` looks up what led up to a row's failure (see
    :data:`StepsFor`). ``info`` counts what went in, for the issue comment."""
    jobs = list(ctx.get("jobs") or [])[:MAX_TRACES]
    source_name, source, source_note = await _read_source(storage, jobs, max_source_bytes)
    step_sets = await _collect_steps(jobs, steps_for)
    entries: list[tuple[str, bytes]] = []
    for job, steps in step_sets:
        payload = {"failed_row": job.get("id"), "key": job.get("key"), **_redacted_steps(steps)}
        entries.append(
            (f"steps/audit-{job.get('id')}.json", json.dumps(payload, indent=2, default=str).encode("utf-8"))
        )
    for i, job in enumerate(jobs, 1):
        entries.append((f"traces/{i:02d}-audit-{job.get('id')}.txt", _trace_text(job).encode("utf-8")))
    n_logs = 0
    for job in jobs:
        if n_logs >= MAX_LOGS:
            break
        text = await _read_log(storage, job)
        if text is not None:
            entries.append((f"logs/audit-{job.get('id')}.log", text.encode("utf-8")))
            n_logs += 1
    manifest = {
        "fingerprint": fp,
        "source_ext": ctx.get("source_ext"),
        "target_format": ctx.get("target_format"),
        "run": {"id": run.get("id"), "started_at": run.get("started_at")},
        "source": {"file": f"source/{source_name}" if source_name else None, "note": source_note},
        "rows": [
            {
                "id": j.get("id"),
                "scope": f"{j.get('scope_kind')}:{j.get('scope_id') or ''}",
                "key": j.get("key"),
                "target_format": j.get("target_format"),
                "status": j.get("status"),
                "failed_at": j.get("ts"),
                "worker_image_tag": j.get("worker_image_tag"),
                "failure_key": j.get("failure_key"),
                "action": j.get("action"),
                "convert_meta": j.get("convert_meta"),
            }
            for j in jobs
        ],
    }
    entries.append(("manifest.json", json.dumps(manifest, indent=2, default=str).encode("utf-8")))
    timeline = _timeline(*step_sets[0]) if step_sets else None
    readme = _readme(fp, ctx, run, source_name, source_note, len(jobs), n_logs, timeline)
    entries.append(("README.md", readme.encode("utf-8")))
    if source is not None and source_name:
        entries.append((f"source/{source_name}", source))
    data = await asyncio.to_thread(_zip, entries)
    info = {
        "run_id": str(run.get("id") or "run"),
        "source": source_name,
        "source_note": source_note,
        "traces": len(jobs),
        "logs": n_logs,
        "steps": len(step_sets),
        "bytes": len(data),
    }
    return data, info


def bundle_comment(name: str, url: str, info: dict) -> str:
    """The issue comment linking an uploaded bundle."""
    what = [f"{info['traces']} stack trace(s)", f"{info['logs']} job log(s)"]
    if info.get("steps"):
        what.append("the steps that led up to it")
    what.insert(0, "the failing input file" if info.get("source") else "no input file (see README)")
    size = info.get("bytes") or 0
    link = f"[`{name}`]({url})" if url else f"`{name}`"
    return (
        f"**Debug bundle:** {link} ({size / 1e6:.1f} MB) — " + ", ".join(what) + ".\n\n"
        "_Attached by the issue bot because debug bundles are switched on for this repository. "
        "The zip's README says which audit rows it holds; the issue body lists every bundle._"
    )


def db_steps_for(pool) -> StepsFor:
    """:data:`StepsFor` on the database: the earlier rows on the input, and the cell's audit-run
    history."""
    from . import db as db_module

    async def steps_for(job: dict) -> dict:
        before: list[dict] = []
        if job.get("id") is not None and job.get("key"):
            before = await db_module.audit_log_steps_before(
                pool,
                scope_kind=job.get("scope_kind"),
                scope_id=job.get("scope_id"),
                key=job["key"],
                before_id=int(job["id"]),
            )
        history: list[dict] = []
        if job.get("key") and job.get("target_format"):
            history = await db_module.audit_log_history_for_cell(pool, job["key"], job["target_format"], limit=20)
        return {"before": before, "history": history}

    return steps_for


# ── The worker job ───────────────────────────────────────────────────────────────────────────────
#
# The issue bot never builds or uploads a bundle on the API: it submits an ``issue_bundle`` job
# (``formats.issue_bundle``) and a worker does both. The job's options name the forge and the
# token's ENVIRONMENT VARIABLE, never the token: a queue message is persisted, and a secret has no
# business there. So a worker that runs these jobs needs the same Secret mounted as the API.

JOB_KIND = "issue_bundle"


def job_options(*, cfg: dict, number: int, fp: str, ctx: dict, run: dict) -> dict:
    """The ``conversion_options`` of a bundle job: what the worker needs, and no secret."""
    jobs = [j for j in (ctx.get("jobs") or []) if j.get("id") is not None][:MAX_TRACES]
    return {
        "forge": {
            "kind": cfg["kind"],
            "repo": cfg["repo"],
            "base_url": cfg.get("base_url"),
            "token_env": cfg["token_env"],
            # The assertion as the sync saw it; the worker also re-reads the live setting.
            "host_exposure": cfg.get("host_exposure") or "internet",
        },
        "issue": int(number),
        "fp": fp,
        "run": {"id": str(run.get("id") or ""), "started_at": run.get("started_at")},
        "source_ext": ctx.get("source_ext"),
        "target_format": ctx.get("target_format"),
        "row_ids": [int(j["id"]) for j in jobs],
        "max_source_bytes": int(cfg.get("bundle_max_mb") or DEFAULT_MAX_SOURCE_MB) * 1024 * 1024,
    }


class BundleJobError(RuntimeError):
    """A bundle job that cannot run as configured; the message says what to fix."""


async def run_bundle_job(opts: dict, *, storage, db_pool, env=None) -> str:
    """The worker side of a bundle job: read the rows, build the zip, check the destination is
    still allowed (a private repository, or a public one on a host that is marked internal-only
    both in the job and in the live setting, and that resolves only to internal addresses right
    now), upload, link it in the issue. Returns the download URL."""
    import os

    from . import db as db_module
    from . import host_exposure
    from .issue_client import build_client

    env = os.environ if env is None else env
    forge = opts.get("forge") or {}
    token_env = (forge.get("token_env") or "").strip()
    token = env.get(token_env) if token_env else None
    if not token:
        raise BundleJobError(
            f"token env var {token_env!r} is not set on this worker: mount the issue bot's Secret on "
            "the workers too, or switch debug bundles off"
        )
    if db_pool is None:
        raise BundleJobError("this worker has no database: it cannot read the audit rows of a bundle")
    client = build_client(forge["kind"], repo=forge["repo"], token=token, base_url=forge.get("base_url"))
    # The assertion must hold both when the job was queued and now: an admin who switches it off
    # stops queued uploads too. A setting that cannot be read counts as "internet".
    exposure = host_exposure.normalize_exposure(forge.get("host_exposure"))
    if exposure == host_exposure.INTERNAL:
        try:
            live = await db_module.get_setting(db_pool, host_exposure.HOST_EXPOSURE_SETTING)
        except Exception as exc:  # noqa: BLE001 - fail closed
            logger.warning("issue-bundle: could not read %s (%s)", host_exposure.HOST_EXPOSURE_SETTING, exc)
            live = None
        exposure = host_exposure.normalize_exposure(live)
    dest = await host_exposure.bundle_destination(
        client,
        repo=forge["repo"],
        base_url=forge.get("base_url") or getattr(client, "base_url", None),
        host_exposure=exposure,
    )
    host_exposure.log_destination("bundle job", dest)
    if not dest.allowed:
        raise BundleJobError(f"{dest.reason}: no bundle uploaded")
    rows = await db_module.audit_rows_for_bundle(db_pool, opts.get("row_ids") or [])
    if not rows:
        raise BundleJobError("none of the bundle's audit rows exist any more")
    ctx = {"source_ext": opts.get("source_ext"), "target_format": opts.get("target_format"), "jobs": rows}
    return await attach(
        storage,
        client,
        int(opts["issue"]),
        str(opts["fp"]),
        ctx,
        opts.get("run") or {},
        max_source_bytes=int(opts.get("max_source_bytes") or DEFAULT_MAX_SOURCE_MB * 1024 * 1024),
        steps_for=db_steps_for(db_pool),
    )


async def attach(
    storage,
    client,
    number: int,
    fp: str,
    ctx: dict,
    run: dict,
    *,
    max_source_bytes: int,
    steps_for: StepsFor | None = None,
) -> str:
    """Build, upload and link one bundle: the issue body's "Debug bundles" list gets the link
    (re-read first, so a body the sync just wrote is kept), and a comment says what is in it.
    Returns the download URL."""
    data, info = await build_bundle(
        storage, fp=fp, ctx=ctx, run=run, max_source_bytes=max_source_bytes, steps_for=steps_for
    )
    name, url = await upload_unique(client, number, fp=fp, run_id=info["run_id"], data=data)
    issue = await client.get_issue(number)
    body = with_bundle_link(issue.body, name, url, run.get("started_at"))
    if body != (issue.body or ""):
        await client.update_issue_body(number, body=body)
    await client.comment_issue(number, body=bundle_comment(name, url, info))
    return url
