"""Pure helpers for the audit-run → issue-tracker bridge (M5 of
the admin audit-panel design notes).

Two responsibilities, both deterministic and free of I/O:

* :func:`fingerprint` — collapse a job failure to a 16-char hex
  identifier that survives transient noise (file paths and storage
  keys, line numbers, counts and ids, timestamps, UUIDs, hex blobs).
  Failures with the same root
  cause collapse to the same fingerprint across audit runs, which
  is what powers the dedup logic in the issue-bot ("does an issue
  with this ``**Fingerprint:**`` line already exist? then count the
  recurrence there instead of opening another").

* :func:`sanitize_corpus_key` — strip proprietary filenames from
  issue bodies. A corpus may carry files customers don't want
  echoed into a public bug tracker, so the issue body refers to
  them by a short content hash. The admin can map the hash back to
  the real file via the audit UI.

Tested end-to-end in tests/comms/rest/test_audit_issue.py — keep
both functions pure (no DB, no HTTP, no clock) so the tests stay
unit-shaped.
"""

from __future__ import annotations

import asyncio
import hashlib
import re
from contextlib import asynccontextmanager
from typing import AsyncContextManager, AsyncIterator, Awaitable, Callable, Protocol

from .issue_client import IssueClientError, worth_retrying
from .issue_report import redact

# Volatile substring patterns. Each pattern is applied with a fixed
# replacement so two failures that differ only in those substrings
# end up with the same normalised form, and therefore the same
# fingerprint.
#
# The order matters slightly: tempfile paths can contain digits, so
# we strip those before number-runs, and timestamps include colons +
# digits, so we strip them before generic ``:<n>`` line-numbers.
_VOLATILE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    # ISO-8601 / RFC-3339 timestamps. Catches things like
    # "2026-05-27T14:23:11.918432+00:00" or "2026-05-27 14:23:11".
    (re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:[+-]\d{2}:?\d{2}|Z)?"), "<ts>"),
    # Compact ISO-8601 basic-format timestamps ("20260101T000000Z"),
    # the shape storage keys and run directories tend to carry.
    (re.compile(r"\b\d{8}T\d{4,6}(?:\.\d+)?Z?\b"), "<ts>"),
    # Bare ISO dates (without a time component).
    (re.compile(r"\d{4}-\d{2}-\d{2}"), "<date>"),
    # UUIDs with dashes, before the hex-run rule eats their 8- and
    # 12-char groups and leaves the 4-char ones behind.
    (re.compile(r"\b[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}\b"), "<uuid>"),
    # /tmp/<anything> and /var/folders/<anything> (macOS tempdir).
    (re.compile(r"/(?:tmp|var/folders)/[^\s'\"<>]+"), "/tmp/<x>"),
    # A quoted path or storage key ('a/b.db', "C:\\x\\y.step"): any
    # quoted run without whitespace that holds a path separator. What
    # *which* file failed is the row's business, not the failure's —
    # the same root cause hits many files.
    (re.compile(r"(['\"])[^'\"\s]*[/\\][^'\"\s]*\1"), "'<path>'"),
    # An unquoted path: a token with two or more separators (so prose
    # like "N/A" or "application/json" survives).
    (re.compile(r"(?:[A-Za-z]:)?[\w.\-~]*(?:[/\\][\w.\-~]+){2,}"), "<path>"),
    # Long hex runs — UUIDs without dashes, sha256 digests, etc.
    # 8+ hex chars in a row catches all of those without eating
    # short error codes like "0xFF".
    (re.compile(r"\b[0-9a-fA-F]{8,}\b"), "<hex>"),
    # ``file.py:123`` / ``"module.py":42`` line-number references in
    # tracebacks. Plain ``:\d+`` runs after the timestamp pattern so
    # HH:MM:SS substrings have already been replaced; what's left is
    # primarily line numbers (and the occasional port, which is fine
    # — the fingerprint loses negligible signal by treating them
    # equivalently).
    (re.compile(r":\d+"), ":<n>"),
    # Memory addresses (``0x7f3e9a8b6c00``).
    (re.compile(r"\b0x[0-9a-fA-F]+\b"), "<addr>"),
    # Free-standing numbers — counts, ids, sizes ("none of the 8
    # items", "node '123-4'"). Digits glued to letters or underscores
    # are part of an identifier ("float64", "ifc4x3", "sha256") and
    # stay. Runs last so every rule above sees the raw digits.
    (re.compile(r"(?<![\w.])\d+(?:\.\d+)*(?![\w.]*[A-Za-z_])"), "<n>"),
)


#: Fingerprint version 2: what makes one root cause look like many, removed BEFORE the patterns
#: above. Project and collection codes (``ABC/USR``, a leading ``ABC: ``, ``project ABC``,
#: ``ABC was not found``), the note a retrying worker appends ("(1 of them failed within the last
#: 6 h and were not booted again)") and per-worker suffixes (``daemon-w3``). The codes are not lost:
#: :func:`failure_subjects` reads them back for the issue's occurrence list.
_CODE = r"[A-Z][A-Z0-9_]{1,7}"
_SUBJECT_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\s*\(\d+ of them failed within the last [^)]*\)"), ""),
    (re.compile(rf"\b{_CODE}/{_CODE}\b"), "<code>/<code>"),
    (re.compile(rf"(?m)^((?:[a-z][a-z_]{{2,40}}: )?){_CODE}(?=: )"), r"\1<code>"),
    (re.compile(rf"\b(project|booting|as user) {_CODE}\b"), r"\1 <code>"),
    (re.compile(rf"\b{_CODE}(?= was not found\b)"), "<code>"),
    # ``wN``, not ``w<n>``: an angle bracket would stop the path rule below from taking the rest.
    (re.compile(r"(?<=[-_])w\d+\b"), "wN"),
)

_SUBJECT_READERS: tuple[re.Pattern[str], ...] = (
    re.compile(rf"\b({_CODE})/{_CODE}\b"),
    re.compile(rf"(?m)^(?:[a-z][a-z_]{{2,40}}: )?({_CODE}): "),
    re.compile(rf"\bproject ({_CODE})\b"),
    re.compile(rf"\b({_CODE}) was not found\b"),
)

#: The current fingerprint version. Issues opened under version 1 are found again through
#: :func:`fingerprint_v1` and given the version-2 fingerprint in their body (:func:`_sync_one`).
FINGERPRINT_VERSION = 2


def strip_volatile(s: str, *, version: int = FINGERPRINT_VERSION) -> str:
    """Apply every :data:`_VOLATILE_PATTERNS` substitution to ``s`` (and, from version 2, the
    :data:`_SUBJECT_PATTERNS` first).

    Exposed for unit tests that want to drill into the
    normalisation step independently of :func:`fingerprint`.
    """
    out = s
    if version >= 2:
        for pattern, repl in _SUBJECT_PATTERNS:
            out = pattern.sub(repl, out)
    for pattern, repl in _VOLATILE_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def failure_subjects(job: dict) -> list[str]:
    """The project or collection codes a failure names (``ABC`` of ``ABC/USR``), in order, once
    each: what version 2 leaves out of the fingerprint, kept for the issue's occurrence list."""
    text = f"{job.get('error') or ''}\n{_last_traceback_frame(job.get('traceback'))}"
    out: list[str] = []
    for reader in _SUBJECT_READERS:
        for m in reader.finditer(text):
            if m.group(1) not in out:
                out.append(m.group(1))
    return out


