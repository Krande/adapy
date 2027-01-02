"""User-reported issues: what a report must carry, what is kept, and what reaches the forge.

A user reports an issue from the viewer (Help > Report an issue). The report is kept on the server,
in the admin-only issue-report log (``issue_reports``, migration 064), with everything an admin needs
to reproduce it: the user's own account of it, the viewer's and the server's versions, the
undo/redo history that led up to it (the action trail), console errors, the open models, and
optional attachments -- a screenshot and a recorded animated sequence -- stored as files in an
admin-only corpus.

The configured issue tracker gets far less: a short title, the versions, how much was captured, and
a deep link to the report's entry in this instance's admin panel. Never the user's identity, never
their free text, never a model name, a storage key or an attachment: whoever triages follows the link
and signs in to see the rest.

Pure helpers only (no I/O): the routes are in :mod:`ada.comms.rest.routes.issue_reports`.
"""

from __future__ import annotations

import base64
import binascii
import os
import re
from dataclasses import dataclass, field

#: Where a report's attachments are stored: an admin-only corpus (``corpus:<slug>``), as the
#: failure corpus is (:mod:`ada.comms.rest.failure_capture`).
CORPUS_SLUG_ENV = "ADA_VIEWER_ISSUE_REPORT_CORPUS_SLUG"
_DEFAULT_CORPUS_SLUG = "issue-reports"

#: The instance's public base URL (``https://viewer.example.com``), for the deep link a forge issue
#: carries. An admin setting of the same meaning (:data:`PUBLIC_URL_SETTING`) takes precedence.
PUBLIC_URL_ENV = "ADA_VIEWER_PUBLIC_URL"
PUBLIC_URL_SETTING = "audit.issue_target.public_url"

#: The label every forge issue opened from a user report carries.
REPORT_LABEL = "user-report"

# ── Minimum information ──────────────────────────────────────────────────────────────────────────

SUMMARY_MIN = 8
SUMMARY_MAX = 120
WHAT_HAPPENED_MIN = 20
EXPECTED_MIN = 10
STEPS_MIN = 10
TEXT_MAX = 8000

TRAIL_MAX = 200
CONSOLE_MAX = 50
CONSOLE_MESSAGE_MAX = 2000
LABEL_MAX = 300

#: Attachment limits, decoded bytes.
SCREENSHOT_MAX_BYTES = 8 * 1024 * 1024
SEQUENCE_MAX_BYTES = 16 * 1024 * 1024

#: Attachment names as stored, beside ``report.json`` (the whole record, for download).
SCREENSHOT_NAME = "screenshot.png"
SEQUENCE_NAME = "recording.sequence.json"
RECORD_NAME = "report.json"
ASSET_NAMES = (SCREENSHOT_NAME, SEQUENCE_NAME, RECORD_NAME)

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"


#: Every field a report may be refused for, in the dialog's order. The route answers a refusal with
#: names from this list only, never with the exception's own text.
REPORT_FIELDS = (
    "summary",
    "what_happened",
    "expected",
    "steps",
    "trail",
    "console_errors",
    "env",
    "model",
    "screenshot",
    "sequence",
)


class ReportRejected(ValueError):
    """A report that does not carry the minimum information, or carries something malformed.
    ``fields`` names what is missing, for the dialog to point at."""

    def __init__(self, message: str, *, fields: list[str] | None = None):
        super().__init__(message)
        self.fields = fields or []


@dataclass
class ValidReport:
    """A report that passed :func:`validate_report`, normalised."""

    summary: str
    what_happened: str
    expected: str
    steps: str
    trail: list[dict]
    console_errors: list[dict]
    env: dict
    model: dict | None
    screenshot: bytes | None = None
    sequence: bytes | None = None
    #: The sequence's own name and duration, for the admin list (never sent to the forge).
    sequence_meta: dict = field(default_factory=dict)


def _text(body: dict, name: str, limit: int = TEXT_MAX) -> str:
    v = body.get(name)
    if v is None:
        return ""
    if not isinstance(v, str):
        raise ReportRejected(f"{name} must be text", fields=[name])
    return v.strip()[:limit]


