import * as THREE from "three";
import {prepareLoadedModel} from "./prepareLoadedModel";
import {useModelState} from "@/state/modelState";
import {useOptionsStore} from "@/state/optionsStore";
import {useAnimationStore} from "@/state/animationStore";
import {getViewerRuntime} from "@/state/viewerRuntime";
import {zoomToAll} from "./setupCameraControlsHandlers";
import {bulkLoadActive, noteBulkModel} from "@/utils/scene/loadingView";
import {disposeObject3D} from "@/utils/scene/dispose_object";
import {takeIfHeld} from "@/utils/scene/heldHidden";
import {removeModelRoot} from "@/utils/tree_view/removeModelRoot";
import {SimulationDataExtensionMetadata} from "@/extensions/design_and_analysis_extension";
import {requestRender} from "@/state/perfStore";
import {FilePurpose} from "@/flatbuffers/base/file-purpose";
import {cacheAndBuildTree} from "@/state/model_worker/cacheModelUtils";
import {mapAnimationTargets} from "@/utils/scene/animations/mapAnimationTargets";
import {loadGLTF} from "./asyncModelLoader";
import {AnimationController} from "@/utils/scene/animations/AnimationController";
import {registerNodeAnimation} from "@/utils/scene/animations/nodeAnimation";
import {updateAllPointsSize} from "@/utils/scene/updatePointSizes";
import type {LoadMetricsRecorder} from "@/utils/scene/loadMetrics";
import {addThreeModelBox} from "@/utils/scene/threeModelBox";
import {DEFAULT_SOURCE_UP_AXIS, uprightSceneBox, type SourceUpAxis} from "@/utils/scene/sourceUpAxis";
import {applyAdaptiveClipping} from "@/components/viewer/sceneHelpers/adaptiveClipping";
import {placeInSceneFrame} from "@/state/sceneFrameStore";
import {runResultSidecarLoaders, makeManifestFetcher} from "@/plugins/sidecarLoaders";
import {scopeUrlPart, useScopeStore} from "@/state/scopeStore";
import {capabilities} from "@/services/capabilities";
import {useCellBuilderStore} from "@/state/cellBuilderStore";
import {useStatsStore} from "@/state/statsStore";
import {localModelIdFromSourceName} from "@/utils/cellbuilder/localModelId";

/** Optional hook to mutate the freshly-loaded gltf scene (typically
 * to inject ``userData["draw_ranges_<meshName>"]`` and
 * ``userData["id_hierarchy"]``) before ``prepareLoadedModel`` walks
 * it. Used by the FEA streaming loader to hydrate per-element draw
 * ranges from the AFEM sidecar — without this hook the FEA mesh
 * would land in the scene as a single-range CustomBatchedMesh and
 * miss the per-element pick + highlight pipeline. */
export type SetupModelPrepareHook = (gltf_scene: THREE.Group) => Promise<void>;

/** Everything a model load needs, as one named bag instead of eight
 * positional arguments. Only ``modelUrl`` is required; the rest keep the
 * defaults the positional signature had. */
export interface SetupModelLoaderOptions {
    /** The GLB/glTF to load. ``null`` (or empty) returns an empty group. */
    modelUrl: string | null;
    /** Reuse the cached scene translation instead of deriving one from this
     * model's own bbox. Default true. */
    translate?: boolean;
    prepareHook?: SetupModelPrepareHook;
    sourceName?: string;
    /** What the caller calls this model (a site's label, a model's name): its root row's name in
     *  the Scene tree. Absent: the model's own root name, else the source name. */
    displayName?: string;
    /** Auth headers for loading directly from the authed REST streaming GET (REST-mode view). */
    requestHeaders?: Record<string, string>;
    /** Optional admin load-metrics recorder (REST view path). No-op when absent. */
    metrics?: LoadMetricsRecorder | null;
    /** Override the auto fit-to-view after load. Undefined = honour the scene
     * config toggle (optionsStore.autoFit); false = never fit (e.g. a procedural
     * recompile, which must not move the camera on every commit). */
    autoFitOverride?: boolean;
    /** Which axis points up in the source file's own coordinates. Defaults to
     * "z" — the content already matches this viewer's Z-up world, which is what
     * adapy's own exports do and what every caller before this option assumed.
     * Pass "y" for a glTF that follows the spec's Y-up convention; the loader
     * then rotates it upright BEFORE measuring the bounding box the recentering
     * frame is derived from (see utils/scene/sourceUpAxis). */
    sourceUpAxis?: SourceUpAxis;
    /** Whether the load was given up meanwhile (sceneHelpers/loadTicket.ts): asked after each long wait, and then
     *  nothing is added to the scene. */
    isAbandoned?: () => boolean;
}

