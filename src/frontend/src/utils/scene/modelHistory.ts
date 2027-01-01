/**
 * Models loaded into and removed from the scene, as undo / redo entries.
 *
 * One change of the loaded models (`useModelState.loadedSourceNames`) is one entry, whichever path
 * made it -- the Sources tree, the file browser, a drop, a search hit, a requested node, the Scene
 * panel's remove, a plugin.
 *
 *  - Undo of a LOAD removes the model again; its redo loads it again.
 *  - Undo of a REMOVE loads the model again and puts back what was hidden and selected in it; its
 *    redo removes it again.
 *
 * Loading again goes through the same paths a page restore uses (`sceneRestore.ts`): a stored file
 * by its key, a published node by its node ref -- so it shows as a normal load, and no geometry is
 * kept in memory. What a model looked like is the scene record's view of it
 * (`sceneViewRestore.ts`): its hidden elements (or isolation) and its selected ones, by element id.
 * The loader places it as it did the first time; the viewer has no per-model move / rotate.
 *
 * Nothing here knows how a model is drawn: loading, removing and reading or putting back what a
 * model looked like are the caller's (`viewerHistoryBindings.ts`), which asks the viewport on screen.
 *
 * A removal is recorded only for a model that can be loaded again (one the scene record knows
 * how to fetch); a model that cannot, e.g. a local file dropped without uploading, leaves no entry
 * rather than one whose undo would fail. Removing a model from the SCENE is what is undone: deleting
 * a stored file or a published asset on the server is not a viewer operation and is not covered.
 *
 * The model built into the page is loaded by the page, not by the user: its load is no entry, whenever
 * it arrives. (Its undo would take away what cannot be loaded again.)
 *
 * A copy shared with a report is no entry either way (its removal has no record to load it from): nothing
 * loads it again without a new opening, which is recorded on the server.
 *
 * A stored file, a file from disk and a shared copy can have one name: a step is about the one it was recorded
 * for (`shownSource`), and leaves another one of that name alone.
 *
 * Such an entry is async: the store holds every other undo / redo off until the load settles. When a model
 * does not load again the entry fails: the store says so and keeps it to be tried again.
 */

import {useModelState} from "@/state/modelState";
import {showNotice} from "@/state/noticeToast";
import {describeModel, describeModelChange, StepProblem, useViewerHistoryStore, type ViewerHistoryEntry} from "@/state/viewerHistoryStore";
import {isSharedCopy, onSourceTaken, shownSource, STORED_SOURCE} from "@/utils/groups/localSources";

import {BUILT_IN_MODEL} from "./builtInModel";
import type {RecordedModel, RecordedSourceView} from "./sceneRecord";

export interface ModelHistoryDeps {
    /** How the stored model loaded under `name` can be loaded again, or null when it cannot. Asked for a stored one
     *  alone, and maybe with another model in the scene under that name. */
    describe: (name: string) => RecordedModel | null;
    /** Load `model` again, as a normal load; true when it is in the scene afterwards. */
    load: (model: RecordedModel) => Promise<boolean>;
    /** Remove the model loaded under `name` from the scene. */
    unload: (name: string) => void | Promise<void>;
    /** Something of the model loaded under `name` that can still be read once the scene has let go
     *  of it (the three.js viewport's group), handed back to `captureView`; undefined for none. */
    hold: (name: string) => unknown;
    /** What is hidden and selected in the model loaded under `name`, or null when nothing is. `replaced`: of the one
     *  whose place another of that name has just taken; null too when it can't be read any more. */
    captureView: (name: string, held: unknown, replaced?: boolean) => RecordedSourceView | null;
    /** Hide and select again, in the model just loaded under `name`, what `view` names. */
    applyView: (name: string, view: RecordedSourceView) => Promise<void>;
    /** False while loads are not the user's to undo (a page restore, a gallery walk, a builder
     *  compiling its preview). */
    shouldRecord: () => boolean;
}

