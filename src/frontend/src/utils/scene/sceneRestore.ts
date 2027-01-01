/**
 * Records what is loaded in the scene, per scope, and loads it again after a reload.
 *
 * RECORDING follows the two UI load paths a reload can repeat: the storage browser's load queue
 * (a stored file, by key) and the asset browser's loads (a published node, by node ref). A model
 * leaving the scene leaves the record. The camera is added when the page is hidden. The
 * procedural model (Topology Input) open in the builder is recorded by id too, following
 * `useCellBuilderStore`'s `active` -- the ?procedural= deep link's own record only lives in the
 * URL, which is stripped once read, so without this a reload restored the Output model but lost
 * the Input.
 *
 * The hidden objects and the selection are recorded too, by element id per model, a moment after
 * each change and when the page is hidden (utils/scene/sceneViewRestore).
 *
 * RESTORING loads the recorded models through those same paths, one at a time, skipping any
 * already in the scene, then hides and selects again what was hidden and selected. A model that does not load stays in the record and is tried again on the
 * next reload; "Forget restored scene" clears it. Gated by
 * `useSceneRestoreStore.enabled`; with it off, the previous page's record is discarded. The
 * recorded procedural model (if any) is reopened the same way, at whatever revision the server
 * now has (its last SAVED revision -- unsaved edits are not kept anywhere to restore).
 *
 * REST mode only: elsewhere nothing is recorded.
 */

import {useAssetBrowserStore} from "@/state/assetBrowserStore";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {isSequenceModel} from "@/state/animation/sequenceModel";
import {useModelState} from "@/state/modelState";
import {requestRender} from "@/state/perfStore";
import {onSceneRecordReleased, sceneRecordHeld} from "@/state/sceneRecordHold";
import {useSceneRestoreStore} from "@/state/sceneRestoreStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {useSelectedObjectStore} from "@/state/useSelectedObjectStore";
import {useVisibilityStore} from "@/state/visibilityStore";
import {noteBulkLoadStep} from "@/state/bulkLoadStore";
import {capabilities} from "@/services/capabilities";
import {applyLoadingView, beginBulkLoad, captureLoadingView, endBulkLoad} from "@/utils/scene/loadingView";
import {shownSource, STORED_SOURCE} from "@/utils/groups/localSources";
import {applyRecordedView, captureView} from "@/utils/scene/sceneViewRestore";
import {useViewerHistoryStore} from "@/state/viewerHistoryStore";
import {beginOperation, type Operation} from "@/services/operationTracking";
import {loadedByShellSwitch} from "@/plugins/uiShells";
import {isStreamingFEAResult} from "@/utils/scene/fileKinds";
import {loadQueuedFile} from "@/utils/scene/loadQueuedFile";

/** The bulk-load session's project name: it saves no loading view, so the name is only a label. */
const RESTORE_SESSION = "scene-restore";

import {
    EMPTY_SCENE_RECORD,
    assetRef,
    missingNote,
    readSceneRecord,
    recordedAsset,
    recordedGroup,
    recordedSourceName,
    removedNames,
    restorePlan,
    updateSceneRecord,
    goneFiles,
    withModel,
    withoutNames,
    writeSceneRecord,
    type RecordedModel,
    type RecordedProcedural,
    type SceneRecord,
} from "./sceneRecord";

/** Scene name -> the scope whose record holds it, for models in the scene on this page. */
const recordedScope = new Map<string, string>();
let recording = false;
let restoreStarted = false;
/** Bumped to stop a running restore. */
let restoreGeneration = 0;
/** Whether the hidden objects and the selection are written to the record. Not until the restore
 *  has re-applied the previous page's: the models arriving one by one would otherwise overwrite
 *  that view with the empty one of a half-loaded scene. */
let viewSaving = false;
let viewSaveTimer: ReturnType<typeof setTimeout> | null = null;
const VIEW_SAVE_DELAY_MS = 1500;

