// Streaming-FEA loads: the orchestrator.
//
// Owns: the order of one load -- validate the request and tag its colour
// owner, open the session for a new source and attach its sidecars, resolve
// the warp source, paint the field, link the wireframes, re-apply the view
// preferences, sync the controls and legend, hand the landing to the colour
// owner, and register the step callback. Everything it calls lives in
// fea/streaming/, one module per concern; this file is the sequence and the
// facade. Every export the rest of the viewer imports from here is either
// defined below or re-exported from the package, so no importer had to
// move. Holds no state: the session handle is `feaSession` on the model
// session, resolved once per load.

import {prefetchCase, resolveCase, resolveEnvelope} from "@/services/fea/feaCaseResolver";
import {ensureResultLook} from "../fea/threeResultLook";
import {caseManifestView, isCaseRef} from "@/services/fea/feaStepRef";
import {
    hasLazyCases,
    legendScopeFor,
    mergeCaseSteps,
    nextCaseToPrefetch,
    slotCount,
    slotRef,
} from "../fea/caseSteps";
import {applyDummyMassVisibility} from "../fea/dummyMassVisibility";
import {isPropertyField} from "../fea/propertyColors";
import {capabilities} from "@/services/capabilities";
import {CORE_PANEL_IDS, isPanelOpen, revealUnasked} from "@/layout/panelActions";
import {useFeaAnimationStore} from "@/state/feaAnimationStore";
import {
    noteFieldSourceLoaded,
    sceneColorOwner,
    requestingSceneColorOwner,
} from "../fea/modeSceneColor";
import type {FeaSessionHandle} from "@/state/modelSession";
import {feaSession as session, feaSourceScope} from "../fea/streaming/session";
import {registerManifestStores} from "../fea/streaming/manifestStores";
import {openFeaSession} from "../fea/streaming/sessionSetup";
import {linkLineMorphToMesh, resolveWarpSource} from "../fea/streaming/warp";
import {syncResultSession} from "../fea/streaming/legendSync";
import {loadFeaWithDefaults} from "../fea/streaming/loadWithDefaults";
import type {ApplyStepOptions, LoadFeaStreamingArgs} from "../fea/streaming/types";
import {requestStep} from "../fea/streaming/stepQueue";
import {loadFeaOnLayers} from "../fea/streaming/layerSession";
import {isNativeViewportActive, useNativeViewport} from "@/viewport/native/nativeModel";
import {waitForViewport} from "@/state/viewerRuntime";
import {useModelState} from "@/state/modelState";
import {replacedByResult} from "@/components/viewer/sceneHelpers/loadedModelJournal";
import {noteStoredSource} from "@/utils/groups/localSources";
import {preloadFrames, prefetchFieldSteps, upcomingSteps} from "../fea/streaming/prefetch";
import {framesKey, noteOrdinaryPaint, recordPlayedFrame, showRecordedFrame} from "../fea/streaming/frameRecording";
import {FEA_STEP_CACHE} from "@/services/fea/stepCache";
import {isTimeHistory} from "../fea/timeHistory";
import {paintElemField} from "../fea/streaming/paintElemField";
import {paintNodeField} from "../fea/streaming/paintNodeField";
import {followShownRange, notePaintedShown} from "../fea/streaming/shownRangeRepaint";
import {followEdgeVisibility} from "../fea/streaming/edgeVisibility";
import {addThreeModelBox} from "@/utils/scene/threeModelBox";
import {fetchBeamSolidWarpSidecar, tryLoadBeamSolids} from "../fea/streaming/beamSolids";
import {installElementEdges} from "../fea/streaming/elementEdges";
import {refreshUndeformedGhost, setFeaResultColorsVisible, syncFeaOverlayVisibility} from "../fea/streaming/visibility";

