// A shell's starter cells, kept out of animated sequences.
//
// A shell may seed every new procedural model with a start-from document (`BuilderDefaults.
// newModelDoc`, state/cellbuilder/builderDefaults.ts): an engine's "<engine>:new" template, which
// can hold a starter space (a box in a structure) the user never placed. It is in the model from
// its first revision, so a recording took it in every state and its replay showed it from the
// first step on: a box that was never the user's work.
//
// A STARTER here is a space the seed's own document has -- the same name, position, size and
// structure -- that nothing in the model names (no equipment, opening or other row refers to it
// by name): once the user builds on it or edits it, it is theirs and stays. The seed carries no
// marker of its own, so the comparison is with the seed itself, asked of the shell once per
// recording and replay (`newModelSeed`: a lookup, not a model made).
//
// A recording leaves starters out of the model channel when it stops (./sequences.ts), and the
// model channel leaves them out of whatever it puts back (./builderChannels.ts), so a sequence
// saved before this replays without them too.
//
// No React, no three.js, no store imports.

import type {ProceduralDoc} from "@/services/viewerApi";

type Row = Record<string, unknown>;

/** What identifies a starter space: the seed's row, by these fields. */
const KEY_FIELDS = ["NAME", "X", "Y", "Z", "DX", "DY", "DZ", "STRUCTURE_NAME"] as const;

export type StarterSpace = Readonly<Record<(typeof KEY_FIELDS)[number], unknown>>;

/** The starter spaces of a shell's seed document (none: no seed, or one with no spaces). */
export function starterSpacesOf(seed: ProceduralDoc | null | undefined): StarterSpace[] {
    const spaces = (seed as {spaces?: unknown} | null | undefined)?.spaces;
    if (!Array.isArray(spaces)) return [];
    return spaces
        .filter((s): s is Row => !!s && typeof s === "object" && typeof (s as Row).NAME === "string")
        .map((s) => Object.fromEntries(KEY_FIELDS.map((k) => [k, s[k] ?? null])) as StarterSpace);
}

const same = (a: unknown, b: unknown): boolean =>
    typeof a === "number" || typeof b === "number" ? Number(a) === Number(b) : (a ?? null) === (b ?? null);

/** Whether `space` is one of `starters`, as the seed made it. */
export function isStarterSpace(space: unknown, starters: readonly StarterSpace[]): boolean {
    if (!space || typeof space !== "object") return false;
    const row = space as Row;
    return starters.some((st) => KEY_FIELDS.every((k) => same(row[k], st[k])));
}

/** Whether anything in `doc` besides the space itself names `name` (a row placed in it, a door in
 *  its wall, ...): the user built on it. */
function referenced(doc: Row, name: string): boolean {
    for (const [key, list] of Object.entries(doc)) {
        if (!Array.isArray(list)) continue;
        for (const row of list) {
            if (!row || typeof row !== "object") continue;
            if (key === "spaces" && (row as Row).NAME === name) continue;
            for (const v of Object.values(row as Row)) if (v === name || (Array.isArray(v) && v.includes(name))) return true;
        }
    }
    return false;
}

/** `doc` without the starter spaces nothing builds on; `doc` itself when it has none. */
export function withoutStarterSpaces<T extends ProceduralDoc>(doc: T, starters: readonly StarterSpace[]): T {
    const spaces = (doc as {spaces?: unknown}).spaces;
    if (!starters.length || !Array.isArray(spaces)) return doc;
    const kept = spaces.filter((s) => !(isStarterSpace(s, starters) && !referenced(doc as unknown as Row, String((s as Row).NAME))));
    return kept.length === spaces.length ? doc : ({...doc, spaces: kept} as T);
}

// The starters of the seed the shell offers now: asked when a recording starts or a sequence is
// opened (./sequences.ts), read by the model channel when it captures or puts back a model.
let current: StarterSpace[] = [];

export function setSequenceStarterSpaces(starters: readonly StarterSpace[]): void {
    current = [...starters];
}

export const sequenceStarterSpaces = (): readonly StarterSpace[] => current;
