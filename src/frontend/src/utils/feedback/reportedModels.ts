// What an admin reads of the models a report refers to, and whether each can be opened. Pure.

import type {ReportedModel} from "@/services/api/issueReports";

import {modelName} from "./modelChoice";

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

/** Why none of `models` can be opened, or null when one can. */
export function whyNoneOpens(models: readonly ReportedModel[]): string | null {
    if (models.some(canOpen)) return null;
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