export {
    feaSourceScope,
    getActiveFeaMesh,
    getActiveFeaSelectedRangeIds,
    hasBeamSolids,
    setActiveFeaSelectedRangeIds,
} from "../fea/streaming/session";
export {clearActiveFeaStreaming} from "../fea/streaming/teardown";
export {
    feaElementEdgesVisible,
    hasFeaElementEdges,
    refreshUndeformedGhost,
    setBeamSolidsVisible,
    setFeaElementEdgesVisible,
    setFeaResultColorsVisible,
    setFeaResultPointMarkersVisible,
    setFeaUndeformedGhost,
    syncFeaOverlayVisibility,
} from "../fea/streaming/visibility";

// The slot the step callback last asked for: tells a walk through the list
// (prefetch the next combination) from a jump (prefetch nothing).
let lastAppliedSlot: number | null = null;
// The (source, field) the last playback frame fully synced the controls and legend
// for. While it matches, a playback frame only repaints (see
// LoadFeaStreamingArgs.playback); any other load clears it, so the first frame
// after a change -- a new colormap mid-play, a field switch -- syncs again.
let playbackSyncedFor: string | null = null;
// The running "load every frame" job, and what it is loading. A load of anything
// else stops it; asking again for the same field is a no-op.
let preload: {key: string; abort: AbortController} | null = null;

/** Load the mesh GLB, fetch the chosen field's blob, and apply the
 * (component, step) selection. Subsequent calls for the same source
 * + field skip the network and just swap the step. */
/** The beam-solid mesh of `manifest`, when the bake shipped one, attached to the
 *  session's result mesh with its warp mapping. Optional -- only manifests baked
 *  from SIF/SIN sources with section info carry it. Attached as a child of the
 *  main mesh so it inherits the FEA root parent and gets disposed alongside the
 *  main mesh on scene swap. Visibility is driven by ``beamSolidsVisible`` in
 *  feaAnimationStore. */
async function attachBeamSolids(
    active: FeaSessionHandle,
    fetcher: Parameters<typeof tryLoadBeamSolids>[0],
    sourceName: string,
    manifest: Parameters<typeof tryLoadBeamSolids>[2],
): Promise<void> {
    const beamSolidsVisible = useFeaAnimationStore.getState().beamSolidsVisible;
    const beamSolid = await tryLoadBeamSolids(fetcher, sourceName, manifest, beamSolidsVisible, active.basePositions);
    if (!beamSolid) return;
    ensureResultLook(beamSolid.mesh);
    active.mesh.add(beamSolid.mesh);
    // Part of the model on screen: section planes that exist cut it from its first frame.
    beamSolid.mesh.updateWorldMatrix(true, false);
    addThreeModelBox(beamSolid.mesh);
    active.beamSolidMesh = beamSolid.mesh;
    active.beamSolidBasePositions = beamSolid.basePositions;
    // The source-numbered index, for the element-edge overlay built when the
    // solids first show (an element field swaps in an expanded index first).
    beamSolid.mesh.userData.__sourceIndex = beamSolid.mesh.geometry.getIndex()?.array ?? null;
    // The compact artefact expands into its own warp triple -- same (node0, node1,
    // t) AFBV carried, computed from the frames and the node positions instead of
    // shipped per vertex. Only a manifest that still points at the GLB has a
    // sidecar to fetch. The solids' own element edges are built from their
    // triangles when they first show (beamSolidEdges.ts).
    const warp = beamSolid.warp ?? await fetchBeamSolidWarpSidecar(fetcher, manifest, beamSolid.basePositions);
    if (warp) active.beamSolidWarp = warp;
}

// The result whose manifest was last put into the stores for a load on result layers.
let layerResultRegistered: {sourceName: string; manifest: unknown} | null = null;

/** What the manifest says about a result drawn through result layers, into the stores the
 *  three.js loader fills too: its sets (the Scene tree's rows, isolating by set), the dummy-mass
 *  beams and the FEA input concepts. Once per result, not per step. The CAD lineage is left out:
 *  it is kept against a three.js object. */
async function registerLayerResult(args: LoadFeaStreamingArgs): Promise<void> {
    const {sourceName, manifest} = args;
    if (layerResultRegistered?.sourceName === sourceName && layerResultRegistered.manifest === manifest) return;
    layerResultRegistered = {sourceName, manifest};
    const {fetcher, cacheKey} = capabilities.fea.fieldFetchers(feaSourceScope(sourceName), sourceName);
    await registerManifestStores({manifest, sourceName, feaRoot: null, fetcher, cacheKey, sceneless: true});
    const {followLayerIsolation} = await import("../fea/layerIsolation");
    followLayerIsolation();
}

