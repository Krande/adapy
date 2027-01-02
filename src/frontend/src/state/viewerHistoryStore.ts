import {create} from "zustand";

import {showNotice} from "@/state/noticeToast";

/**
 * Undo / redo for viewer operations -- hide, show, isolate, show all, and selection changes
 * (Ctrl+Z / Ctrl+Y).
 *
 * This module holds only the history itself and a few pure helpers, so it can be tested without
 * a scene. What an entry does to the scene lives in its own `undo` / `redo` closures, built by
 * `recordViewerAction` in utils/scene/viewerHistory.ts: one closure pair per USER ACTION (a box
 * selection of 500 objects is one entry, a tree "hide branch" is one entry), never one per store
 * mutation.
 *
 * Entries hold ids and set diffs, never geometry: hiding thousands of ranges costs one array of
 * those ids.
 *
 * A step that fails (a model that does not load again) is told to the user and is no step taken: its
 * entry stays where it was, to be tried again. When it fails the same way again it is left out, so that one
 * that can never succeed (its file is gone) does not keep the steps beyond it out of reach.
 */

export interface ViewerHistoryEntry {
    /** What the action was, for the hint shown on undo / redo, e.g. "Hide 12 objects". */
    readonly label: string;
    /** Put the scene back as it was before the action. May be async (a model loaded again). */
    readonly undo: () => void | Promise<void>;
    /** Do the action again, from the state `undo` left. May be async. */
    readonly redo: () => void | Promise<void>;
}

/** How many actions can be undone. The oldest falls off when a new one is recorded. */
export const VIEWER_HISTORY_LIMIT = 100;

interface ViewerHistoryState {
    past: readonly ViewerHistoryEntry[];
    future: readonly ViewerHistoryEntry[];
    /** True while an entry's undo / redo runs -- for an async one (a model loading again), until it
     *  settles. Actions it triggers do not record themselves, and no other undo / redo starts. */
    applying: boolean;
    /** The async undo / redo running now, or null. */
    pending: Promise<void> | null;
    /** The label of the last entry undone or redone, and which way -- for a brief hint. An async one
     *  is named once it is done, a failed one not at all. */
    lastApplied: {readonly direction: "undo" | "redo"; readonly label: string; readonly at: number} | null;
    /** The step added last, as its own object each time; null after a reset. `past` alone does not say it: a
     *  failed undo or redo changes that too. */
    lastRecorded: {readonly entry: ViewerHistoryEntry} | null;
    /** The undo or redo that failed last, as its own object each time; null after a reset. */
    lastFailed: {readonly direction: "undo" | "redo"; readonly label: string} | null;
    /** Add a new action. Ignored while applying; clears what could be redone. */
    record: (entry: ViewerHistoryEntry) => void;
    /** Undo the latest action; returns it, or null when there is nothing to undo, one is still
     *  being applied, or it failed at once. */
    undo: () => ViewerHistoryEntry | null;
    /** Redo the latest undone action; returns it, or null when there is nothing to redo, one is
     *  still being applied, or it failed at once. */
    redo: () => ViewerHistoryEntry | null;
    /** Forget everything: the scene the entries point at is gone or replaced. */
    reset: () => void;
}

const isPromise = (v: unknown): v is Promise<void> => !!v && typeof (v as Promise<void>).then === "function";

type Direction = "undo" | "redo";

/** A step that failed for a reason the user can do something about: `message` is a sentence that says it. */
export class StepProblem extends Error {}

/** How many of the problems of a step over several models are told in full. */
const PROBLEMS_TOLD = 2;

/** What the user can do about `e`: the sentence of each `StepProblem` in it, once, and only how many more there
 *  are beyond the first ones. Ends with a space unless there is none. */
function problemsText(e: unknown): string {
    const errors: unknown[] = e instanceof AggregateError ? e.errors : [e];
    const sentences = [...new Set(errors.filter((err) => err instanceof StepProblem).map((err) => err.message))];
    const more = sentences.length - PROBLEMS_TOLD;
    const told = sentences.slice(0, PROBLEMS_TOLD);
    if (more > 0) told.push(more === 1 ? "There is 1 more problem." : `There are ${more} more problems.`);
    return told.map((sentence) => `${sentence} `).join("");
}

