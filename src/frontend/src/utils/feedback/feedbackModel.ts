// The Feedback panel's rules, pure (no React, no stores): the categories, what a draft must carry
// before it can be sent (a bug: the report's own rule, `../issueReport/reportGate`), how a status
// reads, the attachment limits, and the scrubbing every captured console line goes through before
// it leaves the browser (the server scrubs again: `ada.comms.rest.issue_report.redact`).

import type {FeedbackCategory, FeedbackLimits, StatusCode} from "@/services/api/feedback";

import {missingReportFields, SUMMARY_MIN, type ReportField} from "../issueReport/reportGate";

export const CATEGORIES: readonly {id: FeedbackCategory; label: string; hint: string}[] = [
    {id: "bug", label: "Bug", hint: "Something is wrong: a crash, a wrong result, missing or broken geometry."},
    {id: "feature", label: "Feature request", hint: "Something you would like the studio to do."},
    {id: "question", label: "Question", hint: "How do I…? Is this expected?"},
    {id: "performance", label: "Performance", hint: "Slow loading, a stuttering view, a job that takes too long."},
    {id: "docs", label: "Docs / UX", hint: "Unclear wording, a confusing screen, missing documentation."},
];

export const NOTES_MIN = 10;

export interface FeedbackDraft {
    category: FeedbackCategory;
    summary: string;
    notes: string;
    expected: string;
    steps: string;
    /** Steps in the captured action trail that will be sent. */
    trailSteps: number;
    /** A recorded trace (or animated sequence) will be attached. */
    hasRecording: boolean;
}

/** What the draft still lacks, in the form's order. Empty: it may be sent. A bug follows the
 *  report's own rule (what happened, what was expected, how to get there -- written or recorded). */
export function missingFeedbackFields(d: FeedbackDraft): ReportField[] {
    if (d.category === "bug") {
        return missingReportFields({
            summary: d.summary,
            whatHappened: d.notes,
            expected: d.expected,
            steps: d.steps,
            trailSteps: d.trailSteps,
            hasSequence: d.hasRecording,
        });
    }
    const missing: ReportField[] = [];
    if (d.summary.trim().length < SUMMARY_MIN) missing.push("summary");
    if (d.notes.trim().length < NOTES_MIN) missing.push("what_happened");
    return missing;
}

export const FEEDBACK_FIELD_HINT: Readonly<Record<ReportField, string>> = {
    summary: `A short title (at least ${SUMMARY_MIN} characters).`,
    what_happened: "Say what you saw, or what you would like (a sentence or two).",
    expected: "Say what you expected instead.",
    steps: "Write the steps that lead to it, or press Record and do them again.",
};

export type StatusTone = "good" | "info" | "warn" | "bad" | "muted";

/** How a status is coloured. */
export const STATUS_TONE: Readonly<Record<StatusCode, StatusTone>> = {
    sending: "muted",
    stored: "muted",
    open: "info",
    triaged: "info",
    not_ours: "muted",
    duplicate: "muted",
    in_progress: "warn",
    fix_in_release: "good",
    recheck: "good",
    released: "good",
    fixed: "good",
    closed: "muted",
};

/** Opaque, so the text keeps its contrast whatever the card under it is. */
export const TONE_CLASS: Readonly<Record<StatusTone, string>> = {
    good: "bg-emerald-900 text-emerald-100",
    info: "bg-sky-900 text-sky-100",
    warn: "bg-amber-900 text-amber-100",
    bad: "bg-red-900 text-red-100",
    muted: "bg-gray-700 text-gray-200",
};

/** The status without the releases the server repeats in it ("... (viewer-1.2.0)"): they have a place of their own. */
export function statusWords(status: {label: string; release: readonly string[]}): string {
    const tail = ` (${status.release.join(", ")})`;
    return status.release.length && status.label.endsWith(tail) ? status.label.slice(0, -tail.length) : status.label;
}

/** Whether the written steps of a bug are needed: nothing else shows how to get there. */
export function stepsNeeded(d: {category: FeedbackCategory; includeTrail: boolean; trailSteps: number; hasRecording: boolean}): boolean {
    return d.category === "bug" && !(d.includeTrail && d.trailSteps > 0) && !d.hasRecording;
}