def _last_traceback_frame(traceback: str | None) -> str:
    """Return the last meaningful traceback frame.

    Conversion errors often share a long stack but diverge only on
    the deepest user-code frame. We want the fingerprint to focus
    on the deepest frame so adjacent transient errors don't bucket
    together. ``last_frame`` is approximated as the final non-empty
    line — good enough for both Python tracebacks and Java-style
    chains.
    """
    if not traceback:
        return ""
    lines = [line.rstrip() for line in traceback.strip().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def fingerprint(
    *,
    source_ext: str,
    target_format: str,
    error_msg: str | None,
    traceback: str | None,
    version: int = FINGERPRINT_VERSION,
) -> str:
    """Compute a 16-char hex fingerprint of a job failure.

    Two failures with the same ``(source_ext, target_format)`` and
    structurally identical messages + last traceback frame collapse
    to the same fingerprint. The hex is the first 16 chars of the
    sha256 digest of the normalised concatenation — collision-
    resistant in practice for the volumes the audit panel
    produces.

    ``error_msg`` and ``traceback`` may be ``None``; both default
    to empty strings so a failure that recorded only one of them
    still hashes deterministically.
    """
    norm_msg = strip_volatile((error_msg or "").strip(), version=version)
    norm_top = strip_volatile(_last_traceback_frame(traceback), version=version)
    payload = (
        f"{(source_ext or '').strip().lower()}|" f"{(target_format or '').strip().lower()}|" f"{norm_msg}|{norm_top}"
    )
    digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    return digest[:16]


def fingerprint_job(job: dict) -> str:
    """:func:`fingerprint` of one audit_log row (``key``, ``target_format``, ``error``,
    ``traceback``) -- the one place a row becomes a fingerprint, shared by the sync, the
    ``issue_fp`` backfill and the recheck verdict so the three can never disagree."""
    return fingerprint(
        source_ext=_ext_of(job.get("key")),
        target_format=(job.get("target_format") or "").strip().lower(),
        error_msg=job.get("error"),
        traceback=job.get("traceback"),
    )


def fingerprint_job_v1(job: dict) -> str:
    """The version-1 fingerprint of a row: the one issues opened before version 2 carry."""
    return fingerprint(
        source_ext=_ext_of(job.get("key")),
        target_format=(job.get("target_format") or "").strip().lower(),
        error_msg=job.get("error"),
        traceback=job.get("traceback"),
        version=1,
    )


# ── Failure classes ────────────────────────────────────────────────────────────────────────────
#
# Not every failure is a defect. An environment failure (a project locked by someone else, a
# refused account, nobody signed in on the worker, a project on no share, every copy blocked by
# access) is for an operator; an input failure (an unsupported or broken file) is the file's. Both
# stay in the audit log and are listed in Admin > Issues as held back, but never posted: a forge
# issue for them is noise nobody can fix in code.
#
# Classified from what is structured first -- a ``<token>: `` prefix the worker put on the
# message, then the exception type on the traceback's last line -- and from message patterns only
# when neither says.

DEFECT = "defect"
ENVIRONMENT = "environment"
INPUT = "input"

#: Message prefixes (``<token>: ...``) a worker uses to say what kind of failure it is.
_TOKEN_CLASS = {
    "blocked_access": ENVIRONMENT,
    "project_locked": ENVIRONMENT,
    "sign_in_required": ENVIRONMENT,
    "not_found_on_share": ENVIRONMENT,
    "environment": ENVIRONMENT,
    "input": INPUT,
    "unsupported_input": INPUT,
}

#: Exception type names, matched on the class name's end (any module).
_TYPE_SUFFIX_CLASS = (
    ("AccessBlocked", ENVIRONMENT),
    ("ProjectLocked", ENVIRONMENT),
    ("BadCredentials", ENVIRONMENT),
    ("AccessRefused", ENVIRONMENT),
    ("NeedsSignIn", ENVIRONMENT),
    ("SignInRequired", ENVIRONMENT),
    ("EnvironmentFailure", ENVIRONMENT),
    ("UnsupportedFormat", INPUT),
    ("ACISBinaryBodyError", INPUT),
    ("InputError", INPUT),
)

_MESSAGE_CLASS = (
    (re.compile(r"(?i)project currently locked|\bis locked\b.*\bsession\b"), ENVIRONMENT),
    (re.compile(r"(?i)invalid username or password|access is denied|access denied"), ENVIRONMENT),
    (re.compile(r"(?i)sign-?in required|nobody is signed in|no access token"), ENVIRONMENT),
    (re.compile(r"(?i)was not found under the project roots"), ENVIRONMENT),
    (re.compile(r"(?i)unreadable on all copies|unable to open db communication db"), ENVIRONMENT),
    (re.compile(r"(?i)file may be truncated|is not a \w+ results deck|has no RV\* result"), INPUT),
)

_TOKEN_RE = re.compile(r"^\s*([a-z][a-z_]{2,40}):\s")
_TYPE_RE = re.compile(r"^(?:[\w.]+\.)?([A-Za-z_]\w*)(?::|$)")


def classify_failure(job: dict) -> tuple[str, str]:
    """``(class, why)`` of a failed row: :data:`DEFECT`, :data:`ENVIRONMENT` or :data:`INPUT`, and
    what decided it (``token:blocked_access``, ``type:UnsupportedFormat``, ``message``, or ``""``
    for a defect)."""
    error = job.get("error") or ""
    m = _TOKEN_RE.match(error)
    if m and m.group(1) in _TOKEN_CLASS:
        return _TOKEN_CLASS[m.group(1)], f"token:{m.group(1)}"
    names: list[str] = []
    for line in (_last_traceback_frame(job.get("traceback")), error):
        t = _TYPE_RE.match(line.strip()) if line else None
        if t:
            names.append(t.group(1))
    for name in names:
        for suffix, cls in _TYPE_SUFFIX_CLASS:
            if name.endswith(suffix):
                return cls, f"type:{name}"
    text = f"{error}\n{job.get('traceback') or ''}"
    for pattern, cls in _MESSAGE_CLASS:
        if pattern.search(text):
            return cls, "message"
    return DEFECT, ""


def held_back_groups(rows: list[dict], *, example_chars: int = 300) -> list[dict]:
    """The environment and input failures among ``rows`` (failed audit_log rows, newest first),
    grouped by fingerprint for Admin > Issues: class, what decided it, how often, the projects or
    sources it hit, when last, and one redacted example message. Most frequent first."""
    groups: dict[str, dict] = {}
    for row in rows:
        cls, why = classify_failure(row)
        if cls == DEFECT:
            continue
        fp = fingerprint_job(row)
        g = groups.get(fp)
        if g is None:
            g = groups[fp] = {
                "fp": fp,
                "class": cls,
                "why": why or "message",
                "count": 0,
                "subjects": [],
                "last_seen": row.get("ts"),
                "conversion": f"{_ext_of(row.get('key'))} → {(row.get('target_format') or '').lower()}",
                "example": redact(row.get("error") or "")[:example_chars],
            }
        g["count"] += 1
        for s in failure_subjects(row) or [sanitize_corpus_key(scope_of(row), row.get("key") or "")]:
            if s not in g["subjects"] and len(g["subjects"]) < 20:
                g["subjects"].append(s)
    return sorted(groups.values(), key=lambda g: -g["count"])


# ── Root cause ─────────────────────────────────────────────────────────────────────────────────

#: A message that names no reason of its own: it ends in a colon, or points at a log.
_NO_REASON = re.compile(r"(?i)(:\s*(its console is at\b.*)?$|carries the reason|see the (console|log))")

LOG_TAIL_LINES = 20


def reason_missing(error: str | None) -> bool:
    """Whether ``error`` leaves its reason out (``"... not usable on this machine:"``, ``"its
    console carries the reason"``): the issue body then quotes the job log's tail."""
    return bool(error) and bool(_NO_REASON.search(error.strip()))


def log_tail(text: str | None, lines: int = LOG_TAIL_LINES) -> str:
    """The last ``lines`` non-empty lines of a job log, redacted."""
    if not text:
        return ""
    kept = [ln.rstrip() for ln in text.splitlines() if ln.strip()]
    return redact("\n".join(kept[-lines:]))


def sanitize_corpus_key(scope: str, key: str) -> str:
    """Map a real corpus filename to a sanitised public form.

    The plan calls out that corpus filenames may be proprietary. We
    can't echo them into a bug tracker, so the public reference is
    ``corpus:<slug>/file-<short-hash>`` instead of the real path.
    The admin can reverse the mapping via the audit UI (the audit
    log row still carries the real key).

    Scopes other than corpus pass through unchanged — user / shared
    / project filenames aren't subject to the same restriction.

    ``key`` is hashed; the same key always produces the same
    placeholder so consecutive runs against the same corpus file
    reuse the same label in the bug tracker.
    """
    if not scope.startswith("corpus:"):
        return f"{scope}/{key}" if scope and key else (key or scope)
    slug = scope[len("corpus:") :]
    file_hash = hashlib.sha256(key.encode("utf-8")).hexdigest()[:10]
    return f"corpus:{slug}/file-{file_hash}"


# ── Issue body assembly ────────────────────────────────────────────


_TRACEBACK_EXCERPT_LINES = 12


def _excerpt(traceback: str | None) -> str:
    """Return the trailing N lines of a traceback, fenced as code.

    Full tracebacks can run to hundreds of lines and don't add
    signal to a bug report — the deepest frames are what a triager
    needs. Empty input collapses to an empty string so we don't
    emit a stray fenced block.
    """
    if not traceback:
        return ""
    lines = traceback.rstrip().splitlines()
    tail = lines[-_TRACEBACK_EXCERPT_LINES:]
    return "```\n" + "\n".join(tail) + "\n```"


def issue_title(*, source_ext: str, target_format: str, fp: str) -> str:
    """Stable title for a per-fingerprint issue. The hash suffix
    makes the title self-identifying when the label fades from
    view in a long list."""
    return f"audit: {source_ext} → {target_format} regression [{fp}]"


def issue_body(
    *,
    fp: str,
    source_ext: str,
    target_format: str,
    sanitized_source: str,
    error_msg: str | None,
    traceback: str | None,
    run_id: str,
    run_started_at: str | None,
    source_label: str = "audit run",
    admin_link: str | None = None,
    root_cause: str | None = None,
    log_link: str | None = None,
    occurrence: str | None = None,
    worker_image: str | None = None,
) -> str:
    """Markdown body for a freshly-opened issue.

    ``worker_image`` is the worker build (image tag) the failure ran on, so a triager can rerun
    on the same build.

    ``root_cause`` is the job log's tail, given when the message itself names no reason
    (:func:`reason_missing`); ``log_link`` the admin download of the whole log. ``occurrence``
    starts the body's occurrence list (:func:`with_occurrence`).

    The error and the traceback are redacted (:func:`ada.comms.rest.issue_report.redact`): a
    failure inside a presigned download quotes the link, signature included. ``admin_link`` is
    this instance's admin issues page, where the fingerprint's cells are listed and rechecked.

    Includes the structural identity (so triagers can see "this is
    .step → .glb failing on the top-level converter call without
    opening the audit panel"), the original error message, and a
    short traceback excerpt.

    ``source_label`` is the human-readable name for what triggered
    the failure — "audit run" for sweep dispatch, "user conversion"
    for a regular /convert that failed. Default keeps the existing
    audit-run wording so old call sites stay correct.
    """
    parts: list[str] = []
    parts.append(_fp_line(fp))
    parts.append(f"**Conversion:** `{source_ext}` → `{target_format}`")
    parts.append(f"**First source:** `{sanitized_source}`")
    parts.append(f"**First seen in {source_label}:** `{run_id}`")
    if run_started_at:
        parts.append(f"**Failure observed:** {run_started_at}")
    if worker_image:
        parts.append(f"**Worker image:** `{worker_image}`")
    if admin_link:
        parts.append(f"**Instance:** [admin issues panel]({admin_link}) (admin sign-in required)")
    if error_msg:
        parts.append("\n**Error message:**\n")
        parts.append(f"```\n{redact(error_msg).strip()}\n```")
    if root_cause:
        parts.append("\n**Root cause (the job log's last lines; the message names none):**\n")
        parts.append(f"```\n{root_cause.strip()}\n```")
    if log_link:
        parts.append(f"**Job log:** [download]({log_link}) (admin sign-in required)")
    excerpt = _excerpt(redact(traceback) if traceback else traceback)
    if excerpt:
        parts.append("\n**Traceback excerpt:**\n")
        parts.append(excerpt)
    body = "\n".join(parts) + "\n\n" + _OCC_START + "\n" + _OCC_END
    if occurrence:
        body = with_occurrence(body, occurrence, run_started_at)
    return body + (
        "\n\n---\n"
        "_Auto-opened by the ada-py issue bot. Further reproductions are counted in the occurrence "
        "list above (one line per project or source), not posted as comments. Environment and "
        "input failures are held back in the admin audit panel and never posted. Once a fix ships, "
        "**Recheck** this issue from the admin audit panel: the bot re-runs every cell that "
        "reproduced it and closes the issue when they all pass._"
    )


# ── Occurrences ─────────────────────────────────────────────────────────────────────────────────
#
# A fingerprint that recurs is counted in its issue's body, one line per occurrence (a project
# code, or the sanitised source when the failure names none), instead of a comment per recurrence.

_OCC_START = "<!-- ada-occurrences:start -->"
_OCC_END = "<!-- ada-occurrences:end -->"
_OCC_LINE = re.compile(r"^- `(?P<what>[^`]+)` × (?P<n>\d+)(?: \(last (?P<last>[^)]*)\))?$")
OCCURRENCES_MAX = 50


def occurrence_of(job: dict, sanitized_source: str) -> str:
    """What one reproduction is listed as: its project/collection codes, else its source."""
    subjects = failure_subjects(job)
    return ", ".join(subjects) if subjects else sanitized_source


def occurrences(body: str | None) -> dict[str, tuple[int, str | None]]:
    """The occurrence list in an issue body: ``{what: (count, last seen)}``."""
    out: dict[str, tuple[int, str | None]] = {}
    if not body or _OCC_START not in body:
        return out
    block = body.split(_OCC_START, 1)[1].split(_OCC_END, 1)[0]
    for line in block.splitlines():
        m = _OCC_LINE.match(line.strip())
        if m:
            out[m.group("what")] = (int(m.group("n")), m.group("last"))
    return out


def with_occurrence(body: str | None, what: str, when: str | None) -> str:
    """``body`` with ``what`` counted once more in its occurrence list (added when new; the list
    is added when the body has none). At most :data:`OCCURRENCES_MAX` lines, most frequent first."""
    body = body or ""
    seen = occurrences(body)
    n, last = seen.get(what, (0, None))
    seen[what] = (n + 1, when or last)
    ranked = sorted(seen.items(), key=lambda kv: -kv[1][0])
    shown = ranked[:OCCURRENCES_MAX]
    lines = ["**Occurrences** (project or source, times seen):"]
    lines += [f"- `{w}` × {c}" + (f" (last {t})" if t else "") for w, (c, t) in shown]
    if len(ranked) > len(shown):
        lines.append(f"- … and {len(ranked) - len(shown)} more")
    block = _OCC_START + "\n" + "\n".join(lines) + "\n" + _OCC_END
    if _OCC_START in body and _OCC_END in body:
        head, rest = body.split(_OCC_START, 1)
        return head + block + rest.split(_OCC_END, 1)[1]
    return body.rstrip() + "\n\n" + block


#: Which syncs are counted in the list, right behind it. A sync that is repeated (its server died,
#: or the forge's answer was lost) finds itself here and counts nothing twice.
_COUNTED = re.compile(r"\n<!-- ada-counted:((?: [\w:.-]+)*) -->")
COUNTED_MAX = 20


def counted_syncs(body: str | None) -> list[str]:
    m = _COUNTED.search(body or "")
    return m[1].split() if m else []


def with_counted_sync(body: str, sync: str) -> str:
    """``body`` with ``sync`` among the syncs its occurrence list has counted."""
    kept = [s for s in counted_syncs(body) if s != sync][-(COUNTED_MAX - 1) :] + [sync]
    body = _COUNTED.sub("", body)
    head, end, rest = body.partition(_OCC_END)
    return head + end + f"\n<!-- ada-counted: {' '.join(kept)} -->" + rest


def comment_body(
    *,
    fp: str,
    run_id: str,
    sanitized_source: str,
    run_started_at: str | None,
    source_label: str = "audit run",
    worker_image: str | None = None,
) -> str:
    """Comment posted on the issue of a fingerprint when the
    fingerprint reproduces. Short by design — a triager wants the
    count to grow without reading duplicate stacks.

    ``source_label`` lets the comment say "Reproduced in user
    conversion `<id>`" for ad-hoc failures vs the original "audit
    run" phrasing for batch sweeps."""
    when = f" at {run_started_at}" if run_started_at else ""
    image = f"\n- Worker image: `{worker_image}`" if worker_image else ""
    return (
        f"Reproduced in {source_label} `{run_id}`{when}.\n\n"
        f"- Source: `{sanitized_source}`\n"
        f"- Fingerprint: `{fp}`" + image
    )


def dashboard_title() -> str:
    """Single fixed title for the rebuilt dashboard issue. The bot
    finds it by exact-title match if no audit-status label exists
    yet."""
    return "Audit status (auto-managed)"


def dashboard_body(
    *,
    open_fingerprints: list[dict],
    last_run_id: str | None,
    last_run_status: str | None,
    last_run_finished_at: str | None,
) -> str:
    """Markdown body for the dashboard issue.

    ``open_fingerprints`` is a list of dicts shaped
    ``{"fp": str, "title": str, "url": str | None, "count": int,
       "source_ext": str, "target_format": str}``.

    Renders as a renovate-style checklist sorted by reproduction
    count desc — most-repeated regressions surface first.
    """
    lines: list[str] = []
    lines.append("This issue is auto-rebuilt on every audit-run finish.")
    lines.append("")
    if last_run_id:
        lines.append(
            f"**Last run:** `{last_run_id}`"
            f" — status `{last_run_status or 'unknown'}`"
            + (f" — finished {last_run_finished_at}" if last_run_finished_at else "")
        )
        lines.append("")
    if not open_fingerprints:
        lines.append("No open audit regressions. The matrix is clean.")
        return "\n".join(lines)
    lines.append(f"**Open audit regressions:** {len(open_fingerprints)}")
    lines.append("")
    sorted_fps = sorted(
        open_fingerprints,
        key=lambda f: f.get("count", 0),
        reverse=True,
    )
    for f in sorted_fps:
        title = f.get("title") or f.get("fp", "")
        link = f.get("url")
        count = f.get("count", 0)
        line = f"- [ ] [{title}]({link})" if link else f"- [ ] {title}"
        if count > 1:
            line += f" — reproduced {count}×"
        lines.append(line)
    return "\n".join(lines)


# ── Sync orchestrator ──────────────────────────────────────────────


# Source extension is recovered from the audit-log row's ``key`` —
# the storage layer doesn't carry a separate source_ext column, but
# the suffix is stable. Keep this helper local so the dispatcher
# doesn't have to import pathlib just to grab a suffix.
def _ext_of(key: str | None) -> str:
    if not key:
        return ""
    idx = key.rfind(".")
    if idx < 0:
        return ""
    return key[idx:].lower()


def scope_of(job: dict) -> str:
    """Reconstruct the scope token from the audit_log row's
    ``scope_kind`` / ``scope_id`` columns. Returns the same wire
    format the frontend uses ('shared', 'user:<sub>', 'project:<id>',
    'corpus:<slug>').
    """
    kind = (job.get("scope_kind") or "").strip()
    sid = (job.get("scope_id") or "").strip()
    if kind == "shared":
        return "shared"
    if kind == "user":
        return f"user:{sid}" if sid else "user:"
    if kind in ("project", "corpus"):
        return f"{kind}:{sid}"
    return kind or "shared"


_AUDIT_LABEL = "audit"
_DASHBOARD_LABEL = "audit-dashboard"


#: On the issue of a failure of the server itself, in the place of a conversion's ``target:<format>``.
SERVER_LABEL = "target:server"
_FP_LABEL_PREFIX = "audit-fp:"


def fp_label(fp: str) -> str:
    """The label that carried the fingerprint before the issue body did. Never set any more (one
    label per failure buried the useful ones); only read, to recognise issues that have it."""
    return f"{_FP_LABEL_PREFIX}{fp}"


# ── The fingerprint in an issue ────────────────────────────────────
#
# The bot's own first line of a body, ``**Fingerprint:** `<16 hex>` ``, says which failure an issue
# tracks. An issue that tracks more than one (opened under an earlier fingerprint version, say) has
# an ``**Also tracked as:**`` line for each other, directly below. Only those lines count, and only
# above the first code block or HTML comment: an error, a traceback or a quoted issue may hold
# anything.

_FP_LINE = re.compile(r"\*\*Fingerprint:\*\* `([0-9a-f]{16})`")
_ALSO_LINE = re.compile(r"\*\*Also tracked as:\*\* `([0-9a-f]{16})`")
_BODY_HEAD_END = re.compile(r"^ {0,3}(?:```|~~~)|<!--", re.M)


def _fp_line(fp: str) -> str:
    return f"**Fingerprint:** `{fp}`"


def _also_line(fp: str) -> str:
    return f"**Also tracked as:** `{fp}`"


def _fp_lines(body: str) -> tuple[int, list[str]]:
    """``(line index, fingerprints)`` of the bot's fingerprint lines in ``body``; ``(-1, [])`` when
    it has none."""
    end = _BODY_HEAD_END.search(body)
    lines = [line.rstrip() for line in (body[: end.start()] if end else body).split("\n")]
    for at, line in enumerate(lines):
        if m := _FP_LINE.fullmatch(line):
            found = [m[1]]
            for below in lines[at + 1 :]:
                if not (also := _ALSO_LINE.fullmatch(below)):
                    break
                found.append(also[1])
            return at, found
    return -1, []


def issue_fps(issue) -> list[str]:
    """The fingerprints an issue tracks, its main one first: from its body, then from the labels
    older versions set. Empty for an issue that is not one failure's (the dashboard)."""
    labels = issue.labels or []
    if _DASHBOARD_LABEL in labels:
        return []
    _, found = _fp_lines(issue.body or "")
    found += [lab[len(_FP_LABEL_PREFIX) :] for lab in labels if lab and lab.startswith(_FP_LABEL_PREFIX)]
    return list(dict.fromkeys(found))


def with_fingerprint(body: str | None, fp: str, *, replaces: str | None = None) -> str:
    """``body`` with ``fp`` among its fingerprint lines: unchanged when it is there already, the
    main one when there is none or when the main one is ``replaces`` (then kept below it), else
    one more below the main one."""
    body = body or ""
    at, found = _fp_lines(body)
    if fp in found:
        return body
    if not found:
        return _fp_line(fp) + "\n" + body
    lines = body.split("\n")
    if found[0] == replaces:
        lines[at : at + 1] = [_fp_line(fp), _also_line(replaces)]
    else:
        lines.insert(at + 1, _also_line(fp))
    return "\n".join(lines)


class AuditIssues:
    """The repository's audit issues, open and closed, listed once for a whole pass, at the first
    question. A listing that failed or is incomplete fails every question, so nothing is opened on
    a guess."""

    def __init__(self, client):
        self._client = client
        self._found: list | None = None
        self._error: Exception | None = None

    async def tracking(self, fp: str, *, state: str) -> list:
        """The issues in ``state`` (``open`` or ``closed``) that track ``fp``."""
        if self._error is not None:
            raise self._error
        if self._found is None:
            try:
                self._found = await self._client.list_issues_by_label(_AUDIT_LABEL, state="all")
            except Exception as exc:
                self._error = exc
                raise
        return [i for i in self._found if (i.state or "open") == state and fp in issue_fps(i)]


# ── Single-flight issue creation ───────────────────────────────────
#
# Finding "the issue for this fingerprint" in a listing and creating one when the listing
# comes back empty is a check-then-act race: two syncs of the same fingerprint (an audit
# run's pass and a user conversion's, or two API replicas) can both search, both see
# nothing, and both create. The forge's listing also lags a fresh issue by seconds,
# so even one-at-a-time syncs can miss the issue the previous one just opened.
#
# A claim store closes both holes. ``hold(fp)`` serialises every sync of one fingerprint,
# and inside it the store remembers which issue the fingerprint was given, so the next
# sync goes straight to that issue instead of asking the lagging listing.


class HeldClaim(Protocol):
    """The claim on one fingerprint while :meth:`IssueClaims.hold` is held."""

    async def get(self) -> int | None: ...

    async def record(self, number: int) -> None: ...

    async def forget(self) -> None: ...


class IssueClaims(Protocol):
    """Where fingerprint → issue number lives, and the lock that makes one fingerprint's
    sync single-flight. ``durable`` is True when both hold across processes (a database);
    a non-durable store only serialises syncs in this process, so the sync also tidies up
    after a duplicate it could not prevent."""

    durable: bool

    def hold(self, fp: str) -> AsyncContextManager[HeldClaim]: ...


class _LocalHeld:
    def __init__(self, store: dict[str, int], fp: str):
        self._store = store
        self._fp = fp

    async def get(self) -> int | None:
        return self._store.get(self._fp)

    async def record(self, number: int) -> None:
        self._store[self._fp] = number

    async def forget(self) -> None:
        self._store.pop(self._fp, None)


class LocalIssueClaims:
    """In-process claims: an ``asyncio.Lock`` per fingerprint and a dict of fingerprint →
    issue number. Serialises syncs inside one process only, so it is the fallback for a
    caller with no database; a lock is dropped once nobody holds or waits on it."""

    durable = False

    def __init__(self) -> None:
        self._numbers: dict[str, int] = {}
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}

    @asynccontextmanager
    async def hold(self, fp: str) -> AsyncIterator[_LocalHeld]:
        lock, users = self._locks.get(fp) or (asyncio.Lock(), 0)
        self._locks[fp] = (lock, users + 1)
        try:
            async with lock:
                yield _LocalHeld(self._numbers, fp)
        finally:
            lock, users = self._locks[fp]
            if users <= 1:
                del self._locks[fp]
            else:
                self._locks[fp] = (lock, users - 1)