/** What the user is told of a step that failed the first time. */
function failedText(direction: Direction, label: string, e: unknown): string {
    const why = problemsText(e);
    return `Could not ${direction}: ${label}. ${why}You can try ${direction === "undo" ? "Undo" : "Redo"} again.`;
}

/** What the user is told of a step that failed again and was left out; `more`: there are steps beyond it. */
function skippedText(direction: Direction, label: string, more: boolean): string {
    const next = direction === "undo" ? "Undo goes on with the earlier steps" : "Redo goes on with the later steps";
    return `Could not ${direction} again, so this step was skipped: ${label}. ${more ? next : `There is nothing more to ${direction}`}.`;
}

export const useViewerHistoryStore = create<ViewerHistoryState>()((set, get) => {
    /** Counts the resets: a step that began before one has no place in the history after it. */
    let resets = 0;
    /** The step that failed last, per direction, while no step has succeeded since. */
    const failedOnce: Partial<Record<Direction, ViewerHistoryEntry>> = {};
    const forgetFailures = () => {
        delete failedOnce.undo;
        delete failedOnce.redo;
    };
    const apply = (direction: Direction): ViewerHistoryEntry | null => {
        const s = get();
        if (s.applying) return null;
        const from = direction === "undo" ? s.past : s.future;
        const entry = from[from.length - 1];
        if (!entry) return null;
        const resetsBefore = resets;
        const forgotten = () => resets !== resetsBefore;
        /** What the store holds besides the stacks after the step succeeded. */
        const applied = (): Partial<ViewerHistoryState> => {
            if (forgotten()) return {};
            forgetFailures();
            return {lastApplied: {direction, label: entry.label, at: Date.now()}};
        };
        /** What the store holds after the step failed: the stacks as they were before it, without it when it
         *  had failed before. */
        const failed = (e: unknown): Partial<ViewerHistoryState> => {
            console.warn(`viewer history: ${direction} "${entry.label}" failed`, e);
            if (forgotten()) return {};
            const lastFailed = {direction, label: entry.label};
            if (failedOnce[direction] !== entry) {
                failedOnce[direction] = entry;
                showNotice(failedText(direction, entry.label, e), {stay: true});
                return {past: s.past, future: s.future, lastFailed};
            }
            delete failedOnce[direction];
            const rest = from.slice(0, -1);
            showNotice(skippedText(direction, entry.label, rest.length > 0), {stay: true});
            return direction === "undo" ? {past: rest, future: s.future, lastFailed} : {past: s.past, future: rest, lastFailed};
        };
        set({applying: true});
        let result: void | Promise<void> = undefined;
        try {
            result = direction === "undo" ? entry.undo() : entry.redo();
        } catch (e) {
            set({applying: false, ...failed(e)});
            return null;
        }
        // The stacks move at once, an async step included: what is on screen is the history.
        const moved = () => {
            const other = [...(direction === "undo" ? s.future : s.past), entry].slice(-VIEWER_HISTORY_LIMIT);
            return direction === "undo" ? {past: from.slice(0, -1), future: other} : {past: other, future: from.slice(0, -1)};
        };
        const stacks = forgotten() ? {} : moved();
        if (!isPromise(result)) {
            set({applying: false, ...stacks, ...applied()});
            return entry;
        }
        const pending = result.then(
            () => set({applying: false, pending: null, ...applied()}),
            (e: unknown) => set({applying: false, pending: null, ...failed(e)}),
        );
        set({pending, ...stacks});
        return entry;
    };
    return {
        past: [],
        future: [],
        applying: false,
        pending: null,
        lastApplied: null,
        lastRecorded: null,
        lastFailed: null,
        record: (entry) => {
            if (get().applying) return;
            set((s) => ({past: [...s.past, entry].slice(-VIEWER_HISTORY_LIMIT), future: [], lastRecorded: {entry}}));
        },
        undo: () => apply("undo"),
        redo: () => apply("redo"),
        reset: () => {
            resets += 1;
            forgetFailures();
            set({past: [], future: [], lastApplied: null, lastRecorded: null, lastFailed: null});
        },
    };
});

// ---------------------------------------------------------------------------------------------
// Pure helpers used to build entries.

