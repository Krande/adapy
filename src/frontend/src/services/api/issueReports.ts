// User-reported issues (Help > Report an issue) and the admin issue-report log (Admin > Reports).
// Server: ada.comms.rest.routes.issue_reports.

import { runtime } from "@/runtime/config";

import { authedFetch, jsonOrThrow, readDetail } from "./client";
import type { ReportShare } from "./feedback";

export interface TrailStep {
    label: string;
    source?: "viewer" | "builder" | "sequence";
    /** "undone": an undone action still on the redo stack when the report was made. */
    state?: "done" | "undone";
}

export interface ReportConsoleEntry {
    level?: "error" | "warn";
    message: string;
    at?: number;
}

export interface IssueReportBody {
    summary: string;
    what_happened: string;
    expected: string;
    steps: string;
    trail: TrailStep[];
    console_errors: ReportConsoleEntry[];
    env: Record<string, unknown>;
    model: Record<string, unknown> | null;
    /** base64 PNG (a data URL is accepted). */
    screenshot?: string;
    /** An animated sequence document's JSON text. */
    sequence?: string;
}

export interface IssueReportListRow {
    id: string;
    created_at: string;
    user_sub: string;
    user_name: string | null;
    summary: string;
    post_status: "pending" | "posted" | "skipped" | "failed";
    post_error: string | null;
    issue_number: number | null;
    issue_url: string | null;
    trail_len: number;
    console_len: number;
    assets: Record<string, {key: string; size: number; name?: string; duration?: number}>;
}

export interface IssueReport extends Omit<IssueReportListRow, "trail_len" | "console_len"> {
    user_email: string | null;
    what_happened: string;
    expected: string;
    steps: string;
    trail: TrailStep[];
    console_errors: ReportConsoleEntry[];
    env: Record<string, unknown>;
    model: Record<string, unknown> | null;
    /** null: nothing was to be attached. */
    tracker_logs?: TrackerLogs | null;
}

/** Whether the console lines and the trace were attached to the report's issue. */
export interface TrackerLogs {
    /** The reporter was told that they would be. */
    told?: boolean;
    state?: "sending" | "attached" | "not_attached";
    /** Why not. */
    reason?: string;
    /** The status the tracker refused it with. */
    http?: number;
    name?: string;
    /** The zip is on a draft release, and the issue links it. */
    on_release?: boolean;
    /** false: the zip is attached, but the issue's text does not say so. */
    issue_says?: boolean;
}

/** A model a report refers to, and whether this admin can open it now. */
export interface ReportedModel {
    /** Its place in the report's list: a shared copy names it (`SharedFile.model`). */
    index?: number;
    kind: "stored" | "local" | "other";
    path: string;
    state: "ok" | "changed" | "gone" | "refused";
    /** Why it was refused. */
    reason?: string;
    /** The scope as the routes take it; only when it may be read. */
    scope?: string;
    /** The server could not read its version when the report came in. */
    unverified?: boolean;
}

/** What is shared with a report, and every opening of it, newest first. */
export interface AdminReportShare extends ReportShare {
    openings: {id: string; file: string; user_sub: string; user_name: string | null; kind: "view" | "download"; at: string; last_at: string}[];
}

/** A report the server held back: the fields it lacks. */
export class ReportRefused extends Error {
    constructor(message: string, readonly missing: string[]) {
        super(message);
    }
}

export const SCREENSHOT_ASSET = "screenshot.png";
export const SEQUENCE_ASSET = "recording.sequence.json";
export const RECORD_ASSET = "report.json";

const base = () => runtime.apiBase();

export const issueReportsApi = {
    /** File a report; its id. */
    async file(body: IssueReportBody): Promise<{id: string; created_at: string}> {
        const r = await authedFetch(`${base()}/issue-reports`, {
            method: "POST",
            headers: {"Content-Type": "application/json"},
            body: JSON.stringify(body),
        });
        if (r.status === 422) {
            const data = (await r.json().catch(() => ({}))) as {detail?: string; missing?: string[]};
            throw new ReportRefused(data.detail ?? "the report is missing information", data.missing ?? []);
        }
        if (!r.ok) throw new Error(`report not sent: ${await readDetail(r)}`);
        return r.json();
    },

    async list(limit = 100): Promise<{reports: IssueReportListRow[]; public_url_configured: boolean}> {
        const r = await authedFetch(`${base()}/admin/issue-reports?limit=${limit}`);
        return jsonOrThrow(r, "issue reports");
    },

    async get(id: string): Promise<IssueReport> {
        const r = await authedFetch(`${base()}/admin/issue-reports/${encodeURIComponent(id)}`);
        return jsonOrThrow(r, "issue report");
    },

    /** The models it refers to, each with whether this admin can open it; none in an older report. */
    async models(id: string): Promise<{models: ReportedModel[]}> {
        const r = await authedFetch(`${base()}/admin/issue-reports/${encodeURIComponent(id)}/models`);
        return jsonOrThrow(r, "the report's models");
    },

    /** What its reporter shares with the admins; null when nothing was. */
    async share(id: string): Promise<AdminReportShare | null> {
        const r = await authedFetch(`${base()}/admin/issue-reports/${encodeURIComponent(id)}/share`);
        if (r.status === 404) return null;
        return jsonOrThrow(r, "what is shared with the report");
    },

    /** An attachment's bytes (screenshot, sequence, or the whole record). */
    async asset(id: string, name: string): Promise<Blob> {
        const r = await authedFetch(`${base()}/admin/issue-reports/${encodeURIComponent(id)}/assets/${encodeURIComponent(name)}`);
        if (!r.ok) throw new Error(`attachment not read: ${await readDetail(r)}`);
        return r.blob();
    },

    /** Post it to the issue tracker again. */
    async repost(id: string): Promise<{status: string; url?: string; error?: string}> {
        const r = await authedFetch(`${base()}/admin/issue-reports/${encodeURIComponent(id)}/post`, {method: "POST"});
        return jsonOrThrow(r, "posting the report");
    },
};
