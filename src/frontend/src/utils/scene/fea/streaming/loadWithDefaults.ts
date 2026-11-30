// FEA streaming: the toggle entry point.
//
// Owns: turning a source name into a load -- fetch (or bake and poll) the
// manifest, mirror the bake's queue lifecycle into the conversion toast, pick
// the opening field and reduction, run the load with the toast following its
// stages, and fire the plugin result-sidecar loaders once the geometry is in.
// Abort from the toast's Kill is honoured through the manifest poll and the
// load's own signal. Holds no state: the toast row is the conversion store's.
//
// Inputs: the load function (injected, so this module does not import the
// loader it feeds), the source name, the scope store, the FEA and files
// capabilities, and the conversion store.

import {capabilities} from "@/services/capabilities";
import type {FeaCapability} from "@/services/capabilities/types";
import {planExecution, runWithFallback} from "@/services/compute/executionPolicy";
import {sourceQualifier} from "@/services/compute/executionPolicyModel";
import {refreshAccessIfStale} from "@/services/compute/workerAccess";
import {isWasmFeaSource} from "@/services/conversion/wasmSupport";
import {isFinishedManifest} from "@/services/conversion/preliminaryManifests";
import type {FeaManifest, ScopeUrl} from "@/services/viewerApi";
import type {SidecarFetcher} from "@/plugins/registry";
import {useConversionStore} from "@/state/conversionStore";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import type {LoadFeaStreaming} from "./types";
import {trackFeaLoad} from "./inFlightLoads";
import {feaOpening} from "./meshFirst";

/** The "fea_bake" plan for ``sourceName``: Pyodide where the browser can bake it
 * (the same rule as conversion/index.ts feaBakePlan, which this module does not
 * import), the worker as the policy orders. */
function feaBakePlan(sourceName: string) {
    return planExecution("fea_bake", sourceQualifier(sourceName), (engine) =>
        engine === "pyodide" ? isWasmFeaSource(sourceName) : engine === "worker",
    );
}

/** Bake ``sourceName`` in the browser unless its finished manifest is already stored
 * (``_derived/<source>.fea/fea.manifest.json``, where both bakes write it).
 * ``onPartial``: each preliminary manifest the browser bake uploads -- the model
 * first, then a field at a time -- exactly as the worker bake's manifest poll hands
 * them on, so the model is on screen while the bake runs. */
async function bakeInBrowserUnlessStored(
    scope: ScopeUrl,
    sourceName: string,
    onPartial?: (manifest: FeaManifest) => void | Promise<void>,
): Promise<void> {
    const clean = sourceName.replace(/^\/+|\/+$/g, "");
    try {
        const stored = await capabilities.files.fetchBlob(scope, `_derived/${clean}.fea/fea.manifest.json`);
        if (isFinishedManifest(stored)) return;
    } catch {
        // Not stored yet: bake it.
    }
    const {convertViaPyodideFeaBake} = await import("@/services/conversion/pyodidePipeline");
    await convertViaPyodideFeaBake(scope, sourceName, {onPartial});
}

/** Toggle entry point: fetch the manifest, pick sensible defaults
 * (first field, default reduction, step 0, factor 1), and run
 * ``load_fea_streaming``. The user then refines via SimulationControls
 * — they no longer have to step through a modal picker.
 *
 * Returns silently on a manifest with no fields; the storage row
 * stays unchecked-but-toggled which the user can interpret as
 * "nothing renderable in this file".
 *
 * ``fea``: the transport's FEA capability (the selected one by default; tests
 * pass their own). */