/** What `before` -> `after` added and removed. */
export function diffSets(before: ReadonlySet<string>, after: ReadonlySet<string>): {added: string[]; removed: string[]} {
    const added: string[] = [];
    const removed: string[] = [];
    for (const id of after) if (!before.has(id)) added.push(id);
    for (const id of before) if (!after.has(id)) removed.push(id);
    return {added, removed};
}

/** Whether two selections (object -> range ids) hold the same ranges. */
export function sameSelection<K>(a: ReadonlyMap<K, ReadonlySet<string>>, b: ReadonlyMap<K, ReadonlySet<string>>): boolean {
    if (a === b) return true;
    const nonEmpty = (m: ReadonlyMap<K, ReadonlySet<string>>) => [...m].filter(([, ids]) => ids.size > 0);
    const ea = nonEmpty(a);
    const eb = nonEmpty(b);
    if (ea.length !== eb.length) return false;
    for (const [k, ids] of ea) {
        const other = b.get(k);
        if (!other || other.size !== ids.size) return false;
        for (const id of ids) if (!other.has(id)) return false;
    }
    return true;
}

export type ViewerActionKind =
    | "hide"
    | "hide-others"
    | "show"
    | "isolate"
    | "show-all"
    | "show-complement"
    | "select"
    | "clear-selection"
    | "box-add"
    | "box-edit"
    | "box-remove"
    | "box-clear"
    | "plane-add"
    | "plane-edit"
    | "plane-remove"
    | "plane-clear"
    | "isolate-sets"
    | "clear-isolation"
    | "context-wireframe"
    | "color-set"
    | "color-reset"
    /** A topology selection (cells, faces, edges, vertices: `topo/selectionStore.ts`). */
    | "topo-select"
    /** A topology view change: per-cell hide / isolate / ghost, explode / shrink. */
    | "topo-view";

/** Labels of the kinds whose label does not depend on what they changed. */
const FIXED_LABELS: Partial<Record<ViewerActionKind, string>> = {
    "clear-selection": "clear selection",
    "box-add": "add selection box",
    "box-edit": "edit selection box",
    "box-remove": "delete selection box",
    "box-clear": "delete all selection boxes",
    "plane-add": "add section plane",
    "plane-edit": "edit section plane",
    "plane-remove": "remove section plane",
    "plane-clear": "remove all section planes",
    "context-wireframe": "toggle the rest as wireframe",
    "color-set": "set colour of objects",
    "color-reset": "reset colours of objects",
    "topo-select": "select topology",
    "topo-view": "change the cell view",
};

/** A loaded model as a person knows it: its file's name, without the folders. */
export const describeModel = (sourceName: string): string => sourceName.split("/").pop() || sourceName;

/** The label of a model add / remove entry. */
export function describeModelChange(kind: "add" | "remove", names: readonly string[]): string {
    const what = names.length === 1 ? describeModel(names[0]) : `${names.length} models`;
    return `${kind === "add" ? "load" : "remove"} ${what}`;
}

const objects = (n: number) => `${n} object${n === 1 ? "" : "s"}`;

/** The label an action gets in the history, from what it changed. */
export function describeViewerAction(
    kind: ViewerActionKind,
    changed: {readonly hidden: number; readonly shown: number; readonly selected: number},
): string {
    switch (kind) {
        case "hide":
            return `hide ${objects(changed.hidden)}`;
        case "hide-others":
            return `hide ${objects(changed.hidden)} outside the selection`;
        case "show":
            return `show ${objects(changed.shown)}`;
        case "isolate":
            return changed.shown > 0
                ? `isolate (hide ${objects(changed.hidden)}, show ${changed.shown})`
                : `isolate (hide ${objects(changed.hidden)})`;
        case "show-all":
            return `show all (${objects(changed.shown)})`;
        case "isolate-sets":
            return changed.hidden || changed.shown
                ? `isolate FEA sets (hide ${objects(changed.hidden)}${changed.shown ? `, show ${changed.shown}` : ""})`
                : "isolate FEA sets";
        case "clear-isolation":
            return `clear FEA isolation (show ${objects(changed.shown)})`;
        case "select":
            return changed.selected > 0 ? `select ${objects(changed.selected)}` : "clear selection";
        default:
            return FIXED_LABELS[kind] ?? kind;
    }
}