/** Write what is hidden and selected now into the current scope's record. */
function saveView(): void {
    if (!viewSaving || sceneRecordHeld()) return;
    try {
        const scope = currentScope();
        const r = readSceneRecord(scope);
        if (!r.models.length) return;
        writeSceneRecord(scope, {...r, view: captureView()});
    } catch (e) {
        console.warn("scene restore: cannot record the hidden objects and the selection", e);
    }
}

function scheduleViewSave(): void {
    if (!viewSaving) return;
    if (viewSaveTimer) clearTimeout(viewSaveTimer);
    viewSaveTimer = setTimeout(() => {
        viewSaveTimer = null;
        saveView();
    }, VIEW_SAVE_DELAY_MS);
}

const currentScope = () => scopeUrlPart(useScopeStore.getState().current);

/** How each model loaded on this page can be loaded again, by scene name. Kept after the model
 *  leaves the scene: undoing its removal loads it again from here. */
const reloadable = new Map<string, RecordedModel>();
/** True while a restore loads the previous page's models: those loads are not undo steps. */
let restoring = false;

function record(m: RecordedModel): void {
    const scope = currentScope();
    reloadable.set(recordedSourceName(m), m);
    recordedScope.set(recordedSourceName(m), scope);
    updateSceneRecord(scope, (r) => ({...r, models: withModel(r.models, m)}));
}

/** How the model loaded under `name` can be loaded again -- a stored file's key or a published
 *  node's ref -- or null when this page does not know (it was not loaded through a path a reload
 *  can repeat). */
export function describeLoadedModel(name: string): RecordedModel | null {
    // A shared copy or a file from disk: what is recorded under its name is another file.
    return shownSource(name) === STORED_SOURCE ? describeStoredModel(name) : null;
}

/** As `describeLoadedModel`, for the stored model of that name, whatever else is in the scene under it. */
export function describeStoredModel(name: string): RecordedModel | null {
    const known = reloadable.get(name);
    if (known) return known;
    try {
        return readSceneRecord(currentScope()).models.find((m) => recordedSourceName(m) === name) ?? null;
    } catch {
        return null;
    }
}

/** Load `m` again through the path it was loaded by first, as a normal load (the load queue for
 *  a stored file, the asset browser's load for a node); true when it is in the scene afterwards. */
export function reloadRecordedModel(m: RecordedModel): Promise<boolean> {
    return loadRecorded(currentScope(), m);
}

/** Whether a page restore is loading models now. */
export function sceneRestoreRunning(): boolean {
    return restoring;
}

