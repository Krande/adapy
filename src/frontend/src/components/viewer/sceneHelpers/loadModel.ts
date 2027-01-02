// The one load path every entry point goes through.
//
// A REST view, a storage overlay, an in-memory compile result and a websocket
// REPLACE all did the same four things — get the bytes, hand them to the
// loader, register the source on the model session, record the load metrics —
// and each kept its own copy of them. The presigned-then-authed-GET fallback
// alone was written out twice, verbatim, in two files that must not drift:
// miss a `metrics?.setTransport` and a load loses its provenance, miss the
// Authorization header and it 403s, and neither mistake shows up until an
// admin opens the metrics table or a presign starts failing.
//
// What stays with each entry point is what is genuinely different about it:
// which REST call finds the blob, how a websocket frame is decoded, whether
// the model replaces the scene or overlays it.

import * as THREE from "three";

import {noteDerivedShown} from "@/services/conversion/localDerived";
import {loadedSourceGroups, useModelState} from "@/state/modelState";
import {pinSceneFrame, sceneOffset} from "@/state/sceneFrameStore";
import {duringSceneReplace} from "@/state/sceneReplace";
import {beginLoadMetrics} from "@/utils/scene/loadMetrics";
import {readStoredModel} from "@/utils/scene/storedBlob";
import {disposeObject3D} from "@/utils/scene/dispose_object";
import {noteSharedCopy, noteStoredSource, shownSource} from "@/utils/groups/localSources";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {useStatsStore} from "@/state/statsStore";
import type {SourceUpAxis} from "@/utils/scene/sourceUpAxis";
import {isNativeViewportActive, showInNativeViewport} from "@/viewport/native/nativeModel";
import {refreshModelPoses} from "@/viewport/api/modelPose";
import {setupModelLoaderAsync, type SetupModelPrepareHook} from "./setupModelLoader";
import {modelClosed, modelReplayRunning, recordModelLoad} from "./loadedModelJournal";
import {changeFor, LoadTicket, NotWanted} from "./loadTicket";

/** Where a model's bytes come from. */
export type ModelBytes =
    /** A stored blob, read straight from the object store. By a link
     *  when the backend can vend one, else the authed streaming `/blobs` GET. */
    | {from: "storage"; scope: string; glbKey: string}
    /** An already-usable URL: a `blob:` from a websocket frame, or any URL the
     *  caller has resolved itself. Never revoked here — the caller owns it.
     *  `headers` go with the request on either viewport (a relayed blob's
     *  authorization; a presigned or `blob:` URL needs none). */
    | {from: "url"; url: string; headers?: Record<string, string>}
    /** GLB bytes already in memory (an in-browser compile). Wrapped in a blob
     *  URL for the duration of the load and revoked after. */
    | {from: "bytes"; bytes: Uint8Array};

export interface LoadModelSource {
    /** The durable storage key / filename the viewer shows as loaded. */
    sourceName: string;
    /** What the model is called to a person: its root row in the Scene tree. Absent: the model's
     *  own root name, else the source name. */
    displayName?: string;
    bytes: ModelBytes;
    /**
     * "replace" tears the scene down first (the single-model view); "overlay"
     * adds to whatever is already there, keeping the earlier models' groups;
     * "replaceSource" also keeps everything else, but first unloads any earlier
     * load of this same `sourceName` (a compile/recompile replacing only its
     * own result). On an empty scene it falls back to "replace" exactly, so a
     * first load still derives a fresh translation and frames as today.
     */
    placement?: "replace" | "overlay" | "replaceSource";
    /** Reuse the cached scene translation rather than deriving a new one.
     *  Defaults per placement: overlays and "replaceSource" land in the
     *  existing recentered frame (true), a replace derives its own (false). */
    translate?: boolean;
    prepareHook?: SetupModelPrepareHook;
    /** Override the post-load auto-fit (undefined = scene config; false = never). */
    autoFitOverride?: boolean;
    sourceUpAxis?: SourceUpAxis;
    /**
     * The model's nodes are to be placed from outside (viewport/api/modelPose.ts) instead of by an
     * animation of its own. The three.js-free viewport keeps every node apart for it; the three.js
     * viewport needs nothing told, a node there is an object of the scene either way.
     */
    posable?: boolean;
    /** Record admin load metrics for this load. Defaults on for stored blobs,
     *  off for bytes the viewer already has. */
    metrics?: boolean;
    /**
     * What to log when a presigned load fails and the authed GET takes over.
     * Passed in rather than composed here so each entry point keeps its own
     * wording in its own file.
     */
    presignFallbackWarning?: string;
    /**
     * A stored model that is part of a publish, loaded under a source name of its own (the Sources
     * tab). Its load metrics are recorded under that name, no take-off is asked for (a publish has
     * no such sidecar), and the server refusing the link is the answer, not a reason to try the
     * blob route.
     */
    published?: boolean;
    /** A copy shared with a report: no file of any scope one can browse, whatever is stored under its name. */
    sharedCopy?: boolean;
    /** A stored model of a bulk load: its bytes may have been downloaded ahead of its turn (modelPrefetch.ts). */
    prefetched?: boolean;
    /** Aborted, a stored blob's load ends before its next read starts, with the signal's reason. */
    signal?: AbortSignal;
}