/** The load on a viewport that has no three.js scene to load into: the result is drawn through
 *  the viewport's result layers (fea/streaming/layerSession). What surrounds a load is the same:
 *  the source named as the loaded model, the Simulation panel shown for a result. */
async function loadOnResultLayers(args: LoadFeaStreamingArgs): Promise<void> {
    await loadFeaOnLayers(args, {reload: load_fea_streaming});
    // The result took the place of whatever model the viewport was handed.
    if (useNativeViewport.getState().model) useNativeViewport.setState({model: null});
    const ms = useModelState.getState();
    // (a copy or a file from disk may have been shown under that very name: gone, with every other model)
    const inItsPlace = noteStoredSource(args.sourceName);
    if (inItsPlace) replacedByResult();
    if (inItsPlace || ms.loadedSourceName !== args.sourceName) ms.setLoadedSourceName(args.sourceName);
    if (args.fieldName != null && resultsOnScreen() && !isPanelOpen(CORE_PANEL_IDS.simulation)) revealUnasked(CORE_PANEL_IDS.simulation);
    // After the source is named: naming it empties what the previous model put in these stores.
    await registerLayerResult(args);
}

/** Whether the result view is the one on screen: no mode owns the scene colouring
 *  (`modeSceneColor`). A result loaded under another mode (Build, Inspect, Capacity,
 *  Convert) opens none of the result panels there; they are Results'. */
const resultsOnScreen = (): boolean => sceneColorOwner() === null;