/** Start recording loads and unloads. Idempotent. */
export function startSceneRecording(): void {
    if (recording) return;
    recording = true;

    /** Drop the models of `before` that are in the scene no longer. */
    const dropRemoved = (before: ReadonlySet<string>) => {
        const byScope = new Map<string, string[]>();
        for (const name of removedNames(before, useModelState.getState().loadedSourceNames)) {
            const scope = recordedScope.get(name);
            if (scope === undefined) continue;
            recordedScope.delete(name);
            byScope.set(scope, [...(byScope.get(scope) ?? []), name]);
        }
        for (const [scope, names] of byScope) {
            updateSceneRecord(scope, (r) => ({...r, models: withoutNames(r.models, names)}));
        }
    };
    useModelState.subscribe((s, prev) => {
        if (s.loadedSourceNames !== prev.loadedSourceNames && !sceneRecordHeld()) dropRemoved(prev.loadedSourceNames);
    });
    // Models loaded again meanwhile are back; what is not has left the scene.
    onSceneRecordReleased(() => {
        dropRemoved(new Set(recordedScope.keys()));
        scheduleViewSave();
    });

    useAssetBrowserStore.subscribe((s, prev) => {
        if (s.loaded === prev.loaded) return;
        const before = new Set(prev.loaded.map((a) => a.sourceName));
        const live = useModelState.getState().loadedSourceNames;
        for (const a of s.loaded) {
            if (!before.has(a.sourceName) && !a.within && live.has(a.sourceName)) record(recordedAsset(a.ref, a.label));
        }
        // Nodes loaded together are recorded as the one model they are.
        const seen = new Set(prev.loaded.map((a) => a.within?.sourceName));
        for (const {within, ref} of s.loaded) {
            if (!within || seen.has(within.sourceName)) continue;
            seen.add(within.sourceName);
            if (live.has(within.sourceName)) record(recordedGroup(ref, within));
        }
    });

    // The procedural model (Topology Input) open in the builder, by id -- whichever one is
    // ACTIVE now (opening another one, or closing, replaces or clears it; there is only ever one).
    useCellBuilderStore.subscribe((s, prev) => {
        if (s.active === prev.active) return;
        // A sequence's replayed model is no model to reopen: the user's own comes back when it closes.
        if (isSequenceModel(s.active)) return;
        updateSceneRecord(currentScope(), (r) => ({
            ...r,
            procedural: s.active ? {modelId: s.active.modelId, name: s.active.name} : null,
        }));
    });

    // Imported lazily: the queue pulls in the streaming loaders.
    void import("@/state/loadQueueStore")
        .then(({useLoadQueueStore}) => {
            useLoadQueueStore.subscribe((s, prev) => {
                const task = prev.current;
                if (!task || s.current === task) return;
                if (s.errors.some((e) => e.name === task.name)) return;
                if (!useModelState.getState().loadedSourceNames.has(task.name)) return;
                record(task.streamer ? {kind: "file", name: task.name, streamer: true} : {kind: "file", name: task.name});
            });
        })
        .catch((e) => console.warn("scene restore: cannot follow the load queue", e));

    // What is hidden and selected follows every change, a moment after it settles; the page
    // hiding below writes it once more, in case the last change was too recent.
    useVisibilityStore.subscribe(scheduleViewSave);
    useSelectedObjectStore.subscribe((s, prev) => {
        if (s.selectedObjects !== prev.selectedObjects) scheduleViewSave();
    });

    window.addEventListener("pagehide", () => {
        if (viewSaveTimer) {
            clearTimeout(viewSaveTimer);
            viewSaveTimer = null;
        }
        recordViewNow();
    });
}

/** Write the camera, and what is hidden and selected, into the current scope's record as they are now. */
export function recordViewNow(): void {
    if (sceneRecordHeld()) return;
    try {
        const scope = currentScope();
        const r = readSceneRecord(scope);
        if (!r.models.length) return;
        const camera = captureLoadingView();
        writeSceneRecord(scope, {...r, ...(camera ? {camera} : {}), ...(viewSaving ? {view: captureView()} : {})});
    } catch {
        // The camera and the view are a convenience.
    }
}

/** The scope's file keys, or null when the server cannot say (then every recorded file is tried). */
async function storedKeys(scope: string): Promise<Set<string> | null> {
    try {
        const {capabilities} = await import("@/services/capabilities");
        if (!capabilities.files.supports("listFiles")) return null;
        return new Set((await capabilities.files.listFiles(scope)).map((f) => f.key));
    } catch {
        return null;
    }
}

function loadRecorded(scope: string, m: RecordedModel, op?: Operation): Promise<boolean> {
    if (m.kind === "file") return loadQueuedFile(m.streamer ? {name: m.name, streamer: true} : {name: m.name});
    return m.kind === "assets" ? loadGroup(scope, m, op) : loadAsset(scope, m, op);
}

/** Load nodes that were loaded as one model as one again -- one by one where that is no longer
 *  possible; true when they are in the scene. */
