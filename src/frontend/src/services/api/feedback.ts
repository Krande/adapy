// The Feedback panel's server calls (ada.comms.rest.routes.feedback). The server holds the forge
// token and posts the issue; the browser only ever talks to this server.

import {runtime} from "@/runtime/config";

import {ApiError, authedFetch, detailText, jsonOrThrow, readDetail} from "./client";
import {ReportRefused, type ReportConsoleEntry, type TrailStep} from "./issueReports";

export type FeedbackCategory = "bug" | "feature" | "question" | "performance" | "docs";

export interface FeedbackLimits {
    images: number;
    image_bytes: number;
    trace_bytes: number;
    video_bytes: number;
    attachments_bytes: number;
    per_hour: number;
}

/** `enabled` false: the button is hidden (the admin switch is off, or no issue tracker is set up). */
export interface FeedbackConfig {
    enabled: boolean;
    categories?: {id: FeedbackCategory; label: string}[];
    /** The notes go to the tracker too (a private repository); the title always does. */
    notes_to_tracker?: boolean;
    limits?: FeedbackLimits;
}

export interface FeedbackModelRef {
    kind: "stored" | "local" | "other";
    path: string;
    scope?: string;
    claimed?: {size?: number; last_modified?: string};
}

export interface FeedbackBody {
    category: FeedbackCategory;
    summary: string;
    /** The notes. */
    what_happened: string;
    expected: string;
    steps: string;
    trail: TrailStep[];
    console_errors: ReportConsoleEntry[];
    env: Record<string, unknown>;
    /** The procedural model in the builder: `{builder}`. */
    model: Record<string, unknown> | null;
    /** The models it refers to: references, never their bytes. */
    models?: FeedbackModelRef[];
    /** How the view looked (`utils/feedback/reportView.ts`). */
    view?: object;
    /** base64 (data URLs accepted): PNG, JPEG or WebP. */
    images: string[];
    /** The recorded trace's JSON text (`ada.viewer/feedback-trace@1`). */
    trace?: string;
    /** base64 WebM / MP4. */
    video?: string;
}

export type StatusCode =
    | "sending"
    | "stored"
    | "open"
    | "triaged"
    | "not_ours"
    | "duplicate"
    | "in_progress"
    | "fix_in_release"
    | "recheck"
    | "released"
    | "fixed"
    | "closed";

export interface FeedbackStatus {
    code: StatusCode;
    label: string;
    release: string[];
    tags: string[];
}

export interface FeedbackLogItem {
    kind: "feedback" | "crash";
    id: string;
    at: string | null;
    title: string;
    category: FeedbackCategory | "crash";
    /** Set in an admin's everyone view. */
    user: string | null;
    post_status?: string;
    attachments?: string[];
    occurrences?: number;
    issue: {number: number; state: string; url: string | null; labels: string[]; status: FeedbackStatus} | null;
    status: FeedbackStatus;
}

export interface FeedbackLog {
    items: FeedbackLogItem[];
    all: boolean;
    configured: boolean;
}

export interface FeedbackAdminSettings {
    enabled: boolean;
    offered: boolean;
    notes_to_tracker: boolean;
    target: {kind: string; repo: string; ready: boolean};
    categories: FeedbackCategory[];
}

const base = () => runtime.apiBase();

/** What a server without the Feedback routes answers. */
const NO_ROUTE = [404, 405, 501];

async function refused(r: Response, what: string): Promise<ApiError> {
    return new ApiError(`${what}: ${r.status}`, r.status, detailText(await readDetail(r)));
}

export const feedbackApi = {
    /** Off only when the server says so, or has no such route; any other failure throws. */
    async config(): Promise<FeedbackConfig> {
        const r = await authedFetch(`${base()}/feedback/config`);
        if (NO_ROUTE.includes(r.status)) return {enabled: false};
        // A server of static files answers an unknown address with its page.
        if (r.ok && r.headers.get("Content-Type")?.includes("text/html")) return {enabled: false};
        return jsonOrThrow(r, "feedback settings");
    },

    async file(body: FeedbackBody): Promise<{id: string; created_at: string}> {
        const r = await authedFetch(`${base()}/feedback`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body),
        });
        if (r.status === 422) {
            const body = await readDetail(r);
            let missing: unknown;
            try {
                missing = (JSON.parse(body) as {missing?: unknown} | null)?.missing;
            } catch {
                // not JSON: no fields are named
            }
            throw new ReportRefused(detailText(body), Array.isArray(missing) ? missing.map(String) : []);
        }
        if (!r.ok) throw await refused(r, "feedback not sent");
        return r.json();
    },

    async log(everyone = false): Promise<FeedbackLog> {
        const r = await authedFetch(`${base()}/feedback/mine${everyone ? "?all=1" : ""}`);
        return jsonOrThrow(r, "your feedback");
    },

    /** An attachment of one's own item (or any, for an admin). */
    async asset(id: string, name: string): Promise<Blob> {
        const r = await authedFetch(`${base()}/feedback/${encodeURIComponent(id)}/assets/${encodeURIComponent(name)}`);
        if (!r.ok) throw await refused(r, "attachment not read");
        return r.blob();
    },

    async adminSettings(): Promise<FeedbackAdminSettings> {
        return jsonOrThrow(await authedFetch(`${base()}/admin/feedback/settings`), "feedback settings");
    },

    async adminSetEnabled(enabled: boolean): Promise<FeedbackAdminSettings> {
        const r = await authedFetch(`${base()}/admin/feedback/settings`, {
            method: "PUT",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({enabled}),
        });
        return jsonOrThrow(r, "feedback settings");
    },
};
