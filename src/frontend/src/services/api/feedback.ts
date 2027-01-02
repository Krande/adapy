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
    /** The console lines and the recorded trace are attached to the issue: the panel says so before sending. */
    logs_to_tracker?: boolean;
    limits?: FeedbackLimits;
    /** Whether copies of the models can be shared with the admins; absent on a server without it. */
    share?: ShareConfig;
}

// ── Sharing copies of a report's models with the admins (ada.comms.rest.routes.report_shares) ──

export interface ShareConfig {
    enabled: boolean;
    /** Why not: `off`, `full`, `no_database`, `feedback_off`. */
    reason?: string | null;
    /** The files of one report together. */
    max_bytes?: number;
    max_files?: number;
    /** How a file from disk is sent. */
    upload?: "direct" | "stream";
    /** How long a copy is kept: after the report's issue was closed, and after the report at the latest. */
    kept_days?: {after_closing: number; at_most: number};
}

/** One wanted copy: `model` is the index in the body's `models`; `size` is a local file's. */
export interface ShareWish {
    model: number;
    size?: number;
}

export type ShareFileState = "copying" | "uploading" | "shared" | "failed";

/** What became of one wanted copy when the report was sent. */
export interface ShareAnswer {
    model: number | null;
    id: string | null;
    state: ShareFileState;
    reason: string | null;
    upload: {via: "direct" | "stream"; method: string; url: string; expires_in: number; complete?: string} | null;
}

export interface SharedFile {
    id: string;
    model: number;
    name: string;
    size: number | null;
    state: ShareFileState;
    reason: string | null;
    /** `viewer`: as any model; `glb`: only what a conversion to GLB shows; `download`: not in the viewer;
     *  null: it is not there. */
    opens: "viewer" | "glb" | "download" | null;
}

export interface ShareSummary {
    /** It goes on, with a file that is there or on its way. */
    shared: boolean;
    files_shared: number;
    files_waiting: number;
    expires_at: string | null;
    ended_at: string | null;
    ended_by: "reporter" | "admin" | null;
    end_reason: "withdrawn" | "issue_closed" | "expired" | null;
    deleted: boolean;
    /** By others than the reporter. */
    opened: {count: number; last_at: string | null};
}

export interface ReportShare extends ShareSummary {
    files: SharedFile[];
}

/** What reads an opened copy, for 12 hours. */
export interface OpenedCopy {
    scope: string;
    key: string;
    name: string;
    opens: "viewer" | "glb" | "download";
    expires_at: string;
}

export interface ShareSettings {
    enabled: boolean;
    max_bytes: number;
    total_bytes: number;
    used_bytes: number;
    /** The most `max_bytes` can be. */
    max_bytes_limit: number;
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
    /** The models to share with the admins, by their place in `models`. */
    share?: ShareWish[];
    /** The panel said that the console lines and the trace are attached to the issue. Without it they are not. */
    logs_to_tracker?: true;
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
    /** null: nothing was shared. */
    share?: ShareSummary | null;
    issue: {number: number; state: string; url: string | null; labels: string[]; status: FeedbackStatus} | null;
    status: FeedbackStatus;
}

export interface FeedbackLog {
    items: FeedbackLogItem[];
    all: boolean;
    configured: boolean;
}

/** `off`, `attached`, or why nothing is attached. */
export type LogsState = "off" | "attached" | "no_target" | "no_files" | "public" | "unknown";

export interface FeedbackAdminSettings {
    enabled: boolean;
    offered: boolean;
    notes_to_tracker: boolean;
    /** Attach the console lines and the trace to the issue. Absent on a server without it. */
    attach_logs?: boolean;
    /** What that does now (`utils/feedback/logsWords.ts`). */
    logs_state?: LogsState;
    target: {kind: string; repo: string; ready: boolean};
    categories: FeedbackCategory[];
}

const base = () => runtime.apiBase();
const shareUrl = (id: string) => `${base()}/feedback/${encodeURIComponent(id)}/share`;
/** Where a shared file is sent as a stream (PUT). */
export const shareFileUrl = (id: string, file: string) => `${shareUrl(id)}/files/${encodeURIComponent(file)}`;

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

    async file(body: FeedbackBody): Promise<{id: string; created_at: string; share?: ShareAnswer[]}> {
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

    async share(id: string): Promise<ReportShare> {
        return jsonOrThrow(await authedFetch(shareUrl(id)), "what is shared");
    },

    /** End it: the copies are deleted. For the reporter or an admin. */
    async endShare(id: string): Promise<ReportShare> {
        return jsonOrThrow(await authedFetch(shareUrl(id), {method: "DELETE"}), "stopping the sharing");
    },

    /** Open a copy. Each call is recorded: on a press only, never to look. */
    async openShared(id: string, file: string, kind: "view" | "download"): Promise<OpenedCopy> {
        const r = await authedFetch(`${shareFileUrl(id, file)}/open`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify({kind}),
        });
        return jsonOrThrow(r, "opening the shared copy");
    },

    /** The upload by link is done: the server takes the file in. */
    async completeShared(id: string, file: string): Promise<SharedFile> {
        return jsonOrThrow(await authedFetch(`${shareFileUrl(id, file)}/complete`, {method: "POST"}), "completing the upload");
    },

    async adminShareSettings(): Promise<ShareSettings> {
        return jsonOrThrow(await authedFetch(`${base()}/admin/feedback/share-settings`), "sharing settings");
    },

    async adminSetShare(change: Partial<Pick<ShareSettings, "enabled" | "max_bytes" | "total_bytes">>): Promise<ShareSettings> {
        const r = await authedFetch(`${base()}/admin/feedback/share-settings`, {
            method: "PUT",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(change),
        });
        return jsonOrThrow(r, "sharing settings");
    },

    async adminSettings(): Promise<FeedbackAdminSettings> {
        return jsonOrThrow(await authedFetch(`${base()}/admin/feedback/settings`), "feedback settings");
    },

    async adminSet(change: Partial<Pick<FeedbackAdminSettings, "enabled" | "attach_logs">>): Promise<FeedbackAdminSettings> {
        const r = await authedFetch(`${base()}/admin/feedback/settings`, {
            method: "PUT",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(change),
        });
        return jsonOrThrow(r, "feedback settings");
    },
};