async function loadGroup(scope: string, m: Extract<RecordedModel, {kind: "assets"}>, op?: Operation): Promise<boolean> {
    const [{loadNodesTogether}, {realDeliveryDeps}] = await Promise.all([
        import("@/utils/groups/groupLoad"),
        import("@/components/asset_browser/AssetsTab"),
    ]);
    const loaded = () => useModelState.getState().loadedSourceNames;
    const {provider, collection, subject, revision} = m;
    try {
        const deps = realDeliveryDeps((name) => loaded().has(name), op?.trackJob, op?.signal);
        await loadNodesTogether(scope, deps, {kind: "node", provider, collection, subject, revision, node: null}, m.nodes, m.label);
        return loaded().has(recordedSourceName(m));
    } catch (e) {
        if (op?.signal.aborted) throw e;
        console.info(`scene restore: ${m.label} loads node by node:`, e);
        let ok = true;
        for (const n of m.nodes) ok = (await loadAsset(scope, {kind: "asset", provider, collection, subject, revision, ...n}, op)) && ok;
        // Each node is recorded by itself now; the group beside them would load them all twice.
        if (ok) updateSceneRecord(scope, (r) => ({...r, models: withoutNames(r.models, [recordedSourceName(m)])}));
        return ok;
    }
}

/** Load one published node the way the Scene tree's "Load from" does; true when it is in the scene.
 *  ``op``: the restore's operation, which its build job is folded into. */
async function loadAsset(scope: string, m: Extract<RecordedModel, {kind: "asset"}>, op?: Operation): Promise<boolean> {
    const [{loadAssetNode}, {realDeliveryDeps}] = await Promise.all([
        import("@/utils/groups/groupLoad"),
        import("@/components/asset_browser/AssetsTab"),
    ]);
    const ref = assetRef(m);
    const deps = realDeliveryDeps((name) => useModelState.getState().loadedSourceNames.has(name), op?.trackJob, op?.signal);
    await loadAssetNode(scope, deps, {
        kind: "node",
        provider: ref.provider,
        collection: ref.collection,
        subject: ref.subject,
        revision: ref.revision,
        node: ref.node ?? null,
    }, m.label);
    return useModelState.getState().loadedSourceNames.has(recordedSourceName(m));
}

/**
 * Reopen the recorded procedural model, if one is recorded and not already the builder's
 * active one (a deep link, `?procedural=`, may have gotten there first on the very page this
 * restore runs on). Fetches it fresh, so it reopens at its LAST SAVED revision -- never a
 * draft of unsaved edits, which nothing keeps a copy of to restore. `{reveal: false, origin:
 * "restore"}` (`open()`'s own options): a reload must not pop the Builder panel open over
 * whatever a moded shell was already showing, nor read as a reason for a moded shell to switch
 * its own mode the way an explicit Storage open does -- `origin` is how a shell tells the two
 * apart (`lastOpenOrigin`). Not fetched through `viewerApi` directly -- `utils/scene` is on the
 * capability seam -- but through `capabilities.procedural.fetchModel`, whose REST
 * implementation already reads the full detail and now passes `id`/`name`/`revision` on for
 * exactly this (ws has none of these: this restore is REST-only already, like the rest of this
 * module). Drops the record (the same "no longer in storage" note a gone file gets) on a
 * definite "gone" (`ProceduralModelResult.gone`, REST's 404 -- the model has actually been
 * deleted or never existed) or on a response that resolved but is structurally unusable
 * (`available: true` with no doc or no revision -- a transport that can never answer with one,
 * e.g. the websocket path; retrying changes nothing). A response that simply did NOT succeed for
 * some other reason -- `available: false` with no `gone`: a transport failure, a slow server
 * still starting up -- is neither of those, and leaves the record alone to be tried again on the
 * next load, exactly like a stored file this scope's server could not be asked about
 * (`storedKeys`, null: every recorded file is tried). `fetchModel` itself never throws
 * (documented on both its implementations), but a defensive `catch` here treats a stray throw
 * the same conservative way: keep the record, say nothing.
 *
 * Exported (unlike the file/asset loaders beside it) so a test can exercise it directly:
 * `restoreScene` itself runs once per page (`restoreStarted`), which a test calling it more than
 * once -- the success path, then the gone-model path -- cannot do.
 */