def missing_fields(
    summary: str, what_happened: str, expected: str, steps: str, trail_len: int, has_sequence: bool
) -> list[str]:
    """The essentials a report lacks, in the dialog's order. Empty: it may be posted.

    What happened and what was expected are always the user's to say. How to get there may be
    written as steps, or be captured: an action trail (the undo history) or a recorded sequence
    stands in for written steps."""
    missing: list[str] = []
    if len(summary) < SUMMARY_MIN:
        missing.append("summary")
    if len(what_happened) < WHAT_HAPPENED_MIN:
        missing.append("what_happened")
    if len(expected) < EXPECTED_MIN:
        missing.append("expected")
    if len(steps) < STEPS_MIN and trail_len == 0 and not has_sequence:
        missing.append("steps")
    return missing


def _decode_b64(value: str, name: str, limit: int) -> bytes:
    raw = value.split(",", 1)[1] if value.startswith("data:") else value
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ReportRejected(f"{name} is not valid base64", fields=[name]) from exc
    if len(data) > limit:
        raise ReportRejected(f"{name} is {len(data)} bytes, over the {limit} byte limit", fields=[name])
    return data


def _trail(raw) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ReportRejected("trail must be a list", fields=["trail"])
    out: list[dict] = []
    for item in raw[-TRAIL_MAX:]:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str) or not item["label"].strip():
            continue
        entry = {"label": item["label"].strip()[:LABEL_MAX]}
        if item.get("source") in ("viewer", "builder", "sequence"):
            entry["source"] = item["source"]
        if item.get("state") in ("done", "undone"):
            entry["state"] = item["state"]
        out.append(entry)
    return out


def _console(raw) -> list[dict]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ReportRejected("console_errors must be a list", fields=["console_errors"])
    out: list[dict] = []
    for item in raw[-CONSOLE_MAX:]:
        if not isinstance(item, dict) or not isinstance(item.get("message"), str):
            continue
        entry = {"message": redact(item["message"])[:CONSOLE_MESSAGE_MAX]}
        if item.get("level") in ("error", "warn", "unhandled"):
            entry["level"] = item["level"]
        if isinstance(item.get("at"), (int, float)):
            entry["at"] = item["at"]
        out.append(entry)
    return out


def _small_dict(raw, name: str, limit: int = 64) -> dict:
    """A flat-ish JSON object, bounded: keys and string values are clipped, and at most ``limit``
    keys are kept. Nested lists/dicts are kept as given (the routes cap the request size)."""
    if raw is None:
        return {}
    if not isinstance(raw, dict):
        raise ReportRejected(f"{name} must be an object", fields=[name])
    out: dict = {}
    for k, v in list(raw.items())[:limit]:
        key = str(k)[:80]
        out[key] = v[:500] if isinstance(v, str) else v
    return out


