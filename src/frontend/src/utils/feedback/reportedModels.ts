// What an admin reads of the models a report refers to, and whether each can be opened. Pure.

import type {ReportShare, SharedFile} from "@/services/api/feedback";
import type {ReportedModel} from "@/services/api/issueReports";

import {modelName} from "./modelChoice";
import {endedForAdmin} from "./shareWords";

export const canOpen = (m: ReportedModel) => m.state === "ok" || m.state === "changed";

const REFUSED: Readonly<Record<string, string>> = {
    personal: "it is in the reporter's personal files, which admins can't open",
    project: "it is in a project you aren't a member of",
    scope: "it is in a place you can't open",
    local: "it was opened from the reporter's own computer",
    not_stored: "it is not a stored file",
    unverified: "the reporter's viewer named it, but the server could not confirm it",
    storage: "storage did not answer",
};

/** The state of one model, as the end of "name: …". */
export function stateInWords(m: ReportedModel): string {
    if (m.state === "ok") return m.unverified ? "can be opened; its version at the time of the report is not known" : "can be opened";
    if (m.state === "changed") return "can be opened, but was changed after the reporter opened it";
    if (m.state === "gone") return "can't be opened: it was deleted or moved";
    return `can't be opened: ${REFUSED[m.reason ?? ""] ?? "it was refused"}`;
}

/** The copy its reporter shares of `m`, while it can be read; null when there is none. */
export const copyOf = (m: ReportedModel, share: Pick<ReportShare, "shared" | "files"> | null): SharedFile | null =>
    (share?.shared && share.files.find((f) => f.model === m.index && f.state === "shared" && f.opens !== null)) || null;

/** That there were copies and their sharing is over, as a sentence; null while it goes on, or without any. */
export const copiesOver = (share: (Pick<ReportShare, "shared" | "files"> & Partial<ReportShare>) | null): string | null =>
    share && !share.shared && share.files.some((f) => f.state === "shared") ? endedForAdmin(share) : null;

const viewable = (copy: SharedFile | null) => copy !== null && copy.opens !== "download";

/** What "Open as reported" opens for `m`: the original while it is known to be the file the reporter saw, else
 *  the copy, else the original as it is now; null: nothing. */
export function sourceOf(m: ReportedModel, copy: SharedFile | null): "original" | "copy" | null {
    if (m.state === "ok" && !m.unverified) return "original";
    if (viewable(copy)) return "copy";
    return canOpen(m) ? "original" : null;
}

/** Which of the two "Open as reported" will open, where there is a copy; `opened`: which it did open. */
export function copyInWords(m: ReportedModel, copy: SharedFile, opened = false): string {
    if (!viewable(copy)) return canOpen(m) ? "A shared copy is there to download." : "The viewer can't show the shared copy: download it.";
    const note = copy.opens === "glb" ? " It shows as converted geometry, without results." : "";
    if (sourceOf(m, copy) === "original") return `${opened ? "The original is opened" : "Open as reported opens the original"}: it is unchanged. A shared copy is there too.`;
    if (canOpen(m)) return `${opened ? "The shared copy is opened: it is" : "Open as reported opens the shared copy:"} the file as it was when the report was sent.${note}`;
    return `${opened ? "The shared copy is opened instead." : "Open as reported opens the shared copy."}${note}`;
}

/** Why none of `models` can be opened, or null when one can. */
export function whyNoneOpens(models: readonly ReportedModel[], share: (Pick<ReportShare, "shared" | "files"> & Partial<ReportShare>) | null = null): string | null {
    if (models.some((m) => sourceOf(m, copyOf(m, share)))) return null;
    const over = copiesOver(share);
    if (over) return over;
    if (!models.length) return "The report refers to no file.";
    return models.length === 1 ? `${modelName(models[0])} ${stateInWords(models[0])}.` : "None of its models can be opened.";
}

export const ENGINE_WORDS: Readonly<Record<string, string>> = {webgpu: "WebGPU", "three.js": "standard"};

/** What to know when the two engines differ, or null. */
export function engineNote(reporter: unknown, here: string | undefined): string | null {
    const theirs = typeof reporter === "string" ? ENGINE_WORDS[reporter] : undefined;
    if (!theirs || !here || reporter === here) return null;
    return `The reporter used the ${theirs} engine; this is the ${ENGINE_WORDS[here]} one, so it can look different.`;
}