/** Whether this load joins the scene frame on screen (state/sceneFrameStore) rather than establishing
 *  one from its own box: the caller's `translate`, else by placement -- a model added beside others
 *  (an overlay, a "replaceSource" that keeps the rest) joins, a replace starts afresh. Decided here,
 *  once, and handed to whichever viewport loads it, so both place a model the same way. */
export function joinsFrame(source: Pick<LoadModelSource, "translate">, treatAsReplace: boolean): boolean {
    return source.translate ?? !treatAsReplace;
}

/** Unload this source's own earlier load, if one is on screen, leaving every other loaded source
 *  (another model, a streamed FEA result, the other LOD's result) untouched. Used by
 *  "replaceSource" instead of `unload_any_source`, whose streaming-FEA branch would `clearScene`. */
// Imported on first use, the same promise after: a fresh `import()` per load waits a turn of the
// task queue each time, which a bulk load pays once per model (see `importLoadModel` in
// plugins/context.ts).
let feaTeardownModule: Promise<typeof import("@/utils/scene/fea/streaming/teardown")> | null = null;
const importFeaTeardown = () =>
    (feaTeardownModule ??= import("@/utils/scene/fea/streaming/teardown").catch((err) => {
        // A chunk that failed to load is asked for again by the next load, not remembered as failed.
        feaTeardownModule = null;
        throw err;
    }));

async function unloadSameSource(sourceName: string | undefined): Promise<void> {
    if (sourceName) modelClosed(sourceName); // one still to come back is replaced as well
    if (!sourceName || !useModelState.getState().loadedSourceNames.has(sourceName)) return;
    const {unload_source_from_scene} = await import("@/utils/scene/handlers/unload_source_from_scene");
    unload_source_from_scene(sourceName);
}

/** Run the actual loader for one resolved URL.
 *
 * `treatAsReplace` is a snapshot, taken once by the caller before any of this source's bytes were
 * fetched, of whether the scene had nothing loaded at all. A "replaceSource" load with nothing to
 * keep behaves exactly as "replace" (a fresh translation, a fresh frame); a "replaceSource" load
 * that finds something already there only unloads its own earlier result and overlays the rest.
 *
 * `ticket`, when given, is checked before this load touches the scene at all (clears it, unloads
 * its own earlier source, or hands bytes to the three.js-free viewport): a "replace"/"replaceSource"
 * load whose window (loadModel, below) has already timed out must not clear or replace anything
 * once it finally gets this far. */