def validate_report(body: dict) -> ValidReport:
    """The report ``body`` (the dialog's JSON) checked and normalised, or :class:`ReportRejected`.

    Text fields: ``summary``, ``what_happened``, ``expected``, ``steps``. Captured: ``trail``
    (``[{label, source?, state?}]``), ``console_errors`` (``[{message, level?, at?}]``), ``env``,
    ``model``. Attachments (base64, optionally as a data URL): ``screenshot`` (a PNG) and
    ``sequence`` (an animated sequence's JSON text, sent as text, not base64)."""
    if not isinstance(body, dict):
        raise ReportRejected("the report must be a JSON object")
    summary = _text(body, "summary", SUMMARY_MAX)
    what_happened = _text(body, "what_happened")
    expected = _text(body, "expected")
    steps = _text(body, "steps")
    trail = _trail(body.get("trail"))
    console_errors = _console(body.get("console_errors"))
    env = _small_dict(body.get("env"), "env")
    # What only the server writes there (:mod:`ada.comms.rest.report_model`) is not taken from a client.
    model = _small_dict(body.get("model"), "model")
    model = {k: v for k, v in model.items() if k not in ("refs", "view")} or None

    screenshot = None
    if body.get("screenshot"):
        if not isinstance(body["screenshot"], str):
            raise ReportRejected("screenshot must be base64 text", fields=["screenshot"])
        screenshot = _decode_b64(body["screenshot"], "screenshot", SCREENSHOT_MAX_BYTES)
        if not screenshot.startswith(_PNG_MAGIC):
            raise ReportRejected("screenshot must be a PNG", fields=["screenshot"])

    sequence = None
    sequence_meta: dict = {}
    if body.get("sequence"):
        if not isinstance(body["sequence"], str):
            raise ReportRejected("sequence must be the sequence's JSON text", fields=["sequence"])
        sequence = body["sequence"].encode("utf-8")
        if len(sequence) > SEQUENCE_MAX_BYTES:
            raise ReportRejected(f"the sequence is over the {SEQUENCE_MAX_BYTES} byte limit", fields=["sequence"])
        sequence_meta = _sequence_meta(body["sequence"])

    missing = missing_fields(summary, what_happened, expected, steps, len(trail), sequence is not None)
    if missing:
        raise ReportRejected("the report is missing: " + ", ".join(missing), fields=missing)
    return ValidReport(
        summary=summary,
        what_happened=what_happened,
        expected=expected,
        steps=steps,
        trail=trail,
        console_errors=console_errors,
        env=env,
        model=model,
        screenshot=screenshot,
        sequence=sequence,
        sequence_meta=sequence_meta,
    )


def _sequence_meta(text: str) -> dict:
    import json

    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ReportRejected("the sequence is not JSON", fields=["sequence"]) from exc
    if not isinstance(doc, dict) or not str(doc.get("format", "")).startswith("ada.viewer/animated-sequence@"):
        raise ReportRejected("the sequence is not an animated sequence document", fields=["sequence"])
    meta = {"format": doc["format"]}
    if isinstance(doc.get("name"), str):
        meta["name"] = doc["name"][:120]
    if isinstance(doc.get("duration"), (int, float)):
        meta["duration"] = doc["duration"]
    return meta


# ── Redaction ────────────────────────────────────────────────────────────────────────────────────

#: The longest text :func:`redact` reads; the rest is dropped, marked. Error texts and tracebacks
#: are far shorter: the cap only bounds the work on a hostile one.
REDACT_MAX_CHARS = 200_000
_URL_SCHEMES = ("https://", "http://")
#: Characters that end a URL in running text (and so its host + path part).
_URL_END = frozenset(" \t\r\n\f\v'\"<>")
# Credentials in any other shape: bearer tokens, ``token=``/``signature=`` pairs, AWS-style keys.
# In step with ``SECRET_PAIRS`` and ``PASSWORDS`` (feedbackModel.ts). A scheme and what follows it are one value.
_SECRET_PAIRS = re.compile(
    r"(?i)\b(x-amz-[a-z-]{1,60}|signature|token|access[_-]?token|api[_-]?key|secret|credential)="
    r"(?:digest[ \t][^\r\n]*|(?:(?:bearer|basic|negotiate|ntlm|token|apikey)[ \t]+)?[^\s&'\"<>]+)"
)
# A password may have spaces: the rest of the line, but for a query string. Its first word may be hidden already.
_PASSWORDS = re.compile(
    r"(?i)\b(password)=" r"(?:(?:<redacted>|[^\s&'\"<>]+)(?=&[\w.%\[\]-]+=)|(?:<redacted>|[^\s&'\"<>])[^\r\n]*)"
)
_BEARER = re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}")


def redact(text: str | None) -> str:
    """``text`` with URL query strings and credential-looking values removed. For anything a
    report or an issue body quotes from an error: a failure inside a presigned download carries the
    link it failed on, signature included."""
    if not text:
        return ""
    if len(text) > REDACT_MAX_CHARS:
        text = text[:REDACT_MAX_CHARS] + "\n[... truncated]"
    out = _redact_url_queries(text)
    out = _SECRET_PAIRS.sub(lambda m: f"{m.group(1)}=<redacted>", out)
    out = _PASSWORDS.sub(lambda m: f"{m.group(1)}=<redacted>", out)
    return _BEARER.sub("Bearer <redacted>", out)