export async function restoreProcedural(rec: SceneRecord, scope: string): Promise<string | null> {
    const wanted: RecordedProcedural | null | undefined = rec.procedural;
    if (!wanted) return null;
    if (useCellBuilderStore.getState().active?.modelId === wanted.modelId) return null;
    let result: Awaited<ReturnType<typeof capabilities.procedural.fetchModel>>;
    try {
        result = await capabilities.procedural.fetchModel({scope, modelId: wanted.modelId});
    } catch (e) {
        console.info("scene restore: could not reach the server for the procedural model, keeping it recorded to try again:", wanted.modelId, e);
        return null;
    }
    if (result.available && result.doc && result.revision !== undefined) {
        useCellBuilderStore.getState().open(result.id ?? wanted.modelId, result.name ?? wanted.name ?? wanted.modelId, result.revision, result.doc, {reveal: false, origin: "restore"});
        return null;
    }
    // A resolved-but-unusable "available: true" (missing doc or revision) is the same dead end
    // whichever time it is asked, so it counts as gone too, same as before this fix.
    const confirmedGone = result.gone || result.available;
    if (!confirmedGone) {
        console.info("scene restore: could not fetch the procedural model this time (no 404), keeping it recorded to try again:", wanted.modelId);
        return null;
    }
    console.info("scene restore: the procedural model is no longer in storage, left out of the restored scene:", wanted.modelId);
    updateSceneRecord(scope, (r) => (r.procedural?.modelId === wanted.modelId ? {...r, procedural: null} : r));
    return `the procedural model "${wanted.name ?? wanted.modelId}" is no longer in storage`;
}

/** Load the current scope's recorded models, once per page. `skip`: scene names something else
 *  is loading, or has loaded: a link's file. The camera is then that file's, and a recorded result
 *  that would replace the scene, and the file with it, is left for another time. Never throws. */
