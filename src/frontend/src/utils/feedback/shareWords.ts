// The words on copies shared with the server's admins, for the form, My feedback and the admin's page. Pure.

import type {ReportShare, ShareConfig, ShareSummary} from "@/services/api/feedback";
import {formatBytes} from "@/utils/format";

/** "2 GB", "1.5 MB". */
export const sizeInWords = (bytes: number): string => formatBytes(bytes, {compact: true}).replace(".0 ", " ");

export const dayInWords = (iso: string): string => new Date(iso).toLocaleDateString([], {dateStyle: "medium"});
export const timeInWords = (iso: string): string => new Date(iso).toLocaleString([], {dateStyle: "medium", timeStyle: "short"});

const REASONS: Readonly<Record<string, string>> = {
    off: "Sharing is switched off on this server.",
    not_found: "The server didn't find the file.",
    not_a_file: "It is not a file.",
    type: "The server doesn't take files of this type.",
    too_large: "It is larger than the limit.",
    full: "The server's storage for shared models is full.",
    too_many: "Too many files for one report.",
    storage_error: "The server could not store it.",
    timed_out: "It did not arrive in time.",
    ended: "The sharing was stopped.",
};

/** Why a file isn't shared, as a sentence. */
export const reasonInWords = (reason: string | null | undefined): string => REASONS[reason ?? ""] ?? "The server could not take it.";

/** The two sentences above the boxes, read before one is ticked. */
export function whoAndHowLong(share: ShareConfig): string {
    const days = share.kept_days;
    const kept = days ? `The copy is deleted ${days.after_closing} days after the issue is closed, after ${days.at_most} days at the latest, or when you stop sharing it in My feedback.` : "You can stop sharing it at any time in My feedback.";
    return `The administrators of this server can open and download a model you share. ${kept}`;
}

const models = (n: number) => (n === 1 ? "Model" : `${n} models`);

/** "opened 2 times, last on ..." */
export const openedInWords = (o: ShareSummary["opened"]): string =>
    !o.count ? "not opened yet" : `opened ${o.count === 1 ? "once" : `${o.count} times`}${o.last_at ? `, last on ${timeInWords(o.last_at)}` : ""}`;

/** A sharing with its files, where the server sent them along: once it is over, only they tell how many there were. */
type MaybeWithFiles = Partial<Pick<ReportShare, "files">>;
/** How many models were shared, or null when that isn't known. */
const sharedOnce = (s: MaybeWithFiles | null): number | null => s?.files?.filter((f) => f.state === "shared").length ?? null;

/** How a sharing stands, or how and when it ended. `mine`: said to the reporter. */
export function sharingInWords(s: ShareSummary & MaybeWithFiles, mine: boolean, now = Date.now()): string {
    if (s.shared) {
        const coming = s.files_waiting ? `${models(s.files_waiting)} not there yet` : "";
        if (!s.files_shared) return coming;
        return `${models(s.files_shared)} shared, ${openedInWords(s.opened)}${coming ? `; ${coming.replace("Model", "1 model")}` : ""}`;
    }
    const n = sharedOnce(s);
    const opened = !s.opened.count ? "" : n === null ? ` Copies were ${openedInWords(s.opened)}.` : ` ${n > 1 ? "They were" : "It was"} ${openedInWords(s.opened)}.`;
    const left = !s.ended_at || s.deleted ? "" : ` Nobody can open ${n === 1 ? "the copy any more; it is" : "the copies any more; they are"} still being deleted.`;
    if (s.ended_at) {
        const on = `on ${timeInWords(s.ended_at)}`;
        if (s.end_reason === "withdrawn") {
            const who = s.ended_by === "admin" ? "An administrator" : mine ? "You" : "The reporter";
            // (without a number: nothing that could be the wrong one)
            const what = n === null ? "" : n > 1 ? " the models" : " the model";
            return `${who} stopped sharing${what} ${on}.${opened}${left}`;
        }
        const why = s.end_reason === "issue_closed" ? "the issue was closed" : "its time was over";
        return `The sharing ended ${on}: ${why}.${opened}${left}`;
    }
    if (s.expires_at && Date.parse(s.expires_at) <= now) return `The sharing ended on ${timeInWords(s.expires_at)}: its time was over.${opened}`;
    return "No model could be shared.";
}

/** What an admin is told when a copy is no longer there. */
export function endedForAdmin(s: (Partial<Pick<ShareSummary, "ended_by" | "end_reason">> & MaybeWithFiles) | null): string {
    const what = (sharedOnce(s) ?? 1) > 1 ? "these models" : "this model";
    if (s?.end_reason === "issue_closed" || s?.end_reason === "expired") return `The sharing of ${what} has ended.`;
    if (s?.ended_by === "admin") return `An administrator has stopped sharing ${what}.`;
    return `The reporter has stopped sharing ${what}.`;
}

/** Before it is stopped: what goes, and what doesn't. */
export const stopQuestion = (files: number): {title: string; body: string[]} => ({
    title: `Stop sharing the ${files > 1 ? "models" : "model"}?`,
    body: [
        `The ${files > 1 ? "copies are" : "copy is"} deleted at once, also while the issue is open.`,
        "What somebody has already downloaded can't be called back.",
        "The report stays.",
    ],
});