def _redact_url_queries(text: str) -> str:
    """``text`` with the query string of every ``http(s)://`` URL replaced by ``<redacted>``: where
    presigned object-store links carry their credential id, signature and expiry. The URL's path
    stays (it says which file), the query does not.

    A single left-to-right scan (no regular expression): each character is looked at a bounded
    number of times, whatever the input."""
    out: list[str] = []
    i, n = 0, len(text)
    lower = text.lower()
    # The next match of each scheme, found again only once the scan has passed it: every search
    # moves forward, so the whole text is searched about once per scheme.
    nxt = [lower.find(s) for s in _URL_SCHEMES]
    while i < n:
        for k, scheme in enumerate(_URL_SCHEMES):
            if 0 <= nxt[k] < i:
                nxt[k] = lower.find(scheme, i)
        found = [(p, len(_URL_SCHEMES[k])) for k, p in enumerate(nxt) if p >= 0]
        if not found:
            out.append(text[i:])
            break
        start, scheme_len = min(found)
        j = start + scheme_len
        # Host + path: up to whitespace, a quote, ``<``/``>``, ``?`` or ``#``.
        while j < n and text[j] not in _URL_END and text[j] not in "?#":
            j += 1
        if j < n and text[j] == "?" and j > start + scheme_len:
            out.append(text[i:j] + "?<redacted>")
            # The query: up to whitespace, a quote, ``<``/``>`` or ``)``.
            j += 1
            while j < n and text[j] not in _URL_END and text[j] != ")":
                j += 1
        else:
            out.append(text[i:j])
        i = j
    return "".join(out)


# ── The forge issue ──────────────────────────────────────────────────────────────────────────────


def report_link(public_url: str | None, report_id: str) -> str | None:
    """The deep link to a report's entry in the admin panel, or ``None`` without a public URL."""
    base = (public_url or "").strip().rstrip("/")
    if not base.startswith(("http://", "https://")):
        return None
    return f"{base}/admin#reports?id={report_id}"


def env_public_url() -> str:
    return os.environ.get(PUBLIC_URL_ENV, "").strip()


#: The version facts the forge body may quote: keys of ``env`` whose values are versions or build
#: ids, nothing about the user or their models.
_PUBLIC_ENV_KEYS = (
    ("adapy_version", "Viewer (adapy)"),
    ("frontend_sha", "Frontend build"),
    ("viewer_image_tag", "Server image"),
    ("worker_image_tag", "Worker image"),
    ("server_adapy_version", "Server adapy"),
    ("plugin_api", "Plugin API"),
    ("viewer_core_api", "Viewer core API"),
    ("ui_shell", "User interface"),
    ("renderer", "Renderer"),
)

#: The graphics card as the browser names it ("intel gen-11", "ANGLE (vendor, model (0x1234) Direct3D11 ...)").
_GPU_NAME = re.compile(r"^[\w.+:@/ (),-]{1,120}$")
_VERSIONISH = re.compile(r"^[\w.+:@/-]{1,80}$")


def _versionish(v) -> str | None:
    s = str(v).strip() if v is not None else ""
    return s if s and _VERSIONISH.match(s) else None


def report_issue_title(report_id: str, summary: str) -> str:
    short = redact(summary).replace("\n", " ").strip()
    if len(short) > 80:
        short = short[:77].rstrip() + "..."
    return f"report: {short} [{report_id[:8]}]"