/** One model in the scene: its name, and which of those that may have it. */
interface Shown {
    readonly name: string;
    readonly source: unknown;
}

/** One model as its removal left it: how to load it again and what it looked like. */
interface Removed extends Shown {
    /** Null when it cannot be loaded again. */
    model: RecordedModel | null;
    view: RecordedSourceView | null;
    /** It is loaded again, and `view` is still to be put back. */
    viewDue?: boolean;
}

const shownAs = (name: string): Shown => ({name, source: shownSource(name)});
const named = (name: string) => useModelState.getState().loadedSourceNames.has(name);
/** Whether that very model is in the scene, and not another one of its name. */
const inScene = (m: Shown) => named(m.name) && shownSource(m.name) === m.source;

const reloadable = ({name, source}: Shown, deps: ModelHistoryDeps) => (source === STORED_SOURCE ? deps.describe(name) : null);

/** `m`, which is in the scene or has just left it; `replaced`: another one has its name now. */
function snapshot({name, source}: Shown, held: unknown, deps: ModelHistoryDeps, replaced = false): Removed {
    return {name, source, model: reloadable({name, source}, deps), view: deps.captureView(name, held, replaced)};
}

/** `models` as they are in the scene now. One that is gone already (an earlier try of the same step removed it,
 *  and failed on another) is as `known` has it: nothing can be read of it any more. */
function snapshotAgain(models: readonly Shown[], known: readonly Removed[], deps: ModelHistoryDeps): Removed[] {
    return models.map((m) => {
        const before = known.find((r) => r.name === m.name);
        if (!inScene(m)) return before ?? {name: m.name, source: m.source, model: reloadable(m, deps), view: null};
        const now = snapshot(m, deps.hold(m.name), deps);
        return {...now, model: now.model ?? before?.model ?? null};
    });
}

function sayNotReloadable({name, source}: Shown): void {
    const what = source === STORED_SOURCE ? describeModel(name) : `${describeModel(name)} was opened from your computer and`;
    showNotice(`${what} cannot be loaded again from here. Open its file again.`, {stay: true});
}

async function bringBack(r: Removed, deps: ModelHistoryDeps): Promise<void> {
    if (!inScene(r)) {
        if (!r.model) {
            // No try would bring it back, so this does not fail the step: it would stand in the way of the others.
            console.warn(`viewer history: "${r.name}" cannot be loaded again from where it came`);
            sayNotReloadable(r);
            return;
        }
        // Loading it would take the other one away, which may be one that can't be loaded again.
        if (named(r.name)) throw new StepProblem(`Another model named ${describeModel(r.name)} is open: remove it first.`);
        if (!(await deps.load(r.model))) throw new Error(`"${r.name}" could not be loaded again`);
        r.viewDue = r.view !== null;
    }
    if (!r.viewDue || !r.view) return;
    await deps.applyView(r.name, r.view);
    r.viewDue = false;
}

/** Load `removed` again, those that are not in the scene. Each is tried; when one fails this does too, and
 *  calling it again goes on with what is left. */
async function loadAgain(removed: readonly Removed[], deps: ModelHistoryDeps): Promise<void> {
    const errors: unknown[] = [];
    for (const r of removed) await bringBack(r, deps).catch((e: unknown) => void errors.push(e));
    if (errors.length === 1) throw errors[0];
    if (errors.length) throw new AggregateError(errors, `${errors.length} models could not be loaded again`);
}

async function removeAgain(models: readonly Shown[], deps: ModelHistoryDeps): Promise<void> {
    for (const m of models) {
        if (inScene(m)) await deps.unload(m.name);
    }
}

