// The Feedback panel's server calls (ada.comms.rest.routes.feedback). The server holds the forge
// token and posts the issue; the browser only ever talks to this server.

import {runtime} from "@/runtime/config";

import {authedFetch, jsonOrThrow, readDetail} from "./client";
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
    model: Record<string, unknown> | null;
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

export const feedbackApi = {
    async config(): Promise<FeedbackConfig> {
        const r = await authedFetch(`${base()}/feedback/config`);
        if (!r.ok) return {enabled: false};
        return r.json();
    },

    async file(body: FeedbackBody): Promise<{id: string; created_at: string}> {
        const r = await authedFetch(`${base()}/feedback`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body),
        });
        if (r.status === 422) {
            const data = (await r.json().catch(() => ({}))) as {detail?: string; missing?: string[]};
            throw new ReportRefused(data.detail ?? "the feedback is missing information", data.missing ?? []);
        }
        if (!r.ok) throw new Error(`feedback not sent: ${await readDetail(r)}`);
        return r.json();
    },

    async log(everyone = false): Promise<FeedbackLog> {
        const r = await authedFetch(`${base()}/feedback/mine${everyone ? "?all=1" : ""}`);
        return jsonOrThrow(r, "your feedback");
    },

    /** An attachment of one's own item (or any, for an admin). */
    async asset(id: string, name: string): Promise<Blob> {
        const r = await authedFetch(`${base()}/feedback/${encodeURIComponent(id)}/assets/${encodeURIComponent(name)}`);
        if (!r.ok) throw new Error(`attachment not read: ${await readDetail(r)}`);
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
