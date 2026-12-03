// The model a sequence shows while it replays (./builderChannels.ts, the builder-model channel): put
// in the builder under an id nothing is stored under, so the builder draws and lists it like a model
// of the user's own. It is the recording, not a model: nothing about it goes to the server, and it
// takes no edits -- the next step the sequence shows would put its own state back over them, and
// closing the sequence gives the user's own model back. So while it is open the builder is read-only
// (the panel's tabs, the toolbar's commands) and the store refuses the edits and the commit
// (historySlice.ts, documentSlice.ts), saying why.
//
// No React, no three.js, no store imports (the cell builder's slices import this).

/** The model id a sequence's model is shown under: not a stored model, so nothing commits to it. */
export const SEQUENCE_MODEL_ID = "sequence:model";

/** Whether `active` (the builder's open model) is a sequence's replayed model. */
export const isSequenceModel = (active: {modelId: string} | null | undefined): boolean => active?.modelId === SEQUENCE_MODEL_ID;

/** What a commit, an edit or a server job is refused with while a sequence replays. */
export const SEQUENCE_REPLAY_REFUSAL = "A sequence is replaying: the model shown is its recording, not yours. Close the sequence to edit and commit your own model.";