# The fallback shared by every sync in this process that was not handed a store.
_LOCAL_CLAIMS = LocalIssueClaims()

#: ``attach_bundle(client, issue_number, fp, ctx, run)``: upload a debug bundle for an issue the
#: sync just opened or reopened (``routes.admin_audit_perf.bundle_attacher`` builds one).
AttachBundle = Callable[[object, int, str, dict, dict], Awaitable[None]]


async def _issue_by_number(client, number: int, fps: set[str] | None = None):
    """The issue, or ``None`` when it is gone (deleted, transferred). With ``fps``, also ``None``
    when it tracks none of them -- a claim on it is stale then, and the caller forgets it. One that
    names no fingerprint at all (its body was edited) is still the claimed one while it is an audit
    issue."""
    try:
        issue = await client.get_issue(number)
    except IssueClientError as exc:
        if exc.status in (404, 410):
            return None
        raise
    if fps is None:
        return issue
    found = issue_fps(issue)
    labels = issue.labels or []
    if not found and _AUDIT_LABEL in labels and _DASHBOARD_LABEL not in labels:
        return issue
    return issue if fps & set(found) else None


async def _close_duplicates(client, issues: list, keep: int) -> int:
    """Close every issue in ``issues`` but ``keep`` as a duplicate of it, with a comment
    pointing there. Returns how many were closed."""
    closed = 0
    for issue in issues:
        if issue.number == keep:
            continue
        await client.comment_issue(
            issue.number,
            body=f"Duplicate of #{keep}, which tracks this fingerprint. Closing this one.",
        )
        await client.set_issue_state(issue.number, state="closed")
        closed += 1
    return closed