async function loadFrom(
    source: LoadModelSource,
    url: string,
    requestHeaders: Record<string, string> | undefined,
    metrics: ReturnType<typeof beginLoadMetrics>,
    treatAsReplace: boolean,
    ticket?: LoadTicket,
): Promise<THREE.Group | undefined> {
    const {sourceName, placement = "replace"} = source;
    if (ticket?.abandoned) return undefined;
    const isReplaceSource = placement === "replaceSource" && !treatAsReplace;
    // The three.js-free viewport is on screen: it takes the GLB as bytes, and no three.js scene is built.
    if (isNativeViewportActive()) {
        const nativePlacement: "replace" | "overlay" = treatAsReplace ? "replace" : "overlay";
        // `isAbandoned` is checked again right after the fetch, inside `showInNativeViewport`,
        // before it swaps the model in: a replace whose own window (loadModel, below) timed out
        // while this fetch was still in flight must not swap a stale model in once it finally
        // resolves, on a viewport that has no scene graph to remove it from afterwards.
        const show = () =>
            showInNativeViewport(
                url,
                requestHeaders,
                sourceName,
                nativePlacement,
                source.displayName,
                source.posable,
                source.autoFitOverride === false,
                joinsFrame(source, treatAsReplace),
                () => ticket?.abandoned === true,
            );
        if (treatAsReplace) {
            // The scene's one teardown (clear_scene), as a replace takes it on the three.js viewport too.
            const [{duringSceneReplace}, {clearScene}] = await Promise.all([
                import("@/state/sceneReplace"),
                import("@/utils/scene/handlers/clear_scene"),
            ]);
            if (ticket?.abandoned) return undefined;
            await duringSceneReplace(async () => {
                // The viewport swaps the model in place and reads the loaded sources to do it (see
                // `keepLoadedSources`): they are its to end, not the teardown's.
                await changeFor(ticket, () => clearScene({reason: "replace", replacing: true, keepQueuedLoads: true, keepProcedural: true, keepLoadedSources: true}));
                try {
                    await show();
                } catch (e) {
                    // Given up: what is on screen now is not this load's to clear.
                    if (ticket?.abandoned) throw e;
                    // The old model is already off the screen: the loaded sources must not go on
                    // naming it (its checkbox ticked, its eye toggling nothing). The teardown it was
                    // kept from, now.
                    await changeFor(ticket, () => clearScene({reason: "replace failed", replacing: true, keepQueuedLoads: true, keepProcedural: true}));
                    throw e;
                }
            });
        } else if (isReplaceSource) {
            // Only this source's own earlier load goes; a streamed FEA result drawn on another
            // model, another model, and the other LOD's result all stay exactly as they are.
            await unloadSameSource(sourceName);
            await show();
        } else {
            // A result that was shown ends with the model it was drawn on, as on a replace.
            const {clearActiveFeaStreaming} = await importFeaTeardown();
            clearActiveFeaStreaming();
            await show();
        }
        return undefined;
    }
    if (placement === "overlay" || isReplaceSource) {
        if (isReplaceSource) await unloadSameSource(sourceName);
        return await setupModelLoaderAsync({
            modelUrl: url,
            translate: joinsFrame(source, treatAsReplace),
            prepareHook: source.prepareHook,
            sourceName,
            displayName: source.displayName,
            requestHeaders,
            metrics,
            autoFitOverride: source.autoFitOverride,
            sourceUpAxis: source.sourceUpAxis,
            isAbandoned: () => ticket?.abandoned === true,
        });
    }
    // "replace", or "replaceSource" with nothing else loaded (treatAsReplace): behaves exactly
    // like a replace, framed fresh.
    // Dynamic for the same reason the entry points imported it dynamically:
    // replace_model drags in the scene-teardown stack, and the boot path
    // must not pay for it.
    const {replace_model} = await import("@/utils/scene/handlers/update_scene_from_message");
    if (ticket?.abandoned) return undefined;
    // (The scene is cleared before `replace_model` first waits.)
    return await changeFor(ticket, () => replace_model({
        url,
        prepareHook: source.prepareHook,
        sourceName,
        displayName: source.displayName,
        translate: joinsFrame(source, treatAsReplace),
        requestHeaders,
        metrics,
        autoFitOverride: source.autoFitOverride,
        isAbandoned: () => ticket?.abandoned === true,
    }));
}

/** Stream a stored blob in, by a link to the object store first, through the server when that does
 *  not work (utils/scene/storedBlob.ts `readStoredModel`). The LOAD is what is tried again, not only
 *  the download: bytes the store hands over in a state the loader cannot read are read once more
 *  through the server. */