/** The entry for models just loaded under `names`. */
export function loadEntry(names: readonly string[], deps: ModelHistoryDeps): ViewerHistoryEntry {
    // Filled by the undo, which sees the models as the user left them.
    let removed: Removed[] = [];
    const models = names.map(shownAs);
    return {
        label: describeModelChange("add", names),
        undo: async () => {
            // One the user removed, which left no entry: this is the undo that would have brought it back.
            const lost = models.find((m) => !inScene(m) && !removed.some((r) => r.name === m.name) && !reloadable(m, deps));
            removed = snapshotAgain(models, removed, deps);
            await removeAgain(models, deps);
            if (lost) sayNotReloadable(lost);
        },
        redo: () => loadAgain(removed, deps),
    };
}

/** The entry for models just removed, as `removed` captured them. */
export function removeEntry(removed: readonly Removed[], deps: ModelHistoryDeps): ViewerHistoryEntry {
    let state = [...removed];
    const names = removed.map((r) => r.name);
    return {
        label: describeModelChange("remove", names),
        undo: () => loadAgain(state, deps),
        redo: async () => {
            // What the user did to the model since it came back is what the next undo restores.
            state = snapshotAgain(removed, state, deps);
            await removeAgain(removed, deps);
        },
    };
}

/** Record every load and removal of a model from now on, but for the page's own load. Returns the unbinding.
 *
 *  A model that takes the place of another of its name is a removal and a load, although the name may stay listed
 *  all the while (a replace on the WebGPU viewport, a model that joins on either). Its load says so (`onSourceTaken`)
 *  before it is listed: the old one is read then, and the steps are made with those of the listing that follows in
 *  the same turn, so that a load stays one removal and one load. */
export function bindModelHistory(deps: ModelHistoryDeps): () => void {
    // Removing a model unregisters its group before the scene is torn down, and before the store
    // tells anyone: what was held of each is kept here so a removal can still read what the model
    // looked like.
    const groups = new Map<string, unknown>();
    for (const name of useModelState.getState().loadedSourceNames) {
        const g = deps.hold(name);
        if (g) groups.set(name, g);
    }
    const recordable = () => !useViewerHistoryStore.getState().applying && deps.shouldRecord();

    const record = (lost: readonly Removed[], added: readonly string[]) => {
        const history = useViewerHistoryStore.getState();
        const removed = lost.filter((r) => r.model !== null);
        if (removed.length) history.record(removeEntry(removed, deps));
        const byUser = added.filter((n) => n !== BUILT_IN_MODEL && !isSharedCopy(n));
        if (byUser.length) history.record(loadEntry(byUser, deps));
    };

    /** The models whose name another one has taken, by name, until their steps are made. */
    const replaced = new Map<string, Removed>();
    /** Those, for good: what is held under their names from here on is the new ones'. */
    const takeReplaced = (): Removed[] => {
        const out = [...replaced.values()];
        replaced.clear();
        for (const {name} of out) groups.set(name, deps.hold(name));
        return out;
    };
    const offTaken = onSourceTaken((name, source) => {
        if (!named(name) || !recordable()) return;
        replaced.set(name, snapshot({name, source}, groups.get(name), deps, true));
        // The listing may change nothing: that very name is the one listed.
        queueMicrotask(() => {
            const lost = takeReplaced();
            record(lost, lost.map((r) => r.name));
        });
    });

    const offModels = useModelState.subscribe((s, prev) => {
        if (s.loadedSourceNames === prev.loadedSourceNames) return;
        const added = [...s.loadedSourceNames].filter((n) => !prev.loadedSourceNames.has(n));
        const gone = [...prev.loadedSourceNames].filter((n) => !s.loadedSourceNames.has(n));
        const held = gone.map((n) => [n, groups.get(n)] as const);
        for (const n of gone) groups.delete(n);
        const lost = takeReplaced();
        // Every listed one: a name that stays may have a new model.
        for (const n of s.loadedSourceNames) {
            const g = deps.hold(n);
            if (g) groups.set(n, g);
        }
        if (!recordable()) return;
        record([...lost, ...held.map(([n, g]) => snapshot(shownAs(n), g, deps))], [...lost.map((r) => r.name), ...added]);
    });
    return () => {
        offTaken();
        offModels();
    };
}