async def sync_run_issues(
    client,
    *,
    run: dict,
    failed_jobs: list[dict],
    source_label: str = "audit run",
    skip_fps: frozenset[str] | set[str] = frozenset(),
    claims: IssueClaims | None = None,
    admin_link: str | None = None,
    public_url: str | None = None,
    attach_bundle: AttachBundle | None = None,
) -> dict:
    """Sync one audit-run's failures against the configured forge.

    ``attach_bundle`` (when debug bundles are on) is called for each issue this sync opens or
    reopens, with the fingerprint's context, whose ``jobs`` are its failing rows. A bundle that
    fails is counted in ``bundle_errors`` and never fails the sync.

    Environment and input failures (:func:`classify_failure`) are not posted: they are counted in
    ``held_back`` and stay in the audit log. A recurrence is counted in the issue body's occurrence
    list (:func:`with_occurrence`) rather than commented. An issue closed as *not planned* is left
    closed (``suppressed``); one closed as completed is reopened with a comment. ``public_url``
    lets the body link the job log (``/api/admin/audit/<id>/log``) of a row with ``log_key``; a
    row whose message names no reason has its ``log_text`` tail quoted as the root cause.

    For each failed job: fingerprint the failure, find the issue that
    tracks it (:func:`_sync_one`), count the recurrence there if there
    is one or open a new issue if not. Returns a summary
    dict (``opened``, ``commented``, ``errors``) so the caller can
    log a one-liner per run.

    ``source_label`` controls the wording in the issue body /
    comment — defaults to "audit run" for batch dispatch, callers
    syncing a single user-driven failure pass "user conversion"
    instead.

    ``skip_fps`` are fingerprints this sync must leave alone: a recheck run's own
    fingerprints, which get a verdict comment instead of a reproduction comment.

    A fingerprint whose issue was CLOSED (by a recheck, or by hand) and that fails again is
    reopened with a comment saying so, rather than opened as a duplicate issue.

    ``claims`` makes each fingerprint's sync single-flight and remembers which issue it
    went to (see :class:`IssueClaims`); a caller with a database passes the database-backed
    store, every other caller shares this process's :class:`LocalIssueClaims`.

    The client conforms to :class:`ada.comms.rest.issue_client.GitForgeClient`.
    Errors on individual issues are caught + counted; one broken cell
    doesn't abort the whole sync (the dashboard rebuild step still
    runs against whatever did succeed).
    """
    opened = 0
    commented = 0
    reopened = 0
    suppressed = 0
    errors: list[str] = []
    retry = False
    #: Failures not posted (environment / input), by class: the admin audit panel lists them.
    held_back: dict[str, int] = {}
    # Deduplicate by fingerprint within the run so multiple cells
    # tripping the same regression produce one issue update, not N.
    seen_fps: dict[str, dict] = {}
    for job in failed_jobs:
        cls, _why = classify_failure(job)
        if cls != DEFECT:
            held_back[cls] = held_back.get(cls, 0) + 1
            continue
        ext = _ext_of(job.get("key"))
        target = (job.get("target_format") or "").strip().lower()
        fp = fingerprint_job(job)
        scope = scope_of(job)
        sanitized = sanitize_corpus_key(scope, job.get("key") or "")
        if fp in skip_fps:
            continue
        what = occurrence_of(job, sanitized)
        if fp in seen_fps:
            if what not in seen_fps[fp]["occurrences"]:
                seen_fps[fp]["occurrences"].append(what)
            seen_fps[fp]["jobs"].append(job)
            continue
        root_cause = None
        if reason_missing(job.get("error")):
            root_cause = log_tail(job.get("log_text")) or None
        log_link = None
        if public_url and job.get("log_key") and job.get("id") is not None:
            log_link = f"{public_url.rstrip('/')}/api/admin/audit/{job['id']}/log"
        seen_fps[fp] = {
            "fp": fp,
            "fp_v1": fingerprint_job_v1(job),
            "source_ext": ext,
            "target_format": target,
            "sanitized_source": sanitized,
            "error": job.get("error"),
            "traceback": job.get("traceback"),
            "root_cause": root_cause,
            "log_link": log_link,
            "worker_image": job.get("worker_image_tag"),
            "occurrences": [what],
            # Every failing row of this fingerprint in the sync, for a debug bundle.
            "jobs": [job],
        }

    store = claims if claims is not None else _LOCAL_CLAIMS
    bundles = 0
    bundle_errors: list[str] = []
    listed = AuditIssues(client)
    for fp, ctx in seen_fps.items():
        try:
            async with store.hold(fp) as held:
                outcome = await _sync_one(client, held, store, listed, fp, ctx, run, source_label, admin_link)
                # A debug bundle goes with a new or reopened issue only: a recurrence on an open
                # issue is a count in its body, and the issue already has the bundle it opened with.
                if attach_bundle is not None and outcome in ("opened", "reopened"):
                    number = await held.get()
                    if number is not None:
                        try:
                            await attach_bundle(client, number, fp, ctx, run)
                            bundles += 1
                        except Exception as exc:  # noqa: BLE001 - the issue stands without it
                            bundle_errors.append(f"bundle {fp}: {exc}")
        except Exception as exc:  # IssueClientError, transport, or the claim store
            errors.append(f"sync {fp}: {exc}")
            retry = retry or worth_retrying(exc)
            continue
        if outcome == "opened":
            opened += 1
        elif outcome == "reopened":
            reopened += 1
        elif outcome == "suppressed":
            suppressed += 1
        else:
            commented += 1

    return {
        "opened": opened,
        "commented": commented,
        "reopened": reopened,
        "suppressed": suppressed,
        "held_back": held_back,
        "errors": errors,
        # Whether an error is one another try may not meet (``issue_client.worth_retrying``).
        "retry": retry,
        "unique_failures": len(seen_fps),
        "bundles": bundles,
        "bundle_errors": bundle_errors,
    }


