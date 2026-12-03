// Edits of an animated sequence's steps (./animatedSequence.ts), as a timeline makes them: a step
// moved to another time, a step deleted. And what a list shows of a sequence: its length and how
// much it holds. Pure functions over the document.

import type {AnimatedSequenceDoc, SequenceStep} from "./animatedSequence";

export interface SequenceSummary {
    duration: number;
    /** Steps of every channel. */
    steps: number;
    cameraKeys: number;
    /** Steps per channel, by its label. */
    tracks: {id: string; label: string; steps: number}[];
}

export function sequenceSummary(doc: AnimatedSequenceDoc): SequenceSummary {
    const tracks = Object.entries(doc.channels).map(([id, c]) => ({id, label: c.label, steps: c.steps.length}));
    return {duration: doc.duration, steps: tracks.reduce((n, t) => n + t.steps, 0), cameraKeys: doc.camera?.keys.length ?? 0, tracks};
}

/** The sequence lengthened, if need be, to its last step. */
function fitDuration(doc: AnimatedSequenceDoc): AnimatedSequenceDoc {
    let end = doc.duration;
    for (const c of Object.values(doc.channels)) for (const s of c.steps) end = Math.max(end, s.t);
    return end === doc.duration ? doc : {...doc, duration: end};
}

/** `channel`'s steps moved (step index -> seconds, kept at 0 or later), in time order again. */
export function retimeSteps(doc: AnimatedSequenceDoc, channel: string, moves: ReadonlyMap<number, number>): AnimatedSequenceDoc {
    const track = doc.channels[channel];
    if (!track || !moves.size) return doc;
    const steps: SequenceStep[] = track.steps
        .map((s, i) => (moves.has(i) ? {...s, t: Math.max(0, moves.get(i)!)} : s))
        .sort((a, b) => a.t - b.t);
    return fitDuration({...doc, channels: {...doc.channels, [channel]: {...track, steps}}});
}

/** `channel`'s steps at `indices` taken out: the state before them holds until the next step. */
export function deleteSteps(doc: AnimatedSequenceDoc, channel: string, indices: readonly number[]): AnimatedSequenceDoc {
    const track = doc.channels[channel];
    if (!track || !indices.length) return doc;
    const drop = new Set(indices);
    const steps = track.steps.filter((_, i) => !drop.has(i));
    if (steps.length === track.steps.length) return doc;
    return {...doc, channels: {...doc.channels, [channel]: {...track, steps}}};
}
