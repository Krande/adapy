// The channels of an animated sequence (./animatedSequence.ts): each one a piece of the app's state
// that a sequence records over time and puts back when it plays -- the procedural model being
// built, its compiled result, the builder's view, the UI's mode. A channel says how its state is
// read (`capture`, a JSON-able value), when it may have changed (`subscribe`) and how a value is put
// back (`apply`). Core registers the builder's (./builderChannels.ts); a plugin registers its own
// through `ctx.timeline.addChannel`, so what a shell adds to the model is recorded at the layer it
// changes it, not by replaying clicks.
//
// Values are whole states, not edits: putting the value of the last step at or before a time back
// IS the state at that time, whatever was shown before, so a seek anywhere is deterministic.
//
// No React, no three.js.

export interface SequenceChannel<T = unknown> {
    /** Unique; the key in a saved sequence. */
    id: string;
    /** What it is, for a person (the timeline row). */
    label: string;
    /** Applied before channels of a higher order (the model before its view). Default 0. */
    order?: number;
    /** The state now, as a JSON-able value. */
    capture(): T;
    /** Called whenever the state may have changed; returns the unsubscribe function. */
    subscribe(onChange: () => void): () => void;
    /** Put `value` back. A promise for what takes a while (a result loaded); a sequence waits for it,
     *  with the clock held, before it goes on. */
    apply(value: T): void | Promise<void>;
    /** Whether two values are the same state; JSON equality when left out. */
    equals?(a: T, b: T): boolean;
    /** A short description of a step's value for its tooltip on the timeline. */
    describe?(value: T, previous: T | undefined): string;
    /** The stored files (blob keys in the recording's scope) a value shows: a saved sequence takes a
     *  copy of each beside it, so it plays the same wherever it is opened. */
    assets?(value: T): string[];
    /** The value with its files' keys renamed (`rename(key)`): where the copies were put. */
    withAssets?(value: T, rename: (key: string) => string): T;
    /** Tidy the recorded steps when the recording ends (a value only known later filled in). */
    finalize?(track: {initial: T; steps: {t: number; value: T; label?: string}[]}): {initial: T; steps: {t: number; value: T; label?: string}[]};
}

const channels = new Map<string, SequenceChannel & {owner: string}>();
const listeners = new Set<() => void>();

function changed(): void {
    for (const l of listeners) l();
}

/** Add (or replace) a channel. Returns the function that removes it. */
export function registerSequenceChannel<T>(channel: SequenceChannel<T>, owner = "core"): () => void {
    const held = {...(channel as SequenceChannel), owner};
    channels.set(channel.id, held);
    changed();
    return () => {
        if (channels.get(channel.id) !== held) return;
        channels.delete(channel.id);
        changed();
    };
}

/** Remove every channel `owner` registered (a plugin unloading). */
export function removeSequenceChannelsOf(owner: string): void {
    let any = false;
    for (const [id, c] of channels) {
        if (c.owner !== owner) continue;
        channels.delete(id);
        any = true;
    }
    if (any) changed();
}

/** The channels, in the order they are applied. */
export function listSequenceChannels(): SequenceChannel[] {
    return [...channels.values()].sort((a, b) => (a.order ?? 0) - (b.order ?? 0) || a.id.localeCompare(b.id));
}

export const sequenceChannel = (id: string): SequenceChannel | null => channels.get(id) ?? null;

export function subscribeSequenceChannels(listener: () => void): () => void {
    listeners.add(listener);
    return () => void listeners.delete(listener);
}

/** Whether two values of `channel` are the same state. */
export function sameValue(channel: Pick<SequenceChannel, "equals">, a: unknown, b: unknown): boolean {
    if (channel.equals) return channel.equals(a, b);
    if (a === b) return true;
    return JSON.stringify(a) === JSON.stringify(b);
}

let assetScope: string | null = null;

/** The scope the sequence on the clock keeps its stored files in (its results), or null for the
 *  current one: what a channel loads a value's files from. Set by the player. */
export const sequenceAssetScope = (): string | null => assetScope;
export function setSequenceAssetScope(scope: string | null): void {
    assetScope = scope;
}

/** Forget every channel (tests). */
export function resetSequenceChannels(): void {
    channels.clear();
    changed();
}
