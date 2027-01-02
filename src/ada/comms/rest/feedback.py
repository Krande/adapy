"""The Feedback panel: what a feedback item carries, what is kept, what reaches the forge, and how
the forge's labels read back as a status the reporter understands.

A feedback item is a user-reported issue (:mod:`ada.comms.rest.issue_report`) with a category. It
is stored in the same admin-only issue-report log, its attachments as files in the same admin-only
corpus, and it is posted to the configured issue tracker (Admin > Issues > Issue target) by the
server -- the browser never holds the forge token.

What reaches the forge:

* the title the user typed, prefixed by the category, and the report id;
* fixed facts: the category, versions, the graphics card, and how much was captured (counts only, how
  many models the report refers to among them);
* the user's own notes (and for a bug what they expected and their steps) -- ONLY when the target
  repository is private (``GET /repos/{repo}`` says so). The panel warns the user before sending.
  On a public repository, or when the forge cannot say, the notes stay on the instance;
* that a model is shared with the developers, in these words and no others, while a copy is shared at the
  moment the issue is posted (the issue is not changed when the sharing ends);
* a deep link to the report in this instance's admin panel (studio sign-in required);
* labels: ``user-report``, ``source:feedback`` and ``feedback:<category>``;
* a zip with the console lines and the recorded trace, redacted again and without the names of the models --
  ONLY while an admin has switched that on (off by default), the page had told the reporter so before they
  sent the report, and the repository is private at that moment. On GitHub the issue links it on a draft
  release (:mod:`ada.comms.rest.feedback_logs`).

Never: the reporter's identity (the row records their user id, server-side), an image, a screen
recording, how the view looked, or -- of a model the report refers to or shares -- its
path, file name, scope, size, version, checksum, id, anything from inside it or a link to it. Nor, without
that zip, a trace or a console line.

The reporter may type a name themselves: in the title and in their own words each referred path, its
file name (also without the extension) and its scope is replaced by ``[model]`` on the way to the
tracker (:func:`ada.comms.rest.report_model.hide_models`), and so is the beginning of one at the
end of a text that its length limit cut. A name of a file the report does not refer to is not recognised. The same
words are taken out of what is kept and logged when posting fails.

What is kept, behind studio auth (the reporter and the admins):

* the reporter's words as they wrote them (admins only, like the two that follow);
* which models were open -- references, not their bytes -- each stamped with the version the server
  found in storage, apart from what the browser claimed (:mod:`ada.comms.rest.report_model`);
* copies of the models the reporter chose to share in this one report, and only while an admin has
  switched sharing on: no setting, default or earlier choice shares a file. The reporter and the admins read
  them, every opening is recorded, and either ends it at any time; they are deleted then, 30 days after
  the issue was closed, or 180 days after the report (:mod:`ada.comms.rest.report_share`);
* how the view looked: the camera, the section planes and the display settings;
* images (PNG, JPEG or WebP, sniffed by their magic bytes -- never SVG), e.g. a marked-up capture of
  the 3D view;
* a diagnostic trace (``ada.viewer/feedback-trace@1``, JSON): what the user did while "Record" was
  on -- the viewer's actions, camera states, selection and model events, console lines -- with
  references to the models already in storage (scope + keys), never their bytes. Every string in it
  is redacted again here (:func:`ada.comms.rest.issue_report.redact`);
* optionally a screen recording (WebM or MP4) the user chose to make, capped at
  :data:`VIDEO_MAX_BYTES`.

Pure helpers only (no I/O): the routes are :mod:`ada.comms.rest.routes.feedback`.
"""

from __future__ import annotations

import base64
import binascii
import json
import re
from dataclasses import dataclass, field

from . import issue_report as ir
from . import report_model as rm

#: The admin's switch (Admin > Issues): ``"true"`` shows the Feedback button. Off by default.
ENABLED_SETTING = "feedback.enabled"

#: The categories, in the panel's order, with the words the panel shows.
CATEGORIES: dict[str, str] = {
    "bug": "Bug",
    "feature": "Feature request",
    "question": "Question",
    "performance": "Performance",
    "docs": "Docs / UX",
}

FEEDBACK_SOURCE_LABEL = "source:feedback"
#: All the tracker is told of a shared model.
SHARED_WORDS = "A model is shared with the developers"
CATEGORY_LABEL_PREFIX = "feedback:"
#: What an issue says of its report's files, until its logs are attached (:func:`with_logs`).
KEPT_WORDS = "The images, the trace, any recording, the console lines and the open models are kept"

