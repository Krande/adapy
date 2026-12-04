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

/** Lengths agree to this (scene units, relative to their size): a value written through a form or a
 *  unit conversion and read back is the same value. */
const TOLERANCE = 1e-6;

const same = (a: unknown, b: unknown): boolean => {
    if (typeof a === "number" || typeof b === "number" || (typeof a === "string" && typeof b === "string" && a.trim() !== "" && !Number.isNaN(Number(a)) && !Number.isNaN(Number(b)))) {
        const x = Number(a);
        const y = Number(b);
        return Number.isFinite(x) && Number.isFinite(y) && Math.abs(x - y) <= TOLERANCE * Math.max(1, Math.abs(x), Math.abs(y));
    }
    return (a ?? null) === (b ?? null);
};

/** Starters, each once (a seed and a template, or a sequence's own list, may name the same one). */
export function mergeStarterSpaces(starters: readonly StarterSpace[]): StarterSpace[] {
    const out: StarterSpace[] = [];
    for (const st of starters) {
        if (!st || typeof st !== "object" || typeof st.NAME !== "string") continue;
        if (!out.some((o) => KEY_FIELDS.every((k) => same(o[k], st[k])))) out.push(st);
    }
    return out;
}

/** Why the spaces of `doc` that look like a starter were kept (none: nothing kept that looks like
 *  one): for a one-time note in the console when a replay shows one. */
export function keptStarterReasons(doc: ProceduralDoc | null | undefined, starters: readonly StarterSpace[]): string[] {
    const spaces = (doc as {spaces?: unknown} | null | undefined)?.spaces;
    if (!Array.isArray(spaces)) return [];
    const reasons: string[] = [];
    for (const s of spaces as Row[]) {
        if (!s || typeof s !== "object") continue;
        const like = starters.find((st) => st.NAME === s.NAME && same(s.STRUCTURE_NAME, st.STRUCTURE_NAME));
        if (!like) continue;
        if (!KEY_FIELDS.every((k) => same(s[k], like[k]))) {
            const moved = KEY_FIELDS.filter((k) => !same(s[k], like[k])).map((k) => `${k} ${JSON.stringify(s[k])} (seed ${JSON.stringify(like[k])})`);
            reasons.push(`"${String(s.NAME)}" differs from the seed's: ${moved.join(", ")} -- kept as the user's`);
        } else if (referenced(doc as unknown as Row, String(s.NAME))) {
            reasons.push(`"${String(s.NAME)}" is built on (something in the model names it) -- kept as the user's`);
        }
    }
    return reasons;
}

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
    current = mergeStarterSpaces(starters);
}

/** A sequence's own `starterSpaces` from a file: the well-formed entries, or none. */
export function parseStarterSpaces(raw: unknown): StarterSpace[] | undefined {
    if (!Array.isArray(raw)) return undefined;
    const list = raw.filter((s): s is Row => !!s && typeof s === "object" && typeof (s as Row).NAME === "string").map((s) => Object.fromEntries(KEY_FIELDS.map((k) => [k, s[k] ?? null])) as StarterSpace);
    return list.length ? list : undefined;
}

export const sequenceStarterSpaces = (): readonly StarterSpace[] => current;
