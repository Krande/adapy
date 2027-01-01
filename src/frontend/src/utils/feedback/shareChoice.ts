// Which models of the draft are to be shared with the server's admins, and why one can't be. A tick is
// for one model and one report: whatever changes the list of models drops the ticks it touches, and
// nothing ever sets one but the box itself. Pure, but for the files from disk (`useSharedFiles`).

import {create} from "zustand";

import type {ShareConfig, ShareWish} from "@/services/api/feedback";
import {localSourceFile, useSourceMarks} from "@/utils/groups/localSources";
import {acceptedSourceExts, extOf} from "@/utils/scene/handlers/sourceExts";

import {useFeedbackDraft} from "./draftStore";
import {MODELS_MAX, modelName, referredModels, sameModel, type ModelChoice, type ModelRef} from "./modelChoice";
import {reasonInWords, sizeInWords} from "./shareWords";

/** Whether the form has a box at all: sharing is on, though there may be no room now. */
export const sharingOffered = (share: ShareConfig | undefined): share is ShareConfig => !!share && (share.enabled || share.reason === "full");

export const isTicked = (shared: readonly ModelRef[], ref: ModelRef) => shared.some((s) => sameModel(s, ref));

/** Tick or untick `ref`. The list stays as it is now from then on, as with any change of it: what is
 *  opened later is no part of what was agreed to, and a file from disk is still named after a reload. Such a
 *  file is the one open now: another may have been open under its name when the list was made. */
export function tick(choice: ModelChoice | null, open: readonly ModelRef[], shared: readonly ModelRef[], ref: ModelRef, on: boolean): {about: ModelChoice; shared: ModelRef[]} {
    const rest = shared.filter((s) => !sameModel(s, ref));
    const file = on && ref.kind === "local" ? localSourceFile(ref.path) : null;
    const now = file ? {...ref, claimed: {...ref.claimed, size: file.size}} : ref;
    const models = referredModels(choice, open).map((m) => (sameModel(m, ref) ? now : m));
    return {about: {models, out: choice?.out ?? [], leaveOut: false}, shared: on ? [...rest, now] : rest};
}

/** The ticks left after the list became `to`; `touched`: the models that were taken out, changed or put in. */
export function ticksLeft(shared: readonly ModelRef[], to: ModelChoice | null, touched: readonly ModelRef[]): readonly ModelRef[] {
    if (!to || to.leaveOut) return [];
    return shared.filter((s) => isTicked(to.models, s) && !isTicked(touched, s));
}

// ── The files from the user's computer ──────────────────────────────────────────────────────────

/** The files that are sent for the ticked models, by the model's name. Each is held exactly as long as its
 *  tick (`followTicks`), and never over a reload. */
export const useSharedFiles = create<{files: Readonly<Record<string, File>>}>()(() => ({files: {}}));

/** What is uploaded for `ref`, or would be if it were ticked now; null when it has to be picked (again). */
export const fileOf = (ref: ModelRef): File | null =>
    useSharedFiles.getState().files[ref.path] ?? (isTicked(useFeedbackDraft.getState().shared, ref) ? null : localSourceFile(ref.path));

/** `file`, picked for the ticked `ref`. */
export const keepFile = (ref: ModelRef, file: File) => useSharedFiles.setState((s) => ({files: {...s.files, [ref.path]: file}}));

/** Drop the files whose tick is gone, however it went, and take those of the ticks that have none: the one open
 *  under the name, if it is of the size that was ticked. What is opened later changes none of them. */