@dataclass
class ReportFacts:
    """What the forge body may say about a report: its versions and how much was captured."""

    env: dict
    trail_len: int
    console_len: int
    has_steps: bool
    has_screenshot: bool
    has_sequence: bool

    @classmethod
    def of(cls, report: ValidReport) -> "ReportFacts":
        return cls(
            env=report.env,
            trail_len=len(report.trail),
            console_len=len(report.console_errors),
            has_steps=bool(report.steps),
            has_screenshot=report.screenshot is not None,
            has_sequence=report.sequence is not None,
        )

    @classmethod
    def of_row(cls, row: dict) -> "ReportFacts":
        assets = row.get("assets") or {}
        return cls(
            env=row.get("env") or {},
            trail_len=len(row.get("trail") or []),
            console_len=len(row.get("console_errors") or []),
            has_steps=bool(row.get("steps")),
            has_screenshot=SCREENSHOT_NAME in assets,
            has_sequence=SEQUENCE_NAME in assets,
        )


def report_issue_body(
    *, report_id: str, created_at: str | None, facts: ReportFacts, link: str | None, footer: str | None = None
) -> str:
    """The forge issue's body: versions, what was captured (counts only), and the deep link.

    Deliberately leaves out the user, their free text beyond the title, the open models, the
    console messages and the attachments: those stay on the instance, behind the link."""
    report = facts
    lines: list[str] = []
    if link:
        lines.append(f"**Report:** [{report_id}]({link}) (admin sign-in required)")
    else:
        lines.append(
            f"**Report:** `{report_id}` (this instance has no public URL configured, so no link: "
            "open Admin > Reports and look the id up)"
        )
    if created_at:
        lines.append(f"**Reported:** {created_at}")
    versions = []
    for key, label in _PUBLIC_ENV_KEYS:
        v = _versionish(report.env.get(key))
        if v:
            versions.append(f"- {label}: `{v}`")
    gpu = str(report.env.get("gpu") or "").strip()
    if _GPU_NAME.match(gpu):
        versions.append(f"- Graphics card: `{gpu}`")
    plugins = report.env.get("plugins")
    if isinstance(plugins, list):
        named = [
            f"{p.get('id')}@{p.get('version')}"
            for p in plugins[:20]
            if isinstance(p, dict) and _versionish(p.get("id")) and _versionish(p.get("version"))
        ]
        if named:
            versions.append("- Plugins: " + ", ".join(f"`{n}`" for n in named))
    execution = report.env.get("execution_path")
    if isinstance(execution, dict):
        pairs = [f"{op}={eng}" for op, eng in list(execution.items())[:12] if _versionish(op) and _versionish(eng)]
        if pairs:
            versions.append("- Execution path: " + ", ".join(f"`{p}`" for p in pairs))
    if versions:
        lines.append("")
        lines.append("**Versions**")
        lines.extend(versions)
    captured = [
        f"- Action trail: {report.trail_len} step(s)",
        f"- Console errors: {report.console_len}",
        f"- Written steps: {'yes' if report.has_steps else 'no'}",
        f"- Screenshot: {'attached' if report.has_screenshot else 'no'}",
        f"- Recorded sequence: {'attached' if report.has_sequence else 'no'}",
    ]
    lines.append("")
    lines.append("**Captured on the instance**")
    lines.extend(captured)
    lines.append("")
    lines.append("---")
    lines.append(
        footer
        or (
            "_Opened from the viewer's issue reporter. The description, the action trail, console errors, "
            "the open models and any attachments are kept in the instance's admin issue-report log, "
            "behind the link above; this issue deliberately carries none of them._"
        )
    )
    return "\n".join(lines)


def corpus_slug() -> str:
    return os.environ.get(CORPUS_SLUG_ENV, "").strip() or _DEFAULT_CORPUS_SLUG


def asset_key(report_id: str, name: str) -> str:
    if name not in ASSET_NAMES:
        raise ValueError(f"unknown report asset {name!r}")
    return f"{report_id}/{name}"


__all__ = [
    "ASSET_NAMES",
    "REPORT_LABEL",
    "ReportFacts",
    "REPORT_FIELDS",
    "ReportRejected",
    "ValidReport",
    "asset_key",
    "corpus_slug",
    "env_public_url",
    "missing_fields",
    "redact",
    "report_issue_body",
    "report_issue_title",
    "report_link",
    "validate_report",
]