def _first_occurrences(ctx: dict, run: dict, body: str) -> str:
    for what in ctx.get("occurrences") or []:
        body = with_occurrence(body, what, run.get("started_at"))
    return with_counted_sync(body, f"{run['id']}:{ctx['fp'][:8]}")


def _new_audit_issue(ctx: dict, run: dict, source_label: str, admin_link: str | None) -> dict:
    """Title, body and labels of the issue a failed conversion opens."""
    return dict(
        title=issue_title(
            source_ext=ctx["source_ext"],
            target_format=ctx["target_format"],
            fp=ctx["fp"],
        ),
        body=_first_occurrences(
            ctx,
            run,
            issue_body(
                fp=ctx["fp"],
                source_ext=ctx["source_ext"],
                target_format=ctx["target_format"],
                sanitized_source=ctx["sanitized_source"],
                error_msg=ctx["error"],
                traceback=ctx["traceback"],
                run_id=run["id"],
                run_started_at=run.get("started_at"),
                source_label=source_label,
                admin_link=admin_link,
                root_cause=ctx.get("root_cause"),
                log_link=ctx.get("log_link"),
                worker_image=ctx.get("worker_image"),
            ),
        ),
        labels=[
            _AUDIT_LABEL,
            f"target:{ctx['target_format']}",
        ],
    )