export async function loadFeaWithDefaults(
    load: LoadFeaStreaming,
    sourceName: string,
    fea: FeaCapability = capabilities.fea,
): Promise<void> {
    if (!fea.supports("fetchManifest") || !fea.supports("fieldFetchers")) {
        throw new Error("This transport cannot serve streamed FEA results");
    }
    const scope = scopeUrlPart(useScopeStore.getState().current);
    // Route the bake by the policy as it is now, not as it was when the page loaded.
    if (fea.transport === "rest") await refreshAccessIfStale();

    // Mirror the FEA bake's queue lifecycle into the global
    // conversion store so the bottom-right ConversionProgress toast
    // shows queue + bake progress for SIF / RMED files the same way
    // it does for CAD-GLB conversions. Without this hook the SIF
    // path is silent: feaManifestPoll only fires its onProgress
    // callback, which by default has no consumer. Store key follows
    // serverPipeline.ts's ``${sourceKey}::${target}`` convention so
    // duplicate keys can't collide with a CAD conversion of the same
    // source (different target).
    const convStore = useConversionStore.getState();
    const storeKey = `${sourceName}::fea`;
    const startedAt = Date.now();
    // Seed the entry as ``queued`` immediately so the toast appears
    // for the gap between click and the first server progress event.
    // The 202 response from feaManifest fills in the real jobId on
    // the next tick.
    convStore.setJob(storeKey, {
        sourceKey: storeKey,
        jobId: "",
        derivedKey: "",
        status: "queued",
        progress: 0,
        stage: "queuing fea bake",
        error: null,
        startedAt,
    });

    // AbortController + store subscription so the user clicking Kill
    // in the toast actually stops the manifest poll. ConversionProgress
    // calls clearJob() after the cancel endpoint resolves; that drops
    // the row from the store, our subscriber fires .abort(), and the
    // poll loop's signal.aborted check throws AbortError on the next
    // tick. Without this the poll keeps ticking every 600 ms and the
    // onProgress callback re-inserts the toast row 600 ms after the
    // user dismissed it (the "flash, comes back" UX bug).
    const controller = new AbortController();
    const unsubscribeToast = useConversionStore.subscribe((state, prev) => {
        if (prev.jobs[storeKey] && !state.jobs[storeKey]) {
            controller.abort();
        }
    });
    // And when the scene is emptied under the load (the source unchecked in Storage, Remove all,
    // a scope switch): a later manifest would otherwise open the result again on the empty scene.
    // Its toast row goes with it, as a Kill's does.
    const untrack = trackFeaLoad(() => {
        controller.abort();
        useConversionStore.getState().clearJob(storeKey);
    });
    const unsubscribe = () => {
        unsubscribeToast();
        untrack();
    };

    // The toast covers three phases: queue+convert (server-side bake,
    // polled by feaManifest) → mesh-load (client fetches GLB + sidecars)
    // → render (apply field, install warp). We map them into one 0..1
    // progress bar so the user sees uninterrupted motion: the manifest
    // poll fills 0..0.55, the load_fea_streaming stages map into
    // 0.55..1.0. Keeping the row alive through all three is what makes
    // the load survive the user dismissing the storage panel — the
    // async chain itself runs to completion regardless of UI mount
    // state, but only this toast tells the user that.
    const MANIFEST_PROGRESS_CEILING = 0.55;

    // Mesh first: a running bake ships the mesh and a preliminary manifest long
    // before it ends, then the fields as they land. Each one is loaded as it comes
    // -- the model is on screen while the bake runs -- and the toast keeps showing
    // the bake. Once something is painted, a later manifest (more fields, or the
    // final one) keeps what the user is looking at (meshFirst.ts).
    let partialShown = false;
    const opening = (m: FeaManifest) => feaOpening(m, sourceName, partialShown, useFeaAnimationStore.getState());
    const loadPartial = async (partial: FeaManifest) => {
        if (controller.signal.aborted) return;
        const open = opening(partial);
        await load({
            sourceName,
            manifest: partial,
            fieldName: open.field ? open.field.name_canonical : null,
            stepIndex: open.stepIndex,
            reduction: open.reduction,
            displacementScale: open.displacementScale,
            sliderFactor: 1,
            signal: controller.signal,
        });
        partialShown = true;
    };

    let manifest: FeaManifest;
    try {
        // The execution policy's "fea_bake" order: a source the browser can bake is
        // baked here first when Pyodide comes before the worker (its tree uploaded
        // before the manifest is asked for, so the request finds it stored instead
        // of queueing a worker bake); a failed browser bake falls back to the worker
        // when the policy lists it next. Without a REST transport (nothing to upload
        // to) the transport serves the manifest itself.
        // (An empty plan -- the policy allows nothing that can bake it -- throws.)
        const plan = fea.transport === "rest" ? feaBakePlan(sourceName) : null;
        let runOnWorker = false;
        if (plan) {
            const {engine} = await runWithFallback(
                plan,
                {
                    pyodide: async () => {
                        await bakeInBrowserUnlessStored(scope, sourceName, (partial) => loadPartial(partial));
                        return null;
                    },
                    // The manifest request below runs the worker bake.
                    worker: async () => null,
                },
                {label: `fea_bake ${sourceName}`},
            );
            runOnWorker = engine === "worker" && plan.browserPath;
        }
        manifest = await fea.fetchManifest(scope, sourceName, {
            runOnWorker,
            signal: controller.signal,
            onPartial: (partial) => loadPartial(partial),
            onProgress: ({jobId, stage, progress, status}) => {
                // Race guard: if the user cleared the row between
                // .abort() and AbortError actually propagating up the
                // poll loop, don't resurrect it.
                if (!useConversionStore.getState().jobs[storeKey]) return;
                convStore.setJob(storeKey, {
                    sourceKey: storeKey,
                    jobId,
                    derivedKey: "",
                    status,
                    progress: progress * MANIFEST_PROGRESS_CEILING,
                    stage,
                    error: null,
                    startedAt,
                });
            },
        });
        if (!manifest) {
            convStore.clearJob(storeKey);
            return;
        }
        // Fire registered plugin result-sidecar loaders once the FEA geometry is
        // loaded — the FEA path does its own scene setup and bypasses
        // setupModelLoader (the CAD/GLB run-point), so without this a plugin's
        // sidecar (e.g. a code-check result next to the FEA manifest) never loads.
        // Core names no plugin; the fetcher is rooted at the same _derived/<src>.fea/
        // dir the mesh + field blobs come from. Best-effort — never breaks the load.
        const fireResultSidecarLoaders = () => {
            try {
                const {fetcher, rangeFetcher} = fea.fieldFetchers(scope, sourceName);
                const feaPrefix = `_derived/${sourceName.replace(/^\/+/, "")}.fea/`;
                // A query on a relative key (`withCacheBust`'s `?v=`) is a URL's, not part of the blob's
                // name: it stays on `url` and is dropped from the key the blob is read by.
                const keyOf = (rel: string) => rel.split("?")[0];
                const queryOf = (rel: string) => (rel.includes("?") ? rel.slice(rel.indexOf("?") + 1) : "");
                const sidecar: SidecarFetcher = {
                    url: (rel) => {
                        const url = capabilities.files.blobUrl(scope, feaPrefix + keyOf(rel).replace(/^\/+/, ""));
                        const query = queryOf(rel);
                        return query ? `${url}${url.includes("?") ? "&" : "?"}${query}` : url;
                    },
                    json: async (rel) =>
                        JSON.parse(new TextDecoder().decode(new Uint8Array(await fetcher(keyOf(rel))))),
                    bytes: async (rel, range) =>
                        range ? (await rangeFetcher(keyOf(rel), range.start, range.end)).buf : fetcher(keyOf(rel)),
                };
                // Imported when a load gets here: the plugin registry it reads is not this loader's
                // to pull in (it brings the model cache's worker with it).
                void import("@/plugins/sidecarLoaders")
                    .then(({runResultSidecarLoaders}) => runResultSidecarLoaders({manifest, fetcher: sidecar, scope, sourceName}))
                    .catch((err) => console.warn("[fea] plugin result-sidecar loaders failed (non-fatal)", err));
            } catch (err) {
                console.warn("[fea] plugin result-sidecar loaders failed (non-fatal)", err);
            }
        };
        if (!Array.isArray(manifest.fields) || manifest.fields.length === 0) {
            // No result fields — a design-model FEM mesh (.inp/.fem/.med) or a results deck
            // whose nodal output was all filtered out. Load the geometry field-lessly: mesh +
            // beam-solids + selection wiring, no coloring / warp / step animation.
            await load({
                sourceName,
                manifest,
                fieldName: null,
                stepIndex: 0,
                reduction: null,
                onStage: (stage, progress) => {
                    if (!useConversionStore.getState().jobs[storeKey]) return;
                    const overall =
                        MANIFEST_PROGRESS_CEILING + progress * (1 - MANIFEST_PROGRESS_CEILING);
                    convStore.setJob(storeKey, {
                        sourceKey: storeKey, jobId: "", derivedKey: "", status: "running",
                        progress: overall, stage, error: null, startedAt,
                    });
                },
            });
            convStore.setJob(storeKey, {
                sourceKey: storeKey, jobId: "", derivedKey: "", status: "done",
                progress: 1, stage: "ready", error: null, startedAt,
            });
            fireResultSidecarLoaders();
            return;
        }
        // The field a fresh load opens on; null opens the mesh only. See
        // defaultResultField: displacement first, never a model property.
        // (After preliminary manifests: what the user has open stays open.)
        const open = opening(manifest);
        await load({
            sourceName,
            manifest,
            fieldName: open.field ? open.field.name_canonical : null,
            stepIndex: open.stepIndex,
            reduction: open.reduction,
            displacementScale: open.displacementScale,
            sliderFactor: 1,
            signal: controller.signal,
            onStage: (stage, progress) => {
                if (!useConversionStore.getState().jobs[storeKey]) return;
                const overall =
                    MANIFEST_PROGRESS_CEILING
                    + progress * (1 - MANIFEST_PROGRESS_CEILING);
                convStore.setJob(storeKey, {
                    sourceKey: storeKey,
                    jobId: "",
                    derivedKey: "",
                    status: "running",
                    progress: overall,
                    stage,
                    error: null,
                    startedAt,
                });
            },
        });
        // Mark done so the toast self-removes (ConversionProgress
        // filters out done jobs). All three phases completed.
        convStore.setJob(storeKey, {
            sourceKey: storeKey,
            jobId: "",
            derivedKey: "",
            status: "done",
            progress: 1,
            stage: "ready",
            error: null,
            startedAt,
        });
        fireResultSidecarLoaders();
        // The stored cases the bake left out, baked in the background now that the model is
        // on screen (where the policy and the browser allow; see feaBackgroundBake.ts).
        if (fea.transport === "rest") {
            void import("@/services/fea/feaBackgroundBake")
                .then(({startBackgroundBakeFor}) => startBackgroundBakeFor(manifest, {scope, sourceKey: sourceName}))
                .catch((err) => console.warn("[fea] background bake not started", err));
        }
    } catch (err) {
        if (err instanceof DOMException && err.name === "AbortError") {
            // User cancelled (or server-side cancel via the kill
            // endpoint). The store row is already gone by the time
            // we get here; don't surface an error toast for an
            // explicitly-requested abort.
            return;
        }
        const msg = err instanceof Error ? err.message : String(err);
        convStore.setJob(storeKey, {
            sourceKey: storeKey,
            jobId: "",
            derivedKey: "",
            status: "error",
            progress: 0,
            stage: "failed",
            error: msg,
            startedAt,
        });
        throw err;
    } finally {
        unsubscribe();
    }
}