NOTES_MIN = 10

#: Attachment limits, decoded bytes.
IMAGES_MAX = 4
IMAGE_MAX_BYTES = 8 * 1024 * 1024
TRACE_MAX_BYTES = 4 * 1024 * 1024
TRACE_EVENTS_MAX = 5000
VIDEO_MAX_BYTES = 20 * 1024 * 1024
ATTACHMENTS_MAX_BYTES = 40 * 1024 * 1024
#: The largest request accepted: the attachments as base64 (4/3) plus the text.
MAX_REQUEST_BYTES = 64 * 1024 * 1024

#: Per user: at most this many items in :data:`RATE_WINDOW_S`.
RATE_LIMIT = 10
RATE_WINDOW_S = 3600

TRACE_FORMAT = "ada.viewer/feedback-trace@1"
TRACE_NAME = "trace.json"
VIDEO_NAMES = {"video/webm": "recording.webm", "video/mp4": "recording.mp4"}
_IMAGE_EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp"}
_IMAGE_NAME = re.compile(r"^image-[1-9]\.(png|jpg|webp)$")

#: Every attachment name the routes serve, with its content type.
CONTENT_TYPES: dict[str, str] = {
    ir.SCREENSHOT_NAME: "image/png",
    ir.SEQUENCE_NAME: "application/json",
    TRACE_NAME: "application/json",
    "recording.webm": "video/webm",
    "recording.mp4": "video/mp4",
}