async def _sync_one(
    client, held: HeldClaim, store: IssueClaims, listed: AuditIssues, fp, ctx, run, source_label, admin_link=None
) -> str:
    """Count a recurrence on, reopen, or open the issue for one fingerprint, with its claim held.
    Returns ``"commented"`` (counted in the body), ``"reopened"``, ``"suppressed"`` (closed as not
    planned: left alone) or ``"opened"``.

    The claimed issue number is asked first; the pass's listing of the audit issues (``listed``)
    only when there is no claim (or a stale one); then an OPEN issue under the row's version-1
    fingerprint (opened before version 2); and a new issue only when none of them finds one.
    Whatever issue the fingerprint lands on is recorded, so the next sync skips the listing, and
    its body is given the fingerprint's line when it lacks it, so it is found without the claim too.
    """
    issue = None
    legacy = ctx.get("fp_v1")
    number = await held.get()
    if number is not None:
        issue = await _issue_by_number(client, number, {fp, legacy} - {None})
        if issue is None:
            await held.forget()
    if issue is None:
        existing = await listed.tracking(fp, state="open")
        if len(existing) > 1:
            # Duplicates from before this fingerprint had a claim: keep the oldest.
            keep = min(i.number for i in existing)
            await _close_duplicates(client, existing, keep)
            existing = [i for i in existing if i.number == keep]
        found = existing or await listed.tracking(fp, state="closed")
        if not found and legacy and legacy != fp:
            found = await listed.tracking(legacy, state="open")
        if found:
            # Read again: the listing may be as old as the pass, and the body is written back.
            issue = await _issue_by_number(client, min(i.number for i in found))

    if issue is not None:
        await held.record(issue.number)
        ctx["issue"] = issue
        update_body = ctx.get("update_body")
        sync = f"{run['id']}:{fp[:8]}"
        if update_body is None and sync in counted_syncs(issue.body):
            return "commented"
        when = run.get("started_at")
        if (issue.state or "open") != "open":
            if (getattr(issue, "state_reason", None) or "") == "not_planned":
                # Closed by a person as not planned (a duplicate, an environment cause): the
                # recurrence stays in the audit log; the issue is not reopened.
                return "suppressed"
            await client.set_issue_state(issue.number, state="open")
            await client.comment_issue(
                issue.number,
                body=ctx.get("reopened")
                or "**Reopened: this fingerprint failed again after the issue was closed.**\n\n"
                + comment_body(
                    fp=fp,
                    run_id=run["id"],
                    sanitized_source=ctx["sanitized_source"],
                    run_started_at=when,
                    source_label=source_label,
                    worker_image=ctx.get("worker_image"),
                ),
            )
            outcome = "reopened"
        else:
            outcome = "commented"
        body = with_fingerprint(issue.body, fp, replaces=legacy)
        if update_body is not None:
            body = update_body(body)
            if body != issue.body:
                await client.update_issue_body(issue.number, body=body)
            return outcome
        for what in ctx.get("occurrences") or [ctx["sanitized_source"]]:
            body = with_occurrence(body, what, when)
        await client.update_issue_body(issue.number, body=with_counted_sync(body, sync))
        return outcome

    created = await client.create_issue(**(ctx.get("new") or _new_audit_issue(ctx, run, source_label, admin_link)))
    ctx["issue"] = created
    keep = created.number
    if not store.durable:
        # The lock only covered this process: another one may have opened the same
        # fingerprint meanwhile. Whatever a fresh listing shows now, the oldest issue wins.
        now_open = await AuditIssues(client).tracking(fp, state="open")
        if len(now_open) > 1:
            keep = min(i.number for i in now_open)
            await _close_duplicates(client, now_open, keep)
    await held.record(keep)
    return "opened"


