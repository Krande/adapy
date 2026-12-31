import {create} from "zustand";
import {overlay_file_in_scene} from "@/utils/scene/handlers/overlay_file_in_scene";
import {load_fea_with_defaults} from "@/utils/scene/handlers/load_fea_streaming";
import {canLoadIntoSceneLegacy, isStreamingFEAResult} from "@/utils/scene/fileKinds";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {isFeaObjectKey} from "@/services/simulations/feaObject";
import type {StoredFilesLoad} from "@/utils/scene/loadStoredFiles";
import {isUserCancel} from "@/services/compute/browserJobs";

// Sequential scene-load queue. overlay_file_in_scene shares loader
// state, so concurrent loads corrupt the scene — but that's an
// implementation constraint, not a UX one: the user can keep ticking
// checkboxes and the queue drains one model at a time. The unified
// ConversionProgress toast renders current + queued + errors from this
// store (as the "Loading" continuation of a model's convert→load
// lifecycle); the storage rows mark queued entries and let an un-tick remove them
// before their turn comes.

export interface LoadTask {
    name: string;
    /** Memory-bounded streaming STEP→GLB path (row menu action). */
    streamer?: boolean;
    /** Many files as one bulk load (utils/scene/loadStoredFiles.ts); `name` then only names the load. */
    bulk?: StoredFilesLoad;
}

interface LoadQueueState {
    current: LoadTask | null;
    queued: LoadTask[];
    errors: Array<{name: string; message: string}>;
    enqueue: (task: LoadTask) => void;
    removeQueued: (name: string) => void;
    clearError: (name: string) => void;
}

/** `task` without one of its files; a task that does not bring it is the same object. */
function withoutFile(task: LoadTask, name: string): LoadTask {
    if (!task.bulk?.names.includes(name)) return task;
    return {...task, bulk: {...task.bulk, names: task.bulk.names.filter((n) => n !== name)}};
}

export const useLoadQueueStore = create<LoadQueueState>((set, get) => ({
    current: null,
    queued: [],
    errors: [],
    enqueue: (task) => {
        const s = get();
        const pending = s.current ? [s.current, ...s.queued] : s.queued;
        if (task.bulk) {
            // Only what no load waits for yet: a folder inside one already queued, two selections that overlap.
            const names = task.bulk.names.filter((n) => !pending.some((t) => t.name === n || t.bulk?.names.includes(n)));
            if (!names.length) return;
            // The name only names the load: another one of the same name is still a load of its own.
            let name = task.name;
            for (let i = 2; pending.some((t) => t.name === name); i++) name = `${task.name} (${i})`;
            task = {...task, name, bulk: {...task.bulk, names}};
        } else if (pending.some((t) => t.name === task.name || t.bulk?.names.includes(task.name))) return;
        set({
            queued: [...s.queued, task],
            // Re-queuing a previously failed load clears its stale error.
            errors: s.errors.filter((e) => e.name !== task.name && !task.bulk?.names.includes(e.name)),
        });
        void runNext();
    },
    removeQueued: (name) =>
        set((s) => ({
            // One file of a bulk load, waiting or running: the load goes on without it.
            queued: s.queued.filter((t) => t.name !== name).map((t) => withoutFile(t, name)),
            current: s.current && withoutFile(s.current, name),
        })),
    clearError: (name) =>
        set((s) => ({errors: s.errors.filter((e) => e.name !== name)})),
}));

// Offer the file to whichever plugin claimed its kind. Dynamically imported for
// the same reason `context.ts` dynamically imports the model loader: the run
// point pulls in the plugin context, which reaches the mounted viewer's runtime
// and its loaders, and this store is on the boot path.
async function openWithPlugin(name: string): Promise<boolean> {
    const {openRenderableFile} = await import("@/plugins/renderableFiles");
    // The scope is resolved HERE and not asked of the plugin: a key belongs to
    // the scope it was listed in, and letting a provider name a different one
    // would let it read blobs from a scope the user is not browsing.
    return openRenderableFile(name, scopeUrlPart(useScopeStore.getState().current));
}

async function runNext(): Promise<void> {
    const store = useLoadQueueStore;
    if (store.getState().current) return;
    const next = store.getState().queued[0];
    if (!next) return;
    store.setState((s) => ({current: next, queued: s.queued.slice(1)}));
    try {
        if (next.bulk) {
            const {loadStoredFiles} = await import("@/utils/scene/loadStoredFiles");
            await loadStoredFiles(
                next.bulk,
                (name, message) =>
                    store.setState((s) => ({errors: [...s.errors.filter((e) => e.name !== name), {name, message}]})),
                (name) => store.getState().current?.bulk?.names.includes(name) ?? false,
            );
        } else if (next.streamer) {
            await overlay_file_in_scene(next.name, undefined, {streamer: true});
        } else if (isStreamingFEAResult(next.name)) {
            // Streaming-FEA replaces the whole scene (replace_model) —
            // documented behavior of loading such a file; queued
            // overlays after it land on the fresh scene.
            await load_fea_with_defaults(next.name);
        } else if (isFeaObjectKey(next.name)) {
            // Not a scene model: its partition, mesh and setup open in FEA Studio.
            const {openFeaObjectInPartition} = await import("@/utils/feaSetup/openFeaObject");
            await openFeaObjectInPartition(scopeUrlPart(useScopeStore.getState().current), next.name);
        } else if (canLoadIntoSceneLegacy(next.name)) {
            await overlay_file_in_scene(next.name);
        } else if (await openWithPlugin(next.name)) {
            // A plugin registered a renderable-file provider for this kind of
            // key and has put the model in the scene (plugin API 1.5.0).
            //
            // TRIED AFTER BOTH CORE PATHS, NEVER BEFORE THEM: installing a
            // plugin must not silently change how an .ifc loads, so a provider
            // is reached only for a file core itself cannot open.
        } else {
            // Neither core path claims it and no plugin does either. Fall
            // through to the overlay anyway, exactly as this branch always did,
            // so an enqueue from OUTSIDE the UI — a deep link, a caller that
            // never consulted `canOpenInScene` — still fails with the convert
            // error it has always failed with rather than with silence.
            await overlay_file_in_scene(next.name);
        }
    } catch (err) {
        // Killed by the user (services/compute/browserJobs.ts): its row said "Cancelled"; not a failure.
        if (isUserCancel(err)) return;
        console.error("queued load failed", next.name, err);
        store.setState((s) => ({
            errors: [
                ...s.errors,
                {name: next.name, message: err instanceof Error ? err.message : String(err)},
            ],
        }));
    } finally {
        store.setState({current: null});
        void runNext();
    }
}