/** Decoded size of a base64 data URL (or bare base64), without decoding it. */
export function base64Bytes(value: string): number {
    const raw = value.startsWith("data:") ? value.slice(value.indexOf(",") + 1) : value;
    const pad = raw.endsWith("==") ? 2 : raw.endsWith("=") ? 1 : 0;
    return Math.max(0, Math.floor((raw.length * 3) / 4) - pad);
}

export const DEFAULT_LIMITS: FeedbackLimits = {
    images: 4,
    image_bytes: 8 * 1024 * 1024,
    trace_bytes: 4 * 1024 * 1024,
    video_bytes: 20 * 1024 * 1024,
    attachments_bytes: 40 * 1024 * 1024,
    per_hour: 10,
};

const IMAGE_TYPES = ["image/png", "image/jpeg", "image/webp"];

/** Why an image file cannot be attached, or null when it can. */
export function imageProblem(file: {type: string; size: number}, count: number, limits: FeedbackLimits = DEFAULT_LIMITS): string | null {
    if (!IMAGE_TYPES.includes(file.type)) return "Attach a PNG, JPEG or WebP image.";
    if (file.size > limits.image_bytes) return `An image may be at most ${mb(limits.image_bytes)}.`;
    if (count >= limits.images) return `At most ${limits.images} images.`;
    return null;
}

/** Why the attachments together cannot be sent, or null. */
export function attachmentsProblem(sizes: {images: number[]; trace: number; video: number}, limits: FeedbackLimits = DEFAULT_LIMITS): string | null {
    if (sizes.images.length > limits.images) return `At most ${limits.images} images: remove ${sizes.images.length - limits.images}.`;
    if (sizes.trace > limits.trace_bytes) return `The recording's trace is over ${mb(limits.trace_bytes)}: record a shorter one.`;
    if (sizes.video > limits.video_bytes) return `The screen recording is over ${mb(limits.video_bytes)}.`;
    const total = sizes.images.reduce((a, b) => a + b, 0) + sizes.trace + sizes.video;
    if (total > limits.attachments_bytes) return `The attachments are over ${mb(limits.attachments_bytes)} together.`;
    return null;
}

export function mb(bytes: number): string {
    return `${Math.round((bytes / (1024 * 1024)) * 10) / 10} MB`;
}

// ── Scrubbing ───────────────────────────────────────────────────────────────────────────────────

// In step with `_SECRET_PAIRS` and `_PASSWORDS` (ada.comms.rest.issue_report). A scheme and what follows it are one
// value; a password may have spaces, so it is the rest of the line, but for a query string.
const SECRET_PAIRS =
    /\b(x-amz-[a-z-]{1,60}|signature|token|access[_-]?token|api[_-]?key|secret|credential)=(?:digest[ \t][^\r\n]*|(?:(?:bearer|basic|negotiate|ntlm|token|apikey)[ \t]+)?[^\s&'"<>]+)/gi;
const PASSWORDS = /\b(password)=(?:(?:<redacted>|[^\s&'"<>]+)(?=&[\w.%[\]-]+=)|(?:<redacted>|[^\s&'"<>])[^\r\n]*)/gi;
const BEARER = /\bbearer\s+[a-z0-9._~+/=-]{8,}/gi;
const URL_QUERY = /\b(https?:\/\/[^\s'"<>?#]+)\?[^\s'"<>)]*/gi;
const URL_USERINFO = /\b(https?:\/\/)[^\s/@'"<>]+@/gi;

/** `text` without URL query strings (where presigned links carry their signature), credentials in a
 *  URL's user part, bearer tokens or `token=`-style pairs. */
export function scrubText(text: string, max = 2000): string {
    return text
        .slice(0, 20_000)
        .replace(URL_QUERY, "$1?<redacted>")
        .replace(URL_USERINFO, "$1<redacted>@")
        .replace(SECRET_PAIRS, "$1=<redacted>")
        .replace(PASSWORDS, "$1=<redacted>")
        .replace(BEARER, "Bearer <redacted>")
        .slice(0, max);
}