async def sync_failure_issue(
    client,
    *,
    fp: str,
    title: str,
    body: str,
    update_body: Callable[[str], str],
    reopened: str,
    labels: list[str],
    claims: IssueClaims | None = None,
) -> tuple[str, object]:
    """Open, bring up to date or reopen the one issue of a failure that is no conversion, by the
    same rules and claims as :func:`sync_run_issues`. Returns what was done (:func:`_sync_one`)
    and the issue. ``update_body`` gives an open issue's body its new numbers: a repeated sync
    writes the same again. Raises what the forge raises."""
    ctx = {
        "fp": fp,
        "new": {"title": title, "body": body, "labels": [_AUDIT_LABEL, *labels]},
        "update_body": update_body,
        "reopened": reopened,
    }
    store = claims if claims is not None else _LOCAL_CLAIMS
    async with store.hold(fp) as held:
        outcome = await _sync_one(client, held, store, AuditIssues(client), fp, ctx, {"id": fp}, "server")
    return outcome, ctx["issue"]


async def rebuild_dashboard_issue(
    client,
    *,
    last_run: dict | None,
) -> dict:
    """Rebuild the single "Audit status" dashboard issue.

    Lists every currently-open issue that tracks a failure, sorts by
    reproduction count (estimated from comment counts where the
    client supports it; falls back to 1 otherwise), and either
    updates the existing dashboard issue's body or opens a fresh
    one labelled ``audit-dashboard``.

    Returns a small status dict so the caller can log + surface in
    the UI ("dashboard updated, 4 regressions tracked").
    """
    try:
        labelled = await client.list_issues_by_label(_AUDIT_LABEL, state="open")
    except Exception as exc:
        return {"updated": False, "error": f"label lookup failed: {exc}", "retry": worth_retrying(exc)}

    open_fps: list[dict] = []
    for issue in labelled:
        fps = issue_fps(issue)
        if not fps:
            continue
        open_fps.append(
            {
                "fp": fps[0],
                "title": issue.title,
                "url": issue.html_url,
                # Without a per-issue comments call we approximate count
                # as 1 — the body has the latest reproduction and the
                # comments timeline holds the rest, so the user sees the
                # full reproduction count by clicking through.
                "count": 1,
            }
        )

    body = dashboard_body(
        open_fingerprints=open_fps,
        last_run_id=(last_run or {}).get("id"),
        last_run_status=(last_run or {}).get("status"),
        last_run_finished_at=(last_run or {}).get("finished_at"),
    )
    title = dashboard_title()
    try:
        existing = await client.find_issue_by_title(title)
    except Exception as exc:
        return {"updated": False, "error": f"dashboard lookup failed: {exc}", "retry": worth_retrying(exc)}

    try:
        if existing is not None:
            await client.update_issue_body(existing.number, body=body)
            return {"updated": True, "created": False, "tracked": len(open_fps)}
        await client.create_issue(
            title=title,
            body=body,
            labels=[_DASHBOARD_LABEL, _AUDIT_LABEL],
        )
        return {"updated": True, "created": True, "tracked": len(open_fps)}
    except Exception as exc:
        return {"updated": False, "error": f"dashboard write failed: {exc}", "retry": worth_retrying(exc)}


# ── Issue recheck ──────────────────────────────────────────────────
#
# A recheck re-runs every cell that ever reproduced a fingerprint, as an ordinary audit
# run with ``trigger=RECHECK_TRIGGER``, and when that run finishes the issue-bot gives the
# fingerprint a verdict and closes its issue if every cell passed.

RECHECK_TRIGGER = "issue-recheck"

_PASS_STATUSES = frozenset({"ok", "done"})
_FAIL_STATUSES = frozenset({"error", "failed"})
_WASM_POOL = "wasm"