def content_type(name: str) -> str | None:
    """The content type an attachment ``name`` is served as, or None for a name that is no attachment."""
    if name in CONTENT_TYPES:
        return CONTENT_TYPES[name]
    if _IMAGE_NAME.match(name):
        ext = name.rsplit(".", 1)[1]
        return {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp"}[ext]
    return None


def sniff_image(data: bytes) -> str | None:
    """``image/png`` | ``image/jpeg`` | ``image/webp`` by the magic bytes, else None."""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def sniff_video(data: bytes) -> str | None:
    """``video/webm`` (EBML) | ``video/mp4`` (an ``ftyp`` box) by the magic bytes, else None."""
    if data.startswith(b"\x1a\x45\xdf\xa3"):
        return "video/webm"
    if len(data) >= 12 and data[4:8] == b"ftyp":
        return "video/mp4"
    return None


@dataclass
class ValidFeedback:
    """A feedback item that passed :func:`validate_feedback`."""

    category: str
    report: ir.ValidReport
    #: ``(name, bytes, content type)``.
    images: list[tuple[str, bytes, str]] = field(default_factory=list)
    trace: bytes | None = None
    trace_meta: dict = field(default_factory=dict)
    video: tuple[str, bytes, str] | None = None
    #: The models it refers to, as the browser gave them (``report_model.validate_models``).
    models: list[dict] = field(default_factory=list)
    view: dict | None = None

    def attachment_bytes(self) -> int:
        n = sum(len(d) for _, d, _ in self.images) + len(self.trace or b"")
        n += len(self.video[1]) if self.video else 0
        n += len(self.report.screenshot or b"") + len(self.report.sequence or b"")
        return n


def _b64(value, name: str, limit: int) -> bytes:
    if not isinstance(value, str):
        raise ir.ReportRejected(f"{name} must be base64 text", fields=[name])
    raw = value.split(",", 1)[1] if value.startswith("data:") else value
    try:
        data = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ir.ReportRejected(f"{name} is not valid base64", fields=[name]) from exc
    if len(data) > limit:
        raise ir.ReportRejected(f"{name} is over the {limit} byte limit", fields=[name])
    return data


def _scrub(value, depth: int = 0):
    """``value`` (decoded JSON) with every string redacted and the nesting bounded."""
    if depth > 12:
        return None
    if isinstance(value, str):
        return ir.redact(value)[:4000]
    if isinstance(value, list):
        return [_scrub(v, depth + 1) for v in value]
    if isinstance(value, dict):
        return {str(k)[:80]: _scrub(v, depth + 1) for k, v in value.items()}
    return value


def validate_trace(text) -> tuple[bytes, dict]:
    """The recorded trace (JSON text) checked, redacted and re-serialised; and its counts for the
    admin list. :class:`ReportRejected` (field ``trace``) when it is not one."""
    if not isinstance(text, str):
        raise ir.ReportRejected("trace must be the trace's JSON text", fields=["trace"])
    if len(text.encode("utf-8")) > TRACE_MAX_BYTES:
        raise ir.ReportRejected(f"the trace is over the {TRACE_MAX_BYTES} byte limit", fields=["trace"])
    try:
        doc = json.loads(text)
    except ValueError as exc:
        raise ir.ReportRejected("the trace is not JSON", fields=["trace"]) from exc
    if not isinstance(doc, dict) or doc.get("format") != TRACE_FORMAT:
        raise ir.ReportRejected("the trace is not a feedback trace document", fields=["trace"])
    events = doc.get("events")
    if not isinstance(events, list):
        raise ir.ReportRejected("the trace has no event list", fields=["trace"])
    doc["events"] = events[:TRACE_EVENTS_MAX]
    clean = _scrub(doc)
    kinds: dict[str, int] = {}
    for e in clean["events"]:
        if isinstance(e, dict) and isinstance(e.get("kind"), str):
            kinds[e["kind"][:20]] = kinds.get(e["kind"][:20], 0) + 1
    meta = {"format": TRACE_FORMAT, "events": len(clean["events"]), "kinds": dict(sorted(kinds.items())[:12])}
    if isinstance(doc.get("duration_ms"), (int, float)):
        meta["duration_ms"] = doc["duration_ms"]
    return json.dumps(clean, separators=(",", ":")).encode("utf-8"), meta


def validate_feedback(body: dict) -> ValidFeedback:
    """The panel's JSON checked and normalised, or :class:`ir.ReportRejected` naming the fields.

    A bug is a user report as Help > Report an issue files it (``what_happened`` is the notes,
    ``expected`` and ``steps`` optional only where the report's own rule says so). Any other
    category needs a summary and notes (``what_happened``) of :data:`NOTES_MIN` characters."""
    if not isinstance(body, dict):
        raise ir.ReportRejected("the feedback must be a JSON object")
    category = body.get("category") or "bug"
    if category not in CATEGORIES:
        raise ir.ReportRejected("unknown category", fields=["category"])
    if category == "bug":
        report = ir.validate_report(body)
    else:
        # The report's own gate asks for what was expected and the steps; other categories only
        # need what the user has to say. Its other checks (attachments, redaction) still apply.
        notes = body.get("what_happened").strip() if isinstance(body.get("what_happened"), str) else ""
        summary = body.get("summary").strip()[: ir.SUMMARY_MAX] if isinstance(body.get("summary"), str) else ""
        relaxed = {
            **body,
            "summary": summary.ljust(ir.SUMMARY_MIN, "-"),
            "what_happened": notes.ljust(ir.WHAT_HAPPENED_MIN, "-"),
            "expected": "-" * ir.EXPECTED_MIN,
            "steps": "-" * ir.STEPS_MIN,
        }
        report = ir.validate_report(relaxed)
        missing = []
        if len(summary) < ir.SUMMARY_MIN:
            missing.append("summary")
        if len(notes) < NOTES_MIN:
            missing.append("what_happened")
        if missing:
            raise ir.ReportRejected("the feedback is missing: " + ", ".join(missing), fields=missing)
        report.summary = summary
        report.what_happened = notes[: ir.TEXT_MAX]
        report.expected = (
            (body.get("expected") or "").strip()[: ir.TEXT_MAX] if isinstance(body.get("expected"), str) else ""
        )
        report.steps = (body.get("steps") or "").strip()[: ir.TEXT_MAX] if isinstance(body.get("steps"), str) else ""

    out = ValidFeedback(
        category=category,
        report=report,
        models=rm.validate_models(body.get("models")),
        view=rm.validate_view(body.get("view")),
    )
    images = body.get("images") or []
    if not isinstance(images, list):
        raise ir.ReportRejected("images must be a list", fields=["images"])
    if len(images) > IMAGES_MAX:
        raise ir.ReportRejected(f"at most {IMAGES_MAX} images", fields=["images"])
    for i, value in enumerate(images, start=1):
        data = _b64(value, "images", IMAGE_MAX_BYTES)
        ctype = sniff_image(data)
        if ctype is None:
            raise ir.ReportRejected("an image must be a PNG, JPEG or WebP", fields=["images"])
        out.images.append((f"image-{i}.{_IMAGE_EXT[ctype]}", data, ctype))
    if body.get("trace"):
        out.trace, out.trace_meta = validate_trace(body["trace"])
    if body.get("video"):
        data = _b64(body["video"], "video", VIDEO_MAX_BYTES)
        ctype = sniff_video(data)
        if ctype is None:
            raise ir.ReportRejected("a recording must be WebM or MP4", fields=["video"])
        out.video = (VIDEO_NAMES[ctype], data, ctype)
    if out.attachment_bytes() > ATTACHMENTS_MAX_BYTES:
        raise ir.ReportRejected(f"the attachments are over {ATTACHMENTS_MAX_BYTES} bytes together", fields=["images"])
    return out


# ── The forge issue ──────────────────────────────────────────────────────────────────────────────


def issue_labels(category: str) -> list[str]:
    return [ir.REPORT_LABEL, FEEDBACK_SOURCE_LABEL, f"{CATEGORY_LABEL_PREFIX}{category}"]


def issue_title(category: str, report_id: str, summary: str, model: dict | None = None) -> str:
    """The tracker's title; ``model`` is the stored report's, whose names are taken out of ``summary``."""
    short = ir.redact(rm.hide_models(summary, rm.private_words(model), limit=ir.SUMMARY_MAX)).replace("\n", " ").strip()
    if len(short) > 80:
        short = short[:77].rstrip() + "..."
    return f"{CATEGORIES.get(category, 'Feedback')}: {short} [{report_id[:8]}]"


def _quoted(text: str) -> list[str]:
    """``text`` as a Markdown quote: the reporter's words, never read as the bot's fields."""
    lines = ir.redact(text).strip().splitlines() or [""]
    # A quoted line cannot start a field (``**Name:** value``) or a fence for a parser of the body.
    return ["> " + line.replace("```", "'''") for line in lines[:200]]


def issue_body(
    *,
    report_id: str,
    category: str,
    created_at: str | None,
    facts: ir.ReportFacts,
    link: str | None,
    attachments: dict,
    text: dict | None,
    model: dict | None = None,
    shared: bool = False,
) -> str:
    """The forge issue's body. ``text`` (``{notes, expected, steps}``) is the reporter's own words,
    given only when they may go to this tracker (a private repository); None keeps them home.
    ``model`` is the stored report's: only how many it refers to is said, and its names are taken out
    of ``text``. ``shared``: a copy of one is shared at this moment."""
    counts = [
        f"- Models referred to: {rm.model_count(model)}",
        *([f"- {SHARED_WORDS}"] if shared else []),
        f"- Images: {int(attachments.get('images', 0))}",
        (
            f"- Recorded trace: {int(attachments.get('trace_events', 0))} event(s)"
            if attachments.get("trace")
            else "- Recorded trace: no"
        ),
        f"- Screen recording: {'attached' if attachments.get('video') else 'no'}",
    ]
    extra = [f"**Feedback category:** {category}", ""]
    footer = (
        f"_Opened from the viewer's Feedback panel. {KEPT_WORDS} on the instance behind the link above "
        "(studio sign-in required)"
        + (", and so is everything the reporter wrote beyond the title._" if text is None else "._")
    )
    body = ir.report_issue_body(report_id=report_id, created_at=created_at, facts=facts, link=link, footer=footer)
    head, sep, rest = body.partition("**Captured on the instance**")
    body = head + "\n".join(extra) + "\n" + sep + rest.replace("\n\n---", "\n" + "\n".join(counts) + "\n\n---", 1)
    if text:
        written = []
        private = rm.private_words(model)
        for key, heading in (("notes", "Notes"), ("expected", "Expected"), ("steps", "Steps")):
            value = rm.hide_models(text.get(key), private, limit=ir.TEXT_MAX).strip()
            if value:
                written += ["", f"### {heading} (written by the reporter)", *_quoted(value)]
        if written:
            body += "\n" + "\n".join(written)
    return body


#: An address that can stand in a Markdown link as it is.
_LINKABLE = re.compile(r"https?://[^\s()<>\[\]]{1,2000}")


def with_logs(body: str, name: str, *, console: bool, trace: bool, release: str | None = None, link: str = "") -> str:
    """The issue's ``body`` once the zip ``name`` with the console lines and/or the trace is attached to it, or is
    on the draft ``release`` (its name) at ``link``. One that names the zip already stays as it is."""
    if name in body:
        return body
    parts = [words for there, words in ((trace, "recorded trace"), (console, "console lines")) if there]
    what = f"The {' and the '.join(parts)} {'is' if parts == ['recorded trace'] else 'are'}"
    clean = "redacted and without the names of the models the report refers to"
    if release is None:
        attached = f"{what} attached to this issue as `{name}`, {clean}."
    else:
        file = f"[`{name}`]({link})" if _LINKABLE.fullmatch(link) else f"`{name}`"
        attached = (
            f'{what} in {file} on the draft release "{release}", {clean}. Only people with write access to this '
            "repository can open it."
        )
    if KEPT_WORDS not in body:  # somebody changed it
        return f"{body}\n\n_{attached}_"
    return body.replace(KEPT_WORDS, f"{attached} The images, any screen recording and the open models are kept", 1)


# ── Status, read back from the forge ─────────────────────────────────────────────────────────────

#: Friendly words for the labels the triage tooling (or a person) writes, by label.
LABEL_WORDS: dict[str, str] = {
    "triage:fix": "Triaged: to be fixed",
    "triage:not-ours": "Triaged: not a defect of ours",
    "triage:not_ours": "Triaged: not a defect of ours",
    "triage:recheck": "Fixed, waiting for a recheck",
    "triage:duplicate": "Duplicate of another issue",
    "status:in-progress": "Being worked on",
    "status:fix-in-release": "Fix expected in a release",
    "status:released": "Fix released",
}
_RELEASE = re.compile(r"^release:([A-Za-z0-9_.+-]{1,80})$")


def releases(labels: list[str]) -> list[str]:
    """The ``release:<package>-<version>`` labels' values, e.g. ``plugins-1.4.0``."""
    return [m[1] for x in labels if (m := _RELEASE.match(x or ""))]


def issue_status(state: str | None, state_reason: str | None, labels: list[str]) -> dict:
    """``{code, label, release, tags}``: how an issue reads to the reporter.

    ``code``: open, triaged, not_ours, duplicate, in_progress, fix_in_release, recheck, released,
    fixed, closed."""
    labels = [x for x in labels or [] if isinstance(x, str)]
    rel = releases(labels)
    tags = [LABEL_WORDS[x] for x in labels if x in LABEL_WORDS]
    has = set(labels)
    in_release = f" ({', '.join(rel)})" if rel else ""
    if state == "closed":
        if state_reason == "not_planned" or "triage:duplicate" in has:
            code, label = ("duplicate", "Closed as a duplicate") if "triage:duplicate" in has else ("closed", "Closed")
        elif "status:released" in has:
            code, label = "released", f"Fixed and released{in_release}"
        elif "status:fix-in-release" in has:
            code, label = "fix_in_release", f"Fixed; expected in a release{in_release}"
        else:
            code, label = "fixed", "Fixed"
    elif "status:released" in has:
        code, label = "released", f"Fix released{in_release}"
    elif "status:fix-in-release" in has:
        code, label = "fix_in_release", f"Fix expected in release{in_release}"
    elif "status:in-progress" in has:
        code, label = "in_progress", "Being worked on"
    elif "triage:recheck" in has:
        code, label = "recheck", "Fixed, waiting for a recheck"
    elif "triage:duplicate" in has:
        code, label = "duplicate", "Duplicate of another issue"
    elif "triage:not-ours" in has or "triage:not_ours" in has:
        code, label = "not_ours", "Triaged: not a defect of ours"
    elif "triage:fix" in has:
        code, label = "triaged", "Triaged: to be fixed"
    else:
        code, label = "open", "Open, not triaged yet"
    return {"code": code, "label": label, "release": rel, "tags": tags}


#: How a stored item reads before (or without) a forge issue, by its ``post_status``.
POST_STATUS_WORDS: dict[str, tuple[str, str]] = {
    "pending": ("sending", "Being sent to the issue tracker"),
    "skipped": ("stored", "Stored here; no issue tracker was configured"),
    "failed": ("stored", "Stored here; sending to the issue tracker failed"),
    "posted": ("open", "Sent to the issue tracker"),
}


def crash_title(target_format: str | None, key: str | None) -> str:
    """An automatic failure report's line in the log: the conversion and the file's own name."""
    name = (key or "").rsplit("/", 1)[-1][:120]
    what = f"Conversion to {target_format} failed" if target_format else "A job failed"
    return f"{what}: {name}" if name else what


__all__ = [
    "CATEGORIES",
    "ENABLED_SETTING",
    "ValidFeedback",
    "content_type",
    "crash_title",
    "issue_body",
    "issue_labels",
    "issue_status",
    "issue_title",
    "releases",
    "validate_feedback",
    "validate_trace",
    "with_logs",
]