async function loadStoredBlob(
    source: LoadModelSource & {bytes: {from: "storage"; scope: string; glbKey: string}},
    metrics: ReturnType<typeof beginLoadMetrics>,
    treatAsReplace: boolean,
    ticket?: LoadTicket,
): Promise<THREE.Group | undefined> {
    const {scope, glbKey} = source.bytes;
    return await readStoredModel(
        {scope, key: glbKey, published: source.published, prefetched: source.prefetched},
        async (from) => {
            if (from.transport === "held") {
                const objectUrl = URL.createObjectURL(new Blob([from.bytes as BlobPart], {type: "model/gltf-binary"}));
                metrics?.setTransport("blob");
                try {
                    return await loadFrom(source, objectUrl, undefined, metrics, treatAsReplace, ticket);
                } finally {
                    URL.revokeObjectURL(objectUrl);
                    noteDerivedShown(scope, glbKey);
                }
            }
            if (from.transport === "prefetched") return await loadFrom(source, from.url, undefined, metrics, treatAsReplace, ticket);
            metrics?.setTransport(from.transport);
            metrics?.setUrl(from.url);
            return await loadFrom(source, from.url, from.headers, metrics, treatAsReplace, ticket);
        },
        {
            stopped: () => {
                source.signal?.throwIfAborted();
                return ticket?.abandoned === true;
            },
            onFallback: (reason, detail) => {
                if (source.presignFallbackWarning) console.warn(source.presignFallbackWarning, reason, detail ?? "");
                metrics?.setFallbackReason(reason);
            },
        },
    );
}

// A "replace" / "replaceSource" load snapshots `treatAsReplace` (loadAndRegister, below) before it
// fetches a single byte, and registers only after the whole load settles -- a wide window. Two
// such loads started together on an EMPTY scene (e.g. superimpose) would each find the registry
// empty and both take the full "replace" path; `setLoadedSourceName` (loadAndRegister) "opens a
// fresh session", and whichever finished last would simply erase the other's name, though its
// model is still in the scene. Serializing them -- the second starts only once the first has
// registered -- fixes that, since by then the registry is no longer empty for it to mistake for a
// first load.
let replaceQueue: Promise<unknown> = Promise.resolve();
/** The replace/replaceSource loads that have not settled, those still waiting for their turn included. */
const unsettled = new Set<LoadTicket>();

// A "replace" waits this long for the loads before it. Then it takes their place: it empties the scene anyway, so
// all of them are given up (an object store this browser cannot reach must not hold it for as long as a window
// allows). A "replaceSource" keeps what they load, and waits for as long as their windows are open.
const QUEUE_WAIT_MS = 30_000;

// The window of a replace/replaceSource load, from when it begins: without one a load that never settles would keep
// `sceneReplacing()` true (state/sceneReplace.ts) and the loads behind it waiting for the rest of the session. A
// ticket with a window of its own (a renderer switch loading the models again) has that instead. Bytes the viewer
// has already get none: nothing is fetched that could hang, only work that takes as long as the model is large.
const LOAD_WINDOW_MS = 30_000;

/** Resolves when the loads before this "replace" have settled, or have been given up for it. */
async function takePlace(settled: Promise<unknown>, before: readonly LoadTicket[], sourceName: string): Promise<void> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    const waited = new Promise<"waited">((resolve) => {
        timer = setTimeout(resolve, QUEUE_WAIT_MS, "waited");
    });
    const first = await Promise.race([settled, waited]);
    clearTimeout(timer);
    if (first !== "waited") return;
    console.warn(`[loadModel] a queued replace/replaceSource load has not settled after ${QUEUE_WAIT_MS}ms; replacing it`, sourceName || "(unnamed)");
    for (const ticket of before) if (unsettled.has(ticket)) ticket.giveUp(new NotWanted("replaced"));
}

/**
 * Load one model into the scene and register it on the model session.
 *
 * Returns the group it added, or undefined when the loader produced none (a replace with no
 * scene yet, or the three.js-free viewport). Rejects when the load failed, and as soon as it is
 * given up (`ticket`, ./loadTicket.ts): then nothing of it is registered or left in the scene,
 * whenever it settles. Load metrics are recorded and, on a throw, failed before the error is
 * re-raised to the caller's own handler.
 *
 * A replace runs, registration included, inside `duringSceneReplace` (state/sceneReplace). The
 * teardown empties the loaded sources and the new one is registered only after the loader returns
 * (below): ending the replace window before that registration left the scene "empty" at the moment
 * the replace ended, and the rule that sends the camera home on an emptied scene
 * (cameraHomeOnEmpty) reset the user's view on every compile that showed its result.
 */