def recheck_cells(
    rows: list[dict],
    *,
    failure_slug: str,
) -> tuple[dict[tuple[str, str | None], list[tuple[str, str]]], list[str]]:
    """Turn the failing rows behind one fingerprint (newest first, as
    ``db.list_issue_fp_rows`` returns them) into the cells a recheck re-runs.

    Returns ``(groups, skipped)``: ``groups`` maps ``(scope, worker_pool)`` -- one audit run
    each, since a run has one scope and one pool -- to its ``(key, target)`` cells, and
    ``skipped`` names, sanitised, each failing cell that cannot be re-run and why.

    Where a cell is re-run decides whose files a recheck touches, so the order is strict:

    * the failure-corpus copy (``failure_key``) when capture took one -- the bytes that
      actually failed, in an admin-only scope, so the re-run never reads or writes the
      user's scope;
    * a corpus row in place -- corpus files are frozen;
    * a shared row in place;
    * otherwise (a user or project file with no preserved copy) the cell is skipped.

    A row whose failure-time capture never happened can still get a copy: the recheck route
    runs ``failure_capture.capture_missing_for_recheck`` on ``rows`` first, which copies
    the source from its user/project scope into the failure corpus now (a read of that
    scope, as capture at failure time would have done), records the key on the row and
    fills ``failure_key`` here. When it finds the source deleted it flags the row
    (``failure_capture.SOURCE_GONE``) and the skip reason says the source no longer exists
    rather than that no copy was kept; a row its per-request budget did not reach
    (``failure_capture.CAPTURE_DEFERRED``) says to recheck again.

    A cell that failed in the browser engine is skipped too: the server cannot re-run it.
    """
    from .failure_capture import CAPTURE_DEFERRED, SOURCE_GONE

    groups: dict[tuple[str, str | None], list[tuple[str, str]]] = {}
    seen: set[tuple[str, str, str]] = set()
    covered: set[tuple] = set()
    skipped_reasons: dict[tuple, str] = {}
    for r in rows:
        kind = (r.get("scope_kind") or "").strip()
        target = (r.get("target_format") or "").strip().lower()
        original = (kind, r.get("scope_id"), r.get("key"), target)
        pool = r.get("worker_pool")
        resolved: tuple[str, str] | None = None
        reason = ""
        if isinstance(pool, str) and pool.strip().lower() == _WASM_POOL:
            reason = "failed in the browser engine, which the server cannot re-run"
        elif r.get("failure_key"):
            resolved = (f"corpus:{failure_slug}", r["failure_key"])
        elif kind == "corpus":
            resolved = (f"corpus:{r.get('scope_id') or ''}", r.get("key") or "")
        elif kind == "shared":
            resolved = ("shared", r.get("key") or "")
        elif r.get(SOURCE_GONE):
            reason = f"source no longer exists in its {kind or 'unknown'} scope"
        elif r.get(CAPTURE_DEFERRED):
            reason = f"no preserved copy of its {kind or 'unknown'}-scope source yet (capture limit hit; recheck again)"
        else:
            reason = f"no preserved copy of its {kind or 'unknown'}-scope source"
        if resolved is None or not resolved[1] or not target:
            skipped_reasons.setdefault(original, reason or "no source key or target")
            continue
        covered.add(original)
        scope_str, key = resolved
        if (scope_str, key, target) in seen:
            continue
        seen.add((scope_str, key, target))
        groups.setdefault((scope_str, pool), []).append((key, target))
    skipped = [
        f"{sanitize_corpus_key(scope_of({'scope_kind': o[0], 'scope_id': o[1]}), o[2] or '')} → {o[3]}: {why}"
        for o, why in skipped_reasons.items()
        if o not in covered
    ]
    return groups, skipped


def recheck_verdict(fp: str, cells: list[tuple[str, str]], run_jobs: list[dict]) -> dict:
    """Judge one fingerprint from a finished recheck run.

    ``run_jobs`` are the run's audit_log rows (oldest first; failed ones need ``error`` and
    ``traceback`` to be fingerprinted). Each requested cell's newest row counts:

    * ``fixed`` -- every cell passed;
    * ``reproduced`` -- any cell failed with ``fp`` again;
    * ``changed`` -- no cell reproduced ``fp``, but one failed with another fingerprint;
    * ``unverifiable`` -- nothing failed, but a cell is missing from the run (its source is
      gone) or did not finish, so the run proves nothing about it.
    """
    latest: dict[tuple[str, str], dict] = {}
    for j in run_jobs:
        latest[(j.get("key") or "", (j.get("target_format") or "").strip().lower())] = j
    passed = reproduced = changed = missing = 0
    new_fps: list[str] = []
    for key, target in cells:
        j = latest.get((key, target.lower()))
        status = (j or {}).get("status")
        if status in _PASS_STATUSES:
            passed += 1
        elif status in _FAIL_STATUSES:
            got = fingerprint_job(j)
            # An issue opened under version 1 is judged by either version of the row's fingerprint.
            if fp in (got, fingerprint_job_v1(j)):
                reproduced += 1
            else:
                changed += 1
                if got not in new_fps:
                    new_fps.append(got)
        else:
            missing += 1
    if reproduced:
        verdict = "reproduced"
    elif changed:
        verdict = "changed"
    elif missing or not cells:
        verdict = "unverifiable"
    else:
        verdict = "fixed"
    return {
        "verdict": verdict,
        "total": len(cells),
        "passed": passed,
        "reproduced": reproduced,
        "changed": changed,
        "missing": missing,
        "new_fps": new_fps,
    }


def recheck_summary(result: dict) -> str:
    """One line for the admin UI and the recheck row's ``verdict_detail``."""
    parts = [f"passed {result['passed']}/{result['total']}"]
    if result["reproduced"]:
        parts.append(f"reproduced {result['reproduced']}")
    if result["changed"]:
        parts.append(f"failed differently {result['changed']}")
    if result["missing"]:
        parts.append(f"not re-run {result['missing']}")
    return ", ".join(parts)


_VERDICT_HEADLINE = {
    "fixed": "**Recheck passed — closing.** Every cell that reproduced this fingerprint now converts.",
    "reproduced": "**Recheck: still reproduces.** Leaving this open.",
    "changed": (
        "**Recheck: no longer this failure, but not passing either.** Leaving this open; "
        "the new failure is tracked under its own fingerprint."
    ),
    "unverifiable": (
        "**Recheck inconclusive.** Some cells could not be re-run (source gone or the cell "
        "did not finish), so this stays open."
    ),
}


def recheck_comment(*, fp: str, run_id: str, result: dict, worker_image_tags: list[str]) -> str:
    """Comment posted on the issue when a recheck run finishes."""
    lines = [_VERDICT_HEADLINE[result["verdict"]], ""]
    lines.append(f"- Recheck run: `{run_id}`")
    lines.append(f"- Cells: {recheck_summary(result)}")
    if worker_image_tags:
        lines.append("- Worker image: " + ", ".join(f"`{t}`" for t in worker_image_tags))
    if result["new_fps"]:
        lines.append("- Now failing as: " + ", ".join(f"`{f}`" for f in result["new_fps"]))
    lines.append(f"- Fingerprint: `{fp}`")
    return "\n".join(lines)


async def publish_recheck_verdicts(
    client,
    *,
    run: dict,
    rechecks: list[dict],
    run_jobs: list[dict],
    again: bool = False,
) -> list[dict]:
    """Judge every fingerprint a finished recheck run was checking, comment the verdict on
    its open issue, and close the issue when the verdict is ``fixed``.

    Returns ``[{"id", "verdict", "detail"}]`` per recheck row for the caller to persist. A
    forge error on one fingerprint is recorded as verdict ``error`` (with the verdict it
    would have had in ``detail``) and does not stop the others. A fingerprint with no open
    issue -- closed by hand meanwhile -- still gets its verdict recorded.

    ``again``: an earlier try may have got as far as the comment, so the issue's comments are read
    first and the verdict is not said twice. An error another try may not meet has ``retry``."""
    tags = sorted({j["worker_image_tag"] for j in run_jobs if j.get("worker_image_tag")})
    out: list[dict] = []
    listed = AuditIssues(client)
    for rc in rechecks:
        fp = rc["fp"]
        result = recheck_verdict(fp, [tuple(c) for c in rc["cells"]], run_jobs)
        detail = recheck_summary(result)
        try:
            issues = await listed.tracking(fp, state="open")
            if issues:
                number = min(i.number for i in issues)
                said = f"Recheck run: `{run['id']}`"
                if not (again and any(said in c for c in await client.issue_comments(number))):
                    await client.comment_issue(
                        number,
                        body=recheck_comment(fp=fp, run_id=run["id"], result=result, worker_image_tags=tags),
                    )
                if result["verdict"] == "fixed":
                    await client.set_issue_state(number, state="closed")
        except Exception as exc:
            detail = f"{result['verdict']} ({detail}); forge: {exc}"
            out.append({"id": rc["id"], "verdict": "error", "detail": detail, "retry": worth_retrying(exc)})
            continue
        out.append({"id": rc["id"], "verdict": result["verdict"], "detail": detail})
    return out