export async function load_fea_streaming(args: LoadFeaStreamingArgs): Promise<void> {
    // `ada view` / FEAResult.show() opens the source as the viewer connects, which can be before
    // either viewport has mounted: which path this takes is only known once one of them is up.
    await waitForViewport(isNativeViewportActive);
    if (isNativeViewportActive()) return loadOnResultLayers(args);
    // The mesh, field and sidecar blobs are read from a bake, which only a
    // transport that serves FEA manifests and their files can do (REST, or the
    // websocket after FEAResult.show() registered one).
    if (!capabilities.fea.supports("fetchManifest") || !capabilities.fea.supports("fieldFetchers")) {
        throw new Error("This transport cannot serve streamed FEA results");
    }
    const {sourceName, manifest, fieldName, stepIndex, reduction, onStage, signal, playback = false} = args;
    const playbackKey = `${sourceName}\u0000${fieldName ?? ""}\u0000${reduction ?? ""}`;
    if (!playback) playbackSyncedFor = null;
    // Who this load paints for, taken NOW rather than when it lands: an owning
    // mode entered while the fetch is in flight must not be credited with a
    // field the user picked before it, and a mode's own repaint stays its own
    // if the user leaves before it lands.
    const colorOwner = requestingSceneColorOwner(sourceName);
    const displacementScale = args.displacementScale ?? 1;
    const {sliderFactor} = args;
    const colormap =
        args.colormap ?? useFeaAnimationStore.getState().colormap;
    const stage = (label: string, progress: number) => {
        if (onStage) onStage(label, progress);
    };
    const throwIfAborted = () => {
        if (signal?.aborted) {
            throw new DOMException("load_fea_streaming aborted", "AbortError");
        }
    };

    if (!manifest || !Array.isArray(manifest.fields)) {
        throw new Error(
            "load_fea_streaming: manifest is missing or has no fields array",
        );
    }
    // fieldName == null is the field-less mesh path (design-model FEM): no field to resolve.
    const field =
        fieldName == null ? null : manifest.fields.find((f) => f.name_canonical === fieldName) ?? null;
    // Slots: the field's stored steps, then (bake_version 4) the load
    // combinations the bake left to compute on request. See fea/caseSteps.ts.
    const nSlots = field ? slotCount(manifest, field) : 0;
    if (fieldName != null) {
        if (!field) {
            throw new Error(`field ${fieldName} not found in manifest`);
        }
        if (stepIndex < 0 || stepIndex >= nSlots) {
            throw new Error(
                `step index ${stepIndex} out of range (0..${nSlots - 1})`,
            );
        }
    }

    // The scope the open model came from when this repaints it, the browsing
    // scope for a new source. See feaSourceScope.
    const scope = feaSourceScope(sourceName);
    // One fetcher + cache key for every storage-layer call below, from the
    // transport: REST reads the bake-job storage (`_derived/<src>.fea/<filename>`,
    // `makeViewerApiFetcher`), the websocket reads the bake `FEAResult.show()`
    // registered with the local server. Downstream helpers stay storage-agnostic,
    // which is also what lets paradoc-embed plug in its own fetcher.
    const {fetcher, rangeFetcher, cacheKey} = capabilities.fea.fieldFetchers(scope, sourceName);

    // (Re-)load the mesh into the scene if we don't already have it
    // for this source. Switching field-within-source keeps the same
    // mesh; switching source forces a reload.
    let active: FeaSessionHandle | null = session.active;
    if (!active || active.sourceName !== sourceName) {
        active = await openFeaSession({fetcher, sourceName, manifest, stage, throwIfAborted, cacheKey});
        active.scope = scope;
        const mesh = active.mesh;

        // Material flags (vertexColors + morphTargets) are flipped on
        // inside applyFieldToMesh so they cover both the array-typed
        // material that prepareLoadedModel installs on
        // CustomBatchedMesh and the plain-material fallback.

        // Beam-solid mesh — optional, only present in manifests baked
        // from SIF sources with section info. Attached as a child of
        // the main mesh so it inherits the FEA root parent and gets
        // disposed alongside the main mesh on scene swap. Visibility
        // is driven by ``beamSolidsVisible`` in feaAnimationStore —
        // default false so the existing line-only render stays the
        // default and a fresh bake doesn't surprise users with the
        // new solid mesh.
        await attachBeamSolids(active, fetcher, sourceName, manifest);

        // Element-edge wireframe overlays, from the bake's edge sidecar. The
        // index is kept on the session so the undeformed reference wireframe can
        // be rebuilt without re-fetching.
        const edgeIndices = await installElementEdges(mesh, fetcher, manifest);
        if (edgeIndices) active.edgeIndices = edgeIndices;

        // The dummy-mass beams start the way the Simulation > Model toggle says (hidden by
        // default: they are not structure). The manifest's sets were registered by
        // openFeaSession above; the beam solids they hide are only now in the scene.
        applyDummyMassVisibility(null);
    } else if (active.manifest !== manifest) {
        // Mesh first: a running bake's preliminary manifest opened this session, and
        // this is a later one (more fields, or the final). The mesh is the same
        // file; what a later manifest can add is the beam solids (built after the
        // mesh) and what it feeds the stores (the sets, lineage, concepts).
        const previous = active.manifest;
        active.manifest = manifest;
        if (previous.preliminary) {
            if (!active.beamSolidMesh) await attachBeamSolids(active, fetcher, sourceName, manifest);
            await registerManifestStores({manifest, sourceName, feaRoot: active.mesh, fetcher, cacheKey});
            applyDummyMassVisibility(null);
        }
    }

    stage("loading field data", 0.55);
    throwIfAborted();

    // What is actually painted. A stored slot reads the base blobs at its own
    // index. A combination slot is materialised first (feaCaseResolver: cached,
    // or computed on request), and then the WHOLE manifest is read through the
    // case's view -- blobs under its case prefix, step 0, its own ranges -- so
    // the colour field and the warp source are the same case. Everything below
    // is unaware of combinations.
    let paintManifest = manifest;
    let paintField = field;
    let paintStep = stepIndex;
    let isCase = false;
    if (field) {
        const ref = slotRef(manifest, field, stepIndex);
        if (isCaseRef(ref)) {
            stage("materialising load combination", 0.6);
            const resolution = await resolveCase(manifest, {scope, sourceKey: sourceName}, ref.case, {
                field: field.name_canonical,
                signal,
            });
            throwIfAborted();
            paintManifest = caseManifestView(manifest, resolution.overlay, resolution.relPrefix);
            paintField = paintManifest.fields.find((f) => f.name_canonical === field.name_canonical) ?? null;
            if (!paintField || paintField === field) {
                throw new Error(`load combination ${ref.case} has no ${field.name_canonical} field`);
            }
            paintStep = 0;
            isCase = true;
        } else {
            paintStep = ref.stored;
        }
    }
    // The range the scale is measured over: the painted field's own (the
    // stored steps, or this case), or every combination's when the user asked
    // for it and the server offers one.
    const lazy = hasLazyCases(manifest);
    let envelopeAvailable = false;
    if (paintField && lazy && useFeaAnimationStore.getState().envelopeMode && !isPropertyField(paintField)) {
        const envelope = await resolveEnvelope(manifest, {scope, sourceKey: sourceName}, paintField.name_canonical);
        if (envelope) {
            paintField = {...paintField, scalar_range: {...paintField.scalar_range, ...envelope.scalar_range}};
            envelopeAvailable = true;
        }
    }
    // Otherwise the scale describes the picture: this step's values on the elements
    // drawn (shownRange.ts). A scale pinned at both ends describes nothing measured,
    // and a property keeps its own categorical range.
    const contourNow = useFeaAnimationStore.getState().contour;
    // Playback holds the scale over every frame: measured per frame, the colours
    // and the legend jumped on each one.
    const rangeFromShown =
        !playback
        && !!paintField
        && !envelopeAvailable
        && !isPropertyField(paintField)
        && !(contourNow.min !== null && contourNow.max !== null);
    let shownRange: [number, number] | null = null;

    // Resolve the warp source. The picked field drives colour
    // regardless; warp depends on category:
    //   * displacement → warp by self (legacy behaviour).
    //   * reaction → never warp (force vectors aren't a deformation).
    //   * stress / strain / other → warp by the manifest's displacement
    //     field when ``warpEnabled`` is on, else stay undeformed.
    // Step index is shared across fields — almost all analyses use a
    // parallel step structure, so step 3 of the stress field aligns
    // with step 3 of the displacement field. If the displacement field
    // has fewer steps (unusual; happens when a user runs a sub-step
    // displacement output), we clamp to its last step and warn.
    // Field-less FEM meshes (no results) skip all result coloring / warp / step handling —
    // they only need geometry + beam-solids (loaded above). Everything below is field work.
    // The warp the paint below installs, for recording a played frame.
    let paintedWarp: Awaited<ReturnType<typeof resolveWarpSource>> = null;
    if (field && paintField) {
    const reductionStr = reduction ?? "magnitude"; // field present -> reduction is meaningful
    const warpEnabled = useFeaAnimationStore.getState().warpEnabled;
    // Read once, applied to every surface that carries the field. Splitting the
    // scale between the shells, the beam solids and the beam lines is how a model
    // comes to show three different answers to the same question.
    const contour = useFeaAnimationStore.getState().contour;
    const warpInfo = await resolveWarpSource(
        rangeFetcher,
        fetcher,
        cacheKey,
        paintManifest,
        paintField,
        paintStep,
        warpEnabled,
    );
    paintedWarp = warpInfo;

    if (paintField.per_type && paintField.per_type.length > 0) {
        shownRange = await paintElemField({
            active, field: paintField, stepIndex: paintStep, reduction: reductionStr, displacementScale, colormap,
            contour, warpInfo, rangeFetcher, fetcher, cacheKey, rangeFromShown,
        });
    } else {
        shownRange = await paintNodeField({
            active, field: paintField, stepIndex: paintStep, reduction: reductionStr, displacementScale, colormap,
            contour, warpInfo, rangeFetcher, fetcher, cacheKey, rangeFromShown,
        });
    }
    } // end if (field)
    // What is on screen now is this ordinary paint, not a recorded frame. A playback
    // paint is also recorded, so the next pass through the history can show it
    // without repainting (fea/playbackFrames).
    const recKey = framesKey(sourceName, fieldName, reduction);
    noteOrdinaryPaint(recKey);
    if (playback && field && paintField && !isCase) {
        recordPlayedFrame({key: recKey, step: stepIndex, nFrames: nSlots, active, field: paintField, warp: paintedWarp});
    }
    // Hiding or showing elements from here on re-measures the scale.
    followShownRange();
    followEdgeVisibility();
    notePaintedShown(rangeFromShown, shownRange);
    const legendScope = legendScopeFor({
        hasCombinations: lazy,
        isCase,
        envelopeMode: useFeaAnimationStore.getState().envelopeMode,
        envelopeAvailable,
        fromShown: shownRange !== null,
    });

    stage("rendering", 0.9);
    throwIfAborted();

    // A playback frame after the first of this play: the morph links below are
    // all that can have changed. The ghost, the view preferences, the controls,
    // the legend, the colour owner and the step callback are as the first frame
    // left them -- and re-running them each frame woke every subscriber of the
    // store a dozen times per frame.
    const fastFrame = playback && playbackSyncedFor === playbackKey;
    if (fastFrame) {
        linkLineMorphToMesh(active.mesh);
        if (active.beamSolidMesh) linkLineMorphToMesh(active.beamSolidMesh);
        // The repaint rebuilt the beam lines visible; beams-as-solid and the colour
        // toggles decide whether they stay so.
        syncFeaOverlayVisibility();
        stage("ready", 1.0);
        return;
    }

    // Link the edge overlay's morph state to the mesh's so the
    // wireframe tracks deformation. Idempotent: re-running just
    // re-links, which is fine — the references are stable across
    // step changes.
    linkLineMorphToMesh(active.mesh);
    // Same link for the beam-solid mesh's element-edge wireframe so
    // the seams between adjacent beam elements stay attached to the
    // deformed solid mesh under any morph scale.
    if (active.beamSolidMesh) {
        linkLineMorphToMesh(active.beamSolidMesh);
    }

    // Re-apply the undeformed-wireframe preference. It survives loads and step
    // changes, and the ghost has to be rebuilt after one: the base positions it
    // copies belong to the source that was just loaded.
    refreshUndeformedGhost();

    // Re-apply the view preferences a load resets: which beam rendering shows, and
    // whether element edges are drawn. Both outlive the mesh they were set on.
    {
        const s = useFeaAnimationStore.getState();
        setFeaResultColorsVisible(s.resultColorsVisible);
        syncFeaOverlayVisibility();
    }

    // The animation store and the legend, from what was just painted: the
    // session it drives, the field's range, the derived warp scale.
    syncResultSession({
        mesh: active.mesh, basePositions: active.basePositions, sourceName, manifest, field, fieldName, reduction, colormap, stepIndex, sliderFactor,
        rangeField: paintField, nSlots: field ? nSlots : undefined, legendScope, autoRange: shownRange,
    });

    // The colours and legend above assume nobody else owns the scene colouring.
    // A mode that does (capacity, inspect) may be on top of the owner stack: one
    // entered before this model loaded when the page opened straight into it,
    // or one that asked for this load itself. The tag taken at request time
    // says which; a load the mode did not ask for is set aside under it.
    noteFieldSourceLoaded(sourceName, colorOwner);
    if (playback) playbackSyncedFor = playbackKey;

    // applyStep closure captures the *current* (sourceName, manifest,
    // fieldName, reduction). SimulationControls calls this when the
    // user drags the step slider — the callback re-runs
    // load_fea_streaming with the updated stepIndex. Re-registering
    // on every apply keeps the closure fresh even when the user
    // changes field / reduction via the SimulationControls dropdowns.
    // Colormap intentionally reads from the store at call time
    // (load_fea_streaming pulls it from useFeaAnimationStore when the
    // arg is omitted) so a colormap change between apply and the next
    // step drag still picks up the latest selection without needing
    // to re-register the callback here.
    if (field) {
        const readAhead = (step: number) =>
            prefetchFieldSteps({
                manifest,
                field,
                steps: upcomingSteps(step, nSlots),
                warpEnabled: useFeaAnimationStore.getState().warpEnabled,
                fetcher,
                rangeFetcher,
                cacheKey,
            });
        // A different field or source: stop loading the old one's frames.
        const preloadKey = `${scope}\u0000${sourceName}\u0000${field.name_canonical}`;
        if (preload && preload.key !== preloadKey) {
            preload.abort.abort();
            preload = null;
            useFeaAnimationStore.getState().setFramePreload(null);
        }
        useFeaAnimationStore.getState().setStartFramePreload(
            isTimeHistory(field, manifest) && nSlots > 1
                ? () => {
                    if (preload?.key === preloadKey) return;
                    const abort = new AbortController();
                    preload = {key: preloadKey, abort};
                    const store = useFeaAnimationStore.getState();
                    void preloadFrames({
                        manifest,
                        field,
                        warpEnabled: store.warpEnabled,
                        fetcher,
                        rangeFetcher,
                        cacheKey,
                        nFrames: nSlots,
                        startStep: store.stepIndex,
                        budgetBytes: FEA_STEP_CACHE.budgetBytes,
                        signal: abort.signal,
                        onProgress: (p) => {
                            if (!abort.signal.aborted) useFeaAnimationStore.getState().setFramePreload(p);
                        },
                    }).finally(() => {
                        // Done (or stopped): the next play may ask again -- cheap
                        // when the frames are still cached, and right when the cache
                        // was cleared in between (a model closed and reopened).
                        if (preload?.abort === abort) preload = null;
                    });
                }
                : null,
        );
        useFeaAnimationStore.getState().setApplyStep((newStepIndex: number, opts?: ApplyStepOptions) =>
            requestStep(newStepIndex, async (step) => {
                // The influence is read at call time like the colormap, and for the
                // same reason: without it a step change repainted at the default of
                // 1 and dropped the slider and the warp scale the user had set.
                const {factor, scaleFactor} = useFeaAnimationStore.getState();
                // Walking the list in order (play, export, stepping one by one):
                // start materialising the next combination while this one loads,
                // so the next frame does not wait on a cold case. A jump to an
                // arbitrary step prefetches nothing -- it would only start jobs
                // nobody asked for.
                const sequential = lastAppliedSlot !== null && step === lastAppliedSlot + 1;
                lastAppliedSlot = step;
                if (sequential) {
                    const next = nextCaseToPrefetch(mergeCaseSteps(manifest, field), step);
                    if (next !== null) prefetchCase(manifest, {scope, sourceKey: sourceName}, next);
                }
                // Playing: read the next frames while this one paints.
                if (opts?.playback) readAhead(step);
                // A frame this play already painted once: show the recording.
                if (
                    opts?.playback
                    && showRecordedFrame(framesKey(sourceName, fieldName, reduction), step, session.active, factor * scaleFactor)
                ) return;
                await load_fea_streaming({
                    sourceName,
                    manifest,
                    fieldName,
                    stepIndex: step,
                    reduction,
                    displacementScale: factor * scaleFactor,
                    playback: opts?.playback,
                });
            }),
        );
    }

    // Auto-show the SimulationControls panel on first apply so the
    // user doesn't need to find a hidden toggle for a deformation
    // session they just kicked off. Idempotent — re-applying with a
    // panel already open is a no-op. Field-less FEM meshes have nothing
    // to drive there, so leave the panel as-is.
    if (field && resultsOnScreen() && !isPanelOpen(CORE_PANEL_IDS.simulation)) revealUnasked(CORE_PANEL_IDS.simulation);

    stage("ready", 1.0);
}

/** Toggle entry point: fetch the manifest, pick sensible defaults
 * (first field, default reduction, step 0, factor 1), and run
 * ``load_fea_streaming``. The user then refines via SimulationControls
 * — they no longer have to step through a modal picker.
 *
 * Returns silently on a manifest with no fields; the storage row
 * stays unchecked-but-toggled which the user can interpret as
 * "nothing renderable in this file". */
export async function load_fea_with_defaults(sourceName: string): Promise<void> {
    return loadFeaWithDefaults(load_fea_streaming, sourceName);
}