function followTicks(): void {
    const {files} = useSharedFiles.getState();
    const next: Record<string, File> = {};
    for (const ref of useFeedbackDraft.getState().shared) {
        if (ref.kind !== "local") continue;
        const open = localSourceFile(ref.path);
        const file = files[ref.path] ?? (open?.size === ref.claimed?.size ? open : null);
        if (file) next[ref.path] = file;
    }
    const [had, has] = [Object.keys(files), Object.keys(next)];
    if (had.length !== has.length || has.some((path) => files[path] !== next[path])) useSharedFiles.setState({files: next});
}
followTicks();
useFeedbackDraft.subscribe((s, prev) => {
    if (s.shared !== prev.shared) followTicks();
});
// (after a reload the file can be opened again rather than picked)
useSourceMarks.subscribe(followTicks);

// ── What can be shared ──────────────────────────────────────────────────────────────────────────

/** Why `ref` can't be shared, in words, or null. `sizeOf`: a model's size where it is known. */
export function whyNotShared(ref: ModelRef, shared: readonly ModelRef[], share: ShareConfig, sizeOf: (ref: ModelRef) => number | null): string | null {
    if (ref.kind === "other" || ref.kind === "builder") return reasonInWords("not_a_file");
    if (share.reason === "full") return reasonInWords("full");
    const ext = extOf(modelName(ref));
    if (!acceptedSourceExts().includes(ext)) return ext ? `The server doesn't take ${ext} files.` : reasonInWords("type");
    const others = shared.filter((s) => !sameModel(s, ref));
    if (share.max_files !== undefined && others.length >= share.max_files) return `At most ${share.max_files} ${share.max_files === 1 ? "file" : "files"} can be shared with one report.`;
    const [size, most] = [sizeOf(ref), share.max_bytes];
    if (size === null || most === undefined) return null;
    if (size > most) return `It is larger than the limit of ${sizeInWords(most)}.`;
    if (size + others.reduce((n, s) => n + (sizeOf(s) ?? 0), 0) > most) return `Together with the others it is over the limit of ${sizeInWords(most)} for one report.`;
    return null;
}

/** The sizes storage listed for files of the form, by `sizeKey`. */
export const useListedSizes = create<{sizes: Readonly<Record<string, number>>}>()(() => ({sizes: {}}));
export const sizeKey = (scope: string | undefined, path: string) => `${scope}|${path}`;

/** A model's size as far as it is known here. */
export function knownSize(ref: ModelRef): number | null {
    if (ref.kind === "local") return fileOf(ref)?.size ?? ref.claimed?.size ?? null;
    return useListedSizes.getState().sizes[sizeKey(ref.scope, ref.path)] ?? ref.claimed?.size ?? null;
}

export interface ShareState {
    /** Ticked, and will be sent. */
    going: readonly ModelRef[];
    /** Ticked, but picked on this page neither before nor since: nothing of it can be sent. */
    toPick: readonly ModelRef[];
    /** Ticked, and can't be shared any more. */
    refused: readonly {ref: ModelRef; why: string}[];
}

/** What the ticks come to, for the form's line and for Send. */
export function shareState(choice: ModelChoice | null, open: readonly ModelRef[], shared: readonly ModelRef[], share: ShareConfig | undefined, sizeOf = knownSize): ShareState {
    const out = {going: [] as ModelRef[], toPick: [] as ModelRef[], refused: [] as {ref: ModelRef; why: string}[]};
    for (const ref of referredModels(choice, open).slice(0, MODELS_MAX)) {
        if (!isTicked(shared, ref)) continue;
        const why = sharingOffered(share) ? whyNotShared(ref, shared, share, sizeOf) : reasonInWords("off");
        if (why) out.refused.push({ref, why});
        else if (ref.kind === "local" && !fileOf(ref)) out.toPick.push(ref);
        else out.going.push(ref);
    }
    return out;
}

/** `going` as the server takes it: by the place in `models`, the list as it is sent. */
export function shareWishes(models: readonly ModelRef[], going: readonly ModelRef[]): ShareWish[] {
    return models.flatMap((ref, model) => {
        if (!isTicked(going, ref)) return [];
        const file = ref.kind === "local" ? fileOf(ref) : null;
        return [{model, ...(file ? {size: file.size} : {})}];
    });
}