export async function setupModelLoaderAsync(
    options: SetupModelLoaderOptions,
): Promise<THREE.Group> {
    const {
        modelUrl,
        translate = true,
        prepareHook,
        sourceName,
        displayName,
        requestHeaders,
        metrics,
        autoFitOverride,
        sourceUpAxis = DEFAULT_SOURCE_UP_AXIS,
        isAbandoned,
    } = options;
    const main_scene = getViewerRuntime().scene.current;
    if (main_scene == null) {
        console.error("Scene reference is null");
        return new THREE.Group();
    }

    // 3) prepare & add the model to the scene
    const modelGroup = new THREE.Group();
    if (!modelUrl) return modelGroup;

    // 1) load the GLTF
    const gltf = await loadGLTF(modelUrl, undefined, requestHeaders, metrics);

    if (isAbandoned?.()) {
        disposeObject3D(gltf.scene);
        return modelGroup;
    }

    const gltf_scene = gltf.scene;
    // A glTF document is allowed to carry no default scene, and a loader that only fails on the
    // NEXT line reads it back as "Cannot read properties of undefined (reading 'name')" -- a
    // message that names neither the file nor the problem. It matters here because core now
    // loads models it did not produce: a delivery claim can hand over any GLB a provider wrote,
    // and "this file has no scene" is the one sentence that sends the reader to the right side.
    if (!gltf_scene) {
        throw new Error(
            `${sourceName ?? modelUrl}: the glTF has no scene to load (no default scene, or no ` +
                `scenes at all), so there is nothing to put in the viewer.`,
        );
    }
    const animations = gltf.animations;
    const modelStore = useModelState.getState()
    const optionsStore = useOptionsStore.getState()
    const animationStore = useAnimationStore.getState()

    // The quantity take-off adapy embeds in the GLB itself
    // (asset.extras.model_stats, written by SceneConverter when the rendered
    // source is a Part/Assembly). On the websocket path this is the ONLY way
    // stats can reach the viewer — there is no server to serve the .stats.json
    // sidecar the hosted viewer fetches. Hand it to the stats capability; the
    // REST implementation declines it (the server-side sidecar stays the
    // authority there) and nothing happens, so hosted behaviour is unchanged.
    const embedded_stats = (gltf as any).parser.json.asset?.extras?.model_stats ?? null;
    if (capabilities.stats.adoptEmbeddedStats(embedded_stats)) {
        void useStatsStore.getState().refreshStats();
    }

    // The procedural document, embedded the same way (asset.extras.procedural_doc). It is what the
    // "Procedural equipment" and "Procedural system" panels read: which equipment a clicked body
    // belongs to, its space, size, masses and rotation, and the systems touching its ports. None of
    // that is in the geometry. Same contract as the take-off above -- the REST implementation
    // declines it, because the stored model is editable and must stay the authority there.
    const embedded_doc = (gltf as any).parser.json.asset?.extras?.procedural_doc ?? null;
    if (capabilities.procedural.adoptEmbeddedModel(embedded_doc)) {
        if (embedded_doc && capabilities.procedural.canEdit) {
            // A save verb exists over this transport now (ws/REST parity plan, step 3) -- open a
            // genuine editing session instead of the view-only loadFromDoc path below, so there is
            // something for the Commit button to commit TO. The websocket path has no per-scope
            // store to open a model BY id, so model_id is derived from the source name (the only
            // name this scene has); revision starts at 0 -- see WSProceduralModelCapability.
            // commitModel's docstring for why a numeric revision isn't meaningful here.
            useCellBuilderStore.getState().open(localModelIdFromSourceName(sourceName), sourceName || "model", 0, embedded_doc);
        } else {
            // loadFromDoc is the cellbuilder's own importer, so the panels consume the document with
            // no code of their own. It seeds cells/systems only -- no model id, scope or revision --
            // so the store is populated for reading without claiming there is a session to commit to.
            // An empty document rather than skipping the call: loading a model with no procedural
            // provenance must CLEAR the panels, not leave them describing the model before it.
            useCellBuilderStore.getState().loadFromDoc(embedded_doc ?? {spaces: [], equipments: []});
        }
    }

    // The rest of asset.extras, by source name: whatever else a procedural engine
    // embedded in the GLB that core itself does not interpret -- e.g. an engine's generated
    // grid (`generated_grid`). Kept verbatim (model_stats/procedural_doc included, read
    // above) so a plugin can read a key by name without decoding the glTF itself; see
    // `getAssetExtras` on `@/viewer-core/scene`. Nothing to key it by without a source name.
    let assetExtras: Record<string, unknown> | null = null;
    if (sourceName) {
        assetExtras = (gltf as any).parser.json.asset?.extras ?? null;
        modelStore.setAssetExtras(sourceName, assetExtras);
    }

    // access the raw JSON
    const ada_ext_data = (gltf as any).parser.json.extensions?.ADA_EXT_data;
    if (ada_ext_data){
        getViewerRuntime().adaExtension.current = ada_ext_data;
        if (ada_ext_data.simulation_objects.length > 0){
            getViewerRuntime().simulationData.current = ada_ext_data.simulation_objects[0];
        }
        // Stash the extension + gltf parser on the group so the caller
        // (update_scene_from_message etc.) can call
        // ``registerLineageFromExtension`` once it knows the source
        // file name. The setLoadedSourceName / registerLoadedSource
        // flips happen AFTER setupModelLoaderAsync returns, so we
        // can't register lineage here without race-conditioning
        // against the wrong (previous) file name.
        gltf_scene.userData.__adaExt = ada_ext_data;
        gltf_scene.userData.__adaGltf = gltf;
    }
    const animationController = new AnimationController(main_scene);
    getViewerRuntime().animationController.current = animationController;
    // Handle animations - clear previous state first
    if (animations.length > 0) {
        // Set the hasAnimation flag to true in the store
        animationStore.setHasAnimation(true);

        // Clear previous animations completely
        getViewerRuntime().animationController.current?.clear();

        // Set the mesh map for the new animations
        getViewerRuntime().animationController.current?.setMeshMap(mapAnimationTargets(gltf));

        // Add animations to the controller
        animations.forEach((animation) => {
            getViewerRuntime().animationController.current?.addAnimation(animation);
        });

        // Reset to no animation state - don't call setCurrentAnimation yet
        // We'll do this after the model is fully loaded and added to scene
    } else {
        animationStore.setHasAnimation(false);
        // Clear controller even if no animations to ensure clean state
        getViewerRuntime().animationController.current?.clear();
    }

    // create a unique hash string
    const model_hash = gltf_scene.name + "_" + gltf_scene.uuid;

    if (prepareHook) {
        await prepareHook(gltf_scene);
    }

    // In a bulk load, one model's preparation blocking the frame is felt once per model: slice it.
    const bulk = bulkLoadActive();
    await prepareLoadedModel({gltf_scene: gltf_scene, hash: model_hash, timeSlice: bulk});
    // once userData is on the scene:
    const rawUD = (gltf_scene.userData ?? {}) as Record<
        string,
        any
    >;

    // delegate all the caching to our helper (sourceName -> the tree root label)
    if (!isAbandoned?.()) await cacheAndBuildTree(model_hash, rawUD, sourceName, displayName, {inScene: false});

    if (isAbandoned?.()) {
        // Only what was told of it so far: the tree row, the extras, the animations. The extras and the
        // animations may be those of the load that took its place by now, under the same name even.
        removeModelRoot((n) => n.model_key === model_hash);
        if (sourceName && useModelState.getState().assetExtrasByName[sourceName] === assetExtras) modelStore.setAssetExtras(sourceName, null);
        if (getViewerRuntime().animationController.current === animationController) animationStore.setHasAnimation(false);
        animationController.clear();
        disposeObject3D(gltf_scene);
        return modelGroup;
    }

    // Union of per-geometry boundingBoxes (set cheaply in prepareLoadedModel via
    // fastComputeBounds) — avoids setFromObject's per-vertex iteration on large
    // models. This is the LOCAL (pre-translation) box; the world box we store
    // below shifts it by the applied position.
    //
    // uprightSceneBox rotates the model into this viewer's Z-up world first when
    // the source says it is Y-up, so the box — and therefore the recentering
    // frame derived from it just below, which every later model reuses — is in
    // scene axes. Measuring before rotating would put the frame in the source's
    // axes and silently displace the model relative to everything else. Nothing
    // above this point depends on the root's orientation: prepareLoadedModel
    // bakes edge overlays from each mesh's LOCAL matrix, and the tree cache is
    // built from userData.
    const localBox = uprightSceneBox(gltf_scene, sourceUpAxis);
    // Placed in the scene frame every viewport and loader shares (state/sceneFrameStore): it joins
    // the frame in use, or establishes it from this box when there is none to join.
    const placed = placeInSceneFrame(
        localBox.isEmpty() ? null : [localBox.min.x, localBox.min.y, localBox.min.z, localBox.max.x, localBox.max.y, localBox.max.z],
        {zIsUp: modelStore.zIsUp, locked: optionsStore.lockTranslation, reuse: translate},
    );
    gltf_scene.position.add(new THREE.Vector3(...placed));
    // Store the WORLD box (local box shifted by the applied position) — the model
    // is recentred to the origin above, so a pre-translation box would place the
    // section-plane centre (and slider midpoint) away from the geometry as
    // rendered. The clip plane + slider operate in world space; the FEA path
    // likewise stores a world box. Sphere radius is translation-invariant, so the
    // adaptive-clipping fit below is unaffected.
    const worldBox = localBox.clone().translate(gltf_scene.position);

    // THIS is the object that carries the source -> scene transform: the up-axis rotation applied
    // by uprightSceneBox and the recentring offset applied just above. The object registered as
    // the loaded source is the WRAPPER below, which has neither, so anything that has to place
    // something in the model's own coordinates -- the clash-check joint markers draw a sphere at
    // every joint centre the source reports -- would land it at the un-recentred position.
    // Marked rather than left to be guessed at by walking the subtree: which level holds the
    // transform is this function's business, not its callers'.
    gltf_scene.userData.__sourceSpaceRoot = true;

    modelGroup.add(gltf_scene);

    // A model its loader shows only part of joins invisible, until the rest is hidden by row
    // (`@/utils/scene/heldHidden`).
    if (sourceName) takeIfHeld(sourceName, modelGroup);
    main_scene.add(modelGroup);
    // Parts that move over time are the playback clock's from here on (ViewportApi.modelAnimation).
    // After the model was prepared and added: the tracks bind to the nodes as they are drawn.
    if (animations.length > 0) registerNodeAnimation(gltf_scene, animations);
    // Mesh/material/tree build is done; the model is now in the scene.
    // finalize() captures GPU/first-render via a post-add rAF, gathers
    // payload + device + profile, and posts the load-metrics row.
    metrics?.markPrepareDone();
    metrics?.finalize(modelGroup, gltf as unknown as {parser?: {json?: any}});
    // The render loop only fires on OrbitControls 'change' events
    // or explicit ``requestRender()`` calls (ThreeCanvas.tsx:158).
    // Without this kick the freshly-added model only paints once the
    // user rotates / pans the camera.
    requestRender();

    // Ensure point sizes and sizing mode are applied after the model is in the scene,
    // so points are visible immediately without needing the Options panel.
    try {
        const ps = optionsStore.pointSize ?? 0.01;
        const abs = (optionsStore as any).pointSizeAbsolute ?? true;
        updateAllPointsSize(ps, abs);
    } catch {}

    const modelKeyMapRef = getViewerRuntime().modelKeyMap;
    if (!modelKeyMapRef.current) {
        modelKeyMapRef.current = new Map<string, THREE.Object3D>();
    }
    modelKeyMapRef.current.set(model_hash, modelGroup);
    // Told once the model is in the scene: section planes that exist cut it before its first frame.
    addThreeModelBox(modelGroup, worldBox);

    if (animations.length > 0) {
        // Set the hasAnimation flag to true in the store
        animationStore.setHasAnimation(true);
    }

    // Adapt near/far clipping to the loaded model's size so small models can be zoomed into without
    // near-plane clipping — independent of autoFit (zoomToAll re-applies it, but this covers the
    // autoFit-off case too). Uses the model bounding box captured above / in the store.
    {
        const cam = getViewerRuntime().camera.current;
        const ctl = getViewerRuntime().controls.current;
        if (cam && !worldBox.isEmpty()) {
            const radius = worldBox.getBoundingSphere(new THREE.Sphere()).radius;
            // autoFitOverride === false is a compile/recompile result: the camera must not move, so
            // the range may only widen, never clamp the controls back toward the new model.
            applyAdaptiveClipping(cam as THREE.PerspectiveCamera, ctl, radius, {widenOnly: autoFitOverride === false});
        }
    }

    // Auto fit-to-all after the model is in the scene (scene-config toggle, default on) —
    // frames a freshly loaded model, and each geom cycled through in gallery mode, without a
    // manual Shift+A. Deferred a frame so the just-added meshes' world bounds are current.
    //
    // NOT IN A BULK LOAD: fitting after every model is the camera jumping once per model. The
    // session places the camera once -- the project's loading view, or the first model -- and
    // keeps the clipping range covering everything loaded (`@/utils/scene/loadingView`).
    if (bulk) {
        noteBulkModel(worldBox);
    } else if (autoFitOverride ?? optionsStore.autoFit) {
        const cam = getViewerRuntime().camera.current;
        const ctl = getViewerRuntime().controls.current;
        const scn = getViewerRuntime().scene.current;
        if (cam && ctl && scn) {
            requestAnimationFrame(() => zoomToAll(scn, cam as THREE.PerspectiveCamera, ctl));
        }
    }

    // Plugin result-sidecar run-point: once core geometry is visible, offer the
    // load to any registered sidecar loader (multi-plugin generalisation of the
    // FEA-only prepareHook above). This generic CAD/GLB path carries no result
    // manifest, so loaders that key on `manifest.plugins` see undefined and
    // no-op; loaders that self-detect (e.g. a deep-link flag) still run. The FEA
    // streaming path passes its real manifest. Fully isolated — a throwing
    // plugin can't break the load.
    try {
        const scope = scopeUrlPart(useScopeStore.getState().current);
        void runResultSidecarLoaders({
            manifest: undefined,
            fetcher: makeManifestFetcher(modelUrl, requestHeaders),
            scope,
            sourceName,
        });
    } catch (err) {
        console.warn("[plugins] sidecar run-point failed (non-fatal)", err);
    }

    return modelGroup;
}
