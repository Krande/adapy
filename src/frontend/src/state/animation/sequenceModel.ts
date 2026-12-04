// The model a sequence shows while it replays (./builderChannels.ts, the builder-model channel).
//
// A sequence recorded on a STORED model names it (`SequenceModelRef`: its scope, id and revision),
// and the replay opens it: each referenced model is read from storage before the sequence plays
// (`resolveSequenceModels`, ./sequences.ts), and the recorded documents are shown under that
// model's own id and name. One that is gone, or that this viewer may not read, is said so, and the
// replay shows the recorded document under an id nothing is stored under (`SEQUENCE_MODEL_ID`), as a
// sequence recorded before the references (or on no stored model) always does.
//
// Either way it is the recording, not an editing session: the builder's `active` carries
// `replay: true` (or the placeholder id), and while it does the builder is read-only (the panel's
// tabs, the toolbar's commands) and the store refuses the edits, the undo / redo, the commit and the
// committed build (historySlice.ts, documentSlice.ts, jobsSlice.ts), saying why. No commit lands on
// the opened model: closing the sequence (Close) gives the user's own model, mode and panels back,
// and the model is edited by opening it again from storage.
//
// No React, no three.js, no store imports (the cell builder's slices import this).

/** The model id a sequence's model is shown under when it names no stored model it can open. */
export const SEQUENCE_MODEL_ID = "sequence:model";

/** A stored model a sequence was recorded on. */
export interface SequenceModelRef {
    /** The scope it is stored in (`project:<id>`, `user:me`, ...). */
    scope: string;
    modelId: string;
    /** Its name and revision when the recording saw it. */
    name?: string;
    revision?: number;
}

/** How a referenced model was found when the sequence was opened. */
export interface ResolvedSequenceModel {
    ref: SequenceModelRef;
    /** `loaded`: read from storage, shown under its own id. `gone`: deleted. `unreadable`: this viewer
     *  may not read it, or the server could not be asked. The last two replay as recorded, under the
     *  placeholder id. */
    status: "loaded" | "gone" | "unreadable";
    /** Its name and revision in storage now (when loaded). */
    name?: string;
    revision?: number;
}

/** Whether `active` (the builder's open model) is a sequence's replayed model. */
export const isSequenceModel = (active: {modelId: string; replay?: boolean} | null | undefined): boolean =>
    active?.modelId === SEQUENCE_MODEL_ID || active?.replay === true;

/** What a commit, an edit or a server job is refused with while a sequence replays. */
export const SEQUENCE_REPLAY_REFUSAL = "A sequence is replaying: the model shown is its recording. Close the sequence to edit and commit your own model.";

export const sequenceModelKey = (ref: Pick<SequenceModelRef, "scope" | "modelId">): string => `${ref.scope}|${ref.modelId}`;

// ── Leaving a replay from outside ────────────────────────────────────────────
//
// Closing the replayed model (the builder's Close, its panel's ✕) or clearing the scene (Remove
// all, a scope switch) ends the sequence too: everything it brought into the scene goes -- its
// camera and path, its timeline tracks, the transport bar when nothing else drives the clock.
// ./sequences.ts installs the closer; the builder's store and the scene's teardown call it.

export interface CloseReplayOptions {
    /** Give the user's own model back (Close). False when the scene is being emptied (Remove all):
     *  the replay goes, and the model the user had before it is not put back. Default true. */
    restoreModel?: boolean;
}

let replayCloser: ((opts: CloseReplayOptions) => void) | null = null;

export function setReplayCloser(closer: ((opts: CloseReplayOptions) => void) | null): void {
    replayCloser = closer;
}

/** End the sequence on the clock, if a closer is installed. Returns whether one was. */
export function closeReplay(opts: CloseReplayOptions = {}): boolean {
    if (!replayCloser) return false;
    replayCloser(opts);
    return true;
}

// The referenced models the sequence on the clock opened, by `sequenceModelKey`. Set by ./sequences.ts
// before the sequence plays, read by the model channel when it puts a step back.
let resolved = new Map<string, ResolvedSequenceModel>();

export function setResolvedSequenceModels(models: readonly ResolvedSequenceModel[]): void {
    resolved = new Map(models.map((m) => [sequenceModelKey(m.ref), m]));
}

/** The opened model a step's reference names, or null (not opened: shown under the placeholder). */
export function openedSequenceModel(ref: Pick<SequenceModelRef, "scope" | "modelId"> | null | undefined): ResolvedSequenceModel | null {
    if (!ref) return null;
    const m = resolved.get(sequenceModelKey(ref));
    return m && m.status === "loaded" ? m : null;
}

/** What to tell the user about the referenced models that could not be opened, or null. */
export function sequenceModelsNotice(models: readonly ResolvedSequenceModel[]): string | null {
    const missing = models.filter((m) => m.status !== "loaded");
    if (!missing.length) return null;
    const what = missing.map((m) => `"${m.ref.name ?? m.ref.modelId}" (${m.ref.scope}) ${m.status === "gone" ? "has been deleted" : "cannot be read here (no access, or the server did not answer)"}`);
    return `${what.join("; ")}: the replay shows ${missing.length === 1 ? "it" : "them"} as recorded.`;
}