export async function loadModel(source: LoadModelSource, ticket = new LoadTicket()): Promise<THREE.Group | undefined> {
    const placement = source.placement ?? "replace";
    if (placement !== "replace" && placement !== "replaceSource") return await ticket.run(() => loadAndRegister(source, ticket));
    // "replaceSource" runs inside the same window as "replace": on a scene with nothing else
    // loaded it unloads down to empty too (see treatAsReplace below), and cameraHomeOnEmpty must
    // not take that moment for the user clearing the scene.
    //
    // Chained onto the queue (above) rather than run directly: an earlier replace/replaceSource
    // still in flight must finish -- registration included -- before this one's own
    // `treatAsReplace` snapshot is taken, whatever its own result.
    const turn = placement === "replace" ? takePlace(replaceQueue, [...unsettled], source.sourceName) : replaceQueue;
    const windowMs = source.bytes.from === "bytes" ? undefined : LOAD_WINDOW_MS;
    unsettled.add(ticket);
    const run = ticket
        .orGivenUp(turn)
        .then(() => duringSceneReplace(() => ticket.run(() => loadAndRegister(source, ticket), windowMs)))
        .finally(() => unsettled.delete(ticket));
    // One given up while it waits is no reason for the next to begin earlier. The ORIGINAL caller
    // still awaits `run` itself, unswallowed, below.
    replaceQueue = turn.then(() => run).catch(() => undefined);
    return await run;
}

/** A load that joins the frame on screen holds it until the model is registered: its own teardown (a
 *  replace's clear, a "replaceSource" unloading its earlier result) would otherwise release the frame
 *  it is about to be placed in, and the model would shift under a still camera. */
async function loadAndRegister(source: LoadModelSource, ticket?: LoadTicket): Promise<THREE.Group | undefined> {
    const release = joinsFrame(source, treatsAsReplace(source)) && sceneOffset() ? pinSceneFrame(`loading ${source.sourceName || "a model"}`) : null;
    try {
        return await loadAndRegisterInFrame(source, ticket);
    } finally {
        release?.();
    }
}

/** Snapshotted before any of a load's bytes are fetched: a "replaceSource" load that finds the scene
 *  already empty behaves exactly like "replace" (fresh frame) rather than unloading-then-overlaying
 *  onto nothing. Not while models are on their way back (a renderer switch): it is empty for the moment. */
function treatsAsReplace(source: LoadModelSource): boolean {
    const placement = source.placement ?? "replace";
    return placement === "replace" || (placement === "replaceSource" && useModelState.getState().loadedSourceNames.size === 0 && !modelReplayRunning());
}