export async function restoreScene(skip: ReadonlySet<string> = new Set()): Promise<void> {
    if (restoreStarted) return;
    restoreStarted = true;
    const setProgress = useSceneRestoreStore.getState().setProgress;
    // The restore's toast operation: released once the view is restored, or when it stops early.
    let releaseOp: () => void = () => undefined;
    try {
        const scope = currentScope();
        const rec = readSceneRecord(scope);
        // A UI-shell switch that reloaded the page is not a reload the user asked
        // for: its page gets the previous page's scene back even with the setting off.
        const wanted = () => useSceneRestoreStore.getState().enabled || loadedByShellSwitch();
        if (!wanted()) {
            writeSceneRecord(scope, EMPTY_SCENE_RECORD);
            return;
        }
        const proceduralNote = await restoreProcedural(rec, scope);
        const live = useModelState.getState().loadedSourceNames;
        for (const m of rec.models) {
            const name = recordedSourceName(m);
            reloadable.set(name, m);
            if (live.has(name) || skip.has(name)) recordedScope.set(name, scope);
        }
        // A recorded file the scope no longer has (deleted, or recorded by another server on this
        // origin) leaves the record quietly, once, rather than failing on every reload.
        const gone = goneFiles(restorePlan(rec, live, skip), await storedKeys(scope));
        if (gone.length) {
            console.info("scene restore: no longer in storage, left out of the restored scene:", gone);
            updateSceneRecord(scope, (r) => ({...r, models: withoutNames(r.models, gone)}));
            for (const name of gone) reloadable.delete(name);
        }
        const leftOut = gone.length ? `${gone.length} model${gone.length === 1 ? " is" : "s are"} no longer in storage and left out` : null;
        const plan = restorePlan(rec, live, skip).filter(
            (m) => !gone.includes(recordedSourceName(m)) && !(skip.size && m.kind === "file" && isStreamingFEAResult(m.name)),
        );
        const camera = skip.size ? null : (rec.camera ?? null);
        if (!plan.length) {
            const viewNote = await restoreView(rec.view, scope);
            const note = [leftOut, proceduralNote, viewNote].filter(Boolean).join("; ") || null;
            if (note) setProgress({total: 0, done: 0, failed: 0, running: false, note});
            return;
        }

        restoring = true;
        const generation = restoreGeneration;
        const progress = {total: plan.length, done: 0, failed: 0, running: true};
        setProgress({...progress});
        // ONE toast for the whole restore, one bar over every model: each model's build and download
        // folded into it, rather than a row per model coming and going.
        const op = beginOperation(`Restoring scene · ${plan.length} model${plan.length === 1 ? "" : "s"}`, {collapsed: true});
        releaseOp = op.hold();
        op.progress(0);
        // One bulk load: the camera goes to where it was before the reload, and no model's own
        // fit moves it afterwards. Without a saved camera the first model is framed.
        const session = beginBulkLoad(scope, RESTORE_SESSION, {
            view: camera,
            hold: skip.size > 0,
            save: false,
            progress: {total: plan.length, label: `Restoring scene · ${plan.length} model${plan.length === 1 ? "" : "s"}`, opKey: op.key},
        });
        try {
            for (const m of plan) {
                if (op.signal.aborted || generation !== restoreGeneration || currentScope() !== scope || !wanted()) break;
                const name = recordedSourceName(m);
                op.stage(`${progress.done + 1} of ${progress.total}: ${(m.kind !== "file" && m.label) || name}`);
                let ok = useModelState.getState().loadedSourceNames.has(name);
                if (!ok) {
                    try {
                        ok = await loadRecorded(scope, m, op);
                    } catch (e) {
                        console.warn("scene restore: load failed for", name, e);
                    }
                }
                if (ok) {
                    recordedScope.set(name, scope);
                    requestRender();
                } else {
                    // Kept in the record: a load can fail for a while (a backend still starting) and
                    // the next reload should try again. "Forget restored scene" clears it for good.
                    console.warn(`scene restore: "${name}" could not be loaded; kept for the next reload`);
                    progress.failed += 1;
                }
                progress.done += 1;
                noteBulkLoadStep(ok);
                setProgress({...progress});
                op.progress(progress.done / progress.total);
            }
        } finally {
            endBulkLoad(session);
            // The three.js-free viewport frames the first model into an empty scene itself (its loader
            // does not ask the bulk session), so the camera is put back once the models are in.
            if (camera) applyLoadingView(camera);
            if (progress.failed) op.fail(`${progress.failed} of ${progress.total} models could not be loaded; kept for the next reload`);
            if (!progress.failed) op.stage("restoring hidden objects and selection");
        }
        // The models are in: hide and select again what was hidden and selected before.
        const viewNote = await restoreView(rec.view, scope);
        const note = [leftOut, proceduralNote, viewNote].filter(Boolean).join("; ") || null;
        releaseOp();
        setProgress({...progress, running: false, note});
        // The restored scene is where the undo history starts: its loads are not steps to undo.
        useViewerHistoryStore.getState().reset();
    } catch (e) {
        console.warn("scene restore: stopped", e);
        const p = useSceneRestoreStore.getState().progress;
        if (p) setProgress({...p, running: false});
    } finally {
        releaseOp();
        restoring = false;
        // From now on the record follows what is hidden and selected on this page.
        viewSaving = true;
    }
}

/** Re-apply the recorded hidden objects and selection to the models now loaded; returns the one
 *  short note about recorded objects that were not found, or null. */
async function restoreView(view: SceneRecord["view"], scope: string): Promise<string | null> {
    if (!view || currentScope() !== scope) return null;
    try {
        const note = missingNote(await applyRecordedView(view));
        if (note) console.info(`scene restore: ${note}`);
        return note;
    } catch (e) {
        console.warn("scene restore: cannot restore the hidden objects and the selection", e);
        return null;
    }
}

/** Forget the current scope's record, and stop a restore that is running. What is in the scene
 *  stays; models loaded from now on are recorded again. */
export function forgetRestoredScene(): void {
    restoreGeneration += 1;
    const scope = currentScope();
    writeSceneRecord(scope, EMPTY_SCENE_RECORD);
    for (const [name, s] of recordedScope) if (s === scope) recordedScope.delete(name);
    useSceneRestoreStore.getState().setProgress(null);
}