async function loadAndRegisterInFrame(source: LoadModelSource, ticket?: LoadTicket): Promise<THREE.Group | undefined> {
    const {sourceName, bytes} = source;
    const treatAsReplace = treatsAsReplace(source);
    const stored = bytes.from === "storage";
    const metrics = (source.metrics ?? stored)
        ? beginLoadMetrics({
              scope: stored ? bytes.scope : scopeUrlPart(useScopeStore.getState().current),
              key: stored && !source.published ? bytes.glbKey : sourceName,
              sourceName,
              transport: "unknown",
          })
        : null;

    // A load whose window has already timed out (checked again below, after the loader returns,
    // and inside loadFrom/loadStoredBlob at each async gap) registers nothing and leaves no trace
    // but a failed metrics entry -- the scene it would have touched is whatever the NEXT load left.
    const abandon = (): undefined => {
        metrics?.fail("superseded");
        return undefined;
    };

    let group: THREE.Group | undefined;
    let objectUrl: string | null = null;
    const native = isNativeViewportActive();
    try {
        if (bytes.from === "storage") {
            group = await loadStoredBlob({...source, bytes}, metrics, treatAsReplace, ticket);
        } else if (bytes.from === "bytes") {
            if (ticket?.abandoned) return abandon();
            objectUrl = URL.createObjectURL(
                new Blob([bytes.bytes], {type: "model/gltf-binary"}),
            );
            group = await loadFrom(source, objectUrl, undefined, metrics, treatAsReplace, ticket);
        } else {
            if (ticket?.abandoned) return abandon();
            group = await loadFrom(source, bytes.url, bytes.headers, metrics, treatAsReplace, ticket);
        }
    } catch (e) {
        metrics?.fail(
            e instanceof Error ? e.message : String(e),
            e instanceof Error ? e.stack : undefined,
        );
        throw e;
    } finally {
        if (objectUrl) URL.revokeObjectURL(objectUrl);
    }
    // A model that joins those on screen under a name that is listed: another source of that name leaves for it (below).
    const replaced = sourceName && !treatAsReplace && useModelState.getState().loadedSourceNames.has(sourceName)
        ? {drop: (await import("@/utils/scene/handlers/unload_source_from_scene")).drop_replaced_source, source: shownSource(sourceName), group: loadedSourceGroups.get(sourceName) ?? null}
        : null;
    // The loader itself (a GLTF parse, a slow native-viewport show) is where a load is most likely
    // to cross into its own timeout: re-checked once more, after it returns, before this group
    // reaches the scene's registry at all. `setupModelLoaderAsync`/`replace_model` already added
    // the group to `main_scene` by the time this runs (see loadFrom): removing it first, before
    // disposing its GPU resources, is what actually keeps a late load off screen -- `disposeObject3D`
    // frees textures/geometries but never touches the scene graph, so without this the group stayed
    // a (disposed, re-uploaded-on-next-render) sibling of whatever the next load put there.
    if (ticket?.abandoned) {
        group?.removeFromParent();
        disposeObject3D(group);
        return abandon();
    }
    // What is in the scene under the name is this model from here on, and not before: a load that fails or
    // is given up leaves what was there, with its mark. A file from disk is loaded from its bytes, so what
    // was read from storage or sent by the server is none.
    if (sourceName && !source.sharedCopy && bytes.from !== "bytes") noteStoredSource(sourceName);
    else if (sourceName) noteSharedCopy(sourceName, source.sharedCopy === true);
    // Remembered so that a switch to the other viewport can load the same models there.
    recordModelLoad(source);

    // Register the source on the model session. Order matters on a replace:
    // setLoadedSourceName opens a fresh session (dropping any prior overlay
    // set's group refs), so it must run BEFORE this model's group is
    // registered — otherwise the group we just registered is cleared, leaving
    // the model in loadedSourceNames with no group and thus a non-toggleable
    // eye in the loaded-models list (couldn't hide the original under an
    // overlay).
    //
    // An unnamed source (a websocket frame that carried no filename) registers
    // nothing: there would be no key to unload or toggle it by.
    const ms = useModelState.getState();
    changeFor(ticket, () => {
        if (treatAsReplace && sourceName) ms.setLoadedSourceName(sourceName);
        if (group && sourceName) ms.registerLoadedSource(sourceName, group);
        // The three.js-free viewport took the model and built no group: the source is loaded all the same.
        // (Asked before the load as well: if that viewport failed meanwhile, the three.js one that comes up
        // loads what is listed.)
        else if (!group && sourceName && (native || isNativeViewportActive())) ms.registerLoadedSourceName(sourceName);
    });
    if (replaced && sourceName && shownSource(sourceName) !== replaced.source) replaced.drop(sourceName, replaced.group);
    // Whoever places this model's nodes places them in the model that is here now.
    refreshModelPoses();
    // A model opened directly lands opaque; give it the current Topology view (a no-op in Default).
    void import("@/utils/scene/topologyTransparentView").then(({reapplyTopologyTransparentView}) =>
        reapplyTopologyTransparentView(),
    );
    // The take-off the conversion wrote beside this model's GLB, for the model that is now the
    // ACTIVE one -- which is the question the Stats and Take-off panels answer. Keyed on that
    // rather than on `placement`: the storage browser loads every file as an "overlay" (it keeps
    // what is already in the scene), so a replace-only rule fetched a take-off for almost
    // nothing. Fire-and-forget: statistics never hold up a load, and a model with no sidecar
    // (an FEA result, a big source the conversion did not take off) simply has none.
    if (stored && !source.published && sourceName && useModelState.getState().loadedSourceName === sourceName) {
        void useStatsStore
            .getState()
            .fetchModelStats(bytes.scope, "", bytes.glbKey)
            .catch(() => undefined);
    }
    return group;
}
